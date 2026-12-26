# -*- coding: utf-8 -*-
"""管理后台-数据接入子路由（DATA-01）。

前缀 `/api/office/admin`；全部需功能码 `office.admin.config`。
数据源 / 数据集 / 字段 / 对象映射 / 指标口径 / 验收问题（含试跑对账）。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
from decimal import Decimal

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core.database import chat_engine
from app.core.deps import CurrentActor
from app.office import config as office_config
from app.office import connectors
from app.office import policy as office_policy
from app.office import semantic as office_semantic
from app.office.connectors.base import (ConnectorError, guess_role, guess_sensitive,
                                        readonly_fallback_warning, redact_config)
from app.office.semantic import FormulaError, SemanticError

logger = logging.getLogger(__name__)
router = APIRouter(prefix='/office/admin', tags=['办公平台-管理-数据'])

_SOURCE_CODE_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,63}$')
_DATASET_CODE_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$')
_METRIC_CODE_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$')
_FIELD_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
_CRED_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')

_KINDS = ('api', 'db', 'file', 'mq', 'rpa')
_DATASET_KINDS = ('api', 'db_view', 'db_table', 'file_sheet')
_SOURCE_STATUS = ('draft', 'testing', 'active', 'disabled')
_DATASET_STATUS = ('draft', 'active', 'disabled')
_METRIC_STATUS = ('draft', 'active', 'retired')
_SEMANTIC_ROLES = ('key', 'dimension', 'measure', 'time', 'text')
_SENSITIVE = ('none', 'internal', 'sensitive', 'secret')
_ACCEPT_SCOPES = ('dataset', 'metric', 'rule', 'tool')
_FILTER_OPS = ('=', '!=', '<>', '>', '>=', '<', '<=', 'in', 'not_in', 'between',
               'is_null', 'is_not_null', 'null', 'not_null')


def _admin(actor: CurrentActor = Depends(
        office_policy.require_function('office.admin.config'))) -> CurrentActor:
    return actor


def _err(status: int, code: str, message: str):
    raise HTTPException(status_code=status, detail={'code': code, 'message': message})


def _audit(action: str, actor: CurrentActor, *, resource_type: str, resource_id: int | None,
           resource_name: str, detail: dict) -> None:
    try:
        from app.core.database import SessionLocal
        from app.services import audit as audit_svc

        db = SessionLocal()
        try:
            audit_svc.log_action(db, actor=actor, action=action, resource_type=resource_type,
                                 resource_id=resource_id,
                                 resource_name=(resource_name or '')[:250],
                                 detail=detail, result='success', commit=True)
        finally:
            db.close()
    except Exception as exc:                            # noqa: BLE001 - 审计失败不回滚配置
        logger.warning('office data admin audit failed (%s): %s', action, exc)


def _jsonb(value) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


def _row(row) -> dict:
    return dict(row) if row is not None else {}


def _fk_error(exc: ConnectorError):
    raise HTTPException(status_code=exc.status,
                        detail={'code': exc.code, 'message': exc.message})


# ══════════════════════════════════════════════════════════════════════
#  数据源
# ══════════════════════════════════════════════════════════════════════

class SourceIn(BaseModel):
    code: str
    name: str = ''
    kind: str = 'api'
    config: dict = Field(default_factory=dict)
    credential_ref: str = ''
    network_zone: str = ''
    owner_login: str = ''
    enabled: bool = True
    status: str | None = None


class SourcePatchIn(BaseModel):
    code: str | None = None
    name: str | None = None
    kind: str | None = None
    config: dict | None = None
    credential_ref: str | None = None
    network_zone: str | None = None
    owner_login: str | None = None
    enabled: bool | None = None
    status: str | None = None


def _uses_fallback(row: dict) -> bool:
    return (str(row.get('kind') or '') == 'db'
            and not str(row.get('credential_ref') or '').strip()
            and not os.environ.get('OFFICE_DB_READONLY_DSN'))


def _source_out(row) -> dict:
    d = _row(row)
    d['config'] = redact_config(d.get('config') or {})
    d['readonly_warning'] = readonly_fallback_warning() if _uses_fallback(d) else ''
    return d


def _validate_source(data: dict, existing: dict | None = None):
    out = {}
    if 'code' in data:
        code = str(data.get('code') or '').strip()
        if not _SOURCE_CODE_RE.match(code):
            _err(400, 'BAD_SOURCE_CODE', '数据源代码只能是字母/数字/下划线（1~64 位）')
        out['code'] = code
    if 'kind' in data:
        kind = str(data.get('kind') or '').strip()
        if kind not in _KINDS:
            _err(400, 'BAD_SOURCE_KIND', '数据源类型只能是 %s' % '/'.join(_KINDS))
        out['kind'] = kind
    if 'config' in data:
        cfg = data.get('config')
        if not isinstance(cfg, dict):
            _err(400, 'BAD_SOURCE_CONFIG', 'config 必须是对象')
        out['config'] = cfg
    if 'credential_ref' in data:
        ref = str(data.get('credential_ref') or '').strip()
        if ref and (not _CRED_RE.match(ref) or '://' in ref):
            _err(400, 'BAD_CREDENTIAL_REF',
                 'credential_ref 只能是环境变量名/密钥引用名，不能填明文凭证')
        out['credential_ref'] = ref
    if 'status' in data and data.get('status') is not None:
        status = str(data.get('status') or '').strip()
        if status not in _SOURCE_STATUS:
            _err(400, 'BAD_SOURCE_STATUS', '状态只能是 %s' % '/'.join(_SOURCE_STATUS))
        out['status'] = status
    for key in ('name', 'network_zone', 'owner_login'):
        if key in data:
            out[key] = str(data.get(key) or '')
    if 'enabled' in data:
        out['enabled'] = 1 if data.get('enabled') else 0
    return out


def _get_source(source_id: int) -> dict:
    with chat_engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM office.ds_source WHERE id = :i'),
                           {'i': int(source_id)}).mappings().first()
    if not row:
        _err(404, 'SOURCE_NOT_FOUND', '数据源不存在：%s' % source_id)
    return dict(row)


@router.get('/sources', summary='数据源列表')
def sources_list(kind: str | None = None, status: str | None = None,
                 enabled: bool | None = None, q: str | None = None,
                 limit: int = 50, offset: int = 0,
                 actor: CurrentActor = Depends(_admin)):
    limit = max(1, min(int(limit or 50), 100))
    offset = max(0, int(offset or 0))
    where, params = [], {}
    if kind:
        where.append('kind = :kind')
        params['kind'] = kind
    if status:
        where.append('status = :status')
        params['status'] = status
    if enabled is not None:
        where.append('enabled = :en')
        params['en'] = 1 if enabled else 0
    if q:
        where.append('(code ILIKE :q OR name ILIKE :q)')
        params['q'] = '%%%s%%' % q
    wsql = (' WHERE ' + ' AND '.join(where)) if where else ''
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*) FROM office.ds_source' + wsql),
                                 params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT * FROM office.ds_source' + wsql +
            ' ORDER BY id DESC LIMIT :lim OFFSET :off'),
            {**params, 'lim': limit, 'off': offset}).mappings().all()
    items = [_source_out(r) for r in rows]
    warning = readonly_fallback_warning() if any(_uses_fallback(x) for x in items) else ''
    return {'items': items, 'total': total, 'limit': limit, 'offset': offset, 'warning': warning}


@router.post('/sources', summary='新增数据源')
def source_create(body: SourceIn, actor: CurrentActor = Depends(_admin)):
    data = _validate_source(body.model_dump(exclude_unset=True))
    data.setdefault('code', '')
    if not data.get('code'):
        _err(400, 'BAD_SOURCE_CODE', '缺少数据源代码')
    data.setdefault('name', '')
    data.setdefault('kind', 'api')
    data.setdefault('config', {})
    data.setdefault('credential_ref', '')
    data.setdefault('owner_login', actor.username)
    if not data.get('owner_login'):
        data['owner_login'] = actor.username
    data.setdefault('status', 'draft')
    data.setdefault('enabled', 1)
    with chat_engine.begin() as conn:
        exists = conn.execute(text('SELECT 1 FROM office.ds_source WHERE code = :c'),
                              {'c': data['code']}).first()
        if exists:
            _err(409, 'SOURCE_CODE_EXISTS', '数据源代码已存在：%s' % data['code'])
        row = conn.execute(text("""
            INSERT INTO office.ds_source
                (code, name, kind, config, credential_ref, network_zone, owner_login,
                 enabled, status, created_by)
            VALUES (:code, :name, :kind, CAST(:config AS jsonb), :cred, :zone, :owner,
                    :enabled, :status, :by)
            RETURNING *"""), {
            'code': data['code'], 'name': data.get('name', ''), 'kind': data['kind'],
            'config': _jsonb(data.get('config') or {}), 'cred': data.get('credential_ref', ''),
            'zone': data.get('network_zone', ''), 'owner': data.get('owner_login', ''),
            'enabled': data.get('enabled', 1), 'status': data.get('status', 'draft'),
            'by': actor.username,
        }).mappings().first()
    out = _source_out(row)
    _audit('source.create', actor, resource_type='office_ds_source', resource_id=out['id'],
           resource_name=out['code'],
           detail={'kind': out['kind'], 'credential_ref': out['credential_ref']})
    return out


@router.get('/sources/{source_id}', summary='数据源详情')
def source_get(source_id: int, actor: CurrentActor = Depends(_admin)):
    return _source_out(_get_source(source_id))


@router.patch('/sources/{source_id}', summary='修改数据源')
def source_patch(source_id: int, body: SourcePatchIn, actor: CurrentActor = Depends(_admin)):
    current = _get_source(source_id)
    data = _validate_source(body.model_dump(exclude_unset=True), current)
    if not data:
        return _source_out(current)
    sets = ', '.join('%s = :%s' % (k, k) for k in data)
    params = dict(data)
    params['id'] = int(source_id)
    config_val = params.pop('config', None)
    if config_val is not None:
        sets = sets.replace('config = :config', 'config = CAST(:config AS jsonb)')
        params['config'] = _jsonb(config_val)
    with chat_engine.begin() as conn:
        row = conn.execute(text(
            'UPDATE office.ds_source SET ' + sets + ', updated_at = now() '
            'WHERE id = :id RETURNING *'), params).mappings().first()
    out = _source_out(row)
    _audit('source.update', actor, resource_type='office_ds_source', resource_id=int(source_id),
           resource_name=out.get('code') or '',
           detail={'fields': sorted(data.keys())})
    return out


@router.delete('/sources/{source_id}', summary='删除数据源')
def source_delete(source_id: int, actor: CurrentActor = Depends(_admin)):
    current = _get_source(source_id)
    with chat_engine.begin() as conn:
        conn.execute(text('DELETE FROM office.ds_source WHERE id = :i'), {'i': int(source_id)})
    _audit('source.delete', actor, resource_type='office_ds_source', resource_id=int(source_id),
           resource_name=str(current.get('code') or ''), detail={'kind': current.get('kind')})
    return {'ok': True, 'id': int(source_id)}


@router.post('/sources/{source_id}/test', summary='数据源连通测试')
def source_test(source_id: int, actor: CurrentActor = Depends(_admin)):
    source = _get_source(source_id)
    try:
        result = connectors.test_source(source, actor.username)
    except ConnectorError as exc:
        result = {'ok': False, 'message': exc.message, 'elapsed_ms': 0, 'warning': ''}
    except Exception as exc:                            # noqa: BLE001
        result = {'ok': False, 'message': str(exc)[:300], 'elapsed_ms': 0, 'warning': ''}
    ok = bool(result.get('ok'))
    message = str(result.get('message') or '')[:500]
    with chat_engine.begin() as conn:
        conn.execute(text("""
            UPDATE office.ds_source
               SET last_test_at = now(), last_test_ok = :ok, last_test_msg = :msg,
                   updated_at = now()
             WHERE id = :i"""), {'ok': ok, 'msg': message, 'i': int(source_id)})
    warning = result.get('warning') or ''
    _audit('source.test', actor, resource_type='office_ds_source', resource_id=int(source_id),
           resource_name=str(source.get('code') or ''),
           detail={'ok': ok, 'message': message})
    return {'ok': ok, 'message': message, 'elapsed_ms': int(result.get('elapsed_ms') or 0),
            'warning': warning}


@router.post('/sources/{source_id}/introspect', summary='读取源结构并写入数据集/字段草稿')
def source_introspect(source_id: int, actor: CurrentActor = Depends(_admin)):
    source = _get_source(source_id)
    try:
        result = connectors.introspect(source, actor.username)
    except ConnectorError as exc:
        _fk_error(exc)
    except Exception as exc:                            # noqa: BLE001
        _err(500, 'INTROSPECT_FAILED', '读取结构失败：%s' % str(exc)[:300])
    _audit('source.introspect', actor, resource_type='office_ds_source',
           resource_id=int(source_id), resource_name=str(source.get('code') or ''),
           detail={'created': result.get('created'), 'existing': result.get('existing')})
    return {**result, 'source_id': int(source_id)}


# ══════════════════════════════════════════════════════════════════════
#  接入包草案生成（AC-63 / FIX-AC63）
# ══════════════════════════════════════════════════════════════════════

_ACCESS_PACK_LABELS = {
    'id': 'ID',
    'county_company_id': '县公司ID', 'county_company_name': '县公司名称',
    'county_id': '县公司ID', 'county_name': '县公司名称', 'unit_id': '县公司ID',
    'power_station_id': '供电所ID', 'power_station_name': '供电所名称',
    'station_id': '供电所ID', 'station_name': '供电所名称',
    'power_company_id': '供电所ID', 'power_company_name': '供电所名称',
    'company_id': '供电所ID',
    'power_area_id': '台区ID', 'power_area_name': '台区名称',
    'area_id': '台区ID', 'area_name': '台区名称', 'taiqu_id': '台区ID',
    'employee_id': '员工ID', 'employee_name': '员工姓名', 'user_id': '用户ID',
    'project_id': '项目ID', 'project_name': '项目名称',
    'year': '年度', 'stat_year': '统计年度', 'period_key': '期间',
    'work_status': '工单状态', 'work_code': '工单编号', 'work_name': '工单名称',
    'total_budget': '工单预算', 'budget_amount': '预算金额', 'budget_total': '预算总额',
    'create_time': '创建时间', 'update_time': '更新时间',
    'create_name': '创建人', 'update_name': '更新人',
    'deleted_flag': '删除标志', 'remark': '备注', 'description': '说明',
    'phone': '手机号', 'name': '名称', 'code': '编码', 'status': '状态', 'type': '类型',
    'is_approved': '是否审批', 'actual_start_time': '实际开始时间',
    'actual_end_time': '实际结束时间', 'current_node_name': '当前节点',
    'project_type_code': '项目类型编码', 'profession_code': '专业编码',
    'defect_type_code': '缺陷类型编码',
}
_ACCESS_PACK_SAMPLE_LIMIT = 100
_ACCESS_PACK_OBJECT_VALUES_PER_FIELD = 50
_ACCESS_PACK_SIMPLE_AGG_RE = re.compile(
    r'^\s*(sum|count|avg|min|max)\s*\(\s*(\*|[A-Za-z_][A-Za-z0-9_]*)\s*\)\s*$', re.I)


def _access_pack_object_pattern(name: str):
    """已知列名模式 → mapped_object_type/mapped_object_field 与对象映射草案线索。"""
    n = str(name or '').strip().lower()
    if n in ('county_company_id', 'county_id', 'unit_id'):
        return {'object_type': 'org', 'mapped_object_field': '县', 'canonical_key': 'county',
                'canonical_name': '县公司',
                'name_fields': ('county_company_name', 'county_name')}
    if n in ('power_station_id', 'station_id', 'power_company_id', 'company_id'):
        return {'object_type': 'org', 'mapped_object_field': '所', 'canonical_key': 'station',
                'canonical_name': '供电所',
                'name_fields': ('power_station_name', 'station_name', 'power_company_name')}
    if n in ('power_area_id', 'area_id', 'taiqu_id'):
        return {'object_type': 'taiqu', 'mapped_object_field': 'id', 'canonical_key': 'taiqu',
                'canonical_name': '台区',
                'name_fields': ('power_area_name', 'area_name', 'taiqu_name')}
    if n in ('employee_id', 'user_id', 'person_id'):
        return {'object_type': 'person', 'mapped_object_field': 'id', 'canonical_key': 'person',
                'canonical_name': '人员',
                'name_fields': ('employee_name', 'actual_name', 'user_name', 'name')}
    if n == 'project_id':
        return {'object_type': 'project', 'mapped_object_field': 'id',
                'canonical_key': 'project', 'canonical_name': '项目',
                'name_fields': ('project_name', 'name')}
    if n in ('year', 'stat_year', 'period_key') or n.endswith('_year'):
        return {'object_type': 'time', 'mapped_object_field': n, 'time': True}
    if n in ('create_time', 'created_at', 'create_at', 'update_time', 'updated_at',
             'update_at') or n.endswith('_time') or n.endswith('_date') or n.endswith('_at'):
        return {'object_type': 'time', 'mapped_object_field': n, 'time': True}
    m = re.match(r'^([a-z][a-z0-9_]*)_id$', n)
    if m:
        prefix = m.group(1)[:32]
        return {'object_type': prefix, 'mapped_object_field': 'id',
                'canonical_key': prefix, 'canonical_name': prefix,
                'name_fields': (prefix + '_name', 'name')}
    return None


def _access_pack_field_changes(f: dict) -> dict:
    name = str(f.get('source_name') or '')
    low = name.lower()
    changes: dict = {}
    cur_dn = str(f.get('display_name') or '').strip()
    label = _ACCESS_PACK_LABELS.get(low)
    if label and (not cur_dn or cur_dn == name):
        changes['display_name'] = label
    cur_role = str(f.get('semantic_role') or '').strip()
    guessed = guess_role(name, str(f.get('dtype') or ''), bool(f.get('pk')))
    if not cur_role or (cur_role == 'text' and guessed != 'text'):
        changes['semantic_role'] = guessed
    if str(f.get('sensitive_level') or 'none') == 'none':
        sens = guess_sensitive(name)
        if sens is None:
            changes['sensitive_level'] = 'secret'
            changes['mask_rule'] = 'hide'
        elif sens[0] != 'none':
            changes['sensitive_level'] = sens[0]
            changes['mask_rule'] = sens[1]
    if not str(f.get('mapped_object_type') or '').strip():
        pat = _access_pack_object_pattern(name)
        if pat:
            changes['mapped_object_type'] = pat['object_type']
            changes['mapped_object_field'] = pat['mapped_object_field']
    return changes


def _access_pack_metric_code(dataset_code: str, field_name: str) -> str:
    base = ('%s__%s_sum' % (dataset_code, field_name)).lower()
    if len(base) <= 64:
        return base
    digest = hashlib.sha1(base.encode('utf-8')).hexdigest()[:10]
    return base[:53] + '_' + digest


def _access_pack_time_field(fields: list[dict]) -> str:
    by_name = {str(f.get('source_name')): f for f in fields}
    for cand in ('year', 'stat_year', 'period_key', 'create_time', 'update_time',
                 'stat_date', 'date'):
        f = by_name.get(cand)
        if f and f.get('sensitive_level') != 'secret':
            return cand
    for f in fields:
        if str(f.get('semantic_role') or '') == 'time' \
                and f.get('sensitive_level') != 'secret':
            return str(f.get('source_name') or '')
    return ''


def _access_pack_dimensions(fields: list[dict]) -> list[str]:
    out = []
    for f in fields:
        if f.get('sensitive_level') == 'secret':
            continue
        if str(f.get('semantic_role') or '') not in ('dimension', 'time'):
            continue
        name = str(f.get('source_name') or '')
        if name and _FIELD_RE.match(name) and name not in out:
            out.append(name)
        if len(out) >= 40:
            break
    return out


def _draft_expected_value(actor, metric: dict, version: dict, year: int):
    """按真实数据计算验收期望值；算不了返回 (None, params, 原因)，不编造。"""
    code = str(metric.get('code') or '')
    time_field = str(version.get('time_field') or '')
    params = {'metric_code': code}
    if time_field:
        params['period'] = str(year)
    snap_def, snap_ver = office_semantic._snapshot_match_metric(code)
    if snap_def and snap_ver and int(snap_ver.get('id') or 0) == int(version.get('id') or 0):
        try:
            res = office_semantic.query(actor, params)
        except SemanticError as exc:
            return None, params, '语义查询失败：%s %s' % (exc.code, exc.message)
        if isinstance(res, dict) and res.get('status') == 'ok':
            rows = res.get('rows') or []
            cols = res.get('columns') or []
            if rows and cols and rows[0].get(cols[-1]) is not None:
                return office_semantic._json_value(rows[0].get(cols[-1])), params, 'semantic'
            return None, params, '无数据'
        return None, params, '未发布/未配置口径'

    formula = str(version.get('formula') or '')
    m = _ACCESS_PACK_SIMPLE_AGG_RE.match(formula)
    if not m:
        return None, params, '公式无法自动计算（%s），待管理员填写' % formula[:60]
    agg, fld = m.group(1).lower(), m.group(2)
    refs = version.get('source_refs') if isinstance(version.get('source_refs'), list) else []
    fact = None
    for ref in refs:
        if isinstance(ref, dict) and str(ref.get('role') or '').lower() in ('fact', 'main', 'base'):
            fact = ref
            break
    if fact is None and refs and isinstance(refs[0], dict):
        fact = refs[0]
    if not fact or fact.get('dataset_id') is None:
        return None, params, '指标来源数据集未登记'
    try:
        ds_id = int(fact.get('dataset_id'))
    except (TypeError, ValueError):
        return None, params, '指标来源数据集 id 不合法'
    bundle = office_semantic._live_dataset(ds_id, active_only=False)
    if not bundle:
        return None, params, '数据集未登记或已停用'
    ds = bundle.get('dataset') or {}
    fields = bundle.get('fields') or []
    by_name = {str(f.get('source_name')): f for f in fields}
    if fld != '*':
        meta = by_name.get(fld)
        if not meta:
            return None, params, '公式字段不在字段白名单：%s' % fld
        if meta.get('sensitive_level') == 'secret':
            return None, params, '公式字段为 secret，不能取数'
    filters: list[dict] = []
    if time_field:
        meta = by_name.get(time_field)
        if not meta:
            return None, params, '时间字段不在字段白名单：%s' % time_field
        if office_semantic._is_year_field(meta):
            filters.append({'field': time_field, 'op': '=',
                            'value': office_semantic._year_value(meta, int(year))})
        else:
            try:
                _, start, end = office_semantic._period_bounds(str(year))
            except SemanticError as exc:
                return None, params, exc.message
            filters.append({'field': time_field, 'op': '>=', 'value': start})
            filters.append({'field': time_field, 'op': '<', 'value': end})
    sel_fields = None
    if fld != '*':
        sel_fields = [fld]
    else:
        for f in fields:
            if f.get('pk') and f.get('sensitive_level') != 'secret':
                sel_fields = [str(f.get('source_name') or '')]
                break
        if sel_fields is None:
            for f in fields:
                if f.get('sensitive_level') != 'secret' and f.get('source_name'):
                    sel_fields = [str(f.get('source_name'))]
                    break
        if sel_fields is None:
            return None, params, '数据集没有可用字段'
    from app.office import rules as office_rules

    try:
        fetched = office_rules.fetch_dataset_rows(
            actor, str(ds.get('code') or ''), fields=sel_fields, filters=filters,
            limit=office_semantic.HARD_ROW_LIMIT, bundle=bundle)
    except office_rules.RuleEvalError as exc:
        return None, params, '取数失败：%s %s' % (exc.code, exc.message)
    except Exception as exc:                            # noqa: BLE001 - 自动算值失败如实待填
        return None, params, '取数失败：%s' % str(exc)[:160]
    rows = fetched.get('rows') or []
    if len(rows) >= office_semantic.HARD_ROW_LIMIT:
        return None, params, '行数达到上限 %d，无法保证自动计算精确' % office_semantic.HARD_ROW_LIMIT
    if fld == '*':
        vals = []
    else:
        vals = [row.get(fld) for row in rows if row.get(fld) is not None]
    if agg == 'count':
        value = len(rows) if fld == '*' else len(vals)
    elif not vals:
        return None, params, '无数据'
    else:
        decs = []
        for v in vals:
            try:
                decs.append(Decimal(str(v)))
            except Exception:                           # noqa: BLE001
                return None, params, '字段值不是数值：%s' % fld
        if agg == 'sum':
            value = sum(decs, Decimal(0))
        elif agg == 'avg':
            value = sum(decs, Decimal(0)) / len(decs)
        elif agg == 'min':
            value = min(decs)
        elif agg == 'max':
            value = max(decs)
        else:
            return None, params, '聚合不支持：%s' % agg
    return office_semantic._json_value(value), params, 'dataset_live'


@router.post('/sources/{source_id}/draft-access-pack',
             summary='按已读结构生成接入包草案（字段/对象映射/指标/验收问题）')
def source_draft_access_pack(source_id: int, actor: CurrentActor = Depends(_admin)):
    source = _get_source(source_id)
    with chat_engine.connect() as conn:
        ds_rows = conn.execute(text(
            'SELECT * FROM office.ds_dataset WHERE source_id = :s ORDER BY id'),
            {'s': int(source_id)}).mappings().all()
    datasets = [dict(r) for r in ds_rows]
    result = {
        'source_id': int(source_id),
        'source_code': str(source.get('code') or ''),
        'datasets': [{'id': int(d['id']), 'code': d.get('code'), 'name': d.get('name') or '',
                      'kind': d.get('kind'), 'status': d.get('status')} for d in datasets],
        'fields': {'updated': [], 'unchanged': 0},
        'created': {'object_maps': [], 'metrics': [], 'acceptance_questions': []},
        'skipped': {'object_maps': [], 'metrics': [], 'acceptance_questions': []},
        'notes': [],
    }
    if not datasets:
        result['notes'].append(
            '该数据源暂无已登记数据集，请先调用 /sources/{id}/introspect 读结构或登记数据集')
        _audit('source.draft_access_pack', actor, resource_type='office_ds_source',
               resource_id=int(source_id), resource_name=str(source.get('code') or ''),
               detail={'datasets': 0})
        return result

    fields_by_ds: dict[int, list[dict]] = {}
    for ds in datasets:
        ds_id = int(ds['id'])
        fields = _dataset_fields(ds_id)
        fields_by_ds[ds_id] = fields
        with chat_engine.begin() as conn:
            for f in fields:
                changes = _access_pack_field_changes(f)
                if not changes:
                    result['fields']['unchanged'] += 1
                    continue
                merged = dict(f)
                merged.update(changes)
                conn.execute(text("""
                    UPDATE office.ds_field
                       SET display_name = :dn, semantic_role = :sr, sensitive_level = :sl,
                           mask_rule = :mr, mapped_object_type = :mot,
                           mapped_object_field = :mof, updated_at = now()
                     WHERE id = :i"""), {
                    'dn': str(merged.get('display_name') or ''),
                    'sr': str(merged.get('semantic_role') or 'text'),
                    'sl': str(merged.get('sensitive_level') or 'none'),
                    'mr': str(merged.get('mask_rule') or 'none'),
                    'mot': str(merged.get('mapped_object_type') or ''),
                    'mof': str(merged.get('mapped_object_field') or ''),
                    'i': int(f['id']),
                })
                f.update(changes)
                result['fields']['updated'].append({
                    'dataset_id': ds_id, 'dataset_code': ds.get('code'),
                    'source_name': f.get('source_name'), 'changes': changes})

    # 对象映射草案（按样例真实值，只对 org/taiqu/person/project 等对象）
    for ds in datasets:
        ds_id = int(ds['id'])
        fields = fields_by_ds[ds_id]
        mapped_fields = []
        for f in fields:
            fname = str(f.get('source_name') or '')
            pat = _access_pack_object_pattern(fname)
            if not pat or pat.get('time'):
                continue
            if str(f.get('mapped_object_type') or '') != pat['object_type'] \
                    or str(f.get('mapped_object_field') or '') != pat['mapped_object_field']:
                continue
            mapped_fields.append((f, pat))
        if not mapped_fields:
            continue
        sample_rows = None
        sample_error = ''
        try:
            fetched = connectors.sample_rows(source, ds, fields,
                                             _ACCESS_PACK_SAMPLE_LIMIT, actor.username)
            sample_rows = fetched.get('rows') or []
        except Exception as exc:                        # noqa: BLE001 - 样例失败如实跳过
            sample_error = str(getattr(exc, 'message', '') or exc)[:200]
        if sample_rows is None:
            for f, pat in mapped_fields:
                result['skipped']['object_maps'].append({
                    'object_type': pat['object_type'], 'dataset_id': ds_id,
                    'dataset_code': ds.get('code'),
                    'source_field': f.get('source_name'), 'reason': 'sample_failed',
                    'message': sample_error})
            result['notes'].append('数据集 %s 样例读取失败，未生成对象映射草案：%s'
                                   % (ds.get('code'), sample_error))
            continue
        with chat_engine.begin() as conn:
            for f, pat in mapped_fields:
                fname = str(f.get('source_name') or '')
                base_item = {'object_type': pat['object_type'], 'dataset_id': ds_id,
                             'dataset_code': ds.get('code'), 'source_field': fname}
                pairs, seen = [], set()
                truncated = False
                for row in sample_rows:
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
                    if len(pairs) >= _ACCESS_PACK_OBJECT_VALUES_PER_FIELD:
                        truncated = True
                        break
                if not pairs:
                    result['skipped']['object_maps'].append(
                        {**base_item, 'reason': 'no_sample_values'})
                    continue
                for sv, cname in pairs:
                    row_id = conn.execute(text("""
                        INSERT INTO office.ds_object_map
                            (object_type, source_dataset_id, source_field, source_value,
                             canonical_key, canonical_name, owner_login, note)
                        VALUES (:ot, :sid, :sf, :sv, :ck, :cn, :owner, :note)
                        ON CONFLICT DO NOTHING RETURNING id"""), {
                        'ot': pat['object_type'], 'sid': ds_id, 'sf': fname, 'sv': sv,
                        'ck': sv, 'cn': cname,
                        'owner': source.get('owner_login') or actor.username,
                        'note': '接入包草案：来自样例数据，待管理员核对',
                    }).scalar()
                    item = {**base_item, 'source_value': sv, 'canonical_key': sv,
                            'canonical_name': cname}
                    if row_id is None:
                        result['skipped']['object_maps'].append({**item, 'reason': 'exists'})
                    else:
                        result['created']['object_maps'].append({**item, 'id': int(row_id)})
                if truncated:
                    result['notes'].append(
                        '数据集 %s 字段 %s 的样例值超过 %d 个，仅生成前 %d 个对象映射草案'
                        % (ds.get('code'), fname, _ACCESS_PACK_OBJECT_VALUES_PER_FIELD,
                           _ACCESS_PACK_OBJECT_VALUES_PER_FIELD))

    # 指标口径草案（measure 数值字段 → sum 指标，draft；不确认不发布）
    non_db_metric_codes: list[str] = []
    for ds in datasets:
        ds_id = int(ds['id'])
        ds_code = str(ds.get('code') or '')
        fields = fields_by_ds[ds_id]
        time_field = _access_pack_time_field(fields)
        dims = _access_pack_dimensions(fields)
        for f in fields:
            fname = str(f.get('source_name') or '')
            if str(f.get('semantic_role') or '') != 'measure':
                continue
            if str(f.get('dtype') or '') not in ('int', 'number'):
                continue
            code = _access_pack_metric_code(ds_code, fname)
            item = {'code': code, 'dataset_id': ds_id, 'dataset_code': ds_code,
                    'field': fname}
            if not _FIELD_RE.match(fname) or not _METRIC_CODE_RE.match(code):
                item['reason'] = 'bad_identifier'
                result['skipped']['metrics'].append(item)
                continue
            if str(f.get('sensitive_level') or '') == 'secret':
                item['reason'] = 'secret_field'
                result['skipped']['metrics'].append(item)
                continue
            formula = 'sum(%s)' % fname
            name = str(f.get('display_name') or fname) + '合计'
            with chat_engine.begin() as conn:
                exists = conn.execute(text(
                    'SELECT id FROM office.metric_def WHERE code = :c'),
                    {'c': code}).scalar()
                if exists is not None:
                    item['reason'] = 'metric_exists'
                    item['metric_id'] = int(exists)
                    result['skipped']['metrics'].append(item)
                    continue
                owner = source.get('owner_login') or actor.username
                mid = int(conn.execute(text("""
                    INSERT INTO office.metric_def
                        (code, name, category, definition, owner_login, status, created_by)
                    VALUES (:c, :n, :cat, :d, :o, 'draft', :by)
                    RETURNING id"""), {
                    'c': code, 'n': name[:120],
                    'cat': str(ds.get('name') or ds_code)[:64],
                    'd': '接入包草案：%s（%s.%s）的合计；待业务责任人确认'
                         % (str(f.get('display_name') or fname), ds_code, fname),
                    'o': owner, 'by': actor.username,
                }).scalar())
                vid = int(conn.execute(text("""
                    INSERT INTO office.metric_version
                        (metric_id, version_no, status, formula, source_refs, dimensions,
                         filters, time_field, org_field, unit, frequency, synonyms,
                         owner_login, effective_from, change_note)
                    VALUES (:m, 1, 'draft', :f, CAST(:refs AS jsonb), CAST(:dims AS jsonb),
                            '[]'::jsonb, :tf, '', '', :freq, '[]'::jsonb, :owner, NULL, :note)
                    RETURNING id"""), {
                    'm': mid, 'f': formula,
                    'refs': _jsonb([{'dataset_id': ds_id, 'role': 'fact'}]),
                    'dims': _jsonb(dims), 'tf': time_field,
                    'freq': 'year' if time_field and time_field.lower().endswith('year') else '',
                    'owner': owner,
                    'note': '接入包草案：自动生成，待确认',
                }).scalar())
            result['created']['metrics'].append({
                'id': mid, 'version_id': vid, 'code': code, 'name': name,
                'dataset_id': ds_id, 'dataset_code': ds_code, 'field': fname,
                'formula': formula, 'status': 'draft'})
            if str(ds.get('kind') or '') not in ('db_table', 'db_view'):
                non_db_metric_codes.append(code)
    if non_db_metric_codes:
        result['notes'].append(
            '指标聚合查询目前仅支持 db_table/db_view；以下非 db 数据集的指标草稿暂不可查询：%s'
            % ','.join(non_db_metric_codes))

    # 验收问题草案（这些/已登记指标；可按真实数据算的给真值，算不了的明确待填）
    ds_ids = [int(d['id']) for d in datasets]
    metric_rows: list[dict] = []
    if ds_ids:
        conds, params = [], {}
        for i, did in enumerate(ds_ids):
            conds.append('v.source_refs @> CAST(:ref%d AS jsonb)' % i)
            params['ref%d' % i] = _jsonb([{'dataset_id': did}])
        with chat_engine.connect() as conn:
            metric_rows = [dict(r) for r in conn.execute(text(
                'SELECT DISTINCT m.id, m.code, m.name FROM office.metric_def m '
                'JOIN office.metric_version v ON v.metric_id = m.id WHERE '
                + ' OR '.join(conds) + ' ORDER BY m.id'), params).mappings().all()]
    year = dt.date.today().year
    for metric in metric_rows:
        mid = int(metric['id'])
        with chat_engine.connect() as conn:
            version_row = conn.execute(text(
                'SELECT * FROM office.metric_version WHERE metric_id = :m '
                'ORDER BY version_no DESC, id DESC LIMIT 1'), {'m': mid}).mappings().first()
            existing_q = conn.execute(text(
                "SELECT id FROM office.acceptance_question WHERE scope_type = 'metric' "
                'AND scope_id = :m ORDER BY id LIMIT 1'), {'m': mid}).scalar()
        base_item = {'metric_id': mid, 'metric_code': metric.get('code')}
        if version_row is None:
            base_item['reason'] = 'metric_no_version'
            result['skipped']['acceptance_questions'].append(base_item)
            continue
        if existing_q is not None:
            base_item.update({'reason': 'acceptance_exists',
                              'existing_question_id': int(existing_q)})
            result['skipped']['acceptance_questions'].append(base_item)
            continue
        version = dict(version_row)
        time_field = str(version.get('time_field') or '')
        mname = str(metric.get('name') or metric.get('code') or '')
        question = (('%d 年「%s」是多少？' % (year, mname)) if time_field
                    else ('「%s」是多少？' % mname))
        value, query_params, why = _draft_expected_value(actor, metric, version, year)
        if value is None:
            expected = {'query': query_params, 'pending': True,
                        'note': '待管理员填写期望值：%s' % why}
        else:
            expected = {'query': query_params, 'expect': {'value': value},
                        'computed_by': why, 'pending': False}
        with chat_engine.begin() as conn:
            qid = int(conn.execute(text("""
                INSERT INTO office.acceptance_question
                    (scope_type, scope_id, question, expected, enabled, owner_login)
                VALUES ('metric', :sid, :q, CAST(:exp AS jsonb), 1, :owner)
                RETURNING id"""), {
                'sid': mid, 'q': question, 'exp': _jsonb(expected),
                'owner': source.get('owner_login') or actor.username,
            }).scalar())
        result['created']['acceptance_questions'].append({
            'id': qid, 'metric_id': mid, 'metric_code': metric.get('code'),
            'question': question, 'expected': expected,
            'pending': bool(expected.get('pending'))})

    _audit('source.draft_access_pack', actor, resource_type='office_ds_source',
           resource_id=int(source_id), resource_name=str(source.get('code') or ''),
           detail={'datasets': len(datasets),
                   'fields_updated': len(result['fields']['updated']),
                   'object_maps_created': len(result['created']['object_maps']),
                   'metrics_created': len(result['created']['metrics']),
                   'acceptance_created': len(result['created']['acceptance_questions'])})
    return result


# ══════════════════════════════════════════════════════════════════════
#  数据集 / 字段
# ══════════════════════════════════════════════════════════════════════

class DatasetIn(BaseModel):
    source_id: int
    code: str
    name: str = ''
    kind: str = 'db_view'
    locator: dict = Field(default_factory=dict)
    payload_schema: dict = Field(default_factory=dict)
    default_scope: dict | None = None
    owner_login: str = ''
    enabled: bool = True
    status: str | None = None


class DatasetPatchIn(BaseModel):
    name: str | None = None
    kind: str | None = None
    locator: dict | None = None
    payload_schema: dict | None = None
    default_scope: dict | None = None
    owner_login: str | None = None
    enabled: bool | None = None
    status: str | None = None


def _validate_locator(kind: str, locator) -> dict:
    if not isinstance(locator, dict):
        _err(400, 'BAD_LOCATOR', 'locator 必须是对象')
    if kind in ('db_view', 'db_table'):
        schema = str(locator.get('schema') or '').strip()
        table = str(locator.get('view_or_table') or '').strip()
        if not _FIELD_RE.match(schema) or not _FIELD_RE.match(table):
            _err(400, 'BAD_LOCATOR', 'db 数据集 locator 需为 {schema, view_or_table}（字母数字下划线）')
        return {'schema': schema, 'view_or_table': table}
    if kind == 'api':
        method = str(locator.get('method') or 'GET').strip().upper()
        if method != 'GET':
            _err(400, 'BAD_LOCATOR', 'api 数据集只允许只读 GET')
        path = str(locator.get('path') or '').strip()
        if not path.startswith('/') or path.startswith('//') or '..' in path \
                or '://' in path or '\\' in path:
            _err(400, 'BAD_LOCATOR', 'api 数据集 locator.path 必须是以 / 开头的相对路径')
        out = {'method': 'GET', 'path': path}
        if isinstance(locator.get('params'), dict):
            out['params'] = locator['params']
        return out
    if kind == 'file_sheet':
        fname = str(locator.get('file') or '').strip()
        if not fname or fname in ('.', '..') or re.search(r'[\\/:*?"<>|]', fname):
            _err(400, 'BAD_LOCATOR', 'file 数据集 locator.file 只能是文件名（不含路径）')
        sheet = locator.get('sheet')
        if sheet is not None and not isinstance(sheet, str):
            _err(400, 'BAD_LOCATOR', 'file 数据集 locator.sheet 必须是字符串')
        return {'file': fname, 'sheet': sheet or ''}
    _err(400, 'BAD_DATASET_KIND', '数据集类型只能是 %s' % '/'.join(_DATASET_KINDS))


def _kind_compatible(source_kind: str, dataset_kind: str) -> bool:
    if dataset_kind in ('db_view', 'db_table'):
        return source_kind == 'db'
    return source_kind == dataset_kind


def _get_dataset(dataset_id: int) -> dict:
    with chat_engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM office.ds_dataset WHERE id = :i'),
                           {'i': int(dataset_id)}).mappings().first()
    if not row:
        _err(404, 'DATASET_NOT_FOUND', '数据集不存在：%s' % dataset_id)
    return dict(row)


def _dataset_fields(dataset_id: int) -> list[dict]:
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            'SELECT * FROM office.ds_field WHERE dataset_id = :i ORDER BY sort_no, id'),
            {'i': int(dataset_id)}).mappings().all()
    return [dict(r) for r in rows]


@router.get('/datasets', summary='数据集列表')
def datasets_list(source_id: int | None = None, kind: str | None = None,
                  status: str | None = None, enabled: bool | None = None,
                  q: str | None = None, limit: int = 50, offset: int = 0,
                  actor: CurrentActor = Depends(_admin)):
    limit = max(1, min(int(limit or 50), 100))
    offset = max(0, int(offset or 0))
    where, params = [], {}
    if source_id is not None:
        where.append('d.source_id = :sid')
        params['sid'] = int(source_id)
    if kind:
        where.append('d.kind = :kind')
        params['kind'] = kind
    if status:
        where.append('d.status = :status')
        params['status'] = status
    if enabled is not None:
        where.append('d.enabled = :en')
        params['en'] = 1 if enabled else 0
    if q:
        where.append('(d.code ILIKE :q OR d.name ILIKE :q)')
        params['q'] = '%%%s%%' % q
    wsql = (' WHERE ' + ' AND '.join(where)) if where else ''
    base = ' FROM office.ds_dataset d JOIN office.ds_source s ON s.id = d.source_id'
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*) ' + base + wsql), params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT d.*, s.code AS source_code, s.kind AS source_kind, s.name AS source_name '
            + base + wsql + ' ORDER BY d.id DESC LIMIT :lim OFFSET :off'),
            {**params, 'lim': limit, 'off': offset}).mappings().all()
    return {'items': [_row(r) for r in rows], 'total': total, 'limit': limit, 'offset': offset}


@router.post('/datasets', summary='新增数据集')
def dataset_create(body: DatasetIn, actor: CurrentActor = Depends(_admin)):
    source = _get_source(body.source_id)
    code = str(body.code or '').strip()
    if not _DATASET_CODE_RE.match(code):
        _err(400, 'BAD_DATASET_CODE', '数据集编码只能是字母/数字/下划线/短横线（1~64 位）')
    kind = str(body.kind or 'db_view')
    if kind not in _DATASET_KINDS:
        _err(400, 'BAD_DATASET_KIND', '数据集类型只能是 %s' % '/'.join(_DATASET_KINDS))
    if not _kind_compatible(str(source.get('kind')), kind):
        _err(400, 'BAD_DATASET_KIND', '数据集类型 %s 与数据源类型 %s 不匹配' % (kind, source.get('kind')))
    locator = _validate_locator(kind, body.locator)
    status = str(body.status or 'draft')
    if status not in _DATASET_STATUS:
        _err(400, 'BAD_DATASET_STATUS', '状态只能是 %s' % '/'.join(_DATASET_STATUS))
    with chat_engine.begin() as conn:
        exists = conn.execute(text('SELECT 1 FROM office.ds_dataset WHERE code = :c'),
                              {'c': code}).first()
        if exists:
            _err(409, 'DATASET_CODE_EXISTS', '数据集编码已存在：%s' % code)
        row = conn.execute(text("""
            INSERT INTO office.ds_dataset
                (source_id, code, name, kind, locator, payload_schema, default_scope,
                 owner_login, enabled, status)
            VALUES (:sid, :code, :name, :kind, CAST(:loc AS jsonb), CAST(:ps AS jsonb),
                    CAST(:ds AS jsonb), :owner, :enabled, :status)
            RETURNING *"""), {
            'sid': int(source['id']), 'code': code, 'name': body.name or '', 'kind': kind,
            'loc': _jsonb(locator), 'ps': _jsonb(body.payload_schema or {}),
            'ds': (_jsonb(body.default_scope) if body.default_scope is not None else None),
            'owner': body.owner_login or actor.username,
            'enabled': 1 if body.enabled else 0, 'status': status,
        }).mappings().first()
    out = _row(row)
    _audit('dataset.create', actor, resource_type='office_ds_dataset', resource_id=out['id'],
           resource_name=code, detail={'source_id': int(source['id']), 'kind': kind})
    return out


@router.get('/datasets/{dataset_id}', summary='数据集详情（含字段）')
def dataset_get(dataset_id: int, actor: CurrentActor = Depends(_admin)):
    ds = _get_dataset(dataset_id)
    source = _get_source(int(ds['source_id']))
    return {**ds, 'fields': _dataset_fields(dataset_id),
            'source': {'id': source['id'], 'code': source['code'], 'name': source['name'],
                       'kind': source['kind'], 'status': source['status']}}


@router.patch('/datasets/{dataset_id}', summary='修改数据集')
def dataset_patch(dataset_id: int, body: DatasetPatchIn, actor: CurrentActor = Depends(_admin)):
    ds = _get_dataset(dataset_id)
    data = body.model_dump(exclude_unset=True)
    if not data:
        return ds
    source = _get_source(int(ds['source_id']))
    if 'kind' in data:
        if data['kind'] not in _DATASET_KINDS:
            _err(400, 'BAD_DATASET_KIND', '数据集类型只能是 %s' % '/'.join(_DATASET_KINDS))
        if not _kind_compatible(str(source.get('kind')), data['kind']):
            _err(400, 'BAD_DATASET_KIND', '数据集类型与数据源类型不匹配')
    kind = data.get('kind') or ds.get('kind')
    if 'locator' in data:
        data['locator'] = _validate_locator(kind, data['locator'])
    if 'status' in data and data['status'] not in _DATASET_STATUS:
        _err(400, 'BAD_DATASET_STATUS', '状态只能是 %s' % '/'.join(_DATASET_STATUS))
    if 'enabled' in data:
        data['enabled'] = 1 if data['enabled'] else 0
    sets, params = [], {}
    for key in ('name', 'kind', 'locator', 'payload_schema', 'default_scope', 'owner_login',
                'enabled', 'status'):
        if key not in data:
            continue
        val = data[key]
        if key in ('locator', 'payload_schema', 'default_scope'):
            sets.append('%s = CAST(:%s AS jsonb)' % (key, key))
            params[key] = _jsonb(val) if val is not None else None
        else:
            sets.append('%s = :%s' % (key, key))
            params[key] = val
    params['id'] = int(dataset_id)
    with chat_engine.begin() as conn:
        row = conn.execute(text(
            'UPDATE office.ds_dataset SET ' + ', '.join(sets) +
            ', updated_at = now() WHERE id = :id RETURNING *'), params).mappings().first()
    out = _row(row)
    _audit('dataset.update', actor, resource_type='office_ds_dataset', resource_id=int(dataset_id),
           resource_name=str(out.get('code') or ''), detail={'fields': sorted(data.keys())})
    return out


class FieldIn(BaseModel):
    source_name: str
    display_name: str = ''
    dtype: str = ''
    semantic_role: str = 'text'
    unit: str = ''
    nullable: bool = True
    pk: bool = False
    watermark: bool = False
    mapped_object_type: str = ''
    mapped_object_field: str = ''
    sensitive_level: str = 'none'
    mask_rule: str = 'none'
    description: str = ''
    sort_no: int | None = None


class FieldsIn(BaseModel):
    fields: list[FieldIn] = Field(default_factory=list)


def _mask_rules() -> set:
    return set(office_policy.MASK_RULES) | set(office_policy.MASK_RULE_ALIASES) | {'none'}


@router.get('/datasets/{dataset_id}/fields', summary='字段列表')
def fields_list(dataset_id: int, actor: CurrentActor = Depends(_admin)):
    _get_dataset(dataset_id)
    return {'items': _dataset_fields(dataset_id), 'total': len(_dataset_fields(dataset_id))}


@router.post('/datasets/{dataset_id}/fields', summary='保存字段（有则改、无则增）')
def fields_save(dataset_id: int, body: FieldsIn | list[FieldIn] = Body(...),
                actor: CurrentActor = Depends(_admin)):
    _get_dataset(dataset_id)
    items = body.fields if isinstance(body, FieldsIn) else body
    if not items:
        _err(400, 'BAD_FIELDS', '没有要保存的字段')
    saved = []
    with chat_engine.begin() as conn:
        for idx, f in enumerate(items):
            obj = f.model_dump() if hasattr(f, 'model_dump') else dict(f)
            name = str(obj.get('source_name') or '').strip()
            if not _FIELD_RE.match(name):
                _err(400, 'BAD_FIELD_NAME', '字段名只能是字母/数字/下划线：%s' % name)
            role = str(obj.get('semantic_role') or 'text')
            if role not in _SEMANTIC_ROLES:
                _err(400, 'BAD_SEMANTIC_ROLE', 'semantic_role 只能是 %s' % '/'.join(_SEMANTIC_ROLES))
            level = str(obj.get('sensitive_level') or 'none')
            if level not in _SENSITIVE:
                _err(400, 'BAD_SENSITIVE_LEVEL', 'sensitive_level 只能是 %s' % '/'.join(_SENSITIVE))
            mask = str(obj.get('mask_rule') or 'none').lower()
            if mask not in _mask_rules():
                _err(400, 'BAD_MASK_RULE', 'mask_rule 不支持：%s' % mask)
            row = conn.execute(text("""
                INSERT INTO office.ds_field
                    (dataset_id, source_name, display_name, dtype, semantic_role, unit,
                     nullable, pk, watermark, mapped_object_type, mapped_object_field,
                     sensitive_level, mask_rule, description, sort_no)
                VALUES (:did, :sn, :dn, :dt, :sr, :unit, :nullable, :pk, :wm, :mot, :mof,
                        :sl, :mr, :des, :sort)
                ON CONFLICT (dataset_id, source_name) DO UPDATE SET
                    display_name = EXCLUDED.display_name, dtype = EXCLUDED.dtype,
                    semantic_role = EXCLUDED.semantic_role, unit = EXCLUDED.unit,
                    nullable = EXCLUDED.nullable, pk = EXCLUDED.pk,
                    watermark = EXCLUDED.watermark,
                    mapped_object_type = EXCLUDED.mapped_object_type,
                    mapped_object_field = EXCLUDED.mapped_object_field,
                    sensitive_level = EXCLUDED.sensitive_level,
                    mask_rule = EXCLUDED.mask_rule, description = EXCLUDED.description,
                    sort_no = EXCLUDED.sort_no, updated_at = now()
                RETURNING *"""), {
                'did': int(dataset_id), 'sn': name[:128], 'dn': str(obj.get('display_name') or ''),
                'dt': str(obj.get('dtype') or '')[:16], 'sr': role,
                'unit': str(obj.get('unit') or '')[:32],
                'nullable': bool(obj.get('nullable', True)), 'pk': bool(obj.get('pk', False)),
                'wm': bool(obj.get('watermark', False)),
                'mot': str(obj.get('mapped_object_type') or '')[:32],
                'mof': str(obj.get('mapped_object_field') or '')[:128],
                'sl': level, 'mr': mask, 'des': str(obj.get('description') or ''),
                'sort': int(obj['sort_no']) if obj.get('sort_no') is not None else idx,
            }).mappings().first()
            saved.append(_row(row))
    _audit('field.update', actor, resource_type='office_ds_field', resource_id=int(dataset_id),
           resource_name='dataset:%s' % dataset_id, detail={'saved': len(saved)})
    return {'items': saved, 'saved': len(saved)}


@router.get('/datasets/{dataset_id}/sample', summary='数据集样例（脱敏）')
def dataset_sample(dataset_id: int, limit: int = 20, actor: CurrentActor = Depends(_admin)):
    ds = _get_dataset(dataset_id)
    source = _get_source(int(ds['source_id']))
    fields = _dataset_fields(dataset_id)
    limit = max(1, min(int(limit or 20), 100))
    try:
        out = connectors.sample_rows(source, ds, fields, limit, actor.username)
    except ConnectorError as exc:
        _fk_error(exc)
    except Exception as exc:                            # noqa: BLE001
        _err(500, 'SAMPLE_FAILED', '取样例失败：%s' % str(exc)[:300])
    rows = office_policy.mask_fields(out.get('rows') or [], masks=None, fields=fields)
    warning = readonly_fallback_warning() if _uses_fallback(source) else ''
    return {'columns': out.get('columns') or [], 'rows': rows,
            'row_count': len(rows), 'warning': warning}


# ══════════════════════════════════════════════════════════════════════
#  对象映射
# ══════════════════════════════════════════════════════════════════════

class ObjectMapIn(BaseModel):
    object_type: str
    source_dataset_id: int | None = None
    source_field: str = ''
    source_value: str = ''
    canonical_key: str = ''
    canonical_name: str = ''
    owner_login: str = ''
    note: str = ''


@router.get('/object-maps', summary='对象映射列表')
def object_maps_list(object_type: str | None = None, source_dataset_id: int | None = None,
                     active: bool = True, limit: int = 50, offset: int = 0,
                     actor: CurrentActor = Depends(_admin)):
    limit = max(1, min(int(limit or 50), 100))
    offset = max(0, int(offset or 0))
    where, params = [], {}
    if object_type:
        where.append('object_type = :ot')
        params['ot'] = object_type
    if source_dataset_id is not None:
        where.append('source_dataset_id = :sid')
        params['sid'] = int(source_dataset_id)
    if active:
        where.append('effective_to IS NULL')
    wsql = (' WHERE ' + ' AND '.join(where)) if where else ''
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*) FROM office.ds_object_map' + wsql),
                                 params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT * FROM office.ds_object_map' + wsql +
            ' ORDER BY id DESC LIMIT :lim OFFSET :off'),
            {**params, 'lim': limit, 'off': offset}).mappings().all()
    return {'items': [_row(r) for r in rows], 'total': total, 'limit': limit, 'offset': offset}


@router.post('/object-maps', summary='新增对象映射（关闭同键旧行）')
def object_map_create(body: ObjectMapIn, actor: CurrentActor = Depends(_admin)):
    obj_type = str(body.object_type or '').strip()
    if not obj_type:
        _err(400, 'BAD_OBJECT_TYPE', '缺少 object_type')
    if body.source_dataset_id is not None:
        _get_dataset(int(body.source_dataset_id))
    with chat_engine.begin() as conn:
        conn.execute(text("""
            UPDATE office.ds_object_map SET effective_to = now(), updated_at = now()
             WHERE object_type = :ot AND source_dataset_id IS NOT DISTINCT FROM :sid
               AND source_field = :sf AND source_value = :sv AND effective_to IS NULL"""),
            {'ot': obj_type, 'sid': body.source_dataset_id,
             'sf': body.source_field or '', 'sv': body.source_value or ''})
        row = conn.execute(text("""
            INSERT INTO office.ds_object_map
                (object_type, source_dataset_id, source_field, source_value, canonical_key,
                 canonical_name, owner_login, note)
            VALUES (:ot, :sid, :sf, :sv, :ck, :cn, :owner, :note)
            RETURNING *"""), {
            'ot': obj_type, 'sid': body.source_dataset_id, 'sf': body.source_field or '',
            'sv': body.source_value or '', 'ck': body.canonical_key or '',
            'cn': body.canonical_name or '', 'owner': body.owner_login or actor.username,
            'note': body.note or '',
        }).mappings().first()
    out = _row(row)
    _audit('object_map.create', actor, resource_type='office_ds_object_map',
           resource_id=out['id'], resource_name=obj_type,
           detail={'source_dataset_id': body.source_dataset_id, 'source_value': body.source_value})
    return out


@router.delete('/object-maps/{map_id}', summary='删除对象映射')
def object_map_delete(map_id: int, actor: CurrentActor = Depends(_admin)):
    with chat_engine.begin() as conn:
        row = conn.execute(text(
            'DELETE FROM office.ds_object_map WHERE id = :i RETURNING id, object_type'),
            {'i': int(map_id)}).mappings().first()
    if not row:
        _err(404, 'OBJECT_MAP_NOT_FOUND', '对象映射不存在：%s' % map_id)
    _audit('object_map.delete', actor, resource_type='office_ds_object_map',
           resource_id=int(map_id), resource_name=str(row.get('object_type') or ''), detail={})
    return {'ok': True, 'id': int(map_id)}


# ══════════════════════════════════════════════════════════════════════
#  指标口径
# ══════════════════════════════════════════════════════════════════════

class MetricIn(BaseModel):
    code: str
    name: str = ''
    category: str = ''
    definition: str = ''
    owner_login: str = ''
    status: str = 'draft'


class MetricPatchIn(BaseModel):
    name: str | None = None
    category: str | None = None
    definition: str | None = None
    owner_login: str | None = None
    status: str | None = None


class MetricVersionIn(BaseModel):
    formula: str
    source_refs: list[dict] = Field(default_factory=list)
    dimensions: list = Field(default_factory=list)
    filters: list = Field(default_factory=list)
    time_field: str = ''
    org_field: str = ''
    unit: str = ''
    frequency: str = ''
    synonyms: list = Field(default_factory=list)
    owner_login: str = ''
    effective_from: dt.datetime | None = None
    change_note: str = ''


class MetricConfirmIn(BaseModel):
    note: str = ''


class MetricPublishIn(BaseModel):
    version_id: int | None = None
    note: str = ''


def _metric_row(metric_id: int):
    with chat_engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM office.metric_def WHERE id = :i'),
                           {'i': int(metric_id)}).mappings().first()
    if not row:
        _err(404, 'METRIC_NOT_FOUND', '指标不存在：%s' % metric_id)
    return dict(row)


def _normalize_source_refs(refs) -> list[dict]:
    if not isinstance(refs, list) or not refs:
        _err(400, 'BAD_SOURCE_REFS', 'source_refs 至少包含一个来源数据集')
    out = []
    for ref in refs:
        if not isinstance(ref, dict):
            _err(400, 'BAD_SOURCE_REFS', 'source_refs 的每一项必须是对象')
        item = dict(ref)
        ds_id = item.get('dataset_id')
        if ds_id is None and item.get('dataset_code'):
            with chat_engine.connect() as conn:
                ds_id = conn.execute(text('SELECT id FROM office.ds_dataset WHERE code = :c'),
                                     {'c': str(item['dataset_code'])}).scalar()
            if ds_id is None:
                _err(400, 'BAD_SOURCE_REFS', '数据集不存在：%s' % item['dataset_code'])
        if ds_id is None:
            _err(400, 'BAD_SOURCE_REFS', 'source_refs 每项需要 dataset_id 或 dataset_code')
        try:
            ds_id = int(ds_id)
        except (TypeError, ValueError):
            _err(400, 'BAD_SOURCE_REFS', 'dataset_id 必须是整数')
        _get_dataset(ds_id)
        item['dataset_id'] = ds_id
        item['role'] = str(item.get('role') or 'fact')
        out.append(item)
    return out


def _fact_from_refs(refs: list[dict]) -> dict:
    for ref in refs:
        if str(ref.get('role') or '').lower() in ('fact', 'main', 'base'):
            return ref
    return refs[0]


def _validate_metric_version(data: dict) -> dict:
    formula = str(data.get('formula') or '').strip()
    if not formula:
        _err(400, 'BAD_FORMULA', '公式不能为空')
    refs = _normalize_source_refs(data.get('source_refs'))
    fact = _fact_from_refs(refs)
    ds = _get_dataset(int(fact['dataset_id']))
    fields = _dataset_fields(int(fact['dataset_id']))
    by_name = {str(f['source_name']): f for f in fields}
    fact_code = str(ds.get('code') or '')
    try:
        semantic_ast = office_semantic.parse_formula(formula)
    except FormulaError as exc:
        _err(400, 'BAD_FORMULA', '指标公式不合法：%s' % exc)
    if not office_semantic._contains_aggregate(semantic_ast):
        _err(400, 'BAD_FORMULA', '指标公式必须是聚合表达式（sum/count/avg/min/max）')
    for ident in office_semantic.formula_identifiers(formula):
        name = ident
        if '.' in ident:
            prefix, _, name = ident.partition('.')
            if prefix not in (fact_code, str(ds.get('id'))):
                _err(400, 'BAD_FORMULA', '公式引用了未登记/不支持的数据集：%s' % prefix)
        meta = by_name.get(name)
        if not meta:
            _err(400, 'CONFIG_MISSING_FIELD', '公式字段未在数据集字段白名单中：%s' % name)
        if meta.get('sensitive_level') == 'secret':
            _err(400, 'BAD_FORMULA', 'secret 字段不能进入指标公式：%s' % name)

    dims = data.get('dimensions') or []
    if not isinstance(dims, list):
        _err(400, 'BAD_DIMENSIONS', 'dimensions 必须是数组')
    for item in dims:
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            name = str(item.get('field') or item.get('source_name') or item.get('name') or '').strip()
        else:
            name = ''
        if not name or name not in by_name:
            _err(400, 'CONFIG_MISSING_FIELD', '维度字段不在数据集字段白名单：%s' % name)
        meta = by_name[name]
        if meta.get('sensitive_level') == 'secret':
            _err(400, 'BAD_DIMENSIONS', 'secret 字段不能作为维度：%s' % name)
        if str(meta.get('semantic_role') or '') not in ('dimension', 'key', 'time'):
            _err(400, 'BAD_DIMENSIONS',
                 '维度字段 semantic_role 需为 dimension/key/time：%s' % name)

    time_field = str(data.get('time_field') or '').strip()
    if time_field:
        if time_field not in by_name:
            _err(400, 'CONFIG_MISSING_FIELD', '时间字段不在数据集字段白名单：%s' % time_field)
        if by_name[time_field].get('sensitive_level') == 'secret':
            _err(400, 'BAD_TIME_FIELD', 'secret 字段不能作为时间字段')
    org_field = str(data.get('org_field') or '').strip()
    if org_field and org_field not in by_name:
        _err(400, 'CONFIG_MISSING_FIELD', '组织字段不在数据集字段白名单：%s' % org_field)

    filters = data.get('filters') or []
    if not isinstance(filters, list):
        _err(400, 'BAD_FILTERS', 'filters 必须是数组')
    for cond in filters:
        if not isinstance(cond, dict) or not cond.get('field'):
            _err(400, 'BAD_FILTERS', 'filters 每项需要 {field, op, value}')
        name = str(cond.get('field'))
        if name not in by_name:
            _err(400, 'CONFIG_MISSING_FIELD', '过滤字段不在数据集字段白名单：%s' % name)
        if by_name[name].get('sensitive_level') == 'secret':
            _err(400, 'BAD_FILTERS', 'secret 字段不能用于过滤：%s' % name)
        op = str(cond.get('op') or '=').strip().lower()
        if op not in _FILTER_OPS:
            _err(400, 'BAD_FILTERS', '不支持的过滤操作符：%s' % op)

    out = {
        'formula': formula, 'source_refs': refs, 'dimensions': dims, 'filters': filters,
        'time_field': time_field, 'org_field': org_field,
        'unit': str(data.get('unit') or '')[:32],
        'frequency': str(data.get('frequency') or '')[:16],
        'synonyms': data.get('synonyms') or [],
        'owner_login': str(data.get('owner_login') or ''),
        'change_note': str(data.get('change_note') or ''),
    }
    if not isinstance(out['synonyms'], list):
        _err(400, 'BAD_SYNONYMS', 'synonyms 必须是数组')
    eff = data.get('effective_from')
    if eff is not None and not isinstance(eff, dt.datetime):
        _err(400, 'BAD_EFFECTIVE_FROM', 'effective_from 必须是 ISO 时间')
    out['effective_from'] = eff
    return out


def _metric_out(row) -> dict:
    return _row(row)


def _version_out(row) -> dict:
    return _row(row)


@router.get('/metrics', summary='指标口径列表')
def metrics_list(status: str | None = None, q: str | None = None,
                 limit: int = 50, offset: int = 0,
                 actor: CurrentActor = Depends(_admin)):
    limit = max(1, min(int(limit or 50), 100))
    offset = max(0, int(offset or 0))
    where, params = [], {}
    if status:
        where.append('m.status = :st')
        params['st'] = status
    if q:
        where.append('(m.code ILIKE :q OR m.name ILIKE :q)')
        params['q'] = '%%%s%%' % q
    wsql = (' WHERE ' + ' AND '.join(where)) if where else ''
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*) FROM office.metric_def m' + wsql),
                                 params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT m.*, v.version_no AS current_version_no, v.unit AS unit '
            'FROM office.metric_def m '
            'LEFT JOIN office.metric_version v ON v.id = m.current_version_id' + wsql +
            ' ORDER BY m.id DESC LIMIT :lim OFFSET :off'),
            {**params, 'lim': limit, 'off': offset}).mappings().all()
    return {'items': [_row(r) for r in rows], 'total': total, 'limit': limit, 'offset': offset}


@router.post('/metrics', summary='新增指标口径')
def metric_create(body: MetricIn, actor: CurrentActor = Depends(_admin)):
    code = str(body.code or '').strip()
    if not _METRIC_CODE_RE.match(code):
        _err(400, 'BAD_METRIC_CODE', '指标编码只能是字母/数字/下划线/点/短横线（1~64 位）')
    status = str(body.status or 'draft')
    if status not in _METRIC_STATUS:
        _err(400, 'BAD_METRIC_STATUS', '状态只能是 %s' % '/'.join(_METRIC_STATUS))
    with chat_engine.begin() as conn:
        exists = conn.execute(text('SELECT 1 FROM office.metric_def WHERE code = :c'),
                              {'c': code}).first()
        if exists:
            _err(409, 'METRIC_CODE_EXISTS', '指标编码已存在：%s' % code)
        row = conn.execute(text("""
            INSERT INTO office.metric_def
                (code, name, category, definition, owner_login, status, created_by)
            VALUES (:code, :name, :cat, :def, :owner, :status, :by)
            RETURNING *"""), {
            'code': code, 'name': body.name or '', 'cat': body.category or '',
            'def': body.definition or '', 'owner': body.owner_login or actor.username,
            'status': status, 'by': actor.username,
        }).mappings().first()
    out = _metric_out(row)
    _audit('metric.create', actor, resource_type='office_metric_def', resource_id=out['id'],
           resource_name=code, detail={'status': status})
    return out


@router.get('/metrics/{metric_id}', summary='指标口径详情（含版本）')
def metric_get(metric_id: int, actor: CurrentActor = Depends(_admin)):
    metric = _metric_row(metric_id)
    with chat_engine.connect() as conn:
        versions = conn.execute(text(
            'SELECT * FROM office.metric_version WHERE metric_id = :m '
            'ORDER BY version_no DESC, id DESC'), {'m': int(metric_id)}).mappings().all()
    return {**metric, 'versions': [_version_out(v) for v in versions]}


@router.patch('/metrics/{metric_id}', summary='修改指标口径基础信息')
def metric_patch(metric_id: int, body: MetricPatchIn, actor: CurrentActor = Depends(_admin)):
    _metric_row(metric_id)
    data = body.model_dump(exclude_unset=True)
    if 'status' in data and data['status'] not in _METRIC_STATUS:
        _err(400, 'BAD_METRIC_STATUS', '状态只能是 %s' % '/'.join(_METRIC_STATUS))
    if not data:
        return _metric_row(metric_id)
    sets = ', '.join('%s = :%s' % (k, k) for k in data)
    params = dict(data)
    params['id'] = int(metric_id)
    with chat_engine.begin() as conn:
        row = conn.execute(text(
            'UPDATE office.metric_def SET ' + sets +
            ', updated_at = now() WHERE id = :id RETURNING *'), params).mappings().first()
    out = _metric_out(row)
    _audit('metric.update', actor, resource_type='office_metric_def', resource_id=int(metric_id),
           resource_name=str(out.get('code') or ''), detail={'fields': sorted(data.keys())})
    return out


@router.get('/metrics/{metric_id}/versions', summary='口径版本列表')
def metric_versions_list(metric_id: int, actor: CurrentActor = Depends(_admin)):
    _metric_row(metric_id)
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            'SELECT * FROM office.metric_version WHERE metric_id = :m '
            'ORDER BY version_no DESC, id DESC'), {'m': int(metric_id)}).mappings().all()
    return {'items': [_version_out(r) for r in rows], 'total': len(rows)}


@router.post('/metrics/{metric_id}/versions', summary='新增口径版本（草稿）')
def metric_version_create(metric_id: int, body: MetricVersionIn,
                          actor: CurrentActor = Depends(_admin)):
    metric = _metric_row(metric_id)
    data = _validate_metric_version(body.model_dump())
    if not data.get('owner_login'):
        data['owner_login'] = metric.get('owner_login') or actor.username
    with chat_engine.begin() as conn:
        next_no = int(conn.execute(text(
            'SELECT COALESCE(MAX(version_no), 0) + 1 FROM office.metric_version '
            'WHERE metric_id = :m'), {'m': int(metric_id)}).scalar() or 1)
        row = conn.execute(text("""
            INSERT INTO office.metric_version
                (metric_id, version_no, status, formula, source_refs, dimensions, filters,
                 time_field, org_field, unit, frequency, synonyms, owner_login,
                 effective_from, change_note)
            VALUES (:m, :no, 'draft', :formula, CAST(:refs AS jsonb), CAST(:dims AS jsonb),
                    CAST(:filters AS jsonb), :tf, :of, :unit, :freq, CAST(:syn AS jsonb),
                    :owner, :eff, :note)
            RETURNING *"""), {
            'm': int(metric_id), 'no': next_no, 'formula': data['formula'],
            'refs': _jsonb(data['source_refs']), 'dims': _jsonb(data['dimensions']),
            'filters': _jsonb(data['filters']), 'tf': data['time_field'], 'of': data['org_field'],
            'unit': data['unit'], 'freq': data['frequency'], 'syn': _jsonb(data['synonyms']),
            'owner': data['owner_login'], 'eff': data['effective_from'],
            'note': data['change_note'],
        }).mappings().first()
    out = _version_out(row)
    _audit('metric.update', actor, resource_type='office_metric_version', resource_id=out['id'],
           resource_name=str(metric.get('code') or ''), detail={'version_no': next_no})
    return out


def _get_version(metric_id: int, version_id: int) -> dict:
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            'SELECT * FROM office.metric_version WHERE id = :v AND metric_id = :m'),
            {'v': int(version_id), 'm': int(metric_id)}).mappings().first()
    if not row:
        _err(404, 'METRIC_VERSION_NOT_FOUND', '口径版本不存在：%s' % version_id)
    return dict(row)


@router.post('/metrics/{metric_id}/versions/{version_id}/confirm',
             summary='责任人确认口径版本')
def metric_version_confirm(metric_id: int, version_id: int,
                           body: MetricConfirmIn | None = None,
                           actor: CurrentActor = Depends(_admin)):
    metric = _metric_row(metric_id)
    version = _get_version(metric_id, version_id)
    owner = str(version.get('owner_login') or metric.get('owner_login') or '').strip()
    if owner and owner != str(actor.username):
        _err(403, 'NOT_METRIC_OWNER', '只有指标数据责任人（%s）可以确认该口径' % owner)
    if str(version.get('status') or '') != 'draft':
        _err(409, 'METRIC_STATE', '只有 draft 版本可以确认（当前：%s）' % version.get('status'))
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE office.metric_version
               SET status = 'confirmed', confirmed_by = :by, confirmed_at = now(),
                   updated_at = now()
             WHERE id = :v RETURNING *"""), {'v': int(version_id), 'by': actor.username}
        ).mappings().first()
    out = _version_out(row)
    _audit('metric.confirm', actor, resource_type='office_metric_version',
           resource_id=int(version_id), resource_name=str(metric.get('code') or ''),
           detail={'version_no': version.get('version_no')})
    return out


