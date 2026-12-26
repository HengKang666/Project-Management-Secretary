# -*- coding: utf-8 -*-
"""W78 验收：逾期原群问一句 / 状态变化回原群 / 同群同一件事判重。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（需 TEST_DATABASE_URL=ad_new_test）
"""
from __future__ import annotations

from sqlalchemy import text

ME = {'login': 'a', 'name': 'A'}
SENTENCE = '下周一前把三季度预算执行分析发我，数据口径按上次那张表。'


def _group(client, acting, name='通知群', members=('b',)):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': name, 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _send(client, acting, cid, text_body):
    acting('a')
    r = client.post('/api/chat/conversations/%d/messages' % cid,
                    json={'kind': 'text', 'body': {'text': text_body}})
    assert r.status_code == 201, r.text
    return r.json()


def _pending_draft(client, acting, cid):
    acting('a')
    r = client.get('/api/chat/tasks/drafts',
                   params={'conversation_id': cid, 'status': 'pending'})
    assert r.status_code == 200, r.text
    return r.json()['items'][-1] if r.json()['items'] else None


def _system_texts(cid):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        rows = db.execute(text(
            "select body from ad_chat.chat_message where conversation_id = :c "
            "and kind = 'system' order by id"), {'c': cid}).scalars().all()
    return [str(x) for x in rows]


def test_overdue_asks_origin_group_once_per_day(client, acting, chat_db):
    from app.chat import jobs, task_store

    cid = _group(client, acting)
    task = task_store.create_task(ME, title='预算分析', owner_login='a',
                                  conversation_id=cid, due_days=-1)
    first = jobs.sweep()
    assert first['scanned'] >= 1 and first['asked'] == 1
    texts = _system_texts(cid)
    assert sum(1 for t in texts if '今天到期，还需要吗' in t) == 1, texts

    second = jobs.sweep()
    assert second['asked'] == 0
    assert sum(1 for t in _system_texts(cid) if '今天到期，还需要吗' in t) == 1

    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        n = db.execute(text("select count(*) from ad_chat.chat_task_notice "
                            "where dedupe_key like 'overdue:%' "
                            "and task_id = :i"), {'i': task['id']}).scalar_one()
    assert n == 1


def test_confirm_posts_status_message_once(client, acting, chat_db):
    cid = _group(client, acting)
    _send(client, acting, cid, SENTENCE)
    draft = _pending_draft(client, acting, cid)
    assert draft is not None
    r1 = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    r2 = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert r1.status_code == 200 and r2.status_code == 200
    texts = _system_texts(cid)
    hits = [t for t in texts if '任务已确认' in t]
    assert len(hits) == 1, texts
    assert r1.json()['task']['title'] in hits[0]


def test_receipt_posts_close_message_once(client, acting, chat_db):
    from app.chat import task_store

    cid = _group(client, acting)
    task = task_store.create_task(ME, title='资金盘子说明', owner_login='a',
                                  conversation_id=cid, due_days=1)
    acting('a')
    r = client.post('/api/chat/tasks/%d/receipt' % task['id'], json={'text': '已发群里'})
    assert r.status_code == 200, r.text
    again = client.post('/api/chat/tasks/%d/receipt' % task['id'], json={})
    assert again.status_code == 409
    texts = _system_texts(cid)
    assert sum(1 for t in texts if '已回执并关闭' in t) == 1, texts


def test_same_matter_merges_into_note_not_new_draft(client, acting, chat_db):
    from app.core.database import SessionLocalChat

    cid = _group(client, acting)
    _send(client, acting, cid, SENTENCE)
    draft = _pending_draft(client, acting, cid)
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert r.status_code == 200, r.text
    tid = r.json()['task']['id']

    _send(client, acting, cid, '另外要带附表')
    assert _pending_draft(client, acting, cid) is None, '补充句不该再建草稿'

    with SessionLocalChat() as db:
        tasks = db.execute(text('select count(*) from ad_chat.chat_task')).scalar_one()
        drafts = db.execute(text('select count(*) from ad_chat.chat_task_draft')).scalar_one()
        note = db.execute(text(
            "select content, payload->>'text' from ad_chat.chat_task_event "
            "where task_id = :i and action = 'note' "
            "and payload->>'source' = 'intake'"), {'i': tid}).first()
    assert tasks == 1
    assert drafts == 1                       # 只有第一句那条已确认草稿
    assert note is not None and '另外要带附表' in str(note[0])
    assert note[1] == '另外要带附表'
