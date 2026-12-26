# -*- coding: utf-8 -*-
"""管理后台-评测子路由（EVAL-01 / B10）：前缀 `/api/office/admin/eval`。

- 题源 office.eval_case：`/cases` 列表/新增/详情/PATCH、`/cases/{id}/approve|reject|retire`
  （或 `/review`）、`/cases/{id}/to-suite`（追加进 qa.eval_suite.questions，幂等）。
- 题集/跑分/对比：`/suites`、`/run`、`/runs`、`/runs/{id}`、`/compare`
  （复用 app/api/v1/eval.py 的 run_suite / compare_runs 与 qa.eval_*）。
- 权限：全部要求功能码 `office.admin.eval`。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.api.v1 import eval as eval_mod
from app.core.deps import CurrentActor
from app.office import eval_cases, feedback_events as FE, policy as office_policy

router = APIRouter(prefix='/office/admin/eval', tags=['办公平台-管理-评测'])

_ADMIN_FUNCTION = 'office.admin.eval'


def _admin(actor: CurrentActor = Depends(
        office_policy.require_function(_ADMIN_FUNCTION))) -> CurrentActor:
    return actor


def _err(status: int, code: str, message: str):
    raise HTTPException(status_code=status, detail={'code': code, 'message': message})


def _raise_feedback(exc: FE.FeedbackError):
    raise HTTPException(status_code=exc.status,
                        detail={'code': exc.code, 'message': exc.message})


def _raise_eval(exc: eval_mod.EvalError):
    raise HTTPException(status_code=exc.status,
                        detail={'code': 'EVAL_ERROR', 'message': exc.message})


def _dump_all(body: BaseModel | None) -> dict:
    if body is None:
        return {}
    if hasattr(body, 'model_dump'):
        return body.model_dump()
    return body.dict()


def _dump_set(body: BaseModel | None) -> dict:
    if body is None:
        return {}
    if hasattr(body, 'model_dump'):
        return body.model_dump(exclude_unset=True)
    return body.dict(exclude_unset=True)


class EvalCaseIn(BaseModel):
    case_id: int | None = None
    correction_id: int | None = None
    question: str | None = None
    expect: dict | None = None
    expected: dict | None = None
    context: dict | None = None
    category: str | None = None
    cls: str | None = None
    rubric: str | None = None
    difficulty: str | None = None
    enabled: bool | None = None
    owner_login: str | None = None
    note: str | None = None


class EvalCasePatchIn(BaseModel):
    question: str | None = None
    expect: dict | None = None
    expected: dict | None = None
    context: dict | None = None
    category: str | None = None
    cls: str | None = None
    rubric: str | None = None
    difficulty: str | None = None
    enabled: bool | None = None
    owner_login: str | None = None
    note: str | None = None


class ReviewIn(BaseModel):
    decision: str = ''
    note: str = ''


class ReviewActionIn(BaseModel):
    note: str = ''


class ToSuiteIn(BaseModel):
    suite_id: int | None = None
    suite_name: str | None = None
    target: str | None = None


class SuiteIn(BaseModel):
    name: str = '题集'
    note: str = ''
    questions: list | None = None


class RunIn(BaseModel):
    suite_id: int
    limit: int | None = 0
    tag: str | None = None


# ── 题源 office.eval_case ────────────────────────────────────────────────

@router.get('/cases', summary='评测题列表（office.eval_case）')
def list_cases(status: str | None = None, case_id: int | None = None,
               correction_id: int | None = None, category: str | None = None,
               q: str | None = None, enabled: bool | None = None,
               limit: int = Query(50, ge=1, le=200),
               offset: int = Query(0, ge=0),
               actor: CurrentActor = Depends(_admin)):
    try:
        return eval_cases.list_eval_cases(
            actor, status=status, case_id=case_id, correction_id=correction_id,
            category=category, q=q, enabled=enabled, limit=limit, offset=offset)
    except FE.FeedbackError as exc:
        _raise_feedback(exc)


@router.post('/cases', status_code=201, summary='新增评测题（可来自反馈处理单）')
def create_case(body: EvalCaseIn, actor: CurrentActor = Depends(_admin)):
    data = _dump_all(body)
    try:
        if body.case_id is not None:
            return eval_cases.create_manual(actor, int(body.case_id), data)
        return eval_cases.create_standalone(actor, data)
    except FE.FeedbackError as exc:
        _raise_feedback(exc)


@router.get('/cases/{case_id}', summary='评测题详情')
def case_detail(case_id: int, actor: CurrentActor = Depends(_admin)):
    try:
        return eval_cases.get_eval_case(actor, case_id)
    except FE.FeedbackError as exc:
        _raise_feedback(exc)


@router.patch('/cases/{case_id}', summary='修改评测题（题干/期望/上下文/启停）')
def case_patch(case_id: int, body: EvalCasePatchIn,
               actor: CurrentActor = Depends(_admin)):
    try:
        return eval_cases.patch_eval_case(actor, case_id, _dump_set(body))
    except FE.FeedbackError as exc:
        _raise_feedback(exc)


@router.post('/cases/{case_id}/review', summary='审核评测题（approve/reject/retire）')
def case_review(case_id: int, body: ReviewIn,
                actor: CurrentActor = Depends(_admin)):
    try:
        return eval_cases.review_eval_case(actor, case_id, body.decision, note=body.note)
    except FE.FeedbackError as exc:
        _raise_feedback(exc)


@router.post('/cases/{case_id}/approve', summary='审核通过评测题（new→approved）')
def case_approve(case_id: int, body: ReviewActionIn | None = None,
                 actor: CurrentActor = Depends(_admin)):
    try:
        return eval_cases.review_eval_case(
            actor, case_id, 'approve', note=(body.note if body else ''))
    except FE.FeedbackError as exc:
        _raise_feedback(exc)


@router.post('/cases/{case_id}/reject', summary='驳回评测题')
def case_reject(case_id: int, body: ReviewActionIn | None = None,
                actor: CurrentActor = Depends(_admin)):
    try:
        return eval_cases.review_eval_case(
            actor, case_id, 'reject', note=(body.note if body else ''))
    except FE.FeedbackError as exc:
        _raise_feedback(exc)


@router.post('/cases/{case_id}/retire', summary='退役评测题')
def case_retire(case_id: int, body: ReviewActionIn | None = None,
                actor: CurrentActor = Depends(_admin)):
    try:
        return eval_cases.review_eval_case(
            actor, case_id, 'retire', note=(body.note if body else ''))
    except FE.FeedbackError as exc:
        _raise_feedback(exc)


@router.post('/cases/{case_id}/to-suite', summary='评测题追加进 qa.eval_suite（幂等）')
def case_to_suite(case_id: int, body: ToSuiteIn | None = None,
                  actor: CurrentActor = Depends(_admin)):
    body = body or ToSuiteIn()
    try:
        return eval_cases.to_suite(
            actor, case_id, suite_id=body.suite_id, suite_name=body.suite_name,
            target=body.target)
    except FE.FeedbackError as exc:
        _raise_feedback(exc)


# ── 题集 / 跑分 / 对比 ───────────────────────────────────────────────────

@router.get('/suites', summary='题集列表（含 questions）')
def list_suites(actor: CurrentActor = Depends(_admin)):
    return eval_mod.list_suites()


@router.post('/suites', status_code=201, summary='新建题集')
def create_suite(body: SuiteIn, actor: CurrentActor = Depends(_admin)):
    return eval_mod.create_suite(body.name, body.note, body.questions or [])


@router.get('/suites/{suite_id}', summary='题集详情')
def suite_detail(suite_id: int, actor: CurrentActor = Depends(_admin)):
    try:
        return eval_mod.get_suite(suite_id)
    except eval_mod.EvalError as exc:
        _raise_eval(exc)


@router.post('/run', summary='跑一个题集（target=ask 或 secretary_runtime）')
def run_suite(body: RunIn, actor: CurrentActor = Depends(_admin)):
    try:
        return eval_mod.run_suite(int(body.suite_id), actor,
                                  limit=int(body.limit or 0), tag=body.tag)
    except eval_mod.EvalError as exc:
        _raise_eval(exc)


@router.get('/runs', summary='跑分历史')
def list_runs(actor: CurrentActor = Depends(_admin)):
    return eval_mod.list_runs()


@router.get('/runs/{run_id}', summary='一次跑分的逐题结果（含 case_id/extra）')
def run_detail(run_id: int, actor: CurrentActor = Depends(_admin)):
    return eval_mod.run_detail(run_id)


@router.get('/compare', summary='两次跑分对比')
def compare(a: int, b: int, actor: CurrentActor = Depends(_admin)):
    return eval_mod.compare_runs(a, b)


@router.get('/classes', summary='题集分类')
def classes(actor: CurrentActor = Depends(_admin)):
    return {'items': list(eval_mod.CLASSES)}
