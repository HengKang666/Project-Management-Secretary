# -*- coding: utf-8 -*-
"""标准业务系统接入包（AP-01/二轮）。

- 解析/校验：`parse_package`；`create_package` / `update_package` 存版本与加密凭证。
- 扫描：`scan_package`：连通测试、只读库结构、字段/对象映射/指标/规则/事项/验收问题草案。
- 导入：`import_package`：确认接入后创建/更新数据源/数据集/字段/对象映射/指标/规则/验收问题。
- 事项（cases）解析后调用 CASE-01 `office.cases.upsert_def` 落 case_def 并挂系统；服务不可用时明列 deferred_cases。
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import logging
import re
from urllib.parse import quote

import yaml
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import bizsys
from app.office import config as office_config
from app.office import connectors
from app.office import semantic as office_semantic
from app.office.connectors import db as db_connector
from app.office.connectors.base import ConnectorError, redact_text

logger = logging.getLogger(__name__)

_SYS_CODE_RE = re.compile(r'^[a-z][a-z0-9_-]{1,63}$')
_KEY_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}$')
_CONN_KEY_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_.-]{0,31}$')
_REF_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,119}$')
_FIELD_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
_TABLE_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
_METRIC_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$')
_SECRET_KEYS = {'password', 'passwd', 'pwd', 'secret', 'client_secret', 'api_key',
                'apikey', 'access_token', 'refresh_token', 'token', 'private_key',
                'authorization'}
_CONN_TYPES = {'http': 'api', 'api': 'api', 'mysql': 'mysql',
               'postgres': 'postgres', 'postgresql': 'postgres'}


class PackageError(Exception):
    def __init__(self, status: int, code: str, message: str, errors=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.errors = errors or []


# ── 基础工具 ────────────────────────────────────────────────────────────

def _jsonb(value) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


def _jsonable(value):
    if isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _audit(action: str, actor, *, resource_type: str, resource_id: int | None,
           resource_name: str, detail: dict) -> None:
    try:
        from app.core.database import SessionLocal
        from app.services import audit as audit_svc

        db = SessionLocal()
        try:
            audit_svc.log_action(db, actor=actor, action=action, resource_type=resource_type,
                                 resource_id=resource_id,
                                 resource_name=(resource_name or '')[:250],
                                 detail=_jsonable(detail), result='success', commit=True)
        finally:
            db.close()
    except Exception as exc:                            # noqa: BLE001 - 审计失败不影响主流程
        logger.warning('access package audit failed (%s): %s', action, exc)


def _stable_code(value: str, max_len: int = 64) -> str:
    base = re.sub(r'[^a-z0-9_]', '_', str(value or '').lower()).strip('_') or 'x'
    if not re.match(r'^[a-z_]', base):
        base = 'x_' + base
    if len(base) <= max_len:
        return base
    digest = hashlib.sha1(base.encode('utf-8')).hexdigest()[:8]
    return base[:max_len - 9] + '_' + digest


def _credential_key(system_code: str, ref: str) -> str:
    raw = 'PKG_%s_%s' % (re.sub(r'[^A-Za-z0-9_]', '_', str(system_code or 'sys')), str(ref))
    if len(raw) > 120:
        raw = raw[:111] + '_' + hashlib.sha1(raw.encode('utf-8')).hexdigest()[:8]
    return raw


def _metric_target_code(system_code: str, code: str) -> str:
    base = '%s.%s' % (system_code, code)
    if len(base) <= 64:
        return base
    digest = hashlib.sha1(base.encode('utf-8')).hexdigest()[:8]
    return base[:55] + '.' + digest


def _rule_target_code(system_code: str, code: str) -> str:
    return _metric_target_code(system_code, code)


def _dataset_code_for(system_code: str, table_name: str) -> str:
    return _stable_code('%s__%s' % (system_code, table_name))


def _source_code_for(system_code: str, conn_key: str) -> str:
    return _stable_code('%s__%s' % (system_code, conn_key))


def _find_plain_secrets(conn: dict) -> list[str]:
    out = []
    for key in _SECRET_KEYS:
        if key in conn and conn.get(key) not in (None, '', {}, []):
            out.append('connections[%s].%s' % (conn.get('key') or '?', key))
    auth = conn.get('auth')
    if isinstance(auth, dict):
        for key in _SECRET_KEYS:
            if key in auth and auth.get(key) not in (None, '', {}, []):
                out.append('connections[%s].auth.%s' % (conn.get('key') or '?', key))
    return out


# ── 解析与校验 ──────────────────────────────────────────────────────────

def _normalize_connection(idx: int, c, errors: list[str]):
    if not isinstance(c, dict):
        errors.append('connections[%d] 必须是对象' % idx)
        return None
    key = str(c.get('key') or '').strip()
    if not key or not _CONN_KEY_RE.match(key):
        errors.append('connections[%d].key 不合法（字母开头，字母数字_.-，≤32）' % idx)
    raw_type = str(c.get('type') or '').strip().lower()
    ctype = _CONN_TYPES.get(raw_type, '')
    if not ctype:
        errors.append('connections[%s].type 只支持 http/mysql/postgres' % (key or idx))
    ref = str(c.get('credential_ref') or '').strip()
    if ref and not _REF_RE.match(ref):
        errors.append('connections[%s].credential_ref 只能是字母数字下划线（环境变量/密钥引用名）'
                      % (key or idx))
    for bad in _find_plain_secrets(c):
        errors.append('%s 不能填写明文凭证；请用 credential_ref 并在上传/编辑页单独提交凭证值' % bad)
    out = {'key': key, 'type': ctype, 'credential_ref': ref}
    if ctype == 'api':
        base = str(c.get('base_url') or '').strip().rstrip('/')
        if not re.match(r'^https?://[^\s/]+', base):
            errors.append('connections[%s].base_url 必须是 http(s) 地址' % (key or idx))
        auth = c.get('auth') if isinstance(c.get('auth'), dict) else {}
        mode = str(auth.get('mode') or c.get('auth_mode')
                   or ('bearer' if ref else 'none')).lower()
        if mode not in ('none', 'bearer', 'header', 'user_sso'):
            errors.append('connections[%s].auth.mode 只支持 none/bearer/header/user_sso'
                          % (key or idx))
        if mode in ('bearer', 'header') and not ref:
            errors.append('connections[%s] auth.mode=%s 需要 credential_ref' % (key or idx, mode))
        out.update({'base_url': base,
                    'auth': {'mode': mode, 'provider': str(auth.get('provider') or ''),
                             'header': str(auth.get('header') or ''),
                             'scheme': str(auth.get('scheme') or '')},
                    'test_path': str(c.get('test_path') or c.get('health_path') or ''),
                    'openapi_path': str(c.get('openapi_path') or ''),
                    'timeout_s': float(c.get('timeout_s') or 10) if isinstance(
                        c.get('timeout_s') or 10, (int, float)) else 10})
    elif ctype in ('mysql', 'postgres'):
        if not str(c.get('host') or '').strip():
            errors.append('connections[%s].host 不能为空' % (key or idx))
        if not ref:
            errors.append('connections[%s] 数据库连接必须提供 credential_ref' % (key or idx))
        if c.get('readonly') is False:
            errors.append('connections[%s] 数据库连接必须 readonly: true（只读接入）'
                          % (key or idx))
        db = str(c.get('database') or '').strip()
        schema = str(c.get('schema') or '').strip()
        if not db and not schema:
            errors.append('connections[%s] 需要 database 或 schema' % (key or idx))
        try:
            port = int(c.get('port') or (3306 if ctype == 'mysql' else 5432))
        except (TypeError, ValueError):
            errors.append('connections[%s].port 必须是整数' % (key or idx))
            port = 3306 if ctype == 'mysql' else 5432
        out.update({'host': str(c.get('host') or '').strip(), 'port': port,
                    'database': db, 'schema': schema, 'readonly': True})
    return out


def _normalize_api(idx: int, a, conns: list[dict], errors: list[str]):
    if not isinstance(a, dict):
        errors.append('apis[%d] 必须是对象' % idx)
        return None
    key = str(a.get('key') or '').strip()
    if not key or not _KEY_RE.match(key):
        errors.append('apis[%d].key 不合法（字母数字开头，可含 ._-，≤96）' % idx)
    method = str(a.get('method') or 'GET').strip().upper()
    if method not in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE'):
        errors.append('apis[%s].method 不支持：%s' % (key or idx, method))
    path = str(a.get('path') or '').strip()
    if not path.startswith('/') or path.startswith('//') or '..' in path \
            or '://' in path or '\\' in path:
        errors.append('apis[%s].path 必须是以 / 开头的相对路径（不含 .. 与协议）' % (key or idx))
    mode = str(a.get('mode') or 'read').strip().lower()
    if mode not in ('read', 'write'):
        errors.append('apis[%s].mode 只能是 read/write' % (key or idx))
    connection = str(a.get('connection') or '').strip()
    api_conns = [c['key'] for c in conns if c.get('type') == 'api']
    if not connection:
        connection = api_conns[0] if api_conns else ''
    if not connection:
        errors.append('apis[%s] 需要 api 连接' % (key or idx))
    elif connection not in {c['key'] for c in conns}:
        errors.append('apis[%s].connection 不存在：%s' % (key or idx, connection))
    risk = str(a.get('risk') or ('L2' if mode == 'write' else 'L0')).strip().upper()
    if risk not in ('L0', 'L1', 'L2', 'L3'):
        errors.append('apis[%s].risk 只能是 L0/L1/L2/L3' % (key or idx))
    confirm = a.get('confirm')
    if confirm is None:
        confirm = mode == 'write'
    out = {
        'key': key, 'name': str(a.get('name') or key), 'method': method, 'path': path,
        'mode': mode, 'connection': connection, 'risk': risk, 'confirm': bool(confirm),
        'object': str(a.get('object') or ''), 'permission': str(a.get('permission') or ''),
        'input': a.get('input') if isinstance(a.get('input'), dict) else {},
        'output': a.get('output') if isinstance(a.get('output'), dict) else {},
        'timeout': float(a.get('timeout') or 10) if isinstance(
            a.get('timeout') or 10, (int, float)) else 10,
        'description': str(a.get('description') or ''),
    }
    return out


def _normalize_table(idx: int, t, conns: list[dict], errors: list[str]):
    if not isinstance(t, dict):
        errors.append('tables[%d] 必须是对象' % idx)
        return None
    name = str(t.get('name') or '').strip()
    if not name or not _TABLE_RE.match(name):
        errors.append('tables[%d].name 必须是合法表名（字母数字下划线）' % idx)
    connection = str(t.get('connection') or '').strip()
    db_conns = [c['key'] for c in conns if c.get('type') in ('mysql', 'postgres')]
    if not connection:
        connection = db_conns[0] if db_conns else ''
    if not connection:
        errors.append('tables[%s] 需要 db 连接' % (name or idx))
    elif connection not in {c['key'] for c in conns}:
        errors.append('tables[%s].connection 不存在：%s' % (name or idx, connection))
    elif connection not in db_conns:
        errors.append('tables[%s].connection 不是数据库连接：%s' % (name or idx, connection))
    org_fields = t.get('org_fields') if isinstance(t.get('org_fields'), dict) else {}
    ds_code = str(t.get('dataset_code') or '').strip()
    if ds_code and not re.match(r'^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$', ds_code):
        errors.append('tables[%s].dataset_code 不合法' % (name or idx))
    return {
        'name': name, 'connection': connection, 'schema': str(t.get('schema') or ''),
        'object': str(t.get('object') or ''),
        'time_field': str(t.get('time_field') or ''),
        'org_fields': {str(k): str(v) for k, v in org_fields.items() if v},
        'description': str(t.get('description') or t.get('name') or name),
        'dataset_code': ds_code,
    }


def _normalize_metric(idx: int, m, tables: list[dict], errors: list[str]):
    if not isinstance(m, dict):
        errors.append('metrics[%d] 必须是对象' % idx)
        return None
    code = str(m.get('code') or '').strip()
    name = str(m.get('name') or '').strip()
    if not code or not _METRIC_RE.match(code):
        errors.append('metrics[%d].code 不合法（字母数字开头，可含 ._-，≤64）' % idx)
    if not name:
        errors.append('metrics[%s].name 不能为空' % (code or idx))
    table = str(m.get('table') or '').strip()
    table_names = {t['name'] for t in tables} | {t.get('dataset_code') for t in tables if
                                                 t.get('dataset_code')}
    if not table:
        errors.append('metrics[%s].table 不能为空' % (code or idx))
    elif table_names and table not in table_names:
        errors.append('metrics[%s].table 未在 tables 登记：%s' % (code or idx, table))

    def _list(v):
        if v is None:
            return []
        if isinstance(v, str):
            return [x.strip() for x in re.split(r'[,，、]', v) if x.strip()]
        return list(v) if isinstance(v, (list, tuple)) else []

    dims = _list(m.get('dimensions'))
    syns = _list(m.get('synonyms'))
    filters = m.get('filters') if isinstance(m.get('filters'), list) else []
    return {
        'code': code, 'name': name, 'formula': str(m.get('formula') or '').strip(),
        'table': table, 'dimensions': dims, 'time_field': str(m.get('time_field') or ''),
        'unit': str(m.get('unit') or ''), 'synonyms': syns,
        'owner': str(m.get('owner') or m.get('owner_login') or ''),
        'definition': str(m.get('definition') or ''), 'filters': filters,
        'description': str(m.get('description') or ''),
    }


def _normalize_case(idx: int, c, api_keys: set[str], errors: list[str]):
    """事项定义整理成 CASE-01 `case_def` 的形状（兼容 AP-01 早期简化写法）。

    - 正式形状（CASE-01）：trigger/slots(list)/identity/knowledge/read(dict)/validate/write(dict)/
      confirm/follow_up；read/write 的 action_id 为平台动作/工具 id（不是业务接口 path）。
    - 兼容形状：examples/slots(dict)/read(list|string)/write(string)，自动转换后交给
      `cases.validate_def` 校验并 `cases.upsert_def` 落表。
    """
    if not isinstance(c, dict):
        errors.append('cases[%d] 必须是对象' % idx)
        return None
    code = str(c.get('code') or '').strip()
    if not code or not _KEY_RE.match(code):
        errors.append('cases[%d].code 不合法' % idx)
    raw_slots = c.get('slots')
    slots = []
    if isinstance(raw_slots, list):
        slots = raw_slots
    elif isinstance(raw_slots, dict):
        for k, v in raw_slots.items():
            item = dict(v) if isinstance(v, dict) else {'ask': str(v)}
            item['key'] = item.get('key') or str(k)
            item.setdefault('label', str(k))
            item.setdefault('type', 'string')
            item.setdefault('required', False)
            if item.get('enum') and not item.get('synonyms'):
                item['synonyms'] = {str(e): e for e in item.get('enum') or []}
            slots.append(item)
    read = c.get('read')
    if isinstance(read, dict):
        read_spec = read
    elif isinstance(read, list):
        read_spec = {'action_id': str(read[0]) if read else '', 'params': {}}
    elif isinstance(read, str):
        read_spec = {'action_id': read, 'params': {}}
    else:
        read_spec = {}
    write = c.get('write')
    if isinstance(write, dict):
        write_spec = write
    elif isinstance(write, str):
        write_spec = {'action_id': write, 'params': {}}
    else:
        write_spec = {}
    trigger = c.get('trigger') if isinstance(c.get('trigger'), dict) else None
    if trigger is None:
        examples = c.get('examples') if isinstance(c.get('examples'), list) else []
        trigger = {'examples': [str(x) for x in examples if str(x or '').strip()]}
    identity = c.get('identity') if isinstance(c.get('identity'), dict) else {
        'tell': True, 'function': 'office.module.action'}
    return {
        'code': code, 'name': str(c.get('name') or code),
        'description': str(c.get('description') or ''),
        'system': str(c.get('system') or ''),
        'enabled': bool(c.get('enabled', True)),
        'trigger': trigger,
        'slots': slots,
        'identity': identity,
        'knowledge': c.get('knowledge') if isinstance(c.get('knowledge'), list) else [],
        'read': read_spec,
        'validate': c.get('validate') if isinstance(c.get('validate'), list) else [],
        'write': write_spec,
        'confirm': c.get('confirm') if isinstance(c.get('confirm'), dict) else {},
        'follow_up': c.get('follow_up') if isinstance(c.get('follow_up'), dict) else {},
    }


def _normalize_rule(idx: int, r, errors: list[str]):
    if not isinstance(r, dict):
        errors.append('rules[%d] 必须是对象' % idx)
        return None
    code = str(r.get('code') or '').strip()
    if not code or not _KEY_RE.match(code):
        errors.append('rules[%d].code 不合法' % idx)
    kind = str(r.get('kind') or 'prescreen').strip().lower()
    if kind not in ('prescreen', 'alert', 'quality'):
        errors.append('rules[%s].kind 只能是 prescreen/alert/quality' % (code or idx))
    condition = r.get('condition') if isinstance(r.get('condition'), dict) else {}
    try:
        from app.office import rules as office_rules

        condition = office_rules.validate_condition(condition)
        trigger = office_rules.validate_trigger(r.get('trigger') or {})
    except Exception as exc:                            # noqa: BLE001
        errors.append('rules[%s] 条件/触发不合法：%s' % (code or idx, getattr(exc, 'message', exc)))
        trigger = {}
    severity = str(r.get('severity') or 'warn').strip().lower()
    if severity not in ('info', 'warn', 'critical'):
        errors.append('rules[%s].severity 只能是 info/warn/critical' % (code or idx))
    return {
        'code': code, 'name': str(r.get('name') or code), 'kind': kind,
        'condition': condition,
        'threshold': r.get('threshold') if isinstance(r.get('threshold'), (dict, int, float)) else {},
        'severity': severity,
        'message': str(r.get('message') or r.get('message_template') or ''),
        'suggestion': str(r.get('suggestion') or ''),
        'basis_clause': str(r.get('basis_clause') or ''),
        'trigger': trigger, 'owner': str(r.get('owner') or r.get('owner_login') or ''),
        'description': str(r.get('description') or ''),
    }


def _normalize_permissions(raw, tables: list[dict], errors: list[str]):
    if raw is None:
        return {'functions': [], 'data_policies': []}
    if not isinstance(raw, dict):
        errors.append('permissions 必须是对象')
        return {'functions': [], 'data_policies': []}
    funcs = raw.get('functions') if isinstance(raw.get('functions'), list) else []
    out_funcs = []
    for i, f in enumerate(funcs):
        if not isinstance(f, dict):
            errors.append('permissions.functions[%d] 必须是对象' % i)
            continue
        role = str(f.get('role') or f.get('role_code') or '').strip()
        fn = str(f.get('function') or f.get('function_code') or '').strip()
        if not role or not fn:
            errors.append('permissions.functions[%d] 需要 role 与 function' % i)
            continue
        out_funcs.append({'role_code': role, 'function_code': fn,
                          'allowed': bool(f.get('allowed', True))})
    pols = raw.get('data_policies') if isinstance(raw.get('data_policies'), list) else []
    table_names = {t['name'] for t in tables} | {t.get('dataset_code') for t in tables if
                                                 t.get('dataset_code')}
    scopes = ('all', 'self', 'dept', 'dept_tree', 'org', 'org_tree', 'unit', 'custom')
    out_pols = []
    for i, p in enumerate(pols):
        if not isinstance(p, dict):
            errors.append('permissions.data_policies[%d] 必须是对象' % i)
            continue
        st = str(p.get('subject_type') or 'all').strip()
        sv = str(p.get('subject_value') or '').strip()
        if st not in ('all', 'role', 'user', 'org'):
            errors.append('permissions.data_policies[%d].subject_type 只能是 all/role/user/org' % i)
        kind = str(p.get('scope_kind') or 'all').strip()
        if kind not in scopes:
            errors.append('permissions.data_policies[%d].scope_kind 不支持：%s' % (i, kind))
        table = str(p.get('table') or p.get('dataset') or p.get('dataset_code') or '').strip()
        if table and table_names and table not in table_names:
            errors.append('permissions.data_policies[%d] 引用了未登记的表/数据集：%s' % (i, table))
        out_pols.append({
            'subject_type': st, 'subject_value': sv, 'table': table,
            'metric_code': str(p.get('metric_code') or ''), 'scope_kind': kind,
            'scope_expr': p.get('scope_expr') if isinstance(p.get('scope_expr'), list) else [],
            'field_masks': p.get('field_masks') if isinstance(p.get('field_masks'), dict) else {},
            'row_limit': int(p.get('row_limit') or 2000),
            'enabled': bool(p.get('enabled', True)),
        })
    return {'functions': out_funcs, 'data_policies': out_pols}


def _normalize_acceptance(idx: int, q, tables: list[dict], metrics: list[dict],
                          rules: list[dict], errors: list[str]):
    if not isinstance(q, dict):
        errors.append('acceptance_questions[%d] 必须是对象' % idx)
        return None
    scope = str(q.get('scope') or q.get('scope_type') or '').strip().lower()
    ref = str(q.get('ref') or q.get('scope_code') or q.get('metric') or '').strip()
    if not scope and q.get('metric'):
        scope = 'metric'
    if scope not in ('dataset', 'metric', 'rule', 'tool'):
        errors.append('acceptance_questions[%d].scope 只能是 dataset/metric/rule/tool' % idx)
    if not ref:
        errors.append('acceptance_questions[%d] 缺少 ref（指标/表/规则编码）' % idx)
    question = str(q.get('question') or '').strip()
    if not question:
        errors.append('acceptance_questions[%d].question 不能为空' % idx)
    table_names = {t['name'] for t in tables} | {t.get('dataset_code') for t in tables if
                                                 t.get('dataset_code')}
    metric_codes = {m['code'] for m in metrics}
    rule_codes = {r['code'] for r in rules}
    target = ref
    if scope == 'metric' and ref and metric_codes and ref not in metric_codes:
        errors.append('acceptance_questions[%d] 引用了未登记指标：%s' % (idx, ref))
    if scope == 'dataset' and ref and table_names and ref not in table_names:
        errors.append('acceptance_questions[%d] 引用了未登记表/数据集：%s' % (idx, ref))
    if scope == 'rule' and ref and rule_codes and ref not in rule_codes:
        errors.append('acceptance_questions[%d] 引用了未登记规则：%s' % (idx, ref))
    expected = q.get('expected') if isinstance(q.get('expected'), dict) else {}
    pending = not bool(expected.get('expect') or expected.get('query'))
    return {
        'scope_type': scope, 'ref': ref, 'target_code': target, 'question': question,
        'expected': expected, 'pending': pending,
        'pending_note': ('待管理员填写期望值（接入包未提供 expected）' if pending else ''),
        'owner': str(q.get('owner') or ''),
    }


def normalize_package(raw) -> tuple[dict, list[str]]:
    errors: list[str] = []
    if not isinstance(raw, dict):
        raise PackageError(400, 'BAD_PACKAGE', '接入包必须是对象')
    if str(raw.get('package_version')) not in ('1', '1.0'):
        errors.append('package_version 必须为 1')
    for key in ('credentials', 'secrets', 'secret_values'):
        if raw.get(key):
            errors.append('不要在接入包中填写凭证值（%s）；请用 credential_ref 并在上传页 credentials 提交'
                          % key)
    system = raw.get('system') if isinstance(raw.get('system'), dict) else {}
    sys_code = str(system.get('code') or '').strip()
    if not _SYS_CODE_RE.match(sys_code):
        errors.append('system.code 必须是小写字母开头的 2~64 位编码（小写字母/数字/_/-）')
    if not str(system.get('name') or '').strip():
        errors.append('system.name 不能为空')
    sys_norm = {'code': sys_code, 'name': str(system.get('name') or ''),
                'owner': str(system.get('owner') or system.get('owner_login') or ''),
                'description': str(system.get('description') or ''),
                'env': str(system.get('env') or '')}

    raw_conns = raw.get('connections')
    if raw_conns is None:
        raw_conns = []
    if not isinstance(raw_conns, list):
        errors.append('connections 必须是数组')
        raw_conns = []
    conns = []
    seen_conn = set()
    for i, c in enumerate(raw_conns):
        item = _normalize_connection(i, c, errors)
        if not item:
            continue
        if item['key'] in seen_conn:
            errors.append('connections key 重复：%s' % item['key'])
        seen_conn.add(item['key'])
        conns.append(item)

    apis = []
    seen_api = set()
    for i, a in enumerate(raw.get('apis') if isinstance(raw.get('apis'), list) else []):
        item = _normalize_api(i, a, conns, errors)
        if not item:
            continue
        if item['key'] in seen_api:
            errors.append('apis key 重复：%s' % item['key'])
        seen_api.add(item['key'])
        apis.append(item)

    tables = []
    seen_table = set()
    for i, t in enumerate(raw.get('tables') if isinstance(raw.get('tables'), list) else []):
        item = _normalize_table(i, t, conns, errors)
        if not item:
            continue
        if item['name'] in seen_table:
            errors.append('tables name 重复：%s' % item['name'])
        seen_table.add(item['name'])
        tables.append(item)

    metrics = []
    seen_metric = set()
    for i, m in enumerate(raw.get('metrics') if isinstance(raw.get('metrics'), list) else []):
        item = _normalize_metric(i, m, tables, errors)
        if not item:
            continue
        if item['code'] in seen_metric:
            errors.append('metrics code 重复：%s' % item['code'])
        seen_metric.add(item['code'])
        metrics.append(item)

    cases = []
    seen_case = set()
    for i, c in enumerate(raw.get('cases') if isinstance(raw.get('cases'), list) else []):
        item = _normalize_case(i, c, seen_api, errors)
        if not item:
            continue
        if item['code'] in seen_case:
            errors.append('cases code 重复：%s' % item['code'])
        seen_case.add(item['code'])
        cases.append(item)

    rules = []
    seen_rule = set()
    for i, r in enumerate(raw.get('rules') if isinstance(raw.get('rules'), list) else []):
        item = _normalize_rule(i, r, errors)
        if not item:
            continue
        if item['code'] in seen_rule:
            errors.append('rules code 重复：%s' % item['code'])
        seen_rule.add(item['code'])
        rules.append(item)

    permissions = _normalize_permissions(raw.get('permissions'), tables, errors)

    acceptance = []
    for i, q in enumerate(raw.get('acceptance_questions')
                           if isinstance(raw.get('acceptance_questions'), list) else []):
        item = _normalize_acceptance(i, q, tables, metrics, rules, errors)
        if item:
            acceptance.append(item)

    docs = []
    for i, d in enumerate(raw.get('docs') if isinstance(raw.get('docs'), list) else []):
        if isinstance(d, str):
            docs.append({'name': d, 'path': '', 'description': '', 'kind': ''})
        elif isinstance(d, dict):
            docs.append({'name': str(d.get('name') or d.get('title') or ''),
                         'path': str(d.get('path') or ''), 'kind': str(d.get('kind') or ''),
                         'description': str(d.get('description') or '')})
        else:
            errors.append('docs[%d] 只能是字符串或对象' % i)

    normalized = {
        'package_version': 1, 'system': sys_norm, 'connections': conns, 'apis': apis,
        'tables': tables, 'metrics': metrics, 'cases': cases, 'rules': rules,
        'permissions': permissions, 'acceptance_questions': acceptance, 'docs': docs,
    }
    return normalized, errors


# ── Excel 附件（口径表约定）──────────────────────────────────────────────

_EXCEL_HEADERS = {
    'code': ('code', '指标编码', '编码'),
    'name': ('name', '指标名称', '名称'),
    'formula': ('formula', '公式'),
    'table': ('table', '来源表', '数据表', '表'),
    'dimensions': ('dimensions', '维度'),
    'time_field': ('time_field', '时间字段'),
    'unit': ('unit', '单位'),
    'synonyms': ('synonyms', '同义词'),
    'owner': ('owner', '负责人', 'owner_login'),
    'definition': ('definition', '业务定义', '定义'),
    'filters': ('filters', '过滤条件'),
    'description': ('description', '说明'),
}


def _excel_metrics(attachments) -> tuple[list[dict], list[dict], list[str]]:
    added: list[dict] = []
    metas: list[dict] = []
    errors: list[str] = []
    if not attachments:
        return added, metas, errors
    if not isinstance(attachments, list):
        raise PackageError(400, 'BAD_ATTACHMENT', 'attachments 必须是数组')
    for i, item in enumerate(attachments):
        if not isinstance(item, dict):
            errors.append('attachments[%d] 必须是对象' % i)
            continue
        filename = str(item.get('filename') or item.get('name') or '').strip()
        b64 = str(item.get('content_base64') or item.get('content') or '')
        if not filename or not b64:
            errors.append('attachments[%d] 需要 filename 与 content_base64' % i)
            continue
        ext = filename.lower().rsplit('.', 1)[-1] if '.' in filename else ''
        if ext not in ('xlsx', 'xlsm'):
            errors.append('附件 %s 暂只支持 xlsx（口径表约定）' % filename)
            continue
        try:
            raw = base64.b64decode(b64)
        except Exception:                               # noqa: BLE001
            errors.append('附件 %s base64 内容不合法' % filename)
            continue
        if len(raw) > 5 * 1024 * 1024:
            errors.append('附件 %s 超过 5MB' % filename)
            continue
        try:
            from openpyxl import load_workbook

            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            ws = wb['指标口径'] if '指标口径' in wb.sheetnames else wb[wb.sheetnames[0]]
            rows = list(ws.iter_rows(values_only=True))
            wb.close()
        except Exception as exc:                        # noqa: BLE001
            errors.append('附件 %s 读取失败：%s' % (filename, str(exc)[:120]))
            continue
        if not rows:
            errors.append('附件 %s 没有数据' % filename)
            continue
        header = [str(c or '').strip() for c in rows[0]]
        colmap = {}
        for field, names in _EXCEL_HEADERS.items():
            for idx, h in enumerate(header):
                if h in names or h.lower() == field.lower():
                    colmap[field] = idx
                    break
        if 'code' not in colmap or 'formula' not in colmap:
            errors.append('附件 %s 首行需包含「指标编码/code」「公式/formula」列' % filename)
            continue
        count = 0
        for r_i, row in enumerate(rows[1:], start=2):
            if not any(c not in (None, '') for c in row):
                continue
            rec = {}
            for field, idx in colmap.items():
                val = row[idx] if idx < len(row) else None
                if val is None:
                    rec[field] = ''
                elif field in ('dimensions', 'synonyms'):
                    rec[field] = [x.strip() for x in re.split(r'[,，、]', str(val)) if x.strip()]
                elif field == 'filters':
                    s = str(val).strip()
                    if s.startswith('['):
                        try:
                            rec[field] = json.loads(s)
                        except Exception:               # noqa: BLE001
                            errors.append('附件 %s 第 %d 行 filters 不是合法 JSON' % (filename, r_i))
                    else:
                        rec[field] = []
                else:
                    rec[field] = str(val).strip()
            if not rec.get('code') or not rec.get('formula'):
                errors.append('附件 %s 第 %d 行缺少指标编码或公式' % (filename, r_i))
                continue
            rec['_from'] = 'excel:' + filename
            added.append(rec)
            count += 1
        metas.append({'filename': filename, 'size': len(raw),
                      'sha256': hashlib.sha256(raw).hexdigest(), 'kind': 'metric_sheet',
                      'metrics_parsed': count})
    return added, metas, errors


def parse_package(content, fmt=None, attachments=None) -> tuple[dict, str, list[dict]]:
    if not isinstance(content, str) or not content.strip():
        raise PackageError(400, 'BAD_PACKAGE', '接入包内容为空')
    used = str(fmt or '').strip().lower()
    if used == 'yml':
        used = 'yaml'
    if used not in ('yaml', 'json'):
        used = 'json' if content.lstrip()[:1] in ('{', '[') else 'yaml'
    try:
        if used == 'json':
            raw = json.loads(content)
        else:
            raw = yaml.safe_load(content)
    except Exception as exc:                            # noqa: BLE001
        raise PackageError(400, 'BAD_PACKAGE', '接入包解析失败：%s' % str(exc)[:300])
    if not isinstance(raw, dict):
        raise PackageError(400, 'BAD_PACKAGE', '接入包内容必须是对象（YAML/JSON）')
    normalized, errors = normalize_package(raw)
    excel_metrics, att_metas, att_errors = _excel_metrics(attachments)
    errors.extend(att_errors)
    if excel_metrics:
        have = {m['code'] for m in normalized['metrics']}
        merged = []
        for m in excel_metrics:
            if m['code'] in have:
                continue
            item = {k: v for k, v in m.items() if not k.startswith('_')}
            merged.append(item)
            have.add(item['code'])
        if merged:
            normalized['metrics'].extend(merged)
            # Excel 指标需再走一遍表引用校验
            rebuilt, reopen_errors = normalize_package({
                'package_version': 1, 'system': normalized['system'],
                'connections': normalized['connections'], 'apis': normalized['apis'],
                'tables': normalized['tables'], 'metrics': normalized['metrics'],
                'cases': normalized['cases'], 'rules': normalized['rules'],
                'permissions': normalized['permissions'],
                'acceptance_questions': normalized['acceptance_questions'],
                'docs': normalized['docs'],
            })
            errors.extend(reopen_errors)
            normalized = rebuilt
    if errors:
        raise PackageError(400, 'BAD_PACKAGE', '接入包校验未通过（%d 项）' % len(errors), errors)
    return normalized, used, att_metas


# ── 凭证 ────────────────────────────────────────────────────────────────

def _looks_like_dsn(value: str) -> bool:
    return bool(re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*://', str(value or '')))


def _normalize_credential_value(parsed: dict, ref: str, value: str) -> str:
    value = str(value or '')
    conns = [c for c in parsed['connections'] if c.get('credential_ref') == ref]
    if not conns:
        return value
    if all(c['type'] in ('mysql', 'postgres') for c in conns) and not _looks_like_dsn(value):
        try:
            obj = json.loads(value)
        except Exception:                               # noqa: BLE001
            raise PackageError(400, 'BAD_CREDENTIAL',
                               '数据库凭证 %s 需为 DSN 或 {user,password} JSON' % ref)
        if not isinstance(obj, dict):
            raise PackageError(400, 'BAD_CREDENTIAL', '数据库凭证 %s 格式不合法' % ref)
        user = str(obj.get('user') or obj.get('username') or '')
        pwd = str(obj.get('password') or obj.get('passwd') or '')
        if not user:
            raise PackageError(400, 'BAD_CREDENTIAL', '数据库凭证 %s 缺少 user' % ref)
        c = conns[0]
        driver = 'mysql+pymysql' if c['type'] == 'mysql' else 'postgresql+psycopg'
        dbname = c.get('database') or c.get('schema') or ''
        return '%s://%s:%s@%s:%s/%s' % (
            driver, quote(user, safe=''), quote(pwd, safe=''), c.get('host') or '127.0.0.1',
            int(c.get('port') or (3306 if c['type'] == 'mysql' else 5432)),
            quote(dbname, safe=''))
    return value


def logical_refs(parsed: dict) -> list[str]:
    out = []
    for c in parsed.get('connections') or []:
        ref = str(c.get('credential_ref') or '').strip()
        if ref and ref not in out:
            out.append(ref)
    return out


def store_credentials(system_code: str, parsed: dict, credentials, actor) -> list[str]:
    """保存包中引用到的凭证值（加密）；返回本次保存的逻辑 ref 名。"""
    if not credentials:
        return []
    if not isinstance(credentials, dict):
        raise PackageError(400, 'BAD_CREDENTIAL', 'credentials 必须是 {credential_ref: value}')
    known = set(logical_refs(parsed))
    saved = []
    for ref, value in credentials.items():
        ref = str(ref or '').strip()
        if ref not in known:
            raise PackageError(400, 'BAD_CREDENTIAL',
                               'credentials 引用了包中不存在的 credential_ref：%s' % ref)
        if value is None or str(value) == '':
            continue
        normalized = _normalize_credential_value(parsed, ref, str(value))
        bizsys.put_credential(_credential_key(system_code, ref), normalized, actor.username)
        saved.append(ref)
    return saved


# ── 数据行读写 ──────────────────────────────────────────────────────────

def _package_row(package_id: int) -> dict:
    with chat_engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM office.access_package WHERE id = :i'),
                           {'i': int(package_id)}).mappings().first()
    if not row:
        raise PackageError(404, 'PACKAGE_NOT_FOUND', '接入包不存在：%s' % package_id)
    return dict(row)


def _system_row(system_id: int) -> dict:
    with chat_engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM office.biz_system WHERE id = :i'),
                           {'i': int(system_id)}).mappings().first()
    if not row:
        raise PackageError(404, 'SYSTEM_NOT_FOUND', '业务系统不存在：%s' % system_id)
    return dict(row)


def _resolve_or_create_system(parsed: dict, actor) -> dict:
    sys = parsed['system']
    with chat_engine.begin() as conn:
        row = conn.execute(text('SELECT * FROM office.biz_system WHERE code = :c'),
                           {'c': sys['code']}).mappings().first()
        if row is None:
            row = conn.execute(text("""
                INSERT INTO office.biz_system
                    (code, name, owner_login, description, env, status, enabled, created_by)
                VALUES (:code, :name, :owner, :desc, :env, 'draft', 1, :by)
                RETURNING *"""), {
                'code': sys['code'], 'name': sys['name'], 'owner': sys['owner'],
                'desc': sys['description'], 'env': sys['env'], 'by': actor.username,
            }).mappings().first()
        else:
            row = conn.execute(text("""
                UPDATE office.biz_system
                   SET name = :name,
                       owner_login = CASE WHEN :owner <> '' THEN :owner ELSE owner_login END,
                       description = CASE WHEN :desc <> '' THEN :desc ELSE description END,
                       env = CASE WHEN :env <> '' THEN :env ELSE env END,
                       updated_at = now()
                 WHERE id = :id RETURNING *"""), {
                'id': row['id'], 'name': sys['name'], 'owner': sys['owner'],
                'desc': sys['description'], 'env': sys['env'],
            }).mappings().first()
    return dict(row)


def create_package(actor, *, content: str, fmt: str | None = None, filename: str = '',
                   credentials=None, attachments=None, note: str = '') -> dict:
    bizsys.ensure_schema()
    parsed, used, att_metas = parse_package(content, fmt, attachments)
    system = _resolve_or_create_system(parsed, actor)
    saved_refs = store_credentials(system['code'], parsed, credentials or {}, actor)
    with chat_engine.begin() as conn:
        next_no = int(conn.execute(text(
            'SELECT COALESCE(MAX(version_no), 0) + 1 FROM office.access_package '
            'WHERE system_id = :s'), {'s': int(system['id'])}).scalar() or 1)
        row = conn.execute(text("""
            INSERT INTO office.access_package
                (system_id, version_no, spec_version, filename, raw_content, raw_format, sha256,
                 parsed, parse_status, attachments, note, created_by)
            VALUES (:sid, :no, '1', :fn, :raw, :fmt, :sha, CAST(:parsed AS jsonb), 'ok',
                    CAST(:att AS jsonb), :note, :by)
            RETURNING *"""), {
            'sid': int(system['id']), 'no': next_no, 'fn': filename or '',
            'raw': content, 'fmt': used, 'sha': hashlib.sha256(content.encode('utf-8')).hexdigest(),
            'parsed': _jsonb(parsed), 'att': _jsonb(att_metas), 'note': note or '',
            'by': actor.username,
        }).mappings().first()
        pkg = dict(row)
        conn.execute(text(
            'UPDATE office.biz_system SET current_package_id = :p, updated_at = now() WHERE id = :s'),
            {'p': int(pkg['id']), 's': int(system['id'])})
    _audit('access_package.create', actor, resource_type='office_access_package',
           resource_id=int(pkg['id']), resource_name='%s v%s' % (system['code'], pkg['version_no']),
           detail={'system_code': system['code'], 'version_no': pkg['version_no'],
                   'connections': len(parsed['connections']), 'tables': len(parsed['tables']),
                   'metrics': len(parsed['metrics']), 'cases': len(parsed['cases']),
                   'credentials_saved': len(saved_refs)})
    pkg['saved_credentials'] = saved_refs
    return pkg


def update_package(package_id: int, actor, *, content: str, fmt: str | None = None,
                   filename: str = '', credentials=None, attachments=None,
                   note: str = '') -> dict:
    bizsys.ensure_schema()
    old = _package_row(package_id)
    system = _system_row(int(old['system_id']))
    parsed, used, att_metas = parse_package(content, fmt, attachments)
    if parsed['system']['code'] != system['code']:
        raise PackageError(400, 'SYSTEM_MISMATCH',
                           '编辑接入包不能更换 system.code（当前 %s，传入 %s）'
                           % (system['code'], parsed['system']['code']))
    saved_refs = store_credentials(system['code'], parsed, credentials or {}, actor)
    with chat_engine.begin() as conn:
        next_no = int(conn.execute(text(
            'SELECT COALESCE(MAX(version_no), 0) + 1 FROM office.access_package '
            'WHERE system_id = :s'), {'s': int(system['id'])}).scalar() or 1)
        row = conn.execute(text("""
            INSERT INTO office.access_package
                (system_id, version_no, spec_version, filename, raw_content, raw_format, sha256,
                 parsed, parse_status, attachments, note, created_by)
            VALUES (:sid, :no, '1', :fn, :raw, :fmt, :sha, CAST(:parsed AS jsonb), 'ok',
                    CAST(:att AS jsonb), :note, :by)
            RETURNING *"""), {
            'sid': int(system['id']), 'no': next_no, 'fn': filename or '',
            'raw': content, 'fmt': used, 'sha': hashlib.sha256(content.encode('utf-8')).hexdigest(),
            'parsed': _jsonb(parsed), 'att': _jsonb(att_metas), 'note': note or '',
            'by': actor.username,
        }).mappings().first()
        pkg = dict(row)
        conn.execute(text(
            'UPDATE office.biz_system SET current_package_id = :p, updated_at = now() WHERE id = :s'),
            {'p': int(pkg['id']), 's': int(system['id'])})
    _audit('access_package.update', actor, resource_type='office_access_package',
           resource_id=int(pkg['id']), resource_name='%s v%s' % (system['code'], pkg['version_no']),
           detail={'system_code': system['code'], 'version_no': pkg['version_no'],
                   'from_version': old.get('version_no'), 'credentials_saved': len(saved_refs)})
    pkg['saved_credentials'] = saved_refs
    return pkg


def save_credentials(package_id: int, actor, credentials) -> dict:
    bizsys.ensure_schema()
    pkg = _package_row(package_id)
    system = _system_row(int(pkg['system_id']))
    saved = store_credentials(system['code'], pkg.get('parsed') or {}, credentials or {}, actor)
    parsed = pkg.get('parsed') or {}
    configured = [r for r in logical_refs(parsed)
                  if bizsys.get_credential(_credential_key(system['code'], r))]
    _audit('access_package.credentials', actor, resource_type='office_access_package',
           resource_id=int(package_id), resource_name=system['code'],
           detail={'saved_refs': len(saved)})
    return {'saved': saved, 'configured': configured}


# ── 扫描 ────────────────────────────────────────────────────────────────

def _connection_source(conn: dict, actor) -> dict:
    if conn['type'] == 'api':
        auth = conn.get('auth') or {}
        mode = str(auth.get('mode') or 'none').lower()
        cfg = {'base_url': conn['base_url'],
               'auth_header': auth.get('header') or 'Authorization',
               'auth_scheme': auth.get('scheme') or ('Bearer' if mode == 'bearer' else '')}
        if conn.get('test_path'):
            cfg['health_path'] = conn['test_path']
        if conn.get('openapi_path'):
            cfg['openapi_path'] = conn['openapi_path']
        cfg['timeout_s'] = conn.get('timeout_s') or 10
        cred = conn.get('credential_ref') if mode in ('bearer', 'header') else ''
        return {'code': 'pkg_' + conn['key'], 'kind': 'api', 'config': cfg,
                'credential_ref': cred or '', 'status': 'active', 'enabled': 1}
    cfg = {'dialect': conn['type'],
           'schema': conn.get('schema') or conn.get('database') or ''}
    return {'code': 'pkg_' + conn['key'], 'kind': 'db', 'config': cfg, 'status': 'active',
            'enabled': 1, 'credential_ref': conn.get('credential_ref') or ''}


def _connection_stored_source(system_code: str, conn: dict) -> dict:
    src = _connection_source(conn, None)
    if src.get('credential_ref'):
        src['credential_ref'] = _credential_key(system_code, src['credential_ref'])
    return src


def _enrich_fields(fields: list[dict]) -> list[dict]:
    from app.office import admin_data_api

    out = []
    for i, f in enumerate(fields or []):
        item = dict(f)
        item.setdefault('display_name', item.get('source_name') or '')
        item.setdefault('dtype', 'text')
        item.setdefault('semantic_role', 'text')
        item.setdefault('unit', '')
        item.setdefault('nullable', True)
        item.setdefault('pk', False)
        item.setdefault('watermark', False)
        item.setdefault('mapped_object_type', '')
        item.setdefault('mapped_object_field', '')
        item.setdefault('sensitive_level', 'none')
        item.setdefault('mask_rule', 'none')
        item.setdefault('description', '')
        item.setdefault('sort_no', i)
        changes = admin_data_api._access_pack_field_changes(item)
        item.update(changes)
        out.append(item)
    return out


def _object_map_pattern(name: str):
    from app.office import admin_data_api

    return admin_data_api._access_pack_object_pattern(name)


def _sample_object_maps(source: dict, table_draft: dict, fields: list[dict], actor) -> tuple[list[dict], str]:
    mapped = []
    for f in fields:
        fname = str(f.get('source_name') or '')
        pat = _object_map_pattern(fname)
        if not pat or pat.get('time'):
            continue
        if str(f.get('mapped_object_type') or '') != pat['object_type'] \
                or str(f.get('mapped_object_field') or '') != pat['mapped_object_field']:
            continue
        mapped.append((f, pat))
    if not mapped:
        return [], ''
    ds = {'kind': table_draft['kind'], 'locator': table_draft['locator']}
    try:
        res = connectors.sample_rows(source, ds, fields, 100, actor.username)
        rows = res.get('rows') or []
    except Exception as exc:                            # noqa: BLE001
        return [], '样例读取失败：%s' % str(getattr(exc, 'message', '') or exc)[:200]
    out = []
    for f, pat in mapped:
        fname = str(f.get('source_name') or '')
        seen, pairs = set(), []
        for row in rows:
            if not isinstance(row, dict):
                continue
            val = row.get(fname)
            if val is None:
                continue
            sv = str(val).strip()[:500]
            if not sv or sv in seen:
                continue
            seen.add(sv)
            cname = sv
            for nf in pat.get('name_fields') or ():
                nv = row.get(nf)
                if nv is not None and str(nv).strip():
                    cname = str(nv).strip()[:500]
                    break
            pairs.append((sv, cname))
            if len(pairs) >= 50:
                break
        for sv, cname in pairs:
            out.append({
                'table': table_draft['name'], 'dataset_code': table_draft['dataset_code'],
                'object_type': pat['object_type'], 'source_field': fname,
                'source_value': sv, 'canonical_key': sv, 'canonical_name': cname,
            })
    return out, ''


def _scan_table(system_code: str, table: dict, struct: dict, source: dict, actor):
    fields = _enrich_fields(struct.get('fields') or [])
    table_code = table.get('dataset_code') or _dataset_code_for(system_code, table['name'])
    org_fields = table.get('org_fields') or {}
    org = org_fields.get('station') or org_fields.get('org') or org_fields.get('power_station') or ''
    unit = org_fields.get('county') or org_fields.get('unit') or org_fields.get('company') or ''
    default_scope = {}
    if org:
        default_scope['org_field'] = org
    if unit:
        default_scope['unit_field'] = unit
    time_field = table.get('time_field') or ''
    if not time_field:
        for f in fields:
            if str(f.get('semantic_role')) == 'time' and f.get('sensitive_level') != 'secret':
                time_field = str(f.get('source_name'))
                break
    for f in fields:
        if table.get('object') and f.get('pk') and not f.get('mapped_object_type'):
            f['mapped_object_type'] = str(table['object'])[:32]
            f['mapped_object_field'] = 'id'
    draft = {
        'name': table['name'], 'connection': table.get('connection'),
        'dataset_code': table_code, 'kind': struct.get('kind') or 'db_table',
        'locator': struct.get('locator') or {}, 'name_text': table.get('description')
        or table['name'], 'object': table.get('object') or '',
        'default_scope': default_scope, 'time_field': time_field, 'fields': fields,
    }
    maps, warn = _sample_object_maps(source, draft, fields, actor)
    return draft, maps, warn


def _validate_metric_draft(metric: dict, table: dict) -> list[str]:
    errs = []
    fields = {str(f.get('source_name')): f for f in table.get('fields') or []}
    formula = str(metric.get('formula') or '')
    try:
        ast = office_semantic.parse_formula(formula)
    except Exception as exc:                            # noqa: BLE001
        return ['公式不合法：%s' % formula]
    if not office_semantic._contains_aggregate(ast):
        errs.append('公式必须是聚合表达式（sum/count/avg/min/max）')
    for ident in office_semantic.formula_identifiers(formula):
        name = ident
        if '.' in ident:
            prefix, _, name = ident.partition('.')
            if prefix not in (table.get('dataset_code'), table.get('name')):
                errs.append('公式引用了未登记的数据集/表：%s' % prefix)
        meta = fields.get(name)
        if not meta:
            errs.append('公式字段不在表白名单：%s' % name)
        elif meta.get('sensitive_level') == 'secret':
            errs.append('secret 字段不能进入指标公式：%s' % name)
    for dim in metric.get('dimensions') or []:
        name = dim if isinstance(dim, str) else (
            dim.get('field') if isinstance(dim, dict) else '')
        meta = fields.get(str(name))
        if not meta:
            errs.append('维度字段不在表白名单：%s' % name)
        elif meta.get('sensitive_level') == 'secret':
            errs.append('secret 字段不能作为维度：%s' % name)
        elif str(meta.get('semantic_role') or '') not in ('dimension', 'key', 'time'):
            errs.append('维度字段 semantic_role 需为 dimension/key/time：%s' % name)
    tf = str(metric.get('time_field') or '')
    if tf:
        meta = fields.get(tf)
        if not meta:
            errs.append('时间字段不在表白名单：%s' % tf)
        elif meta.get('sensitive_level') == 'secret':
            errs.append('secret 字段不能作为时间字段')
    for cond in metric.get('filters') or []:
        if not isinstance(cond, dict) or not cond.get('field'):
            errs.append('filters 每项需要 {field, op, value}')
            continue
        meta = fields.get(str(cond.get('field')))
        if not meta:
            errs.append('过滤字段不在表白名单：%s' % cond.get('field'))
        elif meta.get('sensitive_level') == 'secret':
            errs.append('secret 字段不能用于过滤：%s' % cond.get('field'))
    return errs


def scan_package(package_id: int, actor) -> dict:
    bizsys.ensure_schema()
    pkg = _package_row(package_id)
    system = _system_row(int(pkg['system_id']))
    parsed = pkg.get('parsed') or {}
    report: dict = {
        'package_id': int(package_id), 'system_code': system['code'],
        'connections': [], 'tables': [], 'apis': [], 'metrics': [], 'cases': [],
        'rules': [], 'acceptance_questions': [], 'permissions': parsed.get('permissions') or {},
        'docs': parsed.get('docs') or [], 'object_maps': [], 'errors': [], 'warnings': [],
        'summary': {},
    }
    sys_code = system['code']
    conns = parsed.get('connections') or []
    stored_sources: dict[str, dict] = {}
    conn_ok: dict[str, bool] = {}
    for conn in conns:
        src = _connection_stored_source(sys_code, conn)
        stored_sources[conn['key']] = src
        try:
            res = connectors.test_source(src, actor.username)
        except Exception as exc:                        # noqa: BLE001
            res = {'ok': False, 'message': redact_text(exc)[:300], 'elapsed_ms': 0}
        ok = bool(res.get('ok'))
        conn_ok[conn['key']] = ok
        report['connections'].append({
            'key': conn['key'], 'type': conn['type'], 'ok': ok,
            'message': str(res.get('message') or '')[:500],
            'elapsed_ms': int(res.get('elapsed_ms') or 0),
        })
        if not ok:
            report['errors'].append('连接 %s 连通失败：%s'
                                    % (conn['key'], str(res.get('message') or '')[:200]))

    tables = parsed.get('tables') or []
    table_structs: dict[str, dict] = {}
    for conn_key, src in stored_sources.items():
        conn = next((c for c in conns if c['key'] == conn_key), None)
        if not conn or conn['type'] not in ('mysql', 'postgres'):
            continue
        names = [t['name'] for t in tables if t.get('connection') == conn_key]
        if not names:
            continue
        try:
            out = db_connector.read_structure(
                src, schema=conn.get('schema') or (conn.get('database') if conn['type'] == 'mysql'
                                                   else None), objects=names)
            for item in out.get('tables') or []:
                table_structs[item['table']] = item
        except Exception as exc:                        # noqa: BLE001
            report['errors'].append('读取库结构失败（%s）：%s'
                                    % (conn_key, str(getattr(exc, 'message', '') or exc)[:200]))

    table_drafts: dict[str, dict] = {}
    for table in tables:
        name = table['name']
        struct = table_structs.get(name)
        conn = next((c for c in conns if c['key'] == table.get('connection')), None)
        if not struct or not conn:
            report['tables'].append({'name': name, 'connection': table.get('connection'),
                                     'ok': False, 'error': '未能读取表结构'})
            continue
        src = stored_sources.get(conn['key']) or _connection_stored_source(sys_code, conn)
        try:
            draft, maps, warn = _scan_table(sys_code, table, struct, src, actor)
        except Exception as exc:                        # noqa: BLE001
            report['errors'].append('生成表 %s 草稿失败：%s' % (name, str(exc)[:200]))
            continue
        table_drafts[name] = draft
        report['object_maps'].extend(maps)
        if warn:
            report['warnings'].append('表 %s：%s' % (name, warn))
        report['tables'].append({
            'name': name, 'connection': table.get('connection'),
            'dataset_code': draft['dataset_code'], 'kind': draft['kind'],
            'locator': draft['locator'], 'default_scope': draft['default_scope'],
            'time_field': draft['time_field'], 'object': draft['object'],
            'fields': draft['fields'], 'ok': True,
        })

    for api in parsed.get('apis') or []:
        report['apis'].append({**api, 'ok': True})

    for metric in parsed.get('metrics') or []:
        table = table_drafts.get(metric.get('table'))
        if table is None:
            table = next((t for t in table_drafts.values()
                          if t.get('dataset_code') == metric.get('table')), None)
        if table is None:
            report['errors'].append('指标 %s 的来源表未识别：%s'
                                    % (metric.get('code'), metric.get('table')))
            continue
        errs = _validate_metric_draft(metric, table)
        if errs:
            report['errors'].extend('指标 %s：%s' % (metric.get('code'), e) for e in errs)
            continue
        report['metrics'].append({
            **metric, 'table': table['name'], 'dataset_code': table['dataset_code'],
            'target_code': _metric_target_code(sys_code, metric['code']), 'status': 'draft',
            'ok': True,
        })

    for case in parsed.get('cases') or []:
        spec = {**case, 'system': case.get('system') or sys_code}
        try:
            from app.office import cases as office_cases

            office_cases.validate_def(spec)
        except Exception as exc:                        # noqa: BLE001 - 事项校验失败阻断导入
            report['errors'].append('事项 %s：%s' % (case.get('code'), str(exc)[:200]))
            continue
        report['cases'].append({**spec, 'status': 'draft', 'ok': True})

    for rule in parsed.get('rules') or []:
        report['rules'].append({**rule, 'target_code': _rule_target_code(sys_code, rule['code']),
                                'status': 'draft', 'ok': True})

    metric_targets = {m['code']: m['target_code'] for m in report['metrics']}
    table_codes = {t['name']: t['dataset_code'] for t in report['tables'] if t.get('ok')}
    rule_targets = {r['code']: r['target_code'] for r in report['rules']}
    for q in parsed.get('acceptance_questions') or []:
        item = dict(q)
        scope = item.get('scope_type')
        ref = item.get('ref')
        if scope == 'metric':
            item['target_code'] = metric_targets.get(ref, '')
        elif scope == 'dataset':
            item['target_code'] = table_codes.get(ref, ref if ref in table_codes.values() else '')
        elif scope == 'rule':
            item['target_code'] = rule_targets.get(ref, '')
        else:
            item['target_code'] = ref or ''
        if not item.get('target_code'):
            report['warnings'].append('验收问题引用未识别：%s %s' % (scope, ref))
        item['pending'] = not bool((item.get('expected') or {}).get('expect'))
        if item['pending'] and not item.get('pending_note'):
            item['pending_note'] = '待管理员填写期望值（接入包未提供 expect）'
        report['acceptance_questions'].append(item)

    report['summary'] = {
        'connections': len(report['connections']),
        'connections_ok': sum(1 for c in report['connections'] if c.get('ok')),
        'tables': len([t for t in report['tables'] if t.get('ok')]),
        'fields': sum(len(t.get('fields') or []) for t in report['tables'] if t.get('ok')),
        'apis': len(report['apis']), 'metrics': len(report['metrics']),
        'cases': len(report['cases']), 'rules': len(report['rules']),
        'acceptance_questions': len(report['acceptance_questions']),
        'object_maps': len(report['object_maps']),
    }
    ok = not report['errors']
    report['ok'] = ok
    with chat_engine.begin() as conn:
        conn.execute(text("""
            UPDATE office.access_package
               SET scan_status = :st, scan_result = CAST(:res AS jsonb), scanned_at = now(),
                   updated_at = now()
             WHERE id = :i"""), {
            'st': 'done' if ok else 'failed', 'res': _jsonb(report), 'i': int(package_id)})
    _audit('access_package.scan', actor, resource_type='office_access_package',
           resource_id=int(package_id), resource_name='%s v%s' % (sys_code, pkg['version_no']),
           detail={'ok': ok, 'summary': report['summary'],
                   'errors': len(report['errors']), 'warnings': len(report['warnings'])})
    return report


# ── 导入 ────────────────────────────────────────────────────────────────

def _record_item(conn, system_id: int, item_type: str, item_key: str, item_id=None,
                 item_name: str = ''):
    conn.execute(text("""
        INSERT INTO office.biz_system_item (system_id, item_type, item_id, item_key, item_name)
        VALUES (:s, :t, :i, :k, :n)
        ON CONFLICT (system_id, item_type, item_key) DO UPDATE SET
            item_id = EXCLUDED.item_id, item_name = EXCLUDED.item_name, updated_at = now()"""), {
        's': int(system_id), 't': item_type, 'i': item_id, 'k': str(item_key)[:160],
        'n': item_name or ''})


def _cleanup_items(conn, system_id: int, item_type: str, keep_keys: list[str]):
    keys = [k for k in keep_keys if k]
    if keys:
        conn.execute(text(
            'DELETE FROM office.biz_system_item WHERE system_id = :s AND item_type = :t '
            'AND NOT (item_key = ANY(:keys))'),
            {'s': int(system_id), 't': item_type, 'keys': keys})
    else:
        conn.execute(text(
            'DELETE FROM office.biz_system_item WHERE system_id = :s AND item_type = :t'),
            {'s': int(system_id), 't': item_type})


def _upsert_dataset(conn, system_id: int, system_code: str, source_id: int, draft: dict,
                    actor) -> dict:
    code = draft['dataset_code']
    row = conn.execute(text('SELECT * FROM office.ds_dataset WHERE code = :c'),
                       {'c': code}).mappings().first()
    if row is not None and int(row['source_id']) != int(source_id):
        raise PackageError(409, 'DATASET_CODE_CONFLICT',
                           '数据集编码 %s 已被其他数据源占用' % code)
    if row is None:
        row = conn.execute(text("""
            INSERT INTO office.ds_dataset
                (source_id, code, name, kind, locator, payload_schema, default_scope,
                 owner_login, enabled, status)
            VALUES (:sid, :c, :n, :k, CAST(:loc AS jsonb), '{}'::jsonb, CAST(:ds AS jsonb),
                    :owner, 1, 'active')
            RETURNING *"""), {
            'sid': int(source_id), 'c': code, 'n': draft.get('name_text') or code,
            'k': draft['kind'], 'loc': _jsonb(draft['locator']),
            'ds': _jsonb(draft.get('default_scope') or {}), 'owner': actor.username,
        }).mappings().first()
        action = 'created'
    else:
        row = conn.execute(text("""
            UPDATE office.ds_dataset
               SET name = :n, kind = :k, locator = CAST(:loc AS jsonb),
                   default_scope = CAST(:ds AS jsonb), enabled = 1, status = 'active',
                   updated_at = now()
             WHERE id = :id RETURNING *"""), {
            'id': row['id'], 'n': draft.get('name_text') or code, 'k': draft['kind'],
            'loc': _jsonb(draft['locator']), 'ds': _jsonb(draft.get('default_scope') or {}),
        }).mappings().first()
        action = 'updated'
    dataset_id = int(row['id'])
    kept = []
    for f in draft.get('fields') or []:
        name = str(f.get('source_name') or '')
        if not _FIELD_RE.match(name):
            continue
        conn.execute(text("""
            INSERT INTO office.ds_field
                (dataset_id, source_name, display_name, dtype, semantic_role, unit, nullable, pk,
                 watermark, mapped_object_type, mapped_object_field, sensitive_level, mask_rule,
                 description, sort_no)
            VALUES (:d, :sn, :dn, :dt, :sr, :unit, :nl, :pk, :wm, :mot, :mof, :sl, :mr, :des, :so)
            ON CONFLICT (dataset_id, source_name) DO UPDATE SET
                display_name = EXCLUDED.display_name, dtype = EXCLUDED.dtype,
                semantic_role = EXCLUDED.semantic_role, unit = EXCLUDED.unit,
                nullable = EXCLUDED.nullable, pk = EXCLUDED.pk, watermark = EXCLUDED.watermark,
                mapped_object_type = EXCLUDED.mapped_object_type,
                mapped_object_field = EXCLUDED.mapped_object_field,
                sensitive_level = EXCLUDED.sensitive_level, mask_rule = EXCLUDED.mask_rule,
                description = EXCLUDED.description, sort_no = EXCLUDED.sort_no,
                updated_at = now()"""), {
            'd': dataset_id, 'sn': name, 'dn': str(f.get('display_name') or '')[:250],
            'dt': str(f.get('dtype') or '')[:16], 'sr': str(f.get('semantic_role') or 'text'),
            'unit': str(f.get('unit') or '')[:32], 'nl': bool(f.get('nullable', True)),
            'pk': bool(f.get('pk', False)), 'wm': bool(f.get('watermark', False)),
            'mot': str(f.get('mapped_object_type') or '')[:32],
            'mof': str(f.get('mapped_object_field') or '')[:128],
            'sl': str(f.get('sensitive_level') or 'none'), 'mr': str(f.get('mask_rule') or 'none'),
            'des': str(f.get('description') or ''),
            'so': int(f.get('sort_no') if f.get('sort_no') is not None else 0),
        })
        kept.append(name)
    if kept:
        conn.execute(text('DELETE FROM office.ds_field WHERE dataset_id = :d '
                          'AND NOT (source_name = ANY(:names))'),
                     {'d': dataset_id, 'names': kept})
    _record_item(conn, system_id, 'dataset', code, dataset_id, row['name'])
    return {'row': dict(row), 'action': action, 'key': code}


def _upsert_metric(conn, system_id: int, system_code: str, metric: dict, actor) -> dict:
    code = metric.get('target_code') or _metric_target_code(system_code, metric['code'])
    desired = {
        'formula': metric['formula'], 'source_refs': [{'dataset_id': None}],
        'dimensions': metric.get('dimensions') or [], 'filters': metric.get('filters') or [],
        'time_field': metric.get('time_field') or '', 'unit': metric.get('unit') or '',
        'frequency': 'year' if str(metric.get('time_field') or '').lower().endswith('year') else '',
        'synonyms': metric.get('synonyms') or [], 'owner': metric.get('owner') or actor.username,
    }
    ds_row = conn.execute(text('SELECT id FROM office.ds_dataset WHERE code = :c'),
                          {'c': metric.get('dataset_code')}).mappings().first()
    if not ds_row:
        raise PackageError(400, 'DATASET_NOT_FOUND',
                           '指标 %s 的数据集未导入：%s' % (code, metric.get('dataset_code')))
    desired['source_refs'] = [{'dataset_id': int(ds_row['id']), 'role': 'fact'}]
    m = conn.execute(text('SELECT * FROM office.metric_def WHERE code = :c'),
                     {'c': code}).mappings().first()
    created = False
    if m is None:
        mid = int(conn.execute(text("""
            INSERT INTO office.metric_def
                (code, name, category, definition, owner_login, status, created_by)
            VALUES (:c, :n, :cat, :d, :o, 'draft', :by) RETURNING id"""), {
            'c': code, 'n': (metric.get('name') or code)[:120],
            'cat': str(system_code)[:64],
            'd': (metric.get('definition') or metric.get('description') or '')[:2000],
            'o': desired['owner'] or actor.username, 'by': actor.username,
        }).scalar())
        created = True
    else:
        mid = int(m['id'])
        conn.execute(text("""
            UPDATE office.metric_def
               SET name = :n, category = :cat, definition = :d, owner_login = :o,
                   status = 'active', updated_at = now()
             WHERE id = :id"""), {
            'id': mid, 'n': (metric.get('name') or code)[:120],
            'cat': str(system_code)[:64],
            'd': (metric.get('definition') or metric.get('description') or '')[:2000],
            'o': desired['owner'] or actor.username})
    versions = [dict(r) for r in conn.execute(text(
        'SELECT * FROM office.metric_version WHERE metric_id = :m '
        'ORDER BY version_no DESC, id DESC'), {'m': mid}).mappings().all()]
    latest = versions[0] if versions else None
    same = False
    if latest:
        same = (str(latest.get('formula') or '') == desired['formula']
                and (latest.get('source_refs') or []) == desired['source_refs']
                and (latest.get('dimensions') or []) == desired['dimensions']
                and (latest.get('filters') or []) == desired['filters']
                and str(latest.get('time_field') or '') == desired['time_field']
                and str(latest.get('unit') or '') == desired['unit']
                and (latest.get('synonyms') or []) == desired['synonyms'])
    if latest and latest.get('status') in ('draft', 'confirmed'):
        vid = int(latest['id'])
        conn.execute(text("""
            UPDATE office.metric_version
               SET status = 'published', formula = :f, source_refs = CAST(:refs AS jsonb),
                   dimensions = CAST(:dims AS jsonb), filters = CAST(:flt AS jsonb),
                   time_field = :tf, unit = :unit, frequency = :freq,
                   synonyms = CAST(:syn AS jsonb), owner_login = :owner,
                   confirmed_by = :by, confirmed_at = COALESCE(confirmed_at, now()),
                   published_by = :by, published_at = now(), updated_at = now()
             WHERE id = :id"""), {
            'id': vid, 'f': desired['formula'], 'refs': _jsonb(desired['source_refs']),
            'dims': _jsonb(desired['dimensions']), 'flt': _jsonb(desired['filters']),
            'tf': desired['time_field'], 'unit': desired['unit'], 'freq': desired['frequency'],
            'syn': _jsonb(desired['synonyms']), 'owner': desired['owner'] or actor.username,
            'by': actor.username})
        conn.execute(text("UPDATE office.metric_version SET status = 'retired' "
                          "WHERE metric_id = :m AND id <> :v AND status = 'published'"),
                     {'m': mid, 'v': vid})
        action = 'updated'
    elif latest and same:
        vid = int(latest['id'])
        conn.execute(text(
            "UPDATE office.metric_version SET status = 'published', published_by = :by, "
            "published_at = COALESCE(published_at, now()), updated_at = now() WHERE id = :id"),
            {'id': vid, 'by': actor.username})
        action = 'unchanged'
    else:
        vid = int(conn.execute(text("""
            INSERT INTO office.metric_version
                (metric_id, version_no, status, formula, source_refs, dimensions, filters,
                 time_field, org_field, unit, frequency, synonyms, owner_login, confirmed_by,
                 confirmed_at, published_by, published_at, change_note)
            VALUES (:m, :no, 'published', :f, CAST(:refs AS jsonb), CAST(:dims AS jsonb),
                    CAST(:flt AS jsonb), :tf, '', :unit, :freq, CAST(:syn AS jsonb), :owner,
                    :by, now(), :by, now(), '接入包导入')
            RETURNING id"""), {
            'm': mid, 'no': (int(latest['version_no']) + 1) if latest else 1,
            'f': desired['formula'], 'refs': _jsonb(desired['source_refs']),
            'dims': _jsonb(desired['dimensions']), 'flt': _jsonb(desired['filters']),
            'tf': desired['time_field'], 'unit': desired['unit'], 'freq': desired['frequency'],
            'syn': _jsonb(desired['synonyms']), 'owner': desired['owner'] or actor.username,
            'by': actor.username}).scalar())
        conn.execute(text("UPDATE office.metric_version SET status = 'retired' "
                          "WHERE metric_id = :m AND id <> :v AND status = 'published'"),
                     {'m': mid, 'v': vid})
        action = 'updated' if latest else 'created'
    conn.execute(text("UPDATE office.metric_def SET current_version_id = :v, status = 'active' "
                      "WHERE id = :m"), {'v': vid, 'm': mid})
    _record_item(conn, system_id, 'metric', code, mid, metric.get('name') or code)
    return {'code': code, 'metric_id': mid, 'version_id': vid, 'action': action}


def _upsert_rule(conn, system_id: int, system_code: str, rule: dict, actor) -> dict:
    code = rule.get('target_code') or _rule_target_code(system_code, rule['code'])
    r = conn.execute(text('SELECT * FROM office.rule_def WHERE code = :c'),
                     {'c': code}).mappings().first()
    created = False
    if r is None:
        rid = int(conn.execute(text("""
            INSERT INTO office.rule_def (code, name, kind, scope, owner_login, status)
            VALUES (:c, :n, :k, '{}'::jsonb, :o, 'draft') RETURNING id"""), {
            'c': code, 'n': (rule.get('name') or code)[:120], 'k': rule.get('kind') or 'prescreen',
            'o': rule.get('owner') or actor.username}).scalar())
        created = True
    else:
        rid = int(r['id'])
        conn.execute(text("UPDATE office.rule_def SET name = :n, kind = :k, owner_login = :o, "
                          "updated_at = now() WHERE id = :id"), {
            'id': rid, 'n': (rule.get('name') or code)[:120],
            'k': rule.get('kind') or 'prescreen', 'o': rule.get('owner') or actor.username})
    latest = conn.execute(text(
        'SELECT * FROM office.rule_version WHERE rule_id = :r ORDER BY version_no DESC, id DESC '
        'LIMIT 1'), {'r': rid}).mappings().first()
    data = {
        'cond': _jsonb(rule.get('condition') or {}),
        'thr': _jsonb(rule.get('threshold') if rule.get('threshold') is not None else {}),
        'sev': rule.get('severity') or 'warn',
        'msg': rule.get('message') or '', 'sug': rule.get('suggestion') or '',
        'bcl': rule.get('basis_clause') or '',
        'trig': _jsonb(rule.get('trigger') or {}),
        'owner': rule.get('owner') or actor.username,
    }
    if latest is not None and latest.get('status') in ('draft', 'confirmed'):
        vid = int(latest['id'])
        conn.execute(text("""
            UPDATE office.rule_version SET
                status = 'published', condition = CAST(:cond AS jsonb),
                threshold = CAST(:thr AS jsonb), severity = :sev,
                message_template = :msg, suggestion = :sug, basis_clause = :bcl,
                trigger = CAST(:trig AS jsonb), owner_login = :owner,
                confirmed_by = :by, confirmed_at = COALESCE(confirmed_at, now()),
                published_by = :by, published_at = now(), updated_at = now()
             WHERE id = :id"""), {**data, 'id': vid, 'by': actor.username})
        conn.execute(text("UPDATE office.rule_version SET status = 'retired' "
                          "WHERE rule_id = :r AND id <> :v AND status = 'published'"),
                     {'r': rid, 'v': vid})
        action = 'updated'
    elif latest is not None and (
            _jsonable(latest.get('condition')) == rule.get('condition')
            and str(latest.get('severity') or '') == data['sev']
            and str(latest.get('message_template') or '') == data['msg']):
        vid = int(latest['id'])
        action = 'unchanged'
    else:
        vid = int(conn.execute(text("""
            INSERT INTO office.rule_version
                (rule_id, version_no, status, condition, threshold, severity, message_template,
                 suggestion, basis_clause, trigger, owner_login, confirmed_by, confirmed_at,
                 published_by, published_at, change_note)
            VALUES (:r, :no, 'published', CAST(:cond AS jsonb), CAST(:thr AS jsonb), :sev, :msg,
                    :sug, :bcl, CAST(:trig AS jsonb), :owner, :by, now(), :by, now(), '接入包导入')
            RETURNING id"""), {**data, 'r': rid,
                               'no': (int(latest['version_no']) + 1) if latest else 1,
                               'by': actor.username}).scalar())
        conn.execute(text("UPDATE office.rule_version SET status = 'retired' "
                          "WHERE rule_id = :r AND id <> :v AND status = 'published'"),
                     {'r': rid, 'v': vid})
        action = 'updated' if latest else 'created'
    conn.execute(text("UPDATE office.rule_def SET current_version_id = :v, status = 'active' "
                      "WHERE id = :r"), {'v': vid, 'r': rid})
    _record_item(conn, system_id, 'rule', code, rid, rule.get('name') or code)
    return {'code': code, 'rule_id': rid, 'version_id': vid, 'action': action}


def import_package(package_id: int, actor) -> dict:
    bizsys.ensure_schema()
    pkg = _package_row(package_id)
    if pkg.get('parse_status') != 'ok':
        raise PackageError(409, 'PACKAGE_INVALID', '接入包解析未通过，不能导入')
    if pkg.get('scan_status') != 'done':
        raise PackageError(409, 'SCAN_REQUIRED', '接入包尚未扫描通过，请先扫描')
    scan = pkg.get('scan_result') or {}
    if not scan.get('ok', False):
        raise PackageError(409, 'SCAN_FAILED', '扫描报告存在错误，不能导入')
    parsed = pkg.get('parsed') or {}
    system = _system_row(int(pkg['system_id']))
    sys_code = system['code']
    created = {'sources': [], 'datasets': [], 'metrics': [], 'rules': [],
               'acceptance_questions': [], 'cases': []}
    updated = {'sources': [], 'datasets': [], 'metrics': [], 'rules': [],
               'acceptance_questions': [], 'cases': []}
    with chat_engine.begin() as conn:
        conn.execute(text("""
            UPDATE office.biz_system
               SET name = :n, owner_login = CASE WHEN :o <> '' THEN :o ELSE owner_login END,
                   description = CASE WHEN :d <> '' THEN :d ELSE description END,
                   status = 'active', enabled = 1, current_package_id = :p, updated_at = now()
             WHERE id = :id"""), {
            'id': int(system['id']), 'n': parsed['system']['name'],
            'o': parsed['system'].get('owner') or '',
            'd': parsed['system'].get('description') or '', 'p': int(package_id)})
        source_ids: dict[str, int] = {}
        conn_entries = {c['key']: c for c in parsed.get('connections') or []}
        for key, conn_cfg in conn_entries.items():
            code = _source_code_for(sys_code, conn_cfg['key'])
            src = _connection_stored_source(sys_code, conn_cfg)
            row = conn.execute(text('SELECT * FROM office.ds_source WHERE code = :c'),
                               {'c': code}).mappings().first()
            if row is None:
                row = conn.execute(text("""
                    INSERT INTO office.ds_source
                        (code, name, kind, config, credential_ref, owner_login, enabled, status,
                         created_by)
                    VALUES (:code, :name, :kind, CAST(:cfg AS jsonb), :cred, :owner, 1, 'active',
                            :by) RETURNING *"""), {
                    'code': code, 'name': '%s / %s' % (sys_code, key), 'kind': src['kind'],
                    'cfg': _jsonb(src['config']), 'cred': src.get('credential_ref') or '',
                    'owner': actor.username, 'by': actor.username}).mappings().first()
                created['sources'].append(code)
            else:
                row = conn.execute(text("""
                    UPDATE office.ds_source
                       SET name = :name, kind = :kind, config = CAST(:cfg AS jsonb),
                           credential_ref = :cred, enabled = 1, status = 'active',
                           updated_at = now()
                     WHERE id = :id RETURNING *"""), {
                    'id': row['id'], 'name': '%s / %s' % (sys_code, key), 'kind': src['kind'],
                    'cfg': _jsonb(src['config']), 'cred': src.get('credential_ref') or '',
                }).mappings().first()
                updated['sources'].append(code)
            source_ids[key] = int(row['id'])
            _record_item(conn, int(system['id']), 'source', code, int(row['id']), row['name'])
        _cleanup_items(conn, int(system['id']), 'source', list(
            _source_code_for(sys_code, k) for k in conn_entries))

        dataset_ids: dict[str, int] = {}
        for draft in scan.get('tables') or []:
            if not draft.get('ok'):
                continue
            conn_key = draft.get('connection') or ''
            sid = source_ids.get(conn_key)
            if sid is None and source_ids:
                sid = next(iter(source_ids.values()))
            if sid is None:
                raise PackageError(400, 'SOURCE_NOT_FOUND',
                                   '表 %s 的连接未导入：%s' % (draft['name'], conn_key))
            res = _upsert_dataset(conn, int(system['id']), sys_code, sid, draft, actor)
            dataset_ids[res['key']] = int(res['row']['id'])
            (created if res['action'] == 'created' else updated)['datasets'].append(res['key'])
        _cleanup_items(conn, int(system['id']), 'dataset',
                       [t.get('dataset_code') for t in scan.get('tables') or [] if t.get('ok')])

        # 对象映射（按样例值，幂等）
        for om in scan.get('object_maps') or []:
            ds_id = dataset_ids.get(om.get('dataset_code'))
            if ds_id is None:
                continue
            conn.execute(text("""
                INSERT INTO office.ds_object_map
                    (object_type, source_dataset_id, source_field, source_value, canonical_key,
                     canonical_name, owner_login, note)
                VALUES (:ot, :sid, :sf, :sv, :ck, :cn, :owner, :note)
                ON CONFLICT DO NOTHING"""), {
                'ot': om['object_type'], 'sid': ds_id, 'sf': om['source_field'],
                'sv': om['source_value'], 'ck': om['canonical_key'],
                'cn': om['canonical_name'], 'owner': actor.username,
                'note': '接入包导入：来自样例数据，待管理员核对'})

        # 指标
        for metric in scan.get('metrics') or []:
            res = _upsert_metric(conn, int(system['id']), sys_code, metric, actor)
            target = created if res['action'] == 'created' else updated
            target['metrics'].append(res['code'])
        _cleanup_items(conn, int(system['id']), 'metric',
                       [m.get('target_code') or _metric_target_code(sys_code, m['code'])
                        for m in scan.get('metrics') or []])

        # 规则
        for rule in scan.get('rules') or []:
            res = _upsert_rule(conn, int(system['id']), sys_code, rule, actor)
            target = created if res['action'] == 'created' else updated
            target['rules'].append(res['code'])
        _cleanup_items(conn, int(system['id']), 'rule',
                       [r.get('target_code') or _rule_target_code(sys_code, r['code'])
                        for r in scan.get('rules') or []])

        # 验收问题
        for q in scan.get('acceptance_questions') or []:
            scope = q.get('scope_type')
            target_code = q.get('target_code') or ''
            scope_id = None
            if scope == 'metric':
                scope_id = conn.execute(text(
                    'SELECT id FROM office.metric_def WHERE code = :c'),
                    {'c': target_code}).scalar()
            elif scope == 'dataset':
                scope_id = conn.execute(text(
                    'SELECT id FROM office.ds_dataset WHERE code = :c'),
                    {'c': target_code}).scalar()
            elif scope == 'rule':
                scope_id = conn.execute(text(
                    'SELECT id FROM office.rule_def WHERE code = :c'),
                    {'c': target_code}).scalar()
            elif scope == 'tool':
                scope_id = conn.execute(text(
                    'SELECT id FROM office.tool_def WHERE action_id = :c'),
                    {'c': q.get('ref')}).scalar()
            if scope_id is None:
                continue
            row = conn.execute(text(
                "SELECT id FROM office.acceptance_question WHERE scope_type = :st "
                "AND scope_id = :sid AND question = :q ORDER BY id LIMIT 1"),
                {'st': scope, 'sid': int(scope_id), 'q': q['question']}).mappings().first()
            expected = q.get('expected') or {}
            if row is None:
                qid = int(conn.execute(text("""
                    INSERT INTO office.acceptance_question
                        (scope_type, scope_id, question, expected, enabled, owner_login)
                    VALUES (:st, :sid, :q, CAST(:exp AS jsonb), 1, :owner)
                    RETURNING id"""), {
                    'st': scope, 'sid': int(scope_id), 'q': q['question'],
                    'exp': _jsonb(expected), 'owner': q.get('owner') or actor.username,
                }).scalar())
                created['acceptance_questions'].append(qid)
            else:
                qid = int(row['id'])
                conn.execute(text(
                    'UPDATE office.acceptance_question SET expected = CAST(:exp AS jsonb), '
                    'updated_at = now() WHERE id = :id'), {'id': qid, 'exp': _jsonb(expected)})
                updated['acceptance_questions'].append(qid)

        # 权限：功能码授予 + 数据策略
        perms = scan.get('permissions') or {}
        for f in perms.get('functions') or []:
            conn.execute(text("""
                INSERT INTO office.function_grant
                    (role_code, function_code, allowed, updated_by)
                VALUES (:r, :fn, :al, :by)
                ON CONFLICT (role_code, function_code) DO UPDATE SET
                    allowed = EXCLUDED.allowed, updated_by = EXCLUDED.updated_by,
                    updated_at = now()"""), {
                'r': f['role_code'], 'fn': f['function_code'],
                'al': bool(f.get('allowed', True)), 'by': actor.username})
        for p in perms.get('data_policies') or []:
            ds_code = table_to_ds = None
            for draft in scan.get('tables') or []:
                if p.get('table') in (draft.get('name'), draft.get('dataset_code')):
                    ds_code = draft.get('dataset_code')
                    break
            ds_id = dataset_ids.get(ds_code) if ds_code else None
            conn.execute(text(
                'DELETE FROM office.data_policy WHERE subject_type = :st '
                'AND subject_value = :sv AND dataset_id IS NOT DISTINCT FROM :di '
                'AND COALESCE(metric_code, \'\') = :mc'), {
                'st': p['subject_type'], 'sv': p['subject_value'], 'di': ds_id,
                'mc': p.get('metric_code') or ''})
            conn.execute(text("""
                INSERT INTO office.data_policy
                    (subject_type, subject_value, dataset_id, metric_code, scope_kind,
                     scope_expr, field_masks, row_limit, enabled, updated_by)
                VALUES (:st, :sv, :di, :mc, :sk, CAST(:se AS jsonb), CAST(:fm AS jsonb), :rl,
                        :en, :by)"""), {
                'st': p['subject_type'], 'sv': p['subject_value'], 'di': ds_id,
                'mc': p.get('metric_code') or None, 'sk': p['scope_kind'],
                'se': _jsonb(p.get('scope_expr') or []), 'fm': _jsonb(p.get('field_masks') or {}),
                'rl': int(p.get('row_limit') or 2000), 'en': 1 if p.get('enabled', True) else 0,
                'by': actor.username})

        # API / 事项 / 文档挂系统
        api_keys = []
        for api in scan.get('apis') or []:
            _record_item(conn, int(system['id']), 'api', api['key'], None, api.get('name') or '')
            api_keys.append(api['key'])
        _cleanup_items(conn, int(system['id']), 'api', api_keys)
        doc_keys = []
        for doc in scan.get('docs') or []:
            key = doc.get('name') or doc.get('path') or ''
            if not key:
                continue
            _record_item(conn, int(system['id']), 'doc', key, None, key)
            doc_keys.append(key)
        _cleanup_items(conn, int(system['id']), 'doc', doc_keys)

    # 配置发布：让导入的指标/数据集立即生效（管理员确认导入即确认生效）
    domains = ['metrics', 'data_access']
    if scan.get('rules'):
        domains.append('rules')
    if (scan.get('permissions') or {}).get('functions') \
            or (scan.get('permissions') or {}).get('data_policies'):
        domains.append('permissions')
    batch_id = None
    try:
        detail = office_config.publish_domains_detail(
            domains, actor, note='access package import %s v%s'
            % (sys_code, pkg.get('version_no')))
        batch_id = detail.get('batch_id')
    except office_config.ConfigError as exc:
        raise PackageError(exc.status, exc.code, '配置发布失败：%s' % exc.message)

    # 事项：调用 CASE-01 的 case_def 服务落表并挂系统（不另建第二套表）
    deferred = []
    case_links: dict[str, int] = {}
    case_names = {c['code']: (c.get('name') or c['code'])
                  for c in scan.get('cases') or []}
    scan_cases = scan.get('cases') or []
    try:
        from app.office import cases as office_cases
    except Exception as exc:                            # noqa: BLE001 - 服务未就绪时明列 deferred
        office_cases = None
        case_error = str(exc)[:200]
    else:
        case_error = ''
    for case in scan_cases:
        spec = {**case, 'system': case.get('system') or sys_code}
        if office_cases is None:
            deferred.append({'code': case['code'], 'name': case_names[case['code']],
                             'reason': 'CASE_SERVICE_UNAVAILABLE: %s' % case_error})
            continue
        try:
            res = office_cases.upsert_def(spec, actor_login=actor.username)
        except Exception as exc:                        # noqa: BLE001 - 单个事项失败如实列出
            deferred.append({'code': case['code'], 'name': case_names[case['code']],
                             'reason': str(getattr(exc, 'message', '') or exc)[:200]})
            continue
        cid = int(res['id'])
        case_links[case['code']] = cid
        if res.get('created'):
            created['cases'].append(case['code'])
        else:
            updated['cases'].append(case['code'])
    with chat_engine.begin() as conn:
        for code, cid in case_links.items():
            _record_item(conn, int(system['id']), 'case', code, cid, case_names.get(code, code))
        _cleanup_items(conn, int(system['id']), 'case', list(case_links))
    partial = bool(deferred)
    import_result = {
        'package_id': int(package_id), 'system_id': int(system['id']),
        'system_code': sys_code, 'version_no': pkg.get('version_no'),
        'batch_id': batch_id, 'domains': domains,
        'created': created, 'updated': updated,
        'deferred_cases': deferred,
        'case_def_ids': case_links,
        'imported_apis': [a['key'] for a in scan.get('apis') or []],
        'docs': [d.get('name') or d.get('path') for d in scan.get('docs') or []],
        'note': ('部分事项未能写入 case_def（见 deferred_cases），其余已完成。' if deferred else ''),
    }
    with chat_engine.begin() as conn:
        conn.execute(text("""
            UPDATE office.access_package
               SET import_status = :st, import_result = CAST(:res AS jsonb), imported_at = now(),
                   updated_at = now()
             WHERE id = :i"""), {
            'st': 'partial' if partial else 'imported', 'res': _jsonb(import_result),
            'i': int(package_id)})
    _audit('access_package.import', actor, resource_type='office_access_package',
           resource_id=int(package_id), resource_name='%s v%s' % (sys_code, pkg.get('version_no')),
           detail={'system_code': sys_code, 'batch_id': batch_id, 'domains': domains,
                   'created': {k: len(v) for k, v in created.items()},
                   'updated': {k: len(v) for k, v in updated.items()},
                   'deferred_cases': len(deferred), 'partial': partial})
    return import_result


# ── 查询/序列化 ─────────────────────────────────────────────────────────

def package_detail(package_id: int) -> dict:
    bizsys.ensure_schema()
    pkg = _package_row(package_id)
    system = _system_row(int(pkg['system_id']))
    parsed = pkg.get('parsed') or {}
    logical = logical_refs(parsed)
    configured = [r for r in logical if bizsys.get_credential(_credential_key(system['code'], r))]
    out = _jsonable(pkg)
    out['system'] = _jsonable(system)
    out['credentials_configured'] = configured
    out['credential_refs'] = logical
    return out


def package_list(system_id: int | None = None, status: str | None = None,
                 limit: int = 50, offset: int = 0) -> dict:
    bizsys.ensure_schema()
    where, params = [], {}
    if system_id is not None:
        where.append('p.system_id = :sid')
        params['sid'] = int(system_id)
    if status:
        where.append('p.scan_status = :st')
        params['st'] = status
    wsql = (' WHERE ' + ' AND '.join(where)) if where else ''
    limit = max(1, min(int(limit or 50), 100))
    offset = max(0, int(offset or 0))
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*) FROM office.access_package p' + wsql),
                                 params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT p.id, p.system_id, p.version_no, p.spec_version, p.filename, p.parse_status, '
            'p.scan_status, p.import_status, p.created_by, p.created_at, p.scanned_at, '
            'p.imported_at, p.note, s.code AS system_code, s.name AS system_name '
            'FROM office.access_package p JOIN office.biz_system s ON s.id = p.system_id' + wsql +
            ' ORDER BY p.id DESC LIMIT :lim OFFSET :off'),
            {**params, 'lim': limit, 'off': offset}).mappings().all()
    return {'items': [_jsonable(dict(r)) for r in rows], 'total': total,
            'limit': limit, 'offset': offset}


def system_list(limit: int = 50, offset: int = 0) -> dict:
    bizsys.ensure_schema()
    limit = max(1, min(int(limit or 50), 100))
    offset = max(0, int(offset or 0))
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*) FROM office.biz_system')).scalar() or 0)
        rows = conn.execute(text(
            'SELECT s.*, '
            '(SELECT count(*) FROM office.biz_system_item i WHERE i.system_id = s.id '
            "AND i.item_type = 'dataset') AS dataset_count, "
            '(SELECT count(*) FROM office.biz_system_item i WHERE i.system_id = s.id '
            "AND i.item_type = 'metric') AS metric_count, "
            '(SELECT count(*) FROM office.biz_system_item i WHERE i.system_id = s.id '
            "AND i.item_type = 'case') AS case_count, "
            '(SELECT count(*) FROM office.biz_system_item i WHERE i.system_id = s.id '
            "AND i.item_type = 'api') AS api_count, "
            '(SELECT count(*) FROM office.biz_system_item i WHERE i.system_id = s.id '
            "AND i.item_type = 'rule') AS rule_count "
            'FROM office.biz_system s ORDER BY s.id DESC LIMIT :lim OFFSET :off'),
            {'lim': limit, 'off': offset}).mappings().all()
    return {'items': [_jsonable(dict(r)) for r in rows], 'total': total,
            'limit': limit, 'offset': offset}


def system_detail(system_id: int) -> dict:
    bizsys.ensure_schema()
    system = _system_row(system_id)
    with chat_engine.connect() as conn:
        items = conn.execute(text(
            'SELECT item_type, item_id, item_key, item_name FROM office.biz_system_item '
            'WHERE system_id = :s ORDER BY item_type, item_key'), {'s': int(system_id)}).mappings().all()
        packages = conn.execute(text(
            'SELECT id, version_no, scan_status, import_status, created_by, created_at, '
            'scanned_at, imported_at, filename FROM office.access_package '
            'WHERE system_id = :s ORDER BY version_no DESC'), {'s': int(system_id)}).mappings().all()
    out = _jsonable(system)
    grouped: dict[str, list] = {}
    for it in items:
        grouped.setdefault(str(it['item_type']), []).append(_jsonable(dict(it)))
    out['items'] = grouped
    out['packages'] = [_jsonable(dict(p)) for p in packages]
    return out


def patch_system(system_id: int, actor, data: dict) -> dict:
    bizsys.ensure_schema()
    system = _system_row(system_id)
    allowed = {}
    for key in ('name', 'owner_login', 'description', 'env', 'status', 'enabled'):
        if key in data and data[key] is not None:
            allowed[key] = data[key]
    if 'enabled' in allowed:
        allowed['enabled'] = 1 if allowed['enabled'] else 0
    if 'status' in allowed and allowed['status'] not in ('draft', 'active', 'disabled'):
        raise PackageError(400, 'BAD_SYSTEM_STATUS', 'status 只能是 draft/active/disabled')
    if not allowed:
        return _jsonable(system)
    sets = ', '.join('%s = :%s' % (k, k) for k in allowed)
    params = dict(allowed)
    params['id'] = int(system_id)
    with chat_engine.begin() as conn:
        row = conn.execute(text(
            'UPDATE office.biz_system SET ' + sets +
            ', updated_at = now() WHERE id = :id RETURNING *'), params).mappings().first()
    _audit('biz_system.update', actor, resource_type='office_biz_system',
           resource_id=int(system_id), resource_name=str(row['code']),
           detail={'fields': sorted(allowed.keys())})
    return _jsonable(dict(row))


def system_by_code(code: str) -> dict | None:
    bizsys.ensure_schema()
    with chat_engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM office.biz_system WHERE code = :c'),
                           {'c': str(code)}).mappings().first()
    return dict(row) if row else None


def imported_cases(system_id: int) -> list[dict]:
    """供 CASE-01 读取：最近一次已扫描/导入包里的 cases 草案。"""
    bizsys.ensure_schema()
    system = _system_row(system_id)
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            "SELECT id, scan_result FROM office.access_package WHERE system_id = :s "
            "AND scan_status = 'done' ORDER BY version_no DESC LIMIT 1"),
            {'s': int(system_id)}).mappings().first()
    if not row:
        return []
    cases = list((row.get('scan_result') or {}).get('cases') or [])
    for c in cases:
        c['system_code'] = system['code']
        c.setdefault('package_id', int(row['id']))
    return cases
