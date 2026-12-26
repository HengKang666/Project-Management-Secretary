# -*- coding: utf-8 -*-
"""office 工具登记：内置 seed、DB→registry 加载、工具策略与二次确认判定（ACT-01）。

- `office.tool_def` 是平台级工具登记；内置动作（`registry` 里 `builtin=True`）在启动时
  幂等 seed 进去（不覆盖已有行），每个工具默认给一条 `all` 允许策略（已有策略不补）。
- `load_published()` 把 `status='active' AND enabled=1` 的工具转成 `ActionDef` 装进
  `app/actions/registry`（`install` 覆盖同名），停用/删除的工具从 registry 摘掉。
- `policy_for(actor, defn)` 实时查 `office.tool_policy`：优先级 `user > role > function > all`；
  没命中 → 拒绝；`function` 主体按工具 `function_code` 匹配。
- `needs_second_confirm` 判金额/批量/不可撤销；`object_identity` 给令牌绑对象；
  `read_params_for` 给改前回读拼参数。
"""
from __future__ import annotations

import json
import logging
from decimal import Decimal, InvalidOperation

from sqlalchemy import text

from app.core.database import chat_engine

logger = logging.getLogger(__name__)

_LOADED_IDS: set[str] = set()


def _snapshot_code_builtins() -> dict:
    """记下代码侧内置定义（tool_id=None），测试清理/恢复时可重装回去。"""
    try:
        from app.actions import registry

        return {d.action_id: d for d in registry.all_defs()
                if getattr(d, 'builtin', False) and getattr(d, 'tool_id', None) is None}
    except Exception:                                   # noqa: BLE001
        return {}


_CODE_BUILTINS = _snapshot_code_builtins()


def restore_code_builtins() -> int:
    """把代码侧内置 ActionDef 重新装回 registry（DB 工具已清空的测试收尾用）。"""
    from app.actions import registry

    n = 0
    for defn in _CODE_BUILTINS.values():
        try:
            registry.install(defn, replace_existing=True)
            n += 1
        except Exception as exc:                        # noqa: BLE001
            logger.warning('office restore builtin failed %s: %s', defn.action_id, exc)
    return n

_TOOL_COLS = (
    'id, action_id, title, system, kind, risk, need_confirm, http, params_schema, '
    'response_schema, timeout_s, idempotency, permission_code, function_code, audit_code, '
    'reconcile, object_type, object_id_field, read_tool_code, read_params, undo_tool_code, '
    'reversible, second_confirm_rule, builtin, enabled, status, version_no, '
    'owner_login, created_by, created_at, updated_at'
)


def _rows(conn, sql: str, params: dict | None = None) -> list[dict]:
    return [dict(r) for r in conn.execute(text(sql), params or {}).mappings().all()]


def _kind(defn) -> str:
    k = str(getattr(defn, 'kind', '') or '').strip()
    return k if k in ('read', 'write') else ('read' if defn.risk == 'L0' else 'write')


def _seed_row(defn) -> dict:
    return {
        'action_id': defn.action_id,
        'title': defn.title,
        'system': defn.system,
        'kind': _kind(defn),
        'risk': defn.risk,
        'need_confirm': bool(defn.need_confirm),
        'http': json.dumps(defn.http or {}, ensure_ascii=False),
        'params_schema': json.dumps(defn.params_schema or {'type': 'object'}, ensure_ascii=False),
        'response_schema': '{}',
        'timeout_s': float(defn.timeout_s or 10),
        'idempotency': defn.idempotency,
        'permission_code': defn.permission or '',
        'function_code': getattr(defn, 'function_code', '') or '',
        'audit_code': defn.audit_code,
        'reconcile': json.dumps(defn.reconcile, ensure_ascii=False) if defn.reconcile else None,
        'object_type': getattr(defn, 'object_type', '') or '',
        'object_id_field': getattr(defn, 'object_id_field', '') or '',
        'read_tool_code': getattr(defn, 'read_tool_code', '') or '',
        'read_params': json.dumps(getattr(defn, 'read_params', {}) or {}, ensure_ascii=False),
        'undo_tool_code': getattr(defn, 'undo_tool_code', '') or '',
        'reversible': bool(getattr(defn, 'reversible', False)),
        'second_confirm_rule': json.dumps(
            getattr(defn, 'second_confirm_rule', {}) or {}, ensure_ascii=False),
        'builtin': True,
        'enabled': 1,
        'status': 'active',
        'version_no': 1,
        'created_by': 'seed',
    }


