# -*- coding: utf-8 -*-
"""用户侧规则接口（DATA-02）：智能预审、我的预警、预警解释。

由 `api_data.router`（前缀 `/api/office`）include，路径：
- `POST /prescreen`、`GET /prescreen/{run_id}`
- `GET /alerts`、`GET /alerts/{alert_id}/explain`
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.core.deps import CurrentActor, get_current_actor
from app.office import policy as office_policy
from app.office import rules as office_rules

router = APIRouter(tags=['办公平台-规则模块'])


def _raise_rule(exc):
    raise HTTPException(status_code=exc.status,
                        detail={'code': exc.code, 'message': exc.message})


class PrescreenIn(BaseModel):
    object_type: str
    object_id: str | int | None = None
    payload: dict | None = None
    rule_kind: str = 'prescreen'


@router.post('/prescreen', summary='智能预审（按已发布规则求值）')
def prescreen_run(body: PrescreenIn,
                  actor: CurrentActor = Depends(
                      office_policy.require_function('office.module.prescreen'))):
    from app.office.modules import prescreen as prescreen_module

    try:
        return prescreen_module.run(
            actor, body.object_type, object_id=body.object_id, payload=body.payload,
            rule_kind=body.rule_kind)
    except office_rules.RuleEvalError as exc:
        _raise_rule(exc)


@router.get('/prescreen/{run_id}', summary='预审记录（本人/管理员）')
def prescreen_get(run_id: str, actor: CurrentActor = Depends(get_current_actor)):
    from app.office.modules import prescreen as prescreen_module

    try:
        return prescreen_module.get_run(actor, run_id)
    except office_rules.RuleEvalError as exc:
        _raise_rule(exc)


@router.get('/alerts', summary='我的预警（个人待办 + 规则解释）')
def alerts_list(status: str | None = None, limit: int = 20, offset: int = 0,
                actor: CurrentActor = Depends(
                    office_policy.require_function('office.module.alert'))):
    from app.office.modules import alert as alert_module

    try:
        return alert_module.list_alerts(actor, status, limit, offset)
    except office_rules.RuleEvalError as exc:
        _raise_rule(exc)


@router.get('/alerts/{alert_id}/explain', summary='为什么触发这条预警')
def alerts_explain(alert_id: int, actor: CurrentActor = Depends(get_current_actor)):
    from app.office.modules import alert as alert_module

    try:
        return alert_module.explain_alert(actor, alert_id)
    except office_rules.RuleEvalError as exc:
        _raise_rule(exc)
