# -*- coding: utf-8 -*-
"""用户侧数据接口（DATA-01）：可问指标列表、口径详情、受控查询。

前缀 `/api/office`：
- `GET /metrics`、`GET /metrics/{code}`
- `POST /data/query`（功能码 `office.module.data_query`）
"""
from __future__ import annotations

import json
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core.database import chat_engine
from app.core.deps import CurrentActor, get_current_actor
from app.office import api_analysis, api_rules
from app.office import policy as office_policy
from app.office import semantic as office_semantic

router = APIRouter(prefix='/office', tags=['办公平台-数据接口'])
router.include_router(api_rules.router)
router.include_router(api_analysis.router)


def _jsonb(value) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


def _raise(exc: office_semantic.SemanticError):
    detail = {'code': exc.code, 'message': exc.message}
    if exc.detail:
        detail['detail'] = exc.detail
    raise HTTPException(status_code=exc.status, detail=detail)


class QueryIn(BaseModel):
    metric_code: str
    time_from: str | None = None
    time_to: str | None = None
    period: str | None = None
    dims: list[str] = Field(default_factory=list)
    filters: dict = Field(default_factory=dict)
    limit: int | None = None
    include_sql: bool = False
    question: str = ''
    run_id: str | None = None


def _record_module_run(run_id: str, module_input: dict, output: dict, status: str,
                       elapsed_ms: int, error: str = '') -> None:
    try:
        with chat_engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO office.module_run
                    (run_id, module, input, output, status, error, elapsed_ms)
                VALUES (CAST(:run AS uuid), 'data', CAST(:inp AS jsonb), CAST(:out AS jsonb),
                        :status, :err, :ms)"""), {
                'run': run_id, 'inp': _jsonb(module_input), 'out': _jsonb(output),
                'status': status, 'err': (error or '')[:2000], 'ms': int(elapsed_ms),
            })
    except Exception:                                   # noqa: BLE001 - 记账失败不影响查询返回
        pass


@router.get('/metrics', summary='可问指标列表（仅当前账号有数据范围的）')
def metrics_list(actor: CurrentActor = Depends(get_current_actor)):
    items = office_semantic.list_metrics(actor)
    return {'items': items, 'total': len(items)}


@router.get('/metrics/{code}', summary='指标口径详情')
def metric_detail(code: str, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return office_semantic.get_metric(actor, code)
    except office_semantic.SemanticError as exc:
        _raise(exc)


@router.post('/data/query', summary='受控指标查询（只读、按数据范围过滤、脱敏）')
def data_query(body: QueryIn,
               actor: CurrentActor = Depends(
                   office_policy.require_function('office.module.data_query'))):
    params = body.model_dump()
    run_uuid = str(uuid.uuid4())
    params['run_id'] = run_uuid
    started = time.perf_counter()
    module_input = {
        'metric_code': body.metric_code, 'period': body.period,
        'time_from': body.time_from, 'time_to': body.time_to, 'dims': body.dims,
        'filters': body.filters, 'limit': body.limit,
    }
    try:
        result = office_semantic.query(actor, params)
    except office_semantic.SemanticError as exc:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        _record_module_run(run_uuid, module_input,
                           {'status': 'error', 'code': exc.code, 'message': exc.message},
                           'failed', elapsed_ms, exc.message)
        _raise(exc)
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    status = 'done' if result.get('status') == 'ok' else 'ask'
    _record_module_run(run_uuid, module_input, result, status, elapsed_ms)
    return result
