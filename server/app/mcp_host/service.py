# -*- coding: utf-8 -*-
"""MCP Host 业务层（MCP-02）：发现、调用、写前确认两段式、写后回读、运行记录/审计。

安全口径：
- `readOnlyHint` 只作为展示提示，**不作放行依据**；平台用显式只读白名单 `READ_ONLY_TOOLS`
  判断能否直接调用。白名单外的一切工具（含只读注解为 true 的工具）都走本人确认两段式。
- 确认一次性：`office.mcp_call.confirm_id` 绑定 actor/服务/工具/参数 hash/有效期；
  第二次调用必须带 `confirm_id` 且 `confirm=true`，由同一人确认后才真正调用 MCP。
- 写后回读：`workorder_update_status` 成功后用同服务 `workorder_get` 回读并比对
  `workStatus`，一致才算 done；不一致/回读失败如实记录。
- token 只从 `ad_chat.suizhou_token` 取当前登录人自己的，经 Authorization 头传给 MCP；
  不写日志、不入库、不回显。
"""
from __future__ import annotations

import json
import logging
from urllib.parse import urlsplit, urlunsplit

from app.mcp_host import client, store
from app.mcp_host.client import McpHostError

logger = logging.getLogger(__name__)

# 平台显式只读白名单（不给模型/注解机会自行把写工具当只读）
READ_ONLY_TOOLS: dict[str, set[str]] = {
    'suizhou': {'workorder_get', 'budget_execution_dashboard', 'query_metric'},
}

# 写后回读：同一服务内的只读工具 + 参数映射 + 期望字段
READBACK_RULES: dict[tuple[str, str], dict] = {
    ('suizhou', 'workorder_update_status'): {
        'tool': 'workorder_get',
        'args_map': {'id': 'id'},
        'field': ('workStatus', 'work_status'),
        'expected_arg': 'workStatus',
    },
}


def _login(actor) -> str:
    return str(getattr(actor, 'username', '') or '').strip()


def require_token(actor) -> str:
    login = _login(actor)
    if not login:
        raise McpHostError(401, 'MCP_LOGIN_REQUIRED',
                           '需要随州登录：当前没有登录身份，请先登录并授权随州账号')
    try:
        from app.chat import suizhou_token

        token = suizhou_token.get(login)
    except Exception as exc:                            # noqa: BLE001
        logger.warning('mcp host token lookup failed: %s', type(exc).__name__)
        token = ''
    if not token:
        raise McpHostError(401, 'MCP_LOGIN_REQUIRED',
                           '需要随州登录：当前账号没有有效的随州登录态，请重新登录并授权随州账号')
    return str(token)


def is_read_only(service_code: str, tool_name: str) -> bool:
    return str(tool_name or '') in READ_ONLY_TOOLS.get(str(service_code or ''), set())


def _hint(service: dict, tool_name: str):
    for t in (service.get('tools') or []):
        if str(t.get('name') or '') == str(tool_name or ''):
            ann = t.get('annotations') or {}
            if isinstance(ann, dict):
                return ann.get('readOnlyHint')
    return None


def _public_tool(service: dict, tool: dict) -> dict:
    t = dict(tool or {})
    name = str(t.get('name') or '')
    ro = is_read_only(str(service.get('code') or ''), name)
    ann = t.get('annotations') if isinstance(t.get('annotations'), dict) else {}
    t['safety'] = 'read_only' if ro else 'confirm_required'
    t['read_only'] = ro
    t['read_only_hint'] = ann.get('readOnlyHint')
    return t


def list_services() -> list[dict]:
    out = []
    for svc in store.list_services():
        s = dict(svc)
        s['tools'] = [_public_tool(s, t) for t in (s.get('tools') or []) if isinstance(t, dict)]
        s['resources'] = [
            {k: r.get(k) for k in ('uri', 'name', 'title', 'description', 'mimeType', 'size')}
            for r in (s.get('resources') or []) if isinstance(r, dict)
        ]
        s['tool_count'] = len(s['tools'])
        s['resource_count'] = len(s['resources'])
        out.append(s)
    return out


