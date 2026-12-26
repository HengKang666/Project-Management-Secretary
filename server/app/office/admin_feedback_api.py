# -*- coding: utf-8 -*-
"""管理后台-反馈处理子路由（FB-01 / B09）：前缀 `/api/office/admin/feedback`。

- `GET   /cases`                队列/筛选（status/owner/category/target/type/overdue/q/from/to）
- `GET   /cases/{id}`           详情（处理单 + 事件 + base.audit_log 时间线）
- `PATCH /cases/{id}`           更新状态/owner/分类/去向/优先级/resolution 等（状态按状态机）
- `POST  /cases/{id}/transition` 只做状态迁移（等价 PATCH 只传 status）

权限：功能码 `office.admin.feedback` 可管全部；数据责任人（登录名==owner_login）可处理
自己名下的单（不可改负责人）；其余 403。状态迁移非法 409 CASE_STATE。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.core.deps import CurrentActor, get_current_actor
from app.office import corrections, eval_cases, feedback_cases, feedback_events as FE

router = APIRouter(prefix='/office/admin/feedback', tags=['办公平台-管理-反馈'])


class CasePatchIn(BaseModel):
    status: str | None = None
    owner_login: str | None = None
    category: str | None = None
    target: str | None = None
    priority: str | None = None
    resolution: Any | None = None
    resolution_note: str | None = None
    reject_reason: str | None = None
    note: str | None = None


class TransitionIn(BaseModel):
    to: str = ''
    note: str = ''
    reject_reason: str = ''


class CorrectionIn(BaseModel):
    target_type: str = ''
    target_code: str = ''
    target_id: int | None = None
    kind: str = ''
    base_version: str = ''
    after_snapshot: dict | None = None
    proposed_value: dict | None = None
    before_snapshot: dict | None = None
    current_value: dict | None = None
    evidence: dict | None = None


class CorrectionPatchIn(BaseModel):
    target_code: str | None = None
    target_id: int | None = None
    kind: str | None = None
    base_version: str | None = None
    after_snapshot: dict | None = None
    proposed_value: dict | None = None
    before_snapshot: dict | None = None
    evidence: dict | None = None


class CorrectionReviewIn(BaseModel):
    decision: str = ''
    note: str = ''
    merged_into: int | None = None


class CorrectionPublishIn(BaseModel):
    eval_run_id: int | None = None
    eval_result: dict | None = None
    passed: bool | None = None
    summary: str = ''
    reason: str = ''
    effective: str = 'next_request'
    note: str = ''


class EvalCaseIn(BaseModel):
    question: str | None = None
    expect: dict | None = None
    context: dict | None = None
    category: str | None = None
    correction_id: int | None = None


def _err(status: int, code: str, message: str):
    raise HTTPException(status_code=status, detail={'code': code, 'message': message})


def _raise(exc: FE.FeedbackError):
    raise HTTPException(status_code=exc.status,
                        detail={'code': exc.code, 'message': exc.message})


def _dump_set(body: BaseModel) -> dict:
    if hasattr(body, 'model_dump'):
        return body.model_dump(exclude_unset=True)
    return body.dict(exclude_unset=True)


@router.get('/cases', summary='反馈处理单队列（管理员全部；数据责任人只看名下）')
def list_cases(status: str | None = None,
               owner: str | None = None,
               owner_login: str | None = None,
               category: str | None = None,
               target: str | None = None,
               type_: str | None = Query(None, alias='type'),
               overdue: str | None = None,
               q: str | None = None,
               date_from: str | None = Query(None, alias='from'),
               date_to: str | None = Query(None, alias='to'),
               limit: int = Query(50, ge=1, le=200),
               offset: int = Query(0, ge=0),
               actor: CurrentActor = Depends(get_current_actor)):
    try:
        return feedback_cases.list_cases(
            actor, status=status, owner_login=(owner_login or owner), category=category,
            target=target, type_=type_, overdue=overdue, q=q, date_from=date_from,
            date_to=date_to, limit=limit, offset=offset)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.get('/cases/{case_id}', summary='反馈处理单详情（含事件与审计时间线）')
def case_detail(case_id: int, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return feedback_cases.get_case_detail(actor, case_id)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.patch('/cases/{case_id}', summary='更新处理单（状态/owner/分类/去向/resolution）')
def patch_case(case_id: int, body: CasePatchIn,
               actor: CurrentActor = Depends(get_current_actor)):
    try:
        return feedback_cases.patch_case(actor, case_id, _dump_set(body))
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/cases/{case_id}/transition', summary='处理单状态迁移（按状态机校验）')
def transition_case(case_id: int, body: TransitionIn,
                    actor: CurrentActor = Depends(get_current_actor)):
    try:
        return feedback_cases.transition_case(
            actor, case_id, body.to, note=body.note, reject_reason=body.reject_reason)
    except FE.FeedbackError as exc:
        _raise(exc)


# ── 纠错候选（FB-02）────────────────────────────────────────────────────

@router.get('/cases/{case_id}/corrections', summary='处理单的纠错候选列表')
@router.get('/cases/{case_id}/candidates', summary='处理单的纠错候选列表（别名）')
def list_case_corrections(case_id: int, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return corrections.list_corrections_for_case(actor, case_id)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/cases/{case_id}/corrections', status_code=201,
             summary='为处理单创建纠错候选（draft）')
@router.post('/cases/{case_id}/candidates', status_code=201,
             summary='为处理单创建纠错候选（draft，别名）')
def create_correction(case_id: int, body: CorrectionIn,
                      actor: CurrentActor = Depends(get_current_actor)):
    try:
        return corrections.create_correction(actor, case_id, _dump_set(body))
    except FE.FeedbackError as exc:
        _raise(exc)


@router.get('/corrections/{correction_id}', summary='纠错候选详情')
def correction_detail(correction_id: int, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return corrections.get_correction(actor, correction_id)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.patch('/corrections/{correction_id}', summary='修改纠错候选（draft/submitted）')
def correction_patch(correction_id: int, body: CorrectionPatchIn,
                     actor: CurrentActor = Depends(get_current_actor)):
    try:
        return corrections.patch_correction(actor, correction_id, _dump_set(body))
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/corrections/{correction_id}/submit', summary='提交纠错候选待审核')
def correction_submit(correction_id: int,
                      actor: CurrentActor = Depends(get_current_actor)):
    try:
        return corrections.submit_correction(actor, correction_id)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/corrections/{correction_id}/review', summary='审核纠错候选（approve/reject）')
def correction_review(correction_id: int, body: CorrectionReviewIn,
                      actor: CurrentActor = Depends(get_current_actor)):
    try:
        return corrections.review_correction(
            actor, correction_id, body.decision, note=body.note,
            merged_into=body.merged_into)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/corrections/{correction_id}/publish',
             summary='发布已审核纠错候选（建 config_change 并执行发布）')
def correction_publish(correction_id: int, body: CorrectionPublishIn | None = None,
                       actor: CurrentActor = Depends(get_current_actor)):
    try:
        return corrections.publish_correction(
            actor, correction_id, _dump_set(body) if body is not None else {})
    except FE.FeedbackError as exc:
        _raise(exc)


# ── 评测题沉淀（FB-02；EVAL-01 接后续入 suite/跑 regression）────────────

@router.get('/cases/{case_id}/eval-cases', summary='处理单关联的评测题')
def case_eval_cases(case_id: int, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return eval_cases.list_eval_cases(actor, case_id=case_id, limit=200)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/cases/{case_id}/eval-cases', status_code=201,
             summary='从处理单手工创建/补全评测题')
def case_eval_case_create(case_id: int, body: EvalCaseIn,
                          actor: CurrentActor = Depends(get_current_actor)):
    try:
        return eval_cases.create_manual(actor, case_id, _dump_set(body))
    except FE.FeedbackError as exc:
        _raise(exc)


@router.get('/eval-cases', summary='评测题列表')
def eval_case_list(status: str | None = None, case_id: int | None = None,
                   correction_id: int | None = None,
                   limit: int = Query(50, ge=1, le=200),
                   offset: int = Query(0, ge=0),
                   actor: CurrentActor = Depends(get_current_actor)):
    try:
        return eval_cases.list_eval_cases(
            actor, status=status, case_id=case_id, correction_id=correction_id,
            limit=limit, offset=offset)
    except FE.FeedbackError as exc:
        _raise(exc)


@router.post('/eval-cases/{eval_case_id}/approve', summary='审核评测题（new→approved）')
def eval_case_approve(eval_case_id: int,
                      body: EvalCaseIn | None = None,
                      actor: CurrentActor = Depends(get_current_actor)):
    try:
        note = ''
        if body is not None and getattr(body, 'question', None):
            note = str(body.question)
        return eval_cases.approve_eval_case(actor, eval_case_id, note=note)
    except FE.FeedbackError as exc:
        _raise(exc)
