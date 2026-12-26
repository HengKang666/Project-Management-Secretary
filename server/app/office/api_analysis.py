# -*- coding: utf-8 -*-
"""用户侧智能分析接口（MOD-AN-01）。

由 `api_data.router`（前缀 `/api/office`）include：
- `POST /analysis`
- `GET /analysis/{run_id}`
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.deps import CurrentActor, get_current_actor
from app.office import policy as office_policy
from app.office.modules import analysis as analysis_module
from app.office.modules import analysis_engine
from app.office.semantic import SemanticError

router = APIRouter(tags=['办公平台-分析模块'])


def _raise_analysis(exc):
    raise HTTPException(status_code=exc.status,
                        detail={'code': exc.code, 'message': exc.message})


class AnalysisIn(BaseModel):
    question: str | None = None
    metrics: list[str] | str | None = None
    dims: list[str] | str | None = None
    period: str | None = None
    compare: Any = None
    filters: dict = Field(default_factory=dict)
    analysis_type: str | None = None
    limit: int | None = None


@router.post('/analysis', summary='智能分析（diff/rank/trend/attribution，数字均来自受控查询）')
def analysis_run(body: AnalysisIn,
                 actor: CurrentActor = Depends(
                     office_policy.require_function('office.module.analysis'))):
    try:
        return analysis_module.run(actor, body.model_dump())
    except analysis_engine.AnalysisError as exc:
        _raise_analysis(exc)
    except SemanticError as exc:
        detail = {'code': exc.code, 'message': exc.message}
        if exc.detail:
            detail['detail'] = exc.detail
        raise HTTPException(status_code=exc.status, detail=detail)


@router.get('/analysis/{run_id}', summary='分析记录（本人/管理员）')
def analysis_get(run_id: str, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return analysis_module.get_run(actor, run_id)
    except analysis_engine.AnalysisError as exc:
        _raise_analysis(exc)