@router.post('/metrics/{metric_id}/publish', summary='发布口径版本并发布 metrics/data_access 配置')
def metric_version_publish(metric_id: int, body: MetricPublishIn | None = None,
                           actor: CurrentActor = Depends(_admin)):
    metric = _metric_row(metric_id)
    body = body or MetricPublishIn()
    version_id = body.version_id
    if version_id is None:
        version_id = metric.get('current_version_id')
    if version_id is None:
        with chat_engine.connect() as conn:
            version_id = conn.execute(text(
                "SELECT id FROM office.metric_version WHERE metric_id = :m "
                "AND status = 'confirmed' ORDER BY version_no DESC LIMIT 1"),
                {'m': int(metric_id)}).scalar()
    if version_id is None:
        _err(409, 'METRIC_NOT_CONFIRMED', '没有可发布的已确认口径版本')
    version = _get_version(metric_id, int(version_id))
    status = str(version.get('status') or '')
    if status == 'draft':
        _err(409, 'METRIC_NOT_CONFIRMED', '口径版本未确认（需先 confirm）')
    if status == 'retired':
        _err(409, 'METRIC_STATE', '已退役版本不能再发布')
    if status not in ('confirmed', 'published'):
        _err(409, 'METRIC_STATE', '口径版本状态不可发布：%s' % status)
    with chat_engine.begin() as conn:
        cur = conn.execute(text(
            'SELECT current_version_id FROM office.metric_def WHERE id = :i FOR UPDATE'),
            {'i': int(metric_id)}).mappings().first()
        prev_id = cur.get('current_version_id') if cur else None
        if status == 'confirmed':
            conn.execute(text(
                "UPDATE office.metric_version SET status = 'retired', updated_at = now() "
                "WHERE metric_id = :m AND id <> :v AND status = 'published'"),
                {'m': int(metric_id), 'v': int(version_id)})
            conn.execute(text("""
                UPDATE office.metric_version
                   SET status = 'published', published_by = :by, published_at = now(),
                       updated_at = now()
                 WHERE id = :v"""), {'v': int(version_id), 'by': actor.username})
        conn.execute(text("""
            UPDATE office.metric_def
               SET current_version_id = :v, status = 'active', updated_at = now()
             WHERE id = :m"""), {'m': int(metric_id), 'v': int(version_id)})
    detail = None
    try:
        detail = office_config.publish_domains_detail(
            ['metrics', 'data_access'], actor,
            note=body.note or ('publish metric %s v%s' % (metric.get('code'),
                                                          version.get('version_no'))))
    except office_config.ConfigError as exc:
        raise HTTPException(status_code=exc.status,
                            detail={'code': exc.code, 'message': exc.message})
    except Exception as exc:                            # noqa: BLE001
        _err(500, 'CONFIG_PUBLISH_FAILED', '配置发布失败：%s' % str(exc)[:300])
    updated_metric = _metric_row(metric_id)
    updated_version = _get_version(metric_id, int(version_id))
    _audit('metric.publish', actor, resource_type='office_metric_def',
           resource_id=int(metric_id), resource_name=str(metric.get('code') or ''),
           detail={'version_id': int(version_id), 'version_no': version.get('version_no'),
                   'batch_id': detail.get('batch_id'), 'previous_version_id': prev_id})
    return {
        'metric': _metric_out(updated_metric), 'version': _version_out(updated_version),
        'batch_id': detail.get('batch_id'), 'releases': detail.get('releases') or [],
        'active': detail.get('active') or [],
        'release': {'batch_id': detail.get('batch_id'), 'releases': detail.get('releases') or [],
                    'active': detail.get('active') or []},
    }


