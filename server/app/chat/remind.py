# -*- coding: utf-8 -*-
"""主动提醒（T7）：到点前后给负责人私聊说一句。

三条触发：
1. 到期前一天（due 日期 = 明天）
2. 到期当天 9:00 之后（due 日期 = 今天且 now >= 09:00）
3. 已逾期（due_at < now；同任务 24 小时内最多一条）

去重账本：`chat_task_notice.dedupe_key='remind:<task>:<YYYY-MM-DD>'`（同任务同自然日一条），
notice_type 复用现有值域 `urge`（W85 边界：不扩 CHECK）。只发负责人+秘书的私聊，
不在群里发、不推系统通知、不改任务状态。
"""
from __future__ import annotations

import json
import logging
import types
from datetime import datetime, time as dtime, timedelta

from sqlalchemy import text

from app.chat import secretary
from app.chat.models import Conversation
from app.core.database import SessionLocalChat

logger = logging.getLogger(__name__)

START_HOUR = dtime(9, 0)
CST = None  # 运行期用当前时区


def _now(now=None):
    return now or datetime.now().astimezone()


def _fmt_when(due: datetime, now: datetime) -> str:
    local = due.astimezone(now.tzinfo) if due.tzinfo else due
    if local < now:
        # 向上取整：逾期 16h 算 1 天、41h 算 2 天，隔天文案不会原文照抄
        days = max(int(((now - local).total_seconds() + 86399) // 86400), 1)
        return '已逾期 %d 天' % days
    day = local.date()
    label = '今天' if day == now.date() else ('明天' if day == now.date() + timedelta(days=1)
                                             else day.isoformat())
    return '%s %s' % (label, local.strftime('%H:%M'))


def _body(task: dict, now: datetime) -> str:
    missing = ''
    advice = task.get('advice') or {}
    if isinstance(advice, dict):
        miss = advice.get('missing') or []
        if isinstance(miss, list) and miss:
            missing = '，还差' + '、'.join(str(x) for x in miss[:3])
    when = _fmt_when(task['due_at'], now)
    head = '「%s」%s' % (task.get('title') or '', when)
    if not when.startswith('已逾期'):
        head += ' 到期'
    return '%s%s。要我先帮你起个草稿吗？' % (head, missing)


def _trigger(task: dict, now: datetime) -> bool:
    due = task.get('due_at')
    if due is None:
        return False
    local = due.astimezone(now.tzinfo) if due.tzinfo else due
    if local < now:
        return True                                   # 逾期
    if local.date() == now.date():
        return now.time() >= START_HOUR               # 当天 9:00 后
    return local.date() == now.date() + timedelta(days=1)   # 明天到期


def _last_remind(db, task_id: int):
    """上一次提醒的逻辑时间（存在 event payload.at，测试注入的 now 也能对上）。"""
    raw = db.execute(text(
        "SELECT payload->>'at' FROM ad_chat.chat_task_event "
        "WHERE task_id = :t AND action = 'urge' AND payload->>'source' = 'remind' "
        "ORDER BY id DESC LIMIT 1"), {'t': int(task_id)}).scalar()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw))
    except ValueError:
        return None


def _dm_conversation(db, task: dict) -> Conversation | None:
    owner = (task.get('owner_login') or '').strip()
    if not owner:
        return None
    from app.chat import memory_store

    try:
        uid = memory_store.resolve_user_id(owner)
    except Exception:                                 # noqa: BLE001
        uid = 0
    actor = types.SimpleNamespace(username=owner, display_name=task.get('owner_name') or owner,
                                  user_id=uid)
    conv, _me = secretary.ensure(db, actor)
    return conv


def _send(task: dict, now: datetime) -> bool:
    # 先只读 + 建/取私聊（secretary.ensure 会自己 commit，不能放在写事务里）
    with SessionLocalChat() as db:
        row = db.execute(text(
            'SELECT * FROM ad_chat.chat_task WHERE id = :i AND deleted_flag = 0'),
            {'i': int(task['id'])}).mappings().first()
        if row is None or row['status'] not in ('pending', 'doing'):
            return False
        task_now = dict(row)
        if not _trigger(task_now, now):
            return False
        last = _last_remind(db, task_now['id'])
        if last is not None:
            last_local = last.astimezone(now.tzinfo) if last.tzinfo else last
            if last_local.date() == now.date() or (now - last_local) < timedelta(hours=24):
                return False
        conv = _dm_conversation(db, task_now)
        if conv is None:
            return False
        conv_id = int(conv.id)

    body = _body(task_now, now)
    key = 'remind:%d:%s' % (int(task_now['id']), now.date().isoformat())
    with SessionLocalChat.begin() as db:
        status = db.execute(text(
            'SELECT status FROM ad_chat.chat_task WHERE id = :i AND deleted_flag = 0'),
            {'i': int(task_now['id'])}).scalar()
        if status not in ('pending', 'doing'):
            return False
        inserted = db.execute(text(
            'INSERT INTO ad_chat.chat_task_notice '
            '(recipient_login, notice_type, task_id, title, content, dedupe_key) '
            'VALUES (:r, :ty, :t, :ti, :c, :k) '
            "ON CONFLICT (dedupe_key) WHERE dedupe_key <> '' DO NOTHING RETURNING id"),
            {'r': (task_now.get('owner_login') or ''), 'ty': 'urge',
             't': int(task_now['id']), 'ti': '提醒：%s' % (task_now.get('title') or ''),
             'c': body, 'k': key}).scalar()
        if inserted is None:
            return False
        db.execute(text(
            "INSERT INTO ad_chat.chat_task_event "
            "(task_id, action, actor_login, actor_name, content, payload) "
            "VALUES (:t, 'urge', 'secretary', '秘书', :c, CAST(:p AS jsonb))"),
            {'t': int(task_now['id']), 'c': body,
             'p': json.dumps({'source': 'remind', 'at': now.isoformat(),
                              'dedupe': key}, ensure_ascii=False)})
        seq = db.execute(text(
            'SELECT last_seq FROM ad_chat.chat_conversation WHERE id = :i FOR UPDATE'),
            {'i': conv_id}).scalar_one()
        db.execute(text('UPDATE ad_chat.chat_conversation SET last_seq = :s WHERE id = :i'),
                   {'s': int(seq) + 1, 'i': conv_id})
        db.execute(text(
            'INSERT INTO ad_chat.chat_message '
            '(conversation_id, seq, sender_login, sender_kind, kind, body) '
            "VALUES (:c, :s, 'secretary', 'bot', 'text', CAST(:b AS jsonb))"),
            {'c': conv_id, 's': int(seq) + 1,
             'b': json.dumps({'text': body}, ensure_ascii=False)})
        return True


