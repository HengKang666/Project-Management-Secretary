# -*- coding: utf-8 -*-
"""MCP-02 管理 API：`/api/office/admin/mcp/*`（仅管理员）。

- GET  /services                         登记服务列表 + 工具（含 safety/readOnlyHint）+ 资源摘要 + 缓存时间
- GET  /services/{code}                  单个服务详情
- POST /services/{code}/refresh          刷新 discovery（用当前管理员自己的随州 token）
- POST /services/{code}/invoke           调用工具（只读直接调；写/未知工具返回 confirmation_required，
                                         再带 confirm_id+confirm=true 调用后执行 + 回读）
- GET  /services/{code}/resource?uri=    读取 MCP 资源（数据包摘要/文档；当前管理员本人随州登录态）
- GET  /calls                            最近的 MCP 调用/确认/回读运行记录
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.deps import CurrentActor, get_current_actor
from app.mcp_host import service as mcp_service
from app.mcp_host.client import McpHostError

logger = logging.getLogger(__name__)
router = APIRouter(prefix='/office/admin/mcp', tags=['办公平台-管理-MCP'])


class InvokeIn(BaseModel):
    tool: str = ''
    arguments: dict = Field(default_factory=dict)
    confirm_id: str = ''
    confirm: bool = False


def require_admin(actor: CurrentActor = Depends(get_current_actor)) -> CurrentActor:
    ok = bool(getattr(actor, 'is_admin', False))
    if not ok:
        roles = getattr(actor, 'role_codes', None) or []
        ok = 'admin' in [str(x) for x in roles]
    if not ok:
        raise HTTPException(status_code=403, detail={
            'code': 'MCP_ADMIN_REQUIRED', 'message': '需要管理员权限才能管理 MCP 服务'})
    return actor


def _raise(exc: McpHostError):
    detail = {'code': exc.code, 'message': exc.message}
    if exc.detail:
        detail.update(exc.detail)
    raise HTTPException(status_code=exc.status, detail=detail)


@router.get('/services', summary='MCP 登记服务列表（工具/资源摘要/缓存）')
def list_mcp_services(actor: CurrentActor = Depends(require_admin)):
    items = mcp_service.list_services()
    return {'items': items, 'total': len(items)}


@router.get('/services/{code}', summary='MCP 服务详情')
def get_mcp_service(code: str, actor: CurrentActor = Depends(require_admin)):
    svc = mcp_service.get_service_public(code)
    if svc is None:
        raise HTTPException(status_code=404, detail={
            'code': 'MCP_SERVICE_NOT_FOUND', 'message': '没有登记这个 MCP 服务：%s' % code})
    return {'service': svc}


@router.post('/services/{code}/refresh', summary='刷新 MCP discovery（工具与资源缓存）')
async def refresh_mcp_service(code: str, actor: CurrentActor = Depends(require_admin)):
    try:
        return await mcp_service.refresh_discovery(actor, code)
    except McpHostError as exc:
        _raise(exc)


@router.post('/services/{code}/invoke', summary='调用 MCP 工具（写工具需确认；确认后回读）')
async def invoke_mcp_tool(code: str, body: InvokeIn,
                          actor: CurrentActor = Depends(require_admin)):
    try:
        return await mcp_service.invoke(
            actor, code, body.tool, body.arguments,
            confirm_id=body.confirm_id, confirm=bool(body.confirm))
    except McpHostError as exc:
        _raise(exc)


@router.get('/services/{code}/resource', summary='读取 MCP 资源（数据包摘要/文档）')
async def read_mcp_resource(code: str,
                            uri: str = Query('', max_length=2048,
                                             description='资源 URI，如 suizhou://package 或 suizhou://docs/33'),
                            actor: CurrentActor = Depends(require_admin)):
    try:
        return await mcp_service.read_resource(actor, code, uri)
    except McpHostError as exc:
        _raise(exc)


@router.get('/calls', summary='MCP 调用/确认/回读运行记录')
def list_mcp_calls(actor: CurrentActor = Depends(require_admin),
                   service_code: str | None = None,
                   limit: int = Query(50, ge=1, le=200)):
    return {'items': mcp_service.store.list_calls(limit=limit, service_code=service_code)}
