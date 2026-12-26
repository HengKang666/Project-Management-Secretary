# -*- coding: utf-8 -*-
"""组织标准 office.org_memory（FB-02）：个人经验 → 提交 pending → 管理员审核 publish。

- 只有 `status='published'` 的行会被注入（`published_for` / `inject_text` 供 context 调用）；
  pending/retired 绝不注入；个人记忆仍在 qa.agent_memory，不会自动推给其他人。
- 版本链：`superseded_by` 指向新版本；新版本发布时把旧版本置 retired。
- 回滚：复制上一条被本行取代的版本内容，生成新的 published 行（版本号 +1），旧行置 retired；
  保持"只增不改历史"。
- 权限：管理接口要 `office.admin.memory`；普通登录用户可提交自己的建议（只能进 pending）。
"""
from __future__ import annotations

import json
import logging

from sqlalchemy import text

from app.core.database import chat_engine
from app.office import feedback_events as FE
from app.office.feedback_events import FeedbackError

logger = logging.getLogger(__name__)

KINDS = ('standard', 'preference', 'fact')
ADMIN_FUNCTION = 'office.admin.memory'


def _dumps(value) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


def _iso(v):
    return v.isoformat() if hasattr(v, 'isoformat') else v


def _login_user(user):
    uid, login = FE.resolve_user(user)
    return uid, login


def _is_admin(user) -> bool:
    try:
        from app.office import policy
        return bool(policy.function_allowed(user, ADMIN_FUNCTION))
    except Exception as exc:                                # noqa: BLE001
        logger.warning('org_memory function check failed: %s', exc)
        return False


def _require_admin(user):
    if not _is_admin(user):
        raise FeedbackError(403, 'FUNCTION_FORBIDDEN',
                            '缺少功能权限：%s' % ADMIN_FUNCTION)


def _clean_scope(scope) -> dict:
    if not isinstance(scope, dict):
        return {}
    return {str(k): v for k, v in scope.items() if not str(k).startswith('_')}


def _fmt(row) -> dict:
    if not row:
        return {}
    out = dict(row)
    out['role_codes'] = list(out.get('role_codes') or [])
    out['org_scope'] = _clean_scope(out.get('org_scope'))
    for key in ('published_at', 'created_at', 'updated_at'):
        out[key] = _iso(out.get(key))
    return out


def _roles_of(user, login: str) -> list[str]:
    roles = getattr(user, 'role_codes', None)
    if isinstance(user, dict):
        roles = user.get('role_codes') or roles
    names = [str(x) for x in (roles or [])]
    try:
        from app.services import identity
        who = identity.who(login) or {}
        names += [str(x) for x in (who.get('roles') or [])]
    except Exception:                                       # noqa: BLE001
        pass
    if login and not names:
        try:
            with chat_engine.connect() as conn:
                role = conn.execute(text(
                    "SELECT role FROM base.app_user WHERE username = :l "
                    "AND status = 'active' LIMIT 1"), {'l': login}).scalar()
            if role:
                names.append(str(role))
        except Exception:                                   # noqa: BLE001
            pass
    if not names:
        names.append('user')
    return sorted(set(n for n in names if n))


def _who(login: str) -> dict:
    try:
        from app.services import identity
        return identity.who(login) or {}
    except Exception:                                       # noqa: BLE001
        return {}


def _scope_matches(scope: dict, login: str, who: dict) -> bool:
    scope = _clean_scope(scope)
    if not scope:
        return True
    if scope.get('all') is True:
        return True
    keys = ('logins', 'dept_ids', 'unit_ids', 'station_ids')
    if not any(k in scope for k in keys):
        return True
    if login and login in (scope.get('logins') or []):
        return True
    def _ints(v):
        out = set()
        for x in v or []:
            try:
                out.add(int(x))
            except (TypeError, ValueError):
                pass
        return out
    if _ints(scope.get('dept_ids')) & _ints(who.get('dept_chain')):
        return True
    if _ints(scope.get('unit_ids')) & _ints(who.get('unit_ids')):
        return True
    if _ints(scope.get('station_ids')) & (_ints(who.get('station_ids')) |
                                         _ints(who.get('subtree_station_ids'))):
        return True
    return False


# ── 提交 / 管理 ─────────────────────────────────────────────────────────

