# -*- coding: utf-8 -*-
"""CTX-01 长会话接口：`/api/office/conversation/*`。

- GET  /current              统一取我的秘书长会话（conversation + 一页 history + summary + ledger）
- GET  /history              历史分页（before_seq / after_seq / limit；仅本人会话）
- GET  /messages/search      旧消息检索（关键词 + since/until，仅本人是成员的会话）
- GET  /ledger               任务台账（未完成 chat_task + 进行中 case_run + 实体）
- GET  /summary              滚动摘要（按需更新；最近 N 条保留原文）
- POST /summary/rebuild      强制重建摘要（可验证）
- GET  /summary/verify       摘要校验（重算 source_hash/digest/summary 比对）
- GET  /reference/resolve    “刚才那个/它/这个工单”指代解析（唯一命中/歧义反问）

旧路由保持兼容：`GET /api/chat/secretary`、`GET /api/chat/conversations/{id}/messages`。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.core.deps import CurrentActor, get_current_actor
from app.office import conversation_context as CC

router = APIRouter(prefix='/office/conversation', tags=['办公平台-长会话'])


class RebuildIn(BaseModel):
    conversation_id: int | None = None
    keep_recent: int = 6
    tail_exclude: int = 0


def _raise(exc: CC.ConversationError):
    raise HTTPException(status_code=exc.status,
                        detail={'code': exc.code, 'message': exc.message})


def _cid(actor, conversation_id):
    """conversation_id=None → 我的秘书 DM；显式 id → 校验本人是成员。"""
    if conversation_id is None:
        conv, _me = CC.ensure_conversation(actor)
        return int(conv.id)
    hist = CC.history(actor, conversation_id=int(conversation_id), limit=1)
    return int(hist['conversation_id'])


def _summary_out(s: dict | None) -> dict | None:
    if not s:
        return None
    return {'text': s.get('summary') or '', 'to_seq': s.get('to_seq'),
            'from_seq': s.get('from_seq'), 'message_count': s.get('message_count'),
            'updated_at': s.get('updated_at')}


@router.get('/current', summary='我的秘书长会话（会话 + 历史一页 + 摘要 + 任务台账）')
def current(before_seq: int | None = Query(None),
            limit: int = Query(30, ge=1, le=100),
            actor: CurrentActor = Depends(get_current_actor)):
    try:
        conv, _me = CC.ensure_conversation(actor)
        cid = int(conv.id)
        hist = CC.history(actor, conversation_id=cid, before_seq=before_seq, limit=limit)
        summary = CC.maybe_update_summary(cid, keep_recent=CC.SUMMARY_KEEP_RECENT,
                                          tail_exclude=0)
        ledger = CC.ledger(actor, cid)
        return {
            'conversation': hist['conversation'],
            'history': {'items': hist['items'], 'has_more': hist['has_more'],
                        'limit': hist['limit'], 'before_seq': before_seq},
            'summary': _summary_out(summary),
            'ledger': ledger,
            'endpoints': {
                'history': '/api/office/conversation/history',
                'search': '/api/office/conversation/messages/search',
                'summary': '/api/office/conversation/summary',
                'summary_rebuild': '/api/office/conversation/summary/rebuild',
                'summary_verify': '/api/office/conversation/summary/verify',
                'ledger': '/api/office/conversation/ledger',
                'reference_resolve': '/api/office/conversation/reference/resolve',
                'legacy_secretary': '/api/chat/secretary',
            },
        }
    except CC.ConversationError as exc:
        _raise(exc)


@router.get('/history', summary='会话历史分页（仅本人是成员的会话）')
def history(conversation_id: int | None = Query(None),
            before_seq: int | None = Query(None),
            after_seq: int | None = Query(None),
            limit: int = Query(30, ge=1, le=100),
            actor: CurrentActor = Depends(get_current_actor)):
    try:
        return CC.history(actor, conversation_id=conversation_id, before_seq=before_seq,
                          after_seq=after_seq, limit=limit)
    except CC.ConversationError as exc:
        _raise(exc)


@router.get('/messages/search', summary='旧消息检索（关键词 + 时间，仅本人会话）')
def search_messages(q: str = Query(''), query: str = Query(''),
                    conversation_id: int | None = Query(None),
                    since: str | None = Query(None), until: str | None = Query(None),
                    limit: int = Query(20, ge=1, le=50),
                    actor: CurrentActor = Depends(get_current_actor)):
    try:
        return CC.search_messages(actor, q or query or '', conversation_id=conversation_id,
                                  since=since, until=until, limit=limit)
    except CC.ConversationError as exc:
        _raise(exc)


@router.get('/ledger', summary='任务台账（未完成任务 + 进行中事项 + 近期实体）')
def ledger(conversation_id: int | None = Query(None),
           actor: CurrentActor = Depends(get_current_actor)):
    try:
        return CC.ledger(actor, conversation_id)
    except CC.ConversationError as exc:
        _raise(exc)


@router.get('/summary', summary='滚动摘要（自动/按需更新）')
def summary(conversation_id: int | None = Query(None),
            keep_recent: int = Query(CC.SUMMARY_KEEP_RECENT, ge=1, le=50),
            actor: CurrentActor = Depends(get_current_actor)):
    try:
        cid = _cid(actor, conversation_id)
        s = CC.maybe_update_summary(cid, keep_recent=keep_recent, tail_exclude=0)
        return {'conversation_id': cid, 'summary': _summary_out(s),
                'verify': CC.verify_summary(cid)}
    except CC.ConversationError as exc:
        _raise(exc)


@router.post('/summary/rebuild', summary='强制重建滚动摘要')
def rebuild(body: RebuildIn, actor: CurrentActor = Depends(get_current_actor)):
    try:
        cid = _cid(actor, body.conversation_id)
        s = CC.rebuild_summary(cid, keep_recent=max(1, min(int(body.keep_recent or 6), 50)),
                               tail_exclude=max(0, int(body.tail_exclude or 0)))
        return {'conversation_id': cid, 'summary': _summary_out(s),
                'verify': CC.verify_summary(cid)}
    except CC.ConversationError as exc:
        _raise(exc)


@router.get('/summary/verify', summary='校验滚动摘要可重建（哈希/摘要比对）')
def verify(conversation_id: int | None = Query(None),
           actor: CurrentActor = Depends(get_current_actor)):
    try:
        cid = _cid(actor, conversation_id)
        return CC.verify_summary(cid)
    except CC.ConversationError as exc:
        _raise(exc)


@router.get('/reference/resolve', summary='指代解析（刚才那个/它/这个工单）')
def resolve_reference(text: str = Query(''), conversation_id: int | None = Query(None),
                      actor: CurrentActor = Depends(get_current_actor)):
    try:
        cid = _cid(actor, conversation_id)
        return CC.resolve_reference(actor, text, cid)
    except CC.ConversationError as exc:
        _raise(exc)
