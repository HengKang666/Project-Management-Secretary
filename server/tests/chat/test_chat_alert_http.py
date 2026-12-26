# -*- coding: utf-8 -*-
"""T9 HTTP 入口验收：`POST /api/internal/alerts/dispatch`（系统账号鉴权）。

覆盖：
1. 一次 3 条 → created=3、notified=3，库 3 条任务 + 3 条私聊
2. 同 batch 再 POST → created=0、skipped=3，库无新增、私聊不重发
3. 换 batch_id → 视为新一批，created=3
4. 缺 owner_login / due_at 格式错 → 422/400 带字段名，不 500
5. 不带系统令牌 → 401

跑法：TEST_DATABASE_URL 指向独占库 ad_new_t9_test，cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.database import SessionLocalChat

ITEMS = [
    {"alert_id": "A-1", "title": "三季度预算执行率偏低", "owner_login": "a",
     "due_at": "2026-12-15T18:00:00+08:00", "content": "预算执行率 42%"},
    {"alert_id": "A-2", "title": "调度会材料未上报", "owner_login": "b",
     "due_at": "2026-12-12T18:00:00"},
    {"alert_id": "A-3", "title": "台账数据缺项", "owner_login": "c"},
]


@pytest.fixture(autouse=True)
def fake_identity(monkeypatch):
    from app.services import identity

    monkeypatch.setattr(identity, 'who', lambda login: {
        'login': login, 'name': (login or '').upper(), 'employee_id': 1,
        'dept_id': 0, 'roles': [], 'level': 2})


@pytest.fixture(autouse=True)
def open_token(monkeypatch):
    """测试默认不配系统令牌（.env 里可能有真令牌，别拿它跑用例）。"""
    from app.core import system_auth

    monkeypatch.setattr(system_auth, 'token', lambda: '')


@pytest.fixture()
def http():
    from app.api.v1 import internal as internal_api

    a = FastAPI()
    a.include_router(internal_api.router, prefix='/api')
    return TestClient(a)


def _post(client, batch, items):
    return client.post('/api/internal/alerts/dispatch',
                       json={'batch_id': batch, 'items': items})


def _task_count(batch=''):
    with SessionLocalChat() as db:
        if batch:
            return int(db.execute(text(
                'select count(*) from ad_chat.chat_task where dedupe_key like :p'),
                {'p': 'alert:%s:%%' % batch}).scalar_one())
        return int(db.execute(text(
            "select count(*) from ad_chat.chat_task where dedupe_key like 'alert:%'")
        ).scalar_one())


def _dm_count(owner: str) -> int:
    with SessionLocalChat() as db:
        return int(db.execute(text(
            "select count(*) from ad_chat.chat_message m "
            "join ad_chat.chat_conversation c on c.id = m.conversation_id "
            "join ad_chat.chat_member mem on mem.conversation_id = c.id "
            "where c.kind = 'dm' and mem.login = :o and m.sender_login = 'secretary'"),
            {'o': owner}).scalar_one())


def test_post_three_items(http, chat_db):
    r = _post(http, 'B-20261211-1', ITEMS)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['created'] == 3 and body['notified'] == 3
    assert body['skipped'] == 0 and body['failed'] == 0
    assert len(body['tasks']) == 3

    assert _task_count('B-20261211-1') == 3
    assert {o: _dm_count(o) for o in ('a', 'b', 'c')} == {'a': 1, 'b': 1, 'c': 1}

    # 幂等键按 alert_id，due_at 落库
    with SessionLocalChat() as db:
        keys = db.execute(text(
            "select dedupe_key from ad_chat.chat_task where dedupe_key like "
            "'alert:B-20261211-1:%' order by dedupe_key")).scalars().all()
        due = db.execute(text(
            "select due_at from ad_chat.chat_task where dedupe_key = "
            "'alert:B-20261211-1:A-1'")).scalar_one()
    assert keys == ['alert:B-20261211-1:A-1', 'alert:B-20261211-1:A-2',
                    'alert:B-20261211-1:A-3']
    assert due is not None


def test_same_batch_is_idempotent(http, chat_db):
    assert _post(http, 'B1', ITEMS).json()['created'] == 3
    before_dm = {o: _dm_count(o) for o in ('a', 'b', 'c')}
    r = _post(http, 'B1', ITEMS)
    body = r.json()
    assert body['created'] == 0 and body['skipped'] == 3
    assert body['notified'] == 0 and body['failed'] == 0
    assert len(body['tasks']) == 3
    assert _task_count('B1') == 3
    assert {o: _dm_count(o) for o in ('a', 'b', 'c')} == before_dm


def test_new_batch_creates_new_tasks(http, chat_db):
    assert _post(http, 'B1', ITEMS).json()['created'] == 3
    r = _post(http, 'B2', ITEMS)
    assert r.json()['created'] == 3
    assert _task_count('B1') == 3 and _task_count('B2') == 3
    assert _task_count() == 6


def test_missing_owner_login_is_422_with_field(http, chat_db):
    bad = [dict(ITEMS[0]), dict(ITEMS[1])]
    bad[1] = {k: v for k, v in bad[1].items() if k != 'owner_login'}
    r = _post(http, 'B3', bad)
    assert r.status_code == 422, r.text
    detail = r.json()['detail']
    assert detail['code'] == 'MISSING_FIELD'
    assert detail['field'] == 'items[1].owner_login'
    assert _task_count() == 0


def test_bad_due_at_is_400_with_field(http, chat_db):
    bad = [dict(ITEMS[0])]
    bad[0]['due_at'] = '下周一'
    r = _post(http, 'B4', bad)
    assert r.status_code == 400, r.text
    assert r.json()['detail']['field'] == 'items[0].due_at'
    assert _task_count() == 0


def test_missing_batch_id_is_422(http, chat_db):
    r = http.post('/api/internal/alerts/dispatch', json={'items': ITEMS})
    assert r.status_code == 422
    assert r.json()['detail']['field'] == 'batch_id'


def test_requires_system_token(http, chat_db, monkeypatch):
    from app.core import system_auth

    monkeypatch.setattr(system_auth, 'token', lambda: 'topsecret')
    r = _post(http, 'B5', ITEMS)
    assert r.status_code == 401, r.text
    assert r.json()['detail']['code'] == 'BAD_INTERNAL_TOKEN'

    ok = http.post('/api/internal/alerts/dispatch',
                   json={'batch_id': 'B5', 'items': ITEMS},
                   headers={'X-Internal-Token': 'topsecret'})
    assert ok.status_code == 200 and ok.json()['created'] == 3
