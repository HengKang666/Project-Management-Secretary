# -*- coding: utf-8 -*-
"""规则 DSL 求值与取数（office.rules，DATA-02）。

- 条件 DSL：`{all:[...]}` / `{any:[...]}` / `{not:...}` 与叶子
  `{field,op,value}` 或 `{ref:'metric:CODE',op,value,query?}`；
  op ∈ = != <> > >= < <= in not_in between is_null。
- 规则只从 active `rules` 发布快照读取（未发布/未确认版本不参与判断）。
- 取数走 DATA-01 `semantic.query` / 只读连接器，并强制 `office.policy` 数据范围。
"""
from __future__ import annotations

import datetime as dt
import logging
import re
from decimal import Decimal

from sqlalchemy import select, text

from app.core.database import SessionLocal, chat_engine
from app.office import config as office_config
from app.office import policy as office_policy
from app.office import semantic as office_semantic
from app.office.connectors import db as db_connector
from app.office.connectors.base import ConnectorError

logger = logging.getLogger(__name__)

OPS = ('=', '!=', '<>', '>', '>=', '<', '<=', 'in', 'not_in', 'between', 'is_null')
_METRIC_REF_RE = re.compile(r'^metric:([A-Za-z0-9_.-]{1,64})$')
_IDENT_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
_TRIGGER_SCHEDULES = ('manual', 'hourly', 'daily', 'none', 'off')


