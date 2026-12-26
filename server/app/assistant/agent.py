# -*- coding: utf-8 -*-
"""AGENT-01：首页 AI 助手的模型驱动工具循环（第一版只读）。

- 工具只来自随州 MCP 的发现缓存（`office.mcp_service.tools` 的 name/description/inputSchema），
  只用平台显式只读白名单里的三个：workorder_get / budget_execution_dashboard / query_metric。
- 调用走 `app.mcp_host.service.invoke`（同一个 MCP 客户端、当前登录人自己的随州 token、审计、
  超时）；本模块不直连业务库。
- 写工具 workorder_update_status 不暴露给模型、也不允许执行：模型若点名调用它，只返回
  “需要本人确认、本次未执行”的工具消息；为下一票确认闸门保留 blocked/confirmation_required 事件。
- 模型：沿用现有 LLM 配置（`app.agent.config.llm()`），OpenAI 兼容 function calling。
"""
from __future__ import annotations

import json
import logging
import os

from app.agent import config as agent_config
from app.assistant import store
from app.mcp_host import service as mcp_service
from app.mcp_host import store as mcp_store
from app.mcp_host.client import McpHostError

logger = logging.getLogger(__name__)

SERVICE_CODE = 'suizhou'
ALLOWED_TOOLS = ('workorder_get', 'budget_execution_dashboard', 'query_metric')
WRITE_TOOLS = ('workorder_update_status',)

SYSTEM_PROMPT = (
    '你是 AI 办公平台的助手，用随州业务系统的只读 MCP 工具回答用户问题。必须遵守：\n'
    '1. 先给结论，再给依据。\n'
    '2. 只能引用工具返回的真实数据；没查到的、工具报错的就直说查不到或失败，不要编造、不要猜测。\n'
    '3. 数字必须逐字照抄工具返回（不换算、不四舍五入、不自己计算）；单位也用工具返回的。\n'
    '4. 必须写清来源：系统（随州）、工具/指标、时间范围、数据截止时间、单位、数据范围（data_scope）。'
    '工具返回里有哪个字段就写哪个；没有返回的写“未提供”。\n'
    '5. 你没有写工具。用户要求修改工单状态等写操作时，绝不能说已经修改；第一句必须明确说：'
    '“修改工单状态需要本人确认，本次未执行任何修改。” 然后说明当前版本只支持查询。\n'
    '6. 需要多个数据时可以多次调用工具；缺少必要参数（如工单号、年份）时先向用户问清楚。\n'
    '7. 用简洁的中文回答，不要输出 JSON 或代码块。'
)


class AssistantError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message)


def _int_env(name: str, default: int, low: int, high: int) -> int:
    try:
        n = int(os.getenv(name) or default)
    except (TypeError, ValueError):
        n = default
    return max(low, min(n, high))


def _no_thinking() -> bool:
    return (os.getenv('ASSISTANT_NO_THINKING') or '1').strip().lower() not in ('0', 'false')


def _login(actor) -> str:
    return str(getattr(actor, 'username', '') or '').strip()


def _model_name() -> str:
    try:
        return str(agent_config.llm()[2] or '')
    except Exception:                                  # noqa: BLE001 - 配置缺失时仍让流程可读
        logger.warning('assistant model config unavailable')
        return ''


def _allowed(name: str) -> bool:
    return name in ALLOWED_TOOLS and mcp_service.is_read_only(SERVICE_CODE, name)


def _tools_from_cache() -> tuple[list[dict], dict | None]:
    """从 MCP 发现缓存取工具 schema；只暴露平台只读白名单内的工具。"""
    svc = mcp_store.get_service(SERVICE_CODE)
    raw = (svc or {}).get('tools') or []
    tools = []
    for t in raw:
        if not isinstance(t, dict):
            continue
        name = str(t.get('name') or '')
        if not _allowed(name):
            continue
        schema = t.get('inputSchema')
        if not isinstance(schema, dict):
            schema = {'type': 'object', 'properties': {}}
        tools.append({'type': 'function', 'function': {
            'name': name,
            'description': str(t.get('description') or '')[:1200],
            'parameters': schema,
        }})
    return tools, svc