def ensure_default_policy(tool_id: int, actor_login: str = 'seed') -> int | None:
    """工具一条策略都没有时，补一条 all 允许策略（max_batch=20）；已有策略不动。"""
    with chat_engine.begin() as conn:
        n = int(conn.execute(text(
            'SELECT count(*) FROM office.tool_policy WHERE tool_id = :t'),
            {'t': int(tool_id)}).scalar() or 0)
        if n:
            return None
        return int(conn.execute(text("""
            INSERT INTO office.tool_policy
                (tool_id, subject_type, subject_value, allow, max_batch,
                 require_second_confirm, rate_limit, enabled, updated_by)
            VALUES (:t, 'all', '', true, 20, false, '{}'::jsonb, 1, :by)
            RETURNING id"""), {'t': int(tool_id), 'by': actor_login}).scalar())


def seed_builtin_tools() -> dict:
    """把 registry 内置动作幂等 seed 到 office.tool_def（ON CONFLICT DO NOTHING）。"""
    from app.actions import registry

    inserted = 0
    policies = 0
    failed: list[str] = []
    try:
        with chat_engine.begin() as conn:
            for defn in registry.all_defs():
                if not getattr(defn, 'builtin', False):
                    continue
                try:
                    row = _seed_row(defn)
                    new_id = conn.execute(text("""
                        INSERT INTO office.tool_def
                            (action_id, title, system, kind, risk, need_confirm, http,
                             params_schema, response_schema, timeout_s, idempotency,
                             permission_code, function_code, audit_code, reconcile,
                             object_type, object_id_field, read_tool_code, read_params,
                             undo_tool_code, reversible, second_confirm_rule, builtin,
                             enabled, status, version_no, owner_login, created_by)
                        VALUES (:action_id, :title, :system, :kind, :risk, :need_confirm,
                                CAST(:http AS jsonb), CAST(:params_schema AS jsonb),
                                CAST(:response_schema AS jsonb), :timeout_s, :idempotency,
                                :permission_code, :function_code, :audit_code,
                                CAST(:reconcile AS jsonb), :object_type, :object_id_field,
                                :read_tool_code, CAST(:read_params AS jsonb),
                                :undo_tool_code, :reversible,
                                CAST(:second_confirm_rule AS jsonb), :builtin, :enabled,
                                :status, :version_no, '', :created_by)
                        ON CONFLICT (action_id) DO NOTHING
                        RETURNING id"""), row).scalar()
                    if new_id is not None:
                        inserted += 1
                    tid = int(conn.execute(text(
                        'SELECT id FROM office.tool_def WHERE action_id = :a'),
                        {'a': defn.action_id}).scalar() or 0)
                    if tid:
                        n = int(conn.execute(text(
                            'SELECT count(*) FROM office.tool_policy WHERE tool_id = :t'),
                            {'t': tid}).scalar() or 0)
                        if n == 0:
                            conn.execute(text("""
                                INSERT INTO office.tool_policy
                                    (tool_id, subject_type, subject_value, allow, max_batch,
                                     require_second_confirm, rate_limit, enabled, updated_by)
                                VALUES (:t, 'all', '', true, 20, false, '{}'::jsonb, 1, 'seed')"""),
                                {'t': tid})
                            policies += 1
                except Exception as exc:                # noqa: BLE001 - 单个失败不挡其它
                    failed.append(defn.action_id)
                    logger.warning('office tool seed failed %s: %s', defn.action_id, exc)
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office tool seed failed (table unavailable?): %s', exc)
        return {'ok': False, 'inserted': inserted, 'policies': policies, 'failed': failed,
                'error': str(exc)[:200]}
    return {'ok': not failed, 'inserted': inserted, 'policies': policies, 'failed': failed}


def tool_row(action_id: str) -> dict | None:
    """实时读一条 tool_def（按 action_id）。表不可用/未登记返回 None。"""
    a = str(action_id or '').strip()
    if not a:
        return None
    try:
        with chat_engine.connect() as conn:
            row = conn.execute(text(
                'SELECT ' + _TOOL_COLS + ' FROM office.tool_def WHERE action_id = :a'),
                {'a': a}).mappings().first()
        return dict(row) if row is not None else None
    except Exception as exc:                            # noqa: BLE001 - 老测试库没有表时按未登记
        logger.debug('office tool_row failed %s: %s', a, exc)
        return None


