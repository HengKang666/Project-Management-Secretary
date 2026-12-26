# -*- coding: utf-8 -*-
"""业务动作 API（T13）：GET /api/actions（白名单列表）、确认令牌、执行入口。"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.actions import executor, registry
from app.core.database import get_db
from app.core.deps import CurrentActor, get_current_actor

router = APIRouter(prefix='/actions', tags=['业务动作'])
logger = logging.getLogger(__name__)


class ConfirmIn(BaseModel):
    params: dict = {}
    second_ack: bool = False


class ExecuteIn(BaseModel):
    params: dict = {}
    confirm_token: str = ''
    idempotency_key: str = ''


class ConfirmDraftIn(BaseModel):
    second_ack: bool = False
    state_hash: str = ''


class BatchConfirmIn(BaseModel):
    draft_ids: list[int] = []
    second_ack: bool = False


class DraftIn(BaseModel):
    action_id: str = 'budget.adjustment.submit'
    params: dict = {}
    task_id: int | None = None


class OrchIn(BaseModel):
    kind: str = 'alert_budget_adjustment'
    alert: dict = {}
    task_id: int | None = None
    conversation_id: int | None = None
    auto_draft: bool = False


def _raise(exc: executor.ActionError) -> HTTPException:
    detail = {'code': exc.code, 'message': exc.message}
    if getattr(exc, 'extra', None):
        detail.update(exc.extra)
    return HTTPException(status_code=exc.status, detail=detail)


@router.get('', summary='已注册的业务动作（白名单，敏感字段不出）')
def list_actions(actor: CurrentActor = Depends(get_current_actor)):
    return {'items': registry.list_public()}


# ── T15：L1 草稿（先预览、人确认后才提交）────────────────────────────

@router.get('/drafts', summary='我的动作草稿')
def list_action_drafts(actor: CurrentActor = Depends(get_current_actor)):
    from app.actions import drafts

    return {'items': drafts.list_mine(actor.username)}


@router.post('/drafts', summary='按需求生成动作草稿（含预览，不写业务库）')
def create_action_draft(body: DraftIn, response: Response,
                        actor: CurrentActor = Depends(get_current_actor),
                        db: Session = Depends(get_db)):
    from app.actions import drafts

    try:
        out = drafts.create_from_request(db, actor, body.action_id, body.params,
                                         task_id=body.task_id)
    except executor.ActionError as exc:
        raise _raise(exc) from exc
    response.status_code = 201 if out.get('created') else 200
    return out


@router.get('/drafts/{draft_id}', summary='草稿详情（含确认卡）')
def get_action_draft(draft_id: int, actor: CurrentActor = Depends(get_current_actor)):
    from app.actions import drafts

    try:
        return drafts.get_for(actor, draft_id)
    except executor.ActionError as exc:
        raise _raise(exc) from exc


@router.post('/drafts/batch-confirm', summary='批量确认草稿（最多 20 条；高风险需 second_ack）')
def batch_confirm_action_drafts(body: BatchConfirmIn, request: Request,
                                actor: CurrentActor = Depends(get_current_actor),
                                db: Session = Depends(get_db)):
    from app.actions import drafts

    try:
        return drafts.batch_confirm(db, actor, body.draft_ids,
                                    second_ack=body.second_ack, request=request)
    except executor.ActionError as exc:
        raise _raise(exc) from exc
    except Exception as exc:                         # noqa: BLE001
        logger.warning('action_draft_batch_confirm_failed: %s', exc)
        raise HTTPException(status_code=500,
                            detail={'code': 'DRAFT_INTERNAL', 'message': '批量确认出错'}) from exc


@router.post('/drafts/{draft_id}/confirm', summary='人确认草稿（此时才调用业务提交）')
def confirm_action_draft(draft_id: int, request: Request,
                         body: ConfirmDraftIn | None = None,
                         actor: CurrentActor = Depends(get_current_actor),
                         db: Session = Depends(get_db)):
    from app.actions import drafts

    try:
        out = drafts.confirm_draft(
            db, actor, draft_id,
            second_ack=bool(body and body.second_ack),
            state_hash=(body.state_hash if body else ''), request=request)
        try:
            from app.office import cases as office_cases

            office_cases.on_draft_confirmed(int(draft_id), out, notify=True)
        except Exception as exc:                    # noqa: BLE001 - 事项回执失败不挡提交结果
            logger.warning('action draft case sync failed draft=%s: %s', draft_id, exc)
        return out
    except executor.ActionError as exc:
        raise _raise(exc) from exc
    except Exception as exc:                         # noqa: BLE001
        logger.warning('action_draft_confirm_failed: %s', exc)
        raise HTTPException(status_code=500,
                            detail={'code': 'DRAFT_INTERNAL', 'message': '草稿确认出错'}) from exc


@router.post('/drafts/{draft_id}/cancel', summary='取消草稿（不调用业务提交）')
def cancel_action_draft(draft_id: int, actor: CurrentActor = Depends(get_current_actor)):
    from app.actions import drafts

    try:
        return drafts.cancel_draft(actor, draft_id)
    except executor.ActionError as exc:
        raise _raise(exc) from exc


@router.post('/drafts/{draft_id}/undo', summary='撤回已提交的草稿（仅可撤回的动作）')
def undo_action_draft(draft_id: int, request: Request,
                      actor: CurrentActor = Depends(get_current_actor),
                      db: Session = Depends(get_db)):
    from app.actions import drafts

    try:
        return drafts.undo_draft(db, actor, draft_id, request=request)
    except executor.ActionError as exc:
        raise _raise(exc) from exc
    except Exception as exc:                         # noqa: BLE001
        logger.warning('action_draft_undo_failed: %s', exc)
        raise HTTPException(status_code=500,
                            detail={'code': 'DRAFT_INTERNAL', 'message': '撤回报错'}) from exc


# ── T17：L3 跨系统编排（预警 → 取数 → 草稿/预览 → 确认提交 → 回写）──────

@router.get('/orchestrations', summary='我的编排运行列表')
def list_orchestrations(actor: CurrentActor = Depends(get_current_actor)):
    from app.actions import orchestration

    return {'items': orchestration.list_mine(actor.username)}


@router.post('/orchestrations', summary='预警条目一键生成调剂草稿（停在第 3 步等待确认提交）')
def create_orchestration(body: OrchIn, response: Response,
                         actor: CurrentActor = Depends(get_current_actor),
                         db: Session = Depends(get_db)):
    from app.actions import orchestration

    try:
        out = orchestration.start_run(
            db, actor, body.alert, kind=body.kind, task_id=body.task_id,
            conversation_id=body.conversation_id, auto_draft=body.auto_draft)
    except executor.ActionError as exc:
        raise _raise(exc) from exc
    except Exception as exc:                         # noqa: BLE001
        logger.warning('orchestration_start_failed: %s', exc)
        raise HTTPException(status_code=500,
                            detail={'code': 'ORCH_INTERNAL', 'message': '编排启动出错'}) from exc
    response.status_code = 201 if out.get('created') else 200
    return out


@router.get('/orchestrations/{run_id}', summary='编排运行详情（步骤/结果/审计线索）')
def get_orchestration(run_id: int, actor: CurrentActor = Depends(get_current_actor)):
    from app.actions import orchestration

    try:
        return orchestration.get_for(actor, run_id)
    except executor.ActionError as exc:
        raise _raise(exc) from exc


@router.post('/orchestrations/{run_id}/confirm', summary='确认并推进编排的下一步（一次一步）')
def confirm_orchestration(run_id: int, actor: CurrentActor = Depends(get_current_actor),
                          db: Session = Depends(get_db)):
    from app.actions import orchestration

    try:
        return orchestration.confirm_next(db, actor, run_id)
    except executor.ActionError as exc:
        raise _raise(exc) from exc
    except Exception as exc:                         # noqa: BLE001
        logger.warning('orchestration_confirm_failed: %s', exc)
        raise HTTPException(status_code=500,
                            detail={'code': 'ORCH_INTERNAL', 'message': '编排推进出错'}) from exc


@router.post('/orchestrations/{run_id}/cancel', summary='取消编排（后续步骤不执行）')
def cancel_orchestration(run_id: int, actor: CurrentActor = Depends(get_current_actor),
                         db: Session = Depends(get_db)):
    from app.actions import orchestration

    try:
        return orchestration.cancel_run(db, actor, run_id)
    except executor.ActionError as exc:
        raise _raise(exc) from exc


@router.post('/{action_id}/confirm', summary='为一次动作执行签发确认令牌')
def confirm_action(action_id: str, body: ConfirmIn,
                   actor: CurrentActor = Depends(get_current_actor)):
    try:
        return executor.issue_confirm(actor, action_id, body.params,
                                      second_ack=body.second_ack)
    except executor.ActionError as exc:
        raise _raise(exc) from exc


@router.post('/{action_id}/execute', summary='执行一个已注册动作')
def execute_action(action_id: str, body: ExecuteIn, request: Request,
                   actor: CurrentActor = Depends(get_current_actor),
                   db: Session = Depends(get_db)):
    try:
        return executor.execute(db, actor, action_id, params=body.params,
                                confirm_token=body.confirm_token,
                                idempotency_key=body.idempotency_key, request=request)
    except executor.ActionError as exc:
        raise _raise(exc) from exc
    except Exception as exc:                         # noqa: BLE001 - 不把堆栈丢给调用方
        logger.warning('action_execute_failed: %s', exc)
        raise HTTPException(status_code=500,
                            detail={'code': 'ACTION_INTERNAL', 'message': '动作执行出错'}) from exc
