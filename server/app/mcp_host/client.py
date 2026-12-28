# -*- coding: utf-8 -*-
"""MCP 客户端（mcp 2.3.0 / Streamable HTTP）。

- auth_mode=user_delegated 时每次连接都带当前用户自己的 `Authorization: Bearer <token>`；
  token 只在内存，不写日志、不落库。auth_mode=none 时不发 Authorization 头。
- 连接/初始化/列表/调用整体加硬超时（`asyncio.wait_for` + httpx 超时），失败抛 `McpHostError`。
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx2
from mcp import ClientSession, MCPError
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

logger = logging.getLogger(__name__)


class McpHostError(Exception):
    def __init__(self, status: int, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message)
        self.detail = detail or {}


def _sanitize(text: str, token: str) -> str:
    s = str(text or '')
    if token:
        s = s.replace(token, '***')
    return s[:300]


def _flatten_exc(exc: BaseException) -> str:
    """取 ExceptionGroup 的叶子原因（只用于可读报错，不含请求头）。"""
    inner = getattr(exc, 'exceptions', None)
    if inner:
        parts = []
        for e in inner[:3]:
            parts.append(_flatten_exc(e))
        return '; '.join(p for p in parts if p)
    cause = getattr(exc, '__cause__', None)
    msg = str(exc or '')
    if cause is not None and cause is not exc:
        return '%s(%s)' % (type(exc).__name__, _flatten_exc(cause))
    return ('%s: %s' % (type(exc).__name__, msg)) if msg else type(exc).__name__


def _tool_public(t: Any) -> dict:
    ann = {}
    try:
        if getattr(t, 'annotations', None) is not None:
            ann = t.annotations.model_dump(by_alias=True, exclude_none=True)
    except Exception:                                   # noqa: BLE001
        ann = {}
    return {
        'name': str(getattr(t, 'name', '') or ''),
        'title': str(getattr(t, 'title', '') or ''),
        'description': str(getattr(t, 'description', '') or ''),
        'inputSchema': getattr(t, 'input_schema', None) or {},
        'annotations': ann,
    }


def _resource_public(r: Any) -> dict:
    return {
        'uri': str(getattr(r, 'uri', '') or ''),
        'name': str(getattr(r, 'name', '') or ''),
        'title': str(getattr(r, 'title', '') or ''),
        'description': str(getattr(r, 'description', '') or ''),
        'mimeType': str(getattr(r, 'mime_type', '') or ''),
        'size': getattr(r, 'size', None),
    }


MAX_RESOURCE_CHARS = 262144


def _find_host_error(exc: BaseException) -> 'McpHostError | None':
    """从 ExceptionGroup 里取出本模块抛出的 McpHostError（传输层的 task group 会包一层）。"""
    if isinstance(exc, McpHostError):
        return exc
    for e in (getattr(exc, 'exceptions', None) or []):
        got = _find_host_error(e)
        if got is not None:
            return got
    return None


def _is_timeout(exc: BaseException) -> bool:
    inner = getattr(exc, 'exceptions', None)
    if inner:
        return any(_is_timeout(e) for e in inner)
    if isinstance(exc, MCPError) and getattr(exc, 'code', None) == -32001:
        return True
    return 'timed out' in str(exc or '').lower()


def _norm_resource(res: Any) -> dict:
    contents = []
    truncated = False
    for item in (getattr(res, 'contents', None) or []):
        uri = str(getattr(item, 'uri', '') or '')
        mime = str(getattr(item, 'mime_type', '') or '')
        text = getattr(item, 'text', None)
        blob = getattr(item, 'blob', None)
        entry = {'uri': uri, 'mime_type': mime}
        if text is not None:
            s = str(text)
            if len(s) > MAX_RESOURCE_CHARS:
                s = s[:MAX_RESOURCE_CHARS]
                truncated = True
            entry['text'] = s
        elif blob is not None:
            b = str(blob)
            if len(b) > MAX_RESOURCE_CHARS:
                b = b[:MAX_RESOURCE_CHARS]
                truncated = True
            entry['blob'] = b
        contents.append(entry)
    return {'contents': contents, 'truncated': truncated}


def _norm_result(res: Any) -> dict:
    is_error = bool(getattr(res, 'is_error', False))
    structured = getattr(res, 'structured_content', None)
    content = []
    texts = []
    for item in (getattr(res, 'content', None) or []):
        d = {}
        try:
            d = item.model_dump(by_alias=True, exclude_none=True)
        except Exception:                               # noqa: BLE001
            d = {'type': getattr(item, 'type', ''), 'text': getattr(item, 'text', '')}
        content.append(d)
        if str(d.get('type') or '') == 'text' and isinstance(d.get('text'), str):
            texts.append(d['text'])
    text = '\n'.join(texts)
    parsed = structured
    if parsed is None and text.strip():
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
    return {'is_error': is_error, 'structured': parsed, 'text': text,
            'content_types': [str(x.get('type') or '') for x in content]}


async def _with_session(endpoint: str, token: str, timeout: float, fn):
    async def _run():
        headers = {'Authorization': 'Bearer ' + token} if token else {}
        http_client = create_mcp_http_client(
            headers=headers,
            timeout=httpx2.Timeout(connect=min(10.0, timeout), read=timeout,
                                   write=min(10.0, timeout), pool=5.0))
        async with http_client:
            async with streamable_http_client(endpoint, http_client=http_client) as (read, write):
                async with ClientSession(read, write, read_timeout_seconds=timeout) as session:
                    await session.initialize()
                    return await fn(session)

    try:
        return await asyncio.wait_for(_run(), timeout=timeout)
    except McpHostError:
        raise
    except (asyncio.TimeoutError, TimeoutError) as exc:
        raise McpHostError(504, 'MCP_TIMEOUT',
                           'MCP 服务响应超时（%ss），本次调用未完成' % timeout) from exc
    except Exception as exc:                            # noqa: BLE001 - 连接/协议/HTTP 统一归类
        host_exc = _find_host_error(exc)
        if host_exc is not None:
            raise host_exc from exc
        if _is_timeout(exc):
            raise McpHostError(504, 'MCP_TIMEOUT',
                               'MCP 服务响应超时（%ss），本次调用未完成' % timeout) from exc
        detail = _sanitize(_flatten_exc(exc), token)
        raise McpHostError(503, 'MCP_UNAVAILABLE',
                           'MCP 服务不可用（连接失败或协议错误）：' + detail) from exc


async def discover(endpoint: str, token: str, *, timeout: float) -> dict:
    async def op(session: ClientSession):
        tools_res = await session.list_tools()
        tools = [_tool_public(t) for t in (tools_res.tools or [])]
        resources = []
        resources_error = ''
        try:
            res = await session.list_resources()
            resources = [_resource_public(r) for r in (res.resources or [])]
        except Exception as exc:                        # noqa: BLE001 - 服务可不提供资源
            resources_error = _sanitize(_flatten_exc(exc), token)
        info = {}
        try:
            ir = getattr(session, 'initialize_result', None)
            si = getattr(ir, 'server_info', None) if ir is not None else None
            if si is not None:
                info = {'name': str(getattr(si, 'name', '') or ''),
                        'version': str(getattr(si, 'version', '') or '')}
        except Exception:                               # noqa: BLE001
            info = {}
        return {'tools': tools, 'resources': resources, 'server': info,
                'resources_error': resources_error}

    return await _with_session(endpoint, token, float(timeout), op)


async def call_tool(endpoint: str, token: str, name: str, arguments: dict | None,
                    *, timeout: float) -> dict:
    async def op(session: ClientSession):
        res = await session.call_tool(str(name), dict(arguments or {}))
        return _norm_result(res)

    return await _with_session(endpoint, token, float(timeout), op)


async def read_resource(endpoint: str, token: str, uri: str, *, timeout: float) -> dict:
    async def op(session: ClientSession):
        try:
            res = await session.read_resource(str(uri))
        except MCPError as exc:
            msg = _sanitize(str(getattr(exc, 'message', None) or exc), token)
            if getattr(exc, 'code', None) == -32001:
                raise McpHostError(504, 'MCP_TIMEOUT',
                                   'MCP 服务响应超时（%ss），本次读取未完成' % timeout) from exc
            low = msg.lower()
            if getattr(exc, 'code', None) in (-32602, -32002) or any(
                    h in low for h in ('not found', 'unknown resource', 'no such resource',
                                       '不存在')):
                raise McpHostError(404, 'MCP_RESOURCE_NOT_FOUND',
                                   msg or ('MCP 资源不存在：%s' % uri)) from exc
            raise McpHostError(503, 'MCP_UNAVAILABLE', 'MCP 读取资源失败：' + msg) from exc
        return _norm_resource(res)

    return await _with_session(endpoint, token, float(timeout), op)
