# -*- coding: utf-8 -*-
"""W109 / 质检 P0 修复验收：记忆默认截止、催办 24h 滚动、改期私聊、来源标记、隔天文案。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import text

from app.chat.task_view import CST

ME = {'login': 'a', 'name': 'A'}


def _group(client, acting, members=('b',)):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': 'P0群', 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _drafts(client, cid):
    r = client.get('/api/chat/tasks/drafts', params={'conversation_id': cid, 'status': 'pending'})
    return r.json()['items']


def _send(client, acting, cid, who, body):
    acting(who)
    return client.post('/api/chat/conversations/%d/messages' % cid,
                       json={'kind': 'text', 'body': {'text': body}})


# ── P0-1 记忆默认截止 ──────────────────────────────────────────

def test_default_due_from_memory(client, acting, chat_db, monkeypatch):
    from app.chat import memory_store

    monkeypatch.setattr(memory_store, 'list_mine',
                        lambda login, limit=200: [{'id': 7, 'type': 'preference',
                                                   'text': '以后周报都周五下午发',
                                                   'created_at': None}])
    cid = _group(client, acting)
    _send(client, acting, cid, 'b', '写一下这周周报')
    draft = _drafts(client, cid)[-1]
    payload = draft['payload']
    due = datetime.fromisoformat(payload['due'])
    assert payload['due_from_memory'] is True
    assert payload['memory_id'] == 7
    assert due.weekday() == 4 and (due.hour, due.minute) == (17, 0)


def test_no_memory_keeps_default(client, acting, chat_db, monkeypatch):
    from app.chat import memory_store

    monkeypatch.setattr(memory_store, 'list_mine', lambda login, limit=200: [])
    cid = _group(client, acting)
    _send(client, acting, cid, 'b', '写一下这周周报')
    payload = _drafts(client, cid)[-1]['payload']
    assert payload.get('due_from_memory') is None
    assert payload.get('due') != datetime(2026, 12, 11, 17, 0, tzinfo=CST).isoformat()


# ── P0-2 催办 24 小时滚动窗口 ──────────────────────────────────

def _system_texts(cid):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return [str(x) for x in db.execute(text(
            "SELECT body FROM ad_chat.chat_message WHERE conversation_id = :c "
            "AND kind = 'system' ORDER BY id"), {'c': cid}).scalars().all()]


def test_overdue_rolling_24h_window(client, acting, chat_db):
    from app.chat import jobs, task_store

    cid = _group(client, acting)
    task_store.create_task(ME, title='跨午夜任务', owner_login='a', conversation_id=cid,
                           due_at=datetime(2026, 12, 11, 18, 0, tzinfo=CST))
    t1 = datetime(2026, 12, 11, 23, 59, tzinfo=CST)
    assert jobs.sweep(t1)['asked'] == 1
    first = _system_texts(cid)[-1]

    t2 = datetime(2026, 12, 12, 0, 1, tzinfo=CST)          # 跨了自然日，但只差 2 分钟
    assert jobs.sweep(t2)['asked'] == 0
    assert len(_system_texts(cid)) == 1

    t3 = datetime(2026, 12, 12, 23, 59, tzinfo=CST)        # 满 24 小时
    assert jobs.sweep(t3)['asked'] == 1
    texts = _system_texts(cid)
    assert len(texts) == 2
    assert texts[-1] != first                              # 隔天文案不是原文照抄


# ── P0-3 改期后给发起人私聊 ────────────────────────────────────

def _dm_texts(login):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        conv = db.execute(text(
            "SELECT c.id FROM ad_chat.chat_conversation c "
            "JOIN ad_chat.chat_member m ON m.conversation_id = c.id AND m.login = :l "
            "JOIN ad_chat.chat_member s ON s.conversation_id = c.id AND s.login = 'secretary' "
            "WHERE c.kind = 'dm' AND c.deleted_flag = 0"), {'l': login}).scalar()
        if conv is None:
            return []
        return [str(x) for x in db.execute(text(
            'SELECT body FROM ad_chat.chat_message WHERE conversation_id = :c ORDER BY id'),
            {'c': conv}).scalars().all()]


def test_reschedule_notifies_creator_by_dm(client, acting, chat_db):
    from app.chat import task_store

    cid = _group(client, acting)
    task_store.create_task(ME, title='预算分析', owner_login='b', conversation_id=cid,
                           due_at=datetime(2026, 12, 15, 18, 0, tzinfo=CST))
    _send(client, acting, cid, 'b', '周四给')
    msgs = _dm_texts('a')
    assert len(msgs) == 1, msgs
    assert '预算分析' in msgs[0] and '期限改到' in msgs[0]
    _send(client, acting, cid, 'b', '周四给')               # 同一句重复
    assert len(_dm_texts('a')) == 1


# ── P0-4 来源标记 ─────────────────────────────────────────────

def test_source_kind_alert_vs_chat(client, acting, chat_db):
    from app.chat import task_store

    cid = _group(client, acting)
    alert = task_store.create_task(ME, title='预警：负荷超限', owner_login='a',
                                   conversation_id=cid, dedupe_key='alert:B1:0',
                                   source='alert')
    chat = task_store.create_task(ME, title='聊天里建的任务', owner_login='a',
                                  conversation_id=cid)
    acting('a', 'A')
    my = {t['id']: t for t in client.get('/api/chat/todo/my').json()['items']}
    assert my[alert['id']]['source_kind'] == 'alert'
    assert my[chat['id']]['source_kind'] == 'chat'
    sent = {t['id']: t for t in client.get('/api/chat/todo/sent').json()['items']}
    assert sent[alert['id']]['source_kind'] == 'alert'
    assert sent[chat['id']]['source_kind'] == 'chat'


# ── P1-11 隔天文案 + 同一天三次检查 ────────────────────────────

def test_reminder_body_differs_next_day(chat_db):
    from app.chat import remind, task_store

    task_store.create_task(ME, title='逾期任务', owner_login='a', due_at=datetime(
        2026, 12, 10, 18, 0, tzinfo=CST))
    day1 = datetime(2026, 12, 11, 10, 0, tzinfo=CST)
    assert remind.sweep(day1)['sent'] == 1
    body1 = _dm_texts('a')[-1]
    # 同一天再查两次，不新增
    assert remind.sweep(day1 + timedelta(hours=1))['sent'] == 0
    assert remind.sweep(day1 + timedelta(hours=5))['sent'] == 0
    assert len(_dm_texts('a')) == 1
    day2 = day1 + timedelta(hours=25)
    assert remind.sweep(day2)['sent'] == 1
    body2 = _dm_texts('a')[-1]
    assert body2 != body1


# ── P0-2 旧行为回归：同一天不重复问 ───────────────────────────

def test_overdue_same_day_only_once(client, acting, chat_db):
    from app.chat import jobs, task_store

    cid = _group(client, acting)
    task_store.create_task(ME, title='今天到期', owner_login='a', conversation_id=cid,
                           due_at=datetime(2026, 12, 11, 9, 0, tzinfo=CST))
    now = datetime(2026, 12, 11, 10, 0, tzinfo=CST)
    assert jobs.sweep(now)['asked'] == 1
    assert jobs.sweep(now + timedelta(hours=3))['asked'] == 0
    assert len(_system_texts(cid)) == 1
