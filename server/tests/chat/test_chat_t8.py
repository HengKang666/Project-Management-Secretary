# -*- coding: utf-8 -*-
"""T8 验收（v0.2）：around_message_id 上下文、软删 404、跨群 403、任务 source_message_id。

跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations


def _group(client, acting, name='溯源群', members=('b',)):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': name, 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _post(client, acting, cid, text, who='a'):
    acting(who)
    r = client.post('/api/chat/conversations/%d/messages' % cid,
                    json={'kind': 'text', 'body': {'text': text}})
    assert r.status_code == 201, r.text
    return r.json()


def test_around_message_id_returns_context(client, acting, chat_db):
    _group(client, acting, name='预热群')
    _post(client, acting, 1, '预热消息')
    cid = _group(client, acting, name='A群')
    for i in range(1, 11):
        _post(client, acting, cid, '第%d条' % i)
    acting('a')
    r = client.get('/api/chat/conversations/%d/messages' % cid,
                   params={'around_message_id': 11, 'limit': 20})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data['hit_message_id'] == 11
    assert data['hit_seq'] == 10
    assert [m['seq'] for m in data['items']] == list(range(1, 11))


def test_around_deleted_message_404(client, acting, chat_db):
    from app.core.database import chat_engine

    cid = _group(client, acting)
    for i in range(1, 4):
        _post(client, acting, cid, '消息%d' % i)
    with chat_engine.begin() as c:
        c.exec_driver_sql("update ad_chat.chat_message set deleted_flag = 1 "
                          "where conversation_id = %d and seq = 2" % cid)
    acting('a')
    r = client.get('/api/chat/conversations/%d/messages' % cid,
                   params={'around_message_id': 2})
    assert r.status_code == 404
    assert r.json()['detail']['code'] == 'MSG_NOT_FOUND'


def test_around_message_from_other_conversation_403(client, acting, chat_db):
    cid = _group(client, acting, name='A群')
    for i in range(1, 4):
        _post(client, acting, cid, 'A%d' % i)
    other = _group(client, acting, name='B群')
    for i in range(1, 13):
        _post(client, acting, other, 'B%d' % i)
    acting('a')
    r = client.get('/api/chat/conversations/%d/messages' % cid,
                   params={'around_message_id': 15})
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'NOT_MEMBER'


def test_my_todo_exposes_source_message_id(client, acting, chat_db, monkeypatch):
    from app.chat import task_store as store

    first = _group(client, acting, name='预热群')
    _post(client, acting, first, '预热消息')
    cid = _group(client, acting, name='任务群')
    for i in range(1, 11):
        _post(client, acting, cid, '第%d条' % i)
    me = {'login': 'a', 'name': 'A'}
    task = store.create_task(me, title='分析', owner_login='a', conversation_id=cid,
                             message_id=11)
    old = store.create_task(me, title='老任务', owner_login='a')
    acting('a')
    items = client.get('/api/chat/todo/my').json()['items']
    by_id = {x['id']: x for x in items}
    assert by_id[task['id']]['source_message_id'] == 11
    assert by_id[old['id']]['source_message_id'] is None
