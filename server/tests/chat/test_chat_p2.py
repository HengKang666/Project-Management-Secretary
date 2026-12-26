# -*- coding: utf-8 -*-
"""W117 验收：任务详情对发起人隐藏执行建议 + 单独的建议接口。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

from datetime import datetime, timedelta

from app.chat.task_view import CST

ME = {'login': 'a', 'name': 'A'}
ADVICE = {'steps': ['先确认口径', '汇总数据', '出一页结论'],
          'basis': ['原话：下周一前'], 'risks': ['口径可能过期'], 'missing': []}


def _group(client, acting, members=('b', 'c')):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': 'P2群', 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _task(cid, owner='b'):
    from app.chat import task_store

    return task_store.create_task(ME, title='预算分析', owner_login=owner,
                                  owner_name=owner.upper(), conversation_id=cid,
                                  due_at=datetime.now(CST) + timedelta(days=1),
                                  advice_json=ADVICE)


def test_creator_detail_hides_advice_but_advice_api_returns_it(client, acting, chat_db):
    cid = _group(client, acting)
    task = _task(cid)
    acting('a', 'A')                                   # 发起人
    detail = client.get('/api/chat/tasks/%d' % task['id'])
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body['advice'] is None
    assert body['advice_visible'] is False

    r = client.get('/api/chat/tasks/%d/advice' % task['id'])
    assert r.status_code == 200, r.text
    assert r.json()['advice_visible'] is True
    assert r.json()['ready'] is True
    assert r.json()['advice']['steps'][0] == '先确认口径'


def test_owner_detail_keeps_advice(client, acting, chat_db):
    cid = _group(client, acting)
    task = _task(cid)
    acting('b', 'B')                                   # 负责人
    body = client.get('/api/chat/tasks/%d' % task['id']).json()
    assert body['advice_visible'] is True
    assert body['advice']['steps'] == ADVICE['steps']


def test_third_party_cannot_read_advice(client, acting, chat_db):
    cid = _group(client, acting)
    task = _task(cid)
    acting('c', 'C')                                   # 群里第三人
    assert client.get('/api/chat/tasks/%d' % task['id']).status_code == 403
    r = client.get('/api/chat/tasks/%d/advice' % task['id'])
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'TODO_FORBIDDEN'
