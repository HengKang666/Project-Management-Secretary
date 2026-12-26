# -*- coding: utf-8 -*-
"""T7 验收：我的待办、我发出的、回执闭环、催办。

跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

import pytest
from sqlalchemy import func, select


def _me(login='a'):
    return {'login': login, 'name': login.upper(), 'dept_id': 0, 'roles': [],
            'level': 2, 'is_admin': False}


def _task(conv_id=None, owner='a', creator='a', due_days=None, title='任务'):
    from app.chat import task_store as store

    return store.create_task(_me(creator), title=title, owner_login=owner,
                             conversation_id=conv_id, due_days=due_days)


def _group(client, acting, name='待办群', members=('b',)):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': name, 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _post(client, acting, cid, who, text):
    acting(who)
    r = client.post('/api/chat/conversations/%d/messages' % cid,
                    json={'kind': 'text', 'body': {'text': text}})
    assert r.status_code == 201, r.text
    return r.json()


def test_my_todo_order_and_overdue(client, acting, chat_db):
    cid = _group(client, acting)
    _task(cid, owner='a', title='明天到期', due_days=1)
    _task(cid, owner='a', title='昨天到期', due_days=-1)
    _task(cid, owner='a', title='无截止', due_days=None)
    acting('a')
    items = client.get('/api/chat/todo/my').json()['items']
    assert [x['title'] for x in items] == ['昨天到期', '明天到期', '无截止']
    assert [x['overdue'] for x in items] == [True, False, False]


def test_sent_is_readonly_and_receipt_forbidden(client, acting, chat_db):
    cid = _group(client, acting)
    task = _task(cid, owner='b', creator='a')
    acting('a')
    sent = client.get('/api/chat/todo/sent').json()['items']
    assert sent and all(x['readonly'] is True for x in sent)
    acting('c')
    r = client.post('/api/chat/tasks/%d/receipt' % task['id'], json={'text': '好了'})
    assert r.status_code == 403


def test_receipt_closes_and_writes_system_message(client, acting, chat_db):
    from app.chat import task_store as store

    cid = _group(client, acting)
    _post(client, acting, cid, 'a', '收到')
    task = _task(cid, owner='a', creator='b')
    acting('a')
    before = client.get('/api/chat/todo/my').json()['items']
    assert any(x['id'] == task['id'] for x in before)
    r = client.post('/api/chat/tasks/%d/receipt' % task['id'], json={'text': '好了'})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['task']['status'] == 'closed'
    assert body['message']['kind'] == 'system'
    after = client.get('/api/chat/todo/my').json()['items']
    assert not any(x['id'] == task['id'] for x in after)
    msgs = client.get('/api/chat/conversations/%d/messages' % cid).json()['items']
    assert any(m['kind'] == 'system' and '已回执并关闭' in str(m['body']) for m in msgs)
    assert len(msgs) >= 2
    assert store.task_detail('a', task['id'])['close_reason'] == 'receipt'


def test_urge_once_per_24h(client, acting, chat_db):
    from sqlalchemy import text

    from app.core.database import SessionLocalChat

    cid = _group(client, acting)
    task = _task(cid, owner='b', creator='a')
    acting('a')
    r = client.post('/api/chat/tasks/%d/urge' % task['id'], json={'text': '尽快'})
    assert r.status_code == 200, r.text
    assert r.json()['notice_id'] > 0
    msgs = client.get('/api/chat/conversations/%d/messages' % cid).json()['items']
    assert any(m['kind'] == 'system' and '催办' in str(m['body']) for m in msgs)
    with SessionLocalChat() as db:
        n = db.execute(text(
            "select count(*) from ad_chat.chat_task_notice "
            "where notice_type='urge' and task_id=:t"), {'t': task['id']}).scalar_one()
        ev = db.execute(text(
            "select count(*) from ad_chat.chat_task_event "
            "where action='urge' and task_id=:t"), {'t': task['id']}).scalar_one()
    assert n == 1
    assert ev == 1
    again = client.post('/api/chat/tasks/%d/urge' % task['id'], json={})
    assert again.status_code == 409
    assert again.json()['detail']['code'] == 'URGE_TOO_SOON'


def test_receipt_by_saying_hao_le(client, acting, chat_db):
    cid = _group(client, acting)
    task = _task(cid, owner='a', creator='b')
    _post(client, acting, cid, 'a', '好了')
    acting('a')
    from app.chat import task_store as store

    assert store.task_detail('a', task['id'])['status'] == 'closed'
    msgs = client.get('/api/chat/conversations/%d/messages' % cid).json()['items']
    assert any(m['kind'] == 'system' and '已回执并关闭' in str(m['body']) for m in msgs)