async def _load_tools(actor) -> tuple[list[dict], dict | None]:
    tools, svc = _tools_from_cache()
    if not tools:                                    # 还没做过发现：用本人 token 刷一次
        await mcp_service.refresh_discovery(actor, SERVICE_CODE)
        tools, svc = _tools_from_cache()
    return tools, svc


_CLIENTS: dict = {}


def _openai_client(base: str, key: str):
    from openai import AsyncOpenAI

    k = base + '|' + key[-8:]
    client = _CLIENTS.get(k)
    if client is None:
        timeout = float(os.getenv('ASSISTANT_LLM_TIMEOUT') or 60.0)
        client = AsyncOpenAI(base_url=base, api_key=key, timeout=timeout)
        _CLIENTS[k] = client
    return client


def _normalize_response(resp) -> dict:
    try:
        msg = resp.choices[0].message
    except (AttributeError, IndexError, TypeError):
        return {'content': '', 'tool_calls': []}
    calls = []
    for tc in (getattr(msg, 'tool_calls', None) or []):
        fn = getattr(tc, 'function', None)
        calls.append({
            'id': str(getattr(tc, 'id', '') or ''),
            'name': str(getattr(fn, 'name', '') or ''),
            'arguments': str(getattr(fn, 'arguments', '') or '{}'),
        })
    return {'content': str(getattr(msg, 'content', None) or ''), 'tool_calls': calls}


async def _chat(messages: list[dict], tools: list[dict], *, model: str | None = None) -> dict:
    """真实模型调用（OpenAI 兼容 function calling）。测试里直接替换本函数。"""
    base, key, name = agent_config.llm()
    kwargs: dict = {'model': model or name, 'messages': messages, 'temperature': 0}
    if tools:
        kwargs['tools'] = tools
        kwargs['tool_choice'] = 'auto'
    if _no_thinking():
        kwargs['extra_body'] = {'chat_template_kwargs': {'enable_thinking': False}}
    resp = await _openai_client(base, key).chat.completions.create(**kwargs)
    return _normalize_response(resp)


def _title(text: str) -> str:
    t = ' '.join(str(text or '').split())
    return t[:40]


def _parse_arguments(raw):
    if isinstance(raw, dict):
        return raw, ''
    s = str(raw if raw is not None else '').strip() or '{}'
    try:
        val = json.loads(s)
    except ValueError:
        return {}, '工具参数不是合法 JSON，未调用工具'
    if not isinstance(val, dict):
        return {}, '工具参数必须是对象，未调用工具'
    return val, ''


def _blocked_message(name: str) -> str:
    if name in WRITE_TOOLS:
        return ('修改工单状态属于写操作：本版本不会执行写入，需要本人在确认单上确认后由写流程处理；'
                '本次未执行任何修改。请直接告诉用户：修改工单状态需要本人确认，当前只支持查询。')
    return ('工具 %s 不在本助手允许的只读工具范围内，本次没有调用它；请只用已提供的只读工具查询，'
            '或如实告诉用户当前不支持该操作。' % (name or '(未知)'))


def _tool_content(result: dict) -> str:
    res = result.get('result') or {}
    if res.get('is_error'):
        return json.dumps({'error': str(res.get('text') or '工具返回错误')[:2000]},
                          ensure_ascii=False)
    payload = res.get('structured')
    if payload is None:
        payload = res.get('text') or ''
    if isinstance(payload, (dict, list)):
        s = json.dumps(payload, ensure_ascii=False)
    else:
        s = str(payload)
    cap = _int_env('ASSISTANT_TOOL_RESULT_CHARS', 12000, 1000, 60000)
    if len(s) > cap:
        return s[:cap] + '…(已截断)'
    return s


