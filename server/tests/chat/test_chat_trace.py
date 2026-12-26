# -*- coding: utf-8 -*-
"""W118 验收：3.6「查了什么」留痕（note 事件 payload.source='advice'）。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

from sqlalchemy import text


def _group(client, acting, members=('b',)):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': '留痕群', 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _send(client, acting, cid, body):
    acting('a', 'A')
    return client.post('/api/chat/conversations/%d/messages' % cid,
                       json={'kind': 'text', 'body': {'text': body}})


def _pending_draft(cid):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        row = db.execute(text(
            "SELECT id, payload FROM ad_chat.chat_task_draft WHERE conversation_id = :c "
            "AND status = 'pending' ORDER BY id DESC LIMIT 1"), {'c': cid}).mappings().first()
    return dict(row) if row else None


def _set_draft_advice(draft_id, advice):
    import json

    from app.core.database import SessionLocalChat

    with SessionLocalChat.begin() as db:
        row = db.execute(text('SELECT payload FROM ad_chat.chat_task_draft WHERE id = :i'),
                         {'i': int(draft_id)}).scalar()
        payload = dict(row or {})
        payload['advice'] = advice
        db.execute(text('UPDATE ad_chat.chat_task_draft SET payload = CAST(:p AS jsonb) '
                        'WHERE id = :i'),
                   {'p': json.dumps(payload, ensure_ascii=False), 'i': int(draft_id)})


def _advice_events(task_id):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        rows = db.execute(text(
            "SELECT id, payload FROM ad_chat.chat_task_event WHERE task_id = :t "
            "AND action = 'note' AND payload->>'source' = 'advice' ORDER BY id"),
            {'t': int(task_id)}).mappings().all()
    return [dict(r) for r in rows]


def _advice(docs):
    return {'steps': ['先确认口径'], 'basis': ['原话：下周一前'], 'risks': ['可能过期'],
            'missing': [], 'sources': [], 'generic': not docs,
            'trace': {'engine': 'model' if docs else 'template', 'elapsed_ms': 37,
                      'documents': docs, 'tools': []}}


def test_trace_event_has_documents(client, acting, chat_db):
    cid = _group(client, acting)
    _send(client, acting, cid, '下周一前把预算分析发我')
    draft = _pending_draft(cid)
    doc = {'id': 12, 'title': '预算管理办法', 'score': 0.87, 'match': 'vector'}
    _set_draft_advice(draft['id'], _advice([doc]))
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert r.status_code == 200, r.text
    tid = r.json()['task']['id']

    events = _advice_events(tid)
    assert len(events) == 1
    payload = events[0]['payload']
    assert payload['engine'] == 'model'
    assert payload['elapsed_ms'] == 37
    assert payload['documents'][0]['id'] == 12
    assert payload['documents'][0]['title'] == '预算管理办法'
    assert payload['documents'][0]['score'] == 0.87


def test_trace_event_without_documents(client, acting, chat_db):
    cid = _group(client, acting)
    _send(client, acting, cid, '下周一前把台账整理发我')
    draft = _pending_draft(cid)
    _set_draft_advice(draft['id'], _advice([]))
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert r.status_code == 200, r.text
    payload = _advice_events(r.json()['task']['id'])[0]['payload']
    assert payload['documents'] == []
    assert payload['engine'] == 'template'


def test_async_backfill_updates_the_same_single_event(client, acting, chat_db):
    from app.chat import draft_advice

    cid = _group(client, acting)
    _send(client, acting, cid, '下周一前把结算说明整理发我')
    draft = _pending_draft(cid)
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})   # 建议还没生成
    assert r.status_code == 200, r.text
    tid = r.json()['task']['id']
    before = _advice_events(tid)
    assert len(before) == 1 and before[0]['payload']['engine'] == 'pending'

    doc = {'id': 7, 'title': '结算管理办法', 'score': 0.66, 'match': 'keyword'}
    draft_advice._fill(draft['id'], _advice([doc]))       # 模拟后台回填完成

    after = _advice_events(tid)
    assert len(after) == 1                                # 还是同一条，没有重复插
    assert after[0]['id'] == before[0]['id']
    assert after[0]['payload']['engine'] == 'model'
    assert after[0]['payload']['documents'][0]['id'] == 7
