# -*- coding: utf-8 -*-
"""业务动作注册表（T13）：允许的动作白名单 + 声明校验。

只认注册过的 ActionDef：模型/调用方只能传 action_id 和参数，不能给 URL。
声明里的 `http` 是服务端代调用的地址，`GET /api/actions` 不对外暴露。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any

RISKS = ('L0', 'L1', 'L2', 'L3')
METHODS = ('GET', 'POST', 'PUT', 'PATCH')        # 删除类（DELETE）一律不进白名单
PARAM_TYPES = ('string', 'integer', 'number', 'boolean', 'array', 'object')

_ACTION_ID_RE = re.compile(r'^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,4}$')
_PUBLIC_PARAM_KEYS = ('type', 'required', 'description', 'enum', 'min', 'max')


class RegistryError(ValueError):
    """动作声明不合法或重复注册。"""


@dataclass(frozen=True)
class ActionDef:
    action_id: str
    title: str
    system: str
    http: dict[str, Any]              # {method, path}：服务端代调，path 以 / 开头
    params_schema: dict[str, Any]     # {type:'object', properties:{...}, required:[...]}
    risk: str                         # L0 只读 / L1 草稿 / L2 写 / L3 编排
    need_confirm: bool
    idempotency: str                  # 幂等键策略说明（如 task_id+action_id）
    permission: str                   # 权限码
    audit_code: str                   # action.*
    timeout_s: float = 10.0
    reconcile: dict[str, Any] | None = None   # 超时对账查询 {method, path}，用原参数查
    extra: dict[str, Any] = field(default_factory=dict)
    # ── ACT-01：工具登记/写操作监管（tool_def 映射；默认值兼容老的声明）──
    function_code: str = ''                   # 功能码（CORE-02 require_function）
    kind: str = ''                            # read | write（空=按 risk 推导）
    reversible: bool = False                  # 是否能撤回
    undo_tool_code: str = ''                  # 撤回动作 action_id
    read_tool_code: str = ''                  # 改前回读动作（如 workorder.get）
    read_params: dict[str, Any] = field(default_factory=dict)  # 回读参数：{读工具参数名: 本动作参数字段}
    object_type: str = ''                     # 令牌/七关绑定的对象类型
    object_id_field: str = ''                 # 对象 id 字段（逗号分隔=多字段拼 :）
    second_confirm_rule: dict[str, Any] = field(default_factory=dict)  # {amount_field,amount_gt,batch_gt,irreversible}
    builtin: bool = False                     # 来自代码内置注册表（seed 标记）
    tool_id: int | None = None                # office.tool_def.id（DB 加载时填）


_REGISTRY: dict[str, ActionDef] = {}
_AUDIT_CODES: dict[str, str] = {}


def _non_empty(value, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RegistryError('动作声明的 %s 不能为空' % name)
    return value.strip()


def _check_http(spec: dict, name: str, allowed_methods=METHODS) -> None:
    if not isinstance(spec, dict):
        raise RegistryError('%s 必须是 {method, path}' % name)
    method = str(spec.get('method') or '').upper()
    path = spec.get('path')
    if method not in allowed_methods:
        raise RegistryError('%s.method 不支持：%r（可用 %s）' % (name, method, '/'.join(allowed_methods)))
    if not isinstance(path, str) or not path.startswith('/') or '://' in path:
        raise RegistryError('%s.path 必须是站内绝对路径（以 / 开头，不能带域名）' % name)
    mode = spec.get('params_in')
    if mode is not None and mode not in ('query', 'json'):
        raise RegistryError('%s.params_in 只能是 query 或 json' % name)


def _check_field(spec, name: str) -> None:
    if not isinstance(spec, dict) or spec.get('type') not in PARAM_TYPES:
        raise RegistryError('参数 %s 的 type 只能是 %s' % (name, '/'.join(PARAM_TYPES)))
    t = spec['type']
    if t == 'array':
        sub = spec.get('items')
        if not isinstance(sub, dict):
            raise RegistryError('数组参数 %s 必须声明 items 元素类型' % name)
        _check_field(sub, name + '[]')
    elif t == 'object':
        props = spec.get('properties') or {}
        if not isinstance(props, dict):
            raise RegistryError('对象参数 %s 的 properties 必须是对象' % name)
        for k, v in props.items():
            _check_field(v, '%s.%s' % (name, k))
        for k in spec.get('required') or []:
            if k not in props:
                raise RegistryError('必填参数 %s.%s 没有在 properties 里声明' % (name, k))


def _check_schema(schema: dict) -> None:
    if not isinstance(schema, dict):
        raise RegistryError('params_schema 必须是对象')
    if schema.get('type', 'object') != 'object':
        raise RegistryError('params_schema.type 只能是 object')
    props = schema.get('properties') or {}
    if not isinstance(props, dict):
        raise RegistryError('params_schema.properties 必须是对象')
    for name, spec in props.items():
        _check_field(spec, name)
    required = schema.get('required') or []
    if not isinstance(required, list):
        raise RegistryError('params_schema.required 必须是数组')
    for name in required:
        if name not in props:
            raise RegistryError('必填参数 %s 没有在 properties 里声明' % name)


def validate_def(defn: ActionDef) -> None:
    if not isinstance(defn, ActionDef):
        raise RegistryError('只能注册 ActionDef')
    if not _ACTION_ID_RE.match(defn.action_id or ''):
        raise RegistryError('action_id 格式不合法：%r（例 budget.dashboard.read）' % (defn.action_id,))
    _non_empty(defn.title, 'title')
    _non_empty(defn.system, 'system')
    _check_http(defn.http, 'http')
    _check_schema(defn.params_schema or {})
    if defn.risk not in RISKS:
        raise RegistryError('risk 只能是 %s' % '/'.join(RISKS))
    if not isinstance(defn.need_confirm, bool):
        raise RegistryError('need_confirm 必须是布尔值')
    if defn.risk != 'L0' and not defn.need_confirm:
        raise RegistryError('%s 档动作必须 need_confirm=true（非只读一律要人确认）' % defn.risk)
    _non_empty(defn.idempotency, 'idempotency')
    _non_empty(defn.permission, 'permission')
    if not str(defn.audit_code or '').startswith('action.'):
        raise RegistryError('audit_code 必须以 action. 开头')
    if float(defn.timeout_s or 0) <= 0:
        raise RegistryError('timeout_s 必须大于 0')
    if defn.reconcile is not None:
        _check_http(defn.reconcile, 'reconcile', allowed_methods=('GET', 'POST'))


def register(defn: ActionDef) -> ActionDef:
    """注册一个动作；声明不合法或 action_id/audit_code 重复直接拒绝。"""
    validate_def(defn)
    if defn.action_id in _REGISTRY:
        raise RegistryError('动作重复注册：%s' % defn.action_id)
    used = _AUDIT_CODES.get(defn.audit_code)
    if used:
        raise RegistryError('audit_code %s 已被 %s 使用' % (defn.audit_code, used))
    _REGISTRY[defn.action_id] = defn
    _AUDIT_CODES[defn.audit_code] = defn.action_id
    return defn


def install(defn: ActionDef, *, replace_existing: bool = True) -> ActionDef:
    """注册或替换一个动作（DB 加载器/测试用；校验规则同 register）。"""
    validate_def(defn)
    old = _REGISTRY.get(defn.action_id)
    used = _AUDIT_CODES.get(defn.audit_code)
    if used and used != defn.action_id:
        raise RegistryError('audit_code %s 已被 %s 使用' % (defn.audit_code, used))
    if old is not None:
        if not replace_existing:
            raise RegistryError('动作重复注册：%s' % defn.action_id)
        _AUDIT_CODES.pop(old.audit_code, None)
    _REGISTRY[defn.action_id] = defn
    _AUDIT_CODES[defn.audit_code] = defn.action_id
    return defn


def unregister(action_id: str) -> bool:
    """注销（测试用；生产不暴露接口）。"""
    defn = _REGISTRY.pop(action_id, None)
    if defn is not None:
        _AUDIT_CODES.pop(defn.audit_code, None)
        return True
    return False


def get(action_id: str) -> ActionDef | None:
    return _REGISTRY.get((action_id or '').strip())


def public(defn: ActionDef) -> dict:
    """给前端/管理员看的字段：不暴露 http 地址、对账地址、超时。"""
    props = {}
    for name, spec in ((defn.params_schema or {}).get('properties') or {}).items():
        props[name] = {k: spec[k] for k in _PUBLIC_PARAM_KEYS if k in spec}
    out = {
        'action_id': defn.action_id,
        'title': defn.title,
        'system': defn.system,
        'risk': defn.risk,
        'need_confirm': defn.need_confirm,
        'permission': defn.permission,
        'idempotency': defn.idempotency,
        'audit_code': defn.audit_code,
        'params_schema': {'type': 'object', 'properties': props,
                          'required': list((defn.params_schema or {}).get('required') or [])},
    }
    note = (defn.extra or {}).get('note')
    if note:
        out['note'] = note
    return out


def list_public() -> list[dict]:
    return [public(d) for d in sorted(_REGISTRY.values(), key=lambda d: d.action_id)]


def all_defs() -> list[ActionDef]:
    return sorted(_REGISTRY.values(), key=lambda d: d.action_id)


# ── 内置动作（T13 骨架先接一个只读真实接口：预算执行看板）──────────────────
register(ActionDef(
    action_id='budget.dashboard.read',
    title='预算执行看板（只读）',
    system='suizhou',
    http={'method': 'GET', 'path': '/api/power/budgetExecution/dashboard'},
    params_schema={
        'type': 'object',
        'properties': {
            'year': {'type': 'integer', 'description': '年度（1900-9998）', 'min': 1900, 'max': 9998},
            'countyCompanyId': {'type': 'integer', 'description': '县公司 ID'},
            'powerStationId': {'type': 'integer', 'description': '供电所 ID'},
        },
    },
    risk='L0',
    need_confirm=False,
    idempotency='idempotency_key（只读可不传）',
    permission='search:query',
    audit_code='action.budget.dashboard.read',
    timeout_s=8.0,
))

register(ActionDef(
    action_id='cost.engineering.page',
    title='施工成本工程分页（只读）',
    system='suizhou',
    http={'method': 'POST', 'path': '/api/cost/engineering/page'},
    params_schema={
        'type': 'object',
        'properties': {
            'pageNum': {'type': 'integer', 'required': True, 'min': 1, 'max': 1000,
                        'description': '页码，从 1 开始'},
            'pageSize': {'type': 'integer', 'required': True, 'min': 1, 'max': 500,
                         'description': '每页条数（最大 500）'},
            'workContent': {'type': 'string', 'description': '作业内容，模糊查询'},
            'code': {'type': 'string', 'description': '编号，模糊查询'},
            'searchCount': {'type': 'boolean', 'description': '是否返回总条数'},
        },
    },
    risk='L0',
    need_confirm=False,
    idempotency='idempotency_key（只读可不传）',
    permission='search:query',
    audit_code='action.cost.engineering.page',
    timeout_s=8.0,
))

# ── T15：县公司内部预算调剂（L1 草稿 → 人确认 → submit）──────────────────
# 真实随州接口：BudgetAdjustmentController，挂 /api 前缀。
# Form = {countyCompanyId, year, expectedRevision, requestId, reason, items:[{powerStationId, delta}]}
_BUDGET_FORM_SCHEMA = {
    'type': 'object',
    'properties': {
        'countyCompanyId': {'type': 'integer', 'required': True, 'min': 1},
        'year': {'type': 'string', 'required': True, 'description': '年度，如 2026'},
        'expectedRevision': {'type': 'integer', 'required': True, 'min': 0,
                             'description': '本次预算版本号（先取 context）'},
        'requestId': {'type': 'string', 'required': True,
                      'description': '请求编号（16-64 位字母数字_-，幂等键，唯一）'},
        'reason': {'type': 'string', 'required': True, 'description': '调剂原因（≤500 字）'},
        'items': {'type': 'array', 'required': True, 'items': {
            'type': 'object',
            'properties': {
                'powerStationId': {'type': 'integer', 'required': True},
                'delta': {'type': 'string', 'required': True,
                          'description': '调整金额（元，十进制字符串，最多两位小数；负数=调出，正数=调入）'},
            },
        }},
    },
}

register(ActionDef(
    action_id='budget.adjustment.context',
    title='预算调剂上下文（只读：当前预算/占用/可调出额度/版本）',
    system='suizhou',
    http={'method': 'GET', 'path': '/api/powerCompany/budgetAdjustment/context'},
    params_schema={'type': 'object', 'properties': {
        'countyCompanyId': {'type': 'integer', 'required': True, 'min': 1},
        'year': {'type': 'string', 'required': True, 'description': '年度，如 2026'},
    }},
    risk='L0', need_confirm=False, idempotency='idempotency_key（只读可不传）',
    permission='search:query', audit_code='action.budget.adjustment.context', timeout_s=8.0,
))

register(ActionDef(
    action_id='budget.adjustment.preview',
    title='预算调剂预览（只读，不改预算金额）',
    system='suizhou',
    http={'method': 'POST', 'path': '/api/powerCompany/budgetAdjustment/preview'},
    params_schema=_BUDGET_FORM_SCHEMA,
    risk='L0', need_confirm=False, idempotency='idempotency_key（只读可不传）',
    permission='search:query', audit_code='action.budget.adjustment.preview', timeout_s=8.0,
))

register(ActionDef(
    action_id='budget.adjustment.submit',
    title='提交预算调剂（写操作：整笔提交，原因必填、同县同年总额不变、当前不可撤销）',
    system='suizhou',
    http={'method': 'POST', 'path': '/api/powerCompany/budgetAdjustment/submit'},
    params_schema=_BUDGET_FORM_SCHEMA,
    risk='L1', need_confirm=True, idempotency='requestId（业务幂等键，同一 requestId 只提交一次）',
    permission='search:query', audit_code='action.budget.adjustment.submit', timeout_s=8.0,
))

register(ActionDef(
    action_id='budget.adjustment.get',
    title='预算调剂单详情（只读，对账用）',
    system='suizhou',
    http={'method': 'GET', 'path': '/api/powerCompany/budgetAdjustment/get'},
    params_schema={'type': 'object', 'properties': {
        'id': {'type': 'integer', 'required': True, 'description': '调剂记录 ID'},
    }},
    risk='L0', need_confirm=False, idempotency='idempotency_key（只读可不传）',
    permission='search:query', audit_code='action.budget.adjustment.get', timeout_s=8.0,
))

register(ActionDef(
    action_id='budget.adjustment.page',
    title='预算调剂历史分页（只读，按县公司+年度）',
    system='suizhou',
    http={'method': 'POST', 'path': '/api/powerCompany/budgetAdjustment/pageQuery'},
    params_schema={'type': 'object', 'properties': {
        'countyCompanyId': {'type': 'integer', 'required': True, 'min': 1},
        'year': {'type': 'string', 'required': True},
        'pageNum': {'type': 'integer', 'min': 1, 'max': 1000000},
        'pageSize': {'type': 'integer', 'min': 1, 'max': 100},
    }},
    risk='L0', need_confirm=False, idempotency='idempotency_key（只读可不传）',
    permission='search:query', audit_code='action.budget.adjustment.page', timeout_s=8.0,
))

# ── T16：L2 写操作：改工单状态（可回读核对，提交后不可撤销）──────────────
# 真实随州接口：PowerWorkOrderController /power/workOrder/updateStatus（@RequestParam 走 query）
register(ActionDef(
    action_id='workorder.update',
    title='修改工单状态（写操作，提交后不可撤销，可能需 1-2 分钟）',
    system='suizhou',
    http={'method': 'POST', 'path': '/api/power/workOrder/updateStatus', 'params_in': 'query'},
    params_schema={'type': 'object', 'properties': {
        'id': {'type': 'integer', 'required': True, 'min': 1, 'description': '工单 ID'},
        'workStatus': {'type': 'integer', 'required': True, 'enum': [3, 6, 7, 10],
                       'description': '目标状态：3=审核通过待施工 6=施工中 7=施工完成待验收 10=验收完成'},
    }},
    risk='L2', need_confirm=True, idempotency='idempotency_key（同键只写一次）',
    permission='search:query', audit_code='action.workOrder.update', timeout_s=180.0,
    extra={'note': '该操作可能需 1-2 分钟（随州工单预算校验逐条查询，修复前较慢）'},
))

register(ActionDef(
    action_id='workorder.get',
    title='工单详情（只读，超时回读对账用）',
    system='suizhou',
    http={'method': 'POST', 'path': '/api/power/workOrder/get', 'params_in': 'query'},
    params_schema={'type': 'object', 'properties': {
        'id': {'type': 'integer', 'required': True, 'min': 1},
    }},
    risk='L0', need_confirm=False, idempotency='idempotency_key（只读可不传）',
    permission='search:query', audit_code='action.workOrder.get', timeout_s=8.0,
))


# ── ACT-01：内置动作的工具登记元数据（种子/DB 加载/写监管用；代码侧默认值）──
_BUILTIN_META: dict[str, dict[str, Any]] = {
    'budget.dashboard.read': {
        'kind': 'read', 'function_code': 'office.module.data_query',
    },
    'cost.engineering.page': {
        'kind': 'read', 'function_code': 'office.module.data_query',
    },
    'budget.adjustment.context': {
        'kind': 'read', 'function_code': 'office.module.action',
    },
    'budget.adjustment.preview': {
        'kind': 'read', 'function_code': 'office.module.action',
    },
    'budget.adjustment.submit': {
        'kind': 'write', 'function_code': 'office.module.action',
        'read_tool_code': 'budget.adjustment.context',
        'read_params': {'countyCompanyId': 'countyCompanyId', 'year': 'year'},
        'object_type': 'budget_adjustment',
        'object_id_field': 'countyCompanyId,year',
        'second_confirm_rule': {'irreversible': True},
        'reversible': False,
    },
    'budget.adjustment.get': {
        'kind': 'read', 'function_code': 'office.module.action',
    },
    'budget.adjustment.page': {
        'kind': 'read', 'function_code': 'office.module.action',
    },
    'workorder.update': {
        'kind': 'write', 'function_code': 'office.module.action',
        'read_tool_code': 'workorder.get',
        'read_params': {'id': 'id'},
        'object_type': 'work_order',
        'object_id_field': 'id',
        'second_confirm_rule': {'irreversible': True},
        'reversible': False,
    },
    'workorder.get': {
        'kind': 'read', 'function_code': 'office.module.action',
    },
}

for _aid, _meta in _BUILTIN_META.items():
    _d = _REGISTRY.get(_aid)
    if _d is not None:
        _REGISTRY[_aid] = replace(_d, builtin=True, **_meta)
