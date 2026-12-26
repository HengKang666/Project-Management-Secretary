# -*- coding: utf-8 -*-
"""聊天工作台任务域：读写 `ad_chat.chat_task` 四张表（2026-12-10 方案 §2）。

本轮只切换聊天侧四条链路（确认建任务、我的/发出的、回执、催办）。
老 `/api/todo/*` 已下线（410），本模块是聊天任务的唯一读写入口。

返回形状与老 store 的 `_task_out` 对齐，`app/chat/task_view.to_task()` 不用改。
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta

from sqlalchemy import text as sql_text

from app.core.database import SessionLocalChat

logger = logging.getLogger(__name__)

OPEN_TASK = ('pending', 'doing')
LEVELS = ('high', 'mid', 'low')
# 回执时限默认：高 24 小时 / 中 3 天 / 低 7 天（沿用老口径）
REPLY_HOURS = {'high': 24, 'mid': 72, 'low': 168}


class TodoError(Exception):
    """带错误码的业务错（口径与已下线的老待办错误一致）。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _iso(v):
    return v.isoformat() if hasattr(v, 'isoformat') else v


def _now():
    return datetime.now().astimezone()


def _dispatch_source(db, task_id: int) -> str:
    """任务来源（dispatch 事件 payload.source）；老任务可能为空。"""
    raw = db.execute(sql_text(
        "SELECT payload->>'source' FROM ad_chat.chat_task_event "
        "WHERE task_id = :t AND action = 'dispatch' ORDER BY id LIMIT 1"),
        {'t': int(task_id)}).scalar()
    return str(raw or '')


def _notify_new(event: str, task_id: int, *, actor_login: str = '', title: str = '',
                body: str = '', deliveries_out: list | None = None) -> None:
    """通知任务（source=notification）走 office.notification；失败只记日志不挡任务。

    `deliveries_out` 非 None 时把待推 WS 的消息交回调用方（异步端点拿到后 await 推送）；
    否则同步调用只落库，当前线程有事件循环时尽力排一个 WS 推送。
    """
    try:
        from app.office import notifications

        res = notifications.notify_task_event(
            int(task_id), event, actor_login=actor_login, title=title, body=body)
        if res and res.get('deliveries'):
            if deliveries_out is not None:
                deliveries_out.extend(res['deliveries'])
            else:
                notifications.push_deliveries_best_effort(res['deliveries'])
    except Exception as exc:                                # noqa: BLE001
        logger.warning('task new notification failed event=%s task=%s: %s',
                       event, task_id, exc)


def _owner_assignee(r) -> dict:
    return {'login_name': r['owner_login'], 'name': r['owner_name'],
            'part': 'owner', 'state': 'accepted', 'dept_id': 0,
            'role_code': '', 'decline_reason': ''}


def _events(db, task_id: int, *, ascending: bool = False) -> list[dict]:
    order = 'ASC' if ascending else 'DESC'
    rows = db.execute(sql_text(
        'SELECT id, action, actor_login, actor_name, from_status, to_status, '
        'content, payload, created_at FROM ad_chat.chat_task_event '
        'WHERE task_id = :t ORDER BY created_at %s, id %s' % (order, order)),
        {'t': int(task_id)}).mappings().all()
    return [{'id': e['id'], 'action': e['action'], 'actor_name': e['actor_name'],
             'actor_login': e['actor_login'], 'from_status': e['from_status'],
             'to_status': e['to_status'], 'content': e['content'],
             'payload': e['payload'] or {},
             'created_at': _iso(e['created_at'])} for e in rows]


def _latest_receipt(db, task_id: int) -> dict | None:
    return db.execute(sql_text(
        'SELECT text, files, created_at FROM ad_chat.chat_task_receipt '
        'WHERE task_id = :t ORDER BY created_at DESC, id DESC LIMIT 1'),
        {'t': int(task_id)}).mappings().first()


