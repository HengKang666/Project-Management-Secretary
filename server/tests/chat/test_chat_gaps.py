# -*- coding: utf-8 -*-
"""W112 验收：任务详情事件时间线 + 消息转任务接口。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import text

from app.chat.task_view import CST

ME = {'login': 'a', 'name': 'A'}


def _group(client, acting, members=('b', 'c')):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': '缺口群', 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _send(client, acting, cid, who, body):
    acting(who)
    return client.post('/api/chat/conversations/%d/messages' % cid,
                       json={'kind': 'text', 'body': {'text': body}})


def _drafts(client, cid):
    r = client.get('/api/chat/tasks/drafts', params={'conversation_id': cid})
    return r.json()['items']


def _draft_count():
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return db.execute(text('SELECT count(*) FROM ad_chat.chat_task_draft')).scalar_one()


def test_task_detail_has_events_timeline(client, acting, chat_db):
    from app.chat import task_store

    cid = _group(client, acting)
    task = task_store.create_task(ME, title='预算分析', owner_login='b', conversation_id=cid,
                                  due_at=datetime(2026, 12, 15, 18, 0, tzinfo=CST))
    task_store.accept_by_owner({'login': 'b', 'name': 'B'}, task['id'])
    _send(client, acting, cid, 'b', '周四给')          # 负责人改期 → reassign 事件

    acting('a', 'A')
    r = client.get('/api/chat/tasks/%d' % task['id'])
    assert r.status_code == 200, r.text
    events = r.json()['events']
    actions = [e['action'] for e in events]
    assert actions[0] == 'dispatch'
    assert 'reassign' in actions
    assert any(e['action'] == 'note' and (e.get('payload') or {}).get('action') == 'accept'
               for e in events), events
    # 升序
    times = [e['created_at'] for e in events]
    assert times == sorted(times)
    # 每条字段齐
    for e in events:
        for k in ('action', 'actor_login', 'actor_name', 'from_status', 'to_status',
                  'content', 'created_at', 'payload'):
            assert k in e, (k, e)


def test_message_to_task_creates_draft_and_is_idempotent(client, acting, chat_db):
    cid = _group(client, acting)
    _send(client, acting, cid, 'a', '下周一前把预算分析发我')
    confirmed = _drafts(client, cid)[-1]
    assert client.post('/api/chat/tasks/%d/confirm' % confirmed['id'],
                       json={}).status_code == 200

    msg = _send(client, acting, cid, 'a', '下周一前把预算分析发我（补充口径）').json()
    before = _draft_count()
    acting('a', 'A')
    r = client.post('/api/chat/messages/%d/to_task' % msg['id'])
    assert r.status_code in (200, 201), r.text
    draft = r.json()['draft']
    assert draft['message_id'] == msg['id']
    assert _draft_count() == before + 1

    again = client.post('/api/chat/messages/%d/to_task' % msg['id'])
    assert again.status_code in (200, 201)
    assert again.json()['draft']['id'] == draft['id']
    assert _draft_count() == before + 1


def test_message_to_task_chitchat_422(client, acting, chat_db):
    cid = _group(client, acting)
    msg = _send(client, acting, cid, 'b', '哈哈哈今天天气不错').json()
    acting('b', 'B')
    r = client.post('/api/chat/messages/%d/to_task' % msg['id'])
    assert r.status_code == 422, r.text
    assert r.json()['detail']['code'] == 'NOT_A_TASK'
    assert r.json()['detail']['message']


def test_message_to_task_non_member_403(client, acting, chat_db):
    cid = _group(client, acting)
    msg = _send(client, acting, cid, 'b', '下周一前把预算分析发我').json()
    acting('d', 'D')                                   # 不在群里
    r = client.post('/api/chat/messages/%d/to_task' % msg['id'])
    assert r.status_code == 403, r.text


def test_message_to_task_schedules_advice(client, acting, chat_db, monkeypatch):
    """W114：人工转任务也要触发建议回填（与自动识别同一处调度）。"""
    import time

    from app.chat import draft_advice as da

    real = _REAL_SCHEDULE
    calls = []

    def spy(draft, text, logins):
        calls.append({'draft_id': draft['id'], 'text': text, 'logins': list(logins or [])})
        real(draft, text, logins)

    monkeypatch.setattr(da, 'schedule', spy)

    cid = _group(client, acting)
    _send(client, acting, cid, 'a', '下周一前把预算结算说明整理发我')
    confirmed = _drafts(client, cid)[-1]
    assert client.post('/api/chat/tasks/%d/confirm' % confirmed['id'],
                       json={}).status_code == 200
    msg = _send(client, acting, cid, 'a', '下周一前把预算结算说明整理发我（补充）').json()
    acting('a', 'A')
    r = client.post('/api/chat/messages/%d/to_task' % msg['id'])
    assert r.status_code in (200, 201), r.text
    draft_id = r.json()['draft']['id']
    called = [c['draft_id'] for c in calls]
    assert called.count(draft_id) == 1, called      # 人工转出的那张草稿被调度了一次

    deadline = time.monotonic() + 3
    keys = set()
    while time.monotonic() < deadline:
        d = db_draft(draft_id)
        keys = set((d.get('payload') or {}).get('advice') or {})
        if {'steps', 'basis', 'risks', 'missing'} <= keys:
            break
        time.sleep(0.05)
    assert {'steps', 'basis', 'risks', 'missing'} <= keys, keys


def db_draft(draft_id):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        row = db.execute(text('SELECT payload FROM ad_chat.chat_task_draft WHERE id = :i'),
                         {'i': int(draft_id)}).scalar()
    return {'payload': row or {}}


_REAL_SCHEDULE = None


def setup_module(module):
    from app.chat import draft_advice as da

    global _REAL_SCHEDULE
    _REAL_SCHEDULE = da.schedule