class RuleValidationError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class RuleEvalError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def jsonable(value):
    if isinstance(value, Decimal):
        try:
            return int(value) if value == value.to_integral_value() else float(value)
        except Exception:                               # noqa: BLE001
            return str(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    return value


# ── DSL 校验 ────────────────────────────────────────────────────────────

def _norm_op(op) -> str:
    s = str(op or '=').strip().lower()
    return '=' if s == '==' else s


def validate_condition(cond) -> dict:
    if not isinstance(cond, dict):
        raise RuleValidationError('条件必须是对象')
    keys = set(cond.keys())
    for group in ('all', 'any'):
        if group in cond:
            items = cond.get(group)
            if not isinstance(items, list) or not items:
                raise RuleValidationError('%s 必须是非空数组' % group)
            return {group: [validate_condition(x) for x in items]}
    if 'not' in cond:
        return {'not': validate_condition(cond.get('not'))}
    field = cond.get('field')
    ref = cond.get('ref')
    if bool(field) == bool(ref):
        raise RuleValidationError('叶子条件必须有且只有 field 或 ref 之一')
    op = _norm_op(cond.get('op'))
    if op not in OPS:
        raise RuleValidationError('不支持的规则操作符：%s（支持 %s）' % (cond.get('op'), '/'.join(OPS)))
    leaf: dict = {'op': op}
    if field:
        name = str(field).strip()
        if not name:
            raise RuleValidationError('field 不能为空')
        leaf['field'] = name
    else:
        ref_s = str(ref).strip()
        m = _METRIC_REF_RE.match(ref_s)
        if not m:
            raise RuleValidationError('ref 只支持 metric:CODE（CODE 为指标编码）')
        leaf['ref'] = ref_s
        if 'query' in cond and cond.get('query') is not None:
            if not isinstance(cond.get('query'), dict):
                raise RuleValidationError('metric ref 的 query 必须是对象')
            leaf['query'] = cond.get('query')
    if op in ('in', 'not_in'):
        vals = cond.get('value')
        if not isinstance(vals, (list, tuple)):
            raise RuleValidationError('%s 的 value 必须是数组' % op)
        leaf['value'] = list(vals)
    elif op == 'between':
        vals = cond.get('value')
        if not isinstance(vals, (list, tuple)) or len(vals) != 2:
            raise RuleValidationError('between 的 value 必须是 [下限, 上限]')
        leaf['value'] = [vals[0], vals[1]]
    elif op == 'is_null':
        pass
    else:
        if 'value' not in cond:
            raise RuleValidationError('%s 缺少 value' % op)
        leaf['value'] = cond.get('value')
    return leaf


def first_metric_ref(condition) -> str:
    """条件里第一个 metric ref 的指标编码（无则空串）。"""
    if isinstance(condition, dict):
        ref = condition.get('ref')
        if ref:
            m = _METRIC_REF_RE.match(str(ref))
            return m.group(1) if m else ''
        for key in ('all', 'any'):
            for child in condition.get(key) or []:
                got = first_metric_ref(child)
                if got:
                    return got
        if 'not' in condition:
            return first_metric_ref(condition.get('not'))
    return ''


def validate_trigger(trigger) -> dict:
    if trigger is None:
        return {}
    if not isinstance(trigger, dict):
        raise RuleValidationError('trigger 必须是对象')
    out = dict(trigger)
    mode = out.get('mode')
    if mode is not None and str(mode) not in ('metric', 'dataset'):
        raise RuleValidationError('trigger.mode 只能是 metric/dataset')
    code = out.get('dataset_code')
    if code is not None and (not isinstance(code, str) or not code.strip()):
        raise RuleValidationError('trigger.dataset_code 必须是数据集编码')
    owners = out.get('owners')
    if owners is not None:
        if not isinstance(owners, list) or any(not str(x or '').strip() for x in owners):
            raise RuleValidationError('trigger.owners 必须是登录名数组')
    schedule = out.get('schedule')
    if schedule is not None and not isinstance(schedule, (str, int, float)):
        raise RuleValidationError('trigger.schedule 只能是字符串或分钟数')
    flds = out.get('fields')
    if flds is not None and (not isinstance(flds, list) or any(
            not isinstance(x, str) or not x.strip() for x in flds)):
        raise RuleValidationError('trigger.fields 必须是字段名数组')
    filters = out.get('filters')
    if filters is not None and not isinstance(filters, list):
        raise RuleValidationError('trigger.filters 必须是数组')
    return out


# ── 比较 ────────────────────────────────────────────────────────────────

def _to_decimal(v):
    if isinstance(v, bool):
        return None
    try:
        return Decimal(str(v))
    except Exception:                                   # noqa: BLE001
        return None


def _loose_eq(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    da, db_ = _to_decimal(a), _to_decimal(b)
    if da is not None and db_ is not None:
        return da == db_
    return a == b


def _ordered_cmp(op: str, a, b) -> bool:
    if a is None or b is None:
        return False
    da, db_ = _to_decimal(a), _to_decimal(b)
    if da is not None and db_ is not None:
        left, right = da, db_
    else:
        if type(a) is not type(b):
            a, b = str(a), str(b)
        left, right = a, b
    try:
        if op == '>':
            return left > right
        if op == '>=':
            return left >= right
        if op == '<':
            return left < right
        if op == '<=':
            return left <= right
    except TypeError:
        return False
    return False


def _metric_loader(actor, base_params=None):
    def load(metric_code: str, extra: dict | None = None):
        params = dict(base_params or {})
        if extra:
            params.update(extra)
        params['metric_code'] = metric_code
        try:
            res = office_semantic.query(actor, params)
        except office_semantic.SemanticError as exc:
            raise RuleEvalError(exc.status, exc.code, exc.message)
        if not isinstance(res, dict) or res.get('status') != 'ok':
            raise RuleEvalError(400, 'METRIC_NOT_CONFIGURED',
                                str((res or {}).get('message') or '未配置口径'))
        rows = res.get('rows') or []
        cols = res.get('columns') or []
        if not rows or not cols:
            return None
        return rows[0].get(cols[-1])
    return load


def _eval_leaf(leaf: dict, facts: dict, loader) -> dict:
    actual = None
    present = False
    if 'ref' in leaf:
        code = leaf['ref'].split(':', 1)[1]
        try:
            actual = loader(code, leaf.get('query') or {})
        except RuleEvalError:
            raise
        except Exception as exc:                        # noqa: BLE001
            raise RuleEvalError(400, 'METRIC_EVAL_FAILED', '指标取值失败：%s' % str(exc)[:200])
        present = True
        label = leaf['ref']
        kind = 'metric'
    else:
        name = leaf['field']
        label = name
        kind = 'field'
        if isinstance(facts, dict) and name in facts:
            actual = facts.get(name)
            present = True
    op = leaf['op']
    if op == 'is_null':
        passed = (not present) or actual is None
        expected = None
    elif not present:
        passed = False
        expected = leaf.get('value')
    elif op in ('=', '!='):
        eq = _loose_eq(actual, leaf.get('value'))
        passed = eq if op == '=' else not eq
        expected = leaf.get('value')
    elif op in ('>', '>=', '<', '<='):
        passed = _ordered_cmp(op, actual, leaf.get('value'))
        expected = leaf.get('value')
    elif op == 'in':
        passed = any(_loose_eq(actual, v) for v in leaf.get('value') or [])
        expected = leaf.get('value')
    elif op == 'not_in':
        passed = not any(_loose_eq(actual, v) for v in leaf.get('value') or [])
        expected = leaf.get('value')
    elif op == 'between':
        vals = leaf.get('value') or [None, None]
        passed = _ordered_cmp('>=', actual, vals[0]) and _ordered_cmp('<=', actual, vals[1])
        expected = leaf.get('value')
    else:
        passed = False
        expected = leaf.get('value')
    return {
        'label': label, 'kind': kind, 'field': leaf.get('field'),
        'ref': leaf.get('ref'), 'op': op, 'expected': jsonable(expected),
        'actual': jsonable(actual), 'passed': bool(passed), 'present': bool(present),
    }


def _eval_node(node: dict, facts: dict, loader) -> dict:
    if 'all' in node:
        children = [_eval_node(x, facts, loader) for x in node['all']]
        passed = all(c['passed'] for c in children)
        leaves = [lv for c in children for lv in c['leaves']]
        if passed:
            primary = children[0]['primary'] if children else None
        else:
            primary = next((c['primary'] for c in children if not c['passed']),
                           children[0]['primary'] if children else None)
        return {'passed': passed, 'leaves': leaves, 'primary': primary}
    if 'any' in node:
        children = [_eval_node(x, facts, loader) for x in node['any']]
        passed = any(c['passed'] for c in children)
        leaves = [lv for c in children for lv in c['leaves']]
        if passed:
            primary = next((c['primary'] for c in children if c['passed']),
                           children[0]['primary'] if children else None)
        else:
            primary = children[0]['primary'] if children else None
        return {'passed': passed, 'leaves': leaves, 'primary': primary}
    if 'not' in node:
        child = _eval_node(node['not'], facts, loader)
        return {'passed': not child['passed'], 'leaves': child['leaves'],
                'primary': child['primary']}
    leaf = _eval_leaf(node, facts, loader)
    return {'passed': leaf['passed'], 'leaves': [leaf], 'primary': leaf}


def _threshold_value(threshold, primary: dict):
    leaf_value = primary.get('expected')
    label = str(primary.get('label') or '')
    if isinstance(threshold, dict):
        if label in threshold:
            return threshold[label]
        if 'value' in threshold:
            return threshold.get('value')
        if len(threshold) == 1:
            return next(iter(threshold.values()))
        return leaf_value
    if threshold is None:
        return leaf_value
    return threshold


def _fmt(v) -> str:
    if v is None:
        return 'null'
    if isinstance(v, (int, float, Decimal)):
        v2 = jsonable(v)
        return str(v2)
    if isinstance(v, str):
        return v
    return str(jsonable(v))


def _render_message(template: str, values: dict) -> str:
    if not template:
        return ''
    try:
        return str(template).format(**values)
    except Exception:                                   # noqa: BLE001
        return str(template)


def _doc_name(actor, doc_id: int):
    try:
        from app.models.document import Document
        from app.services.permission import visible_document_filter

        with SessionLocal() as db:
            return db.execute(
                select(Document.filename).where(
                    Document.id == int(doc_id), visible_document_filter(actor))).scalar()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office rule basis doc lookup failed (%s): %s', doc_id, exc)
        return None


def resolve_basis(version: dict, actor) -> dict:
    doc_id = version.get('basis_doc_id')
    clause = str(version.get('basis_clause') or '')
    name = None
    if doc_id is not None:
        name = _doc_name(actor, int(doc_id))
    return {'doc_id': int(doc_id) if doc_id is not None else None,
            'clause': clause, 'doc_name': name}


# ── 规则加载与求值 ──────────────────────────────────────────────────────

def load_active_rules(kind: str, rule_code: str | None = None) -> list[dict]:
    snap = office_config.current('rules') or {}
    out = []
    for item in snap.get('rules') or []:
        d = item.get('def') or {}
        v = item.get('version') or {}
        if not d or not v:
            continue
        if str(d.get('kind') or '') != str(kind):
            continue
        if rule_code and str(d.get('code') or '') != str(rule_code):
            continue
        out.append(item)
    return out


def evaluate_rule(rule_item: dict, *, actor, facts: dict | None = None,
                  metric_params: dict | None = None, loader=None) -> dict:
    """求值单条规则；返回 hit/finding/evidence/error 等。不写库。"""
    def_row = rule_item.get('def') or {}
    version = rule_item.get('version') or {}
    code = str(def_row.get('code') or '')
    version_no = version.get('version_no')
    severity = str(version.get('severity') or 'warn')
    suggestion = str(version.get('suggestion') or '')
    basis = resolve_basis(version, actor)
    base = {
        'rule_code': code, 'rule_id': def_row.get('id'), 'rule_name': def_row.get('name') or '',
        'kind': def_row.get('kind'), 'rule_version': version_no,
        'version_id': version.get('id'), 'severity': severity,
        'basis': basis, 'suggestion': suggestion,
        'hit': False, 'actual': None, 'threshold': None, 'message': '',
        'evidence': [], 'error': None, 'finding': None,
    }
    try:
        norm = validate_condition(version.get('condition') or {})
    except RuleValidationError as exc:
        base['error'] = {'status': 400, 'code': 'BAD_RULE_CONDITION', 'message': exc.message}
        return base
    try:
        ev = _eval_node(norm, facts or {}, loader or _metric_loader(actor, metric_params))
    except RuleEvalError as exc:
        base['error'] = {'status': exc.status, 'code': exc.code, 'message': exc.message}
        return base
    primary = ev.get('primary') or {}
    actual = primary.get('actual')
    threshold = _threshold_value(version.get('threshold'), primary)
    label = str(primary.get('label') or '')
    values = {
        'rule_code': code, 'name': base['rule_name'], 'rule_version': version_no,
        'severity': severity, 'actual': _fmt(actual), 'threshold': _fmt(threshold),
        'field': str(primary.get('field') or ''), 'ref': str(primary.get('ref') or ''),
        'label': label, 'value': _fmt(primary.get('expected')), 'op': primary.get('op') or '',
    }
    template = str(version.get('message_template') or '').strip()
    if template:
        message = _render_message(template, values)
    else:
        message = '规则 %s 命中：%s %s %s（实际 %s，阈值 %s）' % (
            code, label, primary.get('op') or '', _fmt(primary.get('expected')),
            _fmt(actual), _fmt(threshold))
    hit = bool(ev.get('passed'))
    base.update({'hit': hit, 'actual': jsonable(actual), 'threshold': jsonable(threshold),
                 'message': message, 'evidence': ev.get('leaves') or []})
    if hit:
        base['finding'] = {
            'rule_code': code, 'rule_version': version_no, 'severity': severity,
            'actual': jsonable(actual), 'threshold': jsonable(threshold),
            'message': message, 'basis': basis, 'suggestion': suggestion,
        }
    return base


_OBJECT_TYPE_GROUPS = (
    {'work_order', 'workorder', 'wo', '工单'},
    {'budget_adjustment', 'budgetadjustment', 'budget', 'budget_result', '预算', '预算调剂'},
    {'declaration', '申报'},
    {'project', '项目'},
)


def _object_type_aliases(object_type: str | None) -> set:
    raw = str(object_type or '').strip().lower()
    if not raw:
        return set()
    out = {raw}
    for group in _OBJECT_TYPE_GROUPS:
        if raw in group:
            out |= group
    return out


def _scope_matches_object(scope, object_type: str | None) -> bool:
    """规则的 scope.object_type 为空 = 适用所有对象；否则按别名组匹配。"""
    if not isinstance(scope, dict):
        return True
    scoped = scope.get('object_type')
    if not scoped:
        scoped = scope.get('object_types')
    if not scoped:
        return True
    wanted = _object_type_aliases(object_type)
    if not wanted:
        return False
    values = scoped if isinstance(scoped, (list, tuple)) else [scoped]
    for v in values:
        if str(v or '').strip().lower() in wanted:
            return True
    return False


def evaluate_rules(kind: str, actor, facts: dict | None = None, *,
                   rule_code: str | None = None, metric_params: dict | None = None,
                   object_type: str | None = None) -> dict:
    """对当前 active 快照里某类规则全部求值（预审/写操作规则关用）。

    object_type 给了就按规则 scope.object_type 过滤（空 scope 适用所有对象，
    wo/work_order/工单 等按别名组匹配）；不给则保持原行为（预审全部求值）。
    """
    items = load_active_rules(kind, rule_code)
    if object_type:
        items = [it for it in items
                 if _scope_matches_object((it.get('def') or {}).get('scope'), object_type)]
    if not items:
        return {'status': 'not_configured', 'message': '未配置规则，不审',
                'findings': [], 'checked_rules': [], 'errors': [], 'pass': True,
                'rules': []}
    findings: list[dict] = []
    checked: list[dict] = []
    errors: list[dict] = []
    results = []
    for item in items:
        res = evaluate_rule(item, actor=actor, facts=facts or {}, metric_params=metric_params)
        results.append(res)
        checked.append({
            'rule_code': res['rule_code'], 'rule_version': res['rule_version'],
            'rule_id': res['rule_id'], 'version_id': res['version_id'],
            'name': res['rule_name'], 'severity': res['severity'],
            'hit': bool(res['hit']),
            'status': 'error' if res.get('error') else 'checked',
            'error': res.get('error'),
        })
        if res.get('error'):
            errors.append({'rule_code': res['rule_code'], 'rule_version': res['rule_version'],
                           'error': res['error']})
        if res.get('finding'):
            findings.append(res['finding'])
    return {'status': 'ok', 'findings': findings, 'checked_rules': checked,
            'errors': errors, 'pass': len(findings) == 0, 'rules': results}


def evaluate(kind: str, actor, facts: dict | None = None, *, object_type: str | None = None,
             metric_params: dict | None = None, rule_code: str | None = None) -> dict:
    """`evaluate_rules` 的显式入口（B11 写操作规则关/外部调用）：kind='prescreen'。"""
    return evaluate_rules(kind, actor, facts=facts, rule_code=rule_code,
                          metric_params=metric_params, object_type=object_type)


# ── 取数（受控只读）─────────────────────────────────────────────────────

def active_dataset_bundle(dataset_code: str):
    da = office_config.current('data_access')
    if da is not None:
        for d in da.get('datasets') or []:
            if str(d.get('code') or '') == str(dataset_code):
                return office_semantic._bundle_from_snapshot(da, int(d['id']))
        return None
    with chat_engine.connect() as conn:
        did = conn.execute(text(
            "SELECT id FROM office.ds_dataset WHERE code = :c AND status = 'active' "
            "AND enabled = 1"), {'c': str(dataset_code)}).scalar()
    if did is None:
        return None
    return office_semantic._live_dataset(int(did), active_only=True)


def fetch_dataset_rows(actor, dataset_code: str, *, fields=None, filters=None,
                       limit: int = 50, order_by=None, bundle=None) -> dict:
    """按 DATA-01 同口径的受控只读查询取行（服务端注入数据范围）。"""
    if bundle is None:
        bundle = active_dataset_bundle(dataset_code)
    if not bundle:
        raise RuleEvalError(400, 'CONFIG_MISSING_FIELD',
                            '数据集未登记或未发布：%s' % dataset_code)
    ds = bundle['dataset']
    all_fields = bundle['fields'] or []
    source = bundle.get('source')
    if not source:
        raise RuleEvalError(400, 'CONFIG_MISSING_FIELD', '数据集来源不存在或未发布')
    if str(source.get('kind') or '') != 'db' or str(ds.get('kind') or '') not in (
            'db_table', 'db_view'):
        raise RuleEvalError(400, 'CONTROLLED_QUERY_REJECTED',
                            '规则取数目前只支持 db_table/db_view 数据集')
    by_name = {str(f.get('source_name')): f for f in all_fields}
    names = []
    if fields:
        for name in fields:
            name = str(name or '').strip()
            meta = by_name.get(name)
            if not meta or not _IDENT_RE.match(name):
                raise RuleEvalError(400, 'CONFIG_MISSING_FIELD',
                                    '字段不在数据集白名单：%s' % name)
            if meta.get('sensitive_level') == 'secret':
                raise RuleEvalError(400, 'CONTROLLED_QUERY_REJECTED',
                                    'secret 字段不能用于规则取数：%s' % name)
            if name not in names:
                names.append(name)
    else:
        for f in all_fields:
            name = str(f.get('source_name') or '')
            if (name and _IDENT_RE.match(name)
                    and f.get('sensitive_level') != 'secret'):
                names.append(name)
    if not names:
        raise RuleEvalError(400, 'CONTROLLED_QUERY_REJECTED', '数据集没有可取的字段')

    decision = office_policy.resolve_data_scope(actor, dataset_code=str(ds.get('code')))
    if not decision.allowed:
        raise RuleEvalError(403, 'DATA_SCOPE_FORBIDDEN',
                            decision.message or '当前账号无权访问该数据集')
    spec = decision.row_filter_spec()
    mode = spec.get('mode')
    frags: list[str] = []
    params: list = []
    if mode == 'all':
        pass
    elif mode == 'org_ids':
        col = office_semantic._org_field({}, ds, by_name)
        if not col:
            raise RuleEvalError(400, 'CONFIG_MISSING_FIELD',
                                '数据集未配置供电所字段（scope 需要 org_ids）')
        frags.append('%s IN (%s)' % (col, ', '.join(['%s'] * len(spec['org_ids']))))
        params.extend(spec['org_ids'])
    elif mode == 'unit_ids':
        col = office_semantic._unit_field(ds, by_name)
        if not col:
            raise RuleEvalError(400, 'CONFIG_MISSING_FIELD',
                                '数据集未配置县公司字段（scope 需要 unit_ids）')
        frags.append('%s IN (%s)' % (col, ', '.join(['%s'] * len(spec['unit_ids']))))
        params.extend(spec['unit_ids'])
    elif mode == 'custom':
        for cond in spec.get('conditions') or []:
            frags.append(office_semantic._condition_sql(cond, by_name, params))
    else:
        raise RuleEvalError(403, 'DATA_SCOPE_FORBIDDEN', '当前账号的数据范围为空')
    for cond in office_semantic._default_filters(ds):
        frags.append(office_semantic._condition_sql(cond, by_name, params))
    for cond in filters or []:
        if not isinstance(cond, dict) or not cond.get('field'):
            raise RuleEvalError(400, 'CONTROLLED_QUERY_REJECTED', 'filters 每项需要 {field, op, value}')
        frags.append(office_semantic._condition_sql(cond, by_name, params))

    try:
        limit = max(1, min(int(limit or 50), 5000))
    except (TypeError, ValueError):
        limit = 50
    order_terms: list[str] = []
    for item in order_by or []:
        direction = 'ASC'
        name = item
        if isinstance(item, dict):
            name = item.get('field')
            direction = 'DESC' if str(item.get('dir') or 'asc').lower() == 'desc' else 'ASC'
        name = str(name or '').strip()
        if name not in names or not _IDENT_RE.match(name):
            raise RuleEvalError(400, 'CONTROLLED_QUERY_REJECTED',
                                'order_by 字段不在本次查询字段白名单：%s' % name)
        order_terms.append('%s %s' % (name, direction))
    table = db_connector.table_ref(ds)
    sql = 'SELECT %s FROM %s' % (', '.join(names), table)
    if frags:
        sql += ' WHERE ' + ' AND '.join('(%s)' % f for f in frags)
    if order_terms:
        sql += ' ORDER BY ' + ', '.join(order_terms)
    sql += ' LIMIT %s'
    exec_params = params + [limit]
    timeout_ms = office_semantic._timeout_ms()
    try:
        out = db_connector.execute_readonly(source, sql, exec_params, timeout_ms=timeout_ms,
                                            max_rows=limit, guard=True)
    except ConnectorError as exc:
        if exc.code == 'QUERY_TIMEOUT':
            raise RuleEvalError(408, 'QUERY_TIMEOUT', exc.message)
        if exc.code == 'DATASOURCE_UNAVAILABLE':
            raise RuleEvalError(503, 'DATASOURCE_UNAVAILABLE', exc.message)
        raise RuleEvalError(400, 'CONTROLLED_QUERY_REJECTED', exc.message)
    return {'rows': out.get('rows') or [], 'columns': out.get('columns') or [],
            'fields': by_name, 'dataset': ds, 'scope': {'mode': mode},
            'masks': dict(spec.get('field_masks') or {}), 'mask_fields': all_fields}


def load_object_facts(actor, object_type: str, object_id) -> dict:
    """按登记数据集取预审对象（payload 缺省时）：object_type 映射到数据集，按 id 取一行。"""
    ot = str(object_type or '').strip()
    if not ot:
        raise RuleEvalError(400, 'BAD_REQUEST', '缺少 object_type')
    dataset_code = ''
    id_field = ''
    da = office_config.current('data_access')
    if da is not None:
        datasets = list(da.get('datasets') or [])
        fields_by_ds: dict[int, list] = {}
        for f in da.get('fields') or []:
            fields_by_ds.setdefault(int(f.get('dataset_id') or 0), []).append(f)
        chosen = None
        for d in datasets:
            if str(d.get('code') or '') == ot:
                chosen = d
                break
        if chosen is None:
            for d in datasets:
                scope = d.get('default_scope') if isinstance(d.get('default_scope'), dict) else {}
                payload_schema = d.get('payload_schema') if isinstance(d.get('payload_schema'), dict) else {}
                if scope.get('object_type') == ot or payload_schema.get('object_type') == ot:
                    chosen = d
                    break
        if chosen is None:
            for d in datasets:
                if any(str(f.get('mapped_object_type') or '') == ot
                       for f in fields_by_ds.get(int(d.get('id') or 0), [])):
                    chosen = d
                    break
        if chosen is None:
            raise RuleEvalError(400, 'OBJECT_NOT_RESOLVABLE',
                                '未登记对象类型 %s 的数据集来源，请传 payload' % ot)
        dataset_code = str(chosen.get('code') or '')
        flds = fields_by_ds.get(int(chosen.get('id') or 0), [])
    else:
        with chat_engine.connect() as conn:
            row = conn.execute(text(
                "SELECT d.code, f.source_name, f.pk, f.mapped_object_type, "
                "f.mapped_object_field FROM office.ds_dataset d "
                "LEFT JOIN office.ds_field f ON f.dataset_id = d.id "
                "WHERE d.status = 'active' AND d.enabled = 1 "
                "AND (d.code = :ot OR f.mapped_object_type = :ot) "
                "ORDER BY (d.code = :ot) DESC, f.pk DESC, f.sort_no LIMIT 20"),
                {'ot': ot}).mappings().all()
        if not row:
            raise RuleEvalError(400, 'OBJECT_NOT_RESOLVABLE',
                                '未登记对象类型 %s 的数据集来源，请传 payload' % ot)
        dataset_code = str(row[0]['code'])
        flds = [dict(r) for r in row if r.get('source_name')]
    for f in flds:
        name = str(f.get('source_name') or '')
        if not _IDENT_RE.match(name):
            continue
        if f.get('mapped_object_type') == ot and str(f.get('mapped_object_field') or '') in ('id', ''):
            id_field = name
            break
        if f.get('pk') and not id_field:
            id_field = name
        elif name in ('id', ot + '_id') and not id_field:
            id_field = name
    if not id_field:
        raise RuleEvalError(400, 'OBJECT_NOT_RESOLVABLE',
                            '对象类型 %s 的数据集没有可用的主键字段' % ot)
    info = fetch_dataset_rows(actor, dataset_code, fields=None,
                              filters=[{'field': id_field, 'op': '=', 'value': object_id}],
                              limit=1)
    rows = info.get('rows') or []
    if not rows:
        raise RuleEvalError(404, 'PRESCREEN_OBJECT_NOT_FOUND',
                            '预审对象不存在或不在当前账号数据范围内')
    return rows[0]
