# -*- coding: utf-8 -*-
"""T6 验收：草稿查询、确认落库（幂等）、忽略。

跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

TASK_TEXT = '下周一前把三季度预算执行分析发我'


def _group(client, acting):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': '确认群', 'members': ['b', 'c']})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _post_task(client, acting, cid, text=TASK_TEXT):
    acting('a')
    r = client.post('/api/chat/conversations/%d/messages' % cid,
                    json={'kind': 'text', 'body': {'text': text}})
    assert r.status_code == 201, r.text
    acting('a')
    items = client.get('/api/chat/tasks/drafts',
                       params={'conversation_id': cid, 'status': 'pending'}).json()['items']
    assert items, '没有生成草稿'
    return items[0]


@pytest.fixture()
def clean_env(monkeypatch):
    monkeypatch.delenv('CHAT_INTAKE_MODEL', raising=False)


def test_draft_created_with_basis(client, acting, chat_db, clean_env):
    cid = _group(client, acting)
    draft = _post_task(client, acting, cid)
    assert draft['status'] == 'pending'
    assert draft['task_id'] is None
    assert draft['payload']['basis'] == '下周一前'
    assert draft['payload']['title']


def test_confirm_with_patch(client, acting, chat_db, clean_env):
    from app.chat import task_store as store

    cid = _group(client, acting)
    draft = _post_task(client, acting, cid)
    advice = {'steps': ['确认口径表版本'], 'basis': ['王建国发过 9 月口径表'],
              'risks': ['口径表可能已更新'], 'missing': ['9 月口径表最新版']}
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={
        'patch': {'due': '2026-12-31T18:00:00+08:00',
                  'owner': {'id': 'b', 'name': '乙'},
                  'standard': '数字与九月口径表一致',
                  'priority': 'high', 'advice': advice}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['draft']['status'] == 'confirmed'
    assert body['draft']['task_id'] == body['task']['id']
    assert body['task']['owner']['id'] == 'b'
    assert body['task']['priority'] == 'high'
    assert body['task']['due'] == '2026-12-31T18:00:00+08:00'
    assert body['task']['advice'] == advice
    detail = store.task_detail('a', body['task']['id'])
    assert detail['standard'] == '数字与九月口径表一致'
    assert detail['conversation_id'] == cid
    assert detail['message_id'] == draft['message_id']  # 存 chat_message.id，不是 seq
    owner = [p for p in detail['assignees'] if p['part'] == 'owner'][0]
    assert owner['login_name'] == 'b'
    due_str = str(detail['due_at'])
    assert due_str[:10] == '2026-12-31'
    assert 'T10:' in due_str or 'T18:' in due_str
    assert detail['level'] == 'high'
    assert detail['advice_json'] == advice


def test_confirm_twice_is_idempotent(client, acting, chat_db, clean_env):
    from sqlalchemy import text

    from app.core.database import SessionLocalChat

    cid = _group(client, acting)
    draft = _post_task(client, acting, cid)
    first = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    second = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()['task']['id'] == second.json()['task']['id']
    with SessionLocalChat() as db:
        assert db.execute(text('select count(*) from ad_chat.chat_task')).scalar_one() == 1


def test_dismiss_then_confirm_closed(client, acting, chat_db, clean_env):
    cid = _group(client, acting)
    draft = _post_task(client, acting, cid)
    r = client.post('/api/chat/tasks/%d/dismiss' % draft['id'])
    assert r.status_code == 200
    assert r.json()['draft']['status'] == 'dismissed'
    closed = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert closed.status_code == 409
    assert closed.json()['detail']['code'] == 'DRAFT_CLOSED'


def test_non_member_cannot_confirm(client, acting, chat_db, clean_env):
    cid = _group(client, acting)
    draft = _post_task(client, acting, cid)
    acting('d')
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'NOT_MEMBER'


def test_task_message_id_is_message_row_id(client, acting, chat_db, clean_env):
    from app.chat import task_store as store

    acting('a')
    cid1 = client.post('/api/chat/conversations',
                       json={'name': 'G1', 'members': ['b']}).json()['id']
    client.post('/api/chat/conversations/%d/messages' % cid1,
                json={'kind': 'text', 'body': {'text': '今天天气不错'}})
    cid2 = client.post('/api/chat/conversations',
                       json={'name': 'G2', 'members': ['b']}).json()['id']
    draft = _post_task(client, acting, cid2)
    assert draft['message_id'] == 2 and draft['message_id'] != 1
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert r.status_code == 200
    assert store.task_detail('a', r.json()['task']['id'])['message_id'] == 2
    assert r.json()['task']['source_message_id'] == 2


def test_bad_due_and_bad_advice(client, acting, chat_db, clean_env):
    cid = _group(client, acting)
    draft = _post_task(client, acting, cid)
    bad_due = client.post('/api/chat/tasks/%d/confirm' % draft['id'],
                          json={'patch': {'due': '下周一前'}})
    assert bad_due.status_code == 400
    assert bad_due.json()['detail']['code'] == 'BAD_DUE'
    bad_advice = client.post('/api/chat/tasks/%d/confirm' % draft['id'],
                             json={'patch': {'advice': {'steps': 5}}})
    assert bad_advice.status_code == 400
    assert bad_advice.json()['detail']['code'] == 'BAD_ADVICE'


def test_confirmed_advice_visible_in_my_todo(client, acting, chat_db, clean_env):
    cid = _group(client, acting)
    draft = _post_task(client, acting, cid)
    advice = {'steps': ['确认口径表版本'], 'basis': [], 'risks': [], 'missing': []}
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'],
                    json={'patch': {'advice': advice}})
    assert r.status_code == 200, r.text
    acting('a')
    item = next(x for x in client.get('/api/chat/todo/my').json()['items']
                if x['id'] == r.json()['task']['id'])
    assert item['advice'] == advice


def test_due_must_be_rfc3339(client, acting, chat_db, clean_env):
    cid = _group(client, acting)
    draft = _post_task(client, acting, cid)
    for bad in ('2026-12-31', '2026-12-31T18:00', '12月31日', '2026-12-31 18:00:00'):
        r = client.post('/api/chat/tasks/%d/confirm' % draft['id'],
                        json={'patch': {'due': bad}})
        assert r.status_code == 400, (bad, r.text)
        assert r.json()['detail']['code'] == 'BAD_DUE'


# ── 聊天确认条：平级派单 + 确认人边界 ──────────────────────────────

def _level_minus_one(monkeypatch):
    """全员 level=-1（角色不在层级表里）：聊天确认照常建任务，不依赖老层级校验。"""
    from app.chat import api as chat_api

    monkeypatch.setattr(chat_api, '_todo_me', lambda actor: {
        'login': actor.username, 'name': actor.name, 'dept_id': 0, 'roles': [],
        'level': -1, 'is_admin': False})


def test_confirm_flat_dispatch_when_level_minus_one(client, acting, chat_db,
                                                    clean_env, monkeypatch):
    from sqlalchemy import text

    from app.chat import task_store
    from app.core.database import SessionLocalChat

    _level_minus_one(monkeypatch)
    cid = _group(client, acting)
    draft = _post_task(client, acting, cid)

    def chat_count():
        with SessionLocalChat() as db:
            return db.execute(text('select count(*) from ad_chat.chat_task')).scalar_one()

    assert chat_count() == 0
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['draft']['status'] == 'confirmed'
    assert body['task']['owner']['id'] == 'a'
    assert task_store.task_detail('a', body['task']['id'])['status'] == 'pending'
    assert chat_count() == 1


def test_confirm_writes_dispatch_event_and_assign_notice(client, acting, chat_db,
                                                         clean_env):
    from sqlalchemy import text

    from app.core.database import SessionLocalChat

    cid = _group(client, acting)
    draft = _post_task(client, acting, cid)
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'],
                    json={'patch': {'owner': {'id': 'b', 'name': '乙'}}})
    assert r.status_code == 200, r.text
    tid = r.json()['task']['id']
    with SessionLocalChat() as db:
        events = db.execute(text(
            'select action, to_status from ad_chat.chat_task_event '
            'where task_id = :t'), {'t': tid}).all()
        notices = db.execute(text(
            'select notice_type, recipient_login from ad_chat.chat_task_notice '
            'where task_id = :t'), {'t': tid}).all()
    assert ('dispatch', 'pending') in events
    assert ('assign', 'b') in notices


def test_cross_group_confirm_rejected(client, acting, chat_db, clean_env):
    acting('a', 'A')
    cid = client.post('/api/chat/conversations',
                      json={'name': '本群', 'members': ['b']}).json()['id']
    draft = _post_task(client, acting, cid)                         # a 发起
    acting('c')
    other = client.post('/api/chat/conversations',
                        json={'name': '外群', 'members': ['a']}).json()['id']
    assert other != cid
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'NOT_MEMBER'


def test_non_creator_confirm_rejected(client, acting, chat_db, clean_env):
    from sqlalchemy import text

    from app.core.database import SessionLocalChat

    cid = _group(client, acting)
    draft = _post_task(client, acting, cid)                         # a 发起
    acting('b')                                                     # b 是群成员，但没发起
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert r.status_code == 403
    # W91：确认权限从「只有发起人」放宽到「发起人或负责人」，其他人一律拒绝
    assert r.json()['detail']['code'] == 'NOT_PARTICIPANT'
    with SessionLocalChat() as db:
        assert db.execute(text('select count(*) from ad_chat.chat_task')).scalar_one() == 0
