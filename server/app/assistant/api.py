# -*- coding: utf-8 -*-
"""AGENT-01：首页 AI 助手接口（`/api/office/assistant/*`）。

- POST /turns                                  一轮对话（随州 MCP 只读工具循环；消息落库）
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


def _raise(exc: agent.AssistantError):
    raise HTTPException(status_code=exc.status,
                        detail={'code': exc.code, 'message': exc.message})


@router.post('/turns', summary='AI 助手对话（随州 MCP 只读工具循环；消息落库）')
async def assistant_turn(body: TurnIn, actor: CurrentActor = Depends(get_current_actor)):
    try:
        return await agent.run_turn(actor, body.message, conversation_id=body.conversation_id)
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
