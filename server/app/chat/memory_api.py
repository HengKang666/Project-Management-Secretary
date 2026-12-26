# -*- coding: utf-8 -*-
"""记忆接口（T4 / W83，W139 加历史，MEM-01 加新增/修改）：`/api/chat/memory`。

只看、只改、只删本人：
- `GET    /chat/memory`              列表（带 type/slot/status/source/usage，默认只列 active）
- `GET    /chat/memory?include_history=1`  连 superseded 的历史一起列（带 superseded_by）
- `POST   /chat/memory`              新增一条（走既有槽位/冲突规则，来源标 user）
- `PATCH  /chat/memory/{id}`         改一条（新值写新行、旧行 superseded，保留历史）
- `DELETE /chat/memory/{id}`         删单条
- `POST   /chat/memory/forget-all`   清本人全部（含历史）

身份只认 JWT（`get_current_actor`）；`user_id` 优先取 actor 的投影主键，
没有（老测试身份）才按登录名查 `public.app_user`。任何一条 SQL 都带 user_id 收窄，
不存在「按 id 删/改别人记忆」的入口。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.chat import memory_store
from app.core.deps import CurrentActor, get_current_actor

router = APIRouter(prefix='/chat/memory', tags=['记忆'])


class MemoryIn(BaseModel):
    kind: str = 'fact'
    text: str
    slot: str | None = None


class MemoryPatchIn(BaseModel):
    text: str
    slot: str | None = None


def _uid(actor: CurrentActor) -> int:
    """本人的记忆键；优先 actor.user_id，换不出来再按登录名查。"""
    uid = int(getattr(actor, 'user_id', None) or 0)
    return uid or memory_store.resolve_user_id(getattr(actor, 'username', '') or '')


def _err(code: str, status: int, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={'code': code, 'message': message})


@router.get('', summary='我的记忆（只列本人，默认只列 active）')
def list_memory(include_history: bool = False,
                actor: CurrentActor = Depends(get_current_actor)):
    uid = _uid(actor)
    items = memory_store.list_for_user(uid, include_history=include_history)
    return {'items': items, 'total': len(items), 'include_history': bool(include_history)}


@router.post('', status_code=201, summary='新增一条记忆（只写本人，自动分槽/冲突）')
def add_memory(body: MemoryIn, actor: CurrentActor = Depends(get_current_actor)):
    uid = _uid(actor)
    try:
        return memory_store.add_for_user(uid, body.kind, body.text, body.slot)
    except memory_store.MemoryError as e:
        raise _err(e.code, e.status, e.message)


@router.patch('/{memory_id}', summary='改一条记忆（写新行，旧行 superseded）')
def update_memory(memory_id: int, body: MemoryPatchIn,
                  actor: CurrentActor = Depends(get_current_actor)):
    uid = _uid(actor)
    try:
        return memory_store.update_for_user(uid, memory_id, body.text, body.slot)
    except memory_store.MemoryError as e:
        raise _err(e.code, e.status, e.message)


@router.delete('/{memory_id}', summary='忘掉一条记忆（只能删本人的）')
def forget_one(memory_id: int, actor: CurrentActor = Depends(get_current_actor)):
    uid = _uid(actor)
    if not memory_store.forget_for_user(uid, memory_id):
        raise _err('MEMORY_NOT_FOUND', 404, '没有这条记忆，或者不是你自己的')
    return {'ok': True, 'id': int(memory_id)}


@router.post('/forget-all', summary='忘掉我的全部记忆（不动别人）')
def forget_all(actor: CurrentActor = Depends(get_current_actor)):
    uid = _uid(actor)
    return {'ok': True, 'deleted': memory_store.forget_all_for_user(uid)}
