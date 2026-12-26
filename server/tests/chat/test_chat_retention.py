# -*- coding: utf-8 -*-
"""T6 / W85 验收：会话记忆 90 天清理，摘要长期保留。

覆盖：
1. dry-run 报 1 个会话 3 条消息，数据一行不变
2. 真跑：91 天前的原文删掉、摘要写回；30 天那个会话不动
3. 90 天边界：89 天保留、90 天加 1 小时删掉
4. `ad_chat.chat_task` 与事件/回执/通知四表行数前后不变
5. 幂等：连跑两次，第二次 0 会话 0 消息
6. 很久没动的空会话软删；只剩摘要的会话不删
7. 每天一次的定时任务注册

跑法： cd server; $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_test';
      py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from psycopg.types.json import Jsonb
from sqlalchemy import text

from app.agent import db as adb
from app.agent import retention


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _payload(typ: str, body: str) -> dict:
    if typ == 'tool_call':
        return {'type': 'function_call', 'name': 'todo_task_draft',
                'arguments': '{"title": "%s"}' % body}
    if typ == 'tool_result':
        return {'type': 'function_call_output', 'output': body}
    return {'role': 'user' if typ == 'user' else 'assistant',
            'content': [{'type': 'input_text', 'text': body}]}


def _item(session_id: str, typ: str, body: str, when: datetime) -> None:
    adb.execute('insert into qa.agent_item (session_id, type, payload, tokens, created_at) '
                'values (%s::uuid, %s, %s, %s, %s)',
                (session_id, typ, Jsonb(_payload(typ, body)), max(1, len(body) // 2), when))


@pytest.fixture()
def qa_clean(chat_db):
    """qa 侧两张表清干净，让 run() 的全局计数只反映本用例造的数据。"""
    def truncate():
        adb.execute('truncate qa.agent_item, qa.agent_session restart identity cascade')

    truncate()
    yield
    truncate()


@pytest.fixture()
def make_session(qa_clean):
    def make(days_ago: float, items, title: str = 'T6', empty: bool = False) -> str:
        sid = str(uuid.uuid4())
        when = _now() - timedelta(days=days_ago)
        adb.execute('insert into qa.agent_session (id, user_id, title, created_at, updated_at) '
                    'values (%s::uuid, 990001, %s, %s, %s)', (sid, title, when, when))
        for i, (typ, body) in enumerate(items):
            _item(sid, typ, body, when + timedelta(seconds=i))
        return sid

    return make


def _items(session_id: str) -> list[dict]:
    rows = adb.query('select id, type, payload, created_at from qa.agent_item '
                     'where session_id = %s::uuid order by id', (session_id,))
    return rows


def _counts() -> dict:
    return {
        'items': adb.one('select count(*) as n from qa.agent_item')['n'],
        'sessions': adb.one('select count(*) as n from qa.agent_session')['n'],
        'summaries': adb.one("select count(*) as n from qa.agent_item "
                             "where type = 'summary'")['n'],
    }


def test_dry_run_reports_without_changes(make_session):
    old = make_session(91, [('user', '帮我把三季度预算整理一下'),
                            ('assistant', '好的，先确认口径'),
                            ('tool_call', '预算执行分析')])
    make_session(30, [('user', '周报周五发'), ('assistant', '记住了')])
    before = _counts()
    out = retention.run(dry_run=True)
    assert out['dry_run'] is True
    assert out['sessions'] == 1 and out['messages'] == 3
    assert out['summaries'] == 0 and out['empty_sessions'] == 0
    det = out['details'][0]
    assert det['session_id'] == old and det['messages'] == 3 and det['summaries'] == 0
    assert _counts() == before
    assert len(_items(old)) == 3


def test_real_run_archives_summary_then_deletes_old_only(make_session):
    old = make_session(91, [('user', '帮我把三季度预算整理一下'),
                            ('assistant', '好的，先确认口径'),
                            ('tool_call', '预算执行分析')])
    new = make_session(30, [('user', '周报周五发'), ('assistant', '记住了')])
    out = retention.run()
    assert out['sessions'] == 1 and out['messages'] == 3 and out['summaries'] == 1

    left = _items(old)
    assert len(left) == 1
    assert left[0]['type'] == 'summary'
    text_ = left[0]['payload']['content'][0]['text']
    assert '【90 天前会话摘要】' in text_
    assert '三季度预算' in text_ and '工具调用' in text_

    untouched = _items(new)
    assert [r['type'] for r in untouched] == ['user', 'assistant']


def test_90_day_boundary(make_session):
    sid = make_session(91, [('user', '89 天前的'), ('assistant', '90 天差一小时'),
                            ('user', '90 天多一小时的')])
    # 手工改三条的时间：89 天、90 天少 1 小时、90 天多 1 小时
    rows = _items(sid)
    now = _now()
    adb.execute('update qa.agent_item set created_at = %s where id = %s',
                (now - timedelta(days=89), rows[0]['id']))
    adb.execute('update qa.agent_item set created_at = %s where id = %s',
                (now - timedelta(days=90) + timedelta(hours=1), rows[1]['id']))
    adb.execute('update qa.agent_item set created_at = %s where id = %s',
                (now - timedelta(days=90) - timedelta(hours=1), rows[2]['id']))
    out = retention.run()
    assert out['messages'] == 1
    left = _items(sid)
    # 剩下 1 条摘要 + 两条未到 90 天的原文
    assert sorted(r['type'] for r in left) == ['assistant', 'summary', 'user']


def test_task_tables_untouched(make_session, qa_clean):
    from app.chat import task_store

    me = {'login': 'boss', 'name': '老板'}
    owner = {'login': 'worker', 'name': '干活的'}
    t1 = task_store.create_task(me, title='三季度预算', owner_login='worker',
                                owner_name='干活的')
    t2 = task_store.create_task(me, title='调度会材料', owner_login='worker',
                                owner_name='干活的')
    task_store.close_by_receipt(owner, t1['id'], text='已交')

    def snapshot():
        out = {}
        for table in ('chat_task', 'chat_task_event', 'chat_task_receipt',
                      'chat_task_notice'):
            out[table] = adb.one('select count(*) as n from ad_chat.%s' % table)['n']
        return out

    before = snapshot()
    make_session(91, [('user', '把三季度预算发我'), ('assistant', '收到')])
    retention.run()
    after = snapshot()
    assert after == before, (before, after)
    assert adb.one("select title from ad_chat.chat_task where id=%s", (t2['id'],))[
        'title'] == '调度会材料'


def test_second_run_is_noop(make_session):
    make_session(91, [('user', '甲'), ('assistant', '乙')])
    make_session(30, [('user', '丙')])
    first = retention.run()
    assert first['sessions'] == 1 and first['messages'] == 2
    before = _counts()
    second = retention.run()
    assert second['sessions'] == 0 and second['messages'] == 0
    assert second['summaries'] == 0
    assert _counts() == before


def test_old_empty_session_soft_deleted_but_summary_kept(make_session, qa_clean):
    empty = make_session(100, [], title='从没用过')
    keep = make_session(100, [], title='只剩摘要')
    adb.execute("insert into qa.agent_item (session_id, type, payload, tokens, created_at) "
                "values (%s::uuid, 'summary', %s, 5, %s)",
                (keep, Jsonb(_payload('user', '【更早会话的摘要】旧内容')),
                 _now() - timedelta(days=100)))
    out = retention.run()
    assert out['empty_sessions'] == 1
    assert adb.one('select deleted_flag from qa.agent_session where id=%s::uuid',
                   (empty,))['deleted_flag'] == 1
    assert adb.one('select deleted_flag from qa.agent_session where id=%s::uuid',
                   (keep,))['deleted_flag'] == 0


def test_register_daily_job():
    class FakeScheduler:
        def __init__(self):
            self.jobs = {}

        def add_job(self, func, trigger, **kw):
            self.jobs[kw['id']] = {'func': func, 'trigger': trigger, 'kw': kw}
            return SimpleNamespace(next_run_time='2026-12-12 03:10:00+08:00')

    fake = FakeScheduler()
    out = retention.register(scheduler=fake)
    assert out['on'] is True and out['job'] == 'agent-retention'
    assert out['cron'] == '%d %02d * * *' % (retention.SCHEDULE_MINUTE,
                                             retention.SCHEDULE_HOUR)
    job = fake.jobs['agent-retention']
    assert job['kw']['replace_existing'] is True and job['kw']['max_instances'] == 1
    assert job['kw']['coalesce'] is True
    assert repr(job['trigger'])  # CronTrigger 可实例化
    assert job['trigger'].fields  # 触发字段非空


# ── W161：聊天消息 90 天原文清理（任务事实不动）────────────────────

def _chat_message(conversation_id: int, seq: int, body: dict, when: datetime,
                  card_json: dict | None = None) -> int:
    row = adb.one(
        'insert into ad_chat.chat_message '
        '(conversation_id, seq, sender_login, sender_kind, kind, body, card_json, created_at) '
        'values (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s) returning id',
        (conversation_id, seq, 'u1', 'human', 'text',
         json.dumps(body, ensure_ascii=False),
         json.dumps(card_json, ensure_ascii=False) if card_json is not None else None,
         when))
    return int(row['id'])


def _chat_snapshot():
    return {
        'messages': adb.one('select count(*) as n from ad_chat.chat_message')['n'],
        'tasks': adb.one('select count(*) as n from ad_chat.chat_task')['n'],
        'events': adb.one('select count(*) as n from ad_chat.chat_task_event')['n'],
        'receipts': adb.one('select count(*) as n from ad_chat.chat_task_receipt')['n'],
        'notices': adb.one('select count(*) as n from ad_chat.chat_task_notice')['n'],
    }


def test_chat_message_90day_cleanup_dry_run_real_and_idempotent(qa_clean):
    from app.chat import task_store

    cid = int(adb.one(
        "insert into ad_chat.chat_conversation (kind, name, creator_login) "
        "values ('group', 'W161 retention', 'u1') returning id")['id'])
    old_id = _chat_message(cid, 1, {'text': '91 天前的原话'}, _now() - timedelta(days=91),
                           card_json={'kind': 'old-card'})
    new_id = _chat_message(cid, 2, {'text': '30 天前的原话'}, _now() - timedelta(days=30))
    task = task_store.create_task(
        {'login': 'u1', 'name': 'U1'}, title='旧任务事实', owner_login='u2',
        conversation_id=cid, message_id=old_id, source_text='91 天前的原话')
    before = _chat_snapshot()
    fact_before = adb.one(
        'select id, title, status, source_message_id, source_text, owner_login '
        'from ad_chat.chat_task where id=%s', (task['id'],))

    dry = retention.run(dry_run=True, chat_message_days=90)
    assert dry['chat_messages']['candidates'] == 1
    assert dry['chat_messages']['cleared'] == 0
    old = adb.one('select body, deleted_flag from ad_chat.chat_message where id=%s', (old_id,))
    assert old['body'] == {'text': '91 天前的原话'} and old['deleted_flag'] == 0
    assert _chat_snapshot() == before

    out = retention.run(chat_message_days=90)
    assert out['chat_messages']['cleared'] == 1
    old = adb.one('select body, card_json, deleted_flag from ad_chat.chat_message '
                  'where id=%s', (old_id,))
    assert old['body'] == {} and old['card_json'] is None and old['deleted_flag'] == 1
    new = adb.one('select body, deleted_flag from ad_chat.chat_message where id=%s', (new_id,))
    assert new['body'] == {'text': '30 天前的原话'} and new['deleted_flag'] == 0
    # 行保留；任务事实（task/event/receipt/notice 与字段）完全不动
    assert _chat_snapshot() == before
    fact_after = adb.one(
        'select id, title, status, source_message_id, source_text, owner_login '
        'from ad_chat.chat_task where id=%s', (task['id'],))
    assert fact_after == fact_before

    again = retention.run(chat_message_days=90)
    assert again['chat_messages']['candidates'] == 0
    assert again['chat_messages']['cleared'] == 0
    assert _chat_snapshot() == before


def test_action_run_and_audit_retention_policy_dry_run_default_off_then_enabled(qa_clean):
    def seed_action(action_id: str, status: str, *, reconcile=None):
        return int(adb.one(
            'insert into ad_chat.action_run '
            '(action_id, actor_login, idempotency_key, params, params_hash, status, '
            'http_status, result, error, elapsed_ms, reconcile, reconciled_at, '
            'created_at, updated_at) values (%s, %s, %s, %s::jsonb, %s, %s, %s, null, %s, '
            '%s, %s::jsonb, %s, %s, %s) returning id',
            (action_id, 'w161_ret', 'w161-' + action_id, '{}', 'h', status, 200, '',
             1, json.dumps(reconcile) if reconcile is not None else None,
             None, _now() - timedelta(days=200), _now() - timedelta(days=200)))['id'])

    ok_id = seed_action('test.w161.old.success', 'success')
    fail_id = seed_action('test.w161.old.failed', 'failed')
    unknown_id = seed_action('test.w161.old.unknown', 'unknown')
    resolved_id = seed_action('test.w161.old.unknown.reconciled', 'unknown',
                              reconcile={'ok': True})
    adb.execute(
        "insert into base.audit_log (actor_type, action, result, created_at) "
        "values ('test', 'test.w161.audit.old', 'success', %s), "
        "('test', 'test.w161.audit.new', 'success', %s)",
        (_now() - timedelta(days=400), _now() - timedelta(days=10)))
    try:
        dry = retention.run(dry_run=True, action_run_days=180, audit_log_days=365,
                            purge_action_runs=False, purge_audit_logs=False)
        assert dry['action_runs']['candidates'] >= 3
        assert dry['audit_logs']['candidates'] >= 1
        for rid in (ok_id, fail_id, unknown_id, resolved_id):
            assert adb.one('select 1 as x from ad_chat.action_run where id=%s', (rid,))
        assert adb.one("select 1 as x from base.audit_log where action='test.w161.audit.old'")

        # 默认策略：真实 run 也不删（必须显式开启）
        off = retention.run(action_run_days=180, audit_log_days=365,
                            purge_action_runs=False, purge_audit_logs=False)
        assert off['action_runs']['enabled'] is False and off['action_runs']['purged'] == 0
        assert off['audit_logs']['enabled'] is False and off['audit_logs']['purged'] == 0
        assert adb.one('select 1 as x from ad_chat.action_run where id=%s', (ok_id,))
        assert adb.one("select 1 as x from base.audit_log where action='test.w161.audit.old'")

        on = retention.run(action_run_days=180, audit_log_days=365,
                           purge_action_runs=True, purge_audit_logs=True)
        assert on['action_runs']['enabled'] is True and on['action_runs']['purged'] >= 3
        for rid in (ok_id, fail_id, resolved_id):
            assert adb.one('select 1 as x from ad_chat.action_run where id=%s', (rid,)) == {}
        # 未对账 unknown 保留给告警处理
        assert adb.one('select 1 as x from ad_chat.action_run where id=%s', (unknown_id,))
        assert adb.one("select 1 as x from base.audit_log where action='test.w161.audit.old'") == {}
        assert adb.one("select 1 as x from base.audit_log where action='test.w161.audit.new'")
    finally:
        adb.execute("delete from ad_chat.action_run where actor_login='w161_ret'")
        adb.execute("delete from base.audit_log where action like %s",
                    ('test.w161.audit.%',))