def submit_standard(user, body: dict, *, require_admin: bool = False) -> dict:
    if require_admin:
        _require_admin(user)
    uid, login = _login_user(user)
    if not login and not uid:
        raise FeedbackError(401, 'ORG_MEMORY_USER_REQUIRED', '需要登录身份')
    body = body if isinstance(body, dict) else {}
    text_value = str(body.get('text') or '').strip()
    if not text_value:
        raise FeedbackError(400, 'ORG_MEMORY_TEXT_REQUIRED', '标准内容不能为空')
    kind = str(body.get('kind') or 'standard').strip().lower()
    if kind not in KINDS:
        raise FeedbackError(400, 'ORG_MEMORY_BAD_KIND', '不支持的 kind：%s' % kind)
    role_codes = body.get('role_codes')
    if role_codes is None:
        role_codes = []
    if isinstance(role_codes, str):
        role_codes = [role_codes]
    if not isinstance(role_codes, list):
        raise FeedbackError(400, 'ORG_MEMORY_BAD_ROLES', 'role_codes 必须是数组')
    role_codes = [str(r).strip() for r in role_codes if str(r).strip()]
    org_scope = body.get('org_scope')
    if org_scope is None:
        org_scope = {}
    if not isinstance(org_scope, dict):
        raise FeedbackError(400, 'ORG_MEMORY_BAD_SCOPE', 'org_scope 必须是对象')
    org_scope = dict(org_scope)
    replaces_id = body.get('replaces_id')
    try:
        replaces_id = int(replaces_id) if replaces_id not in (None, '') else None
    except (TypeError, ValueError):
        raise FeedbackError(400, 'ORG_MEMORY_BAD_REPLACES', 'replaces_id 必须是整数')
    if replaces_id:
        org_scope['_replaces_id'] = replaces_id
    source_memory_id = body.get('source_memory_id')
    try:
        source_memory_id = int(source_memory_id) if source_memory_id not in (None, '') else None
    except (TypeError, ValueError):
        source_memory_id = None
    with chat_engine.begin() as conn:
        row = conn.execute(text(
            'INSERT INTO office.org_memory (kind, text, role_codes, org_scope, '
            'source_memory_id, status, version_no, created_by, created_at, updated_at) '
            "VALUES (:k, :t, CAST(:roles AS jsonb), CAST(:scope AS jsonb), :src, 'pending', "
            '1, :by, now(), now()) RETURNING *'),
            {'k': kind, 't': text_value[:4000], 'roles': _dumps(role_codes),
             'scope': _dumps(org_scope), 'src': source_memory_id,
             'by': (login or str(uid))[:64]}).mappings().first()
    _audit(user, 'org_memory.submit', row, login,
           {'kind': kind, 'role_codes': role_codes, 'replaces_id': replaces_id})
    return _fmt(row)


def list_standards(user, *, status=None, kind=None, limit: int = 50,
                   offset: int = 0) -> dict:
    _require_admin(user)
    where = ['1 = 1']
    params: dict = {}
    if status:
        where.append('status = :s')
        params['s'] = str(status).strip()
    if kind:
        where.append('kind = :k')
        params['k'] = str(kind).strip()
    n = max(1, min(int(limit or 50), 200))
    off = max(0, int(offset or 0))
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*) FROM office.org_memory WHERE ' +
                                      ' AND '.join(where)), params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT * FROM office.org_memory WHERE ' + ' AND '.join(where) +
            ' ORDER BY id DESC LIMIT :n OFFSET :o'),
            {**params, 'n': n, 'o': off}).mappings().all()
    return {'items': [_fmt(r) for r in rows], 'total': total,
            'limit': n, 'offset': off}


def list_mine(user, *, limit: int = 50, offset: int = 0) -> dict:
    uid, login = _login_user(user)
    if not login:
        return {'items': [], 'total': 0, 'limit': limit, 'offset': offset}
    n = max(1, min(int(limit or 50), 200))
    off = max(0, int(offset or 0))
    with chat_engine.connect() as conn:
        total = int(conn.execute(text(
            'SELECT count(*) FROM office.org_memory WHERE created_by = :l'),
            {'l': login}).scalar() or 0)
        rows = conn.execute(text(
            'SELECT * FROM office.org_memory WHERE created_by = :l '
            'ORDER BY id DESC LIMIT :n OFFSET :o'),
            {'l': login, 'n': n, 'o': off}).mappings().all()
    return {'items': [_fmt(r) for r in rows], 'total': total,
            'limit': n, 'offset': off}


def get_standard(user, standard_id: int) -> dict:
    _require_admin(user)
    with chat_engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM office.org_memory WHERE id = :i'),
                           {'i': int(standard_id)}).mappings().first()
    if not row:
        raise FeedbackError(404, 'ORG_MEMORY_NOT_FOUND', '没有这条组织标准：%s' % standard_id)
    return _fmt(row)


