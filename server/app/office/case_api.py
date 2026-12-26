# -*- coding: utf-8 -*-
"""事项引擎接口（CASE-01）。

用户侧（`/api/office`，功能码 `office.chat`）：
- GET  /cases/defs                       启用的事项定义（前端展示可用事项）
- GET  /cases/runs                       我的事项运行（最近 N 条）
- GET  /cases/runs/{run_id}              事项运行详情（本人或管理员）
- POST /cases/runs/{run_id}/confirm      本人确认（走现有草稿确认：令牌/七关/审计）
- POST /cases/runs/{run_id}/cancel       本人取消（撤销草稿，不提交）

管理侧（`/api/office/admin`，功能码 `office.admin.config`）：
- GET  /cases                            全部事项定义（含停用）
- GET  /cases/{case_id}                  事项定义详情
- POST /cases                            新建或按 code 覆盖（AP-01 接入包导入同一服务函数）
- PUT  /cases/{case_id}                  修改（version_no+1）
- POST /cases/{case_id}/toggle           启用/停用
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel

from app.office import cases as office_cases
from app.office import policy as office_policy

logger = logging.getLogger(__name__)

router = APIRouter(prefix='/office', tags=['办公平台-事项'])
admin_router = APIRouter(prefix='/office/admin', tags=['办公平台-管理-事项'])

_CHAT_FUNCTION = 'office.chat'
_ADMIN_FUNCTION = 'office.admin.config'


class ConfirmIn(BaseModel):
    second_ack: bool = False
    state_hash: str = ''


def _err(status: int, code: str, message: str):
    raise HTTPException(status_code=status, detail={'code': code, 'message': message})


def _bad_case(exc: Exception):
    _err(400, 'BAD_CASE_DEF', str(exc)[:300])


def _is_admin(actor) -> bool:
    return bool(getattr(actor, 'is_admin', False)) or office_policy.function_allowed(
        actor, 'office.admin.audit')


def _audit(action: str, actor, *, resource_id, resource_name: str, detail: dict) -> None:
    try:
        from app.core.database import SessionLocal
        from app.services import audit as audit_svc

        db = SessionLocal()
        try:
            audit_svc.log_action(db, actor=actor, action=action,
                                 resource_type='office_case_def', resource_id=resource_id,
                                 resource_name=(resource_name or '')[:250],
                                 detail=detail, result='success', commit=True)
        finally:
            db.close()
    except Exception as exc:                            # noqa: BLE001 - 审计失败不回滚配置
        logger.warning('case_def audit failed (%s): %s', action, exc)


# ── 用户侧 ──────────────────────────────────────────────────────────────

@router.get('/cases/defs', summary='可用事项定义')
def list_case_defs(actor=Depends(office_policy.require_function(_CHAT_FUNCTION))):
    return {'items': [office_cases.case_public(d)
                      for d in office_cases.list_defs(enabled_only=True)]}


@router.get('/cases/runs', summary='我的事项运行')
def list_case_runs(actor=Depends(office_policy.require_function(_CHAT_FUNCTION)),
                   limit: int = 30, status: str | None = None):
    return {'items': office_cases.list_runs(actor, limit=limit, status=status)}


@router.get('/cases/runs/{run_id}', summary='事项运行详情')
def get_case_run(run_id: int,
                 actor=Depends(office_policy.require_function(_CHAT_FUNCTION))):
    run = office_cases.get_run(run_id, actor)
    if run is None:
        _err(404, 'CASE_NOT_FOUND', '没有这个事项运行')
    if run.get('actor_login') != str(getattr(actor, 'username', '') or '') and not _is_admin(actor):
        _err(403, 'CASE_FORBIDDEN', '只能查看自己的事项运行')
    return run


@router.post('/cases/runs/{run_id}/confirm', summary='本人确认事项（复用草稿确认/令牌/七关/审计）')
def confirm_case_run(run_id: int, body: ConfirmIn | None = None,
                     actor=Depends(office_policy.require_function(_CHAT_FUNCTION))):
    from app.actions import executor

    try:
        return office_cases.confirm(
            actor, run_id, second_ack=bool(body and body.second_ack),
            state_hash=(body.state_hash if body else ''), notify=True)
    except executor.ActionError as exc:
        _err(exc.status, exc.code, exc.message)


@router.post('/cases/runs/{run_id}/cancel', summary='本人取消事项（不提交）')
def cancel_case_run(run_id: int,
                    actor=Depends(office_policy.require_function(_CHAT_FUNCTION))):
    from app.actions import executor

    try:
        return office_cases.cancel(actor, run_id)
    except executor.ActionError as exc:
        _err(exc.status, exc.code, exc.message)


# ── 管理侧 ──────────────────────────────────────────────────────────────

@admin_router.get('/cases', summary='事项定义列表（含停用）')
def admin_list_cases(actor=Depends(office_policy.require_function(_ADMIN_FUNCTION))):
    return {'items': office_cases.list_defs(enabled_only=False),
            'total': len(office_cases.list_defs(enabled_only=False))}


@admin_router.get('/cases/{case_id}', summary='事项定义详情')
def admin_get_case(case_id: int,
                   actor=Depends(office_policy.require_function(_ADMIN_FUNCTION))):
    d = office_cases.get_def(case_id=case_id)
    if d is None:
        _err(404, 'CASE_DEF_NOT_FOUND', '没有这个事项定义')
    return d


@admin_router.post('/cases', summary='新建/按 code 覆盖事项定义')
def admin_upsert_case(body: dict = Body(...),
                      actor=Depends(office_policy.require_function(_ADMIN_FUNCTION))):
    try:
        out = office_cases.upsert_def(body, actor_login=str(getattr(actor, 'username', '')))
    except ValueError as exc:
        _bad_case(exc)
    _audit('case_def.create' if out.get('created') else 'case_def.update', actor,
           resource_id=out.get('id'), resource_name=str(out.get('code') or ''),
           detail={'code': out.get('code'), 'version_no': out.get('version_no')})
    return out


@admin_router.put('/cases/{case_id}', summary='修改事项定义')
def admin_update_case(case_id: int, body: dict = Body(...),
                      actor=Depends(office_policy.require_function(_ADMIN_FUNCTION))):
    cur = office_cases.get_def(case_id=case_id)
    if cur is None:
        _err(404, 'CASE_DEF_NOT_FOUND', '没有这个事项定义')
    payload = dict(body or {})
    payload['code'] = payload.get('code') or cur['code']
    if payload['code'] != cur['code']:
        other = office_cases.get_def(code=payload['code'])
        if other is not None and other['id'] != cur['id']:
            _err(409, 'CASE_CODE_EXISTS', '事项 code 已存在：%s' % payload['code'])
    try:
        out = office_cases.upsert_def(payload,
                                      actor_login=str(getattr(actor, 'username', '')))
    except ValueError as exc:
        _bad_case(exc)
    _audit('case_def.update', actor, resource_id=out.get('id'),
           resource_name=str(out.get('code') or ''),
           detail={'code': out.get('code'), 'version_no': out.get('version_no'),
                   'case_id': case_id})
    return out


@admin_router.post('/cases/{case_id}/toggle', summary='启用/停用事项定义')
def admin_toggle_case(case_id: int, body: dict = Body(...),
                      actor=Depends(office_policy.require_function(_ADMIN_FUNCTION))):
    enabled = body.get('enabled')
    if not isinstance(enabled, bool):
        _err(400, 'BAD_CASE_DEF', 'enabled 必须是布尔值')
    out = office_cases.set_enabled(case_id, enabled,
                                   actor_login=str(getattr(actor, 'username', '')))
    if out is None:
        _err(404, 'CASE_DEF_NOT_FOUND', '没有这个事项定义')
    _audit('case_def.toggle', actor, resource_id=out.get('id'),
           resource_name=str(out.get('code') or ''),
           detail={'code': out.get('code'), 'enabled': out.get('enabled')})
    return out
