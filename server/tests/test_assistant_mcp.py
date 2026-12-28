# -*- coding: utf-8 -*-
"""BE-02/BE-03 验收：首页 AI 助手（动态工具 + 知识/技能/工作流 + 写操作确认）。

覆盖：平台级定位与用户上下文；从 mcp_host.list_enabled_tools 动态取已启用工具（多系统不重名、
写工具动态暴露但只出待确认卡）；知识检索出处；5 个技能；4 个工作流说明；多轮上下文；模型错误可读；
确认后经 MCP 执行一次并回读；取消不动；过期/他人/重复确认拒绝；缺随州登录时失败不重试。

跑法（独占测试库，mock MCP 为真实 Streamable HTTP，不连 8310/11999/业务库）：
  cd D:\\秘书智能体\\server
  $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_be02_test'
  py -X utf8 -m pytest tests\\test_assistant_mcp.py -q
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
import time
from types import SimpleNamespace
from typing import Annotated

import pytest
from pydantic import Field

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
from app.mcp_host.client import McpHostError  # noqa: E402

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
    def workorder_update_status(
        id: Annotated[int, Field(description='工单 id（正整数）')],
        workStatus: Annotated[int, Field(description='目标状态：0/1/2/3/4/5/6/7/9/10')],
    ) -> dict:
        state['calls'].append(('workorder_update_status', {'id': id, 'workStatus': workStatus}))
        order = state['orders'].get(int(id))
        if order is None:
            return {'ok': False, 'code': 10001, 'message': '工单不存在'}
        order['workStatus'] = int(workStatus)
        return {'ok': True, 'code': 0, 'message': '操作成功', 'data': None}

    @srv.tool(name='workorder_audit', description='审批工单（写）',
              annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True,
                                          idempotentHint=False))
    def workorder_audit(
        workOrderId: Annotated[int, Field(description='工单 id（正整数）')],
        taskId: Annotated[int, Field(
            description='当前审批任务编号（正整数；先用「我的待审批」查到该工单的待办任务）')],
        decision: Annotated[str, Field(
            description='审批决定',
            json_schema_extra={'enum': ['approve', 'reject'],
                               'enumDescriptions': ['通过', '驳回']})],
        opinion: Annotated[str, Field(
            description='审批意见（必填）；驳回写原因，通过也请填写，如“同意”。')],
    ) -> dict:
        state['calls'].append(('workorder_audit', {
            'workOrderId': workOrderId, 'taskId': taskId,
            'decision': decision, 'opinion': opinion}))
        return {'ok': True, 'code': 0, 'message': '操作成功', 'readbackOk': True}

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
        conn.execute(text(
            "DELETE FROM office.assistant_confirmation WHERE actor_login LIKE 'asst_%'"))
        conn.execute(text("DELETE FROM office.assistant_message WHERE actor_login LIKE 'asst_%'"))
        conn.execute(text(
            "DELETE FROM office.assistant_conversation WHERE actor_login LIKE 'asst_%'"))
        conn.execute(text("DELETE FROM office.mcp_call WHERE actor_login LIKE 'asst_%'"))
        conn.execute(text("DELETE FROM office.mcp_tool"))
        conn.execute(text("DELETE FROM office.mcp_service WHERE code <> 'suizhou'"))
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
            "UPDATE office.mcp_service SET endpoint = :u, enabled = 1, description = '', "
            "owner = '', auth_mode = 'user_delegated', tools = '[]'::jsonb, "
            "resources = '[]'::jsonb, last_discovery_at = NULL, last_error = '' "
            "WHERE code = 'suizhou'"), {'u': mock_mcp['url']})
    from app.chat import suizhou_token

    suizhou_token.save('asst_admin', MOCK_TOKEN)
    suizhou_token.save('asst_other', MOCK_TOKEN)
    monkeypatch.setenv('MCP_HOST_TIMEOUT', '20')
    monkeypatch.setenv('ASSISTANT_MAX_STEPS', '6')
    monkeypatch.setenv('ASSISTANT_HISTORY_TURNS', '10')
    asyncio.run(mcp_service.refresh_discovery(ADMIN, 'suizhou'))
    for name, cfg in {
        'workorder_get': {'kind': 'read', 'enabled': True,
                          'business_name': '查工单',
                          'description': '按工单 id 查询工单现状'},
        'budget_execution_dashboard': {'kind': 'read', 'enabled': True,
                                       'business_name': '看预算执行看板',
                                       'description': '按年度等条件查看预算执行看板'},
        'query_metric': {'kind': 'read', 'enabled': True,
                         'business_name': '查指标', 'description': '按预定义口径查询指标'},
        'workorder_update_status': {
            'kind': 'write', 'enabled': True, 'business_name': '改工单状态',
            'readback_tool': 'workorder_get', 'readback_field': 'workStatus,work_status',
            'readback_args': {'id': 'id'}, 'readback_expect_arg': 'workStatus',
        },
        'workorder_audit': {
            'kind': 'write', 'enabled': True, 'business_name': '审批工单',
            'description': '审批工单（通过或驳回）',
        },
    }.items():
        mcp_store.update_tool('suizhou', name, cfg)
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
    chat = Scripted([{'content': '我可以帮您查工单、看预算看板、查指标，也可以查知识、技能和工作流。',
                      'tool_calls': []}])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '你能做什么？')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done' and body['answer']
    sent = chat.calls[0]['tools']
    names = {t['function']['name'] for t in sent}
    assert names == {
        'search_knowledge', 'list_skills', 'read_skill', 'list_workflows', 'read_workflow',
        'suizhou__workorder_get', 'suizhou__budget_execution_dashboard', 'suizhou__query_metric',
        'suizhou__workorder_update_status', 'suizhou__workorder_audit',
    }
    assert 'sneaky_write' not in names
    wk = next(t for t in sent if t['function']['name'] == 'suizhou__workorder_get')
    # schema 来自 MCP discovery（有 id 参数定义）
    assert 'id' in wk['function']['parameters'].get('properties', {})
    assert '查工单' in wk['function']['description']
    wr = next(t for t in sent if t['function']['name'] == 'suizhou__workorder_update_status')
    assert '写操作' in wr['function']['description'] and '确认' in wr['function']['description']
    # 平台级定位 + 当前用户 + 当前可用能力；不写死随州/只读身份、不报工具清单
    system = chat.calls[0]['messages'][0]['content']
    assert '平台' in system and 'AI 助手' in system
    assert 'asst_admin' in system and '管理员' in system
    assert '查工单' in system and '知识库' in system and '技能' in system and '工作流' in system
    assert '可协助办理' in system and '改工单状态' in system
    assert 'suizhou__workorder_get' not in system
    assert '随州' not in system
    assert '随州' not in assistant_agent.SYSTEM_PROMPT
    assert '只读 MCP 工具' not in assistant_agent.SYSTEM_PROMPT
    assert '没有预校验能力' in system and '最终以提交结果为准' in system
    assert '第一版未开放' in system and '不得编造数据' in system
    assert '先向用户追问确认' in system and '审批意见' in system
    assert '用户明确给出后再生成确认卡' in system
    # 不是助手的业务库：本用例没有调用任何 MCP 工具
    assert env['mock']['state']['calls'] == []


def test_workorder_888091_status_via_agent_loop(env, monkeypatch):
    chat = Scripted([
        {'content': '', 'tool_calls': [
            {'id': 'call_1', 'name': 'suizhou__workorder_get',
             'arguments': '{"id": 888091}'}]},
        {'content': '结论：工单 888091 当前状态为 3（审核通过待施工），属于新城供电所。'
                    '来源：随州供电业务系统 workorder_get；数据范围未提供。', 'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '查一下工单 888091 现在的状态')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done' and '3' in body['answer']
    assert MOCK_TOKEN not in json.dumps(body, ensure_ascii=False)
    ev = body['tool_calls'][0]
    assert ev['tool'] == 'suizhou__workorder_get' and ev['status'] == 'done' and ev['blocked'] is False
    assert ev['service_code'] == 'suizhou' and ev['tool_name'] == 'workorder_get'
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
            {'id': 'call_m', 'name': 'suizhou__query_metric',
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


def test_write_request_creates_confirmation_and_never_executes(env, monkeypatch):
    chat = Scripted([
        {'content': '', 'tool_calls': [
            {'id': 'call_w', 'name': 'suizhou__workorder_update_status',
             'arguments': '{"id": 888091, "workStatus": 6}'}]},
        {'content': '修改工单状态需要本人确认，本次未执行任何修改。',
         'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '把工单 888091 改成施工中')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done'
    assert '确认' in body['answer'] and '尚未执行' in body['answer']
    ev = body['tool_calls'][0]
    assert ev['tool'] == 'suizhou__workorder_update_status'
    assert ev['status'] == 'confirmation_required'
    assert ev['blocked'] is True and ev['confirmation_required'] is True
    conf = body['confirmation']
    assert conf['id'] and conf['id'] == body['confirmations'][0]['id']
    assert conf['status'] == 'pending' and conf['title'] == '改工单状态'
    assert conf['service'] == 'suizhou' and conf['tool'] == 'workorder_update_status'
    assert conf['fields'] == [
        {'label': '工单 id（正整数）', 'value': 888091},
        {'label': '目标状态：0/1/2/3/4/5/6/7/9/10', 'value': 6},
    ]
    assert conf['assistant_message_id'] == body['assistant_message_id']
    assert body['sources'] == []
    # MCP 写工具从未被调用，工单状态不变
    assert all(c[0] != 'workorder_update_status' for c in env['mock']['state']['calls'])
    assert env['mock']['state']['orders'][888091]['workStatus'] == 3
    # 模型第二次拿到了“需要本人确认、未执行”的工具消息
    tool_msgs = [m for m in chat.calls[1]['messages'] if m.get('role') == 'tool']
    assert tool_msgs and '确认' in tool_msgs[0]['content'] and '尚未执行' in tool_msgs[0]['content']
    # 写工具已动态暴露
    names = {t['function']['name'] for t in chat.calls[0]['tools']}
    assert 'suizhou__workorder_update_status' in names


def test_missing_suizhou_token_tool_failure_is_reported(env, monkeypatch):
    env['holder']['actor'] = NOBODY
    chat = Scripted([
        {'content': '', 'tool_calls': [
            {'id': 'call_l', 'name': 'suizhou__workorder_get',
             'arguments': '{"id": 888091}'}]},
        {'content': '需要先用随州账号登录后，才能查询这个业务系统的数据；本次未查到。',
         'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '查一下 2026 年工单数')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done' and '登录' in body['answer']
    ev = body['tool_calls'][0]
    assert ev['status'] == 'failed' and ev['error_code'] == 'MCP_LOGIN_REQUIRED'
    assert env['mock']['state']['auth'] == []
    assert env['mock']['state']['calls'] == []
    # 用户消息、工具失败、助手回答都正常落库
    cid = body['conversation_id']
    h = env['client'].get('/api/office/assistant/conversations/%d/messages' % cid).json()
    assert h['total'] == 2 and h['items'][1]['status'] == 'done'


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


def test_dynamic_tools_follow_enabled_and_multi_service_names(env, monkeypatch):
    # 停用一个只读工具：不应出现在本轮给模型的 tools 中
    mcp_store.update_tool('suizhou', 'query_metric', {'enabled': False})
    chat1 = Scripted([{'content': '好的', 'tool_calls': []}])
    monkeypatch.setattr(assistant_agent, '_chat', chat1)
    assert _turn(env, '你能做什么？').status_code == 200
    names1 = {t['function']['name'] for t in chat1.calls[0]['tools']}
    assert 'suizhou__query_metric' not in names1
    assert 'suizhou__workorder_get' in names1

    # 恢复，并加第二个业务系统（同名工具必须有不同的函数名）
    mcp_store.update_tool('suizhou', 'query_metric', {'enabled': True})
    svc = mcp_service.create_service({
        'code': 'second', 'name': '第二业务系统', 'endpoint': env['mock']['url'],
        'auth_mode': 'user_delegated', 'enabled': True,
    })
    assert svc['code'] == 'second'
    asyncio.run(mcp_service.refresh_discovery(ADMIN, 'second'))
    mcp_store.update_tool('second', 'workorder_get', {
        'kind': 'read', 'enabled': True, 'business_name': '第二查工单',
        'description': '第二系统按 id 查工单'})
    chat2 = Scripted([{'content': '两个系统都能查工单。', 'tool_calls': []}])
    monkeypatch.setattr(assistant_agent, '_chat', chat2)
    assert _turn(env, '你能做什么？').status_code == 200
    names2 = {t['function']['name'] for t in chat2.calls[0]['tools']}
    assert names2 == {
        'search_knowledge', 'list_skills', 'read_skill', 'list_workflows', 'read_workflow',
        'suizhou__workorder_get', 'suizhou__budget_execution_dashboard', 'suizhou__query_metric',
        'suizhou__workorder_update_status', 'suizhou__workorder_audit',
        'second__workorder_get',
    }
    assert len(names2) == 11
    system2 = chat2.calls[0]['messages'][0]['content']
    assert '第二查工单' in system2 and '查指标' in system2
    second_read = next(t for t in chat2.calls[0]['tools']
                       if t['function']['name'] == 'second__workorder_get')
    assert second_read['function']['description'].startswith('第二查工单')


def test_knowledge_skills_workflows_tools(env, monkeypatch):
    def fake_search(db, actor, query, kb_ids, top_k):
        return SimpleNamespace(results=[
            SimpleNamespace(doc_id=29, doc_name='公文格式规范.md', kb_id=29,
                            kb_name='单位制度库', version_no=1,
                            heading_path='格式要求', content='公文格式要求正文',
                            parent_content=None, has_conflict=False),
        ], degraded=False)

    monkeypatch.setattr(assistant_agent, '_search_platform', fake_search)
    chat = Scripted([
        {'content': '', 'tool_calls': [
            {'id': 'k1', 'name': 'search_knowledge', 'arguments': '{"query": "公文格式要求"}'},
            {'id': 's1', 'name': 'list_skills', 'arguments': '{}'},
            {'id': 's2', 'name': 'read_skill', 'arguments': '{"name": "公文格式"}'},
            {'id': 'w1', 'name': 'list_workflows', 'arguments': '{}'},
            {'id': 'w2', 'name': 'read_workflow',
             'arguments': '{"name": "考评 · 项目执行效率"}'},
        ]},
        {'content': '综合知识库、技能和工作流的结论。', 'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '按公文格式和工作流说明回答')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done'
    evs = {e['tool']: e for e in body['tool_calls']}
    assert evs['search_knowledge']['status'] == 'done'
    assert evs['search_knowledge']['source']['type'] == 'knowledge'
    assert evs['search_knowledge']['source']['hits'][0]['doc_name'] == '公文格式规范.md'
    assert evs['list_skills']['status'] == 'done'
    assert evs['read_skill']['status'] == 'done'
    assert evs['list_workflows']['status'] == 'done'
    assert evs['read_workflow']['status'] == 'done'
    assert evs['read_workflow']['source'] == {
        'tool': 'read_workflow', 'type': 'workflow', 'name': '考评 · 项目执行效率'}

    tool_msgs = {m['tool_call_id']: m['content'] for m in chat.calls[1]['messages']
                 if m.get('role') == 'tool'}
    assert '公文格式规范.md' in tool_msgs['k1'] and '"doc_id": 29' in tool_msgs['k1']
    skills = json.loads(tool_msgs['s1'])
    assert {s['name'] for s in skills['skills']} == {
        '公文格式', '写工作汇报', '出Excel台账', '文章纠错', '文章速读'}
    skill = json.loads(tool_msgs['s2'])
    assert skill['name'] == '公文格式' and 'GB/T 9704' in skill['body']
    workflows = json.loads(tool_msgs['w1'])
    assert {w['name'] for w in workflows['workflows']} == {
        '项目结算与决算到期未完成', '考评 · 项目执行效率',
        '考评 · 项目执行投产比', '考评 · 预算投入与指标提升投产比'}
    wf = json.loads(tool_msgs['w2'])
    assert wf['name'] == '考评 · 项目执行效率' and len(wf['doc']) == 1544
    assert any(s.get('type') == 'knowledge' for s in body['sources'])


# ── BE-03：写操作确认流程 ─────────────────────────────────────────────────
def _create_write_card(env, monkeypatch, *, work_status=6):
    chat = Scripted([
        {'content': '', 'tool_calls': [
            {'id': 'call_w', 'name': 'suizhou__workorder_update_status',
             'arguments': json.dumps({'id': 888091, 'workStatus': work_status})}]},
        {'content': '修改工单状态需要你确认，尚未执行。', 'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '把工单 888091 改成施工中')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['confirmation'] and body['confirmation']['status'] == 'pending'
    return body


def test_missing_approval_opinion_asks_without_confirmation(env, monkeypatch):
    chat = Scripted([
        {'content': '要审批请先确认：是同意通过，还是驳回？驳回请补充审批意见和驳回原因；'
                    '请明确后我再生成确认卡。',
         'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '直接帮我审批了')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done'
    assert body['confirmation'] is None and body['confirmations'] == []
    assert body['tool_calls'] == []
    assert '审批意见' in body['answer']
    with chat_engine.connect() as conn:
        n = conn.execute(text(
            "SELECT count(*) FROM office.assistant_confirmation "
            "WHERE actor_login LIKE 'asst_%'")).scalar()
    assert n == 0


def test_confirmation_labels_follow_schema_descriptions_and_enum():
    entry = {
        'service_code': 'demo', 'tool_name': 'update_demo', 'business_name': '改状态',
        'service_name': '演示系统',
        'inputSchema': {
            'type': 'object', 'required': ['id', 'status'],
            'properties': {
                'id': {'type': 'integer', 'description': '工单 id'},
                'status': {'type': 'string', 'description': '目标状态',
                           'enum': ['draft', 'doing'],
                           'enumDescriptions': ['草稿', '施工中']},
                'note': {'type': 'string'},
                'decision': {'type': 'string', 'description': '决定',
                             'oneOf': [
                                 {'const': 'approve', 'title': '通过'},
                                 {'const': 'reject', 'title': '驳回'},
                             ]},
                'mode': {'type': 'string', 'description': '运行模式',
                         'enum': ['fast', 'safe']},
            },
        },
    }
    args = {'id': 5, 'status': 'doing', 'note': '尽快',
            'decision': 'approve', 'mode': 'fast'}
    fields = assistant_agent._confirmation_fields(entry, args)
    assert fields == [
        {'key': 'id', 'label': '工单 id', 'value': 5},
        {'key': 'status', 'label': '目标状态', 'value': '施工中'},
        {'key': 'note', 'label': 'note', 'value': '尽快'},
        {'key': 'decision', 'label': '决定', 'value': '通过'},
        {'key': 'mode', 'label': '运行模式', 'value': 'fast'},
    ]
    # 确认卡只改显示值，底层工具参数仍是模型给的原值
    assert args == {'id': 5, 'status': 'doing', 'note': '尽快',
                    'decision': 'approve', 'mode': 'fast'}
    # 非中文 label 不替换原值
    assert assistant_agent._param_value(
        {'enum': ['approve', 'reject'], 'enumNames': ['Approve', 'Reject']},
        'approve') == 'approve'
    payload = assistant_agent._confirmation_payload(entry, fields)
    pub = assistant_agent._public_confirmation({
        'confirm_id': 'abc', 'conversation_id': 1, 'status': 'pending',
        'service_code': 'demo', 'tool_name': 'update_demo', 'payload': payload,
        'actor_login': 'u', 'arguments': args})
    assert pub['title'] == '改状态'
    assert pub['fields'] == [
        {'label': '工单 id', 'value': 5},
        {'label': '目标状态', 'value': '施工中'},
        {'label': 'note', 'value': '尽快'},
        {'label': '决定', 'value': '通过'},
        {'label': '运行模式', 'value': 'fast'},
    ]


def test_disabled_write_tool_is_not_exposed(env, monkeypatch):
    mcp_store.update_tool('suizhou', 'workorder_update_status', {'enabled': False})
    chat = Scripted([{'content': '好的', 'tool_calls': []}])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    assert _turn(env, '你能做什么？').status_code == 200
    names = {t['function']['name'] for t in chat.calls[0]['tools']}
    assert 'suizhou__workorder_update_status' not in names


def test_confirm_executes_once_and_reads_back(env, monkeypatch):
    body = _create_write_card(env, monkeypatch)
    conf = body['confirmation']
    assert env['mock']['state']['orders'][888091]['workStatus'] == 3
    assert all(c[0] != 'workorder_update_status'
               for c in env['mock']['state']['calls'])

    r = env['client'].post('/api/office/assistant/confirm',
                           json={'confirm_id': conf['id']})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['ok'] is True and out['status'] == 'done'
    assert out['confirmation_status'] == 'confirmed'
    assert out['readback_ok'] is True
    assert '已读回确认' in out['answer'] and '回读：' in out['answer']
    assert env['mock']['state']['orders'][888091]['workStatus'] == 6
    calls = env['mock']['state']['calls']
    assert [c[0] for c in calls] == ['workorder_update_status', 'workorder_get']
    assert calls[0][1] == {'id': 888091, 'workStatus': 6}
    assert out['confirmation']['status'] == 'confirmed'
    assert out['confirmation']['confirmed_at']
    # 结果写回同一会话；确认不产生用户消息
    cid = body['conversation_id']
    h = env['client'].get('/api/office/assistant/conversations/%d/messages' % cid).json()
    assert h['total'] == 3
    assert h['items'][-1]['role'] == 'assistant'
    assert h['items'][-1]['content'] == out['answer']
    assert h['items'][-1]['tool_calls'][0]['confirmed'] is True
    assert h['items'][-1]['tool_calls'][0]['status'] == 'done'
    # 重复确认拒绝，且不再调用 MCP
    r2 = env['client'].post('/api/office/assistant/confirm',
                            json={'confirm_id': conf['id']})
    assert r2.status_code == 409
    assert r2.json()['detail']['code'] == 'ASSISTANT_CONFIRM_USED'
    assert [c[0] for c in env['mock']['state']['calls']] == \
        ['workorder_update_status', 'workorder_get']


def _fake_confirm_invoke(*, status, readback_ok, readback):
    async def fake(actor, code, tool, args, *, confirm_id='', confirm=False):
        if not confirm_id:
            return {'status': 'confirmation_required', 'confirmation_required': True,
                    'confirm_id': 'fake-mcp-confirm', 'service_code': code, 'tool': tool}
        return {'status': status, 'service_code': code, 'tool': tool, 'read_only': False,
                'confirmation_required': False, 'confirm_id': confirm_id,
                'mcp_call_id': 999, 'result': {'is_error': False,
                                               'structured': {'readbackOk': readback_ok}},
                'readback': readback, 'readback_ok': readback_ok, 'error': ''}
    return fake


def test_confirm_readback_mismatch_reply(env, monkeypatch):
    body = _create_write_card(env, monkeypatch)
    conf = body['confirmation']
    monkeypatch.setattr(assistant_agent.mcp_service, 'invoke', _fake_confirm_invoke(
        status='readback_mismatch', readback_ok=False,
        readback={'structured': {'readbackOk': False}}))
    r = env['client'].post('/api/office/assistant/confirm', json={'confirm_id': conf['id']})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['ok'] is False and out['status'] == 'readback_mismatch'
    assert out['readback_ok'] is False
    assert '读回不一致' in out['answer'] and '不要重复提交' in out['answer']
    assert '已读回确认' not in out['answer']
    assert out['confirmation']['status'] == 'confirmed'
    h = env['client'].get('/api/office/assistant/conversations/%d/messages'
                          % body['conversation_id']).json()
    assert h['items'][-1]['status'] == 'failed'


def test_confirm_without_readback_does_not_claim_readback(env, monkeypatch):
    body = _create_write_card(env, monkeypatch)
    conf = body['confirmation']
    monkeypatch.setattr(assistant_agent.mcp_service, 'invoke', _fake_confirm_invoke(
        status='done', readback_ok=None, readback=None))
    r = env['client'].post('/api/office/assistant/confirm', json={'confirm_id': conf['id']})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['ok'] is True and out['status'] == 'done'
    assert out['readback_ok'] is None
    assert '已读回确认' not in out['answer']
    assert '未提供回读结果' in out['answer'] and '不能确认已回读' in out['answer']


def test_cancel_confirmation_does_not_execute(env, monkeypatch):
    body = _create_write_card(env, monkeypatch)
    conf = body['confirmation']
    r = env['client'].post('/api/office/assistant/cancel', json={'confirm_id': conf['id']})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['ok'] is True and out['status'] == 'cancelled'
    assert out['confirmation_status'] == 'cancelled'
    assert '已取消' in out['answer'] and '未执行任何修改' in out['answer']
    assert out['confirmation']['status'] == 'cancelled'
    assert env['mock']['state']['orders'][888091]['workStatus'] == 3
    assert env['mock']['state']['calls'] == []
    h = env['client'].get('/api/office/assistant/conversations/%d/messages'
                          % body['conversation_id']).json()
    assert h['total'] == 3 and '已取消' in h['items'][-1]['content']
    # 取消后不能再确认，重复取消也拒绝
    r2 = env['client'].post('/api/office/assistant/confirm', json={'confirm_id': conf['id']})
    assert r2.status_code == 409
    assert r2.json()['detail']['code'] == 'ASSISTANT_CONFIRM_CANCELLED'
    r3 = env['client'].post('/api/office/assistant/cancel', json={'confirm_id': conf['id']})
    assert r3.status_code == 409
    assert env['mock']['state']['calls'] == []


def test_expired_confirmation_is_rejected(env, monkeypatch):
    body = _create_write_card(env, monkeypatch)
    conf = body['confirmation']
    with chat_engine.begin() as conn:
        conn.execute(text(
            "UPDATE office.assistant_confirmation SET expires_at = now() - interval '1 minute' "
            "WHERE confirm_id = :c"), {'c': conf['id']})
    r = env['client'].post('/api/office/assistant/confirm', json={'confirm_id': conf['id']})
    assert r.status_code == 410
    assert r.json()['detail']['code'] == 'ASSISTANT_CONFIRM_EXPIRED'
    with chat_engine.connect() as conn:
        st = conn.execute(text(
            'SELECT status FROM office.assistant_confirmation WHERE confirm_id = :c'),
            {'c': conf['id']}).scalar()
    assert st == 'expired'
    r2 = env['client'].post('/api/office/assistant/cancel', json={'confirm_id': conf['id']})
    assert r2.status_code == 410
    assert env['mock']['state']['calls'] == []
    assert env['mock']['state']['orders'][888091]['workStatus'] == 3


def test_other_actor_cannot_confirm_or_cancel(env, monkeypatch):
    body = _create_write_card(env, monkeypatch)
    conf = body['confirmation']
    env['holder']['actor'] = OTHER
    r = env['client'].post('/api/office/assistant/confirm', json={'confirm_id': conf['id']})
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'ASSISTANT_CONFIRM_FORBIDDEN'
    r2 = env['client'].post('/api/office/assistant/cancel', json={'confirm_id': conf['id']})
    assert r2.status_code == 403
    assert env['mock']['state']['calls'] == []
    # 仍是待确认；本人切回后可以确认
    env['holder']['actor'] = ADMIN
    r3 = env['client'].post('/api/office/assistant/confirm', json={'confirm_id': conf['id']})
    assert r3.status_code == 200, r3.text
    assert r3.json()['ok'] is True
    assert env['mock']['state']['orders'][888091]['workStatus'] == 6


def test_unknown_confirmation_id_is_404(env):
    r = env['client'].post('/api/office/assistant/confirm', json={'confirm_id': 'not-a-card'})
    assert r.status_code == 404
    assert r.json()['detail']['code'] == 'ASSISTANT_CONFIRM_NOT_FOUND'
    r2 = env['client'].post('/api/office/assistant/cancel', json={'confirm_id': 'not-a-card'})
    assert r2.status_code == 404


def test_confirm_missing_suizhou_token_fails_without_retry(env, monkeypatch):
    body = _create_write_card(env, monkeypatch)
    conf = body['confirmation']
    from app.chat import suizhou_token

    suizhou_token.invalidate('asst_admin')
    r = env['client'].post('/api/office/assistant/confirm', json={'confirm_id': conf['id']})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['ok'] is False and out['status'] == 'failed'
    assert '需要随州登录' in out['answer'] and '未自动重试' in out['answer']
    assert out['confirmation']['status'] == 'confirmed'
    assert env['mock']['state']['calls'] == []
    assert env['mock']['state']['orders'][888091]['workStatus'] == 3
    # 失败也不自动重试；确认单已消费
    r2 = env['client'].post('/api/office/assistant/confirm', json={'confirm_id': conf['id']})
    assert r2.status_code == 409
    assert r2.json()['detail']['code'] == 'ASSISTANT_CONFIRM_USED'


def test_confirm_timeout_is_unknown_and_not_retried(env, monkeypatch):
    body = _create_write_card(env, monkeypatch)
    conf = body['confirmation']

    async def _timeout(*args, **kwargs):
        raise McpHostError(504, 'MCP_TIMEOUT', '工具调用超时')

    monkeypatch.setattr(assistant_agent.mcp_service, 'invoke', _timeout)
    r = env['client'].post('/api/office/assistant/confirm', json={'confirm_id': conf['id']})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['ok'] is False and out['status'] == 'unknown'
    assert '结果未知' in out['answer'] and '未自动重试' in out['answer']
    assert out['confirmation']['status'] == 'confirmed'
    assert env['mock']['state']['calls'] == []
    r2 = env['client'].post('/api/office/assistant/confirm', json={'confirm_id': conf['id']})
    assert r2.status_code == 409
    assert r2.json()['detail']['code'] == 'ASSISTANT_CONFIRM_USED'


# ── BE-06：用户自由文本参数必须来自用户原话；没出卡不得称已生成 ──────────────
def _audit_call(args):
    return {'id': 'call_audit', 'name': 'suizhou__workorder_audit',
            'arguments': json.dumps(args, ensure_ascii=False)}


def _audit_args(decision='approve', opinion='同意'):
    return {'workOrderId': 332, 'taskId': 1595, 'decision': decision, 'opinion': opinion}


def test_write_free_text_not_in_user_message_blocks_confirmation(env, monkeypatch):
    chat = Scripted([
        {'content': '', 'tool_calls': [_audit_call(_audit_args())]},
        {'content': '缺少审批意见，请补充。', 'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '把工单 332 审批通过')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['confirmation'] is None and body['confirmations'] == []
    ev = body['tool_calls'][0]
    assert ev['tool'] == 'suizhou__workorder_audit' and ev['status'] == 'failed'
    assert '缺少必要参数' in ev['error']
    assert '需由你在消息中明确给出' in ev['error']
    assert '审批意见' in ev['error']
    assert env['mock']['state']['calls'] == []
    with chat_engine.connect() as conn:
        n = conn.execute(text(
            "SELECT count(*) FROM office.assistant_confirmation "
            "WHERE actor_login LIKE 'asst_%'")).scalar()
    assert n == 0


def test_write_free_text_in_user_message_allows_confirmation(env, monkeypatch):
    chat = Scripted([
        {'content': '', 'tool_calls': [_audit_call(_audit_args())]},
        {'content': '已生成待确认卡，需要你确认，尚未执行。', 'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '把工单 332 审批通过，意见：同意')
    assert r.status_code == 200, r.text
    body = r.json()
    conf = body['confirmation']
    assert conf and conf['title'] == '审批工单'
    values = {f['label']: f['value'] for f in conf['fields']}
    assert values['工单 id（正整数）'] == 332
    assert values['当前审批任务编号（正整数；先用「我的待审批」查到该工单的待办任务）'] == 1595
    assert values['审批决定'] == '通过'
    assert values['审批意见（必填）；驳回写原因，通过也请填写，如“同意”。'] == '同意'
    fields_text = json.dumps(conf['fields'], ensure_ascii=False).lower()
    assert 'approve' not in fields_text and 'reject' not in fields_text
    assert 'my_approvals' not in fields_text and 'workorder_flow' not in fields_text
    assert env['mock']['state']['calls'] == []
    with chat_engine.connect() as conn:
        n = conn.execute(text(
            "SELECT count(*) FROM office.assistant_confirmation "
            "WHERE actor_login LIKE 'asst_%'")).scalar()
    assert n == 1


def test_write_reject_reason_not_in_user_message_blocks_confirmation(env, monkeypatch):
    chat = Scripted([
        {'content': '', 'tool_calls': [_audit_call(
            _audit_args(decision='reject', opinion='资料不全'))]},
        {'content': '需要补充驳回原因。', 'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '把工单 332 驳回')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['confirmation'] is None and body['confirmations'] == []
    ev = body['tool_calls'][0]
    assert ev['status'] == 'failed'
    assert '缺少必要参数' in ev['error'] and '需由你在消息中明确给出' in ev['error']
    assert env['mock']['state']['calls'] == []
    with chat_engine.connect() as conn:
        n = conn.execute(text(
            "SELECT count(*) FROM office.assistant_confirmation "
            "WHERE actor_login LIKE 'asst_%'")).scalar()
    assert n == 0


def test_false_generated_card_claim_is_corrected(env, monkeypatch):
    chat = Scripted([
        {'content': '', 'tool_calls': [_audit_call(_audit_args())]},
        {'content': '已生成待确认卡，请核对后点击确认。', 'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '把工单 332 审批通过')
    assert r.status_code == 200, r.text
    body = r.json()
    ans = body['answer']
    assert '已生成待确认卡' not in ans
    assert '尚未生成待确认卡' in ans
    assert '本次没有生成确认卡，也没有执行任何修改；请补充所需信息后再试。' in ans
    assert body['confirmation'] is None and body['confirmations'] == []
    with chat_engine.connect() as conn:
        n = conn.execute(text(
            "SELECT count(*) FROM office.assistant_confirmation "
            "WHERE actor_login LIKE 'asst_%'")).scalar()
    assert n == 0


def test_real_confirmation_keeps_generated_card_wording(env, monkeypatch):
    content = '已生成待确认卡，需要你确认，尚未执行。请核对。'
    chat = Scripted([
        {'content': '', 'tool_calls': [_audit_call(_audit_args())]},
        {'content': content, 'tool_calls': []},
    ])
    monkeypatch.setattr(assistant_agent, '_chat', chat)
    r = _turn(env, '把工单 332 审批通过，意见：同意')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['confirmation'] is not None
    assert body['answer'] == content
    assert '尚未生成待确认卡' not in body['answer']
