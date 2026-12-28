# -*- coding: utf-8 -*-
"""MCP-02 管理 API：`/api/office/admin/mcp/*`（仅管理员）。

- GET  /services                         登记服务列表 + 工具（含配置/安全提示）+ 资源摘要 + 缓存时间
- POST /services                         新增服务（code 唯一；凭据不存表、不回显）
- GET  /services/{code}                  单个服务详情
- PUT  /services/{code}                  编辑/停用/启用服务（含 auth_mode）
- DELETE /services/{code}                删除服务及其工具配置（调用日志保留）
- GET  /services/{code}/tools            工具配置列表（含未启用工具）
- PUT  /services/{code}/tools/{tool_name} 编辑/启用工具配置（kind/enabled/业务名/说明/回读）
- POST /services/{code}/refresh          刷新 discovery（按 auth_mode 取凭据）；返回新增/变更/消失差异
- POST /services/{code}/invoke           按已启用工具调用（读直接调；写必须确认后执行 + 回读）
- GET  /services/{code}/resource?uri=    读取 MCP 资源（数据包摘要/文档；按 auth_mode）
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


class ServiceIn(BaseModel):
    code: str
    name: str
    description: str = ''
    owner: str = ''
    endpoint: str
    auth_mode: str = 'user_delegated'
    enabled: bool = True


class ServicePatch(BaseModel):
    name: str | None = None
    description: str | None = None
    owner: str | None = None
    endpoint: str | None = None
    auth_mode: str | None = None
    enabled: bool | None = None


class ToolConfigIn(BaseModel):
    business_name: str | None = None
    description: str | None = None
    kind: str | None = None
    enabled: bool | None = None
    readback_tool: str | None = None
    readback_field: str | None = None
    readback_args: dict[str, str] | None = None
    readback_expect_arg: str | None = None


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


@router.post('/services', summary='新增 MCP 服务')
def create_mcp_service(body: ServiceIn, actor: CurrentActor = Depends(require_admin)):
    try:
        return {'service': mcp_service.create_service(body.model_dump())}
    except McpHostError as exc:
        _raise(exc)


@router.get('/services/{code}', summary='MCP 服务详情')
def get_mcp_service(code: str, actor: CurrentActor = Depends(require_admin)):
    svc = mcp_service.get_service_public(code)
    if svc is None:
        raise HTTPException(status_code=404, detail={
            'code': 'MCP_SERVICE_NOT_FOUND', 'message': '没有登记这个 MCP 服务：%s' % code})
    return {'service': svc}


@router.put('/services/{code}', summary='编辑/停用/启用 MCP 服务')
def update_mcp_service(code: str, body: ServicePatch,
                       actor: CurrentActor = Depends(require_admin)):
    try:
        return {'service': mcp_service.update_service(code, body.model_dump(exclude_unset=True))}
    except McpHostError as exc:
        _raise(exc)


@router.delete('/services/{code}', summary='删除 MCP 服务及其工具配置')
def delete_mcp_service(code: str, actor: CurrentActor = Depends(require_admin)):
    try:
        out = mcp_service.delete_service(code)
        return {'deleted': True, **out}
    except McpHostError as exc:
        _raise(exc)


@router.get('/services/{code}/tools', summary='MCP 工具配置列表（含未启用）')
def list_mcp_tool_configs(code: str, actor: CurrentActor = Depends(require_admin)):
    try:
        items = mcp_service.list_tool_configs(code)
        return {'items': items, 'total': len(items)}
    except McpHostError as exc:
        _raise(exc)


@router.put('/services/{code}/tools/{tool_name}', summary='编辑/启用 MCP 工具配置')
def update_mcp_tool_config(code: str, tool_name: str, body: ToolConfigIn,
                           actor: CurrentActor = Depends(require_admin)):
    try:
        return {'tool': mcp_service.update_tool_config(
            code, tool_name, body.model_dump(exclude_unset=True))}
    except McpHostError as exc:
        _raise(exc)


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
