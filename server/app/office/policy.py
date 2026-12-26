# -*- coding: utf-8 -*-
"""office 权限三层唯一出口（CORE-02 / B03）。

功能权限：`office.function_grant`（实时表为准）→ `function_allowed` / `require_function`。
数据权限：`office.data_policy` → `resolve_data_scope` 返回 `ScopeDecision`（B04 的
          `office.semantic` 用它的 org_ids/unit_ids/conditions 生成行级过滤 SQL）。
字段脱敏：`mask_fields`（ds_field.sensitive_level / mask_rule + data_policy.field_masks）。
知识文档：`overlay_doc_visibility` 叠加 `office.doc_policy`（deny 优先，allow 放行，
          无命中原有可见性不变），由 `services.permission.visible_document_filter` 调用。

数据范围口径（RES-01）：
- 组织三层：市 → 县公司（`t_power_supply_company.id` = `county_company_id`）→ 所
  （`t_power_company.id` = `power_station_id`），员工身份只有 `department_id`；
- `identity.who` 已补 `dept_chain / dept_subtree / unit_ids / station_ids /
  subtree_station_ids`，本模块优先用 who 里带的值，缺失时才回落到 identity helper；
- `org` / `dept` → 本人部门对应的所 id；`dept_tree` / `org_tree` → 本人部门子树的所 id；
  `unit` → 县公司 id；`custom` → `scope_expr` 白名单条件解析成具体值；`all` 不过滤；
  `self` 在业务表不可用（RES-01），解析为拒绝（DATA_SCOPE_FORBIDDEN / SELF_SCOPE_UNSUPPORTED）。
- 无命中策略 → 拒绝（403 `DATA_SCOPE_FORBIDDEN`）。
"""
from __future__ import annotations

import copy
import logging
from dataclasses import asdict, dataclass, field
from decimal import Decimal, ROUND_HALF_UP

from fastapi import Depends, HTTPException
from sqlalchemy import and_, false, or_, text

from app.core.database import chat_engine
from app.core.deps import CurrentActor, get_current_actor
from app.office.constants import FUNCTION_CODES
from app.services import identity

logger = logging.getLogger(__name__)

FUNCTION_DENIED = 'FUNCTION_FORBIDDEN'
DATA_SCOPE_DENIED = 'DATA_SCOPE_FORBIDDEN'
SUBJECT_TYPES = ('all', 'role', 'user', 'org')
SCOPE_KINDS = ('all', 'self', 'dept', 'dept_tree', 'org', 'org_tree', 'unit', 'custom')
CUSTOM_OPS = ('=', '==', '!=', '>', '>=', '<', '<=', 'in', 'not_in', 'between', 'is_null')
VALUE_FROMS = (
    'user.login', 'user.dept_id', 'user.dept_chain', 'user.dept_subtree',
    'user.unit_ids', 'user.station_ids', 'user.subtree_station_ids', 'user.roles',
    'literal',
)
MASK_RULES = ('none', 'hide', 'asterisk', 'last4', 'mask_middle', 'round_100')
MASK_RULE_ALIASES = {
    'amount_hide': 'hide',
    'phone': 'mask_middle',
    'mask_phone': 'mask_middle',
    'mobile': 'mask_middle',
    'id_card': 'mask_middle',
}
DOC_EFFECTS = ('allow', 'deny')


