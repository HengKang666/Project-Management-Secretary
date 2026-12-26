# -*- coding: utf-8 -*-
"""首页聚合（RUN-01 / 后端设计 §4.1）：我的业务动作草稿 + /api/chat/todo/my +
跨会话待确认任务草稿（仅本人）；数字与现有 /api/chat/secretary/brief、/api/chat/todo/my 对齐。"""
from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import text

from app.core.database import SessionLocalChat

logger = logging.getLogger(__name__)


def _iso(v):
    return v.isoformat() if hasattr(v, 'isoformat') else v


def _now():
    from app.chat.task_view import CST

    return datetime.now(CST)


def _action_drafts(actor) -> list[dict]:
    try:
        from app.actions import drafts

        rows = drafts.list_mine(actor.username) or []
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office home action drafts failed: %s', exc)
        rows = []
    out = []
    for r in rows:
        if r.get('status') != 'pending':
            continue
        card = r.get('card') or {}
        title = card.get('title') or ('业务动作：%s' % (r.get('action_id') or ''))
        out.append({
            'kind': 'action_draft', 'id': int(r['draft_id']), 'title': title,
            'source': 'action', 'source_kind': 'action',
            'action_id': r.get('action_id') or '',
            'due_at': r.get('expires_at'), 'status': r.get('status') or 'pending',
            'overdue': False,
            'href': '/actions/%d' % int(r['draft_id']),
            'draft_id': int(r['draft_id']), 'request_id': r.get('request_id') or '',
            'created_at': r.get('created_at'),
            'need_second_confirm': bool(r.get('need_second_confirm')),
        })
    return out


def _task_drafts(actor) -> list[dict]:
    try:
        with SessionLocalChat() as db:
            rows = db.execute(text("""
                SELECT d.id, d.message_id, d.conversation_id, d.payload, d.created_at,
                       c.name AS conv_name
                FROM ad_chat.chat_task_draft d
                JOIN ad_chat.chat_conversation c ON c.id = d.conversation_id
                    AND c.deleted_flag = 0
                JOIN ad_chat.chat_member m ON m.conversation_id = d.conversation_id
                    AND m.login = :l AND m.deleted_flag = 0
                WHERE d.status = 'pending' AND d.created_by = :l
                ORDER BY d.id DESC LIMIT 100"""), {'l': actor.username}).mappings().all()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office home task drafts failed: %s', exc)
        rows = []
    out = []
    for r in rows:
        p = r.get('payload') or {}
        owner = p.get('owner')
        if isinstance(owner, dict):
            owner_name = owner.get('name') or owner.get('login') or ''
            owner_login = owner.get('login') or ''
        else:
            owner_name = ''
            owner_login = str(owner or '')
        due = p.get('due') or p.get('due_at')
        out.append({
            'kind': 'draft', 'id': int(r['id']),
            'title': str(p.get('title') or '').strip() or '待确认任务草稿',
            'source': 'task', 'source_kind': 'task',
            'due_at': due, 'status': 'pending', 'overdue': False,
            'href': '/chat?conv=%s&msg=%s&draft=%s' % (
                r['conversation_id'], r['message_id'], r['id']),
            'draft_id': int(r['id']), 'conversation_id': int(r['conversation_id']),
            'message_id': int(r['message_id']) if r.get('message_id') else None,
            'owner_login': owner_login, 'owner_name': owner_name,
            'created_at': _iso(r.get('created_at')),
        })
    return out


def _task_items(actor) -> list[dict]:
    from app.chat import task_store
    from app.chat.task_view import CST, rfc3339

    now = rfc3339(datetime.now(CST))
    out = []
    try:
        tasks = task_store.my_open(actor.username, 100) or []
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office home tasks failed: %s', exc)
        tasks = []
    for t in tasks:
        due = t.get('due_at')
        overdue = bool(due and str(due) < now)
        out.append({
            'kind': 'task', 'id': int(t['id']), 'title': t.get('title') or '',
            'source': t.get('source_kind') or 'chat',
            'source_kind': t.get('source_kind') or 'chat',
            'due_at': due, 'status': t.get('status') or '',
            'overdue': overdue,
            'href': '/tasks/%d' % int(t['id']),
            'conversation_id': t.get('conversation_id'),
            'message_id': t.get('message_id'),
            'priority': t.get('level'),
        })
    return out


def _mention_unread(actor) -> int:
    try:
        with SessionLocalChat() as db:
            n = db.execute(text("""
                SELECT count(*) FROM ad_chat.chat_message m
                JOIN ad_chat.chat_member me ON me.conversation_id = m.conversation_id
                    AND me.login = :l AND me.deleted_flag = 0
                JOIN ad_chat.chat_conversation c ON c.id = m.conversation_id
                    AND c.deleted_flag = 0
                WHERE m.deleted_flag = 0 AND m.recall_flag = 0
                  AND m.seq > me.last_read_seq AND m.sender_login <> :l
                  AND (m.body -> 'mentions') ? :l"""), {'l': actor.username}).scalar()
        return int(n or 0)
    except Exception:                                   # noqa: BLE001
        return 0


