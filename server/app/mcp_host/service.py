# -*- coding: utf-8 -*-
"""MCP Host 业务层：服务登记、发现、按已启用工具调用、写前确认两段式、写后回读、审计。

安全口径：
- 工具能否直接调用由 **office.mcp_tool** 的配置决定（enabled + kind）；MCP 的
  `readOnlyHint` 只作为展示提示，不作放行依据。未启用/未知工具拒绝。
- 确认一次性：`office.mcp_call.confirm_id` 绑定 actor/服务/工具/参数 hash/有效期；
  第二次调用必须带 `confirm_id` 且 `confirm=true`，由同一人确认后才真正调用 MCP。
- 写后回读：配置了 readback_tool/readback_field/readback_args/readback_expect_arg 时按配置
  回读并比对；未配置时采纳写工具结果自带的 readbackOk（布尔）。不一致/回读失败如实记录。
- auth_mode=user_delegated 时 token 只从 `ad_chat.suizhou_token` 取当前登录人自己的，
  经 Authorization 头传给 MCP；auth_mode=none 时不发 Authorization。token 不写日志、
  不入库、不回显。
"""
from __future__ import annotations

import json
import logging
import re
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy.exc import IntegrityError

from app.mcp_host import client, store
from app.mcp_host.client import McpHostError

logger = logging.getLogger(__name__)

AUTH_MODES = ('user_delegated', 'none')
_SERVICE_CODE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')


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


def _auth_token(actor, service: dict) -> str:
    """auth_mode=none 不发凭据；user_delegated 用当前登录人自己的随州登录态。"""
    if str(service.get('auth_mode') or 'user_delegated').strip() == 'none':
        return ''
    return require_token(actor)


def is_read_only(service_code: str, tool_name: str) -> bool:
    """兼容旧调用方：按 mcp_tool 的 enabled + kind 判断，不看 MCP 注解。"""
    code = str(service_code or '').strip()
    name = str(tool_name or '')
    svc = store.get_service(code)
    if not svc or not svc.get('enabled'):
        return False
    if not any(str(t.get('name') or '') == name for t in (svc.get('tools') or [])
               if isinstance(t, dict)):
        return False
    cfg = store.get_tool(code, name)
    return bool(cfg and cfg.get('enabled') and cfg.get('kind') == 'read')


def _hint(service: dict, tool_name: str):
    for t in (service.get('tools') or []):
        if str(t.get('name') or '') == str(tool_name or ''):
            ann = t.get('annotations') or {}
            if isinstance(ann, dict):
                return ann.get('readOnlyHint')
    return None


def _public_tool(service: dict, tool: dict, cfg: dict | None = None) -> dict:
    t = dict(tool or {})
    cfg = cfg or {}
    name = str(t.get('name') or '')
    kind = str(cfg.get('kind') or 'write')
    ro = kind == 'read'
    ann = t.get('annotations') if isinstance(t.get('annotations'), dict) else {}
    t['safety'] = 'read_only' if ro else 'confirm_required'
    t['read_only'] = ro
    t['read_only_hint'] = ann.get('readOnlyHint')
    t['business_name'] = str(cfg.get('business_name') or t.get('title') or name)
    t['enabled'] = bool(cfg.get('enabled')) if cfg else False
    t['kind'] = kind
    t['confirm'] = kind == 'write'
    t['configured'] = bool(cfg)
    t['mcp_description'] = str(t.get('description') or '')
    t['description'] = str(cfg.get('description') or '') or t['mcp_description']
    for k in ('readback_tool', 'readback_field', 'readback_args', 'readback_expect_arg',
              'last_called_at'):
        t[k] = cfg.get(k) if cfg else ('' if k not in ('readback_args',) else {})
    return t


def list_services() -> list[dict]:
    cfgs = {(t.get('service_code'), t.get('tool_name')): t for t in store.list_tools()}
    out = []
    for svc in store.list_services():
        s = dict(svc)
        s['tools'] = [_public_tool(s, t, cfgs.get((s.get('code'), t.get('name'))))
                      for t in (s.get('tools') or []) if isinstance(t, dict)]
        s['resources'] = [
            {k: r.get(k) for k in ('uri', 'name', 'title', 'description', 'mimeType', 'size')}
            for r in (s.get('resources') or []) if isinstance(r, dict)
        ]
        s['tool_count'] = len(s['tools'])
        s['enabled_tool_count'] = sum(1 for t in s['tools'] if t.get('enabled'))
        s['resource_count'] = len(s['resources'])
        out.append(s)
    return out