def patch_standard(user, standard_id: int, body: dict) -> dict:
    _require_admin(user)
    _, login = _login_user(user)
    body = body if isinstance(body, dict) else {}
    with chat_engine.begin() as conn:
        row = conn.execute(text('SELECT * FROM office.org_memory WHERE id = :i FOR UPDATE'),
                           {'i': int(standard_id)}).mappings().first()
        if not row:
            raise FeedbackError(404, 'ORG_MEMORY_NOT_FOUND',
                                '没有这条组织标准：%s' % standard_id)
        if str(row.get('status') or '') != 'pending':
            raise FeedbackError(409, 'ORG_MEMORY_STATE', '只有 pending 的建议可以修改')
        text_value = str(body.get('text') if body.get('text') is not None
                         else row.get('text') or '').strip()
        if not text_value:
            raise FeedbackError(400, 'ORG_MEMORY_TEXT_REQUIRED', '标准内容不能为空')
        kind = str(body.get('kind') or row.get('kind') or 'standard').strip().lower()
        if kind not in KINDS:
            raise FeedbackError(400, 'ORG_MEMORY_BAD_KIND', '不支持的 kind：%s' % kind)
        role_codes = body.get('role_codes')
        if role_codes is None:
            role_codes = list(row.get('role_codes') or [])
        if not isinstance(role_codes, list):
            raise FeedbackError(400, 'ORG_MEMORY_BAD_ROLES', 'role_codes 必须是数组')
        scope = body.get('org_scope')
        if scope is None:
            scope = dict(row.get('org_scope') or {})
        if not isinstance(scope, dict):
            raise FeedbackError(400, 'ORG_MEMORY_BAD_SCOPE', 'org_scope 必须是对象')
        updated = conn.execute(text(
            'UPDATE office.org_memory SET kind = :k, text = :t, role_codes = '
            'CAST(:roles AS jsonb), org_scope = CAST(:scope AS jsonb), '
            'updated_at = now() WHERE id = :i RETURNING *'),
            {'k': kind, 't': text_value[:4000],
             'roles': _dumps([str(r).strip() for r in role_codes if str(r).strip()]),
             'scope': _dumps(scope), 'i': int(standard_id)}).mappings().first()
    _audit(user, 'org_memory.update', updated, login, {'status': 'pending'})
    return _fmt(updated)


def publish_standard(user, standard_id: int, note: str = '',
                     replaces_id=None) -> dict:
    _require_admin(user)
    _, login = _login_user(user)
    with chat_engine.begin() as conn:
        row = conn.execute(text('SELECT * FROM office.org_memory WHERE id = :i FOR UPDATE'),
                           {'i': int(standard_id)}).mappings().first()
        if not row:
            raise FeedbackError(404, 'ORG_MEMORY_NOT_FOUND',
                                '没有这条组织标准：%s' % standard_id)
        if str(row.get('status') or '') != 'pending':
            raise FeedbackError(409, 'ORG_MEMORY_STATE',
                                '只有 pending 的建议可以发布（当前：%s）' % row.get('status'))
        scope = dict(row.get('org_scope') or {})
        prev_id = replaces_id if replaces_id not in (None, '') else scope.get('_replaces_id')
        try:
            prev_id = int(prev_id) if prev_id not in (None, '') else None
        except (TypeError, ValueError):
            raise FeedbackError(400, 'ORG_MEMORY_BAD_REPLACES', 'replaces_id 必须是整数')
        version_no = 1
        if prev_id and prev_id != int(standard_id):
            prev = conn.execute(text(
                'SELECT * FROM office.org_memory WHERE id = :i FOR UPDATE'),
                {'i': int(prev_id)}).mappings().first()
            if prev:
                version_no = int(prev.get('version_no') or 1) + 1
                conn.execute(text(
                    "UPDATE office.org_memory SET status = 'retired', superseded_by = :n, "
                    'updated_at = now() WHERE id = :i'),
                    {'n': int(standard_id), 'i': int(prev_id)})
        updated = conn.execute(text(
            "UPDATE office.org_memory SET status = 'published', version_no = :v, "
            'org_scope = CAST(:scope AS jsonb), published_by = :by, '
            'published_at = now(), updated_at = now() WHERE id = :i RETURNING *'),
            {'v': version_no, 'scope': _dumps(_clean_scope(scope)),
             'by': login or 'admin', 'i': int(standard_id)}).mappings().first()
    _audit(user, 'org_memory.publish', updated, login,
           {'version_no': version_no, 'replaces_id': prev_id, 'note': str(note or '')[:300]})
    return _fmt(updated)


def retire_standard(user, standard_id: int, reason: str = '') -> dict:
    _require_admin(user)
    _, login = _login_user(user)
    with chat_engine.begin() as conn:
        row = conn.execute(text('SELECT * FROM office.org_memory WHERE id = :i FOR UPDATE'),
                           {'i': int(standard_id)}).mappings().first()
        if not row:
            raise FeedbackError(404, 'ORG_MEMORY_NOT_FOUND',
                                '没有这条组织标准：%s' % standard_id)
        if str(row.get('status') or '') == 'retired':
            return _fmt(row)
        updated = conn.execute(text(
            "UPDATE office.org_memory SET status = 'retired', updated_at = now() "
            'WHERE id = :i RETURNING *'), {'i': int(standard_id)}).mappings().first()
    _audit(user, 'org_memory.retire', updated, login,
           {'from': row.get('status'), 'reason': str(reason or '')[:300]})
    return _fmt(updated)


