# -*- coding: utf-8 -*-
"""T8 验收：负责人回一句话改期（原群 / 私聊、幂等、认不准不动）。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import text

from app.chat.task_view import CST

ME = {'login': 'a', 'name': 'A'}


def _group(client, acting, name='改期群', members=('b',)):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': name, 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _task(cid, title='预算分析', due=None, owner='b'):
    from app.chat import task_store

    return task_store.create_task(ME, title=title, owner_login=owner,
                                  conversation_id=cid, due_at=due)


def _send_as(client, acting, cid, login, body):
    acting(login)
    r = client.post('/api/chat/conversations/%d/messages' % cid,
                    json={'kind': 'text', 'body': {'text': body}})
    assert r.status_code == 201, r.text
    return r.json()


def _row(tid):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return dict(db.execute(text('SELECT * FROM ad_chat.chat_task WHERE id = :i'),
                               {'i': int(tid)}).mappings().one())


def _events(tid):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return db.execute(text(
            "SELECT action, payload FROM ad_chat.chat_task_event "
            "WHERE task_id = :i ORDER BY id"), {'i': int(tid)}).mappings().all()


def _system_texts(cid):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return [str(x) for x in db.execute(text(
            "SELECT body FROM ad_chat.chat_message WHERE conversation_id = :c "
            "AND kind = 'system' ORDER BY id"), {'c': cid}).scalars().all()]


def _counts():
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return {'tasks': db.execute(text('SELECT count(*) FROM ad_chat.chat_task')).scalar_one(),
                'drafts': db.execute(text(
                    'SELECT count(*) FROM ad_chat.chat_task_draft')).scalar_one()}


def test_owner_reply_reschedules_and_notifies_group(client, acting, chat_db):
    cid = _group(client, acting)
    task = _task(cid, due=datetime(2026, 12, 15, 18, 0, tzinfo=CST))

    _send_as(client, acting, cid, 'b', '周四给')

    row = _row(task['id'])
    assert row['due_at'] is not None
    # 下一个周四（今天 2026-12-11 周五 → 2026-12-17）
    assert row['status'] == 'pending'                      # 只改期，不动状态
    from app.chat import intake

    expect = datetime.fromisoformat(intake._due_iso('周四给', now=datetime.now(CST)))
    assert row['due_at'] == expect
    assert (row['due_at'] - datetime.now(CST)).days in (0, 1, 2, 3, 4, 5, 6)

    events = [e for e in _events(task['id']) if e['action'] == 'reassign']
    assert len(events) == 1
    payload = events[0]['payload']
    assert payload['old_due'] and payload['new_due'] and payload['text'] == '周四给'

    texts = _system_texts(cid)
    hits = [x for x in texts if '期限改到' in x]
    assert len(hits) == 1, texts
    assert task['title'] in hits[0]
    assert _counts() == {'tasks': 1, 'drafts': 0}          # 没新建任务/草稿


def test_same_reply_again_is_idempotent(client, acting, chat_db):
    cid = _group(client, acting)
    task = _task(cid, due=datetime(2026, 12, 15, 18, 0, tzinfo=CST))

    _send_as(client, acting, cid, 'b', '周四给')
    first = _row(task['id'])['due_at']
    _send_as(client, acting, cid, 'b', '周四给')
    again = _row(task['id'])['due_at']

    assert again == first
    assert len([e for e in _events(task['id']) if e['action'] == 'reassign']) == 1
    assert len([x for x in _system_texts(cid) if '期限改到' in x]) == 1


def test_weekday_with_clock_parses_to_date_time(client, acting, chat_db):
    cid = _group(client, acting)
    task = _task(cid, due=datetime(2026, 12, 15, 18, 0, tzinfo=CST))

    _send_as(client, acting, cid, 'b', '下周一 18:00 前给')

    row = _row(task['id'])
    # 「下周一」按自然周算 = 本周一 + 7 天（与今天星期几无关，别写死日期）
    today = datetime.now(CST)
    expected = (today - timedelta(days=today.weekday())).date() + timedelta(days=7)
    assert row['due_at'].weekday() == 0                     # 周一
    assert (row['due_at'].hour, row['due_at'].minute) == (18, 0)
    assert row['due_at'].date() == expected, (row['due_at'], expected)


def test_plain_ack_does_not_reschedule(client, acting, chat_db):
    cid = _group(client, acting)
    old = datetime(2026, 12, 15, 18, 0, tzinfo=CST)
    task = _task(cid, due=old)

    _send_as(client, acting, cid, 'b', '好的')
    _send_as(client, acting, cid, 'b', '收到')

    row = _row(task['id'])
    assert row['due_at'] == old and row['status'] == 'pending'
    assert [e for e in _events(task['id']) if e['action'] == 'reassign'] == []
    assert [x for x in _system_texts(cid) if '期限改到' in x] == []


def test_two_open_tasks_changes_the_latest_urged(client, acting, chat_db):
    """规则：多件在办时，按最近一条催办/提醒对应的那件改。"""
    from app.chat import task_store

    cid = _group(client, acting)
    older = _task(cid, title='结算说明', due=datetime(2026, 12, 14, 18, 0, tzinfo=CST))
    newer = _task(cid, title='预算分析', due=datetime(2026, 12, 15, 18, 0, tzinfo=CST))
    assert older['id'] != newer['id']
    task_store.urge(ME, older['id'], '催一下结算说明')
    urged_due = _row(older['id'])['due_at']
    other_due = _row(newer['id'])['due_at']

    _send_as(client, acting, cid, 'b', '周四给')

    assert _row(older['id'])['due_at'] != urged_due      # 被催过的那件改期
    assert _row(newer['id'])['due_at'] == other_due      # 另一件不动
    assert len([x for x in _system_texts(cid) if '期限改到' in x]) == 1


def test_creator_reply_does_not_reschedule(client, acting, chat_db):
    """只有负责人能改自己那件；发起人随口说「周四给」不动任务。"""
    cid = _group(client, acting)
    old = datetime(2026, 12, 15, 18, 0, tzinfo=CST)
    task = _task(cid, due=old)

    _send_as(client, acting, cid, 'a', '周四给')

    assert _row(task['id'])['due_at'] == old


def test_parse_rules():
    """认不准不动：短回话+时间才认；长句/无时间/日常说法都当普通消息。"""
    from datetime import datetime

    from app.chat import intake

    now = datetime(2026, 12, 11, 10, 0, tzinfo=CST)      # 周五
    assert intake.parse_reschedule('周四给', now=now)['due'].startswith('2026-12-17T18:00')
    assert intake.parse_reschedule('好的，周四给你', now=now)['due'].startswith('2026-12-17')
    assert intake.parse_reschedule('延期到下周一', now=now)['due'].startswith('2026-12-14')
    # 周四当天过了交付时间 → 说的是下周四
    late = datetime(2026, 12, 17, 19, 0, tzinfo=CST)
    assert intake.parse_reschedule('周四给', now=late)['due'].startswith('2026-12-24')
    for plain in ('好的', '收到', '做完了', '嗯嗯', '把周四的表发我', '这个周报要按新口径重做一遍'):
        assert intake.parse_reschedule(plain, now=now) is None, plain


def test_dm_reply_reschedules_group_task(client, acting, chat_db):
    """私聊里回一句同样能改：按本人名下最近被提醒的那件。"""
    cid = _group(client, acting)
    task = _task(cid, due=datetime(2026, 12, 15, 18, 0, tzinfo=CST))

    acting('b', 'B')
    r = client.get('/api/chat/secretary')
    assert r.status_code == 200, r.text
    dm_id = r.json()['id']

    _send_as(client, acting, dm_id, 'b', '周四给')

    row = _row(task['id'])
    assert row['due_at'] != datetime(2026, 12, 15, 18, 0, tzinfo=CST)
    assert row['due_at'].weekday() == 3
