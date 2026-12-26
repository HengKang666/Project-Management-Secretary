# -*- coding: utf-8 -*-
"""会话记忆 90 天清理（T6 / W85）：原文先压成摘要再删，摘要长期保留。

背景：`qa.agent_item` 只增不减，`maybe_compact` 只把老原文标 `archived`，不删。
这里每天跑一次，把「90 天前的会话原文」做成一段可读摘要留在会话里，再删原文：

- 扫描 `qa.agent_item` 里 `created_at < now() - 90 天` 且 `type <> 'summary'` 的项；
- 按会话汇总成一段文本摘要（谁说过什么要点、工具做了什么、任务相关事实），
  以 `type='summary'` 写回同一会话（与 `maybe_compact` 的摘要同一种形态，历史回放能显示）；
- 再删这些原文档，`type='summary'` 的项任何年龄都不删；
- 只读 `ad_chat.*`（仅用于判断会话是否还被聊天私聊绑定），**不写任何一行**；
- 删完变空的旧会话软删（`deleted_flag=1`），仍被 `chat_conversation` 绑定的不删；
- `dry_run=True` 只统计不写库；同一份数据跑两次结果一致（第一次后就没有可清的原文）。
- W161 扩展：同时清理 `ad_chat.chat_message` 超过 90 天的原文（保留行，清 body/card_json 并标 deleted_flag=1；任务事实不动）；
  以及 `ad_chat.action_run`（默认策略 180 天，只统计；`RETENTION_PURGE_ACTION_RUNS=1` 才删）和
  `base.audit_log`（默认策略 365 天，只统计；`RETENTION_PURGE_AUDIT_LOGS=1` 才删）。天数可用
  `RETENTION_CHAT_MESSAGE_DAYS` / `RETENTION_ACTION_RUN_DAYS` / `RETENTION_AUDIT_LOG_DAYS` 覆盖。
- B12：`out['office']` 统计 office 新表候选（run_citation 90 天、module_run 180 天、
  action_gate 365 天、action_token 过期后 30 天、feedback_event 365 天但 case 关联的保留、
  config_gap 365 天）；默认只统计，`RETENTION_OFFICE_PURGE_*=1` 才删，
  天数用 `RETENTION_OFFICE_*_DAYS` 覆盖。

手跑：
    cd server && py -X utf8 -m app.agent.retention --dry-run
    cd server && py -X utf8 -m app.agent.retention --days 90
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from app.agent import db

logger = logging.getLogger(__name__)

DEFAULT_DAYS = 90
CHAT_MESSAGE_DAYS = 90       # ad_chat.chat_message 原文保留（W161）
ACTION_RUN_DAYS = 180        # ad_chat.action_run 保留（默认策略，W161）
AUDIT_LOG_DAYS = 365         # base.audit_log 保留（默认策略，W161）
OFFICE_RUN_CITATION_DAYS = 90     # office.run_citation（B12）
OFFICE_MODULE_RUN_DAYS = 180     # office.module_run（B12）
OFFICE_ACTION_GATE_DAYS = 365    # office.action_gate（审计证据）
OFFICE_ACTION_TOKEN_DAYS = 30    # office.action_token 过期后
OFFICE_FEEDBACK_EVENT_DAYS = 365  # office.feedback_event（case 关联的保留）
OFFICE_CONFIG_GAP_DAYS = 365     # office.config_gap
SUMMARY_TYPE = 'summary'
JOB_ID = 'agent-retention'
SCHEDULE_HOUR = 3
SCHEDULE_MINUTE = 10
LINE_CHARS = 200          # 每条原文在摘要里最多留多少字
SUMMARY_CHARS = 4000      # 一段摘要最多多少字
SUMMARY_HEAD = '【90 天前会话摘要】'
ROLE_TEXT = {'user': '用户', 'assistant': '秘书', 'tool_call': '工具调用',
             'tool_result': '工具结果'}


def _env_days(name: str, default: int) -> int:
    raw = (os.environ.get(name) or '').strip()
    if not raw:
        return int(default)
    try:
        return max(1, int(raw))
    except ValueError:
        return int(default)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = (os.environ.get(name) or '').strip().lower()
    if not raw:
        return bool(default)
    return raw in ('1', 'true', 'yes', 'on')

_SCHED = {'s': None}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(v) -> str:
    return v.isoformat() if hasattr(v, 'isoformat') else str(v or '')


def _text_of(item: dict) -> str:
    """从一条 item 的 payload 里抽人话：正文、工具调用参数、工具结果。"""
    p = item.get('payload')
    if not isinstance(p, dict):
        return str(p or '')[:LINE_CHARS]
    parts = []
    content = p.get('content')
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for c in content:
            if isinstance(c, dict):
                parts.append(str(c.get('text') or c.get('content') or ''))
            else:
                parts.append(str(c))
    if not parts:
        name = str(p.get('name') or '')
        args = str(p.get('arguments') or '')
        out = str(p.get('output') or '')
        if name or args or out:
            parts = [x for x in (name, args or out) if x]
        else:
            parts = [json.dumps(p, ensure_ascii=False, default=str)]
    return ' '.join(x for x in parts if x).strip()


def _digest(items: list[dict]) -> str:
    """把一批原文压成一段摘要文本（抽取式，不连模型，清理任务可离线跑）。"""
    lines = []
    for it in items:
        who = ROLE_TEXT.get(str(it.get('type') or ''), str(it.get('type') or '记录'))
        body = ' '.join(_text_of(it).split())
        if not body:
            continue
        lines.append('[%s] %s' % (who, body[:LINE_CHARS]))
    text = '\n'.join(lines)[:SUMMARY_CHARS]
    if not text:
        return ''
    return '%s（%d 条原文，%s ～ %s）\n%s' % (
        SUMMARY_HEAD, len(items), _iso(items[0].get('created_at')),
        _iso(items[-1].get('created_at')), text)


def _tokens(text: str) -> int:
    return max(1, len(text) // 2)


def _has_chat_table(cur) -> bool:
    cur.execute("select to_regclass('ad_chat.chat_conversation') as t")
    row = cur.fetchone()
    return bool(row and row.get('t'))


def _table_exists(cur, name: str) -> bool:
    cur.execute('select to_regclass(%s) as t', (name,))
    row = cur.fetchone()
    return bool(row and row.get('t'))


def _empty_candidates(cur, cutoff) -> list[str]:
    """空会话候选：没有 item、很久没动、且没被聊天私聊绑定。"""
    guarded = ''
    if _has_chat_table(cur):
        guarded = (' and not exists (select 1 from ad_chat.chat_conversation c '
                   'where c.agent_session_id = s.id)')
    cur.execute(
        'select s.id from qa.agent_session s '
        'where s.deleted_flag = 0 and s.updated_at < %s '
        'and not exists (select 1 from qa.agent_item i where i.session_id = s.id)'
        + guarded, (cutoff,))
    return [str(r['id']) for r in cur.fetchall()]


def run(dry_run: bool = False, days: int = DEFAULT_DAYS, now: datetime | None = None,
        session_id: str | None = None, chat_message_days: int | None = None,
        action_run_days: int | None = None, audit_log_days: int | None = None,
        purge_action_runs: bool | None = None,
        purge_audit_logs: bool | None = None) -> dict:
    """跑一次清理。dry_run=True 只统计；session_id 给了就只清那一个会话。

    W161 扩展：
    - ad_chat.chat_message 超过 chat_message_days（默认 90 天）的原文：置
      deleted_flag=1、body={}、card_json=NULL（保留行；任务事实不动）；
    - ad_chat.action_run 超过 action_run_days（默认 180 天）的已收尾记录：
      只统计，默认不删除（RETENTION_PURGE_ACTION_RUNS=1 才真删；未对账 unknown 保留）；
    - base.audit_log 超过 audit_log_days（默认 365 天）：只统计，默认不删除
      （RETENTION_PURGE_AUDIT_LOGS=1 才真删）。
    天数可用环境变量 RETENTION_*_DAYS 覆盖。
    """
    days = int(days or DEFAULT_DAYS)
    base_now = now or _now()
    cutoff = base_now - timedelta(days=days)
    chat_days = int(chat_message_days if chat_message_days is not None
                    else _env_days('RETENTION_CHAT_MESSAGE_DAYS', CHAT_MESSAGE_DAYS))
    action_days = int(action_run_days if action_run_days is not None
                      else _env_days('RETENTION_ACTION_RUN_DAYS', ACTION_RUN_DAYS))
    audit_days = int(audit_log_days if audit_log_days is not None
                     else _env_days('RETENTION_AUDIT_LOG_DAYS', AUDIT_LOG_DAYS))
    action_enabled = (_env_bool('RETENTION_PURGE_ACTION_RUNS', False)
                      if purge_action_runs is None else bool(purge_action_runs))
    audit_enabled = (_env_bool('RETENTION_PURGE_AUDIT_LOGS', False)
                     if purge_audit_logs is None else bool(purge_audit_logs))
    chat_cutoff = base_now - timedelta(days=chat_days)
    action_cutoff = base_now - timedelta(days=action_days)
    audit_cutoff = base_now - timedelta(days=audit_days)
    out = {'dry_run': bool(dry_run), 'days': days, 'cutoff': _iso(cutoff),
           'sessions': 0, 'messages': 0, 'summaries': 0,
           'empty_sessions': 0, 'details': [],
           'chat_messages': {'days': chat_days, 'cutoff': _iso(chat_cutoff),
                             'candidates': 0, 'cleared': 0},
           'action_runs': {'days': action_days, 'cutoff': _iso(action_cutoff),
                           'candidates': 0, 'purged': 0, 'enabled': action_enabled},
           'audit_logs': {'days': audit_days, 'cutoff': _iso(audit_cutoff),
                          'candidates': 0, 'purged': 0, 'enabled': audit_enabled}}
    office_days = {
        'run_citation': _env_days('RETENTION_OFFICE_RUN_CITATION_DAYS', OFFICE_RUN_CITATION_DAYS),
        'module_run': _env_days('RETENTION_OFFICE_MODULE_RUN_DAYS', OFFICE_MODULE_RUN_DAYS),
        'action_gate': _env_days('RETENTION_OFFICE_ACTION_GATE_DAYS', OFFICE_ACTION_GATE_DAYS),
        'action_token': _env_days('RETENTION_OFFICE_ACTION_TOKEN_DAYS', OFFICE_ACTION_TOKEN_DAYS),
        'feedback_event': _env_days('RETENTION_OFFICE_FEEDBACK_EVENT_DAYS', OFFICE_FEEDBACK_EVENT_DAYS),
        'config_gap': _env_days('RETENTION_OFFICE_CONFIG_GAP_DAYS', OFFICE_CONFIG_GAP_DAYS),
    }
    office_enabled = {
        'run_citation': _env_bool('RETENTION_OFFICE_PURGE_RUN_CITATIONS', False),
        'module_run': _env_bool('RETENTION_OFFICE_PURGE_MODULE_RUNS', False),
        'action_gate': _env_bool('RETENTION_OFFICE_PURGE_ACTION_GATES', False),
        'action_token': _env_bool('RETENTION_OFFICE_PURGE_ACTION_TOKENS', False),
        'feedback_event': _env_bool('RETENTION_OFFICE_PURGE_FEEDBACK_EVENTS', False),
        'config_gap': _env_bool('RETENTION_OFFICE_PURGE_CONFIG_GAPS', False),
    }
    out['office'] = {
        key: {'days': office_days[key],
              'cutoff': _iso(base_now - timedelta(days=office_days[key])),
              'candidates': 0, 'purged': 0, 'enabled': office_enabled[key]}
        for key in office_days
    }
    conn = db.conn(autocommit=False)
    cur = conn.cursor()
    try:
        sql = (
            'select i.session_id, count(*) as n, min(i.created_at) as oldest, '
            'max(i.created_at) as newest from qa.agent_item i '
            'join qa.agent_session s on s.id = i.session_id '
            'where i.type <> %s and i.created_at < %s '
            'and s.deleted_flag = 0')
        params: list = [SUMMARY_TYPE, cutoff]
        if session_id:
            sql += ' and i.session_id = %s::uuid'
            params.append(session_id)
        cur.execute(sql + ' group by i.session_id order by i.session_id', tuple(params))
        groups = cur.fetchall()

        for g in groups:
            sid = str(g['session_id'])
            cur.execute(
                'select id, type, payload, created_at from qa.agent_item '
                'where session_id = %s::uuid and type <> %s and created_at < %s '
                'order by id', (sid, SUMMARY_TYPE, cutoff))
            items = cur.fetchall()
            if not items:
                continue
            detail = {'session_id': sid, 'messages': len(items),
                      'summaries': 0, 'oldest': _iso(items[0]['created_at']),
                      'newest': _iso(items[-1]['created_at'])}
            out['sessions'] += 1
            out['messages'] += len(items)
            if not dry_run:
                text = _digest(items)
                if text:
                    payload = {'role': 'user',
                               'content': [{'type': 'input_text', 'text': text}]}
                    cur.execute(
                        'insert into qa.agent_item (session_id, type, payload, tokens) '
                        'values (%s, %s, %s, %s)',
                        (sid, SUMMARY_TYPE, Jsonb(payload), _tokens(text)))
                    out['summaries'] += 1
                    detail['summaries'] = 1
                ids = [int(r['id']) for r in items]
                cur.execute('delete from qa.agent_item where id = any(%s::bigint[])', (ids,))
            out['details'].append(detail)

        empty = _empty_candidates(cur, cutoff)
        if session_id:
            empty = [x for x in empty if x == session_id]
        out['empty_sessions'] = len(empty)
        if empty and not dry_run:
            cur.execute('update qa.agent_session set deleted_flag = 1, updated_at = now() '
                        'where id = any(%s::uuid[])', (empty,))

        # W161：ad_chat.chat_message 原文保留 90 天——保留行和会话关系，清正文/卡片并隐藏；
        # chat_task / chat_task_event / receipt 等任务事实不在这里动。
        if _table_exists(cur, 'ad_chat.chat_message'):
            cur.execute('select count(*) as n from ad_chat.chat_message '
                        'where created_at < %s and deleted_flag = 0', (chat_cutoff,))
            n = int(cur.fetchone()['n'])
            out['chat_messages']['candidates'] = n
            if not dry_run and n:
                cur.execute(
                    "update ad_chat.chat_message set body = '{}'::jsonb, card_json = null, "
                    "deleted_flag = 1 where created_at < %s and deleted_flag = 0",
                    (chat_cutoff,))
                out['chat_messages']['cleared'] = int(cur.rowcount or 0)

        # W161：action_run 默认策略 180 天；只清已收尾/已对账的，未对账 unknown 留给告警处理。
        action_cond = (
            "created_at < %s AND (status IN ('success','failed') OR ("
            "status = 'unknown' AND reconcile IS NOT NULL AND ("
            "coalesce(reconcile->>'ok','') = 'true' OR coalesce(reconcile->>'found','') = 'true')))"
        )
        if _table_exists(cur, 'ad_chat.action_run'):
            cur.execute('select count(*) as n from ad_chat.action_run where ' + action_cond,
                        (action_cutoff,))
            n = int(cur.fetchone()['n'])
            out['action_runs']['candidates'] = n
            if not dry_run and action_enabled and n:
                cur.execute('delete from ad_chat.action_run where ' + action_cond,
                            (action_cutoff,))
                out['action_runs']['purged'] = int(cur.rowcount or 0)

        # W161：审计日志默认策略 365 天（默认不删，配置开关打开才真删）。
        if _table_exists(cur, 'base.audit_log'):
            cur.execute('select count(*) as n from base.audit_log where created_at < %s',
                        (audit_cutoff,))
            n = int(cur.fetchone()['n'])
            out['audit_logs']['candidates'] = n
            if not dry_run and audit_enabled and n:
                cur.execute('delete from base.audit_log where created_at < %s',
                            (audit_cutoff,))
                out['audit_logs']['purged'] = int(cur.rowcount or 0)

        # B12：office 新表保留策略。默认只统计、不真删（设计定稿 §一.10）；
        # 各表用 RETENTION_OFFICE_PURGE_*=1 才物理删除，天数用 *_DAYS 覆盖。
        office_simple = (
            ('run_citation', 'office.run_citation'),
            ('module_run', 'office.module_run'),
            ('action_gate', 'office.action_gate'),
            ('config_gap', 'office.config_gap'),
        )
        for key, table in office_simple:
            if not _table_exists(cur, table):
                continue
            cut = base_now - timedelta(days=office_days[key])
            cur.execute('select count(*) as n from ' + table + ' where created_at < %s',
                        (cut,))
            n = int(cur.fetchone()['n'])
            sec = out['office'][key]
            sec['cutoff'] = _iso(cut)
            sec['candidates'] = n
            if not dry_run and office_enabled[key] and n:
                cur.execute('delete from ' + table + ' where created_at < %s', (cut,))
                sec['purged'] = int(cur.rowcount or 0)

        # action_token：过期后 30 天，仅 used/expired（active 不动）
        if _table_exists(cur, 'office.action_token'):
            cut = base_now - timedelta(days=office_days['action_token'])
            token_cond = "status IN ('used','expired') AND expires_at < %s"
            cur.execute('select count(*) as n from office.action_token where ' + token_cond,
                        (cut,))
            n = int(cur.fetchone()['n'])
            sec = out['office']['action_token']
            sec['cutoff'] = _iso(cut)
            sec['candidates'] = n
            if not dry_run and office_enabled['action_token'] and n:
                cur.execute('delete from office.action_token where ' + token_cond, (cut,))
                sec['purged'] = int(cur.rowcount or 0)

        # feedback_event：365 天，但被 feedback_case 关联（case_id 非空）的事件保留
        if _table_exists(cur, 'office.feedback_event'):
            cut = base_now - timedelta(days=office_days['feedback_event'])
            event_cond = 'created_at < %s AND case_id IS NULL'
            cur.execute('select count(*) as n from office.feedback_event where ' + event_cond,
                        (cut,))
            n = int(cur.fetchone()['n'])
            sec = out['office']['feedback_event']
            sec['cutoff'] = _iso(cut)
            sec['candidates'] = n
            if not dry_run and office_enabled['feedback_event'] and n:
                cur.execute('delete from office.feedback_event where ' + event_cond, (cut,))
                sec['purged'] = int(cur.rowcount or 0)

        if not dry_run:
            conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        try:
            cur.close()
            conn.close()
        except Exception:                           # noqa: BLE001
            pass

    logger.info(
        '会话记忆清理%s | 会话=%d 消息=%d 摘要=%d 空会话=%d 截止=%s',
        '（dry-run，不删除）' if dry_run else '', out['sessions'], out['messages'],
        out['summaries'], out['empty_sessions'], out['cutoff'])
    logger.info(
        '聊天消息保留清理%s | 到期=%d 本次清理=%d 保留天=%d 截止=%s',
        '（dry-run，仅统计）' if dry_run else '',
        out['chat_messages']['candidates'],
        out['chat_messages']['cleared'], out['chat_messages']['days'],
        out['chat_messages']['cutoff'])
    logger.info(
        '动作/审计保留%s | action_run 候选=%d 清理=%d 启用=%s | audit_log 候选=%d 清理=%d 启用=%s',
        '（dry-run，仅统计）' if dry_run else '',
        out['action_runs']['candidates'], out['action_runs']['purged'],
        out['action_runs']['enabled'], out['audit_logs']['candidates'],
        out['audit_logs']['purged'], out['audit_logs']['enabled'])
    logger.info(
        'office 保留%s | %s',
        '（dry-run，仅统计）' if dry_run else '',
        ' | '.join('%s 候选=%d 清理=%d 启用=%s' % (
            k, v['candidates'], v['purged'], v['enabled'])
            for k, v in out['office'].items()))
    return out


def _tick() -> None:
    try:
        run()
    except Exception as exc:                       # noqa: BLE001 - 定时任务不能把进程带崩
        logger.warning('会话记忆清理失败：%s', exc)


def register(scheduler=None, hour: int = SCHEDULE_HOUR,
             minute: int = SCHEDULE_MINUTE) -> dict:
    """注册每天一次的清理任务（默认 03:10，Asia/Shanghai）。"""
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger

    sch = scheduler
    if sch is None:
        sch = _SCHED.get('s')
        if sch is None:
            sch = BackgroundScheduler(timezone='Asia/Shanghai')
            sch.start()
            _SCHED['s'] = sch
    trig = CronTrigger(hour=int(hour), minute=int(minute), timezone='Asia/Shanghai')
    job = sch.add_job(_tick, trig, id=JOB_ID, replace_existing=True,
                      max_instances=1, coalesce=True)
    return {'on': True, 'job': JOB_ID,
            'cron': '%d %02d * * *' % (int(minute), int(hour)),
            'next': str(getattr(job, 'next_run_time', '') or '')}


def status() -> dict:
    sch = _SCHED.get('s')
    jobs = [{'id': j.id, 'next': str(getattr(j, 'next_run_time', '') or '')}
            for j in sch.get_jobs()] if sch is not None else []
    return {'running': sch is not None, 'jobs': jobs}


def stop() -> None:
    sch = _SCHED.get('s')
    if sch is not None:
        try:
            sch.shutdown(wait=False)
        except Exception:                           # noqa: BLE001
            pass
        _SCHED['s'] = None


if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='会话/消息/动作账本与审计保留清理')
    parser.add_argument('--dry-run', action='store_true', help='只统计，不删')
    parser.add_argument('--days', type=int, default=DEFAULT_DAYS, help='qa 会话原文保留天数')
    parser.add_argument('--chat-days', type=int, default=None,
                        help='ad_chat.chat_message 原文保留天数（默认 90）')
    parser.add_argument('--action-run-days', type=int, default=None,
                        help='ad_chat.action_run 保留天数（默认 180）')
    parser.add_argument('--audit-log-days', type=int, default=None,
                        help='base.audit_log 保留天数（默认 365）')
    parser.add_argument('--purge-action-runs', action='store_true', default=None,
                        help='真正删除到期 action_run（默认只统计）')
    parser.add_argument('--purge-audit-logs', action='store_true', default=None,
                        help='真正删除到期 audit_log（默认只统计）')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s | %(levelname)s | %(message)s')
    print(json.dumps(run(
        dry_run=args.dry_run, days=args.days, chat_message_days=args.chat_days,
        action_run_days=args.action_run_days, audit_log_days=args.audit_log_days,
        purge_action_runs=args.purge_action_runs, purge_audit_logs=args.purge_audit_logs),
        ensure_ascii=False, indent=2))
