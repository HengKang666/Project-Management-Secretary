# -*- coding: utf-8 -*-
"""反馈子路由（FB-01 / B09）：`/api/office`。

- `POST /api/office/messages/{message_id}/feedback`  对秘书/机器人回答（消息）显式反馈
- `POST /api/office/runs/{run_id}/feedback`          对一次 run 的显式反馈
- `GET  /api/office/feedback/mine`                   我提交的显式反馈与处理进度（只本人）
- `POST /api/office/feedback/implicit`               前端 beacon：只收 copy/adopt（其余由服务端钩子写）

显式 body：`{type: useful|useless|correction|not_found, content?, reason_tags?, flavor?,
target?, query?, client_token?, channel?, payload?}`。缺回答快照 → 422 FEEDBACK_SNAPSHOT_REQUIRED。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel

from app.core.database import chat_engine
from app.core.deps import CurrentActor, get_current_actor
from app.office import (config_change, feedback_cases, feedback_events as FE,
                        feedback_metrics, org_memory)

router = APIRouter(prefix='/office', tags=['办公平台-反馈'])


class FeedbackIn(BaseModel):
    type: str = ''
    signal_type: str = ''
    content: str = ''
    note: str = ''
    flavor: str = ''
    query: str = ''
    reason_tags: list[str] = []
    target: dict | None = None
    expected: str = ''
    corrected_answer: str = ''
    target_type: str = ''
    target_id: str = ''
    client_token: str = ''
    channel: str = ''
    payload: dict | None = None
    metric_refs: list = []


class ImplicitIn(BaseModel):
    signal_type: str = ''
    run_id: str | None = None
    message_id: int | None = None
    target: dict | None = None
    client_token: str = ''
    channel: str = ''
    payload: dict | None = None


def _err(status: int, code: str, message: str):
    raise HTTPException(status_code=status, detail={'code': code, 'message': message})


def _dump(body: BaseModel) -> dict:
    if hasattr(body, 'model_dump'):
        return body.model_dump()
    return body.dict()


def _raise(exc: FE.FeedbackError):
    raise HTTPException(status_code=exc.status,
                        detail={'code': exc.code, 'message': exc.message})


def _submit(actor: CurrentActor, body: FeedbackIn, kind: str, key, response: Response):
    try:
        result = feedback_cases.submit_explicit(actor, _dump(body), kind, key)
    except FE.FeedbackError as exc:
        _raise(exc)
    response.status_code = 200 if result.get('dedupe') == 'duplicate' else 201
    return result


@router.post('/messages/{message_id}/feedback', summary='对一条回答消息提交反馈（只本人可复盘的回答）')
def message_feedback(message_id: int, body: FeedbackIn, response: Response,
                     actor: CurrentActor = Depends(get_current_actor)):
    return _submit(actor, body, 'message', message_id, response)


@router.post('/runs/{run_id}/feedback', summary='对一次运行的回答提交反馈（只本人）')
def run_feedback(run_id: str, body: FeedbackIn, response: Response,
                 actor: CurrentActor = Depends(get_current_actor)):
    return _submit(actor, body, 'run', run_id, response)


@router.get('/feedback/mine', summary='我的反馈与处理进度（只本人）')
def my_feedback(limit: int = Query(50, ge=1, le=200),
                offset: int = Query(0, ge=0),
                actor: CurrentActor = Depends(get_current_actor)):
    try:
        return feedback_cases.list_mine(actor, limit=limit, offset=offset)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/feedback/implicit', summary='前端隐式信号（只接受 copy/adopt）')
def implicit_feedback(body: ImplicitIn, response: Response,
                      actor: CurrentActor = Depends(get_current_actor)):
    sig = str(body.signal_type or '').strip().lower()
    if sig not in FE.FRONTEND_IMPLICIT_SIGNALS:
        _err(400, 'FEEDBACK_SIGNAL_NOT_ALLOWED',
             '前端只能上报 copy/adopt；其余信号由服务端钩子写入')
    target = body.target if isinstance(body.target, dict) else {}
    run_id = body.run_id or target.get('run_id') or target.get('answer_run_id')
    message_id = body.message_id
    if message_id is None:
        message_id = target.get('answer_message_id') or target.get('message_id')
    if not run_id and message_id is None:
        _err(400, 'FEEDBACK_TARGET_REQUIRED', '需要 run_id 或 message_id')
    try:
        with chat_engine.connect() as conn:
            if run_id:
                t = FE.resolve_run_target(conn, run_id, actor, require_snapshot=False)
            else:
                t = FE.resolve_message_target(conn, int(message_id), actor,
                                              require_snapshot=False)
        result = FE.record_implicit(
            sig, actor, run_id=t.get('run_id'), message_id=t.get('message_id'),
            conversation_id=t.get('conversation_id'), session_id=t.get('session_id'),
            context={'route': t.get('route_code'), 'model': t.get('model')},
            payload=body.payload or {}, channel=body.channel or 'secretary',
            client_token=body.client_token or '')
    except FE.FeedbackError as exc:
        _raise(exc)
    response.status_code = 200 if result.get('dedupe') == 'duplicate' else 201
    return result


# ── 度量（FB-02）────────────────────────────────────────────────────────

@router.get('/feedback/metrics', summary='反馈度量（管理员；实算不编数）')
def feedback_metrics_api(date_from: str | None = Query(None, alias='from'),
                         date_to: str | None = Query(None, alias='to'),
                         group_by: str | None = None,
                         category: str | None = None,
                         actor: CurrentActor = Depends(get_current_actor)):
    try:
        return feedback_metrics.compute_metrics(
            actor, date_from=date_from, date_to=date_to, group_by=group_by,
            category=category)
    except FE.FeedbackError as exc:
        _raise(exc)


# ── 配置变更（FB-02）────────────────────────────────────────────────────

class ConfigChangeIn(BaseModel):
    correction_id: int | None = None
    case_id: int | None = None
    change_kind: str = ''
    target_type: str = ''
    target_code: str = ''
    target_id: int | None = None
    from_version: str | None = None
    to_version: str = ''
    diff: dict | None = None
    after_snapshot: dict | None = None
    before_snapshot: dict | None = None
    summary: str = ''
    reason: str = ''
    effective: str = 'next_request'


class ConfigEvalIn(BaseModel):
    eval_run_id: int | None = None
    eval_result: dict | None = None
    passed: bool | None = None


class ConfigRejectIn(BaseModel):
    reason: str = ''
    note: str = ''


class ConfigRollbackIn(BaseModel):
    reason: str = ''
    note: str = ''


def _dump_all(body: BaseModel | None) -> dict:
    if body is None:
        return {}
    if hasattr(body, 'model_dump'):
        return body.model_dump()
    return body.dict()


def _dump_set2(body: BaseModel | None) -> dict:
    if body is None:
        return {}
    if hasattr(body, 'model_dump'):
        return body.model_dump(exclude_unset=True)
    return body.dict(exclude_unset=True)


@router.get('/config-changes', summary='配置变更列表（管理员）')
def list_config_changes(status: str | None = None, change_kind: str | None = None,
                        target_type: str | None = None, case_id: int | None = None,
                        correction_id: int | None = None,
                        limit: int = Query(50, ge=1, le=200),
                        offset: int = Query(0, ge=0),
                        actor: CurrentActor = Depends(get_current_actor)):
    try:
        return config_change.list_changes(
            actor, status=status, change_kind=change_kind, target_type=target_type,
            case_id=case_id, correction_id=correction_id, limit=limit, offset=offset)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/config-changes', status_code=201, summary='创建配置变更（draft）')
def create_config_change(body: ConfigChangeIn,
                         actor: CurrentActor = Depends(get_current_actor)):
    try:
        change_id = config_change.create_change(actor, _dump_all(body))
        return config_change.get_change(actor, change_id)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.get('/config-changes/{change_id}', summary='配置变更详情')
def config_change_detail(change_id: int,
                         actor: CurrentActor = Depends(get_current_actor)):
    try:
        return config_change.get_change(actor, change_id)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/config-changes/{change_id}/evaluate', summary='评测（draft→evaluated）')
def config_change_evaluate(change_id: int, body: ConfigEvalIn | None = None,
                           actor: CurrentActor = Depends(get_current_actor)):
    try:
        return config_change.evaluate_change(actor, change_id, _dump_all(body))
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/config-changes/{change_id}/approve', summary='审核通过（evaluated→approved）')
def config_change_approve(change_id: int, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return config_change.approve_change(actor, change_id, {})
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/config-changes/{change_id}/reject', summary='驳回配置变更')
def config_change_reject(change_id: int, body: ConfigRejectIn | None = None,
                         actor: CurrentActor = Depends(get_current_actor)):
    try:
        return config_change.reject_change(actor, change_id, _dump_all(body))
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/config-changes/{change_id}/publish', summary='发布（合并版本并切 CORE-01 配置快照）')
def config_change_publish(change_id: int, body: dict | None = None,
                          actor: CurrentActor = Depends(get_current_actor)):
    try:
        return config_change.publish_change(actor, change_id, body or {})
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/config-changes/{change_id}/rollback', summary='回滚已发布变更（新建 rollback 记录）')
def config_change_rollback(change_id: int, body: ConfigRollbackIn | None = None,
                           actor: CurrentActor = Depends(get_current_actor)):
    try:
        return config_change.rollback_change(actor, change_id, _dump_all(body))
    except FE.FeedbackError as exc:
        _raise(exc)


# ── 组织标准 office.org_memory（FB-02）──────────────────────────────────

class StandardIn(BaseModel):
    kind: str = 'standard'
    text: str = ''
    role_codes: list[str] | None = None
    org_scope: dict | None = None
    source_memory_id: int | None = None
    replaces_id: int | None = None


class StandardPatchIn(BaseModel):
    kind: str | None = None
    text: str | None = None
    role_codes: list[str] | None = None
    org_scope: dict | None = None


class StandardPublishIn(BaseModel):
    note: str = ''
    replaces_id: int | None = None


@router.get('/admin/memory-standards', summary='组织标准列表（office.admin.memory）')
def memory_standards_list(status: str | None = None, kind: str | None = None,
                          limit: int = Query(50, ge=1, le=200),
                          offset: int = Query(0, ge=0),
                          actor: CurrentActor = Depends(get_current_actor)):
    try:
        return org_memory.list_standards(actor, status=status, kind=kind,
                                         limit=limit, offset=offset)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/admin/memory-standards', status_code=201,
             summary='提交组织标准建议（pending；管理员建）')
def memory_standard_create(body: StandardIn,
                           actor: CurrentActor = Depends(get_current_actor)):
    try:
        return org_memory.submit_standard(actor, _dump_all(body), require_admin=True)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.get('/admin/memory-standards/{standard_id}', summary='组织标准详情')
def memory_standard_detail(standard_id: int,
                           actor: CurrentActor = Depends(get_current_actor)):
    try:
        return org_memory.get_standard(actor, standard_id)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.patch('/admin/memory-standards/{standard_id}', summary='修改 pending 的组织标准')
def memory_standard_patch(standard_id: int, body: StandardPatchIn,
                          actor: CurrentActor = Depends(get_current_actor)):
    try:
        return org_memory.patch_standard(actor, standard_id, _dump_set2(body))
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/admin/memory-standards/{standard_id}/publish',
             summary='审核发布组织标准（pending→published）')
def memory_standard_publish(standard_id: int, body: StandardPublishIn | None = None,
                            actor: CurrentActor = Depends(get_current_actor)):
    try:
        data = _dump_all(body)
        return org_memory.publish_standard(
            actor, standard_id, note=data.get('note') or '',
            replaces_id=data.get('replaces_id'))
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/admin/memory-standards/{standard_id}/retire', summary='停用组织标准')
def memory_standard_retire(standard_id: int, body: StandardPublishIn | None = None,
                           actor: CurrentActor = Depends(get_current_actor)):
    try:
        data = _dump_all(body)
        return org_memory.retire_standard(actor, standard_id,
                                          reason=data.get('note') or '')
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/admin/memory-standards/{standard_id}/rollback',
             summary='回滚组织标准到上一版本（新建 published 版本）')
def memory_standard_rollback(standard_id: int, body: StandardPublishIn | None = None,
                             actor: CurrentActor = Depends(get_current_actor)):
    try:
        data = _dump_all(body)
        return org_memory.rollback_standard(actor, standard_id,
                                            reason=data.get('note') or '')
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/memory/standards', status_code=201,
             summary='本人提交组织标准建议（只能进 pending）')
def memory_standard_submit_mine(body: StandardIn,
                                actor: CurrentActor = Depends(get_current_actor)):
    try:
        return org_memory.submit_standard(actor, _dump_all(body), require_admin=False)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.get('/memory/standards/mine', summary='我提交的组织标准建议')
def memory_standards_mine(limit: int = Query(50, ge=1, le=200),
                          offset: int = Query(0, ge=0),
                          actor: CurrentActor = Depends(get_current_actor)):
    try:
        return org_memory.list_mine(actor, limit=limit, offset=offset)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/memory/standards/{standard_id}/publish',
             summary='审核发布组织标准（office.admin.memory）')
def memory_standard_publish_user_route(standard_id: int,
                                       body: StandardPublishIn | None = None,
                                       actor: CurrentActor = Depends(get_current_actor)):
    try:
        data = _dump_all(body)
        return org_memory.publish_standard(
            actor, standard_id, note=data.get('note') or '',
            replaces_id=data.get('replaces_id'))
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/memory/standards/{standard_id}/retire',
             summary='停用组织标准（office.admin.memory）')
def memory_standard_retire_user_route(standard_id: int,
                                      body: StandardPublishIn | None = None,
                                      actor: CurrentActor = Depends(get_current_actor)):
    try:
        data = _dump_all(body)
        return org_memory.retire_standard(actor, standard_id,
                                          reason=data.get('note') or '')
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/memory/standards/{standard_id}/rollback',
             summary='回滚组织标准（office.admin.memory）')
def memory_standard_rollback_user_route(standard_id: int,
                                        body: StandardPublishIn | None = None,
                                        actor: CurrentActor = Depends(get_current_actor)):
    try:
        data = _dump_all(body)
        return org_memory.rollback_standard(actor, standard_id,
                                            reason=data.get('note') or '')
    except FE.FeedbackError as exc:
        _raise(exc)