class PolicyError(Exception):
    """权限/策略业务错（API 层转 HTTPException）。"""

    def __init__(self, status: int, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = detail or {}


# ── 身份上下文 ──────────────────────────────────────────────────────────

def _login(actor) -> str:
    if isinstance(actor, str):
        return actor.strip()
    if isinstance(actor, dict):
        return str(actor.get('login') or actor.get('username') or '').strip()
    return str(getattr(actor, 'username', '') or '').strip()


def _platform_roles(actor, login: str) -> list[str]:
    out: list[str] = []

    def add(v):
        s = str(v or '').strip()
        if s and s not in out:
            out.append(s)

    rc = getattr(actor, 'role_codes', None)
    if isinstance(actor, dict):
        rc = actor.get('role_codes') or rc
    for r in rc or []:
        add(r)
    is_admin = bool(getattr(actor, 'is_admin', False)) or (
        isinstance(actor, dict) and bool(actor.get('is_admin')))
    if is_admin:
        add('admin')
    if not out and login:
        try:
            with chat_engine.connect() as conn:
                role = conn.execute(text(
                    "SELECT role FROM base.app_user WHERE username = :l "
                    "AND status = 'active' LIMIT 1"), {'l': login}).scalar()
            if role:
                add(role)
        except Exception as exc:                        # noqa: BLE001
            logger.warning('office policy platform role lookup failed: %s', exc)
    return out


def _ints(values) -> list[int]:
    out: list[int] = []
    for v in values or []:
        try:
            n = int(v)
        except (TypeError, ValueError):
            continue
        if n not in out:
            out.append(n)
    return out


def _context(actor) -> dict:
    """本人身份 + 组织范围原始素材（平台角色 + HR 角色、部门链/子树、单位/所 id）。"""
    login = _login(actor)
    ident: dict = {}
    if login:
        try:
            ident = identity.who(login) or {}
        except Exception as exc:                        # noqa: BLE001
            logger.warning('office policy identity.who failed: %s', exc)
    if not isinstance(ident, dict):
        ident = {}
    dept = int(ident.get('dept_id') or 0)
    chain = ident.get('dept_chain')
    if chain is None:
        try:
            chain = identity.dept_chain(dept) if dept else []
        except Exception:                               # noqa: BLE001
            chain = [dept] if dept else []
    chain = _ints(chain)
    subtree = ident.get('dept_subtree')
    if subtree is None:
        try:
            subtree = identity.dept_subtree(dept) if dept else []
        except Exception:                               # noqa: BLE001
            subtree = [dept] if dept else []
    subtree = _ints(subtree)
    station_ids = ident.get('station_ids')
    if station_ids is None:
        try:
            station_ids = identity.station_ids_for_depts([dept]) if dept else []
        except Exception:                               # noqa: BLE001
            station_ids = []
    station_ids = _ints(station_ids)
    subtree_station_ids = ident.get('subtree_station_ids')
    if subtree_station_ids is None:
        try:
            subtree_station_ids = identity.station_ids_for_depts(subtree) if subtree else []
        except Exception:                               # noqa: BLE001
            subtree_station_ids = []
    subtree_station_ids = _ints(subtree_station_ids)
    unit_ids = ident.get('unit_ids')
    if unit_ids is None:
        try:
            unit_ids = identity.county_ids_for_depts(chain) if chain else []
        except Exception:                               # noqa: BLE001
            unit_ids = []
    unit_ids = _ints(unit_ids)

    roles: list[str] = []
    for r in [*_platform_roles(actor, login), *(ident.get('roles') or [])]:
        s = str(r or '').strip()
        if s and s not in roles:
            roles.append(s)
    if not roles:
        roles = ['user']
    return {
        'login': login, 'dept_id': dept, 'dept_chain': chain, 'dept_subtree': subtree,
        'station_ids': station_ids, 'subtree_station_ids': subtree_station_ids,
        'unit_ids': unit_ids, 'roles': roles,
    }


# ── 功能权限 ────────────────────────────────────────────────────────────

def _grant_rows() -> list[dict]:
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            'SELECT role_code, function_code, allowed FROM office.function_grant')).mappings().all()
    return [dict(r) for r in rows]


def _decide_function(rows: list[dict], roles: list[str], code: str) -> bool:
    explicit = [r for r in rows if r['function_code'] == code and r['role_code'] in roles]
    if explicit:
        # 同一人多个角色都有显式授予时按「收窄优先」：任一 false 即拒绝
        return all(bool(r['allowed']) for r in explicit)
    # 未配置的主体（如 HR 角色）继承 user 行
    fallback = [r for r in rows if r['function_code'] == code and r['role_code'] == 'user']
    return bool(fallback) and all(bool(r['allowed']) for r in fallback)