def get_service_public(code: str) -> dict | None:
    svc = store.get_service(code)
    if svc is None:
        return None
    cfgs = {(t.get('service_code'), t.get('tool_name')): t for t in store.list_tools(code)}
    s = dict(svc)
    s['tools'] = [_public_tool(s, t, cfgs.get((s.get('code'), t.get('name'))))
                  for t in (s.get('tools') or []) if isinstance(t, dict)]
    s['resources'] = [
        {k: r.get(k) for k in ('uri', 'name', 'title', 'description', 'mimeType', 'size')}
        for r in (s.get('resources') or []) if isinstance(r, dict)
    ]
    s['tool_count'] = len(s['tools'])
    s['enabled_tool_count'] = sum(1 for t in s['tools'] if t.get('enabled'))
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


def _tool_sig(tool: dict) -> str:
    return json.dumps({k: tool.get(k) for k in
                       ('name', 'title', 'description', 'inputSchema', 'annotations')},
                      ensure_ascii=False, sort_keys=True, default=str)


def _tool_diff(old_tools: list, new_tools: list) -> dict:
    old = {str(t.get('name') or ''): t for t in (old_tools or []) if isinstance(t, dict)}
    new = {str(t.get('name') or ''): t for t in (new_tools or []) if isinstance(t, dict)}
    old.pop('', None)
    new.pop('', None)
    return {
        'added': sorted(set(new) - set(old)),
        'changed': sorted(n for n in (set(new) & set(old))
                          if _tool_sig(old[n]) != _tool_sig(new[n])),
        'removed': sorted(set(old) - set(new)),
    }


async def refresh_discovery(actor, code: str) -> dict:
    store.ensure()
    svc = store.get_service(code)
    if svc is None:
        raise McpHostError(404, 'MCP_SERVICE_NOT_FOUND', '没有登记这个 MCP 服务：%s' % code)
    if not svc.get('enabled'):
        raise McpHostError(403, 'MCP_SERVICE_DISABLED', 'MCP 服务已停用：%s' % code)
    token = _auth_token(actor, svc)
    timeout = store.call_timeout()
    try:
        res = await client.discover(svc['endpoint'], token, timeout=timeout)
    except McpHostError as exc:
        store.save_discovery(code, [], [], error=exc.message)
        _audit(actor, action='mcp.discovery', service_code=code, tool_name='*',
               call_id=None, result='failed', detail={'error': exc.message})
        raise
    diff = _tool_diff(svc.get('tools') or [], res.get('tools') or [])
    saved = store.save_discovery(code, res.get('tools') or [], res.get('resources') or [])
    _audit(actor, action='mcp.discovery', service_code=code, tool_name='*', call_id=None,
           result='success', detail={'tools': len(res.get('tools') or []),
                                     'resources': len(res.get('resources') or []),
                                     'diff': diff})
    pub = get_service_public(code) or saved
    return {'service': pub, 'tools': pub.get('tools') or [],
            'resources': pub.get('resources') or [],
            'server': res.get('server') or {},
            'resources_error': res.get('resources_error') or '',
            'diff': diff}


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


def _self_readback(res: dict):
    """写工具结果自带 readbackOk（布尔）时返回它；错误结果或没有则返回 None。"""
    if not isinstance(res, dict) or res.get('is_error'):
        return None
    payloads = []
    structured = res.get('structured')
    if isinstance(structured, dict):
        payloads.append(structured)
    elif isinstance(structured, str):
        try:
            parsed = json.loads(structured)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            payloads.append(parsed)
    text = res.get('text')
    if isinstance(text, str) and text.strip():
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            payloads.append(parsed)
    for payload in payloads:
        val = payload.get('readbackOk')
        if not isinstance(val, bool) and isinstance(payload.get('data'), dict):
            val = payload['data'].get('readbackOk')
        if isinstance(val, bool):
            return val
    return None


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
    """读取 MCP 资源（应用驱动的只读上下文）：按服务 auth_mode 决定是否带当前登录人 token。
    资源内容不写库（运行记录只存 uri/类型/长度摘要）；JSON 资源兜底脱敏凭据。"""
    store.ensure()
    svc = store.get_service(code)
    if svc is None:
        raise McpHostError(404, 'MCP_SERVICE_NOT_FOUND', '没有登记这个 MCP 服务：%s' % code)
    if not svc.get('enabled'):
        raise McpHostError(403, 'MCP_SERVICE_DISABLED', 'MCP 服务已停用：%s' % code)
    uri = _check_uri(uri)
    login = _login(actor)
    token = _auth_token(actor, svc)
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


