# -*- coding: utf-8 -*-
"""BE-02/BE-03：首页 AI 助手接口（`/api/office/assistant/*`）。

- POST /turns                                  一轮对话（平台级工具循环：动态读/写工具 + 知识/技能/工作流；写工具只出待确认卡）
- POST /confirm                                本人确认写操作（一次性、未过期）→ mcp_host 确认/调用/回读 → 结果写回会话
- POST /cancel                                 本人取消待确认写操作（不执行任何修改）
- GET  /conversations                          我的助手会话列表
- GET  /conversations/{id}/messages            会话历史消息（仅本人）
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.assistant import agent, store
from app.core.deps import CurrentActor, get_current_actor

router = APIRouter(prefix='/office/assistant', tags=['办公平台-AI助手'])


class TurnIn(BaseModel):
    conversation_id: int | None = None
    message: str = Field(min_length=1, max_length=4000)


class ConfirmIn(BaseModel):
    confirm_id: str = Field(min_length=1, max_length=64)


def _raise(exc: agent.AssistantError):
    raise HTTPException(status_code=exc.status,
                        detail={'code': exc.code, 'message': exc.message})


@router.post('/turns', summary='AI 助手对话（动态工具/知识/技能/工作流；写工具只出待确认卡）')
async def assistant_turn(body: TurnIn, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return await agent.run_turn(actor, body.message, conversation_id=body.conversation_id)
    except agent.AssistantError as exc:
        _raise(exc)


@router.post('/confirm', summary='本人确认写操作（一次性；经 MCP 确认/调用/回读，结果写回会话）')
async def assistant_confirm(body: ConfirmIn, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return await agent.confirm_action(actor, body.confirm_id)
    except agent.AssistantError as exc:
        _raise(exc)


@router.post('/cancel', summary='本人取消待确认写操作（不执行任何修改）')
def assistant_cancel(body: ConfirmIn, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return agent.cancel_action(actor, body.confirm_id)
    except agent.AssistantError as exc:
        _raise(exc)


@router.get('/conversations', summary='我的助手会话列表')
def assistant_conversations(actor: CurrentActor = Depends(get_current_actor),
                            limit: int = Query(20, ge=1, le=100)):
    items = store.list_conversations(str(actor.username or ''), limit=limit)
    return {'items': items, 'total': len(items)}


@router.get('/conversations/{conversation_id}/messages', summary='助手会话历史消息')
def assistant_messages(conversation_id: int,
                       actor: CurrentActor = Depends(get_current_actor),
                       limit: int = Query(100, ge=1, le=500)):
    login = str(actor.username or '')
    conv = store.get_conversation(conversation_id, login)
    if conv is None:
        raise HTTPException(status_code=404, detail={
            'code': 'ASSISTANT_CONVERSATION_NOT_FOUND',
            'message': '会话不存在或不属于当前账号'})
    items = store.list_messages(conversation_id, limit=limit)
    return {'conversation': conv, 'items': items, 'total': len(items)}