def function_allowed(actor, code: str) -> bool:
    """功能码判定（实时查 office.function_grant，不走缓存）。"""
    code = str(code or '').strip()
    if not code:
        return False
    try:
        rows = _grant_rows()
    except Exception as exc:                            # noqa: BLE001 - 表不可用保守拒绝
        logger.warning('office function grant lookup failed: %s', exc)
        return False
    ctx = _context(actor)
    return _decide_function(rows, ctx['roles'], code)


def effective_functions(actor) -> dict[str, bool]:
    """当前账号的全部功能码判定（前端菜单/诊断用）。"""
    try:
        rows = _grant_rows()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office function grant lookup failed: %s', exc)
        rows = []
    ctx = _context(actor)
    return {code: _decide_function(rows, ctx['roles'], code) for code in FUNCTION_CODES}


def require_function(code: str):
    """FastAPI 依赖工厂：`Depends(require_function('office.xxx'))`。"""
    def _checker(actor: CurrentActor = Depends(get_current_actor)) -> CurrentActor:
        if not function_allowed(actor, code):
            raise HTTPException(status_code=403, detail={
                'code': FUNCTION_DENIED,
                'message': '缺少功能权限：%s' % code,
                'function_code': code,
            })
        return actor

    return _checker


# ── 数据范围 ────────────────────────────────────────────────────────────

@dataclass
class ScopeDecision:
    """`resolve_data_scope` 的结果；B04 用 org_ids/unit_ids/conditions 生成 SQL。"""

    dataset_code: str | None = None
    metric_code: str | None = None
    dataset_id: int | None = None
    allowed: bool = False
    status: int = 403
    code: str = DATA_SCOPE_DENIED
    message: str = ''
    reason: str = ''
    policy_id: int | None = None
    subject_type: str = ''
    subject_value: str = ''
    scope_kind: str = ''
    all_scope: bool = False
    org_ids: list[int] = field(default_factory=list)
    unit_ids: list[int] = field(default_factory=list)
    dept_ids: list[int] = field(default_factory=list)
    conditions: list[dict] = field(default_factory=list)
    row_limit: int = 2000
    field_masks: dict = field(default_factory=dict)
    login: str = ''
    roles: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def row_filter_spec(self) -> dict:
        """给 B04 的过滤规格：mode ∈ all / org_ids / unit_ids / custom / deny。"""
        if not self.allowed:
            mode = 'deny'
        elif self.all_scope:
            mode = 'all'
        elif self.org_ids:
            mode = 'org_ids'
        elif self.unit_ids:
            mode = 'unit_ids'
        elif self.conditions:
            mode = 'custom'
        else:
            mode = 'deny'
        return {
            'mode': mode, 'org_ids': list(self.org_ids), 'unit_ids': list(self.unit_ids),
            'dept_ids': list(self.dept_ids), 'conditions': copy.deepcopy(self.conditions),
            'row_limit': self.row_limit, 'field_masks': dict(self.field_masks),
        }


def _deny(ctx: dict, dataset_code, metric_code, ds_id, reason: str, message: str,
          policy: dict | None = None, scope_kind: str = '') -> ScopeDecision:
    return ScopeDecision(
        dataset_code=dataset_code, metric_code=metric_code, dataset_id=ds_id,
        allowed=False, status=403, code=DATA_SCOPE_DENIED, message=message, reason=reason,
        policy_id=int(policy['id']) if policy else None,
        subject_type=str(policy.get('subject_type') or '') if policy else '',
        subject_value=str(policy.get('subject_value') or '') if policy else '',
        scope_kind=scope_kind, login=ctx.get('login') or '',
        roles=list(ctx.get('roles') or []),
    )


