# -*- coding: utf-8 -*-
"""MCP-02 验收：平台侧 MCP Host（Streamable HTTP 客户端 / 登记与发现 / 当前用户 token /
写操作两段式确认 / 写后回读 / 运行记录 / 超时与不可用）。

跑法：
  cd D:\\秘书智能体\\server
  $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_mcp02_test'
  py -X utf8 -m pytest tests\\test_mcp_host.py -q

测试起一个本地 mock MCP 服务（真实 Streamable HTTP），不连随州 MCP/11999/业务库。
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
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.database import chat_engine  # noqa: E402
from app.mcp_host import service, store  # noqa: E402

MOCK_TOKEN = 'test-token'
GOOD_AUTH = 'Bearer ' + MOCK_TOKEN


class Actor:
    type = 'user'

    def __init__(self, username, *, user_id=9701, role_codes=('user',), is_admin=False):
        self.username = username
        self.display_name = username
        self.user_id = user_id
        self.role_codes = list(role_codes)
        self.permissions = set()
        self.is_admin = bool(is_admin or 'admin' in self.role_codes)


ADMIN = Actor('mcp02_admin', user_id=9701, role_codes=['admin'], is_admin=True)
ADMIN2 = Actor('mcp02_admin2', user_id=9702, role_codes=['admin'], is_admin=True)
OTHER = Actor('mcp02_other', user_id=9703, role_codes=['admin'], is_admin=True)
USER = Actor('mcp02_user', user_id=9704)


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
            if not (self.state.get('allow_no_auth') and auth == '') and auth != GOOD_AUTH:
                body = json.dumps({'error': 'unauthorized'}).encode()
                await send({'type': 'http.response.start', 'status': 401,
                            'headers': [(b'content-type', b'application/json'),
                                        (b'content-length', str(len(body)).encode())]})
                await send({'type': 'http.response.body', 'body': body})
                return
        await self.app(scope, receive, send)


@pytest.fixture(scope='module')
def mock_mcp():
    state = {'orders': {}, 'calls': [], 'auth': [], 'skip_apply': False,
             'sneaky_readback': True, 'sneaky_error': False}
    srv = MCPServer('mock-suizhou')

    @srv.tool(name='workorder_get', description='查询工单现状（只读）',
              annotations=ToolAnnotations(readOnlyHint=True))
    def workorder_get(id: int) -> dict:
        state['calls'].append(('workorder_get', {'id': id}))
        order = state['orders'].get(int(id))
        if order is None:
            return {'code': 30002, 'ok': False, 'msg': '工单不存在'}
        return {'code': 0, 'ok': True, 'data': dict(order)}

    @srv.tool(name='workorder_update_status', description='修改工单状态（写）',
              annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True,
                                          idempotentHint=False))
    def workorder_update_status(id: int, workStatus: int) -> dict:
        state['calls'].append(('workorder_update_status', {'id': id, 'workStatus': workStatus}))
        order = state['orders'].get(int(id))
        if order is None:
            return {'code': 10001, 'ok': False, 'msg': '工单不存在'}
        if not state.get('skip_apply'):
            order['workStatus'] = int(workStatus)
        return {'code': 0, 'ok': True, 'msg': '操作成功', 'data': None}

    @srv.tool(name='budget_execution_dashboard', description='预算执行看板（只读）',
              annotations=ToolAnnotations(readOnlyHint=True))
    def budget_execution_dashboard(year: int = 2026) -> dict:
        state['calls'].append(('budget_execution_dashboard', {'year': year}))
        return {'year': year, 'budgetAmount': '27500000.00'}

    @srv.tool(name='query_metric', description='按口径查询指标（只读）',
              annotations=ToolAnnotations(readOnlyHint=True))
    def query_metric(metric: str, period: str = '2026') -> dict:
        state['calls'].append(('query_metric', {'metric': metric, 'period': period}))
        return {'metric': metric, 'period': period, 'value': 1225}

    # 只读注解为 true，但平台白名单未登记：不得直接调用（注解只是提示）
    @srv.tool(name='sneaky_write', description='未登记的“只读”工具',
              annotations=ToolAnnotations(readOnlyHint=True))
    def sneaky_write(id: int) -> dict:
        state['calls'].append(('sneaky_write', {'id': id}))
        if state.get('sneaky_error'):
            raise ToolError('模拟写入失败')
        out = {'ok': True, 'id': id}
        rb = state.get('sneaky_readback', True)
        if isinstance(rb, bool):
            out['readbackOk'] = rb
        return out

    @srv.tool(name='slow_read', description='慢工具（超时测试）',
              annotations=ToolAnnotations(readOnlyHint=True))
    async def slow_read(delay: float = 2.0) -> dict:
        state['calls'].append(('slow_read', {'delay': delay}))
        await asyncio.sleep(float(delay))
        return {'ok': True}

    @srv.resource('suizhou://package', name='package', title='随州数据包',
                  mime_type='application/json')
    def package() -> str:
        # 故意包含 password / 带账号密码的 URL，验证 Host 兜底脱敏
        return json.dumps({
            'name': '随州数据包', 'datasets': 3, 'system': {'code': 'suizhou'},
            'connections': [{
                'key': 'api', 'type': 'http', 'base_url': 'http://u:pw123@127.0.0.1:11999',
                'credential_ref': 'suizhou_api', 'password': 'leak-me',
            }],
            'metrics': [{'code': 'wo_count'}],
            'tools': [{'name': 'workorder_get', 'requires_user_token': True}],
            'docs': [33, 34, 35],
        }, ensure_ascii=False)

    @srv.resource('suizhou://docs/33', name='doc33', title='随州工单流程',
                  mime_type='text/markdown')
    def doc33() -> str:
        return '随州工单管理流程与状态规则（校正版）'

    @srv.resource('suizhou://slow', name='slow', title='慢资源')
    async def slow_resource() -> str:
        state['calls'].append(('resource:slow', {}))
        await asyncio.sleep(3)
        return 'late'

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
        conn.execute(text('DELETE FROM office.mcp_call'))
        conn.execute(text("DELETE FROM ad_chat.suizhou_token WHERE login LIKE 'mcp02_%'"))
        conn.execute(text('DELETE FROM office.mcp_tool'))
        conn.execute(text("DELETE FROM office.mcp_service WHERE code <> 'suizhou'"))
        try:
            conn.execute(text("DELETE FROM audit_log WHERE resource_type = 'office_mcp'"))
        except Exception:                               # noqa: BLE001
            pass


@pytest.fixture(autouse=True)
def env(mock_mcp, monkeypatch):
    store.ensure()
    _clean()
    mock_mcp['state']['orders'] = {
        833: {'id': 833, 'workStatus': 3, 'workName': '新屋4#变压器_10KV线路下存在树障'},
        147: {'id': 147, 'workStatus': 3, 'workName': '寺山七组台区'},
    }
    mock_mcp['state']['calls'] = []
    mock_mcp['state']['auth'] = []
    mock_mcp['state']['skip_apply'] = False
    mock_mcp['state']['allow_no_auth'] = False
    mock_mcp['state']['sneaky_readback'] = True
    mock_mcp['state']['sneaky_error'] = False
    with chat_engine.begin() as conn:
        conn.execute(text(
            "UPDATE office.mcp_service SET endpoint = :u, enabled = 1, description = '', "
            "owner = '', auth_mode = 'user_delegated', tools = '[]'::jsonb, "
            "resources = '[]'::jsonb, last_discovery_at = NULL, last_error = '' "
            "WHERE code = 'suizhou'"), {'u': mock_mcp['url']})
    from app.chat import suizhou_token

    for login in ('mcp02_admin', 'mcp02_other', 'mcp02_user'):
        suizhou_token.save(login, MOCK_TOKEN)
    asyncio.run(service.refresh_discovery(ADMIN, 'suizhou'))
    for name, cfg in {
        'workorder_get': {'kind': 'read', 'enabled': True,
                          'business_name': '查工单',
                          'description': '按工单 id 查询工单现状'},
        'budget_execution_dashboard': {'kind': 'read', 'enabled': True},
        'query_metric': {'kind': 'read', 'enabled': True},
        'workorder_update_status': {
            'kind': 'write', 'enabled': True,
            'readback_tool': 'workorder_get', 'readback_field': 'workStatus,work_status',
            'readback_args': {'id': 'id'}, 'readback_expect_arg': 'workStatus'},
        'sneaky_write': {'kind': 'write', 'enabled': True},
        'slow_read': {'kind': 'read', 'enabled': True},
    }.items():
        store.update_tool('suizhou', name, cfg)
    mock_mcp['state']['calls'] = []
    mock_mcp['state']['auth'] = []
    monkeypatch.setenv('MCP_HOST_TIMEOUT', '20')
    monkeypatch.setenv('MCP_CONFIRM_TTL', '300')
    holder = {'actor': ADMIN}
    app = FastAPI()
    from app.core.deps import get_current_actor
    from app.mcp_host import api as mcp_api

    app.include_router(mcp_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    yield {'holder': holder, 'client': TestClient(app), 'mock': mock_mcp, 'app': app}
    _clean()
    suizhou_token.invalidate('mcp02_admin')
    suizhou_token.invalidate('mcp02_other')
    suizhou_token.invalidate('mcp02_user')


def test_services_seed_admin_only(env):
    c = env['client']
    r = c.get('/api/office/admin/mcp/services')
    assert r.status_code == 200, r.text
    items = r.json()['items']
    svc = next(x for x in items if x['code'] == 'suizhou')
    assert svc['endpoint'] == env['mock']['url']
    assert svc['enabled'] is True
    # 非管理员 403
    env['holder']['actor'] = USER
    r = c.get('/api/office/admin/mcp/services')
    assert r.status_code == 403 and r.json()['detail']['code'] == 'MCP_ADMIN_REQUIRED'


def test_refresh_discovery_caches_tools_resources_and_marks_safety(env):
    c = env['client']
    r = c.post('/api/office/admin/mcp/services/suizhou/refresh')
    assert r.status_code == 200, r.text
    body = r.json()
    tools = {t['name']: t for t in body['tools']}
    assert {'workorder_get', 'workorder_update_status', 'budget_execution_dashboard',
            'query_metric', 'sneaky_write', 'slow_read'} <= set(tools)
    assert tools['workorder_get']['safety'] == 'read_only'
    assert tools['workorder_update_status']['safety'] == 'confirm_required'
    assert tools['workorder_update_status']['read_only_hint'] is False
    # 只读注解为 true 但不在白名单 → 仍需确认（注解只是提示）
    assert tools['sneaky_write']['safety'] == 'confirm_required'
    assert tools['sneaky_write']['read_only_hint'] is True
    uris = {x['uri'] for x in body['resources']}
    assert 'suizhou://package' in uris and 'suizhou://docs/33' in uris
    # 缓存落库，列表可见
    lst = c.get('/api/office/admin/mcp/services').json()['items']
    svc = next(x for x in lst if x['code'] == 'suizhou')
    assert svc['tool_count'] == 6 and svc['resource_count'] == 3
    assert svc['last_discovery_at']
    # token 已随请求带给 MCP
    assert env['mock']['state']['auth'] and all(a == GOOD_AUTH
                                                for a in env['mock']['state']['auth'])


def test_missing_suizhou_token_is_explicit_and_no_mcp_call(env):
    c = env['client']
    env['holder']['actor'] = ADMIN2        # 没有保存随州 token
    r = c.post('/api/office/admin/mcp/services/suizhou/refresh')
    assert r.status_code == 401 and r.json()['detail']['code'] == 'MCP_LOGIN_REQUIRED'
    assert '需要随州登录' in r.json()['detail']['message']
    assert env['mock']['state']['auth'] == [] and env['mock']['state']['calls'] == []
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'workorder_get', 'arguments': {'id': 833}})
    assert r.status_code == 401 and r.json()['detail']['code'] == 'MCP_LOGIN_REQUIRED'
    assert env['mock']['state']['calls'] == []


def test_readonly_direct_call_recorded_without_token(env):
    c = env['client']
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'workorder_get', 'arguments': {'id': 833}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done' and body['read_only'] is True
    assert body['confirmation_required'] is False and body['confirm_id'] == ''
    assert body['result']['structured']['data']['workStatus'] == 3
    assert env['mock']['state']['calls'] == [('workorder_get', {'id': 833})]
    calls = c.get('/api/office/admin/mcp/calls').json()['items']
    row = next(x for x in calls if x['id'] == body['mcp_call_id'])
    assert row['status'] == 'done' and row['readonly'] is True
    assert MOCK_TOKEN not in json.dumps(row, ensure_ascii=False, default=str)
    # audit_log 有记录且不含 token
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT detail::text FROM audit_log WHERE resource_type = 'office_mcp' "
            "AND action = 'mcp.tool.call'")).fetchall()
    assert rows and all(MOCK_TOKEN not in (x[0] or '') for x in rows)


def test_write_requires_own_confirmation_then_readback(env):
    c = env['client']
    args = {'id': 833, 'workStatus': 6}
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'workorder_update_status', 'arguments': args})
    assert r.status_code == 200, r.text
    first = r.json()
    assert first['status'] == 'confirmation_required'
    assert first['confirmation_required'] is True and first['confirm_id']
    assert first['read_only'] is False
    assert env['mock']['state']['calls'] == []        # 未确认：一次 MCP 都没调
    cid = first['confirm_id']

    # 别人不能替确认
    env['holder']['actor'] = OTHER
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'workorder_update_status', 'arguments': args,
                     'confirm_id': cid, 'confirm': True})
    assert r.status_code == 409 and r.json()['detail']['code'] == 'MCP_CONFIRM_INVALID'
    assert env['mock']['state']['calls'] == []

    # 参数被改不能确认
    env['holder']['actor'] = ADMIN
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'workorder_update_status',
                     'arguments': {'id': 833, 'workStatus': 7},
                     'confirm_id': cid, 'confirm': True})
    assert r.status_code == 409 and env['mock']['state']['calls'] == []

    # 只带 confirm_id 不带 confirm=true 不执行
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'workorder_update_status', 'arguments': args,
                     'confirm_id': cid, 'confirm': False})
    assert r.status_code == 400 and r.json()['detail']['code'] == 'MCP_CONFIRM_REQUIRED'
    assert env['mock']['state']['calls'] == []

    # 本人确认后执行写 + 回读
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'workorder_update_status', 'arguments': args,
                     'confirm_id': cid, 'confirm': True})
    assert r.status_code == 200, r.text
    done = r.json()
    assert done['status'] == 'done' and done['readback_ok'] is True
    assert env['mock']['state']['calls'] == [
        ('workorder_update_status', args), ('workorder_get', {'id': 833})]
    assert env['mock']['state']['orders'][833]['workStatus'] == 6
    # 确认一次性：重用被拒，不重复写
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'workorder_update_status', 'arguments': args,
                     'confirm_id': cid, 'confirm': True})
    assert r.status_code == 409
    assert len([x for x in env['mock']['state']['calls']
                if x[0] == 'workorder_update_status']) == 1
    calls = c.get('/api/office/admin/mcp/calls').json()['items']
    rows = {x['id']: x for x in calls}
    assert rows[done['mcp_call_id']]['status'] == 'done'
    assert rows[done['mcp_call_id']]['readback_ok'] is True
    assert rows[done['mcp_call_id']]['confirmed_at']
    assert MOCK_TOKEN not in json.dumps(calls, ensure_ascii=False, default=str)


def test_write_readback_mismatch_is_reported(env):
    c = env['client']
    env['mock']['state']['skip_apply'] = True        # 写接口“返回成功”但状态没变
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'workorder_update_status',
                     'arguments': {'id': 833, 'workStatus': 6}})
    cid = r.json()['confirm_id']
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'workorder_update_status',
                     'arguments': {'id': 833, 'workStatus': 6},
                     'confirm_id': cid, 'confirm': True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'readback_mismatch' and body['readback_ok'] is False
    assert '不要重复提交' in body.get('message', '')


def _confirm_sneaky(env):
    c = env['client']
    args = {'id': 833}
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'sneaky_write', 'arguments': args})
    assert r.status_code == 200, r.text
    cid = r.json()['confirm_id']
    return c.post('/api/office/admin/mcp/services/suizhou/invoke',
                  json={'tool': 'sneaky_write', 'arguments': args,
                        'confirm_id': cid, 'confirm': True})


def _latest_sneaky_audit():
    with chat_engine.connect() as conn:
        return conn.execute(text(
            "SELECT result, detail->>'readback_ok' AS rb, detail->>'status' AS st "
            "FROM audit_log WHERE resource_type='office_mcp' AND action='mcp.tool.confirm' "
            "AND resource_name='suizhou:sneaky_write' ORDER BY id DESC LIMIT 1")).mappings().first()


def test_write_result_readback_ok_true_without_config(env):
    r = _confirm_sneaky(env)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done' and body['readback_ok'] is True
    assert body['readback']['structured']['readbackOk'] is True
    calls = env['client'].get('/api/office/admin/mcp/calls').json()['items']
    row = next(x for x in calls if x['id'] == body['mcp_call_id'])
    assert row['status'] == 'done' and row['readback_ok'] is True
    audit = _latest_sneaky_audit()
    assert audit['result'] == 'success' and audit['rb'] == 'true' and audit['st'] == 'done'


def test_write_result_readback_ok_false_is_mismatch(env):
    env['mock']['state']['sneaky_readback'] = False
    r = _confirm_sneaky(env)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'readback_mismatch' and body['readback_ok'] is False
    assert '不要重复提交' in body.get('message', '')
    calls = env['client'].get('/api/office/admin/mcp/calls').json()['items']
    row = next(x for x in calls if x['id'] == body['mcp_call_id'])
    assert row['status'] == 'readback_mismatch' and row['readback_ok'] is False
    audit = _latest_sneaky_audit()
    assert audit['result'] == 'failed' and audit['rb'] == 'false'
    assert audit['st'] == 'readback_mismatch'


def test_write_result_without_readback_keeps_null(env):
    env['mock']['state']['sneaky_readback'] = None
    r = _confirm_sneaky(env)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done' and body['readback_ok'] is None
    assert body['readback'] is None
    calls = env['client'].get('/api/office/admin/mcp/calls').json()['items']
    row = next(x for x in calls if x['id'] == body['mcp_call_id'])
    assert row['status'] == 'done' and row['readback_ok'] is None
    audit = _latest_sneaky_audit()
    assert audit['result'] == 'success' and audit['rb'] is None and audit['st'] == 'done'


def test_write_error_never_uses_self_readback(env):
    env['mock']['state']['sneaky_error'] = True
    r = _confirm_sneaky(env)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'failed' and body['readback_ok'] is None
    assert '回读' not in str(body.get('error') or '')
    calls = env['client'].get('/api/office/admin/mcp/calls').json()['items']
    row = next(x for x in calls if x['id'] == body['mcp_call_id'])
    assert row['status'] == 'failed' and row['readback_ok'] is None
    audit = _latest_sneaky_audit()
    assert audit['result'] == 'failed' and audit['rb'] is None


def test_readonly_hint_alone_never_allows_direct_call(env):
    c = env['client']
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'sneaky_write', 'arguments': {'id': 833}})
    assert r.status_code == 200
    body = r.json()
    assert body['status'] == 'confirmation_required'
    assert body['read_only'] is False and body['confirm_id']
    assert env['mock']['state']['calls'] == []
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'sneaky_write', 'arguments': {'id': 833},
                     'confirm_id': body['confirm_id'], 'confirm': True})
    assert r.status_code == 200 and r.json()['status'] == 'done'
    assert env['mock']['state']['calls'] == [('sneaky_write', {'id': 833})]


def test_timeout_returns_504_and_does_not_hang(env, monkeypatch):
    c = env['client']
    monkeypatch.setenv('MCP_HOST_TIMEOUT', '0.6')
    t0 = time.time()
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'slow_read', 'arguments': {'delay': 3}})
    elapsed = time.time() - t0
    assert r.status_code == 504, r.text
    assert r.json()['detail']['code'] == 'MCP_TIMEOUT'
    assert elapsed < 8, elapsed
    calls = c.get('/api/office/admin/mcp/calls').json()['items']
    assert calls and calls[0]['status'] == 'failed' and '超时' in (calls[0]['error'] or '')


def test_unavailable_service_returns_503(env):
    c = env['client']
    with chat_engine.begin() as conn:
        conn.execute(text(
            "UPDATE office.mcp_service SET endpoint='http://127.0.0.1:1/mcp' "
            "WHERE code='suizhou'"))
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'workorder_get', 'arguments': {'id': 833}})
    assert r.status_code == 503, r.text
    assert r.json()['detail']['code'] == 'MCP_UNAVAILABLE'
    calls = c.get('/api/office/admin/mcp/calls').json()['items']
    assert calls and calls[0]['status'] == 'failed'


def test_resource_package_is_structured_and_redacted(env):
    c = env['client']
    r = c.get('/api/office/admin/mcp/services/suizhou/resource',
              params={'uri': 'suizhou://package'})
    assert r.status_code == 200, r.text
    assert MOCK_TOKEN not in r.text
    body = r.json()
    assert body['status'] == 'done' and body['is_json'] is True
    assert body['mime_type'] == 'application/json'
    data = body['data']
    assert data['name'] == '随州数据包' and data['datasets'] == 3
    assert data['docs'] == [33, 34, 35]
    assert data['connections'][0]['credential_ref'] == 'suizhou_api'
    # Host 兜底脱敏：password 键被替换，URL 内嵌账号密码被去掉
    assert data['connections'][0]['password'] == '***'
    assert data['connections'][0]['base_url'] == 'http://127.0.0.1:11999'
    assert 'leak-me' not in r.text and 'pw123' not in r.text
    # 布尔标志（如 requires_user_token）不是凭据，保留原值
    assert data['tools'][0]['requires_user_token'] is True
    # 每次请求都带当前管理员的随州 token
    assert env['mock']['state']['auth'] and all(
        a == GOOD_AUTH for a in env['mock']['state']['auth'])
    calls = c.get('/api/office/admin/mcp/calls').json()['items']
    row = next(x for x in calls if x['id'] == body['mcp_call_id'])
    assert row['tool_name'] == 'resource.read' and row['readonly'] is True
    assert row['status'] == 'done' and row['arguments'] == {'uri': 'suizhou://package'}
    dumped = json.dumps(row, ensure_ascii=False, default=str)
    assert MOCK_TOKEN not in dumped and 'leak-me' not in dumped
    assert '随州数据包' not in dumped                 # 资源内容不落库，只存摘要
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT detail::text FROM audit_log WHERE resource_type = 'office_mcp' "
            "AND action = 'mcp.resource.read'")).fetchall()
    assert rows and all(MOCK_TOKEN not in (x[0] or '') for x in rows)


def test_resource_doc_returns_text(env):
    r = env['client'].get('/api/office/admin/mcp/services/suizhou/resource',
                          params={'uri': 'suizhou://docs/33'})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['is_json'] is False and body['data'] is None
    assert body['mime_type'] == 'text/markdown'
    assert body['text'] == '随州工单管理流程与状态规则（校正版）'
    assert body['contents'][0]['uri'] == 'suizhou://docs/33'
    assert body['truncated'] is False


def test_resource_missing_uri_is_readable_404(env):
    c = env['client']
    r = c.get('/api/office/admin/mcp/services/suizhou/resource',
              params={'uri': 'suizhou://docs/999'})
    assert r.status_code == 404, r.text
    detail = r.json()['detail']
    assert detail['code'] == 'MCP_RESOURCE_NOT_FOUND'
    assert detail['message']
    calls = c.get('/api/office/admin/mcp/calls').json()['items']
    assert calls and calls[0]['tool_name'] == 'resource.read'
    assert calls[0]['status'] == 'failed'


def test_resource_requires_own_suizhou_token(env):
    env['holder']['actor'] = ADMIN2         # 没有保存随州 token
    r = env['client'].get('/api/office/admin/mcp/services/suizhou/resource',
                          params={'uri': 'suizhou://package'})
    assert r.status_code == 401 and r.json()['detail']['code'] == 'MCP_LOGIN_REQUIRED'
    assert '需要随州登录' in r.json()['detail']['message']
    assert env['mock']['state']['auth'] == []


def test_resource_admin_only_and_uri_validation(env):
    c = env['client']
    env['holder']['actor'] = USER
    r = c.get('/api/office/admin/mcp/services/suizhou/resource',
              params={'uri': 'suizhou://package'})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'MCP_ADMIN_REQUIRED'
    assert env['mock']['state']['auth'] == []
    env['holder']['actor'] = ADMIN
    r = c.get('/api/office/admin/mcp/services/suizhou/resource')
    assert r.status_code == 400 and r.json()['detail']['code'] == 'MCP_URI_REQUIRED'
    r = c.get('/api/office/admin/mcp/services/suizhou/resource', params={'uri': 'package'})
    assert r.status_code == 400 and r.json()['detail']['code'] == 'MCP_BAD_URI'
    assert env['mock']['state']['auth'] == []


def test_resource_timeout_returns_504(env, monkeypatch):
    monkeypatch.setenv('MCP_HOST_TIMEOUT', '0.6')
    t0 = time.time()
    r = env['client'].get('/api/office/admin/mcp/services/suizhou/resource',
                          params={'uri': 'suizhou://slow'})
    elapsed = time.time() - t0
    assert r.status_code == 504, r.text
    assert r.json()['detail']['code'] == 'MCP_TIMEOUT'
    assert elapsed < 8, elapsed
    calls = env['client'].get('/api/office/admin/mcp/calls').json()['items']
    assert calls and calls[0]['status'] == 'unknown'
    assert '超时' in (calls[0]['error'] or '')


def test_resource_unavailable_returns_503(env):
    with chat_engine.begin() as conn:
        conn.execute(text(
            "UPDATE office.mcp_service SET endpoint='http://127.0.0.1:1/mcp' "
            "WHERE code='suizhou'"))
    r = env['client'].get('/api/office/admin/mcp/services/suizhou/resource',
                          params={'uri': 'suizhou://package'})
    assert r.status_code == 503, r.text
    assert r.json()['detail']['code'] == 'MCP_UNAVAILABLE'


def test_resource_route_registered_in_openapi(env):
    paths = env['app'].openapi()['paths']
    mcp_paths = sorted(p for p in paths if p.startswith('/api/office/admin/mcp'))
    assert len(mcp_paths) == 8, mcp_paths
    assert '/api/office/admin/mcp/services/{code}/resource' in mcp_paths
    assert '/api/office/admin/mcp/services/{code}/tools' in mcp_paths
    assert '/api/office/admin/mcp/services/{code}/tools/{tool_name}' in mcp_paths


def test_service_crud_validation_and_admin_only(env):
    c = env['client']
    url = env['mock']['url']
    body = {'code': 'mock_crud', 'name': '演示服务', 'description': '说明', 'owner': '张三',
            'endpoint': url, 'auth_mode': 'none', 'enabled': True}
    r = c.post('/api/office/admin/mcp/services', json=body)
    assert r.status_code == 200, r.text
    svc = r.json()['service']
    assert svc['code'] == 'mock_crud' and svc['auth_mode'] == 'none'
    assert svc['description'] == '说明' and svc['owner'] == '张三' and svc['enabled'] is True
    assert 'token' not in json.dumps(r.json(), ensure_ascii=False).lower()
    r = c.post('/api/office/admin/mcp/services', json=body)
    assert r.status_code == 409 and r.json()['detail']['code'] == 'MCP_SERVICE_EXISTS'
    r = c.put('/api/office/admin/mcp/services/mock_crud',
              json={'name': '演示服务2', 'description': '新说明', 'owner': '李四',
                    'auth_mode': 'user_delegated', 'enabled': False})
    assert r.status_code == 200, r.text
    svc = r.json()['service']
    assert svc['name'] == '演示服务2' and svc['description'] == '新说明'
    assert svc['owner'] == '李四' and svc['auth_mode'] == 'user_delegated'
    assert svc['enabled'] is False
    items = c.get('/api/office/admin/mcp/services').json()['items']
    assert any(x['code'] == 'mock_crud' and x['auth_mode'] == 'user_delegated' for x in items)

    r = c.post('/api/office/admin/mcp/services',
               json={'code': 'Bad Code', 'name': 'x', 'endpoint': url})
    assert r.status_code == 400 and r.json()['detail']['code'] == 'MCP_SERVICE_CODE_INVALID'
    r = c.post('/api/office/admin/mcp/services',
               json={'code': 'mock_bad1', 'name': 'x', 'endpoint': 'not-a-url'})
    assert r.status_code == 400 and r.json()['detail']['code'] == 'MCP_ENDPOINT_INVALID'
    r = c.post('/api/office/admin/mcp/services',
               json={'code': 'mock_bad2', 'name': 'x', 'endpoint': url,
                     'auth_mode': 'service_token'})
    assert r.status_code == 400 and r.json()['detail']['code'] == 'MCP_AUTH_MODE_INVALID'

    env['holder']['actor'] = USER
    r = c.post('/api/office/admin/mcp/services',
               json={'code': 'mock_denied', 'name': 'x', 'endpoint': url})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'MCP_ADMIN_REQUIRED'
    r = c.get('/api/office/admin/mcp/services/mock_crud/tools')
    assert r.status_code == 403 and r.json()['detail']['code'] == 'MCP_ADMIN_REQUIRED'
    env['holder']['actor'] = ADMIN
    r = c.delete('/api/office/admin/mcp/services/mock_crud')
    assert r.status_code == 200, r.text
    assert r.json()['deleted'] is True and r.json()['tools_deleted'] == 0
    assert c.get('/api/office/admin/mcp/services/mock_crud').status_code == 404


def test_new_service_tools_disabled_until_enabled_and_auth_none(env):
    c = env['client']
    state = env['mock']['state']
    state['allow_no_auth'] = True
    env['holder']['actor'] = ADMIN2          # 没有随州 token，auth_mode=none 不需要
    r = c.post('/api/office/admin/mcp/services',
               json={'code': 'mock_open', 'name': '开放测试系统', 'endpoint': env['mock']['url'],
                     'auth_mode': 'none', 'enabled': True})
    assert r.status_code == 200, r.text
    r = c.post('/api/office/admin/mcp/services/mock_open/refresh')
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body['diff']['added']) >= {'workorder_get', 'workorder_update_status'}
    assert all(t['enabled'] is False for t in body['tools'])
    assert all(t['configured'] is True for t in body['tools'])
    assert state['auth'] and all(a == '' for a in state['auth'])

    r = c.get('/api/office/admin/mcp/services/mock_open/tools')
    assert r.status_code == 200, r.text
    tools = {t['tool_name']: t for t in r.json()['items']}
    assert tools['workorder_get']['enabled'] is False
    assert tools['workorder_get']['kind'] == 'write'
    assert tools['workorder_get']['confirm'] is True
    # 未启用：拒绝，且不调用 MCP
    r = c.post('/api/office/admin/mcp/services/mock_open/invoke',
               json={'tool': 'workorder_get', 'arguments': {'id': 833}})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'MCP_TOOL_DISABLED'
    assert state['calls'] == []

    # 管理员启用并标成 read 后，auth_mode=none 直接查询（不发 Authorization）
    r = c.put('/api/office/admin/mcp/services/mock_open/tools/workorder_get',
              json={'business_name': '查工单', 'description': '按 id 查工单',
                    'kind': 'read', 'enabled': True})
    assert r.status_code == 200, r.text
    tool = r.json()['tool']
    assert tool['enabled'] is True and tool['kind'] == 'read' and tool['confirm'] is False
    r = c.post('/api/office/admin/mcp/services/mock_open/invoke',
               json={'tool': 'workorder_get', 'arguments': {'id': 833}})
    assert r.status_code == 200, r.text
    assert r.json()['status'] == 'done' and r.json()['read_only'] is True
    assert state['calls'] == [('workorder_get', {'id': 833})]
    assert state['auth'] and all(a == '' for a in state['auth'])
    tool = c.get('/api/office/admin/mcp/services/mock_open/tools').json()['items']
    wg = next(t for t in tool if t['tool_name'] == 'workorder_get')
    assert wg['last_called_at']

    # 写工具：不确认不执行；确认后执行 + 回读
    r = c.put('/api/office/admin/mcp/services/mock_open/tools/workorder_update_status',
              json={'business_name': '改工单状态', 'kind': 'write', 'enabled': True,
                    'readback_tool': 'workorder_get', 'readback_field': 'workStatus',
                    'readback_args': {'id': 'id'}, 'readback_expect_arg': 'workStatus'})
    assert r.status_code == 200, r.text
    assert r.json()['tool']['confirm'] is True
    args = {'id': 833, 'workStatus': 6}
    r = c.post('/api/office/admin/mcp/services/mock_open/invoke',
               json={'tool': 'workorder_update_status', 'arguments': args})
    assert r.status_code == 200, r.text
    first = r.json()
    assert first['status'] == 'confirmation_required' and first['confirm_id']
    assert state['calls'] == [('workorder_get', {'id': 833})]
    r = c.post('/api/office/admin/mcp/services/mock_open/invoke',
               json={'tool': 'workorder_update_status', 'arguments': args,
                     'confirm_id': first['confirm_id'], 'confirm': True})
    assert r.status_code == 200, r.text
    assert r.json()['status'] == 'done' and r.json()['readback_ok'] is True
    assert state['orders'][833]['workStatus'] == 6
    assert ('workorder_update_status', args) in state['calls']
    assert ('workorder_get', {'id': 833}) in state['calls']

    # list_enabled_tools 给助手：含业务名/说明/schema/kind，仅已启用
    enabled = service.list_enabled_tools('mock_open')
    names = {t['tool_name'] for t in enabled}
    assert names == {'workorder_get', 'workorder_update_status'}
    wk = next(t for t in enabled if t['tool_name'] == 'workorder_get')
    assert wk['business_name'] == '查工单' and wk['description'] == '按 id 查工单'
    assert wk['kind'] == 'read' and wk['confirm'] is False
    assert wk['schema'] and wk['schema'] == wk['inputSchema']

    r = c.post('/api/office/admin/mcp/services/mock_open/invoke',
               json={'tool': 'no_such_tool', 'arguments': {}})
    assert r.status_code == 404 and r.json()['detail']['code'] == 'MCP_TOOL_UNKNOWN'
    r = c.delete('/api/office/admin/mcp/services/mock_open')
    assert r.status_code == 200 and r.json()['tools_deleted'] >= 2
    assert state['calls'] and all(a == '' for a in state['auth'])


def test_refresh_reports_diff_and_keeps_existing_tool_config(env):
    c = env['client']
    state = env['mock']['state']
    with chat_engine.begin() as conn:
        row = conn.execute(text(
            "SELECT tools FROM office.mcp_service WHERE code = 'suizhou'")).scalar()
        tools = json.loads(row) if isinstance(row, str) else (row or [])
        old = []
        for t in tools:
            t = dict(t)
            if t.get('name') == 'slow_read':
                continue
            if t.get('name') == 'query_metric':
                t['description'] = '旧描述-会变化'
            old.append(t)
        old.append({'name': 'gone_tool', 'description': '已消失', 'inputSchema': {},
                    'annotations': {}})
        conn.execute(text(
            "UPDATE office.mcp_service SET tools = CAST(:t AS jsonb) WHERE code = 'suizhou'"),
            {'t': json.dumps(old, ensure_ascii=False)})
        conn.execute(text(
            "DELETE FROM office.mcp_tool WHERE service_code = 'suizhou' AND tool_name = 'slow_read'"))
    r = c.post('/api/office/admin/mcp/services/suizhou/refresh')
    assert r.status_code == 200, r.text
    diff = r.json()['diff']
    assert diff['added'] == ['slow_read']
    assert diff['changed'] == ['query_metric']
    assert diff['removed'] == ['gone_tool']
    # 已存在工具的配置保留（query_metric 仍是管理员启用的 read）
    r = c.get('/api/office/admin/mcp/services/suizhou/tools')
    assert r.status_code == 200, r.text
    tools = {t['tool_name']: t for t in r.json()['items']}
    assert tools['query_metric']['enabled'] is True and tools['query_metric']['kind'] == 'read'
    assert tools['workorder_get']['business_name'] == '查工单'
    # 新发现/重新出现的 slow_read 是新行：默认未启用、默认按写处理
    assert tools['slow_read']['enabled'] is False
    assert tools['slow_read']['kind'] == 'write' and tools['slow_read']['confirm'] is True
    assert state['auth'] and all(a == GOOD_AUTH for a in state['auth'])


def test_tool_config_gates_invoke_and_list_enabled_tools(env):
    en = service.list_enabled_tools('suizhou')
    wk = next(t for t in en if t['tool_name'] == 'workorder_get')
    assert wk['business_name'] == '查工单'
    assert wk['description'] == '按工单 id 查询工单现状'
    assert wk['kind'] == 'read' and wk['confirm'] is False
    assert wk['schema'] == wk['inputSchema'] and wk['schema']
    assert service.is_read_only('suizhou', 'workorder_get') is True
    assert service.is_read_only('suizhou', 'workorder_update_status') is False

    c = env['client']
    r = c.put('/api/office/admin/mcp/services/suizhou/tools/query_metric', json={'enabled': False})
    assert r.status_code == 200, r.text
    assert r.json()['tool']['enabled'] is False
    assert service.is_read_only('suizhou', 'query_metric') is False
    assert not any(t['tool_name'] == 'query_metric' for t in service.list_enabled_tools('suizhou'))
    state = env['mock']['state']
    state['calls'] = []
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'query_metric', 'arguments': {'metric': 'wo_count', 'period': '2026'}})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'MCP_TOOL_DISABLED'
    assert state['calls'] == []
    r = c.post('/api/office/admin/mcp/services/suizhou/invoke',
               json={'tool': 'not_a_tool', 'arguments': {}})
    assert r.status_code == 404 and r.json()['detail']['code'] == 'MCP_TOOL_UNKNOWN'
    assert state['calls'] == []