# ══════════════════════════════════════════════════════════════════════
#  验收问题（试跑 / 对账）
# ══════════════════════════════════════════════════════════════════════

class AcceptanceIn(BaseModel):
    scope_type: str = 'metric'
    scope_id: int | None = None
    question: str
    expected: dict = Field(default_factory=dict)
    enabled: bool = True
    owner_login: str = ''


class AcceptancePatchIn(BaseModel):
    scope_type: str | None = None
    scope_id: int | None = None
    question: str | None = None
    expected: dict | None = None
    enabled: bool | None = None
    owner_login: str | None = None


class AcceptanceRunIn(BaseModel):
    ids: list[int] | None = None
    scope_type: str | None = None
    scope_id: int | None = None


def _get_acceptance(qid: int) -> dict:
    with chat_engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM office.acceptance_question WHERE id = :i'),
                           {'i': int(qid)}).mappings().first()
    if not row:
        _err(404, 'ACCEPTANCE_NOT_FOUND', '验收问题不存在：%s' % qid)
    return dict(row)


def _validate_acceptance(data: dict):
    if 'scope_type' in data and data.get('scope_type') not in _ACCEPT_SCOPES:
        _err(400, 'BAD_ACCEPTANCE_SCOPE', 'scope_type 只能是 %s' % '/'.join(_ACCEPT_SCOPES))
    if 'question' in data:
        q = str(data.get('question') or '').strip()
        if not q:
            _err(400, 'BAD_ACCEPTANCE_QUESTION', 'question 不能为空')
        data['question'] = q
    if 'expected' in data and not isinstance(data.get('expected'), dict):
        _err(400, 'BAD_ACCEPTANCE_EXPECTED', 'expected 必须是对象')
    if data.get('scope_type') == 'metric' and data.get('scope_id') is not None:
        try:
            _metric_row(int(data['scope_id']))
        except HTTPException:
            _err(400, 'BAD_ACCEPTANCE_SCOPE_ID', 'scope_id 对应的指标不存在')
    elif data.get('scope_type') in ('dataset', 'rule', 'tool') and data.get('scope_id') is not None:
        table = {'dataset': 'office.ds_dataset', 'rule': 'office.rule_def',
                 'tool': 'office.tool_def'}[data['scope_type']]
        with chat_engine.connect() as conn:
            exists = conn.execute(text('SELECT 1 FROM ' + table + ' WHERE id = :i'),
                                  {'i': int(data['scope_id'])}).scalar()
        if not exists:
            _err(400, 'BAD_ACCEPTANCE_SCOPE_ID',
                 'scope_id 对应的%s不存在' % {'dataset': '数据集', 'rule': '规则',
                                               'tool': '工具'}[data['scope_type']])
    return data


