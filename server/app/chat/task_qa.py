# -*- coding: utf-8 -*-
"""任务问答（T5 / W83）：从 `ad_chat.chat_task` 读本人的任务，只读。

- `my_tasks(login, status?)`：本人任务列表（标题、状态、截止、是否逾期）+ 计数
- `task_digest(login, period)`：按周/月统计本人已完成、进行中、逾期条数与标题

口径：
- 「本人」= `owner_login`（派给我的任务），不含我发出去的（那在 `/api/chat/todo/sent`）。
- 状态只有 `pending / doing / closed / cancelled` 四个值（`chat_task.status`）。
- `status` 省略时默认只看未完成（pending + doing）；`done` 等同 `closed`。
- 逾期 = 有 `due_at`、未完成、且 `due_at < now`。
- 周从周一起算；月从 1 号起算。已完成按 `closed_at`（空则 `created_at`）落在本期；
  进行中一律按**当前 status**（pending/doing）算，不看建立时间（上月建、本月还在做的也计）。
- `answer` 是给模型/用户直接引用的那句话：本期完成为 0 时固定说「这个月还没有完成的任务」，
  并且不列任何标题，避免编造。
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

from sqlalchemy import text

from app.core.database import SessionLocalChat

STATUSES = ('pending', 'doing', 'closed', 'cancelled')
OPEN = ('pending', 'doing')
_ALIAS = {'open': OPEN, 'done': ('closed',), 'all': STATUSES}
PERIODS = ('week', 'month')


def _iso(v):
    return v.isoformat() if hasattr(v, 'isoformat') else v


def _now():
    return datetime.now().astimezone()


def _login(login: str) -> str:
    return (login or '').strip()


def _statuses(status: str):
    s = (status or '').strip().lower()
    if not s:
        return OPEN
    if s in _ALIAS:
        return _ALIAS[s]
    if s in STATUSES:
        return (s,)
    return OPEN


def _filter(status: str) -> list[str]:
    """`status` 入参 → WHERE 用的状态集合；非法值退回未完成（工具不抛栈）。"""
    return list(_statuses(status))


def _item(r) -> dict:
    now = _now()
    due = r['due_at']
    open_task = r['status'] in OPEN
    overdue = bool(open_task and due is not None and due < now)
    overdue_days = 0
    if overdue:
        overdue_days = max(int((now - due).total_seconds() // 86400), 1)
    return {'id': int(r['id']), 'task_no': r['task_no'], 'title': r['title'],
            'status': r['status'], 'priority': r['priority'],
            'due_at': _iso(due), 'reply_due_at': _iso(r['reply_due_at']),
            'overdue': overdue, 'overdue_days': overdue_days,
            'creator_name': r['creator_name'], 'created_at': _iso(r['created_at']),
            'closed_at': _iso(r['closed_at'])}


def _counts(db, login: str) -> dict:
    rows = db.execute(
        text('SELECT status, count(*) AS n FROM ad_chat.chat_task '
             'WHERE owner_login = :l AND deleted_flag = 0 GROUP BY status'),
        {'l': login}).mappings().all()
    got = {r['status']: int(r['n']) for r in rows}
    out = {s: got.get(s, 0) for s in STATUSES}
    out['total'] = sum(out.values())
    return out


def my_tasks(login: str, status: str = '', limit: int = 100) -> dict:
    """本人任务（默认未完成），新的在前按截止升序。结构稳定：items + counts + total。"""
    login = _login(login)
    if not login:
        return {'login': '', 'filter': [], 'counts': _counts_empty(),
                'items': [], 'total': 0}
    statuses = _filter(status)
    limit = max(1, min(int(limit or 100), 200))
    with SessionLocalChat() as db:
        rows = db.execute(
            text('SELECT id, task_no, title, status, priority, due_at, reply_due_at, '
                 'closed_at, creator_name, created_at FROM ad_chat.chat_task '
                 'WHERE owner_login = :l AND deleted_flag = 0 '
                 'AND status = ANY(:s) '
                 'ORDER BY due_at ASC NULLS LAST, created_at DESC LIMIT :n'),
            {'l': login, 's': statuses, 'n': limit}).mappings().all()
        counts = _counts(db, login)
    items = [_item(r) for r in rows]
    return {'login': login, 'filter': statuses, 'counts': counts,
            'items': items, 'total': len(items)}


def _counts_empty() -> dict:
    out = {s: 0 for s in STATUSES}
    out['total'] = 0
    return out


def _period_since(period: str) -> tuple[str, datetime]:
    p = (period or 'month').strip().lower()
    if p not in PERIODS:
        p = 'month'
    today = date.today()
    if p == 'week':
        start = today - timedelta(days=today.weekday())
    else:
        start = today.replace(day=1)
    return p, datetime.combine(start, time.min).astimezone()


def _answer(out: dict, p: str) -> str:
    """自检句：结果为空时明确说「还没有完成的任务」，不编标题。"""
    label = '这周' if p == 'week' else '这个月'
    done = out['done']['count']
    doing = out['doing']['count']
    overdue = out['overdue']['count']
    if done == 0:
        text = '%s还没有完成的任务。' % label
        extra = []
        if doing:
            extra.append('手上 %d 条在做' % doing)
        if overdue:
            extra.append('%d 条逾期' % overdue)
        return text + ('，'.join(extra) + '。' if extra else '')
    text = '%s完成了 %d 条：%s。' % (label, done, '、'.join(out['done']['titles']))
    if doing > 0:
        text += '手上还有 %d 条在做' % doing
        if overdue:
            text += '，%d 条逾期' % overdue
        text += '。'
    elif overdue:
        text += '%d 条逾期。' % overdue
    return text


def task_digest(login: str, period: str = 'month') -> dict:
    """按周/月统计：已完成条数与标题、进行中条数与标题、当前逾期，另加一句 `answer`。"""
    login = _login(login)
    p, since = _period_since(period)
    out = {'login': login, 'period': p, 'since': _iso(since),
           'until': _iso(_now()),
           'counts': {'done': 0, 'doing': 0, 'overdue': 0},
           'done': {'count': 0, 'titles': []},
           'doing': {'count': 0, 'titles': []},
           'overdue': {'count': 0, 'titles': []},
           'answer': ''}
    if not login:
        out['answer'] = _answer(out, p)
        return out
    with SessionLocalChat() as db:
        done = db.execute(
            text('SELECT title FROM ad_chat.chat_task '
                 'WHERE owner_login = :l AND deleted_flag = 0 AND status = :st '
                 'AND COALESCE(closed_at, created_at) >= :since '
                 'ORDER BY COALESCE(closed_at, created_at) DESC'),
            {'l': login, 'st': 'closed', 'since': since}).scalars().all()
        doing = db.execute(
            text('SELECT title FROM ad_chat.chat_task '
                 'WHERE owner_login = :l AND deleted_flag = 0 AND status = :st '
                 'ORDER BY created_at DESC'),
            {'l': login, 'st': 'doing'}).scalars().all()
        overdue = db.execute(
            text('SELECT title FROM ad_chat.chat_task '
                 'WHERE owner_login = :l AND deleted_flag = 0 '
                 'AND status = ANY(:s) AND due_at IS NOT NULL AND due_at < :now '
                 'ORDER BY due_at ASC'),
            {'l': login, 's': list(OPEN), 'now': _now()}).scalars().all()
    for key, titles in (('done', done), ('doing', doing), ('overdue', overdue)):
        out[key] = {'count': len(titles), 'titles': list(titles)}
        out['counts'][key] = len(titles)
    out['answer'] = _answer(out, p)
    return out
