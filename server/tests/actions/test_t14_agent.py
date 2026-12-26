# -*- coding: utf-8 -*-
"""T14 验收：只读查询动作（L0）+ 聊天问数接线（call_action / 来源 / 查不到 / 无权限）。

跑法： cd server && py -X utf8 -m pytest tests/actions -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

import asyncio
import json
import types

import httpx
import pytest
from sqlalchemy import text


def _reply(data, code=0, ok=True, msg='操作成功'):
    return 200, json.dumps({'code': code, 'ok': ok, 'msg': msg, 'data': data},
                           ensure_ascii=False)


@pytest.fixture()
def token(actor, monkeypatch):
    from app.chat import suizhou_token
    from app.core.config import settings

    monkeypatch.setattr(settings, 'suizhou_base_url', 'http://suizhou.test')
    suizhou_token.save(actor.username, 't14-test-token')
    yield
    suizhou_token.invalidate(actor.username)


@pytest.fixture(autouse=True)
def _clean_builtin_rows(actions_env):
    from app.core.database import SessionLocal, SessionLocalChat

    def wipe():
        with SessionLocalChat.begin() as db:
            db.execute(text("DELETE FROM ad_chat.action_run WHERE action_id IN "
                            "('budget.dashboard.read', 'cost.engineering.page')"))
        with SessionLocal.begin() as db:
            db.execute(text("DELETE FROM audit_log WHERE action LIKE 'action.budget.%' "
                            "OR action LIKE 'action.cost.%'"))

    wipe()
    yield
    wipe()


def _ctx(actor):
    from app.agent.tools import Ctx

    return Ctx(user_id=1, session_id='t14-sess', out_dir='t14-out', actor=actor)


def _call_tool(tools_mod, name: str, args: dict, actor=None) -> dict:
    from agents.tool import ToolContext

    tool = getattr(tools_mod, name)
    ctx = ToolContext(context=_ctx(actor), tool_name=name, tool_call_id='t14-call',
                      tool_arguments=json.dumps(args, ensure_ascii=False))
    raw = asyncio.run(tool.on_invoke_tool(ctx, json.dumps(args, ensure_ascii=False)))
    return json.loads(raw)


def test_registry_has_two_readonly_actions():
    from app.actions import registry

    defs = {d.action_id: d for d in registry.all_defs()}
    assert 'budget.dashboard.read' in defs
    assert 'cost.engineering.page' in defs
    budget = defs['budget.dashboard.read']
    cost = defs['cost.engineering.page']
    for d in (budget, cost):
        assert d.risk == 'L0' and d.need_confirm is False
        assert d.permission == 'search:query'
        assert d.audit_code.startswith('action.')
    assert budget.http == {'method': 'GET', 'path': '/api/power/budgetExecution/dashboard'}
    assert cost.http == {'method': 'POST', 'path': '/api/cost/engineering/page'}
    props = cost.params_schema['properties']
    assert props['pageNum'].get('required') is True
    assert props['pageSize']['max'] == 500 and props['pageSize'].get('required') is True


def test_call_action_tool_returns_source_and_exact_amount(actor, token, monkeypatch):
    from app.actions import executor
    from app.agent import tools

    data = {'year': 2026, 'summary': {'name': '全市', 'budgetAmount': '27500000.00',
                                      'executionRate': '0.00'}}
    monkeypatch.setattr(executor, '_http',
                        lambda *a, **k: _reply(data))
    out = _call_tool(tools, 'call_action',
                     {'action_id': 'budget.dashboard.read', 'params': {'year': 2026}}, actor)
    assert out['ok'] is True
    assert out['source'] == '接口 budget.dashboard.read'
    assert out['data']['summary']['budgetAmount'] == '27500000.00'     # 原样，不四舍五入
    assert '来源' in out['note']


def test_call_action_cost_engineering_posts_and_returns_page(actor, token, monkeypatch):
    from app.actions import executor
    from app.agent import tools

    seen = []

    def fake(method, url, *, params=None, token='', timeout=10.0):
        seen.append((method, url, dict(params or {})))
        return _reply({'pageNum': 1, 'pageSize': 2, 'total': 358, 'pages': 179,
                       'list': [{'id': 1, 'code': 'J-TF-1', 'compositeUnitPrice': '33.46'}]})

    monkeypatch.setattr(executor, '_http', fake)
    out = _call_tool(tools, 'call_action',
                     {'action_id': 'cost.engineering.page',
                      'params': {'pageNum': 1, 'pageSize': 2, 'searchCount': True}}, actor)
    assert out['ok'] is True and out['source'] == '接口 cost.engineering.page'
    assert out['data']['total'] == 358
    assert out['data']['list'][0]['compositeUnitPrice'] == '33.46'
    assert seen[0][0] == 'POST' and seen[0][1].endswith('/api/cost/engineering/page')
    assert seen[0][2] == {'pageNum': 1, 'pageSize': 2, 'searchCount': True}


def test_call_action_forbidden_explains_no_permission_without_calling(actor, token, monkeypatch):
    from app.actions import executor
    from app.agent import tools

    actor.permissions = set()                      # 没有 search:query
    calls = []
    monkeypatch.setattr(executor, '_http', lambda *a, **k: calls.append(a) or _reply({}))
    out = _call_tool(tools, 'call_action',
                     {'action_id': 'budget.dashboard.read', 'params': {'year': 2026}}, actor)
    assert out['ok'] is False and out['error'] == 'ACTION_FORBIDDEN'
    assert '无权限' in out['note'] and '不要' in out['note']
    assert calls == []


def test_call_action_unavailable_says_not_found_no_estimate(actor, token, monkeypatch):
    from app.actions import executor
    from app.agent import tools

    def timeout(*a, **k):
        raise httpx.ReadTimeout('simulated timeout')

    monkeypatch.setattr(executor, '_http', timeout)
    out = _call_tool(tools, 'call_action',
                     {'action_id': 'budget.dashboard.read', 'params': {'year': 2026}}, actor)
    assert out['ok'] is False
    assert out['error'] == 'ACTION_UNKNOWN'
    assert '查不到' in out['message']
    assert 'data' not in out

    def connect_fail(*a, **k):
        raise httpx.ConnectError('refused')

    monkeypatch.setattr(executor, '_http', connect_fail)
    out2 = _call_tool(tools, 'call_action',
                      {'action_id': 'budget.dashboard.read', 'params': {'year': 2026}}, actor)
    assert out2['ok'] is False and out2['error'] == 'ACTION_UNAVAILABLE'
    assert '查不到' in out2['message'] and 'data' not in out2


def test_suizhou_permission_denied_maps_to_403(actor, token, monkeypatch):
    from app.actions import executor
    from app.core.database import SessionLocal

    monkeypatch.setattr(executor, '_http', lambda *a, **k: _reply(
        None, code=30005, ok=False, msg='对不起，您没有权限访问此内容哦~'))
    db = SessionLocal()
    try:
        with pytest.raises(executor.ActionError) as ei:
            executor.execute(db, actor, 'budget.dashboard.read', params={'year': 2026})
    finally:
        db.close()
    assert ei.value.status == 403 and ei.value.code == 'ACTION_FORBIDDEN'
    assert '权限' in ei.value.message


def test_runtime_instructions_lists_actions_and_source_rule(actor):
    from app.agent import runtime

    ctx = types.SimpleNamespace(user_id=0, actor=actor)
    text_out = runtime.instructions(ctx)
    assert runtime.SECTION_ACTIONS in text_out
    assert 'budget.dashboard.read' in text_out
    assert 'cost.engineering.page' in text_out
    assert 'call_action' in text_out and '来源：接口' in text_out
    assert '四舍五入' in text_out and '查不到' in text_out and '无权限' in text_out

    actor.permissions = set()
    limited = runtime.instructions(ctx)
    assert runtime.actions_text(actor) == ''
    assert '\n' + runtime.SECTION_ACTIONS + '\n' not in limited
    assert 'cost.engineering.page' not in limited
