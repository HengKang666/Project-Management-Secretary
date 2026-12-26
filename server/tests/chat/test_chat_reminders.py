# -*- coding: utf-8 -*-
"""T7 验收：主动提醒（私聊、三条触发、一天一条、回执即停）。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import text

from app.chat.task_view import CST

ME = {'login': 'a', 'name': 'A'}
TODAY = datetime(2026, 12, 11, 10, 0, tzinfo=CST)


def _group(client, acting, name='提醒群', members=('b',)):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': name, 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _task(title, due, conv_id=None, owner='a'):
    from app.chat import task_store

    return task_store.create_task(ME, title=title, owner_login=owner,
                                  conversation_id=conv_id, due_at=due)


def _dm_messages(owner='a'):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        conv = db.execute(text(
            "SELECT c.id FROM ad_chat.chat_conversation c "
            "JOIN ad_chat.chat_member m ON m.conversation_id = c.id "
            "WHERE c.kind = 'dm' AND m.login = :o AND c.deleted_flag = 0 "
            "AND EXISTS (SELECT 1 FROM ad_chat.chat_member s "
            "            WHERE s.conversation_id = c.id AND s.login = 'secretary')"),
            {'o': owner}).scalar()
        if conv is None:
            return []
        return [str(x) for x in db.execute(text(
            'SELECT body FROM ad_chat.chat_message WHERE conversation_id = :c ORDER BY id'),
            {'c': conv}).scalars().all()]


def _all_messages(conv_id):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return db.execute(text('SELECT count(*) FROM ad_chat.chat_message '
                               'WHERE conversation_id = :c'), {'c': conv_id}).scalar_one()


def test_tomorrow_due_reminds_once_per_day(chat_db):
    from app.chat import remind

    _task('预算分析', datetime(2026, 12, 12, 18, 0, tzinfo=CST))
    first = remind.sweep(TODAY)
    assert first['sent'] == 1, first
    msgs = _dm_messages()
    assert len(msgs) == 1 and '预算分析' in msgs[0] and '明天' in msgs[0]
    second = remind.sweep(TODAY + timedelta(hours=2))
    assert second['sent'] == 0
    assert len(_dm_messages()) == 1


def test_today_after_nine_and_independent_tasks(chat_db):
    from app.chat import remind

    _task('今天到期', datetime(2026, 12, 11, 18, 0, tzinfo=CST))
    _task('明天到期', datetime(2026, 12, 12, 9, 0, tzinfo=CST))
    res = remind.sweep(TODAY)
    assert res['sent'] == 2, res
    assert len(_dm_messages()) == 2
    assert remind.sweep(TODAY + timedelta(minutes=30))['sent'] == 0

def test_today_before_nine_does_not_remind(chat_db):
    from app.chat import remind

    _task('今天晚些到期', datetime(2026, 12, 11, 23, 0, tzinfo=CST))
    early = datetime(2026, 12, 11, 8, 0, tzinfo=CST)
    assert remind.sweep(early)['sent'] == 0
    assert remind.sweep(datetime(2026, 12, 11, 9, 1, tzinfo=CST))['sent'] == 1


def test_overdue_at_most_once_per_24h(chat_db):
    from app.chat import remind

    _task('逾期任务', datetime(2026, 12, 10, 18, 0, tzinfo=CST))
    assert remind.sweep(TODAY)['sent'] == 1
    assert remind.sweep(TODAY + timedelta(hours=1))['sent'] == 0
    assert len(_dm_messages()) == 1
    # 次日同一时刻（满 24h）后才允许再发
    assert remind.sweep(TODAY + timedelta(hours=23))['sent'] == 0
    assert remind.sweep(TODAY + timedelta(hours=25))['sent'] == 1
    assert len(_dm_messages()) == 2


def test_receipt_stops_reminders(chat_db):
    from app.chat import remind, task_store

    t = _task('要回执的任务', datetime(2026, 12, 12, 18, 0, tzinfo=CST))
    assert remind.sweep(TODAY)['sent'] == 1
    task_store.close_by_receipt(ME, t['id'], text='好了')
    assert remind.sweep(TODAY + timedelta(days=1))['sent'] == 0
    assert len(_dm_messages()) == 1


def test_reminder_only_private_never_group(client, acting, chat_db):
    from app.chat import remind
    from app.core.database import SessionLocalChat

    cid = _group(client, acting)
    acting('a')
    client.post('/api/chat/conversations/%d/messages' % cid,
                json={'kind': 'text', 'body': {'text': '群里普通一条'}})
    group_before = _all_messages(cid)
    _task('群来源任务', datetime(2026, 12, 12, 18, 0, tzinfo=CST), conv_id=cid)
    assert remind.sweep(TODAY)['sent'] == 1
    assert _all_messages(cid) == group_before        # 群里一条没多
    assert len(_dm_messages()) == 1                  # 只进私聊
    with SessionLocalChat() as db:
        n = db.execute(text("SELECT count(*) FROM ad_chat.chat_task_notice "
                            "WHERE dedupe_key LIKE 'remind:%'")).scalar_one()
        other = db.execute(text("SELECT count(*) FROM ad_chat.chat_task_notice "
                                "WHERE dedupe_key NOT LIKE 'remind:%'")).scalar_one()
    assert n == 1
    assert other == 1                                # 只有建任务时的 assign 账本
