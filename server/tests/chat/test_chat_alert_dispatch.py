# -*- coding: utf-8 -*-
"""T9 / W86 验收：预警命中 → 负责人待办 + 秘书私聊一句，群里一个字不说。

覆盖：
1. 一批 3 条命中 → 3 条待办（可识别为预警来源）+ 每人私聊 1 条
2. 同一批再跑 → 待办仍 3 条、私聊仍 1 条
3. 群里消息数前后不变，且没有任何预警消息
4. 私聊发送失败 → 待办照常落库、日志有错、不抛异常；重跑可补发
5. 不同批次防重键互不影响（两批各 3 条 → 6 条）

跑法： cd server
      $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_t9_test'
      py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

import logging

import pytest
from sqlalchemy import text

from app.core.database import SessionLocalChat
from app.services import dispatch_from_digest as D

ME = {'login': 'boss', 'name': '老板'}

ALERTS = [
    {'title': '三季度预算执行率偏低', 'owner_login': 'a', 'deadline': '12月15日',
     'quote': '预算执行率 42%'},
    {'title': '调度会材料未上报', 'owner_login': 'b', 'deadline': '12月12日'},
    {'title': '台账数据缺项', 'owner_login': 'c'},
]

ALERTS2 = [
    {'title': '年度总结未交', 'owner_login': 'a', 'deadline': '12月31日'},
    {'title': '安全隐患未闭环', 'owner_login': 'b', 'deadline': '12月20日'},
    {'title': '资金计划未报', 'owner_login': 'c', 'deadline': '12月18日'},
]


@pytest.fixture(autouse=True)
def fake_identity(monkeypatch):
    """不连业务库：负责人姓名用登录名大写。"""
    from app.services import identity

    monkeypatch.setattr(identity, 'who', lambda login: {
        'login': login, 'name': (login or '').upper(), 'employee_id': 1,
        'dept_id': 0, 'roles': [], 'level': 2})


def _alert_tasks(batch: str = '') -> list[dict]:
    with SessionLocalChat() as db:
        if batch:
            rows = db.execute(text(
                "select id, task_no, title, owner_login, dedupe_key, priority, status "
                "from ad_chat.chat_task where dedupe_key like :p order by id"),
                {'p': 'alert:%s:%%' % batch}).mappings().all()
        else:
            rows = db.execute(text(
                "select id, task_no, title, owner_login, dedupe_key, priority, status "
                "from ad_chat.chat_task where dedupe_key like 'alert:%' order by id")
            ).mappings().all()
    return [dict(r) for r in rows]


def _dm_count(owner: str) -> int:
    with SessionLocalChat() as db:
        return int(db.execute(text(
            "select count(*) from ad_chat.chat_message m "
            "join ad_chat.chat_conversation c on c.id = m.conversation_id "
            "join ad_chat.chat_member mem on mem.conversation_id = c.id "
            "where c.kind = 'dm' and mem.login = :o and m.sender_login = 'secretary'"),
            {'o': owner}).scalar_one())


def _dm_bodies(owner: str) -> list[str]:
    with SessionLocalChat() as db:
        rows = db.execute(text(
            "select m.body from ad_chat.chat_message m "
            "join ad_chat.chat_conversation c on c.id = m.conversation_id "
            "join ad_chat.chat_member mem on mem.conversation_id = c.id "
            "where c.kind = 'dm' and mem.login = :o and m.sender_login = 'secretary' "
            "order by m.id"), {'o': owner}).scalars().all()
    return [str((r or {}).get('text') or '') for r in rows]


def _make_group(name: str, creator: str, members: list[str]) -> int:
    with SessionLocalChat.begin() as db:
        cid = db.execute(text(
            "insert into ad_chat.chat_conversation (kind, name, creator_login) "
            "values ('group', :n, :c) returning id"), {'n': name, 'c': creator}).scalar_one()
        for login in [creator] + members:
            db.execute(text(
                "insert into ad_chat.chat_member (conversation_id, login, name, role) "
                "values (:c, :l, :l, 'member')"), {'c': cid, 'l': login})
        db.execute(text(
            "insert into ad_chat.chat_message (conversation_id, seq, sender_login, "
            "kind, body) values (:c, 1, :l, 'text', "
            "'{\"text\": \"今天把材料过一遍\"}'::jsonb)"), {'c': cid, 'l': creator})
        return cid


def _group_stats() -> tuple[int, int]:
    """(群消息总数, 群里的预警消息数)。"""
    with SessionLocalChat() as db:
        total = int(db.execute(text(
            "select count(*) from ad_chat.chat_message m "
            "join ad_chat.chat_conversation c on c.id = m.conversation_id "
            "where c.kind = 'group'")).scalar_one())
        alerts = int(db.execute(text(
            "select count(*) from ad_chat.chat_message m "
            "join ad_chat.chat_conversation c on c.id = m.conversation_id "
            "where c.kind = 'group' and m.kind = 'system' "
            "  and m.body::text like '%预警%'")).scalar_one())
    return total, alerts


def test_batch_creates_three_tasks_and_one_dm_each(chat_db):
    res = D.dispatch_alerts(ME, ALERTS, batch='B1')
    assert res['failed'] == []
    assert len(res['created']) == 3
    assert res['notifications'] == {'sent': 3, 'skipped': 0, 'failed': 0, 'errors': []}

    rows = _alert_tasks('B1')
    assert [r['owner_login'] for r in rows] == ['a', 'b', 'c']
    assert [r['dedupe_key'] for r in rows] == ['alert:B1:0', 'alert:B1:1', 'alert:B1:2']
    assert all(r['status'] == 'pending' and r['priority'] == 'mid' for r in rows)

    for owner in ('a', 'b', 'c'):
        assert _dm_count(owner) == 1

    # 一句话：哪条预警 → 什么任务 → 什么时候要
    body = _dm_bodies('a')[0]
    assert '三季度预算执行率偏低' in body
    assert rows[0]['task_no'] in body
    assert '12月15日' in body

    # 来源可识别为预警：事件 payload + /api/alerts/daily 适配层
    with SessionLocalChat() as db:
        src = db.execute(text(
            "select payload->>'source' from ad_chat.chat_task_event "
            "where task_id = :t and action = 'dispatch'"),
            {'t': rows[0]['id']}).scalar_one()
    assert src == 'alert'

    from app.services import alert_feed

    feed = alert_feed.daily_alerts('a')
    assert feed['total'] == 1
    assert feed['alerts'][0]['title'] == '三季度预算执行率偏低'
    assert feed['alerts'][0]['level'] == 'mid'


def test_second_run_no_new_task_no_new_dm(chat_db):
    D.dispatch_alerts(ME, ALERTS, batch='B1')
    assert len(_alert_tasks('B1')) == 3
    before = {o: _dm_count(o) for o in ('a', 'b', 'c')}

    res = D.dispatch_alerts(ME, ALERTS, batch='B1')
    assert len(res['created']) == 3            # 返回的还是那 3 条（幂等）
    assert len(_alert_tasks('B1')) == 3        # 待办没新增
    assert res['notifications']['sent'] == 0
    assert res['notifications']['skipped'] == 3
    assert {o: _dm_count(o) for o in ('a', 'b', 'c')} == before


def test_group_messages_untouched(chat_db):
    _make_group('预警测试群', 'boss', ['a', 'b'])
    before = _group_stats()
    D.dispatch_alerts(ME, ALERTS, batch='B1')
    after = _group_stats()
    assert after == before, (before, after)
    assert after == (1, 0)


def test_dm_failure_keeps_tasks_and_logs(chat_db, caplog):
    def boom(conv_id, body):
        raise RuntimeError('dm 通道挂了')

    with caplog.at_level(logging.WARNING):
        res = D.dispatch_alerts(ME, ALERTS[:2], batch='Bfail', deliver=boom)

    assert [r['owner_login'] for r in _alert_tasks('Bfail')] == ['a', 'b']
    assert res['notifications']['failed'] == 2
    assert res['notifications']['sent'] == 0
    assert all('task_id' in e for e in res['notifications']['errors'])
    assert any('alert_dm_failed' in rec.message for rec in caplog.records)

    # 账本已退回：下一轮同一批能补发
    again = D.dispatch_alerts(ME, ALERTS[:2], batch='Bfail')
    assert again['notifications']['sent'] == 2


def test_two_batches_are_independent(chat_db):
    D.dispatch_alerts(ME, ALERTS, batch='BA')
    D.dispatch_alerts(ME, ALERTS2, batch='BB')
    rows = _alert_tasks()
    assert len(rows) == 6
    assert len({r['dedupe_key'] for r in rows}) == 6
    assert _dm_count('a') == 2          # 两批各一条
    assert _dm_count('b') == 2 and _dm_count('c') == 2