def tool_row_by_id(tool_id: int) -> dict | None:
    try:
        with chat_engine.connect() as conn:
            row = conn.execute(text(
                'SELECT ' + _TOOL_COLS + ' FROM office.tool_def WHERE id = :i'),
                {'i': int(tool_id)}).mappings().first()
        return dict(row) if row is not None else None
    except Exception:                                   # noqa: BLE001
        return None


def policy_rows(tool_id: int) -> list[dict]:
    with chat_engine.connect() as conn:
        return _rows(conn, """
            SELECT id, tool_id, subject_type, subject_value, allow, max_batch,
                   require_second_confirm, rate_limit, effective_from, effective_to,
                   enabled, updated_by, created_at, updated_at
            FROM office.tool_policy
            WHERE tool_id = :t AND enabled = 1
              AND (effective_from IS NULL OR effective_from <= now())
              AND (effective_to IS NULL OR effective_to > now())
            ORDER BY id""", {'t': int(tool_id)})


def policy_for(actor, defn) -> dict | None:
    """工具策略判定；None 表示该动作未登记到 office.tool_def（老代码/测试动作放行）。"""
    row = tool_row(getattr(defn, 'action_id', '') or '')
    if row is None:
        return None
    if str(row.get('status') or '') != 'active' or not int(row.get('enabled') or 0):
        return {'allow': False, 'reason': 'TOOL_DISABLED', 'policy_id': None,
                'max_batch': 20, 'require_second_confirm': False}
    try:
        policies = policy_rows(int(row['id']))
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office tool policy query failed: %s', exc)
        return {'allow': False, 'reason': 'POLICY_UNAVAILABLE', 'policy_id': None,
                'max_batch': 20, 'require_second_confirm': False}
    if not policies:
        return {'allow': False, 'reason': 'NO_POLICY', 'policy_id': None,
                'max_batch': 20, 'require_second_confirm': False}
    from app.office import policy as office_policy

    ctx = office_policy._context(actor)                 # noqa: SLF001 - 同包内部复用
    login = ctx.get('login') or ''
    roles = set(ctx.get('roles') or [])
    tool_fn = str(row.get('function_code') or getattr(defn, 'function_code', '') or '')
    best = None
    for p in policies:
        st = str(p.get('subject_type') or '')
        sv = str(p.get('subject_value') or '')
        if st == 'user':
            if sv != login:
                continue
            rank = 4
        elif st == 'role':
            if sv not in roles:
                continue
            rank = 3
        elif st == 'function':
            if not tool_fn or sv != tool_fn:
                continue
            rank = 2
        elif st == 'all':
            rank = 1
        else:
            continue
        key = (rank, int(p['id']))
        if best is None or key > best[0]:
            best = (key, p)
    if best is None:
        return {'allow': False, 'reason': 'NO_POLICY', 'policy_id': None,
                'max_batch': 20, 'require_second_confirm': False}
    p = best[1]
    return {
        'allow': bool(p['allow']),
        'reason': '' if p['allow'] else 'POLICY_DENY',
        'policy_id': int(p['id']), 'subject_type': p.get('subject_type'),
        'subject_value': p.get('subject_value'),
        'max_batch': int(p.get('max_batch') or 20),
        'require_second_confirm': bool(p.get('require_second_confirm')),
        'rate_limit': p.get('rate_limit') or {},
    }


def batch_limit(actor, defn) -> int:
    pol = policy_for(actor, defn)
    if pol is None:
        return 20
    if not pol.get('allow'):
        return 0
    return min(int(pol.get('max_batch') or 20), 20)


def _dec(value):
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def needs_second_confirm(defn, row, params, policy: dict | None = None) -> bool:
    """金额/批量/不可撤销 → 需要二次确认（second_ack）。"""
    if policy and policy.get('require_second_confirm'):
        return True
    rule = (row or {}).get('second_confirm_rule') or getattr(defn, 'second_confirm_rule', {}) or {}
    if not isinstance(rule, dict):
        return False
    if rule.get('irreversible') and not bool(getattr(defn, 'reversible', False)):
        return True
    af = rule.get('amount_field')
    agt = rule.get('amount_gt')
    if af and agt is not None:
        val = _dec((params or {}).get(str(af)))
        lim = _dec(agt)
        if val is not None and lim is not None and abs(val) > lim:
            return True
    bgt = rule.get('batch_gt')
    if bgt is not None:
        try:
            count = sum(len(v) for v in (params or {}).values() if isinstance(v, list))
            if count > int(bgt):
                return True
        except (TypeError, ValueError):
            pass
    return False


