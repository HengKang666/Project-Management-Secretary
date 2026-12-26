# -*- coding: utf-8 -*-
"""MEM-01 验收：记忆接口新增/修改 + 来源字段。

覆盖：
1. POST /api/chat/memory 写一条偏好：走既有槽位分类，source=user，GET 带来源与使用信息
2. POST fact 精确去重；空正文 400
3. PATCH 改一条：新值写新行，旧行 superseded + superseded_by，默认只列新值、历史可查
4. PATCH 不能改别人的记忆（404），别人的行不变
5. PATCH 已被取代的行 → 409 MEMORY_NOT_ACTIVE
6. PATCH 只改槽位（正文不变）→ 同一行重新落槽位
7. POST/PATCH 未登录 → 401

跑法： cd server;
      $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_mem4_test';
      py -X utf8 -m pytest tests/chat/test_chat_memory_api_write.py -q
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

UID_A = 995001
UID_B = 995002


@pytest.fixture(autouse=True)
def clean_memory(chat_db):
    from app.core.database import SessionLocalChat

    def _wipe():
        with SessionLocalChat.begin() as db:
            db.execute(text('DELETE FROM qa.agent_memory WHERE user_id IN (:a, :b)'),
                       {'a': UID_A, 'b': UID_B})

    _wipe()
    yield
    _wipe()


@pytest.fixture()
def app_mem():
    from app.chat import memory_api

    a = FastAPI()
    a.include_router(memory_api.router, prefix='/api')
    return a


@pytest.fixture()
def mem_client(app_mem):
    return TestClient(app_mem)


@pytest.fixture()
def mem_acting(app_mem):
    from app.core.deps import get_current_actor

    def set_actor(login: str, user_id: int):
        actor = SimpleNamespace(username=login, user_id=user_id, is_admin=False)
        app_mem.dependency_overrides[get_current_actor] = lambda: actor
        return actor

    yield set_actor


def _post(client, text_body, kind='preference', slot=None):
    payload = {'kind': kind, 'text': text_body}
    if slot is not None:
        payload['slot'] = slot
    return client.post('/api/chat/memory', json=payload)


def _list(client, history=False):
    r = client.get('/api/chat/memory', params={'include_history': 1} if history else None)
    assert r.status_code == 200, r.text
    return r.json()


def test_post_preference_classifies_slot_and_marks_source(mem_client, mem_acting):
    mem_acting('mem_api_a', UID_A)
    r = _post(mem_client, '以后周报都周五下午发')
    assert r.status_code == 201, r.text
    body = r.json()
    assert body['ok'] is True
    assert body['memory_id'] > 0
    assert body['slot'] == '时间口径'
    assert body['superseded'] == []
    item = body['item']
    assert item['type'] == 'preference'
    assert item['text'] == '以后周报都周五下午发'
    assert item['slot'] == '时间口径' and item['status'] == 'active'
    assert item['source'] == 'user' and item['source_ref'] == ''
    assert item['usage_count'] == 0 and item['last_used_at'] is None

    listing = _list(mem_client)
    assert listing['total'] == 1
    got = listing['items'][0]
    assert got['id'] == body['memory_id']
    assert got['source'] == 'user'
    assert got['usage_count'] == 0
    assert 'last_used_at' in got and 'updated_at' in got


def test_post_fact_dedupes_and_empty_text_is_400(mem_client, mem_acting):
    mem_acting('mem_api_a', UID_A)
    r1 = _post(mem_client, '我在营销部，负责资金盘子', kind='fact')
    r2 = _post(mem_client, '我在营销部，负责资金盘子', kind='fact')
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()['memory_id'] == r2.json()['memory_id']
    assert r2.json()['deduped'] is True
    assert r1.json()['item']['slot'] is None
    assert _list(mem_client)['total'] == 1

    bad = _post(mem_client, '   ')
    assert bad.status_code == 400
    assert bad.json()['detail']['code'] == 'MEMORY_TEXT_REQUIRED'
    assert _list(mem_client)['total'] == 1


def test_patch_writes_new_row_and_keeps_history(mem_client, mem_acting):
    mem_acting('mem_api_a', UID_A)
    old_id = _post(mem_client, '以后周报都周五下午发').json()['memory_id']
    r = mem_client.patch('/api/chat/memory/%d' % old_id,
                         json={'text': '以后周报改成周四发'})
    assert r.status_code == 200, r.text
    body = r.json()
    new_id = body['new_id']
    assert body['ok'] is True and body['old_id'] == old_id
    assert new_id != old_id and body['memory_id'] == new_id
    assert old_id in body['superseded']
    assert body['item']['text'] == '以后周报改成周四发'
    assert body['item']['status'] == 'active'
    assert body['item']['source'] == 'user'
    assert body['item']['source_ref'] == 'edit:%d' % old_id

    active = _list(mem_client)
    assert active['total'] == 1
    assert active['items'][0]['id'] == new_id
    assert active['items'][0]['text'] == '以后周报改成周四发'

    hist = _list(mem_client, history=True)
    assert hist['total'] == 2
    rows = {x['id']: x for x in hist['items']}
    assert rows[old_id]['status'] == 'superseded'
    assert rows[old_id]['superseded_by'] == new_id
    assert rows[old_id]['text'] == '以后周报都周五下午发'
    assert rows[new_id]['status'] == 'active'


def test_patch_cannot_modify_other_users_memory(mem_client, mem_acting):
    mem_acting('mem_api_a', UID_A)
    mine = _post(mem_client, '以后周报都周五下午发').json()['memory_id']

    mem_acting('mem_api_b', UID_B)
    r = mem_client.patch('/api/chat/memory/%d' % mine, json={'text': '改成周一'})
    assert r.status_code == 404
    assert r.json()['detail']['code'] == 'MEMORY_NOT_FOUND'

    mem_acting('mem_api_a', UID_A)
    listing = _list(mem_client, history=True)
    assert listing['total'] == 1
    assert listing['items'][0]['id'] == mine
    assert listing['items'][0]['text'] == '以后周报都周五下午发'


def test_patch_superseded_row_is_409(mem_client, mem_acting):
    mem_acting('mem_api_a', UID_A)
    old_id = _post(mem_client, '以后周报都周五下午发').json()['memory_id']
    new_id = mem_client.patch('/api/chat/memory/%d' % old_id,
                              json={'text': '以后周报改成周四发'}).json()['new_id']

    r = mem_client.patch('/api/chat/memory/%d' % old_id, json={'text': '再改一次'})
    assert r.status_code == 409
    assert r.json()['detail']['code'] == 'MEMORY_NOT_ACTIVE'
    assert _list(mem_client)['items'][0]['id'] == new_id


def test_patch_slot_only_reclassifies_same_row(mem_client, mem_acting):
    mem_acting('mem_api_a', UID_A)
    r = _post(mem_client, '以后周报都周五下午发')
    mid = r.json()['memory_id']
    assert r.json()['slot'] == '时间口径'

    p = mem_client.patch('/api/chat/memory/%d' % mid,
                         json={'text': '以后周报都周五下午发', 'slot': '格式偏好'})
    assert p.status_code == 200, p.text
    body = p.json()
    assert body['new_id'] == mid and body['superseded'] == []
    assert body['slot'] == '格式偏好'
    assert body['item']['slot'] == '格式偏好'
    assert _list(mem_client)['total'] == 1


def test_write_endpoints_require_auth(app_mem):
    assert TestClient(app_mem).post('/api/chat/memory',
                                    json={'kind': 'fact', 'text': 'x'}).status_code == 401
    assert TestClient(app_mem).patch('/api/chat/memory/1',
                                     json={'text': 'x'}).status_code == 401
