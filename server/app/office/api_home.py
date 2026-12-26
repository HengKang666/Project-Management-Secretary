# -*- coding: utf-8 -*-
"""首页子路由（RUN-01）：`/api/office/home`、`/home/today`、`/home/brief`。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.core.deps import CurrentActor, get_current_actor
from app.office import home as office_home

router = APIRouter(prefix='/office', tags=['办公平台-首页'])


@router.get('/home', summary='首页：问候 + 计数 + 今日待办（动作草稿/任务/任务草稿）')
def home(limit: int = Query(50, ge=1, le=200),
         actor: CurrentActor = Depends(get_current_actor)):
    return office_home.home(actor, limit=limit)


@router.get('/home/today', summary='今日待办分组（待确认/待办/已逾期）')
def home_today(limit: int = Query(50, ge=1, le=200),
               actor: CurrentActor = Depends(get_current_actor)):
    return office_home.today(actor, limit=limit)


@router.get('/home/brief', summary='首页摘要（与 /api/chat/secretary/brief 同口径）')
def home_brief(actor: CurrentActor = Depends(get_current_actor)):
    return office_home.brief(actor)