def _receipt_files(v) -> list[dict]:
    """回执凭证：可选，结构与上传接口一致（url/file_name/file_size/mime/file_id）。"""
    if v in (None, [], ()):
        return []
    if not isinstance(v, list):
        raise TodoError(400, 'BAD_FILES', 'files 必须是数组')
    if len(v) > 20:
        raise TodoError(400, 'BAD_FILES', '一次最多 20 个凭证')
    out = []
    for item in v:
        if not isinstance(item, dict) or not str(item.get('url') or '').strip():
            raise TodoError(400, 'BAD_FILES', '每个凭证都要有 url')
        try:
            size = int(item.get('file_size') or item.get('size') or 0)
        except (TypeError, ValueError):
            size = 0
        out.append({'url': str(item.get('url')).strip(),
                    'file_name': str(item.get('file_name') or item.get('name') or '').strip(),
                    'file_size': size,
                    'mime': str(item.get('mime') or item.get('file_type') or '').strip(),
                    'file_id': str(item.get('file_id') or '').strip()})
    return out


def _source_kind(r) -> str:
    """来源：预警派单用 `alert:` 前缀的幂等键（W69 约定），其余都算聊天。"""
    key = str(r['dedupe_key'] or '')
    return 'alert' if key.startswith('alert:') else 'chat'


ADVICE_TRACE_CONTENT = '建议依据（查了什么）'


def advice_trace_payload(advice) -> dict:
    """把 advice.trace 转成事件 payload；建议还没生成时是 pending 占位。"""
    advice = advice if isinstance(advice, dict) else {}
    trace = advice.get('trace') if isinstance(advice.get('trace'), dict) else {}
    documents = trace.get('documents')
    if documents is None:                       # 老 advice 没有 trace：从 sources 兜底
        documents = [{'id': s.get('doc_id'), 'title': s.get('doc_name') or '',
                      'score': s.get('score') or 0, 'match': s.get('match') or ''}
                     for s in (advice.get('sources') or []) if isinstance(s, dict)]
    return {'source': 'advice',
            'engine': trace.get('engine') or ('template' if advice else 'pending'),
            'elapsed_ms': int(trace.get('elapsed_ms') or 0),
            'documents': list(documents or []),
            'tools': list(trace.get('tools') or [])}


def set_advice_trace(task_id: int, trace: dict, db=None) -> None:
    """写/更新这条任务唯一的一条「查了什么」事件（同任务只留一条，不重复插）。"""
    payload = json.dumps(trace, ensure_ascii=False)
    sql_update = sql_text(
        "UPDATE ad_chat.chat_task_event SET payload = CAST(:p AS jsonb), content = :c "
        "WHERE id = (SELECT id FROM ad_chat.chat_task_event WHERE task_id = :t "
        "            AND action = 'note' AND payload->>'source' = 'advice' "
        "            ORDER BY id DESC LIMIT 1)")
    sql_insert = sql_text(
        "INSERT INTO ad_chat.chat_task_event "
        "(task_id, action, actor_login, actor_name, content, payload) "
        "VALUES (:t, 'note', 'secretary', '秘书', :c, CAST(:p AS jsonb))")
    args = {'t': int(task_id), 'c': ADVICE_TRACE_CONTENT, 'p': payload}
    if db is not None:
        if not db.execute(sql_update, args).rowcount:
            db.execute(sql_insert, args)
        return
    with SessionLocalChat.begin() as db:
        if not db.execute(sql_update, args).rowcount:
            db.execute(sql_insert, args)