def _data_policy_rows() -> list[dict]:
    with chat_engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT id, subject_type, subject_value, dataset_id, metric_code, scope_kind,
                   scope_expr, field_masks, row_limit, enabled
            FROM office.data_policy
            WHERE enabled = 1
            ORDER BY id""")).mappings().all()
    return [dict(r) for r in rows]


def validate_scope_expr(scope_expr) -> list[dict]:
    """校验并规范 custom 的 scope_expr；不合法抛 PolicyError(400)。"""
    if scope_expr is None:
        return []
    if not isinstance(scope_expr, list):
        raise PolicyError(400, 'BAD_SCOPE_EXPR', 'scope_expr 必须是数组')
    out: list[dict] = []
    for i, item in enumerate(scope_expr):
        if not isinstance(item, dict):
            raise PolicyError(400, 'BAD_SCOPE_EXPR', 'scope_expr[%d] 必须是对象' % i)
        field_name = str(item.get('field') or '').strip()
        op = str(item.get('op') or '').strip()
        value_from = str(item.get('value_from') or 'literal').strip()
        if not field_name:
            raise PolicyError(400, 'BAD_SCOPE_EXPR', 'scope_expr[%d] 缺 field' % i)
        if op not in CUSTOM_OPS:
            raise PolicyError(400, 'BAD_SCOPE_EXPR',
                              'scope_expr[%d] 不支持的 op：%s' % (i, op))
        if value_from not in VALUE_FROMS:
            raise PolicyError(400, 'BAD_SCOPE_EXPR',
                              'scope_expr[%d] 不支持的 value_from：%s' % (i, value_from))
        norm = {'field': field_name, 'op': '=' if op == '==' else op,
                'value_from': value_from}
        if value_from == 'literal' and op != 'is_null':
            if 'value' not in item:
                raise PolicyError(400, 'BAD_SCOPE_EXPR',
                                  'scope_expr[%d] value_from=literal 需要 value' % i)
            norm['value'] = item.get('value')
        out.append(norm)
    return out


def _resolve_values(src: str, item: dict, ctx: dict):
    if src == 'literal':
        return item.get('value')
    if src == 'user.login':
        return ctx.get('login') or ''
    if src == 'user.dept_id':
        return ctx.get('dept_id') or 0
    if src == 'user.dept_chain':
        return list(ctx.get('dept_chain') or [])
    if src == 'user.dept_subtree':
        return list(ctx.get('dept_subtree') or [])
    if src == 'user.unit_ids':
        return list(ctx.get('unit_ids') or [])
    if src == 'user.station_ids':
        return list(ctx.get('station_ids') or [])
    if src == 'user.subtree_station_ids':
        return list(ctx.get('subtree_station_ids') or [])
    if src == 'user.roles':
        return list(ctx.get('roles') or [])
    raise PolicyError(400, 'BAD_SCOPE_EXPR', '不支持的 value_from：%s' % src)


def _resolve_conditions(scope_expr: list[dict], ctx: dict) -> tuple[list[dict], str]:
    """把 custom 条件解析成具体值；返回 (conditions, why)。why 非空表示无值/非法。"""
    out: list[dict] = []
    for i, item in enumerate(scope_expr):
        field_name = item['field']
        op = item['op']
        try:
            val = _resolve_values(item.get('value_from') or 'literal', item, ctx)
        except PolicyError:
            return [], 'BAD_SCOPE_EXPR'
        if op == 'is_null':
            out.append({'field': field_name, 'op': op, 'value': None})
            continue
        if op in ('in', 'not_in'):
            if val is None:
                vals = []
            elif isinstance(val, (list, tuple, set)):
                vals = list(val)
            else:
                vals = [val]
            if not vals:
                return [], 'EMPTY_SCOPE'
            out.append({'field': field_name, 'op': op, 'value': vals})
            continue
        if op == 'between':
            if not isinstance(val, (list, tuple)) or len(val) != 2:
                return [], 'BAD_SCOPE_EXPR'
            out.append({'field': field_name, 'op': op, 'value': [val[0], val[1]]})
            continue
        if isinstance(val, (list, tuple)):
            if len(val) != 1:
                return [], 'BAD_SCOPE_EXPR'
            val = val[0]
        if val is None or val == '':
            return [], 'EMPTY_SCOPE'
        out.append({'field': field_name, 'op': op, 'value': val})
    return out, ''


def _row_limit(value) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = 2000
    if n <= 0:
        n = 2000
    return min(n, 5000)


def resolve_data_scope(actor, dataset_code: str | None = None,
                       metric_code: str | None = None) -> ScopeDecision:
    """解析当前账号对某数据集/指标的数据范围。

    匹配优先级：subject `user > org > role > all`；同主体等级内按「指标专属 > 数据集专属 >
    最近部门 > 最新 id」选一条。无命中/无可用值一律返回 allowed=False（403）。
    """
    ctx = _context(actor)
    code = (dataset_code or '').strip() or None
    mcode = (metric_code or '').strip() or None
    ds_id: int | None = None
    if code:
        try:
            with chat_engine.connect() as conn:
                ds_id = conn.execute(text(
                    'SELECT id FROM office.ds_dataset WHERE code = :c'), {'c': code}).scalar()
        except Exception as exc:                        # noqa: BLE001
            logger.warning('office policy dataset lookup failed: %s', exc)
            return _deny(ctx, code, mcode, None, 'POLICY_UNAVAILABLE', '权限策略暂不可用')
        if ds_id is None:
            return _deny(ctx, code, mcode, None, 'DATASET_NOT_FOUND',
                         '数据集未登记：%s' % code)
        ds_id = int(ds_id)
    try:
        rows = _data_policy_rows()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office policy data_policy load failed: %s', exc)
        return _deny(ctx, code, mcode, ds_id, 'POLICY_UNAVAILABLE', '权限策略暂不可用')

    chain_str = [str(d) for d in ctx['dept_chain']]
    candidates = []
    for p in rows:
        if p.get('dataset_id') is not None:
            if ds_id is None or int(p['dataset_id']) != ds_id:
                continue
        if p.get('metric_code'):
            if not mcode or str(p['metric_code']) != mcode:
                continue
        st = str(p.get('subject_type') or '')
        org_idx = 10 ** 6
        if st == 'user':
            if str(p.get('subject_value') or '') != ctx['login']:
                continue
            rank = 4
        elif st == 'org':
            sv = str(p.get('subject_value') or '')
            if sv not in chain_str:
                continue
            org_idx = chain_str.index(sv)
            rank = 3
        elif st == 'role':
            if str(p.get('subject_value') or '') not in ctx['roles']:
                continue
            rank = 2
        elif st == 'all':
            rank = 1
        else:
            continue
        key = (rank, 1 if p.get('metric_code') else 0,
               1 if p.get('dataset_id') is not None else 0, -org_idx, int(p['id']))
        candidates.append((key, p))

    if not candidates:
        return _deny(ctx, code, mcode, ds_id, 'NO_POLICY',
                     '当前账号没有该数据集/指标的数据范围授权')
    best = max(candidates, key=lambda x: x[0])[1]
    kind = str(best.get('scope_kind') or 'all')
    limits = _row_limit(best.get('row_limit'))
    masks = dict(best.get('field_masks') or {})

    def decision(**kw) -> ScopeDecision:
        base = dict(
            dataset_code=code, metric_code=mcode, dataset_id=ds_id,
            policy_id=int(best['id']),
            subject_type=str(best.get('subject_type') or ''),
            subject_value=str(best.get('subject_value') or ''),
            scope_kind=kind, row_limit=limits, field_masks=masks,
            login=ctx['login'], roles=list(ctx['roles']),
        )
        base.update(kw)
        return ScopeDecision(**base)

    if kind == 'all':
        return decision(allowed=True, status=200, code='', message='', all_scope=True)
    if kind == 'self':
        return decision(allowed=False, status=403, code=DATA_SCOPE_DENIED,
                        message='当前业务表不支持按本人（self）范围过滤，请改配 org/unit/dept_tree',
                        reason='SELF_SCOPE_UNSUPPORTED')
    if kind in ('dept', 'org'):
        org_ids = list(ctx['station_ids']) if ctx['dept_id'] else []
        if not org_ids:
            return decision(allowed=False, status=403, code=DATA_SCOPE_DENIED,
                            message='当前账号的部门没有对应的供电所范围',
                            reason='EMPTY_SCOPE')
        return decision(allowed=True, status=200, code='', message='',
                        org_ids=org_ids, dept_ids=[ctx['dept_id']])
    if kind in ('dept_tree', 'org_tree'):
        org_ids = list(ctx['subtree_station_ids'])
        if not org_ids:
            return decision(allowed=False, status=403, code=DATA_SCOPE_DENIED,
                            message='当前账号的部门子树没有对应的供电所范围',
                            reason='EMPTY_SCOPE')
        return decision(allowed=True, status=200, code='', message='',
                        org_ids=org_ids, dept_ids=list(ctx['dept_subtree']))
    if kind == 'unit':
        unit_ids = list(ctx['unit_ids'])
        if not unit_ids:
            return decision(allowed=False, status=403, code=DATA_SCOPE_DENIED,
                            message='当前账号不在县公司层级，没有 unit 范围',
                            reason='EMPTY_SCOPE')
        return decision(allowed=True, status=200, code='', message='', unit_ids=unit_ids)
    if kind == 'custom':
        try:
            expr = validate_scope_expr(best.get('scope_expr'))
        except PolicyError as exc:
            return decision(allowed=False, status=403, code=DATA_SCOPE_DENIED,
                            message='数据范围配置不合法：%s' % exc.message,
                            reason='BAD_SCOPE_EXPR')
        if not expr:
            return decision(allowed=False, status=403, code=DATA_SCOPE_DENIED,
                            message='custom 范围没有配置条件', reason='BAD_SCOPE_EXPR')
        conditions, why = _resolve_conditions(expr, ctx)
        if why:
            return decision(allowed=False, status=403, code=DATA_SCOPE_DENIED,
                            message='数据范围条件解析为空或非法（%s）' % why, reason=why)
        return decision(allowed=True, status=200, code='', message='',
                        conditions=conditions)
    return decision(allowed=False, status=403, code=DATA_SCOPE_DENIED,
                    message='不支持的数据范围类型：%s' % kind, reason='BAD_SCOPE_KIND')


def require_data_scope(actor, dataset_code: str | None = None,
                       metric_code: str | None = None) -> ScopeDecision:
    """解析失败直接抛 PolicyError（403 DATA_SCOPE_FORBIDDEN），成功返回 ScopeDecision。"""
    d = resolve_data_scope(actor, dataset_code=dataset_code, metric_code=metric_code)
    if not d.allowed:
        raise PolicyError(d.status, d.code or DATA_SCOPE_DENIED, d.message,
                          detail={'reason': d.reason, 'policy_id': d.policy_id,
                                  'scope_kind': d.scope_kind})
    return d


# ── 字段脱敏 ────────────────────────────────────────────────────────────

def _apply_mask(value, rule: str):
    rule = (rule or 'none').lower()
    rule = MASK_RULE_ALIASES.get(rule, rule)
    if rule in ('', 'none'):
        return value
    if rule == 'hide':
        return None
    if rule == 'asterisk':
        return '***'
    if rule == 'last4':
        s = str(value)
        if len(s) <= 4:
            return '***'
        return ('*' * (len(s) - 4)) + s[-4:]
    if rule == 'mask_middle':
        s = str(value)
        if len(s) >= 7:
            return s[:3] + '****' + s[-4:]
        if len(s) >= 4:
            return s[:1] + '**' + s[-1:]
        return '***'
    if rule == 'round_100':
        try:
            d = Decimal(str(value))
            q = (d / Decimal(100)).quantize(Decimal('1'), rounding=ROUND_HALF_UP) * Decimal(100)
            return str(q)
        except Exception:                               # noqa: BLE001
            return '***'
    return '***'


def _field_meta(fields) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if isinstance(fields, dict):
        for name, meta in fields.items():
            if isinstance(meta, dict):
                out[str(name)] = meta
            else:
                out[str(name)] = {'sensitive_level': 'none', 'mask_rule': str(meta)}
    elif fields:
        for f in fields:
            if not isinstance(f, dict):
                continue
            name = f.get('source_name') or f.get('name') or f.get('field')
            if name:
                out[str(name)] = f
    return out


def mask_fields(rows, masks: dict | None = None, fields=None) -> list[dict]:
    """对查询结果脱敏：ds_field 的 sensitive_level/mask_rule + 策略 field_masks。

    - `rows`: list[dict]（不改原对象，返回新 dict 列表）。
    - `masks`: `{字段: 规则}`，一般来自 `ScopeDecision.field_masks`。
    - `fields`: ds_field 行列表（`source_name` 匹配）或 `{字段: {sensitive_level, mask_rule}}`。
    - 规则：`hide`→None；`asterisk`→***；`last4`；`mask_middle`；`round_100`；
      `secret` 级别无论 mask_rule 都是 None（默认不出）；`sensitive` 且未配规则默认 `asterisk`。
    """
    metas = _field_meta(fields)
    masks = {str(k): str(v) for k, v in (masks or {}).items() if v is not None}
    out: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            out.append(row)
            continue
        new = dict(row)
        for name in list(new.keys()):
            meta = metas.get(str(name)) or {}
            level = str(meta.get('sensitive_level') or 'none').lower()
            rule = str(meta.get('mask_rule') or 'none').lower() or 'none'
            if level == 'secret':
                eff = 'hide'
            else:
                if level == 'sensitive' and rule == 'none':
                    rule = 'asterisk'
                eff = masks.get(str(name), rule)
            if eff and eff != 'none':
                new[name] = _apply_mask(new.get(name), str(eff))
        out.append(new)
    return out


# ── 知识文档：在现有可见性上叠加 doc_policy ─────────────────────────────

def _doc_policy_rows() -> list[dict]:
    with chat_engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT doc_id, kb_id, subject_type, subject_value, effect
            FROM office.doc_policy
            WHERE enabled = 1""")).mappings().all()
    return [dict(r) for r in rows]


