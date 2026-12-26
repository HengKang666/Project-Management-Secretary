# -*- coding: utf-8 -*-
"""通知与主动服务子路由（N-01）：前缀 `/api/office/notifications`。

我的：
- `GET  /inbox`                 收件箱（status/type/priority/limit/offset） + 未读数
- `GET  /unread-count`          未读/未回执角标
- `GET  /todo`                  我的待办（需回执/任务/审批/事项且未确认，按截止排）
- `GET  /{notification_id}`     详情（只本人）
- `POST /{notification_id}/read`  标记已读（幂等）
- `POST /{notification_id}/ack`   确认收到（需 require_ack；幂等；回执通知发起人）
- `POST /read-all`              全部标为已读

我发出的：
- `POST /preview`               下发前预览收件对象解析结果
- `POST /send`                  下发通知/任务（逐人一条 + 批次 + 秘书私聊 + WS）
- `GET  /sent`                  我发出的批次（已读/回执统计）
- `GET  /sent/{batch_id}`       批次详情 + 每个收件人状态
- `POST /sent/{batch_id}/urge`  催办未读/未回执者（同日同人最多一次）
- `POST /remind/sweep`          手动跑一轮到期/逾期提醒（admin）

旧数据统一展示：
- `GET  /legacy`                旧 chat_task_notice（assign/urge/receipt）转换
- `POST /legacy/{notice_id}/read` 标记旧通知已读

权限：下发/催办/批次详情限发起人或 admin；下发需 admin / 领导岗(level>=0) /
功能码 `office.notification.send`。收件箱只本人。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.core.deps import CurrentActor, get_current_actor
from app.office import notifications as N

router = APIRouter(prefix='/office/notifications', tags=['办公平台-通知'])


class SendIn(BaseModel):
    type: str = 'notice'
    title: str = ''
    body: str = ''
    audience: dict | None = None
    recipients: list[str] = []
    require_ack: bool = False
    due_at: str | None = None
    priority: str = 'normal'
    attachments: list[dict] = []
    remind: dict | None = None
    target_kind: str = ''
    target_id: str = ''
    dedupe_key: str = ''
    source: str = 'user'
    meta: dict | None = None


class PreviewIn(BaseModel):
    audience: dict | None = None
    recipients: list[str] = []


class DispatchTaskIn(BaseModel):
    title: str = ''
    requirement: str = ''
    body: str = ''
    owner_login: str = ''
    recipients: list[str] = []
    audience: dict | None = None
    due_at: str | None = None
    priority: str = 'normal'
    require_ack: bool = True
    dedupe_key: str = ''
    attachments: list[dict] = []
    remind: dict | None = None
    meta: dict | None = None


class AckIn(BaseModel):
    note: str = ''
    payload: dict | None = None


class UrgeIn(BaseModel):
    scope: str = ''
    note: str = ''


def _raise(exc: N.NotificationError):
    raise HTTPException(status_code=exc.status,
                        detail={'code': exc.code, 'message': exc.message})


def _types(raw: str | None) -> list[str]:
    return [x.strip().lower() for x in str(raw or '').split(',') if x.strip()]


async def _push(result: dict) -> dict:
    """把结果里的 deliveries 推到 WS 后从响应里去掉（内部字段）。"""
    if not isinstance(result, dict):
        return result
    dl = result.pop('deliveries', None) or []
    if dl:
        await N.push_deliveries(dl)
    rn = result.get('result_notification')
    if isinstance(rn, dict):
        dl2 = rn.pop('deliveries', None) or []
        if dl2:
            await N.push_deliveries(dl2)
    return result


# ── 我的通知 ────────────────────────────────────────────────────────────

@router.get('/inbox', summary='我的通知（收件箱）')
def inbox(status: str = Query('all'),
          type_: str | None = Query(None, alias='type'),
          priority: str = Query(''),
          unread_only: bool = Query(False),
          limit: int = Query(50, ge=1, le=200),
          offset: int = Query(0, ge=0),
          actor: CurrentActor = Depends(get_current_actor)):
    try:
        if unread_only:
            status = 'unread'
        return N.list_mine(actor, status=status, types=_types(type_), priority=priority,
                           limit=limit, offset=offset)
    except N.NotificationError as exc:
        _raise(exc)


@router.get('/unread-count', summary='我的通知未读数')
def unread_count(actor: CurrentActor = Depends(get_current_actor)):
    return N.unread_count(actor)


@router.get('/audience-options', summary='下发对象选项（角色/部门树/人数，业务库真实员工）')
def audience_options(actor: CurrentActor = Depends(get_current_actor)):
    try:
        N.send_denied_error(actor)
        return N.audience_options()
    except N.NotificationError as exc:
        _raise(exc)


@router.get('/todo', summary='我的待办（需回执/任务/审批/事项且未确认）')
def todo(limit: int = Query(50, ge=1, le=200),
         actor: CurrentActor = Depends(get_current_actor)):
    return N.pending_todo(actor, limit=limit)


@router.post('/read-all', summary='全部标为已读')
def read_all(actor: CurrentActor = Depends(get_current_actor)):
    return N.mark_all_read(actor)


@router.get('/legacy', summary='旧 chat_task_notice 通知（统一展示）')
def legacy(limit: int = Query(50, ge=1, le=200),
           offset: int = Query(0, ge=0),
           actor: CurrentActor = Depends(get_current_actor)):
    return N.legacy_items(actor, limit=limit, offset=offset)


@router.post('/legacy/{notice_id}/read', summary='标记旧任务通知已读')
def legacy_read(notice_id: int, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return N.legacy_mark_read(actor, notice_id)
    except N.NotificationError as exc:
        _raise(exc)


@router.post('/preview', summary='下发前预览收件对象')
def preview(body: PreviewIn, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return N.preview(actor, body.model_dump())
    except N.NotificationError as exc:
        _raise(exc)


@router.post('/send', summary='下发通知/任务（预览确认后发送）')
async def send(body: SendIn, actor: CurrentActor = Depends(get_current_actor)):
    try:
        result = N.send_notification(actor, body.model_dump())
    except N.NotificationError as exc:
        _raise(exc)
    return await _push(result)


@router.post('/tasks/dispatch', summary='直接派任务（一人一 chat_task + 一条 task 通知）')
async def dispatch_tasks(body: DispatchTaskIn, actor: CurrentActor = Depends(get_current_actor)):
    try:
        result = N.dispatch_tasks(actor, body.model_dump())
    except N.NotificationError as exc:
        _raise(exc)
    return await _push(result)


@router.get('/sent', summary='我发出的批次（已读/回执统计）')
def sent(type_: str | None = Query(None, alias='type'),
         limit: int = Query(50, ge=1, le=200),
         offset: int = Query(0, ge=0),
         actor: CurrentActor = Depends(get_current_actor)):
    try:
        return N.list_sent(actor, types=_types(type_), limit=limit, offset=offset)
    except N.NotificationError as exc:
        _raise(exc)


@router.get('/sent/{batch_id}', summary='我发出的批次详情（逐人状态）')
def sent_detail(batch_id: str, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return N.get_sent(actor, batch_id)
    except N.NotificationError as exc:
        _raise(exc)


@router.post('/sent/{batch_id}/urge', summary='催办（未读/未回执者，限频）')
async def urge(batch_id: str, body: UrgeIn, actor: CurrentActor = Depends(get_current_actor)):
    try:
        result = N.urge_batch(batch_id, actor, scope=body.scope, note=body.note)
    except N.NotificationError as exc:
        _raise(exc)
    return await _push(result)


@router.post('/remind/sweep', summary='手动跑一轮到期/逾期提醒（admin）')
def remind_sweep(actor: CurrentActor = Depends(get_current_actor)):
    if not (getattr(actor, 'is_admin', False)
            or 'admin' in (getattr(actor, 'role_codes', []) or [])):
        raise HTTPException(status_code=403, detail={
            'code': 'NOTIFICATION_ADMIN_ONLY', 'message': '只有管理员可以触发提醒扫描'})
    return N.sweep_due()


@router.get('/{notification_id}', summary='通知详情（只本人）')
def detail(notification_id: int, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return N.get_notification(actor, notification_id)
    except N.NotificationError as exc:
        _raise(exc)


@router.post('/{notification_id}/read', summary='标记已读')
def read(notification_id: int, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return N.mark_read(actor, notification_id)
    except N.NotificationError as exc:
        _raise(exc)


@router.post('/{notification_id}/ack', summary='确认收到（回执；通知发起人）')
async def ack(notification_id: int, body: AckIn,
              actor: CurrentActor = Depends(get_current_actor)):
    try:
        result = N.ack_notification(actor, notification_id, note=body.note,
                                    payload=body.payload)
    except N.NotificationError as exc:
        _raise(exc)
    return await _push(result)