def _task_out(db, r, *, with_events: bool = True) -> dict:
    receipt = _latest_receipt(db, r['id']) or {}
    receipt_files = receipt.get('files') or []
    return {
        'id': r['id'], 'task_no': r['task_no'], 'title': r['title'],
        'status': r['status'], 'level': r['priority'], 'inbox_id': 0,
        'creator_name': r['creator_name'], 'owner_name': r['owner_name'],
        'reply_due_at': _iso(r['reply_due_at']), 'due_at': _iso(r['due_at']),
        'overdue_flag': 0, 'created_at': _iso(r['created_at']),
        'requirement': '', 'source': _source_kind(r), 'source_kind': _source_kind(r),
        'creator_login': r['creator_login'],
        'root_task_id': 0, 'parent_task_id': 0,
        'receipt_text': receipt.get('text') or '',
        'receipt_files': receipt_files,
        'voucher_count': len(receipt_files),
        'receipt_at': _iso(receipt.get('created_at')),
        'closed_at': _iso(r['closed_at']), 'close_reason': r['close_reason'],
        'escalate_level': 0, 'updated_at': _iso(r['updated_at']),
        'conversation_id': r['conversation_id'],
        'message_id': r['source_message_id'],
        'done_way': r['done_way'], 'standard': r['standard'], 'basis': r['basis'],
        'advice_json': r['advice'],
        'assignees': [_owner_assignee(r)],
        'events': _events(db, r['id']) if with_events else [],
        'inbox': None,
    }


def _row(db, task_id: int, *, lock: bool = False):
    # W161：任务不走软删（撤回用 cancelled）；deleted_flag=1 视为已清理/隐藏，按 id 也不返回。
    stmt = 'SELECT * FROM ad_chat.chat_task WHERE id = :i AND deleted_flag = 0'
    if lock:
        stmt += ' FOR UPDATE'
    return db.execute(sql_text(stmt), {'i': int(task_id)}).mappings().first()


def task_detail(login: str, task_id: int, is_admin: bool = False) -> dict:
    with SessionLocalChat() as db:
        r = _row(db, task_id)
        if r is None:
            raise TodoError(404, 'TODO_NOT_FOUND', '没有这个任务')
        if not is_admin and login not in (r['creator_login'], r['owner_login']):
            raise TodoError(403, 'TODO_FORBIDDEN', '你不是这个任务的发起人或负责人')
        return _task_out(db, r)


def my_open(login: str, limit: int = 100) -> list[dict]:
    with SessionLocalChat() as db:
        rows = db.execute(sql_text(
            'SELECT * FROM ad_chat.chat_task '
            'WHERE owner_login = :l AND status IN (:s1, :s2) AND deleted_flag = 0 '
            'ORDER BY due_at ASC NULLS LAST, created_at DESC LIMIT :n'),
            {'l': login, 's1': 'pending', 's2': 'doing', 'n': int(limit)}).mappings().all()
        return [_task_out(db, r, with_events=False) for r in rows]


def sent(login: str, limit: int = 100) -> list[dict]:
    with SessionLocalChat() as db:
        rows = db.execute(sql_text(
            'SELECT * FROM ad_chat.chat_task '
            'WHERE creator_login = :l AND deleted_flag = 0 '
            'ORDER BY created_at DESC LIMIT :n'),
            {'l': login, 'n': int(limit)}).mappings().all()
        return [_task_out(db, r, with_events=False) for r in rows]


def latest_task_for(conversation_id: int, owner_login: str) -> dict | None:
    with SessionLocalChat() as db:
        r = db.execute(sql_text(
            'SELECT id, title, conversation_id, source_message_id FROM ad_chat.chat_task '
            'WHERE conversation_id = :c AND owner_login = :l '
            'AND status IN (:s1, :s2) AND deleted_flag = 0 '
            'ORDER BY created_at DESC, id DESC LIMIT 1'),
            {'c': int(conversation_id), 'l': owner_login,
             's1': 'pending', 's2': 'doing'}).mappings().first()
    if r is None:
        return None
    return {'id': r['id'], 'title': r['title'],
            'conversation_id': r['conversation_id'],
            'message_id': r['source_message_id']}