def _greeting(actor) -> str:
    hour = datetime.now().hour
    if hour < 6:
        word = '夜深了'
    elif hour < 9:
        word = '早上好'
    elif hour < 12:
        word = '上午好'
    elif hour < 14:
        word = '中午好'
    elif hour < 18:
        word = '下午好'
    else:
        word = '晚上好'
    name = getattr(actor, 'display_name', '') or getattr(actor, 'username', '') or ''
    return ('%s，%s' % (word, name)).strip('，')


def _bundle(actor) -> dict:
    action = _action_drafts(actor)
    tdraft = _task_drafts(actor)
    tasks = _task_items(actor)
    pending = action + tdraft
    return {'action_drafts': action, 'task_drafts': tdraft, 'pending': pending,
            'tasks': tasks, 'unread': _mention_unread(actor)}


def home(actor, limit: int = 50) -> dict:
    b = _bundle(actor)
    limit = max(1, min(int(limit or 50), 200))
    tasks = b['tasks']
    overdue_tasks = [x for x in tasks if x['overdue']]
    normal_tasks = [x for x in tasks if not x['overdue']]
    # 首页待办：逾期的先放，再待确认草稿，再其余待办；总数与 /todo/my 任务数一致
    todo = (overdue_tasks + b['pending'] + normal_tasks)[:limit]
    counts = {
        'pending_confirm': len(b['pending']),
        'todo_today': len(tasks),
        'overdue': len(overdue_tasks),
        'unread': b['unread'],
    }
    return {
        'greeting': _greeting(actor),
        'counts': counts,
        'todo': todo,
        'unread': b['unread'],
        'recent_runs': _recent_runs(actor),
    }


def today(actor, limit: int = 50) -> dict:
    b = _bundle(actor)
    limit = max(1, min(int(limit or 50), 200))
    groups = {
        'pending_confirm': b['pending'][:limit],
        'todo': [x for x in b['tasks'] if not x['overdue']][:limit],
        'overdue': [x for x in b['tasks'] if x['overdue']][:limit],
    }
    tasks = b['tasks']
    return {
        'counts': {
            'pending_confirm': len(b['pending']),
            'todo_today': len(tasks),
            'overdue': len([x for x in tasks if x['overdue']]),
            'unread': b['unread'],
        },
        'groups': groups,
        'todo': (groups['overdue'] + groups['pending_confirm'] + groups['todo'])[:limit],
        'limit': limit,
    }


def brief(actor) -> dict:
    """与 /api/chat/secretary/brief 同口径（today/overdue/next_due_title）+ draft_count/overdue_count。"""
    from app.chat import task_store
    from app.chat.task_view import CST, rfc3339

    now = rfc3339(datetime.now(CST))
    try:
        tasks = task_store.my_open(actor.username, 100) or []
    except Exception:                                   # noqa: BLE001
        tasks = []
    overdue = 0
    next_title = None
    for t in tasks:
        due = t.get('due_at')
        if due and str(due) < now:
            overdue += 1
        elif due and next_title is None:
            next_title = t.get('title') or ''
    b = _bundle(actor)
    return {
        'today': len(tasks),
        'overdue': overdue,
        'next_due_title': next_title,
        'draft_count': len(b['pending']),
        'overdue_count': overdue,
        'pending_confirm': len(b['pending']),
    }


def _recent_runs(actor, limit: int = 5) -> list[dict]:
    try:
        with SessionLocalChat() as db:
            rows = db.execute(text("""
                SELECT id, intent_code, intent_rule_id, confidence, status, created_at,
                       route_trace
                FROM qa.agent_run WHERE user_id = :u
                ORDER BY created_at DESC LIMIT :n"""),
                {'u': int(getattr(actor, 'user_id', 0) or 0), 'n': int(limit)}).mappings().all()
    except Exception:                                   # noqa: BLE001
        return []
    out = []
    for r in rows:
        rt = r.get('route_trace') or {}
        if isinstance(rt, str):
            try:
                import json
                rt = json.loads(rt)
            except ValueError:
                rt = {}
        out.append({
            'run_id': str(r['id']), 'intent_code': r.get('intent_code') or '',
            'route_code': (rt or {}).get('route_code') or r.get('intent_code') or '',
            'intent_rule_code': (rt or {}).get('intent_rule_code') or '',
            'confidence': float(r.get('confidence') or 0),
            'status': r.get('status') or '', 'created_at': _iso(r.get('created_at')),
        })
    return out