def _source_for(tool: str, args: dict, structured) -> dict:
    """从工具返回里摘来源字段（有就带，没有就不编）。"""
    src: dict = {'tool': tool, 'system': 'suizhou', 'arguments': args}
    if not isinstance(structured, dict):
        return src
    sysinfo = structured.get('system')
    if isinstance(sysinfo, dict):
        src['system'] = str(sysinfo.get('name') or sysinfo.get('code') or 'suizhou')
        if sysinfo.get('code'):
            src['system_code'] = str(sysinfo.get('code'))
    for key in ('metric', 'metric_name', 'period', 'unit', 'data_cutoff', 'data_latest',
                'data_scope', 'time_range', 'value'):
        if structured.get(key) is not None:
            src[key] = structured.get(key)
    data = structured.get('data')
    if isinstance(data, dict):
        for key in ('data_scope', 'dataScope'):
            if data.get(key) is not None and 'data_scope' not in src:
                src['data_scope'] = data.get(key)
        if tool == 'workorder_get':
            wk = {k: data.get(k) for k in ('id', 'workCode', 'workName', 'workStatus',
                                           'powerCompanyName', 'powerAreaName', 'updateTime')
                  if k in data}
            if wk:
                src['workorder'] = wk
    return src


async def run_turn(actor, message: str, *, conversation_id: int | None = None) -> dict:
    """一轮对话：加载/创建会话 → 存用户消息 → 模型工具循环（只读 MCP）→ 存回答。"""
    text = str(message or '').strip()
    if not text:
        raise AssistantError(400, 'ASSISTANT_MESSAGE_REQUIRED', '消息不能为空')
    login = _login(actor)
    if not login:
        raise AssistantError(401, 'NOT_AUTHENTICATED', '缺少登录身份')
    store.ensure()
    if conversation_id is not None:
        conv = store.get_conversation(int(conversation_id), login)
        if conv is None:
            raise AssistantError(404, 'ASSISTANT_CONVERSATION_NOT_FOUND',
                                 '会话不存在或不属于当前账号')
    else:
        conv = store.create_conversation(login, _title(text))
    cid = int(conv['id'])

    history_turns = _int_env('ASSISTANT_HISTORY_TURNS', 10, 1, 50)
    history = store.recent_messages(cid, limit=history_turns * 2)
    user_msg = store.append_message(cid, login, 'user', text)
    model_name = _model_name()

    def _finish(answer: str, *, status: str, tool_events: list | None = None,
                sources: list | None = None, steps: int = 0, error: dict | None = None,
                login_required: bool = False) -> dict:
        asst = store.append_message(cid, login, 'assistant', answer, tool_calls=tool_events or [],
                                    sources=sources or [], status=status, model=model_name)
        store.touch_conversation(cid)
        out = {
            'conversation_id': cid,
            'user_message_id': int(user_msg['id']),
            'assistant_message_id': int(asst['id']),
            'status': status,
            'login_required': bool(login_required),
            'answer': answer,
            'sources': sources or [],
            'tool_calls': tool_events or [],
            'model': model_name,
            'steps': int(steps),
        }
        if error:
            out['error'] = error
        return out

    # 身份：必须当前登录人自己的随州登录态
    try:
        mcp_service.require_token(actor)
    except McpHostError as exc:
        return _finish(exc.message, status='login_required', login_required=True,
                       error={'code': exc.code, 'message': exc.message})

    try:
        tools, _svc = await _load_tools(actor)
    except McpHostError as exc:
        return _finish('暂时无法连接随州业务系统：' + exc.message, status='mcp_error',
                       error={'code': exc.code, 'message': exc.message})
    if not tools:
        return _finish('随州业务系统当前没有可用的只读工具（未发现或未登记），请联系管理员刷新 MCP 服务。',
                       status='no_tools')
    exposed = {t['function']['name'] for t in tools}

    messages: list[dict] = [{'role': 'system', 'content': SYSTEM_PROMPT}]
    for m in history:
        if m.get('role') in ('user', 'assistant') and str(m.get('content') or '').strip():
            messages.append({'role': m['role'], 'content': str(m.get('content') or '')})
    messages.append({'role': 'user', 'content': text})

    max_steps = _int_env('ASSISTANT_MAX_STEPS', 6, 1, 12)
    tool_events: list[dict] = []
    answer = ''
    status = 'done'
    steps = 0
    for step in range(1, max_steps + 1):
        steps = step
        try:
            resp = await _chat(messages, tools, model=model_name or None)
        except Exception as exc:                    # noqa: BLE001 - 模型/网关错误给可读回答
            logger.warning('assistant model call failed: %s', type(exc).__name__)
            status = 'model_error'
            answer = '模型调用失败，暂时无法回答，请稍后再试。'
            break
        content = str(resp.get('content') or '').strip()
        calls = resp.get('tool_calls') or []
        if not calls:
            answer = content
            break

        wire_calls = []
        for i, tc in enumerate(calls):
            call_id = str(tc.get('id') or '') or ('call_%d_%d' % (step, i))
            wire_calls.append({
                'id': call_id, 'type': 'function',
                'function': {'name': str(tc.get('name') or ''),
                             'arguments': str(tc.get('arguments') or '{}')},
            })
        messages.append({'role': 'assistant', 'content': content or None, 'tool_calls': wire_calls})

        for wc, tc in zip(wire_calls, calls):
            call_id = wc['id']
            name = wc['function']['name']
            args, arg_err = _parse_arguments(tc.get('arguments'))
            if arg_err:
                tool_events.append({'tool': name, 'arguments': args, 'status': 'failed',
                                    'error': arg_err})
                messages.append({'role': 'tool', 'tool_call_id': call_id,
                                 'content': json.dumps({'error': arg_err}, ensure_ascii=False)})
                continue
            if name not in exposed:
                blocked_msg = _blocked_message(name)
                tool_events.append({
                    'tool': name, 'arguments': args, 'status': 'blocked', 'blocked': True,
                    'confirmation_required': name in WRITE_TOOLS,
                    'error': 'confirmation_required' if name in WRITE_TOOLS else 'tool_not_allowed',
                    'message': blocked_msg,
                })
                messages.append({'role': 'tool', 'tool_call_id': call_id, 'content': blocked_msg})
                continue
            try:
                result = await mcp_service.invoke(actor, SERVICE_CODE, name, args)
            except McpHostError as exc:
                tool_events.append({'tool': name, 'arguments': args, 'status': 'failed',
                                    'error': exc.message})
                messages.append({'role': 'tool', 'tool_call_id': call_id,
                                 'content': json.dumps({'error': exc.message}, ensure_ascii=False)})
                continue
            result = result or {}
            res_obj = result.get('result') or {}
            if result.get('status') != 'done' or res_obj.get('is_error'):
                err = str(result.get('error') or res_obj.get('text') or '工具调用失败')[:1000]
                tool_events.append({'tool': name, 'arguments': args, 'status': 'failed',
                                    'error': err, 'mcp_call_id': result.get('mcp_call_id')})
                messages.append({'role': 'tool', 'tool_call_id': call_id,
                                 'content': json.dumps({'error': err}, ensure_ascii=False)})
                continue
            structured = res_obj.get('structured')
            src = _source_for(name, args, structured)
            tool_events.append({'tool': name, 'arguments': args, 'status': 'done',
                                'blocked': False, 'confirmation_required': False,
                                'mcp_call_id': result.get('mcp_call_id'), 'source': src})
            messages.append({'role': 'tool', 'tool_call_id': call_id,
                             'content': _tool_content(result)})
    else:
        status = 'max_steps'

    if not answer:
        answer = ('步骤过多，暂未得到最终结论，请把问题拆小后再问。'
                  if status == 'max_steps' else '暂未得到结论，请稍后再试。')
        if status == 'done':
            status = 'error'
    sources = [e['source'] for e in tool_events if isinstance(e.get('source'), dict)]
    return _finish(answer, status=status, tool_events=tool_events, sources=sources, steps=steps)