def _event(db, task_id: int, action: str, me: dict, *, from_status: str = '',
           to_status: str = '', content: str = '', payload: dict | None = None) -> None:
    db.execute(sql_text(
        'INSERT INTO ad_chat.chat_task_event '
        '(task_id, action, actor_login, actor_name, from_status, to_status, content, payload) '
        'VALUES (:t, :a, :l, :n, :f, :to, :c, CAST(:p AS jsonb))'),
        {'t': int(task_id), 'a': action, 'l': me.get('login') or '',
         'n': me.get('name') or '', 'f': from_status or '', 'to': to_status or '',
         'c': content or '', 'p': json.dumps(payload or {}, ensure_ascii=False)})


def _notice(db, login: str, notice_type: str, task_id: int, title: str,
            content: str = '', dedupe_key: str = '') -> int:
    """一条通知；dedupe_key 冲突时不新增，返回已有的 id（0 = 收件人为空）。"""
    login = (login or '').strip()
    if not login:
        return 0
    if not dedupe_key:
        dedupe_key = '%s:%s:%s:%s' % (notice_type, task_id, login, date.today().isoformat())
    row = db.execute(sql_text(
        'INSERT INTO ad_chat.chat_task_notice '
        '(recipient_login, notice_type, task_id, title, content, dedupe_key) '
        'VALUES (:r, :ty, :t, :ti, :c, :k) '
        "ON CONFLICT (dedupe_key) WHERE dedupe_key <> '' DO NOTHING RETURNING id"),
        {'r': login, 'ty': notice_type, 't': int(task_id), 'ti': title or '',
         'c': content or '', 'k': dedupe_key}).scalar()
    if row:
        return row
    return int(db.execute(sql_text(
        'SELECT id FROM ad_chat.chat_task_notice WHERE dedupe_key = :k'),
        {'k': dedupe_key}).scalar_one())


_ADVICE_KEYS = ('steps', 'basis', 'risks', 'missing')


def _advice_json(v) -> dict | None:
    """只收 {steps,basis,risks,missing} 四键数组（口径同老 store，接口行为不变）。

    兼容 2026-12-10 之前的老结构：`reasons` 并入 `basis`。
    """
    if v is None:
        return None
    if not isinstance(v, dict):
        raise TodoError(400, 'BAD_ADVICE', 'advice 必须是对象')
    if not v:
        return {}
    out = {}
    for k in _ADVICE_KEYS:
        items = v.get(k)
        if items is None and k == 'basis':
            items = v.get('reasons')
        if items is None:
            items = []
        if not isinstance(items, list):
            raise TodoError(400, 'BAD_ADVICE', 'advice.%s 必须是数组' % k)
        if any(isinstance(x, (dict, list)) or x is None for x in items):
            raise TodoError(400, 'BAD_ADVICE', 'advice.%s 的元素必须是标量' % k)
        out[k] = list(items)
    # T12：执行建议挂知识库出处（三级引用）与「无出处」标记。
    if v.get('sources') is not None:
        srcs = v.get('sources')
        if not isinstance(srcs, list):
            raise TodoError(400, 'BAD_ADVICE', 'advice.sources 必须是数组')
        clean_srcs = []
        for s in srcs[:6]:
            if not isinstance(s, dict):
                raise TodoError(400, 'BAD_ADVICE', 'advice.sources 的元素必须是对象')
            clean_srcs.append({k: s.get(k) for k in
                               ('n', 'doc_id', 'chunk_id', 'doc_name', 'version_no',
                                'heading_path', 'snippet', 'score', 'match')
                               if s.get(k) is not None})
        out['sources'] = clean_srcs
    if 'generic' in v:
        out['generic'] = bool(v.get('generic'))
    # W118：引擎/耗时/命中文档（展示「查了什么」用），原样带上
    if isinstance(v.get('trace'), dict):
        out['trace'] = v['trace']
    return out