def overlay_doc_visibility(actor, doc_cls, base):
    """在现有可见性条件 `base` 上叠加 office.doc_policy。

    - 匹配当前账号的 deny：doc→全局排除；kb→排除该库文档（deny 优先，管理员同样受限）。
    - 匹配当前账号的 allow：`base OR allow`（给私有文档额外放行；不改其他文档的旧口径）。
    - 无任何匹配规则：原样返回 `base`（旧接口默认结果不变）。
    - 策略读取异常：fail-closed，返回 false()（本轮文档查询/检索一律不可见），不再退回 base。
    """
    login = _login(actor)
    if not login:
        return base
    try:
        rows = _doc_policy_rows()
    except Exception as exc:                            # noqa: BLE001 - 安全：失败即拒绝
        logger.warning('office doc_policy load failed, deny all documents: %s', exc)
        return false()
    if not rows:
        return base
    ctx = _context(actor)
    chain = {str(d) for d in ctx.get('dept_chain') or []}
    roles = set(ctx.get('roles') or [])
    deny_doc: set[int] = set()
    deny_kb: set[int] = set()
    allow_doc: set[int] = set()
    allow_kb: set[int] = set()
    matched = False
    for r in rows:
        st = str(r.get('subject_type') or '')
        sv = str(r.get('subject_value') or '')
        if st == 'user':
            if sv != login:
                continue
        elif st == 'role':
            if sv not in roles:
                continue
        elif st == 'org':
            if sv not in chain:
                continue
        else:
            continue
        matched = True
        effect = str(r.get('effect') or '').lower()
        target_doc = deny_doc if effect == 'deny' else allow_doc if effect == 'allow' else None
        target_kb = deny_kb if effect == 'deny' else allow_kb if effect == 'allow' else None
        if target_doc is None:
            continue
        if r.get('doc_id') is not None:
            target_doc.add(int(r['doc_id']))
        if r.get('kb_id') is not None:
            target_kb.add(int(r['kb_id']))
    if not matched:
        return base
    clauses = [base]
    if deny_doc:
        clauses.append(doc_cls.id.notin_(deny_doc))
    if deny_kb:
        clauses.append(doc_cls.kb_id.notin_(deny_kb))
    if allow_doc or allow_kb:
        allow_parts = [base]
        if allow_doc:
            allow_parts.append(doc_cls.id.in_(allow_doc))
        if allow_kb:
            allow_parts.append(doc_cls.kb_id.in_(allow_kb))
        clauses[0] = or_(*allow_parts)
    return and_(*clauses) if len(clauses) > 1 else clauses[0]