def _run_one(q: dict, actor: CurrentActor) -> dict:
    result = office_semantic.run_acceptance_question(q, actor)
    with chat_engine.begin() as conn:
        conn.execute(text("""
            UPDATE office.acceptance_question
               SET last_run = CAST(:lr AS jsonb), last_run_at = now(), updated_at = now()
             WHERE id = :i"""), {'lr': _jsonb(result), 'i': int(q['id'])})
    return {**result, 'id': q['id'], 'question': q.get('question'),
            'scope_type': q.get('scope_type'), 'scope_id': q.get('scope_id')}


@router.get('/acceptance-questions', summary='验收问题列表')
def acceptance_list(scope_type: str | None = None, scope_id: int | None = None,
                    enabled: bool | None = None, limit: int = 50, offset: int = 0,
                    actor: CurrentActor = Depends(_admin)):
    limit = max(1, min(int(limit or 50), 100))
    offset = max(0, int(offset or 0))
    where, params = [], {}
    if scope_type:
        where.append('scope_type = :st')
        params['st'] = scope_type
    if scope_id is not None:
        where.append('scope_id = :sid')
        params['sid'] = int(scope_id)
    if enabled is not None:
        where.append('enabled = :en')
        params['en'] = 1 if enabled else 0
    wsql = (' WHERE ' + ' AND '.join(where)) if where else ''
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*) FROM office.acceptance_question' + wsql),
                                 params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT * FROM office.acceptance_question' + wsql +
            ' ORDER BY id DESC LIMIT :lim OFFSET :off'),
            {**params, 'lim': limit, 'off': offset}).mappings().all()
    return {'items': [_row(r) for r in rows], 'total': total, 'limit': limit, 'offset': offset}