def _next_task_no(db) -> str:
    day = date.today()
    db.execute(sql_text('SELECT pg_advisory_xact_lock(:k)'),
               {'k': int(day.strftime('%Y%m%d'))})
    prefix = 'T' + day.strftime('%Y%m%d') + '-'
    last = db.execute(sql_text(
        'SELECT max(task_no) FROM ad_chat.chat_task WHERE task_no LIKE :p'),
        {'p': prefix + '%'}).scalar()
    seq = int(str(last).rsplit('-', 1)[1]) + 1 if last else 1
    return '%s%04d' % (prefix, seq)


def create_task(me: dict, *, title: str, requirement: str = '', owner_login: str,
                inbox_id: int = 0, level: str = 'mid', reply_hours: int | None = None,
                due_days: int | None = None, due_at=None, collab=(), cc=(),
                auto_close: bool = False, conversation_id: int | None = None,
                message_id: int | None = None, done_way: str = '', standard: str = '',
                basis: str = '', advice_json: dict | None = None,
                dedupe_key: str = '', flat: bool = False,
                owner_name: str = '', source_text: str = '',
                source: str = '', skip_notice: bool = False) -> dict:
    """建任务：写主表 + dispatch 事件 + 负责人 assign 通知。

    `dedupe_key` 唯一（方案 §2.8），重复确认同一草稿直接返回已有任务。
    `source` 只写进 dispatch 事件 payload（alert/digest/chat），便于追溯来源。
    `skip_notice=True`：跳过旧的 chat_task_notice assign（通知直派任务用，改走
    office.notification；默认 False 保持旧聊天建任务流程不变）。
    """
    level = level if level in LEVELS else 'mid'
    advice = _advice_json(advice_json)
    now = _now()
    if due_at is not None:
        due_value = due_at if getattr(due_at, 'tzinfo', None) else due_at.replace(
            tzinfo=now.tzinfo)
    elif due_days is not None:
        due_value = now + timedelta(days=int(due_days))
    else:
        due_value = None
    reply_due = now + timedelta(hours=int(reply_hours or REPLY_HOURS[level]))
    key = (dedupe_key or '').strip()
    with SessionLocalChat.begin() as db:
        if key:
            db.execute(sql_text('SELECT pg_advisory_xact_lock(hashtext(:k))'),
                       {'k': 'taskkey:' + key})
            exist = db.execute(sql_text(
                'SELECT * FROM ad_chat.chat_task WHERE dedupe_key = :k AND deleted_flag = 0'),
                {'k': key}).mappings().first()
            if exist is not None:
                return _task_out(db, exist)
        task_no = _next_task_no(db)
        r = db.execute(sql_text("""
            INSERT INTO ad_chat.chat_task
                (task_no, conversation_id, source_message_id, source_text, title,
                 done_way, standard, basis, advice, priority, status,
                 creator_login, creator_name, owner_login, owner_name,
                 due_at, reply_due_at, dedupe_key)
            VALUES
                (:task_no, :conv, :msg, :src, :title,
                 :way, :std, :basis, CAST(:advice AS jsonb), :pri, 'pending',
                 :cl, :cn, :ol, :on,
                 :due, :rdue, :key)
            RETURNING *"""),
            {'task_no': task_no,
             'conv': int(conversation_id) if conversation_id else None,
             'msg': int(message_id) if message_id else None,
             'src': (source_text or (title or '')).strip(),
             'title': (title or '').strip(),
             'way': done_way or '', 'std': standard or '', 'basis': basis or '',
             'advice': None if advice is None else json.dumps(
                 advice, ensure_ascii=False),
             'pri': level, 'cl': me.get('login') or '', 'cn': me.get('name') or '',
             'ol': owner_login, 'on': owner_name or '', 'due': due_value,
             'rdue': reply_due, 'key': key}).mappings().one()
        _event(db, r['id'], 'dispatch', me, to_status='pending',
               content=(title or '').strip(), payload={'source': source or 'chat'})
        if not skip_notice:
            _notice(db, owner_login, 'assign', r['id'], '新任务：%s' % (title or ''),
                    '回执时限 %s' % _iso(reply_due),
                    'assign:%s:%s:%s' % (r['id'], owner_login, date.today().isoformat()))
        return _task_out(db, r)


