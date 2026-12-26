# -*- coding: utf-8 -*-
"""智能体 6 只待办工具的新表实现（W69）。

与已下线的老待办工具保持同名、同入参、同返回结构；底层只写新表
`ad_chat.chat_task` 四张表。状态机按新表四个值：
pending / doing / closed / cancelled。
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime

from sqlalchemy import text

from app.chat import task_store
from app.core.database import SessionLocalChat

_DRAFTS: dict[str, dict] = {}
DRAFT_TTL = 1800


class TodoDraftError(task_store.TodoError):
    pass


# ── 身份（业务库只读，与原实现一致）──────────────────────────────

def _who(login: str) -> dict:
    from app.services import identity as scope

    return scope.who(login)


def _people_candidates(unit_name: str = '', role_code: str = '', keyword: str = '') -> list[dict]:
    from app.services import identity as scope

    return scope.candidates(unit_name=unit_name, role_code=role_code, keyword=keyword)


# ── 草稿（内存 30 分钟，不落库：与原 drafts.py 行为一致）──────────

def _draft_put(me: dict, body: dict) -> str:
    did = uuid.uuid4().hex[:12]
    _DRAFTS[did] = {'login': me.get('login') or '', 'at': time.time(), 'body': body}
    return did


def _draft_get(me: dict, draft_id: str) -> dict:
    row = _DRAFTS.get(str(draft_id or ''))
    if row is None or time.time() - row['at'] >= DRAFT_TTL:
        _DRAFTS.pop(str(draft_id or ''), None)
        raise task_store.TodoError(410, 'TODO_DRAFT_EXPIRED',
                                   '草稿已过期（30 分钟），请重新拟一份')
    if row['login'] != (me.get('login') or ''):
        raise task_store.TodoError(403, 'TODO_FORBIDDEN', '这份草稿不是你拟的')
    return row['body']


def _task_item(t: dict) -> dict:
    now = datetime.now().astimezone()
    overdue = 0
    if t.get('reply_due_at'):
        try:
            rdue = datetime.fromisoformat(str(t['reply_due_at']))
            if rdue < now:
                overdue = 1
        except ValueError:
            pass
    return {'id': t['id'], 'task_no': t['task_no'], 'title': t['title'],
            'status': t['status'], 'level': t['level'], 'inbox_id': 0,
            'creator_name': t['creator_name'], 'owner_name': t['owner_name'],
            'reply_due_at': t['reply_due_at'], 'due_at': t['due_at'],
            'overdue_flag': overdue, 'created_at': t['created_at']}


def todo_list(me: dict, kind: str = 'both', status: str = '', limit: int = 20) -> dict:
    """我的待办：预警已下线（无收件箱），只列新任务表里的任务。"""
    kind = (kind or 'both').strip()
    limit = max(1, min(int(limit or 20), 50))
    out: dict = {'me': me.get('login') or ''}
    if kind in ('alert', 'both'):
        out['inbox'] = {'total': 0, 'items': []}
    if kind in ('task', 'both'):
        rows = task_store.my_open(me.get('login') or '', 50)
        items = [_task_item(t) for t in rows]
        if status:
            items = [x for x in items if x['status'] == status]
        out['tasks'] = {'total': len(rows), 'items': items[:limit]}
    if not out.get('inbox') and not out.get('tasks'):
        out['error'] = 'kind 只能是 alert / task / both'
    return out


def todo_get(me: dict, kind: str, ref_id: int) -> dict:
    """一条任务详情（预警已下线）。"""
    kind = (kind or '').strip()
    if kind == 'alert':
        raise task_store.TodoError(404, 'TODO_NOT_FOUND', '预警不在新任务表里')
    if kind == 'task':
        return task_store.task_detail(me.get('login') or '', int(ref_id),
                                      is_admin=bool(me.get('is_admin')))
    raise task_store.TodoError(422, 'TODO_KIND', 'kind 只能是 alert 或 task')


def todo_people(me: dict, unit_name: str = '', role_code: str = '',
                keyword: str = '') -> dict:
    items = _people_candidates(unit_name=unit_name, role_code=role_code, keyword=keyword)
    mine = int(me.get('level', -1))
    for p in items:
        diff = int(p.get('level', -1)) - mine
        p['can_owner'] = diff in (1, -1) or (diff == 0 and p.get('dept_id') == me.get('dept_id'))
        p['can_collab'] = abs(diff) <= 1
        p['can_cc'] = True
    return {'me': {'login': me.get('login') or '', 'level': mine,
                   'dept_id': me.get('dept_id') or 0},
            'items': items}


def todo_task_draft(me: dict, *, title: str, owner_login: str, inbox_id: int = 0,
                    task_id: int = 0, requirement: str = '', level: str = 'mid',
                    reply_hours: int | None = None, due_days: int | None = None,
                    collab=(), cc=(), auto_close: bool = False) -> dict:
    """拟一份任务草稿（不落库）：平级派单，只校验负责人在职。"""
    problems: list[str] = []
    owner: dict = {}
    owner_login = (owner_login or '').strip()
    if owner_login:
        try:
            owner = _who(owner_login)
        except Exception as exc:                    # noqa: BLE001 - 业务库不可用
            problems.append('查负责人失败：%s' % type(exc).__name__)
        if not owner.get('employee_id'):
            problems.append('这个登录名在业务库里找不到在职员工：%s' % owner_login)
    else:
        problems.append('负责人不能为空')
    if not (title or '').strip():
        problems.append('标题不能为空')
    body = {'title': (title or '').strip(), 'requirement': requirement or '',
            'owner_login': owner_login, 'owner_name': owner.get('name') or '',
            'inbox_id': int(inbox_id or 0), 'task_id': int(task_id or 0),
            'level': level if level in task_store.LEVELS else 'mid',
            'reply_hours': reply_hours, 'due_days': due_days,
            'collab': list(collab), 'cc': list(cc),
            'auto_close': bool(auto_close)}
    did = _draft_put(me, body)
    return {'draft_id': did, 'ok': not problems, 'problems': problems,
            'task': body,
            'next': ('确认无误后调 todo_task_create(draft_id=%s)' % did) if not problems
                    else '先把 problems 里的问题改掉，再重新拟'}


def todo_task_create(me: dict, draft_id: str) -> dict:
    """按草稿真写 chat_task；返回字段与原工具一致。"""
    body = _draft_get(me, draft_id)
    owner_name = body.get('owner_name') or ''
    if not owner_name:
        try:
            owner_name = _who(body.get('owner_login') or '').get('name') or ''
        except Exception:                           # noqa: BLE001
            owner_name = ''
    task = task_store.create_task(
        me, title=body.get('title') or '', requirement=body.get('requirement') or '',
        owner_login=body.get('owner_login') or '',
        level=body.get('level') or 'mid',
        reply_hours=body.get('reply_hours'), due_days=body.get('due_days'),
        collab=body.get('collab') or (), cc=body.get('cc') or (),
        auto_close=bool(body.get('auto_close')),
        owner_name=owner_name, source='agent',
        dedupe_key='tool:%s' % str(draft_id))
    _DRAFTS.pop(str(draft_id), None)
    return {'task_no': task['task_no'], 'id': task['id'], 'status': task['status'],
            'title': task['title'], 'owner_name': task['owner_name'],
            'reply_due_at': task['reply_due_at']}


# ── 动作 ─────────────────────────────────────────────────────────

def _lock(db, task_id: int):
    r = db.execute(text(
        'SELECT * FROM ad_chat.chat_task WHERE id = :i AND deleted_flag = 0 FOR UPDATE'),
        {'i': int(task_id)}).mappings().first()
    if r is None:
        raise task_store.TodoError(404, 'TODO_NOT_FOUND', '没有这个任务')
    return r


def _out(db, task_id: int) -> dict:
    return task_store._task_out(db, _lock(db, task_id))


def _act(me: dict, task_id: int, action: str, body_text: str = '', files=None) -> dict:
    # 事件表 CHECK 只允许 dispatch/receipt/urge/close/cancel/reassign/note；
    # 接单/拒接/确认/打回映射成 note/close，真实动作名放 payload。
    ev_action = {'accept': 'note', 'decline': 'note', 'confirm': 'close',
                 'reject': 'note'}.get(action, action)
    # 通知表 CHECK 只允许 assign/urge/receipt；接单/拒接/打回按 assign，确认按 receipt。
    ntype = {'accept': 'assign', 'decline': 'assign',
             'confirm': 'receipt', 'reject': 'assign', 'cancel': 'assign'}.get(action, action)
    login = me.get('login') or ''
    action = (action or '').strip()

    if action == 'receipt':
        return task_store.close_by_receipt(me, task_id, text=body_text, files=files)
    if action == 'urge':
        return task_store.urge(me, task_id, text=body_text)

    with SessionLocalChat.begin() as db:
        r = _lock(db, task_id)
        now = datetime.now().astimezone()
        before = r['status']
        is_creator = r['creator_login'] == login or bool(me.get('is_admin'))
        is_owner = r['owner_login'] == login
        title = r['title']

        if action == 'accept':
            if not is_owner:
                raise task_store.TodoError(403, 'TODO_FORBIDDEN', '你不是这个任务的负责人')
            if before != 'pending':
                raise task_store.TodoError(409, 'TODO_STATE', '当前状态 %s 不能接单' % before)
            db.execute(text("UPDATE ad_chat.chat_task SET status='doing', updated_at=:n "
                            'WHERE id=:i'), {'n': now, 'i': int(task_id)})
            task_store._event(db, task_id, ev_action, me, from_status=before,
                              to_status='doing', content=body_text or '', payload={'action': action})
            task_store._notice(db, r['creator_login'], ntype, task_id,
                              '任务已接单：%s' % title, (body_text or '')[:200])
        elif action == 'decline':
            if not is_owner:
                raise task_store.TodoError(403, 'TODO_FORBIDDEN', '你不是这个任务的负责人')
            if before != 'pending':
                raise task_store.TodoError(409, 'TODO_STATE', '当前状态 %s 不能拒接' % before)
            task_store._event(db, task_id, ev_action, me, from_status=before,
                             to_status=before, content=body_text or '')
            task_store._notice(db, r['creator_login'], ntype, task_id,
                              '任务被拒接：%s' % title, (body_text or '')[:200])
        elif action in ('confirm', 'reject'):
            if not is_creator:
                raise task_store.TodoError(403, 'TODO_FORBIDDEN', '你不是这个任务的发起人')
            if before in ('closed', 'cancelled'):
                raise task_store.TodoError(409, 'TODO_STATE', '任务已结束')
            if action == 'confirm':
                db.execute(text("UPDATE ad_chat.chat_task SET status='closed', "
                                "closed_at=:n, close_reason='human_confirmed', updated_at=:n "
                                'WHERE id=:i'), {'n': now, 'i': int(task_id)})
                task_store._event(db, task_id, ev_action, me, from_status=before,
                                 to_status='closed', content=body_text or '', payload={'action': action})
                task_store._notice(db, r['owner_login'], ntype, task_id,
                                  '任务已闭环：%s' % title, (body_text or '')[:200])
            else:
                db.execute(text("UPDATE ad_chat.chat_task SET status='doing', "
                                'updated_at=:n WHERE id=:i'), {'n': now, 'i': int(task_id)})
                task_store._event(db, task_id, ev_action, me, from_status=before,
                                 to_status='doing', content=body_text or '', payload={'action': action})
                task_store._notice(db, r['owner_login'], ntype, task_id,
                                  '任务被打回：%s' % title, (body_text or '')[:200])
        elif action == 'cancel':
            if not is_creator:
                raise task_store.TodoError(403, 'TODO_FORBIDDEN', '你不是这个任务的发起人')
            if before in ('closed', 'cancelled'):
                raise task_store.TodoError(409, 'TODO_STATE', '任务已结束，不能撤回')
            db.execute(text("UPDATE ad_chat.chat_task SET status='cancelled', closed_at=:n, "
                            "close_reason='cancelled', updated_at=:n WHERE id=:i"),
                       {'n': now, 'i': int(task_id)})
            task_store._event(db, task_id, 'cancel', me, from_status=before,
                             to_status='cancelled', content=body_text or '', payload={'action': action})
            task_store._notice(db, r['owner_login'], ntype, task_id,
                              '任务已撤回：%s' % title, (body_text or '')[:200])
        elif action == 'reassign':
            if not is_creator:
                raise task_store.TodoError(403, 'TODO_FORBIDDEN', '你不是这个任务的发起人')
            raise task_store.TodoError(422, 'TODO_CHAIN', '改派要给 owner_login')
        else:
            raise task_store.TodoError(422, 'TODO_ACTION', '不认识的动作：%s' % action)
        return _out(db, task_id)


def todo_act(me: dict, kind: str, ref_id: int, action: str, text: str = '',
             files=()) -> dict:
    """对一条任务执行动作（写操作，调用前必须得到人的明确同意）。"""
    if (kind or '').strip() != 'task':
        raise task_store.TodoError(404, 'TODO_NOT_FOUND', '预警不在新任务表里')
    out = _act(me, int(ref_id), action, text or '', list(files or []))
    return {'kind': 'task', 'id': out.get('id'), 'status': out.get('status'),
            'title': out.get('title'), 'action': action}


TOOLS = ['todo_list', 'todo_get', 'todo_people', 'todo_task_draft',
         'todo_task_create', 'todo_act']