def _touch_tool(service_code: str, tool_name: str) -> None:
    try:
        store.touch_tool_called(service_code, tool_name)
    except Exception as exc:                            # noqa: BLE001
        logger.warning('mcp host touch tool failed: %s', type(exc).__name__)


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

    discovered = {str(t.get('name') or ''): t for t in (svc.get('tools') or [])
                  if isinstance(t, dict) and t.get('name')}
    if tool not in discovered:
        raise McpHostError(404, 'MCP_TOOL_UNKNOWN', '未知工具或尚未发现：%s' % tool)
    cfg = store.get_tool(code, tool)
    if not cfg or not cfg.get('enabled'):
        raise McpHostError(403, 'MCP_TOOL_DISABLED',
                           '工具未启用：%s/%s（请先在 MCP 工具配置里启用）' % (code, tool))

    login = _login(actor)
    token = _auth_token(actor, svc)
    timeout = store.call_timeout()
    endpoint = svc['endpoint']
    readonly = str(cfg.get('kind') or 'write') == 'read'

    if readonly:
        call_id = store.create_call(service_code=code, tool_name=tool, actor_login=login,
                                    arguments=arguments, readonly=True, status='running')
        try:
            res = await client.call_tool(endpoint, token, tool, arguments, timeout=timeout)
        except McpHostError as exc:
            _touch_tool(code, tool)
            store.fail_call(call_id, error=exc.message)
            _audit(actor, action='mcp.tool.call', service_code=code, tool_name=tool,
                   call_id=call_id, result='failed', detail={'error': exc.message})
            raise
        _touch_tool(code, tool)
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

    # ── 写工具：先返回“需要本人确认”，确认后才调用 ──────────────────────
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
            'message': '这是写操作，本次未调用 MCP。请本人核对后，带同一个 confirm_id 且 '
                       'confirm=true 再次调用；确认令牌一次性有效。',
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
        _touch_tool(code, tool)
        st = 'unknown' if exc.code == 'MCP_TIMEOUT' else 'failed'
        store.fail_call(call_id, error=exc.message, status=st)
        _audit(actor, action='mcp.tool.confirm', service_code=code, tool_name=tool,
               call_id=call_id, result='failed',
               detail={'confirmed': True, 'arguments': arguments, 'status': st,
                       'error': exc.message})
        raise
    _touch_tool(code, tool)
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

    # 写后回读：按工具配置（同服务内的工具）比对配置的字段
    rb_tool = str(cfg.get('readback_tool') or '').strip()
    rb_fields = [x.strip() for x in str(cfg.get('readback_field') or '').split(',') if x.strip()]
    readback = None
    readback_ok = None
    rb_err = ''
    status = 'done'
    if rb_tool and rb_fields:
        rb_args = {}
        args_map = cfg.get('readback_args') if isinstance(cfg.get('readback_args'), dict) else {}
        for target, source in args_map.items():
            if source in arguments:
                rb_args[str(target)] = arguments[source]
        if not args_map and 'id' in arguments:
            rb_args['id'] = arguments['id']
        try:
            readback = await client.call_tool(endpoint, token, rb_tool, rb_args,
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
            expect_arg = str(cfg.get('readback_expect_arg') or rb_fields[0]).strip()
            expected = arguments.get(expect_arg)
            current = _field(payload, rb_fields)
            readback_ok = _same_value(current, expected)
            if readback_ok:
                # 若回读里带对象 id，也核对一下
                rb_id = _field(payload, ('id',))
                if rb_id is not None and 'id' in arguments:
                    readback_ok = _same_value(rb_id, arguments.get('id'))
            readback_ok = bool(readback_ok)
            status = 'done' if readback_ok else 'readback_mismatch'
    else:
        # 未配置回读工具时，采纳写工具结果自带的 readbackOk（布尔）；不影响失败/错误路径
        self_ok = _self_readback(res)
        if self_ok is not None:
            readback = res
            readback_ok = self_ok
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


# ── 服务登记 / 工具配置 ─────────────────────────────────────────────────────
def _validate_service_code(code) -> str:
    code = str(code or '').strip()
    if not _SERVICE_CODE_RE.match(code):
        raise McpHostError(400, 'MCP_SERVICE_CODE_INVALID',
                           '服务标识只能由字母、数字、_、- 组成，以字母/数字开头，最多 64 个字符')
    return code


def _validate_endpoint(endpoint) -> str:
    endpoint = str(endpoint or '').strip()
    p = urlsplit(endpoint)
    if p.scheme not in ('http', 'https') or not p.netloc:
        raise McpHostError(400, 'MCP_ENDPOINT_INVALID',
                           'MCP 地址必须是 http:// 或 https:// 开头的完整地址')
    return endpoint


def _validate_auth_mode(mode) -> str:
    mode = str(mode or 'user_delegated').strip()
    if mode not in AUTH_MODES:
        raise McpHostError(400, 'MCP_AUTH_MODE_INVALID',
                           'auth_mode 只支持 user_delegated 或 none')
    return mode


def create_service(data: dict) -> dict:
    store.ensure()
    code = _validate_service_code(data.get('code'))
    name = str(data.get('name') or '').strip()
    if not name:
        raise McpHostError(400, 'MCP_SERVICE_NAME_REQUIRED', '缺少服务名称')
    payload = {
        'code': code, 'name': name,
        'description': str(data.get('description') or ''),
        'owner': str(data.get('owner') or ''),
        'endpoint': _validate_endpoint(data.get('endpoint')),
        'auth_mode': _validate_auth_mode(data.get('auth_mode')),
        'enabled': bool(data.get('enabled', True)),
    }
    try:
        return store.create_service(payload)
    except IntegrityError:
        raise McpHostError(409, 'MCP_SERVICE_EXISTS', '服务 code 已存在：%s' % code)


def update_service(code: str, data: dict) -> dict:
    store.ensure()
    fields = {}
    if data.get('name') is not None:
        name = str(data['name']).strip()
        if not name:
            raise McpHostError(400, 'MCP_SERVICE_NAME_REQUIRED', '服务名称不能为空')
        fields['name'] = name
    for k in ('description', 'owner'):
        if data.get(k) is not None:
            fields[k] = str(data[k])
    if data.get('endpoint') is not None:
        fields['endpoint'] = _validate_endpoint(data['endpoint'])
    if data.get('auth_mode') is not None:
        fields['auth_mode'] = _validate_auth_mode(data['auth_mode'])
    if data.get('enabled') is not None:
        fields['enabled'] = bool(data['enabled'])
    out = store.update_service(str(code or '').strip(), fields)
    if out is None:
        raise McpHostError(404, 'MCP_SERVICE_NOT_FOUND', '没有登记这个 MCP 服务：%s' % code)
    return out


def delete_service(code: str) -> dict:
    store.ensure()
    out = store.delete_service(str(code or '').strip())
    if out is None:
        raise McpHostError(404, 'MCP_SERVICE_NOT_FOUND', '没有登记这个 MCP 服务：%s' % code)
    return out


def _tool_config_item(service: dict, cfg: dict | None, tool: dict | None) -> dict:
    cfg = cfg or {}
    tool = tool or {}
    name = str(cfg.get('tool_name') or tool.get('name') or '')
    kind = str(cfg.get('kind') or 'write')
    ann = tool.get('annotations') if isinstance(tool.get('annotations'), dict) else {}
    mcp_desc = str(tool.get('description') or '')
    item = {
        'service_code': str(service.get('code') or ''),
        'tool_name': name,
        'name': name,
        'business_name': str(cfg.get('business_name') or tool.get('title') or name),
        'description': str(cfg.get('description') or mcp_desc),
        'kind': kind,
        'enabled': bool(cfg.get('enabled')),
        'confirm': kind == 'write',
        'readback_tool': str(cfg.get('readback_tool') or ''),
        'readback_field': str(cfg.get('readback_field') or ''),
        'readback_args': cfg.get('readback_args') if isinstance(cfg.get('readback_args'), dict) else {},
        'readback_expect_arg': str(cfg.get('readback_expect_arg') or ''),
        'last_called_at': cfg.get('last_called_at'),
        'discovered': bool(tool),
        'title': str(tool.get('title') or ''),
        'mcp_description': mcp_desc,
        'inputSchema': tool.get('inputSchema') or {},
        'schema': tool.get('inputSchema') or {},
        'annotations': ann,
        'read_only_hint': ann.get('readOnlyHint'),
    }
    return item


def list_tool_configs(code: str) -> list[dict]:
    store.ensure()
    svc = store.get_service(str(code or '').strip())
    if svc is None:
        raise McpHostError(404, 'MCP_SERVICE_NOT_FOUND', '没有登记这个 MCP 服务：%s' % code)
    cfgs = {t['tool_name']: t for t in store.list_tools(svc['code'])}
    discovered = {str(t.get('name') or ''): t for t in (svc.get('tools') or [])
                  if isinstance(t, dict) and t.get('name')}
    order = list(discovered) + [n for n in cfgs if n not in discovered]
    return [_tool_config_item(svc, cfgs.get(name), discovered.get(name)) for name in order]


def update_tool_config(code: str, tool_name: str, data: dict) -> dict:
    store.ensure()
    code = str(code or '').strip()
    name = str(tool_name or '').strip()
    svc = store.get_service(code)
    if svc is None:
        raise McpHostError(404, 'MCP_SERVICE_NOT_FOUND', '没有登记这个 MCP 服务：%s' % code)
    discovered = {str(t.get('name') or ''): t for t in (svc.get('tools') or [])
                  if isinstance(t, dict) and t.get('name')}
    cfg = store.get_tool(code, name)
    if cfg is None and name not in discovered:
        raise McpHostError(404, 'MCP_TOOL_UNKNOWN', '未知工具或尚未发现：%s/%s' % (code, name))
    fields = {}
    if data.get('business_name') is not None:
        fields['business_name'] = str(data['business_name'])
    if data.get('description') is not None:
        fields['description'] = str(data['description'])
    if data.get('kind') is not None:
        kind = str(data['kind']).strip()
        if kind not in ('read', 'write'):
            raise McpHostError(400, 'MCP_TOOL_KIND_INVALID', 'kind 只支持 read 或 write')
        fields['kind'] = kind
    if data.get('enabled') is not None:
        if bool(data['enabled']) and name not in discovered:
            raise McpHostError(400, 'MCP_TOOL_NOT_DISCOVERED',
                               '工具当前不在发现结果中，不能启用：%s/%s' % (code, name))
        fields['enabled'] = bool(data['enabled'])
    for k in ('readback_tool', 'readback_field', 'readback_expect_arg'):
        if data.get(k) is not None:
            fields[k] = str(data[k])
    if data.get('readback_args') is not None:
        if not isinstance(data['readback_args'], dict):
            raise McpHostError(400, 'MCP_TOOL_READBACK_INVALID', 'readback_args 必须是对象')
        fields['readback_args'] = {str(k): str(v) for k, v in data['readback_args'].items()}
    if cfg is None:
        tool = discovered.get(name) or {}
        store.ensure_tool_row(
            code, name,
            business_name=str(tool.get('title') or name),
            description=str(tool.get('description') or ''))
    updated = store.update_tool(code, name, fields)
    if updated is None:
        raise McpHostError(404, 'MCP_TOOL_UNKNOWN', '未知工具：%s/%s' % (code, name))
    return _tool_config_item(svc, updated, discovered.get(name))


def list_enabled_tools(service_code: str | None = None) -> list[dict]:
    """给助手的可用工具：仅返回服务已启用、工具已启用且当前发现缓存里存在的工具。"""
    store.ensure()
    cfgs = {(t['service_code'], t['tool_name']): t
            for t in store.list_tools(str(service_code).strip() if service_code else None)}
    out = []
    for svc in store.list_services():
        if service_code and svc.get('code') != str(service_code).strip():
            continue
        if not svc.get('enabled'):
            continue
        for t in (svc.get('tools') or []):
            if not isinstance(t, dict):
                continue
            name = str(t.get('name') or '')
            if not name:
                continue
            cfg = cfgs.get((svc['code'], name))
            if not cfg or not cfg.get('enabled'):
                continue
            ann = t.get('annotations') if isinstance(t.get('annotations'), dict) else {}
            kind = str(cfg.get('kind') or 'write')
            schema = t.get('inputSchema') or {}
            out.append({
                'service_code': svc['code'],
                'service_name': svc.get('name') or '',
                'auth_mode': svc.get('auth_mode') or 'user_delegated',
                'name': name,
                'tool_name': name,
                'business_name': cfg.get('business_name') or t.get('title') or name,
                'description': cfg.get('description') or t.get('description') or '',
                'inputSchema': schema,
                'schema': schema,
                'annotations': ann,
                'kind': kind,
                'enabled': True,
                'confirm': kind == 'write',
                'read_only_hint': ann.get('readOnlyHint'),
                'readback_tool': cfg.get('readback_tool') or '',
                'readback_field': cfg.get('readback_field') or '',
            })
    return out