def accept_by_owner(me: dict, task_id: int) -> dict:
    """负责人确认即接单：pending → doing，写 note 事件（payload.action='accept'）。"""
    login = me.get('login') or ''
    with SessionLocalChat.begin() as db:
        r = _row(db, task_id, lock=True)
        if r is None:
            raise TodoError(404, 'TODO_NOT_FOUND', '没有这个任务')
        if r['owner_login'] != login:
            raise TodoError(403, 'TODO_FORBIDDEN', '你不是这个任务的负责人')
        if r['status'] in ('closed', 'cancelled'):
            raise TodoError(409, 'TODO_STATE', '任务已结束')
        if r['status'] == 'doing':
            return _task_out(db, r)
        before = r['status']
        db.execute(sql_text("UPDATE ad_chat.chat_task SET status = 'doing', "
                            'updated_at = :n WHERE id = :i'),
                   {'n': _now(), 'i': int(task_id)})
        _event(db, task_id, 'note', me, from_status=before, to_status='doing',
               content='接单', payload={'action': 'accept'})
        _notice(db, r['creator_login'], 'assign', task_id, '已接单：%s' % r['title'], '',
                'accept:%s:%s:%s' % (task_id, r['creator_login'], date.today().isoformat()))
        return _task_out(db, _row(db, task_id))


def cancel_by_creator(me: dict, task_id: int, reason: str = '',
                      deliveries_out: list | None = None) -> dict:
    """发起人撤回未结束的任务：status='cancelled' + cancel 事件。负责人已接单也允许。"""
    login = me.get('login') or ''
    with SessionLocalChat.begin() as db:
        r = _row(db, task_id, lock=True)
        if r is None:
            raise TodoError(404, 'TODO_NOT_FOUND', '没有这个任务')
        if r['creator_login'] != login and not me.get('is_admin'):
            raise TodoError(403, 'TODO_FORBIDDEN', '只有发起人能撤回这个任务')
        if r['status'] in ('closed', 'cancelled'):
            raise TodoError(409, 'TODO_STATE', '任务已结束，不能撤回')
        before = r['status']
        db.execute(sql_text(
            "UPDATE ad_chat.chat_task SET status = 'cancelled', "
            "close_reason = 'cancelled', updated_at = :n WHERE id = :i"),
            {'n': _now(), 'i': int(task_id)})
        _event(db, task_id, 'cancel', me, from_status=before, to_status='cancelled',
               content=reason or '发起人撤回', payload={'was': before})
        new_notify = _dispatch_source(db, task_id) == 'notification'
        if r['owner_login'] and not new_notify:
            _notice(db, r['owner_login'], 'assign', task_id,
                    '任务已撤回：%s' % r['title'], reason or '',
                    'cancel:%s:%s:%s' % (task_id, r['owner_login'], date.today().isoformat()))
        out = {'task': _task_out(db, _row(db, task_id)), 'was': before}
    if new_notify:
        _notify_new('cancelled', task_id, actor_login=login,
                    body=(reason or '任务已被发起人撤回。'),
                    deliveries_out=deliveries_out)
    return out