def object_identity(defn, row, params) -> tuple[str, str]:
    """令牌/七关绑定的对象类型与 id（object_id_field 逗号分隔=按 : 拼）。"""
    row = row or {}
    otype = str(row.get('object_type') or getattr(defn, 'object_type', '') or '')
    fields = str(row.get('object_id_field') or getattr(defn, 'object_id_field', '') or '')
    vals = []
    for f in [x.strip() for x in fields.split(',') if x.strip()]:
        v = (params or {}).get(f)
        if v is None:
            continue
        vals.append(str(v))
    return otype, ':'.join(vals)


def read_params_for(defn, row, params) -> dict:
    """改前回读工具的参数：{读工具参数名: 本动作参数字段}（缺省按 object_id_field 同名映射）。"""
    row = row or {}
    mapping = row.get('read_params') or getattr(defn, 'read_params', {}) or {}
    if not isinstance(mapping, dict) or not mapping:
        fields = str(row.get('object_id_field') or getattr(defn, 'object_id_field', '') or '')
        mapping = {f: f for f in [x.strip() for x in fields.split(',') if x.strip()]}
    out = {}
    for read_param, src in mapping.items():
        if src in (params or {}):
            out[read_param] = (params or {})[src]
    return out


def _defn_from_row(row: dict):
    from app.actions import registry

    return registry.ActionDef(
        action_id=row['action_id'],
        title=row.get('title') or row['action_id'],
        system=row.get('system') or 'suizhou',
        http=row.get('http') or {},
        params_schema=row.get('params_schema') or {'type': 'object'},
        risk=row.get('risk') or 'L0',
        need_confirm=bool(row.get('need_confirm')),
        idempotency=row.get('idempotency') or 'idempotency_key',
        permission=row.get('permission_code') or '',
        audit_code=row.get('audit_code') or ('action.' + row['action_id']),
        timeout_s=float(row.get('timeout_s') or 10),
        reconcile=row.get('reconcile'),
        function_code=row.get('function_code') or '',
        kind=row.get('kind') or '',
        reversible=bool(row.get('reversible')),
        undo_tool_code=row.get('undo_tool_code') or '',
        read_tool_code=row.get('read_tool_code') or '',
        read_params=row.get('read_params') or {},
        object_type=row.get('object_type') or '',
        object_id_field=row.get('object_id_field') or '',
        second_confirm_rule=row.get('second_confirm_rule') or {},
        builtin=bool(row.get('builtin')),
        tool_id=int(row['id']) if row.get('id') is not None else None,
    )


def load_published() -> dict:
    """把 active+enabled 的 tool_def 装进 registry；之前加载过但已失效的摘掉。"""
    from app.actions import registry

    loaded = 0
    removed = 0
    failed: list[str] = []
    try:
        with chat_engine.connect() as conn:
            rows = _rows(conn, 'SELECT ' + _TOOL_COLS + ' FROM office.tool_def '
                               "WHERE status = 'active' AND enabled = 1 ORDER BY action_id")
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office tool load failed (table unavailable?): %s', exc)
        return {'ok': False, 'loaded': 0, 'removed': 0, 'failed': [], 'error': str(exc)[:200]}
    current = {str(r['action_id']) for r in rows}
    for aid in list(_LOADED_IDS - current):
        old = registry.get(aid)
        if old is not None and getattr(old, 'tool_id', None) is not None:
            registry.unregister(aid)
            removed += 1
        _LOADED_IDS.discard(aid)
    for row in rows:
        try:
            defn = _defn_from_row(row)
            registry.install(defn, replace_existing=True)
            _LOADED_IDS.add(defn.action_id)
            loaded += 1
        except Exception as exc:                        # noqa: BLE001 - 单条坏声明不影响其它
            failed.append(str(row.get('action_id') or '?'))
            logger.warning('office tool install failed %s: %s', row.get('action_id'), exc)
    return {'ok': not failed, 'loaded': loaded, 'removed': removed, 'failed': failed}


def loaded_ids() -> set[str]:
    return set(_LOADED_IDS)