def get_service_public(code: str) -> dict | None:
    svc = store.get_service(code)
    if svc is None:
        return None
    s = dict(svc)
    s['tools'] = [_public_tool(s, t) for t in (s.get('tools') or []) if isinstance(t, dict)]
    s['resources'] = [
        {k: r.get(k) for k in ('uri', 'name', 'title', 'description', 'mimeType', 'size')}
        for r in (s.get('resources') or []) if isinstance(r, dict)
    ]
    s['tool_count'] = len(s['tools'])
    s['resource_count'] = len(s['resources'])
    return s


def _audit(actor, *, action: str, service_code: str, tool_name: str, call_id: int | None,
           result: str, detail: dict) -> None:
    """写 base.audit_log（表不存在/失败只 warning，不影响调用结果）；绝不含 token。"""
    try:
        from app.core.database import SessionLocal
        from app.services import audit as audit_svc

        db = SessionLocal()
        try:
            audit_svc.log_action(
                db, actor=actor, action=action, resource_type='office_mcp',
                resource_id=int(call_id) if call_id else None,
                resource_name=('%s:%s' % (service_code, tool_name))[:250],
                detail=detail, result=result, commit=True)
        finally:
            db.close()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('mcp host audit failed (%s): %s', action, type(exc).__name__)


async def refresh_discovery(actor, code: str) -> dict:
    store.ensure()
    svc = store.get_service(code)
    if svc is None:
        raise McpHostError(404, 'MCP_SERVICE_NOT_FOUND', '没有登记这个 MCP 服务：%s' % code)
    if not svc.get('enabled'):
        raise McpHostError(403, 'MCP_SERVICE_DISABLED', 'MCP 服务已停用：%s' % code)
    token = require_token(actor)
    timeout = store.call_timeout()
    try:
        res = await client.discover(svc['endpoint'], token, timeout=timeout)
    except McpHostError as exc:
        store.save_discovery(code, [], [], error=exc.message)
        _audit(actor, action='mcp.discovery', service_code=code, tool_name='*',
               call_id=None, result='failed', detail={'error': exc.message})
        raise
    saved = store.save_discovery(code, res.get('tools') or [], res.get('resources') or [])
    _audit(actor, action='mcp.discovery', service_code=code, tool_name='*', call_id=None,
           result='success', detail={'tools': len(res.get('tools') or []),
                                     'resources': len(res.get('resources') or [])})
    pub = get_service_public(code) or saved
    return {'service': pub, 'tools': pub.get('tools') or [],
            'resources': pub.get('resources') or [],
            'server': res.get('server') or {},
            'resources_error': res.get('resources_error') or ''}


def _field(obj, names):
    """在嵌套 dict/list 里找第一个出现的字段（如 data.workStatus）。"""
    if isinstance(obj, dict):
        for n in names:
            if n in obj and obj[n] is not None:
                return obj[n]
        for v in obj.values():
            got = _field(v, names)
            if got is not None:
                return got
    elif isinstance(obj, list):
        for v in obj:
            got = _field(v, names)
            if got is not None:
                return got
    return None


def _same_value(a, b) -> bool:
    if a is None or b is None:
        return False
    try:
        return int(a) == int(b)
    except (TypeError, ValueError):
        return str(a).strip() == str(b).strip()


_SECRET_KEY_PARTS = ('password', 'passwd', 'pwd', 'secret', 'token', 'api_key',
                     'apikey', 'access_key', 'private_key', 'credential_value')


def _scrub_url(value: str) -> str:
    """去掉 URL 里内嵌的账号/密码（scheme://user:pass@host）。"""
    if '://' not in value or '@' not in value:
        return value
    try:
        p = urlsplit(value)
    except ValueError:
        return value
    if not p.scheme or not p.hostname or not (p.username or p.password):
        return value
    host = '[%s]' % p.hostname if ':' in p.hostname else p.hostname
    try:
        if p.port:
            host += ':%d' % p.port
    except ValueError:
        pass
    return urlunsplit((p.scheme, host, p.path, p.query, p.fragment))