def close_by_receipt(me: dict, task_id: int, text: str = '', files=None,
                     source_message_id: int | None = None,
                     deliveries_out: list | None = None) -> dict:
    """负责人交回执即闭环：receipt + receipt 事件 + 置 closed。"""
    login = me.get('login') or ''
    vouchers = _receipt_files(files)
    with SessionLocalChat.begin() as db:
        r = _row(db, task_id, lock=True)
        if r is None:
            raise TodoError(404, 'TODO_NOT_FOUND', '没有这个任务')
        if r['owner_login'] != login:
            raise TodoError(403, 'TODO_FORBIDDEN', '你不是这个任务的负责人')
        if r['status'] in ('closed', 'cancelled'):
            raise TodoError(409, 'TODO_STATE', '任务已结束')
        now = _now()
        before = r['status']
        db.execute(sql_text(
            'INSERT INTO ad_chat.chat_task_receipt '
            '(task_id, author_login, author_name, text, files, source_message_id) '
            'VALUES (:t, :l, :n, :x, CAST(:f AS jsonb), :m)'),
            {'t': int(task_id), 'l': login, 'n': me.get('name') or '',
             'x': text or '', 'f': json.dumps(vouchers, ensure_ascii=False),
             'm': int(source_message_id) if source_message_id else None})
        db.execute(sql_text(
            "UPDATE ad_chat.chat_task SET status = 'closed', closed_at = :now, "
            "close_reason = 'receipt', updated_at = :now WHERE id = :i"),
            {'now': now, 'i': int(task_id)})
        _event(db, task_id, 'receipt', me, from_status=before, to_status='closed',
               content=(text or '')[:200])
        new_notify = _dispatch_source(db, task_id) == 'notification'
        if not new_notify:
            _notice(db, r['creator_login'], 'receipt', task_id,
                    '任务已交回执：%s' % r['title'], (text or '')[:200],
                    'receipt:%s:%s:%s' % (task_id, r['creator_login'],
                                          date.today().isoformat()))
        out = _task_out(db, _row(db, task_id))
    if new_notify:
        _notify_new('receipt', task_id, actor_login=login, body=(text or '')[:500],
                    deliveries_out=deliveries_out)
    return out


def urge(me: dict, task_id: int, text: str = '',
         deliveries_out: list | None = None) -> dict:
    """催办：一天一条（dedupe），同一天再点 → 409 URGE_TOO_SOON。"""
    login = me.get('login') or ''
    with SessionLocalChat.begin() as db:
        r = _row(db, task_id, lock=True)
        if r is None:
            raise TodoError(404, 'TODO_NOT_FOUND', '没有这个任务')
        if r['creator_login'] != login and not me.get('is_admin'):
            raise TodoError(403, 'TODO_FORBIDDEN', '你不是这个任务的发起人')
        if r['status'] in ('closed', 'cancelled'):
            raise TodoError(409, 'TODO_STATE', '任务已结束，不能催办')
        key = 'urge:%d:%s' % (int(task_id), date.today().isoformat())
        new_notify = _dispatch_source(db, task_id) == 'notification'
        notice_recipient = '' if new_notify else r['owner_login']
        nid = db.execute(sql_text(
            'INSERT INTO ad_chat.chat_task_notice '
            '(recipient_login, notice_type, task_id, title, content, dedupe_key) '
            'VALUES (:r, :ty, :t, :ti, :c, :k) '
            "ON CONFLICT (dedupe_key) WHERE dedupe_key <> '' DO NOTHING RETURNING id"),
            {'r': notice_recipient, 'ty': 'urge', 't': int(task_id),
             'ti': '催办：%s' % r['title'], 'c': text or '', 'k': key}).scalar()
        if nid is None:
            raise TodoError(409, 'URGE_TOO_SOON', '这条任务 24 小时内已催过')
        before = r['status']
        db.execute(sql_text('UPDATE ad_chat.chat_task SET updated_at = :n WHERE id = :i'),
                   {'n': _now(), 'i': int(task_id)})
        _event(db, task_id, 'urge', me, from_status=before, to_status=r['status'],
               content=text or '')
        out = {'task': _task_out(db, _row(db, task_id)), 'notice_id': int(nid)}
    if new_notify:
        _notify_new('urge', task_id, actor_login=login, body=text,
                    deliveries_out=deliveries_out)
    return out
