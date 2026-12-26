# -*- coding: utf-8 -*-
"""管理后台-工具登记子路由（ACT-01）：`/api/office/admin/tools*`。

全部需功能码 `office.admin.config`（CORE-02）。
- `GET  /tools`、`GET /tools/{id}`：登记列表/详情（含 policies）。
- `POST /tools`：登记工具（默认 draft；校验 ActionDef 声明 + 功能码 + 风险/确认一致性）。
- `PATCH /tools/{id}`：保存修改（不可改 action_id / builtin）。
- `POST /tools/{id}/publish`：发布（status=active、enabled=1、version_no+1、DB→registry 重载）。
- `POST /tools/{id}/enable|disable`：启停（enabled=0/1 后重载）。
- `POST /tools/{id}/test`：静态声明校验（只读动作可带 execute=true 做一次真实只读调用）。
- `GET/POST /tools/{tool_id}/policies`、`PATCH /tools/{tool_id}/policies/{policy_id}`：
  工具策略（优先级 user > role > function > all；max_batch 1..20）。
写操作审计 `tool.update` / `tool.publish` / `tool.policy`；写后都 `office.tools.load_published()`。
"""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.actions import registry
from app.core.database import chat_engine, get_db
from app.core.deps import CurrentActor
from app.office import policy as office_policy
from app.office import tools as office_tools
from app.office.constants import FUNCTION_CODES

logger = logging.getLogger(__name__)
router = APIRouter(prefix='/office/admin', tags=['办公平台-管理-工具'])

_ADMIN_FUNCTION = 'office.admin.config'
_STATUSES = ('draft', 'testing', 'active', 'disabled')
_RISKS = ('L0', 'L1', 'L2', 'L3')


def _admin(actor: CurrentActor = Depends(
        office_policy.require_function(_ADMIN_FUNCTION))) -> CurrentActor:
    return actor


def _err(status: int, code: str, message: str):
    raise HTTPException(status_code=status, detail={'code': code, 'message': message})


def _audit(action: str, actor, *, resource_id: int | None, resource_name: str,
           detail: dict) -> None:
    try:
        from app.core.database import SessionLocal
        from app.services import audit as audit_svc

        db = SessionLocal()
        try:
            audit_svc.log_action(db, actor=actor, action=action, resource_type='tool_def',
                                 resource_id=resource_id,
                                 resource_name=(resource_name or '')[:250],
                                 detail=detail, result='success', commit=True)
        finally:
            db.close()
    except Exception as exc:                            # noqa: BLE001 - 审计失败不回滚登记
        logger.warning('office admin tool audit failed (%s): %s', action, exc)


def _iso(v):
    return v.isoformat() if hasattr(v, 'isoformat') else v


def _pol_out(p: dict) -> dict:
    d = dict(p)
    for k in ('effective_from', 'effective_to', 'created_at', 'updated_at'):
        d[k] = _iso(d.get(k))
    return d


def _tool_out(row: dict, policies: list[dict] | None = None) -> dict:
    d = dict(row)
    for k in ('created_at', 'updated_at'):
        d[k] = _iso(d.get(k))
    if d.get('timeout_s') is not None:
        d['timeout_s'] = float(d['timeout_s'])
    d['enabled'] = bool(d.get('enabled'))
    if policies is not None:
        d['policies'] = [_pol_out(p) for p in policies]
    return d