def rollback_standard(user, standard_id: int, reason: str = '') -> dict:
    """把这条已发布标准回滚到它上一条被取代的版本（新版本行，内容=旧版）。"""
    _require_admin(user)
    _, login = _login_user(user)
    with chat_engine.begin() as conn:
        row = conn.execute(text('SELECT * FROM office.org_memory WHERE id = :i FOR UPDATE'),
                           {'i': int(standard_id)}).mappings().first()
        if not row:
            raise FeedbackError(404, 'ORG_MEMORY_NOT_FOUND',
                                '没有这条组织标准：%s' % standard_id)
        if str(row.get('status') or '') != 'published':
            raise FeedbackError(409, 'ORG_MEMORY_STATE', '只有 published 的标准可以回滚')
        prev = conn.execute(text(
            'SELECT * FROM office.org_memory WHERE superseded_by = :i '
            'ORDER BY id DESC LIMIT 1'), {'i': int(standard_id)}).mappings().first()
        if not prev:
            raise FeedbackError(409, 'ORG_MEMORY_NO_PREVIOUS',
                                '这条标准没有上一版本可回滚')
        new_row = conn.execute(text(
            'INSERT INTO office.org_memory (kind, text, role_codes, org_scope, '
            'source_memory_id, status, version_no, published_by, published_at, '
            'created_by, created_at, updated_at) '
            "VALUES (:k, :t, CAST(:roles AS jsonb), CAST(:scope AS jsonb), :src, "
            "'published', :v, :by, now(), :by, now(), now()) RETURNING *"),
            {'k': prev.get('kind') or 'standard', 't': prev.get('text') or '',
             'roles': _dumps(list(prev.get('role_codes') or [])),
             'scope': _dumps(_clean_scope(prev.get('org_scope'))),
             'src': prev.get('source_memory_id'),
             'v': int(row.get('version_no') or 1) + 1, 'by': login or 'admin'}
        ).mappings().first()
        conn.execute(text(
            "UPDATE office.org_memory SET status = 'retired', superseded_by = :n, "
            'updated_at = now() WHERE id = :i'),
            {'n': int(new_row['id']), 'i': int(standard_id)})
    _audit(user, 'org_memory.rollback', new_row, login,
           {'restored_from_id': int(standard_id), 'previous_version_id': int(prev['id']),
            'version_no': int(new_row['version_no']), 'reason': str(reason or '')[:300]})
    out = _fmt(new_row)
    out['rolled_back_from'] = int(standard_id)
    return out


# ── 运行时注入（只取 published）────────────────────────────────────────

def published_for(user, *, limit: int = 20) -> list[dict]:
    """当前用户可见的组织标准（只 published；按 role_codes/org_scope 生效）。"""
    uid, login = _login_user(user)
    if not login:
        return []
    n = max(1, min(int(limit or 20), 50))
    roles = set(_roles_of(user, login))
    who = _who(login)
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT * FROM office.org_memory WHERE status = 'published' "
            'ORDER BY version_no DESC, id DESC')).mappings().all()
    out = []
    for row in rows:
        want_roles = [str(x) for x in (row.get('role_codes') or [])]
        if want_roles and not (set(want_roles) & roles):
            continue
        if not _scope_matches(row.get('org_scope') or {}, login, who):
            continue
        out.append(_fmt(row))
        if len(out) >= n:
            break
    return out


def inject_text(user, *, limit: int = 5) -> str:
    """给 context/runtime 拼一段组织标准文本（只 published）；无则空串。"""
    rows = published_for(user, limit=limit)
    return '\n'.join('- ' + str(r.get('text') or '')[:300] for r in rows if r.get('text'))


def _audit(user, action: str, row, login: str, detail: dict | None = None) -> None:
    try:
        from app.core.database import SessionLocal
        from app.services import audit as audit_svc

        db = SessionLocal()
        try:
            d = {'org_memory_id': int((row or {}).get('id') or 0), 'actor': login,
                 'version_no': int((row or {}).get('version_no') or 0)}
            d.update(detail or {})
            audit_svc.log_action(
                db, actor=FE.as_actor(user), action=action,
                resource_type='office_org_memory',
                resource_id=int((row or {}).get('id') or 0),
                resource_name=str((row or {}).get('text') or '')[:250],
                detail=d, result='success', commit=True)
        finally:
            db.close()
    except Exception as exc:                                # noqa: BLE001
        logger.warning('org_memory audit failed (%s): %s', action, exc)
