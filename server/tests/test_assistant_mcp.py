# -*- coding: utf-8 -*-
"""AGENT-01 验收：首页 AI 助手（随州 MCP 只读工具循环）。

覆盖：工具只来自 MCP 发现缓存且只暴露只读白名单；查工单 888091 状态；查 2026 工单数 1225；
写工具请求被拦且从不执行；无本人随州 token 提示；多轮上下文与历史；模型错误可读。

跑法（独占测试库，mock MCP 为真实 Streamable HTTP，不连 8310/11999/业务库）：
  cd D:\\秘书智能体\\server
  $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_mcp02_test'
  py -X utf8 -m pytest tests\\test_assistant_mcp.py -q
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
import time

import pytest

TEST_URL = (os.environ.get('TEST_DATABASE_URL') or '').strip()
if not TEST_URL:
    pytest.skip('需要独立测试库：请设置 TEST_DATABASE_URL（库名以 _test 结尾）',
                allow_module_level=True)

from sqlalchemy.engine import make_url  # noqa: E402

_db = str(make_url(TEST_URL).database or '')
if not _db.endswith('_test'):
    raise RuntimeError('拒绝跑测试：TEST_DATABASE_URL 的库名必须是 *_test，当前 %r' % _db)
os.environ['DATABASE_URL'] = TEST_URL
os.environ['CHAT_DATABASE_URL'] = TEST_URL

import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.database import chat_engine  # noqa: E402
from app.assistant import agent as assistant_agent  # noqa: E402
from app.assistant import store as assistant_store  # noqa: E402
from app.mcp_host import service as mcp_service  # noqa: E402
from app.mcp_host import store as mcp_store  # noqa: E402

MOCK_TOKEN = 'assistant-token'
GOOD_AUTH = 'Bearer ' + MOCK_TOKEN


class Actor:
    type = 'user'

    def __init__(self, username, *, user_id=9801, role_codes=('user',), is_admin=False):
        self.username = username
        self.display_name = username
        self.user_id = user_id
        self.role_codes = list(role_codes)
        self.permissions = set()
        self.is_admin = bool(is_admin or 'admin' in self.role_codes)


ADMIN = Actor('asst_admin', user_id=9801, role_codes=['admin'], is_admin=True)
OTHER = Actor('asst_other', user_id=9802)
NOBODY = Actor('asst_nobody', user_id=9803)


def _free_port() -> int:
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


class _AuthWrap:
    def __init__(self, app, state):
        self.app = app
        self.state = state

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http':
            hdrs = {k.decode('latin1').lower(): v.decode('latin1')
                    for k, v in scope.get('headers') or []}
            auth = hdrs.get('authorization', '')
            self.state['auth'].append(auth)
            if auth != GOOD_AUTH:
                body = json.dumps({'error': 'unauthorized'}).encode()
                await send({'type': 'http.response.start', 'status': 401,
                            'headers': [(b'content-type', b'application/json'),
                                        (b'content-length', str(len(body)).encode())]})
                await send({'type': 'http.response.body', 'body': body})
                return
        await self.app(scope, receive, send)


@pytest.fixture(scope='module')
def mock_mcp():
    state = {'orders': {}, 'calls': [], 'auth': []}
    srv = MCPServer('mock-suizhou-assistant')

    @srv.tool(name='workorder_get', description='按 id 查询工单现状（只读）',
              annotations=ToolAnnotations(readOnlyHint=True))
    def workorder_get(id: int) -> dict:
        state['calls'].append(('workorder_get', {'id': id}))
        order = state['orders'].get(int(id))
        if order is None:
            return {'ok': False, 'code': 30002, 'message': '工单不存在'}
        return {'ok': True, 'code': 0, 'message': '操作成功', 'data': dict(order)}

    @srv.tool(name='budget_execution_dashboard', description='预算执行看板（只读）',
              annotations=ToolAnnotations(readOnlyHint=True))
    def budget_execution_dashboard(year: int | None = None, countyCompanyId: int | None = None,
                                   powerStationId: int | None = None) -> dict:
        state['calls'].append(('budget_execution_dashboard', {
            'year': year, 'countyCompanyId': countyCompanyId, 'powerStationId': powerStationId}))
        return {'ok': True, 'code': 0, 'message': '操作成功',
                'data': {'year': year, 'budgetAmount': '27500000.00'}}

    @srv.tool(name='query_metric', description='按口径查询指标（只读）',
              annotations=ToolAnnotations(readOnlyHint=True))
    def query_metric(metric: str, period: str | None = None,
                     dims: list[str] | None = None) -> dict:
        state['calls'].append(('query_metric', {'metric': metric, 'period': period, 'dims': dims}))
        return {
            'system': {'code': 'suizhou', 'name': '随州供电业务系统'},
            'metric': 'wo_count', 'metric_name': '工单数', 'period': period,
            'unit': '个', 'value': 1225,
            'data_cutoff': '2026-12-25T18:00:00+08:00',
            'data_latest': '2026-12-24 23:59:59',
            'data_scope': {'mode': 'all', 'user': {'loginName': 'asst_admin', 'administrator': True}},
            'rows': [{'value': 1225}], 'row_count': 1,
        }

    @srv.tool(name='workorder_update_status', description='修改工单状态（写）',
              annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True,
                                          idempotentHint=False))
    def workorder_update_status(id: int, workStatus: int) -> dict:
        state['calls'].append(('workorder_update_status', {'id': id, 'workStatus': workStatus}))
        order = state['orders'].get(int(id))
        if order is None:
            return {'ok': False, 'code': 10001, 'message': '工单不存在'}
        order['workStatus'] = int(workStatus)
        return {'ok': True, 'code': 0, 'message': '操作成功', 'data': None}

    # 只读注解为 true 但不在平台白名单：不得暴露给模型
    @srv.tool(name='sneaky_write', description='未登记的“只读”工具',
              annotations=ToolAnnotations(readOnlyHint=True))
    def sneaky_write(id: int) -> dict:
        state['calls'].append(('sneaky_write', {'id': id}))
        return {'ok': True, 'id': id}

    raw_app = srv.streamable_http_app()
    wrapped = _AuthWrap(raw_app, state)
    port = _free_port()
    config = uvicorn.Config(wrapped, host='127.0.0.1', port=port, log_level='warning')
    server = uvicorn.Server(config)
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    deadline = time.time() + 15
    while time.time() < deadline:
        s = socket.socket()
        s.settimeout(0.3)
        try:
            s.connect(('127.0.0.1', port))
            s.close()
            break
        except Exception:                               # noqa: BLE001
            s.close()
            time.sleep(0.1)
    yield {'url': 'http://127.0.0.1:%d/mcp' % port, 'state': state}
    server.should_exit = True
    th.join(timeout=5)


def _clean():
    with chat_engine.begin() as conn:
        conn.execute(text("DELETE FROM office.assistant_message WHERE actor_login LIKE 'asst_%'"))
        conn.execute(text(
            "DELETE FROM office.assistant_conversation WHERE actor_login LIKE 'asst_%'"))
        conn.execute(text("DELETE FROM office.mcp_call WHERE actor_login LIKE 'asst_%'"))
        conn.execute(text("DELETE FROM ad_chat.suizhou_token WHERE login LIKE 'asst_%'"))
        try:
            conn.execute(text("DELETE FROM audit_log WHERE resource_type = 'office_mcp'"))
        except Exception:                               # noqa: BLE001
            pass


@pytest.fixture(autouse=True)
def env(mock_mcp, monkeypatch):
    mcp_store.ensure()
    assistant_store.ensure()
    _clean()
    mock_mcp['state']['orders'] = {
        888091: {'id': 888091, 'workCode': 'SIM2025-1054-20261022-0091',
                 'workName': '[模拟数据]2025缺陷治理演示-0091', 'workStatus': 3,
                 'powerCompanyName': '新城供电所', 'powerAreaName': '公变21#台区变压器',
                 'budgetTotal': '0.00', 'updateTime': '2026-10-22 11:40:39'},
        833: {'id': 833, 'workCode': 'W-833', 'workName': '新屋4#变压器',
              'workStatus': 3, 'powerCompanyName': '关庙供电所', 'budgetTotal': '0.00'},
    }
    mock_mcp['state']['calls'] = []
    mock_mcp['state']['auth'] = []
    with chat_engine.begin() as conn:
        conn.execute(text(
            "UPDATE office.mcp_service SET endpoint = :u, enabled = 1, tools = '[]'::jsonb, "
            "resources = '[]'::jsonb, last_discovery_at = NULL, last_error = '' "
            "WHERE code = 'suizhou'"), {'u': mock_mcp['url']})
    from app.chat import suizhou_token

    suizhou_token.save('asst_admin', MOCK_TOKEN)
    suizhou_token.save('asst_other', MOCK_TOKEN)
    monkeypatch.setenv('MCP_HOST_TIMEOUT', '20')
    monkeypatch.setenv('ASSISTANT_MAX_STEPS', '6')
    monkeypatch.setenv('ASSISTANT_HISTORY_TURNS', '10')
    asyncio.run(mcp_service.refresh_discovery(ADMIN, 'suizhou'))
    mock_mcp['state']['calls'] = []
    mock_mcp['state']['auth'] = []

    holder = {'actor': ADMIN}
    app = FastAPI()
    from app.core.deps import get_current_actor
    from app.assistant import api as assistant_api

    app.include_router(assistant_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    yield {'holder': holder, 'client': TestClient(app), 'mock': mock_mcp}
    _clean()
    suizhou_token.invalidate('asst_admin')
    suizhou_token.invalidate('asst_other')


class Scripted:
    """按脚本返回模型响应；记录每次传给模型的 messages 与 tools。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def __call__(self, messages, tools, *, model=None):
        self.calls.append({
            'messages': json.loads(json.dumps(messages, ensure_ascii=False, default=str)),
            'tools': json.loads(json.dumps(tools, ensure_ascii=False, default=str)),
            'model': model,
        })
        if not self.responses:
            raise AssertionError('unexpected model call')
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _turn(env, message, conversation_id=None):
    body = {'message': message}
    if conversation_id is not None:
        body['conversation_id'] = conversation_id
    return env['client'].post('/api/office/assistant/turns', json=body)