@router.post('/acceptance-questions', summary='新增验收问题')
def acceptance_create(body: AcceptanceIn, actor: CurrentActor = Depends(_admin)):
    data = _validate_acceptance(body.model_dump())
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            INSERT INTO office.acceptance_question
                (scope_type, scope_id, question, expected, enabled, owner_login)
            VALUES (:st, :sid, :q, CAST(:exp AS jsonb), :en, :owner)
            RETURNING *"""), {
            'st': data['scope_type'], 'sid': data.get('scope_id'), 'q': data['question'],
            'exp': _jsonb(data.get('expected') or {}),
            'en': 1 if data.get('enabled', True) else 0,
            'owner': data.get('owner_login') or actor.username,
        }).mappings().first()
    out = _row(row)
    _audit('acceptance.create', actor, resource_type='office_acceptance_question',
           resource_id=out['id'], resource_name=str(out.get('scope_type') or ''),
           detail={'scope_id': out.get('scope_id')})
    return out


@router.patch('/acceptance-questions/{question_id}', summary='修改验收问题')
def acceptance_patch(question_id: int, body: AcceptancePatchIn,
                     actor: CurrentActor = Depends(_admin)):
    current = _get_acceptance(question_id)
    data = body.model_dump(exclude_unset=True)
    if not data:
        return current
    _validate_acceptance({**current, **data})
    sets, params = [], {}
    for key in ('scope_type', 'scope_id', 'question', 'enabled', 'owner_login'):
        if key in data:
            sets.append('%s = :%s' % (key, key))
            params[key] = (1 if data[key] else 0) if key == 'enabled' else data[key]
    if 'expected' in data:
        sets.append('expected = CAST(:expected AS jsonb)')
        params['expected'] = _jsonb(data['expected'])
    params['id'] = int(question_id)
    with chat_engine.begin() as conn:
        row = conn.execute(text(
            'UPDATE office.acceptance_question SET ' + ', '.join(sets) +
            ', updated_at = now() WHERE id = :id RETURNING *'), params).mappings().first()
    out = _row(row)
    _audit('acceptance.update', actor, resource_type='office_acceptance_question',
           resource_id=int(question_id), resource_name=str(out.get('scope_type') or ''),
           detail={'fields': sorted(data.keys())})
    return out


@router.delete('/acceptance-questions/{question_id}', summary='删除验收问题')
def acceptance_delete(question_id: int, actor: CurrentActor = Depends(_admin)):
    q = _get_acceptance(question_id)
    with chat_engine.begin() as conn:
        conn.execute(text('DELETE FROM office.acceptance_question WHERE id = :i'),
                     {'i': int(question_id)})
    _audit('acceptance.delete', actor, resource_type='office_acceptance_question',
           resource_id=int(question_id), resource_name=str(q.get('scope_type') or ''), detail={})
    return {'ok': True, 'id': int(question_id)}


@router.post('/acceptance-questions/run', summary='批量试跑验收问题并对账')
def acceptance_run(body: AcceptanceRunIn, actor: CurrentActor = Depends(_admin)):
    where, params = [], {}
    if body.ids:
        where.append('id = ANY(:ids)')
        params['ids'] = [int(x) for x in body.ids]
    else:
        where.append('enabled = 1')
    if body.scope_type:
        where.append('scope_type = :st')
        params['st'] = body.scope_type
    if body.scope_id is not None:
        where.append('scope_id = :sid')
        params['sid'] = int(body.scope_id)
    wsql = (' WHERE ' + ' AND '.join(where)) if where else ''
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            'SELECT * FROM office.acceptance_question' + wsql + ' ORDER BY id'),
            params).mappings().all()
    items = []
    for row in rows:
        items.append(_run_one(dict(row), actor))
    passed = sum(1 for x in items if x.get('passed'))
    _audit('acceptance.run', actor, resource_type='office_acceptance_question',
           resource_id=None, resource_name='batch',
           detail={'total': len(items), 'passed': passed, 'ids': [x['id'] for x in items]})
    return {'items': items, 'total': len(items), 'passed': passed,
            'failed': len(items) - passed}


@router.post('/acceptance-questions/{question_id}/run', summary='试跑单个验收问题并对账')
def acceptance_run_one(question_id: int, actor: CurrentActor = Depends(_admin)):
    q = _get_acceptance(question_id)
    out = _run_one(q, actor)
    _audit('acceptance.run', actor, resource_type='office_acceptance_question',
           resource_id=int(question_id), resource_name=str(q.get('scope_type') or ''),
           detail={'passed': bool(out.get('passed'))})
    return out


# ══════════════════════════════════════════════════════════════════════
#  发布前试跑（preflight，ADM-02）
# ══════════════════════════════════════════════════════════════════════

class PreflightIn(BaseModel):
    domains: list[str] | None = None
    acceptance_questions: list[int] | bool | None = None


_DOMAIN_ACCEPT_SCOPES = {
    'data_access': ('dataset',),
    'metrics': ('metric',),
    'rules': ('rule',),
    'tools': ('tool',),
    'routes': (),
    'permissions': (),
}
_ACCEPT_NOT_CONFIGURED_CODES = {
    'METRIC_NOT_CONFIGURED', 'METRIC_NOT_FOUND', 'RULE_NOT_CONFIGURED', 'RULE_NOT_FOUND',
    'DATASET_NOT_CONFIGURED', 'TOOL_NOT_CONFIGURED', 'TOOL_NOT_FOUND', 'CONFIG_MISSING_FIELD',
}


def _acceptance_class(item: dict) -> str:
    if item.get('passed'):
        return 'passed'
    err = item.get('error') if isinstance(item.get('error'), dict) else {}
    res = item.get('result') if isinstance(item.get('result'), dict) else {}
    if str(err.get('code') or '') in _ACCEPT_NOT_CONFIGURED_CODES or \
            str(res.get('status') or '') == 'not_configured':
        return 'not_configured'
    return 'failed'


def _preflight_summary(domains: list[str], items: list[dict], actor: CurrentActor) -> dict:
    classified = []
    counts = {'passed': 0, 'failed': 0, 'not_configured': 0}
    for it in items:
        state = _acceptance_class(it)
        counts[state] += 1
        classified.append({**it, 'status': state})
    total = len(classified)
    passed = total > 0 and counts['failed'] == 0 and counts['not_configured'] == 0
    out = {
        'passed': bool(passed),
        'status': 'passed' if passed else ('not_configured' if total == 0 else 'failed'),
        'domains': domains,
        'total': total,
        'passed_count': counts['passed'],
        'failed_count': counts['failed'],
        'not_configured_count': counts['not_configured'],
        'items': classified,
        'failed': [it['id'] for it in classified if it['status'] == 'failed'],
        'not_configured': [it['id'] for it in classified if it['status'] == 'not_configured'],
    }
    _audit('release.preflight', actor, resource_type='office_cfg_release', resource_id=None,
           resource_name='preflight',
           detail={'domains': domains, 'total': total, 'passed': counts['passed'],
                   'failed': counts['failed'], 'not_configured': counts['not_configured'],
                   'question_ids': [it['id'] for it in classified]})
    return out


@router.post('/releases/preflight', summary='发布前试跑：按验收问题对账（只读，不发布）')
def releases_preflight(body: PreflightIn, actor: CurrentActor = Depends(_admin)):
    domains = [str(d) for d in (body.domains or [])]
    for d in domains:
        if d not in office_config.DOMAINS:
            _err(400, 'BAD_DOMAINS', '不支持的域：%s' % d)
    scopes: set[str] = set()
    for d in domains:
        scopes.update(_DOMAIN_ACCEPT_SCOPES.get(d, ()))
    ids = body.acceptance_questions
    where: list[str] = []
    params: dict = {}
    skip = False
    if isinstance(ids, bool):
        if not ids:
            skip = True
        else:
            if domains and not scopes:
                skip = True
            else:
                if domains:
                    where.append('scope_type = ANY(:scopes)')
                    params['scopes'] = sorted(scopes)
                where.append('enabled = 1')
    elif isinstance(ids, list):
        if not ids:
            skip = True
        else:
            where.append('id = ANY(:ids)')
            params['ids'] = [int(x) for x in ids]
    else:
        if domains and not scopes:
            skip = True
        else:
            if domains:
                where.append('scope_type = ANY(:scopes)')
                params['scopes'] = sorted(scopes)
            where.append('enabled = 1')
    items: list[dict] = []
    if not skip:
        wsql = (' WHERE ' + ' AND '.join(where)) if where else ''
        with chat_engine.connect() as conn:
            rows = conn.execute(text(
                'SELECT * FROM office.acceptance_question' + wsql + ' ORDER BY id'),
                params).mappings().all()
        if isinstance(ids, list) and ids:
            found = {int(r['id']) for r in rows}
            missing = [int(x) for x in params['ids'] if int(x) not in found]
            if missing:
                _err(404, 'ACCEPTANCE_NOT_FOUND',
                     '验收问题不存在：%s' % ','.join(str(x) for x in missing))
        items = [_run_one(dict(row), actor) for row in rows]
    return _preflight_summary(domains, items, actor)


# 二轮 AP-01：业务系统/标准接入包子路由（不改 admin_api.py 聚合，由本路由挂出）
from app.office import admin_packages_api as _admin_packages_api  # noqa: E402

router.include_router(_admin_packages_api.router)