def _policies(tool_id: int) -> list[dict]:
    with chat_engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT id, tool_id, subject_type, subject_value, allow, max_batch,
                   require_second_confirm, rate_limit, effective_from, effective_to,
                   enabled, updated_by, created_at, updated_at
            FROM office.tool_policy WHERE tool_id = :t ORDER BY id"""),
            {'t': int(tool_id)}).mappings().all()
    return [dict(r) for r in rows]


def _get_row(tool_id: int) -> dict | None:
    with chat_engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM office.tool_def WHERE id = :i'),
                           {'i': int(tool_id)}).mappings().first()
    return dict(row) if row is not None else None


class ToolIn(BaseModel):
    action_id: str = ''
    title: str = ''
    system: str = 'suizhou'
    kind: str = ''
    risk: str = 'L0'
    need_confirm: bool | None = None
    http: dict = {}
    params_schema: dict = {'type': 'object'}
    response_schema: dict = {}
    timeout_s: float = 10.0
    idempotency: str = 'idempotency_key'
    permission_code: str = ''
    function_code: str = ''
    audit_code: str = ''
    reconcile: dict | None = None
    object_type: str = ''
    object_id_field: str = ''
    read_tool_code: str = ''
    read_params: dict = {}
    undo_tool_code: str = ''
    reversible: bool = False
    second_confirm_rule: dict = {}
    status: str = 'draft'
    enabled: bool = True


class ToolPatch(BaseModel):
    title: str | None = None
    system: str | None = None
    kind: str | None = None
    risk: str | None = None
    need_confirm: bool | None = None
    http: dict | None = None
    params_schema: dict | None = None
    response_schema: dict | None = None
    timeout_s: float | None = None
    idempotency: str | None = None
    permission_code: str | None = None
    function_code: str | None = None
    audit_code: str | None = None
    reconcile: dict | None = None
    object_type: str | None = None
    object_id_field: str | None = None
    read_tool_code: str | None = None
    read_params: dict | None = None
    undo_tool_code: str | None = None
    reversible: bool | None = None
    second_confirm_rule: dict | None = None
    status: str | None = None
    enabled: bool | None = None


class PolicyIn(BaseModel):
    subject_type: str = 'all'
    subject_value: str = ''
    allow: bool = True
    max_batch: int = 20
    require_second_confirm: bool = False
    rate_limit: dict = {}
    effective_from: str | None = None
    effective_to: str | None = None
    enabled: bool = True


class PolicyPatch(BaseModel):
    subject_type: str | None = None
    subject_value: str | None = None
    allow: bool | None = None
    max_batch: int | None = None
    require_second_confirm: bool | None = None
    rate_limit: dict | None = None
    effective_from: str | None = None
    effective_to: str | None = None
    enabled: bool | None = None


class ToolTestIn(BaseModel):
    params: dict = {}
    execute: bool = False


def _validate(data: dict, *, existing: dict | None = None) -> registry.ActionDef:
    """按 ActionDef 规则 + 工具登记附加规则校验，返回临时 ActionDef。"""
    allow = ('action_id', 'title', 'system', 'kind', 'risk', 'need_confirm', 'http',
             'params_schema', 'response_schema', 'timeout_s', 'idempotency',
             'permission_code', 'function_code', 'audit_code', 'reconcile',
             'object_type', 'object_id_field', 'read_tool_code', 'read_params',
             'undo_tool_code', 'reversible', 'second_confirm_rule')
    src = {}
    if existing:
        src.update({k: existing.get(k) for k in allow})
        src['permission'] = existing.get('permission_code') or ''
    src.update({k: data[k] for k in allow if k in data})
    action_id = str(src.get('action_id') or '').strip()
    risk = str(src.get('risk') or 'L0').strip()
    if risk not in _RISKS:
        raise ValueError('risk 只能是 %s' % '/'.join(_RISKS))
    kind = str(src.get('kind') or '').strip() or ('read' if risk == 'L0' else 'write')
    if risk == 'L0' and kind != 'read':
        raise ValueError('L0 只读动作 kind 必须是 read')
    if risk != 'L0' and kind != 'write':
        raise ValueError('L1-L3 写动作 kind 必须是 write')
    need = src.get('need_confirm')
    if need is None:
        need = risk != 'L0'
    if risk != 'L0' and not bool(need):
        raise ValueError('L1-L3 写动作必须 need_confirm=true')
    fn = str(src.get('function_code') or '').strip()
    if fn not in FUNCTION_CODES:
        raise ValueError('function_code 必须是功能码清单之一：%s' % fn)
    perm = str(src.get('permission_code') or src.get('permission') or '').strip()
    if not perm:
        raise ValueError('permission_code 不能为空（平台旧权限码，如 search:query）')
    audit_code = str(src.get('audit_code') or '').strip() or ('action.' + action_id)
    try:
        defn = registry.ActionDef(
            action_id=action_id, title=str(src.get('title') or ''),
            system=str(src.get('system') or 'suizhou'),
            http=src.get('http') or {}, params_schema=src.get('params_schema') or {},
            risk=risk, need_confirm=bool(need),
            idempotency=str(src.get('idempotency') or ''),
            permission=perm, audit_code=audit_code,
            timeout_s=float(src.get('timeout_s') or 10),
            reconcile=src.get('reconcile'),
            function_code=fn, kind=kind,
            reversible=bool(src.get('reversible')),
            undo_tool_code=str(src.get('undo_tool_code') or ''),
            read_tool_code=str(src.get('read_tool_code') or ''),
            read_params=src.get('read_params') or {},
            object_type=str(src.get('object_type') or ''),
            object_id_field=str(src.get('object_id_field') or ''),
            second_confirm_rule=src.get('second_confirm_rule') or {},
        )
        registry.validate_def(defn)
    except registry.RegistryError as exc:
        raise ValueError(str(exc)) from exc
    return defn


def _check_audit_code_free(audit_code: str, *, exclude_id: int | None = None) -> None:
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            'SELECT id, action_id FROM office.tool_def WHERE audit_code = :c'),
            {'c': audit_code}).mappings().first()
    if row is not None and (exclude_id is None or int(row['id']) != int(exclude_id)):
        _err(409, 'TOOL_AUDIT_CODE_EXISTS',
             'audit_code %s 已被工具 %s 使用' % (audit_code, row['action_id']))


def _reload() -> dict:
    try:
        return office_tools.load_published()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office tools reload failed: %s', exc)
        return {'ok': False, 'error': str(exc)[:200]}


@router.get('/tools', summary='工具登记列表（含策略）')
def list_tools(actor: CurrentActor = Depends(_admin)):
    with chat_engine.connect() as conn:
        rows = conn.execute(text('SELECT * FROM office.tool_def ORDER BY id')).mappings().all()
        policies = conn.execute(text(
            'SELECT * FROM office.tool_policy ORDER BY tool_id, id')).mappings().all()
    by_tool: dict[int, list[dict]] = {}
    for p in policies:
        by_tool.setdefault(int(p['tool_id']), []).append(dict(p))
    items = [_tool_out(dict(r), by_tool.get(int(r['id']), [])) for r in rows]
    return {'items': items, 'total': len(items)}


@router.get('/tools/{tool_id}', summary='工具登记详情（含策略）')
def get_tool(tool_id: int, actor: CurrentActor = Depends(_admin)):
    row = _get_row(tool_id)
    if row is None:
        _err(404, 'TOOL_NOT_FOUND', '工具不存在：%s' % tool_id)
    return _tool_out(row, _policies(tool_id))


@router.post('/tools', summary='登记工具（默认 draft；发布走 /publish）')
def create_tool(body: ToolIn, actor: CurrentActor = Depends(_admin)):
    action_id = (body.action_id or '').strip()
    try:
        defn = _validate(body.model_dump())
    except ValueError as exc:
        _err(422, 'TOOL_INVALID', str(exc))
    if defn is None:
        _err(422, 'TOOL_INVALID', '工具声明不合法')
    status = body.status if body.status in _STATUSES else ''
    if not status:
        _err(422, 'TOOL_INVALID', 'status 只能是 %s' % '/'.join(_STATUSES))
    with chat_engine.connect() as conn:
        exists = conn.execute(text('SELECT id FROM office.tool_def WHERE action_id = :a'),
                              {'a': action_id}).scalar()
    if exists is not None:
        _err(409, 'TOOL_EXISTS', 'action_id 已登记：%s' % action_id)
    _check_audit_code_free(defn.audit_code)
    try:
        with chat_engine.begin() as conn:
            new_id = conn.execute(text("""
                INSERT INTO office.tool_def
                    (action_id, title, system, kind, risk, need_confirm, http, params_schema,
                     response_schema, timeout_s, idempotency, permission_code, function_code,
                     audit_code, reconcile, object_type, object_id_field, read_tool_code,
                     read_params, undo_tool_code, reversible, second_confirm_rule, builtin,
                     enabled, status, version_no, owner_login, created_by)
                VALUES (:action_id, :title, :system, :kind, :risk, :need_confirm,
                        CAST(:http AS jsonb), CAST(:params_schema AS jsonb),
                        CAST(:response_schema AS jsonb), :timeout_s, :idempotency,
                        :permission_code, :function_code, :audit_code,
                        CAST(:reconcile AS jsonb), :object_type, :object_id_field,
                        :read_tool_code, CAST(:read_params AS jsonb), :undo_tool_code,
                        :reversible, CAST(:second_confirm_rule AS jsonb), false,
                        :enabled, :status, 1, :owner, :by)
                RETURNING id"""), {
                'action_id': defn.action_id, 'title': defn.title, 'system': defn.system,
                'kind': defn.kind, 'risk': defn.risk, 'need_confirm': defn.need_confirm,
                'http': json.dumps(defn.http, ensure_ascii=False),
                'params_schema': json.dumps(defn.params_schema, ensure_ascii=False),
                'response_schema': json.dumps(body.response_schema or {}, ensure_ascii=False),
                'timeout_s': float(defn.timeout_s), 'idempotency': defn.idempotency,
                'permission_code': defn.permission, 'function_code': defn.function_code,
                'audit_code': defn.audit_code,
                'reconcile': (json.dumps(defn.reconcile, ensure_ascii=False)
                              if defn.reconcile is not None else None),
                'object_type': defn.object_type, 'object_id_field': defn.object_id_field,
                'read_tool_code': defn.read_tool_code,
                'read_params': json.dumps(defn.read_params or {}, ensure_ascii=False),
                'undo_tool_code': defn.undo_tool_code, 'reversible': defn.reversible,
                'second_confirm_rule': json.dumps(defn.second_confirm_rule or {},
                                                  ensure_ascii=False),
                'enabled': 1 if body.enabled else 0, 'status': status,
                'owner': actor.username, 'by': actor.username,
            }).scalar()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office tool create failed: %s', exc)
        _err(500, 'TOOL_CREATE_FAILED', '工具登记失败，请稍后重试')
    office_tools.ensure_default_policy(int(new_id), actor.username)
    _reload()
    _audit('tool.update', actor, resource_id=int(new_id), resource_name=defn.action_id,
           detail={'action_id': defn.action_id, 'op': 'create', 'status': status,
                   'enabled': bool(body.enabled), 'function_code': defn.function_code})
    return _tool_out(_get_row(int(new_id)), _policies(int(new_id)))


@router.patch('/tools/{tool_id}', summary='保存工具登记修改')
def patch_tool(tool_id: int, body: ToolPatch, actor: CurrentActor = Depends(_admin)):
    row = _get_row(tool_id)
    if row is None:
        _err(404, 'TOOL_NOT_FOUND', '工具不存在：%s' % tool_id)
    data = body.model_dump(exclude_unset=True)
    if 'action_id' in data and data.get('action_id') != row['action_id']:
        _err(400, 'TOOL_ACTION_ID_IMMUTABLE', 'action_id 不可修改')
    data.pop('builtin', None)
    data.pop('action_id', None)
    if 'status' in data and data.get('status') not in _STATUSES:
        _err(422, 'TOOL_INVALID', 'status 只能是 %s' % '/'.join(_STATUSES))
    merged = dict(row)
    merged.update(data)
    try:
        defn = _validate(merged, existing=row)
    except ValueError as exc:
        _err(422, 'TOOL_INVALID', str(exc))
    _check_audit_code_free(defn.audit_code, exclude_id=tool_id)
    status = str(data.get('status') or row['status'])
    enabled = int(bool(data['enabled'])) if 'enabled' in data else int(row['enabled'])
    try:
        with chat_engine.begin() as conn:
            conn.execute(text("""
                UPDATE office.tool_def SET
                    title = :title, system = :system, kind = :kind, risk = :risk,
                    need_confirm = :need_confirm, http = CAST(:http AS jsonb),
                    params_schema = CAST(:params_schema AS jsonb),
                    response_schema = CAST(:response_schema AS jsonb),
                    timeout_s = :timeout_s, idempotency = :idempotency,
                    permission_code = :permission_code, function_code = :function_code,
                    audit_code = :audit_code, reconcile = CAST(:reconcile AS jsonb),
                    object_type = :object_type, object_id_field = :object_id_field,
                    read_tool_code = :read_tool_code, read_params = CAST(:read_params AS jsonb),
                    undo_tool_code = :undo_tool_code, reversible = :reversible,
                    second_confirm_rule = CAST(:second_confirm_rule AS jsonb),
                    enabled = :enabled, status = :status, updated_at = now()
                WHERE id = :i"""), {
                'i': int(tool_id), 'title': defn.title, 'system': defn.system,
                'kind': defn.kind, 'risk': defn.risk, 'need_confirm': defn.need_confirm,
                'http': json.dumps(defn.http, ensure_ascii=False),
                'params_schema': json.dumps(defn.params_schema, ensure_ascii=False),
                'response_schema': json.dumps(merged.get('response_schema') or {},
                                              ensure_ascii=False),
                'timeout_s': float(defn.timeout_s), 'idempotency': defn.idempotency,
                'permission_code': defn.permission, 'function_code': defn.function_code,
                'audit_code': defn.audit_code,
                'reconcile': (json.dumps(defn.reconcile, ensure_ascii=False)
                              if defn.reconcile is not None else None),
                'object_type': defn.object_type, 'object_id_field': defn.object_id_field,
                'read_tool_code': defn.read_tool_code,
                'read_params': json.dumps(defn.read_params or {}, ensure_ascii=False),
                'undo_tool_code': defn.undo_tool_code, 'reversible': defn.reversible,
                'second_confirm_rule': json.dumps(defn.second_confirm_rule or {},
                                                  ensure_ascii=False),
                'enabled': enabled, 'status': status,
            })
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office tool patch failed: %s', exc)
        _err(500, 'TOOL_UPDATE_FAILED', '工具保存失败，请稍后重试')
    _reload()
    _audit('tool.update', actor, resource_id=int(tool_id), resource_name=defn.action_id,
           detail={'action_id': defn.action_id, 'op': 'patch', 'fields': sorted(data.keys()),
                   'status': status, 'enabled': bool(enabled)})
    return _tool_out(_get_row(int(tool_id)), _policies(int(tool_id)))


@router.post('/tools/{tool_id}/publish', summary='发布工具（active+enabled，重载 registry）')
def publish_tool(tool_id: int, actor: CurrentActor = Depends(_admin)):
    row = _get_row(tool_id)
    if row is None:
        _err(404, 'TOOL_NOT_FOUND', '工具不存在：%s' % tool_id)
    try:
        defn = _validate(row, existing=row)
    except ValueError as exc:
        _err(422, 'TOOL_INVALID', str(exc))
    _check_audit_code_free(defn.audit_code, exclude_id=tool_id)
    with chat_engine.begin() as conn:
        conn.execute(text("""
            UPDATE office.tool_def
               SET status = 'active', enabled = 1, version_no = version_no + 1,
                   updated_at = now() WHERE id = :i"""), {'i': int(tool_id)})
    state = _reload()
    _audit('tool.publish', actor, resource_id=int(tool_id), resource_name=row['action_id'],
           detail={'action_id': row['action_id'], 'version_no': int(row['version_no']) + 1,
                   'function_code': row.get('function_code') or '',
                   'loaded': bool(state.get('ok'))})
    out = _tool_out(_get_row(int(tool_id)), _policies(int(tool_id)))
    out['reloaded'] = state
    return out


@router.post('/tools/{tool_id}/enable', summary='启用工具（enabled=1 并重载）')
def enable_tool(tool_id: int, actor: CurrentActor = Depends(_admin)):
    return _toggle_tool(tool_id, True, actor)


@router.post('/tools/{tool_id}/disable', summary='停用工具（enabled=0 并重载）')
def disable_tool(tool_id: int, actor: CurrentActor = Depends(_admin)):
    return _toggle_tool(tool_id, False, actor)


def _toggle_tool(tool_id: int, enabled: bool, actor) -> dict:
    row = _get_row(tool_id)
    if row is None:
        _err(404, 'TOOL_NOT_FOUND', '工具不存在：%s' % tool_id)
    new_status = row['status']
    if enabled and new_status in ('draft', 'testing', 'disabled'):
        new_status = 'active'                   # 启停：启用即发布生效（publish 为显式同义入口）
    with chat_engine.begin() as conn:
        conn.execute(text(
            'UPDATE office.tool_def SET enabled = :e, status = :s, updated_at = now() '
            'WHERE id = :i'), {'e': 1 if enabled else 0, 's': new_status, 'i': int(tool_id)})
    state = _reload()
    _audit('tool.update', actor, resource_id=int(tool_id), resource_name=row['action_id'],
           detail={'action_id': row['action_id'], 'op': 'enable' if enabled else 'disable',
                   'enabled': enabled, 'status': new_status})
    out = _tool_out(_get_row(int(tool_id)), _policies(int(tool_id)))
    out['reloaded'] = state
    return out


@router.post('/tools/{tool_id}/test', summary='工具登记测试（静态校验；只读可真实调用一次）')
def test_tool(tool_id: int, body: ToolTestIn | None = None, db=Depends(get_db),
              actor: CurrentActor = Depends(_admin)):
    row = _get_row(tool_id)
    if row is None:
        _err(404, 'TOOL_NOT_FOUND', '工具不存在：%s' % tool_id)
    try:
        defn = _validate(row, existing=row)
    except ValueError as exc:
        return {'ok': False, 'tool_id': int(tool_id), 'action_id': row['action_id'],
                'validated': False, 'called': False, 'message': str(exc)}
    body = body or ToolTestIn()
    if body.execute and defn.kind == 'read':
        from app.actions import executor

        try:
            out = executor.execute(db, actor, defn.action_id, params=body.params or {},
                                   idempotency_key='tool-test-%s' % tool_id)
            return {'ok': out.get('status') == 'success', 'tool_id': int(tool_id),
                    'action_id': row['action_id'], 'validated': True, 'called': True,
                    'result': out}
        except executor.ActionError as exc:
            return {'ok': False, 'tool_id': int(tool_id), 'action_id': row['action_id'],
                    'validated': True, 'called': True,
                    'error': {'code': exc.code, 'message': exc.message}}
    return {'ok': True, 'tool_id': int(tool_id), 'action_id': row['action_id'],
            'validated': True, 'called': False,
            'message': '静态声明校验通过（未发起业务调用）'}


@router.get('/tools/{tool_id}/policies', summary='工具策略列表')
def list_tool_policies(tool_id: int, actor: CurrentActor = Depends(_admin)):
    if _get_row(tool_id) is None:
        _err(404, 'TOOL_NOT_FOUND', '工具不存在：%s' % tool_id)
    return {'items': [_pol_out(p) for p in _policies(tool_id)]}


def _check_policy_fields(subject_type: str, subject_value: str, max_batch: int) -> None:
    if subject_type not in ('all', 'role', 'user', 'function'):
        _err(422, 'POLICY_INVALID', 'subject_type 只能是 all/role/user/function')
    sv = (subject_value or '').strip()
    if subject_type == 'all':
        if sv:
            _err(422, 'POLICY_INVALID', 'all 策略的 subject_value 必须为空')
    elif not sv:
        _err(422, 'POLICY_INVALID', 'subject_value 不能为空')
    try:
        mb = int(max_batch)
    except (TypeError, ValueError):
        _err(422, 'POLICY_INVALID', 'max_batch 必须是 1..20 的整数')
    if mb < 1 or mb > 20:
        _err(422, 'POLICY_INVALID', 'max_batch 只能是 1..20（批量硬上限 20）')


def _datetime_or_none(v):
    if v in (None, ''):
        return None
    return v


@router.post('/tools/{tool_id}/policies', summary='保存工具策略（同主体未结束的策略即更新）')
def save_tool_policy(tool_id: int, body: PolicyIn, actor: CurrentActor = Depends(_admin)):
    if _get_row(tool_id) is None:
        _err(404, 'TOOL_NOT_FOUND', '工具不存在：%s' % tool_id)
    _check_policy_fields(body.subject_type, body.subject_value, body.max_batch)
    sv = '' if body.subject_type == 'all' else body.subject_value.strip()
    with chat_engine.connect() as conn:
        existing = conn.execute(text("""
            SELECT id FROM office.tool_policy
            WHERE tool_id = :t AND subject_type = :st AND subject_value = :sv
              AND effective_to IS NULL ORDER BY id LIMIT 1"""),
            {'t': int(tool_id), 'st': body.subject_type, 'sv': sv}).scalar()
    try:
        with chat_engine.begin() as conn:
            if existing is not None:
                conn.execute(text("""
                    UPDATE office.tool_policy SET allow = :allow, max_batch = :mb,
                        require_second_confirm = :n2, rate_limit = CAST(:rl AS jsonb),
                        effective_from = CAST(:ef AS timestamptz),
                        effective_to = CAST(:et AS timestamptz),
                        enabled = :enabled, updated_by = :by, updated_at = now()
                    WHERE id = :i"""), {
                    'allow': bool(body.allow), 'mb': int(body.max_batch),
                    'n2': bool(body.require_second_confirm),
                    'rl': json.dumps(body.rate_limit or {}, ensure_ascii=False),
                    'ef': _datetime_or_none(body.effective_from),
                    'et': _datetime_or_none(body.effective_to),
                    'enabled': 1 if body.enabled else 0,
                    'by': actor.username, 'i': int(existing)})
                pid = int(existing)
            else:
                pid = int(conn.execute(text("""
                    INSERT INTO office.tool_policy
                        (tool_id, subject_type, subject_value, allow, max_batch,
                         require_second_confirm, rate_limit, effective_from, effective_to,
                         enabled, updated_by)
                    VALUES (:t, :st, :sv, :allow, :mb, :n2, CAST(:rl AS jsonb),
                            CAST(:ef AS timestamptz), CAST(:et AS timestamptz),
                            :enabled, :by) RETURNING id"""), {
                    't': int(tool_id), 'st': body.subject_type, 'sv': sv,
                    'allow': bool(body.allow), 'mb': int(body.max_batch),
                    'n2': bool(body.require_second_confirm),
                    'rl': json.dumps(body.rate_limit or {}, ensure_ascii=False),
                    'ef': _datetime_or_none(body.effective_from),
                    'et': _datetime_or_none(body.effective_to),
                    'enabled': 1 if body.enabled else 0, 'by': actor.username,
                }).scalar())
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office tool policy save failed: %s', exc)
        _err(500, 'POLICY_SAVE_FAILED', '工具策略保存失败，请稍后重试')
    _audit('tool.policy', actor, resource_id=pid, resource_name=str(tool_id),
           detail={'tool_id': int(tool_id), 'op': 'update' if existing else 'create',
                   'subject_type': body.subject_type, 'subject_value': sv,
                   'allow': bool(body.allow), 'max_batch': int(body.max_batch),
                   'require_second_confirm': bool(body.require_second_confirm),
                   'enabled': bool(body.enabled)})
    pols = _policies(tool_id)
    return _pol_out(next(p for p in pols if int(p['id']) == pid))


@router.patch('/tools/{tool_id}/policies/{policy_id}', summary='修改工具策略')
def patch_tool_policy(tool_id: int, policy_id: int, body: PolicyPatch,
                      actor: CurrentActor = Depends(_admin)):
    with chat_engine.connect() as conn:
        row = conn.execute(text("""
            SELECT * FROM office.tool_policy WHERE id = :i AND tool_id = :t"""),
            {'i': int(policy_id), 't': int(tool_id)}).mappings().first()
    if row is None:
        _err(404, 'POLICY_NOT_FOUND', '策略不存在：%s' % policy_id)
    data = body.model_dump(exclude_unset=True)
    allowed = {'subject_type', 'subject_value', 'allow', 'max_batch',
               'require_second_confirm', 'rate_limit', 'effective_from', 'effective_to',
               'enabled'}
    data = {k: v for k, v in data.items() if k in allowed}
    merged = dict(row)
    merged.update(data)
    _check_policy_fields(merged['subject_type'], merged['subject_value'],
                         merged['max_batch'])
    sv = '' if merged['subject_type'] == 'all' else str(merged['subject_value']).strip()
    sets = ['subject_type = :st', 'subject_value = :sv', 'allow = :allow',
            'max_batch = :mb', 'require_second_confirm = :n2',
            'rate_limit = CAST(:rl AS jsonb)',
            'effective_from = CAST(:ef AS timestamptz)',
            'effective_to = CAST(:et AS timestamptz)',
            'enabled = :enabled', 'updated_by = :by', 'updated_at = now()']
    with chat_engine.begin() as conn:
        conn.execute(text('UPDATE office.tool_policy SET ' + ', '.join(sets) + ' WHERE id = :i'), {
            'i': int(policy_id), 'st': merged['subject_type'], 'sv': sv,
            'allow': bool(merged['allow']), 'mb': int(merged['max_batch']),
            'n2': bool(merged['require_second_confirm']),
            'rl': json.dumps(merged.get('rate_limit') or {}, ensure_ascii=False),
            'ef': _datetime_or_none(merged.get('effective_from')),
            'et': _datetime_or_none(merged.get('effective_to')),
            'enabled': 1 if merged.get('enabled') else 0, 'by': actor.username,
        })
    _audit('tool.policy', actor, resource_id=int(policy_id), resource_name=str(tool_id),
           detail={'tool_id': int(tool_id), 'op': 'patch', 'fields': sorted(data.keys()),
                   'allow': bool(merged['allow']), 'max_batch': int(merged['max_batch']),
                   'require_second_confirm': bool(merged['require_second_confirm'])})
    return _pol_out(next(p for p in _policies(tool_id) if int(p['id']) == int(policy_id)))