def dm_once(task: dict, body: str, key: str, *, notice_type: str = 'assign',
            recipient: str = '') -> dict | None:
    """给任务负责人（或指定的人）私聊发一条（同 key 只一条，账本仍用 chat_task_notice）。

    返回消息体（含 conversation_id / seq），调用方可直接推 WS；已发过返回 None。
    """
    if not task.get('id') or not key:
        return None
    with SessionLocalChat() as db:
        row = db.execute(text(
            'SELECT * FROM ad_chat.chat_task WHERE id = :i AND deleted_flag = 0'),
            {'i': int(task['id'])}).mappings().first()
        if row is None:
            return None
        target_login = (recipient or row['owner_login'] or '').strip()
        if not target_login:
            return None
        from types import SimpleNamespace

        from app.chat import memory_store as _mem

        try:
            uid = _mem.resolve_user_id(target_login)
        except Exception:                             # noqa: BLE001
            uid = 0
        conv, _me = secretary.ensure(db, SimpleNamespace(
            username=target_login,
            display_name=(row['owner_name'] if target_login == row['owner_login'] else '')
            or target_login,
            user_id=uid))
        if conv is None:
            return None
        conv_id = int(conv.id)

    with SessionLocalChat.begin() as db:
        inserted = db.execute(text(
            'INSERT INTO ad_chat.chat_task_notice '
            '(recipient_login, notice_type, task_id, title, content, dedupe_key) '
            'VALUES (:r, :ty, :t, :ti, :c, :k) '
            "ON CONFLICT (dedupe_key) WHERE dedupe_key <> '' DO NOTHING RETURNING id"),
            {'r': target_login, 'ty': notice_type, 't': int(task['id']),
             'ti': (body or '')[:80], 'c': body or '', 'k': key}).scalar()
        if inserted is None:
            return None
        seq = int(db.execute(text(
            'SELECT last_seq FROM ad_chat.chat_conversation WHERE id = :i FOR UPDATE'),
            {'i': conv_id}).scalar_one()) + 1
        db.execute(text('UPDATE ad_chat.chat_conversation SET last_seq = :s WHERE id = :i'),
                   {'s': seq, 'i': conv_id})
        mid = db.execute(text(
            'INSERT INTO ad_chat.chat_message '
            '(conversation_id, seq, sender_login, sender_kind, kind, body) '
            "VALUES (:c, :s, 'secretary', 'bot', 'text', CAST(:b AS jsonb)) RETURNING id"),
            {'c': conv_id, 's': seq, 'b': json.dumps({'text': body}, ensure_ascii=False)}).scalar()
    return {'id': mid, 'conversation_id': conv_id, 'seq': seq, 'sender_login': 'secretary',
            'sender_name': '秘书', 'sender_kind': 'bot', 'kind': 'text',
            'body': {'text': body}, 'reply_to_id': None, 'card_json': None,
            'created_at': None}


def sweep(now: datetime | None = None) -> dict:
    """扫一轮：给命中触发点的在办任务发私聊提醒；返回 {scanned, sent}。"""
    now = _now(now)
    with SessionLocalChat() as db:
        rows = db.execute(text(
            "SELECT id, title, owner_login, owner_name, due_at, advice, status "
            "FROM ad_chat.chat_task "
            "WHERE status IN ('pending','doing') AND deleted_flag = 0 "
            "AND due_at IS NOT NULL")).mappings().all()
    sent = 0
    for r in rows:
        try:
            if _send(dict(r), now):
                sent += 1
        except Exception as exc:                      # noqa: BLE001 - 单条失败不拖累整轮
            logger.warning('remind_failed task=%s: %s', r['id'], exc)
    return {'scanned': len(rows), 'sent': sent}
