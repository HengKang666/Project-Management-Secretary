# -*- coding: utf-8 -*-
"""长期记忆的读、写、删（T4 / W83 + W139 槽位 + W140 使用反馈 + MEM-01 页面增改）：`qa.agent_memory`。

写入仍走 `app.agent.memory.remember`（T3/W139）；这里补「看得见、改得了、删得掉、分得清」：

- `list_mine(login, include_history=False)`：按登录名列出本人记忆（带类型/槽位/状态/来源）
- `list_for_user(user_id, include_history=False)`：同上，user_id 入口（注入与接口都用它）
- `get_for_user(user_id, id)`：取本人一条（含历史）
- `add_for_user(...)` / `update_for_user(...)`：MEM-01 页面新增/修改（走既有槽位/冲突规则，改=新行 + 旧行 superseded，写 source/source_ref）
- `forget(login, id)` / `forget_for_user(user_id, id)`：删本人一条，别人的 id 删不动
- `forget_all(login)` / `forget_all_for_user(user_id)`：清本人全部（含历史）

默认只返回 `status='active'` 的记忆；`include_history=True` 才带出 superseded 的旧值
（带 superseded_by 指向覆盖它的新条）。`slot/status/superseded_by/usage_count/
last_used_at/updated_at` 这些列由 `ensure_schema()` 幂等补上（W139/W140），不改
`app/agent/db.py`。`usage_count`/`last_used_at` 是 W140 的使用反馈（命中/注入时
+1、记现在），排序见 `app.agent.memory.rank_for_context`。

表键是 `qa.agent_memory.user_id`（bigint，= `public.app_user.id`），不是登录名；
登录名 → user_id 的换算只在 `resolve_user_id` 一处做，接口层优先用
`actor.user_id`（JWT 里的投影主键），换不出来再按登录名查。
"""
from __future__ import annotations

from sqlalchemy import text

from app.core.database import SessionLocalChat

LIMIT_MAX = 500

_SCHEMA_READY = False


def ensure_schema() -> None:
    """补 slot/status/superseded_by/usage_count/last_used_at/updated_at/source/source_ref（幂等；进程内只执行一次）。"""
    global _SCHEMA_READY
    if _SCHEMA_READY:
        return
    with SessionLocalChat.begin() as db:
        db.execute(text('ALTER TABLE qa.agent_memory ADD COLUMN IF NOT EXISTS slot text'))
        db.execute(text("ALTER TABLE qa.agent_memory ADD COLUMN IF NOT EXISTS status text "
                        "NOT NULL DEFAULT 'active'"))
        db.execute(text('ALTER TABLE qa.agent_memory ADD COLUMN IF NOT EXISTS superseded_by bigint'))
        # W140：使用反馈与新近度
        db.execute(text('ALTER TABLE qa.agent_memory ADD COLUMN IF NOT EXISTS usage_count int '
                        'NOT NULL DEFAULT 0'))
        db.execute(text('ALTER TABLE qa.agent_memory ADD COLUMN IF NOT EXISTS last_used_at timestamptz'))
        db.execute(text('ALTER TABLE qa.agent_memory ADD COLUMN IF NOT EXISTS updated_at timestamptz'))
        db.execute(text('UPDATE qa.agent_memory SET updated_at = created_at WHERE updated_at IS NULL'))
        db.execute(text('ALTER TABLE qa.agent_memory ALTER COLUMN updated_at SET DEFAULT now()'))
        # MEM-01：来源（tool/user/page/feedback/import）与来源引用（event:<id>/case:<id>/edit:<id>）
        db.execute(text("ALTER TABLE qa.agent_memory ADD COLUMN IF NOT EXISTS source text "
                        "NOT NULL DEFAULT ''"))
        db.execute(text("ALTER TABLE qa.agent_memory ADD COLUMN IF NOT EXISTS source_ref text "
                        "NOT NULL DEFAULT ''"))
    _SCHEMA_READY = True


