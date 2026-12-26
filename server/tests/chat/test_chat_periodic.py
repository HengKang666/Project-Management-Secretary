# -*- coding: utf-8 -*-
"""W150 验收：周期任务规则（周报/月报自动生成待办 + 到点私聊提醒 + 错过补最近一期）。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import text

CST = timezone(timedelta(hours=8))


def _dt(y, m, d, h=9, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=CST)


def _rule(client, acting, **kw):
    who = kw.pop('_as', 'a')
    body = {'title': '写周报', 'owner_login': 'b', 'cycle': 'weekly', 'day': 5,
            'time': '09:00'}
    body.update(kw)
    acting(who)
    return client.post('/api/chat/task-rules', json=body)


def _tasks():
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return db.execute(text(
            "SELECT id, title, owner_login, status, due_at, dedupe_key, creator_login "
            "FROM ad_chat.chat_task WHERE dedupe_key LIKE 'rule:%' ORDER BY id")).mappings().all()


def _set_next(rule_id, when):
    from app.core.database import SessionLocalChat

    with SessionLocalChat.begin() as db:
        db.execute(text('UPDATE ad_chat.chat_task_rule SET next_run_at = :n WHERE id = :i'),
                   {'n': when, 'i': int(rule_id)})


def _next_run(rule_id):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return db.execute(text('SELECT next_run_at FROM ad_chat.chat_task_rule WHERE id = :i'),
                          {'i': int(rule_id)}).scalar_one()


def _bot_dm_count(login):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return int(db.execute(text(
            "SELECT count(*) FROM ad_chat.chat_message m "
            "JOIN ad_chat.chat_member mem ON mem.conversation_id = m.conversation_id "
            "WHERE mem.login = :l AND m.sender_kind = 'bot' AND m.sender_login = 'secretary'"),
            {'l': login}).scalar_one())


def _pending_rows():
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return [dict(r) for r in db.execute(text(
            'SELECT task_id, status, attempts, last_error FROM ad_chat.chat_task_remind_pending '
            'ORDER BY id')).mappings().all()]


def test_weekly_rule_generates_task_and_dm_once(client, acting, chat_db):
    from app.chat import periodic

    r = _rule(client, acting)
    assert r.status_code == 201, r.text
    rule = r.json()
    assert rule['next_run_at'] is not None
    assert rule['enabled'] is True

    now = _dt(2026, 12, 18, 9)
    _set_next(rule['id'], now)                          # 模拟到点
    res = periodic.sweep(now=now)
    assert res['generated'] == 1 and res['reminded'] == 1

    tasks = _tasks()
    assert len(tasks) == 1
    t = tasks[0]
    assert t['title'] == '写周报' and t['owner_login'] == 'b' and t['status'] == 'pending'
    assert t['dedupe_key'] == 'rule:%d:%s' % (rule['id'], periodic.cycle_key('weekly', now))
    assert t['due_at'].astimezone(CST) == now
    assert _bot_dm_count('b') == 1
    assert _next_run(rule['id']).astimezone(CST) == _dt(2026, 12, 25, 9)

    # 同一周期再触发：任务不新增、私聊不重发
    _set_next(rule['id'], now)
    res2 = periodic.sweep(now=now)
    assert res2['generated'] == 0
    assert len(_tasks()) == 1
    assert _bot_dm_count('b') == 1
    assert _next_run(rule['id']).astimezone(CST) == _dt(2026, 12, 25, 9)


def test_missed_weeks_catch_up_only_latest(client, acting, chat_db):
    from app.chat import periodic

    rule = _rule(client, acting).json()
    # 模拟停了两周：上次计划是 2026-12-04 09:00；现在 2026-12-18 10:00（本周五 9 点已过）
    _set_next(rule['id'], _dt(2026, 12, 4, 9))
    now = _dt(2026, 12, 18, 10)
    res = periodic.sweep(now=now)
    assert res['generated'] == 1 and res['reminded'] == 1
    tasks = _tasks()
    assert len(tasks) == 1                             # 只补最近一期，不补多期
    assert tasks[0]['due_at'].astimezone(CST) == _dt(2026, 12, 18, 9)
    assert tasks[0]['dedupe_key'] == 'rule:%d:%s' % (
        rule['id'], periodic.cycle_key('weekly', _dt(2026, 12, 18, 9)))
    assert _next_run(rule['id']).astimezone(CST) == _dt(2026, 12, 25, 9)


def test_monthly_rule_generates_across_months(client, acting, chat_db):
    from app.chat import periodic

    rule = _rule(client, acting, title='写月报', cycle='monthly', day=1, time='09:00').json()
    assert rule['next_run_at'] is not None

    jan = _dt(2027, 1, 1, 9)
    _set_next(rule['id'], jan)                          # 模拟到点（1 月 1 号）
    res = periodic.sweep(now=jan)
    assert res['generated'] == 1
    assert _next_run(rule['id']).astimezone(CST) == _dt(2027, 2, 1, 9)

    feb = _dt(2027, 2, 1, 9, 5)
    res2 = periodic.sweep(now=feb)
    assert res2['generated'] == 1
    tasks = _tasks()
    assert [t['dedupe_key'] for t in tasks] == [
        'rule:%d:2027-01' % rule['id'], 'rule:%d:2027-02' % rule['id']]
    assert [t['due_at'].astimezone(CST) for t in tasks] == [jan, _dt(2027, 2, 1, 9)]
    # 31 号规则遇到短月按月末
    assert periodic.next_occurrence(
        {'cycle': 'monthly', 'day': 31, 'time': '09:00'}, _dt(2027, 1, 31, 10)
    ) == _dt(2027, 2, 28, 9)


def test_disabled_rule_not_generated_and_reenable(client, acting, chat_db):
    from app.chat import periodic

    rule = _rule(client, acting).json()
    acting('a')
    off = client.patch('/api/chat/task-rules/%d' % rule['id'], json={'enabled': False})
    assert off.status_code == 200 and off.json()['enabled'] is False
    _set_next(rule['id'], _dt(2026, 12, 18, 9))
    res = periodic.sweep(now=_dt(2026, 12, 18, 9))
    assert res['generated'] == 0
    assert _tasks() == []

    acting('a')
    on = client.patch('/api/chat/task-rules/%d' % rule['id'], json={'enabled': True})
    assert on.status_code == 200 and on.json()['enabled'] is True
    assert on.json()['next_run_at'] is not None         # 重新启用从 now 重新算
    _set_next(rule['id'], _dt(2026, 12, 18, 9))
    res2 = periodic.sweep(now=_dt(2026, 12, 18, 9))
    assert res2['generated'] == 1
    assert len(_tasks()) == 1


def test_rules_api_crud_and_permissions(client, acting, chat_db):
    acting('a')
    r = client.post('/api/chat/task-rules', json={
        'title': '写周报', 'owner_login': 'b', 'cycle': 'weekly', 'day': 5,
        'time': '09:00'})
    assert r.status_code == 201, r.text
    rule_id = r.json()['id']

    acting('a')
    assert len(client.get('/api/chat/task-rules').json()['items']) == 1
    acting('b')                                            # 负责人也能看到
    assert len(client.get('/api/chat/task-rules').json()['items']) == 1
    acting('c')                                            # 无关的人看不到、改不了
    assert client.get('/api/chat/task-rules').json()['items'] == []
    assert client.patch('/api/chat/task-rules/%d' % rule_id,
                        json={'title': 'x'}).status_code == 403
    assert client.delete('/api/chat/task-rules/%d' % rule_id).status_code == 403
    assert client.get('/api/chat/task-rules', params={'all': 1}).status_code == 403
    acting('d', 'D', True)                                 # 管理员能看全部并修改
    assert len(client.get('/api/chat/task-rules', params={'all': 1}).json()['items']) == 1
    patched = client.patch('/api/chat/task-rules/%d' % rule_id,
                           json={'title': '写周报（新）', 'time': '10:30'})
    assert patched.status_code == 200
    assert patched.json()['title'] == '写周报（新）' and patched.json()['time'] == '10:30'
    assert client.delete('/api/chat/task-rules/%d' % rule_id).status_code == 200
    assert client.get('/api/chat/task-rules', params={'all': 1}).json()['items'] == []

    # 参数校验
    acting('a')
    bad = [
        ({'title': '', 'owner_login': 'b', 'cycle': 'weekly', 'day': 5}, 'BAD_TITLE'),
        ({'title': 'x', 'owner_login': 'b', 'cycle': 'yearly', 'day': 5}, 'BAD_CYCLE'),
        ({'title': 'x', 'owner_login': 'b', 'cycle': 'weekly', 'day': 9}, 'BAD_DAY'),
        ({'title': 'x', 'owner_login': 'b', 'cycle': 'monthly', 'day': 0}, 'BAD_DAY'),
        ({'title': 'x', 'owner_login': 'b', 'cycle': 'weekly', 'day': 5,
          'time': '25:00'}, 'BAD_TIME'),
        ({'title': 'x', 'owner_login': 'nobody', 'cycle': 'weekly', 'day': 5}, 'BAD_MEMBER'),
    ]
    for body, code in bad:
        resp = client.post('/api/chat/task-rules', json=body)
        assert resp.status_code == 400, (body, resp.text)
        assert resp.json()['detail']['code'] == code, (body, resp.json())


def test_jobs_tick_runs_periodic_sweep(client, acting, chat_db):
    from app.chat import jobs

    rule = _rule(client, acting).json()
    from app.core.database import SessionLocalChat

    with SessionLocalChat.begin() as db:
        db.execute(text(
            "UPDATE ad_chat.chat_task_rule SET next_run_at = now() - interval '1 hour' "
            "WHERE id = :i"), {'i': rule['id']})
    jobs.tick()
    tasks = _tasks()
    assert len(tasks) == 1
    assert _next_run(rule['id']) > datetime.now().astimezone()


def test_periodic_dm_not_repeated_by_remind_sweep_same_day(client, acting, chat_db):
    """W153 P1-1：周期任务生成后发过私聊，下一轮普通主动提醒不再补一条（同任务同天 1 条）。"""
    from app.chat import periodic, remind

    rule = _rule(client, acting).json()
    now = _dt(2026, 12, 18, 9)
    _set_next(rule['id'], now)
    res = periodic.sweep(now=now)
    assert res['generated'] == 1 and res['reminded'] == 1
    assert _bot_dm_count('b') == 1

    rem = remind.sweep(now=now + timedelta(minutes=10))
    assert rem['sent'] == 0
    assert _bot_dm_count('b') == 1                    # 同一天仍只有 1 条
    rows = _pending_rows()
    assert len(rows) == 1 and rows[0]['status'] == 'sent'


def test_periodic_dm_failure_is_retried_next_sweep(client, acting, chat_db, monkeypatch):
    """W153 P1-2：dm_once 失败一次 → 下一轮补发成功，账本记录 attempts=2。"""
    from app.chat import periodic, remind

    rule = _rule(client, acting).json()
    now = _dt(2026, 12, 18, 9)
    _set_next(rule['id'], now)
    real = remind.dm_once
    calls = {'n': 0}

    def flaky(task, body, key, **kw):
        calls['n'] += 1
        if calls['n'] == 1:
            raise RuntimeError('dm boom')
        return real(task, body, key, **kw)

    monkeypatch.setattr(remind, 'dm_once', flaky)
    res = periodic.sweep(now=now)
    assert res['generated'] == 1 and res['reminded'] == 0
    assert res['pending'] == 1
    assert _bot_dm_count('b') == 0                    # 任务已建，提醒没发出去
    row = _pending_rows()[0]
    assert row['status'] == 'pending' and row['attempts'] == 1
    assert 'dm boom' in row['last_error']

    # 任务已存在（同周期不重复生成），但待补发提醒仍会在下一轮发出
    res2 = periodic.sweep(now=now + timedelta(minutes=10))
    assert res2['generated'] == 0 and res2['reminded'] == 1 and res2['retried'] == 1
    assert res2['pending'] == 0
    assert _bot_dm_count('b') == 1
    row2 = _pending_rows()[0]
    assert row2['status'] == 'sent' and row2['attempts'] == 2 and row2['last_error'] == ''
    assert len(_tasks()) == 1