def _redact_credentials(obj):
    """资源内容的凭据兜底脱敏：口令/密钥/token 类键替换为 ***，URL 内嵌账号密码去掉。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if (any(part in str(k).lower() for part in _SECRET_KEY_PARTS)
                    and not isinstance(v, bool)):
                out[k] = '***'
            else:
                out[k] = _redact_credentials(v)
        return out
    if isinstance(obj, list):
        return [_redact_credentials(v) for v in obj]
    if isinstance(obj, str):
        return _scrub_url(obj)
    return obj


def _check_uri(uri: str) -> str:
    u = str(uri or '').strip()
    if not u:
        raise McpHostError(400, 'MCP_URI_REQUIRED',
                           '缺少要读取的资源 URI（例如 suizhou://package）')
    if len(u) > 2048:
        raise McpHostError(400, 'MCP_BAD_URI', '资源 URI 过长（最多 2048 字符）')
    if '://' not in u:
        raise McpHostError(400, 'MCP_BAD_URI',
                           '资源 URI 格式应为 scheme://...（例如 suizhou://package）')
    return u


def _content_public(c: dict) -> dict:
    mime = str(c.get('mime_type') or '')
    item = {'uri': str(c.get('uri') or ''), 'mime_type': mime, 'is_json': False,
            'data': None, 'text': None}
    text = c.get('text')
    blob = c.get('blob')
    if text is not None:
        s = str(text)
        parsed = None
        if 'json' in mime.lower() or s.lstrip()[:1] in ('{', '['):
            try:
                parsed = json.loads(s)
            except ValueError:
                parsed = None
        if parsed is not None:
            safe = _redact_credentials(parsed)
            item['is_json'] = True
            item['data'] = safe
            item['text'] = json.dumps(safe, ensure_ascii=False)
        else:
            item['text'] = s
    elif blob is not None:
        item['blob'] = str(blob)
    item['chars'] = len(item.get('text') or item.get('blob') or '')
    return item


async def read_resource(actor, code: str, uri: str) -> dict:
    """读取 MCP 资源（应用驱动的只读上下文）：按当前登录人自己的随州 token 连接 MCP。
    资源内容不写库（运行记录只存 uri/类型/长度摘要）；JSON 资源兜底脱敏凭据。"""
    store.ensure()
    svc = store.get_service(code)
    if svc is None:
        raise McpHostError(404, 'MCP_SERVICE_NOT_FOUND', '没有登记这个 MCP 服务：%s' % code)
    if not svc.get('enabled'):
        raise McpHostError(403, 'MCP_SERVICE_DISABLED', 'MCP 服务已停用：%s' % code)
    uri = _check_uri(uri)
    login = _login(actor)
    token = require_token(actor)
    timeout = store.call_timeout()
    call_id = store.create_call(service_code=code, tool_name='resource.read',
                                actor_login=login, arguments={'uri': uri},
                                readonly=True, status='running')
    try:
        raw = await client.read_resource(svc['endpoint'], token, uri, timeout=timeout)
    except McpHostError as exc:
        st = 'unknown' if exc.code == 'MCP_TIMEOUT' else 'failed'
        store.fail_call(call_id, error=exc.message, status=st)
        _audit(actor, action='mcp.resource.read', service_code=code, tool_name='resource.read',
               call_id=call_id, result='failed', detail={'uri': uri, 'error': exc.message})
        raise
    contents = [_content_public(c) for c in (raw.get('contents') or []) if isinstance(c, dict)]
    total = sum(int(c.get('chars') or 0) for c in contents)
    summary = {
        'uri': uri, 'chars': total, 'truncated': bool(raw.get('truncated')),
        'contents': [{'uri': c['uri'], 'mime_type': c['mime_type'], 'is_json': c['is_json'],
                      'chars': c['chars']} for c in contents],
    }
    store.finish_call(call_id, status='done', result=summary)
    _audit(actor, action='mcp.resource.read', service_code=code, tool_name='resource.read',
           call_id=call_id, result='success',
           detail={'uri': uri, 'contents': len(contents), 'chars': total,
                   'is_json': any(c['is_json'] for c in contents)})
    first = contents[0] if contents else {}
    return {'status': 'done', 'service_code': code, 'uri': uri,
            'mime_type': first.get('mime_type') or '',
            'is_json': bool(first.get('is_json')),
            'data': first.get('data'), 'text': first.get('text'),
            'contents': contents, 'truncated': bool(raw.get('truncated')),
            'mcp_call_id': call_id}


async def invoke(actor, code: str, tool: str, arguments: dict | None, *,
                 confirm_id: str = '', confirm: bool = False) -> dict:
    store.ensure()
    svc = store.get_service(code)
    if svc is None:
        raise McpHostError(404, 'MCP_SERVICE_NOT_FOUND', '没有登记这个 MCP 服务：%s' % code)
    if not svc.get('enabled'):
        raise McpHostError(403, 'MCP_SERVICE_DISABLED', 'MCP 服务已停用：%s' % code)
    tool = str(tool or '').strip()
    if not tool:
        raise McpHostError(400, 'MCP_TOOL_REQUIRED', '缺少要调用的工具名')
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise McpHostError(400, 'MCP_BAD_ARGUMENTS', 'arguments 必须是对象')
    login = _login(actor)
    token = require_token(actor)
    timeout = store.call_timeout()
    endpoint = svc['endpoint']
    readonly = is_read_only(code, tool)

    if readonly:
        call_id = store.create_call(service_code=code, tool_name=tool, actor_login=login,
                                    arguments=arguments, readonly=True, status='running')
        try:
            res = await client.call_tool(endpoint, token, tool, arguments, timeout=timeout)
        except McpHostError as exc:
            store.fail_call(call_id, error=exc.message)
            _audit(actor, action='mcp.tool.call', service_code=code, tool_name=tool,
                   call_id=call_id, result='failed', detail={'error': exc.message})
            raise
        status = 'failed' if res.get('is_error') else 'done'
        err = (res.get('text') or '')[:1000] if res.get('is_error') else ''
        store.finish_call(call_id, status=status, result=res, error=err)
        _audit(actor, action='mcp.tool.call', service_code=code, tool_name=tool,
               call_id=call_id, result='success' if status == 'done' else 'failed',
               detail={'readonly': True, 'arguments': arguments, 'status': status})
        return {'status': status, 'service_code': code, 'tool': tool, 'read_only': True,
                'read_only_hint': _hint(svc, tool), 'confirmation_required': False,
                'confirm_id': '', 'result': res, 'readback': None, 'readback_ok': None,
                'mcp_call_id': call_id, 'error': err}

# ── 非只读：先返回“需要本人确认”，确认后才调用 ──────────────────────
    if not confirm_id:
        ttl = store.confirm_ttl()
        pending = store.create_confirmation(service_code=code, tool_name=tool,
                                            actor_login=login, arguments=arguments, ttl=ttl)
        return {
            'status': 'confirmation_required', 'confirmation_required': True,
            'confirm_id': pending['confirm_id'], 'expires_at': pending['expires_at'],
            'service_code': code, 'tool': tool, 'arguments': arguments,
            'read_only': False, 'read_only_hint': _hint(svc, tool),
            'mcp_call_id': pending['id'],
            'message': '这是写操作（或平台未确认只读的工具），本次未调用 MCP。'
                       '请本人核对后，带同一个 confirm_id 且 confirm=true 再次调用；'
                       '确认令牌一次性有效。',
        }
    if not confirm:
        raise McpHostError(400, 'MCP_CONFIRM_REQUIRED',
                           '需要本人确认：请带 confirm_id 且 confirm=true 再调用')
    claimed = store.claim_confirmation(confirm_id, service_code=code, tool_name=tool,
                                       actor_login=login, arguments=arguments)
    if claimed is None:
        _audit(actor, action='mcp.tool.confirm', service_code=code, tool_name=tool,
               call_id=None, result='denied',
               detail={'reason': 'confirm_invalid', 'arguments': arguments})
        raise McpHostError(409, 'MCP_CONFIRM_INVALID',
                           '确认无效：确认单不存在、已使用、已过期、不属于当前账号，或参数不一致；未调用工具')
    call_id = int(claimed['id'])
    try:
        res = await client.call_tool(endpoint, token, tool, arguments, timeout=timeout)
    except McpHostError as exc:
        st = 'unknown' if exc.code == 'MCP_TIMEOUT' else 'failed'
        store.fail_call(call_id, error=exc.message, status=st)
        _audit(actor, action='mcp.tool.confirm', service_code=code, tool_name=tool,
               call_id=call_id, result='failed',
               detail={'confirmed': True, 'arguments': arguments, 'status': st,
                       'error': exc.message})
        raise
    if res.get('is_error'):
        err = (res.get('text') or '')[:1000] or 'MCP 工具返回错误'
        store.finish_call(call_id, status='failed', result=res, error=err)
        _audit(actor, action='mcp.tool.confirm', service_code=code, tool_name=tool,
               call_id=call_id, result='failed',
               detail={'confirmed': True, 'arguments': arguments, 'status': 'failed'})
        return {'status': 'failed', 'service_code': code, 'tool': tool, 'read_only': False,
                'confirmation_required': False, 'confirm_id': confirm_id,
                'mcp_call_id': call_id, 'error': err, 'result': res,
                'readback': None, 'readback_ok': None}

    # 写后回读（同服务只读工具），比对目标字段
    rule = READBACK_RULES.get((code, tool))
    readback = None
    readback_ok = None
    rb_err = ''
    status = 'done'
    if rule:
        rb_args = {}
        for target, source in (rule.get('args_map') or {}).items():
            if source in arguments:
                rb_args[target] = arguments[source]
        try:
            readback = await client.call_tool(endpoint, token, str(rule['tool']), rb_args,
                                              timeout=timeout)
        except McpHostError as exc:
            rb_err = exc.message
        else:
            if readback.get('is_error'):
                rb_err = (readback.get('text') or '')[:1000] or '回读工具返回错误'
        if rb_err:
            status = 'readback_failed'
        elif readback is not None:
            payload = readback.get('structured')
            if payload is None:
                payload = readback
            expected = arguments.get(str(rule.get('expected_arg') or 'workStatus'))
            names = rule.get('field') or ('workStatus',)
            current = _field(payload, list(names) if isinstance(names, (list, tuple)) else [names])
            readback_ok = _same_value(current, expected)
            if readback_ok:
                # 若回读里带对象 id，也核对一下
                rb_id = _field(payload, ('id',))
                if rb_id is not None and 'id' in arguments:
                    readback_ok = _same_value(rb_id, arguments.get('id'))
            readback_ok = bool(readback_ok)
            status = 'done' if readback_ok else 'readback_mismatch'
    store.finish_call(call_id, status=status, result=res, readback=readback,
                      readback_ok=readback_ok, error=rb_err)
    _audit(actor, action='mcp.tool.confirm', service_code=code, tool_name=tool,
           call_id=call_id, result='success' if status == 'done' else 'failed',
           detail={'confirmed': True, 'arguments': arguments, 'status': status,
                   'readback_ok': readback_ok, 'readback_error': rb_err})
    out = {'status': status, 'service_code': code, 'tool': tool, 'read_only': False,
           'confirmation_required': False, 'confirm_id': confirm_id,
           'mcp_call_id': call_id, 'result': res, 'readback': readback,
           'readback_ok': readback_ok, 'error': rb_err}
    if status == 'readback_mismatch':
        out['message'] = '写工具已调用，但回读状态与目标不一致；请人工核对，不要重复提交。'
    elif status == 'readback_failed':
        out['message'] = '写工具已调用，但回读失败；请人工核对结果，不要重复提交。'
    return out