class MemoryError(Exception):
    """带错误码的业务错（口径同 `task_store.TodoError`）。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _iso(v):
    return v.isoformat() if hasattr(v, 'isoformat') else v


def resolve_user_id(login: str) -> int:
    """登录名 → 投影表主键；查不到回 0（调用方按「没有记忆」处理，不报 500）。"""
    login = (login or '').strip()
    if not login:
        return 0
    with SessionLocalChat() as db:
        uid = db.execute(
            text("SELECT id FROM public.app_user WHERE username = :l "
                 "AND status = 'active' LIMIT 1"), {'l': login}).scalar()
    return int(uid or 0)


def _row_out(r) -> dict:
    by = r['superseded_by'] if 'superseded_by' in r else None
    return {'id': int(r['id']), 'type': r['kind'], 'text': r['text'],
            'slot': r['slot'] if 'slot' in r else None,
            'status': (r['status'] if 'status' in r else None) or 'active',
            'superseded_by': int(by) if by else None,
            'usage_count': int(r['usage_count'] or 0) if 'usage_count' in r else 0,
            'last_used_at': _iso(r['last_used_at']) if 'last_used_at' in r else None,
            'source': ((r['source'] if 'source' in r else '') or ''),
            'source_ref': ((r['source_ref'] if 'source_ref' in r else '') or ''),
            'updated_at': _iso(r['updated_at']) if 'updated_at' in r else None,
            'created_at': _iso(r['created_at'])}


_MEMORY_COLS = ('id, kind, text, slot, status, superseded_by, usage_count, last_used_at, '
                'source, source_ref, created_at, updated_at')


def _limit(limit: int) -> int:
    return max(1, min(int(limit or 200), LIMIT_MAX))


def list_for_user(user_id: int, limit: int = 200, include_history: bool = False) -> list[dict]:
    """本人记忆，新的在前；默认只要 active，include_history=True 连 superseded 一起。"""
    uid = int(user_id or 0)
    if not uid:
        return []
    ensure_schema()
    extra = '' if include_history else " AND status = 'active'"
    with SessionLocalChat() as db:
        rows = db.execute(
            text('SELECT ' + _MEMORY_COLS + ' FROM qa.agent_memory WHERE user_id = :u' + extra +
                 ' ORDER BY id DESC LIMIT :n'),
            {'u': uid, 'n': _limit(limit)}).mappings().all()
    return [_row_out(r) for r in rows]


def list_mine(login: str, limit: int = 200, include_history: bool = False) -> list[dict]:
    """本人全部记忆，新的在前；登录名换不出 user_id 时为空列表。"""
    return list_for_user(resolve_user_id(login), limit, include_history)


def forget_for_user(user_id: int, memory_id: int) -> bool:
    uid = int(user_id or 0)
    if not uid:
        return False
    with SessionLocalChat.begin() as db:
        hit = db.execute(
            text('DELETE FROM qa.agent_memory WHERE id = :i AND user_id = :u'),
            {'i': int(memory_id), 'u': uid}).rowcount
    return bool(hit)


def forget(login: str, memory_id: int) -> bool:
    """删本人一条：id 存在但不是本人的，等同不存在。"""
    return forget_for_user(resolve_user_id(login), memory_id)


def forget_all_for_user(user_id: int) -> int:
    uid = int(user_id or 0)
    if not uid:
        return 0
    with SessionLocalChat.begin() as db:
        hit = db.execute(text('DELETE FROM qa.agent_memory WHERE user_id = :u'),
                         {'u': uid}).rowcount
    return int(hit or 0)


def forget_all(login: str) -> int:
    return forget_all_for_user(resolve_user_id(login))


def get_for_user(user_id: int, memory_id: int) -> dict | None:
    """取本人一条（含历史）；不存在或不是本人的回 None。"""
    uid = int(user_id or 0)
    if not uid:
        return None
    ensure_schema()
    with SessionLocalChat() as db:
        r = db.execute(
            text('SELECT ' + _MEMORY_COLS + ' FROM qa.agent_memory '
                 'WHERE id = :i AND user_id = :u'),
            {'i': int(memory_id), 'u': uid}).mappings().first()
    return _row_out(r) if r else None


def _set_source(user_id: int, memory_id: int, source: str, source_ref: str) -> None:
    with SessionLocalChat.begin() as db:
        db.execute(text('UPDATE qa.agent_memory SET source = :s, source_ref = :r '
                        'WHERE id = :i AND user_id = :u'),
                   {'s': str(source or ''), 'r': str(source_ref or ''),
                    'i': int(memory_id), 'u': int(user_id)})


def add_for_user(user_id: int, kind: str, value: str, slot=None,
                 source: str = 'user', source_ref: str = '') -> dict:
    """接口新增一条：走 `memory.remember` 的分类/槽位/冲突规则，再补上来源。"""
    uid = int(user_id or 0)
    if not uid:
        raise MemoryError(401, 'MEMORY_NO_USER', '没有可写入的用户')
    ensure_schema()
    from app.agent import memory

    r = memory.remember(uid, kind, value, slot)
    if not r.get('ok'):
        raise MemoryError(400, 'MEMORY_TEXT_REQUIRED', r.get('error') or '要记的内容是空的')
    mid = int(r.get('id') or 0)
    if mid:
        _set_source(uid, mid, source, source_ref)
    return {'ok': True, 'memory_id': mid,
            'slot': r.get('slot'),
            'superseded': [int(x) for x in (r.get('superseded') or [])],
            'deduped': bool(r.get('deduped')),
            'item': get_for_user(uid, mid) if mid else None}


def update_for_user(user_id: int, memory_id: int, new_text: str, slot=None,
                    source: str = 'user', source_ref: str | None = None) -> dict:
    """改本人一条 active 记忆：新值写新行，旧行置 superseded 并指向新行（保留历史）。"""
    uid = int(user_id or 0)
    if not uid:
        raise MemoryError(401, 'MEMORY_NO_USER', '没有可写入的用户')
    ensure_schema()
    with SessionLocalChat() as db:
        old = db.execute(
            text('SELECT id, kind, text, slot, status FROM qa.agent_memory '
                 'WHERE id = :i AND user_id = :u'),
            {'i': int(memory_id), 'u': uid}).mappings().first()
    if not old:
        raise MemoryError(404, 'MEMORY_NOT_FOUND', '没有这条记忆，或者不是你自己的')
    if (old['status'] or 'active') != 'active':
        raise MemoryError(409, 'MEMORY_NOT_ACTIVE', '这条记忆已被新值取代，只能改当前生效的')
    new_text = (new_text or '').strip()
    if not new_text:
        raise MemoryError(400, 'MEMORY_TEXT_REQUIRED', '要记的内容是空的')
    from app.agent import memory

    old_id = int(old['id'])
    kind = old['kind'] or 'fact'
    chosen_slot = (memory.normalize_slot(slot) or old['slot']) if str(slot or '').strip() else old['slot']
    r = memory.remember(uid, kind, new_text, chosen_slot)
    if not r.get('ok'):
        raise MemoryError(400, 'MEMORY_TEXT_REQUIRED', r.get('error') or '要记的内容是空的')
    new_id = int(r.get('id') or 0)
    if not new_id:
        raise MemoryError(500, 'MEMORY_WRITE_FAILED', '写入新记忆失败')
    if new_id == old_id and kind == 'preference':
        desired = chosen_slot or memory.classify_slot(new_text)
        if desired and desired != old['slot']:
            with SessionLocalChat.begin() as db:
                db.execute(text('UPDATE qa.agent_memory SET slot = :s, updated_at = now() '
                                'WHERE id = :i AND user_id = :u'),
                           {'s': desired, 'i': old_id, 'u': uid})
    _set_source(uid, new_id, source,
                source_ref if source_ref is not None else 'edit:%d' % old_id)
    superseded = [int(x) for x in (r.get('superseded') or [])]
    if new_id != old_id:
        with SessionLocalChat.begin() as db:
            db.execute(
                text("UPDATE qa.agent_memory SET status = 'superseded', superseded_by = :n "
                     "WHERE id = :o AND user_id = :u AND status = 'active'"),
                {'n': new_id, 'o': old_id, 'u': uid})
        if old_id not in superseded:
            superseded.append(old_id)
    return {'ok': True, 'old_id': old_id, 'new_id': new_id, 'memory_id': new_id,
            'slot': r.get('slot'), 'superseded': superseded,
            'deduped': bool(r.get('deduped')),
            'item': get_for_user(uid, new_id)}