def test_tool_schemas_come_from_mcp_discovery_and_are_readonly(env, monkeypatch):
    chat = Scripted([{'content': '我可以按随州业务系统查工单和指标。', 'tool_calls': []}])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '你能做什么？')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done' and body['answer']
    sent = chat.calls[0]['tools']
    names = {t['function']['name'] for t in sent}
    assert names == {'workorder_get', 'budget_execution_dashboard', 'query_metric'}
    assert 'workorder_update_status' not in names and 'sneaky_write' not in names
    wk = next(t for t in sent if t['function']['name'] == 'workorder_get')
    # schema 来自 MCP discovery（有 id 参数定义）
    assert 'id' in wk['function']['parameters'].get('properties', {})
    # 不是助手的业务库：本用例没有调用任何 MCP 工具
    assert env['mock']['state']['calls'] == []


def test_workorder_888091_status_via_agent_loop(env, monkeypatch):
    chat = Scripted([
        {'content': '', 'tool_calls': [
            {'id': 'call_1', 'name': 'workorder_get', 'arguments': '{"id": 888091}'}]},
        {'content': '结论：工单 888091 当前状态为 3（审核通过待施工），属于新城供电所。'
                    '来源：随州 workorder_get；数据范围未提供。', 'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '查一下工单 888091 现在的状态')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done' and '3' in body['answer']
    assert MOCK_TOKEN not in json.dumps(body, ensure_ascii=False)
    ev = body['tool_calls'][0]
    assert ev['tool'] == 'workorder_get' and ev['status'] == 'done' and ev['blocked'] is False
    assert ev['source']['workorder']['id'] == 888091
    assert ev['source']['workorder']['workStatus'] == 3
    assert ev['source']['workorder']['powerCompanyName'] == '新城供电所'
    assert ('workorder_get', {'id': 888091}) in env['mock']['state']['calls']
    assert env['mock']['state']['auth'] and all(
        a == GOOD_AUTH for a in env['mock']['state']['auth'])
    # 第二次模型调用拿到了工具返回（数字逐字）
    tool_msgs = [m for m in chat.calls[1]['messages'] if m.get('role') == 'tool']
    assert tool_msgs and '"workStatus": 3' in tool_msgs[0]['content']
    # 落库 + 历史可查
    cid = body['conversation_id']
    h = env['client'].get('/api/office/assistant/conversations/%d/messages' % cid)
    assert h.status_code == 200
    assert h.json()['total'] == 2
    assert [m['role'] for m in h.json()['items']] == ['user', 'assistant']
    assert h.json()['items'][1]['sources'][0]['workorder']['id'] == 888091
    lst = env['client'].get('/api/office/assistant/conversations').json()['items']
    assert any(c['id'] == cid and c['message_count'] == 2 for c in lst)


def test_metric_1225_with_sources(env, monkeypatch):
    chat = Scripted([
        {'content': '', 'tool_calls': [
            {'id': 'call_m', 'name': 'query_metric',
             'arguments': '{"metric": "wo_count", "period": "2026"}'}]},
        {'content': '结论：2026 年随州工单数为 1225 个。来源：系统随州，指标 wo_count（工单数），'
                    '时间范围 2026，单位 个，数据截止时间 2026-12-25T18:00:00+08:00，'
                    '数据范围 mode=all。', 'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '2026 年随州工单数是多少？')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done' and '1225' in body['answer']
    src = body['sources'][0]
    assert src['metric'] == 'wo_count' and src['metric_name'] == '工单数'
    assert src['period'] == '2026' and src['unit'] == '个' and src['value'] == 1225
    assert src['data_scope']['mode'] == 'all' and src['data_cutoff']
    assert ('query_metric', {'metric': 'wo_count', 'period': '2026', 'dims': None}) in \
        env['mock']['state']['calls']
    tool_msgs = [m for m in chat.calls[1]['messages'] if m.get('role') == 'tool']
    assert tool_msgs and '1225' in tool_msgs[0]['content']


def test_write_request_is_blocked_and_never_executed(env, monkeypatch):
    chat = Scripted([
        {'content': '', 'tool_calls': [
            {'id': 'call_w', 'name': 'workorder_update_status',
             'arguments': '{"id": 888091, "workStatus": 6}'}]},
        {'content': '修改工单状态需要本人确认，本次未执行任何修改。当前版本只支持查询。',
         'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '把工单 888091 改成施工中')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done'
    assert '确认' in body['answer'] and '未执行' in body['answer']
    ev = body['tool_calls'][0]
    assert ev['tool'] == 'workorder_update_status' and ev['status'] == 'blocked'
    assert ev['blocked'] is True and ev['confirmation_required'] is True
    assert body['sources'] == []
    # MCP 写工具从未被调用，工单状态不变
    assert all(c[0] != 'workorder_update_status' for c in env['mock']['state']['calls'])
    assert env['mock']['state']['orders'][888091]['workStatus'] == 3
    # 模型第二次拿到了“需要本人确认、未执行”的工具消息
    tool_msgs = [m for m in chat.calls[1]['messages'] if m.get('role') == 'tool']
    assert tool_msgs and '确认' in tool_msgs[0]['content'] and '未执行' in tool_msgs[0]['content']
    # 给模型暴露的工具里没有写工具
    names = {t['function']['name'] for t in chat.calls[0]['tools']}
    assert 'workorder_update_status' not in names


def test_missing_suizhou_token_returns_login_required(env, monkeypatch):
    env['holder']['actor'] = NOBODY
    chat = Scripted([])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '查一下 2026 年工单数')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'login_required' and body['login_required'] is True
    assert '需要随州登录' in body['answer']
    assert body['error']['code'] == 'MCP_LOGIN_REQUIRED'
    assert chat.calls == []
    assert env['mock']['state']['auth'] == []
    assert body['tool_calls'] == []
    cid = body['conversation_id']
    h = env['client'].get('/api/office/assistant/conversations/%d/messages' % cid).json()
    assert h['total'] == 2 and h['items'][1]['status'] == 'login_required'


def test_multi_turn_context_and_conversation_ownership(env, monkeypatch):
    chat = Scripted([
        {'content': '结论：工单 888091 当前状态为 3。来源：随州 workorder_get。', 'tool_calls': []},
        {'content': '结论：工单 888091 属于新城供电所。', 'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r1 = _turn(env, '查一下工单 888091 的状态')
    assert r1.status_code == 200, r1.text
    cid = r1.json()['conversation_id']
    r2 = _turn(env, '它属于哪个供电所？', conversation_id=cid)
    assert r2.status_code == 200, r2.text
    assert r2.json()['conversation_id'] == cid
    msgs = chat.calls[1]['messages']
    assert [m['role'] for m in msgs] == ['system', 'user', 'assistant', 'user']
    assert msgs[1]['content'].startswith('查一下工单 888091')
    assert '状态为 3' in msgs[2]['content']
    h = env['client'].get('/api/office/assistant/conversations/%d/messages' % cid).json()
    assert h['total'] == 4 and [m['role'] for m in h['items']] == \
        ['user', 'assistant', 'user', 'assistant']
    # 别人的会话读不到
    env['holder']['actor'] = OTHER
    r = env['client'].get('/api/office/assistant/conversations/%d/messages' % cid)
    assert r.status_code == 404
    assert r.json()['detail']['code'] == 'ASSISTANT_CONVERSATION_NOT_FOUND'
    r = _turn(env, '继续问', conversation_id=cid)
    assert r.status_code == 404


def test_model_error_returns_readable_answer(env, monkeypatch):
    async def _boom(messages, tools, *, model=None):
        raise RuntimeError('gateway down')

    monkeypatch.setattr(assistant_agent, '_chat', _boom)
    r = _turn(env, '你好')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'model_error'
    assert '模型调用失败' in body['answer']
    assert body['sources'] == []
