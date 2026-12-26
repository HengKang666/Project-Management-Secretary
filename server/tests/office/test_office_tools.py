# -*- coding: utf-8 -*-
"""ACT-01 / B06 验收（一）：工具登记 seed/加载、管理接口、工具策略优先级与审计。"""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import init as office_init
from app.office import tools as office_tools


class Actor:
    type = 'user'

    def __init__(self, username: str, *, role: str = 'user', is_admin: bool = False,
                 permissions=('search:query',), role_codes=None):
        self.username = username
        self.display_name = username
        self.role_codes = list(role_codes if role_codes is not None else [role])
        self.is_admin = bool(is_admin or role == 'admin')
        self.permissions = set(permissions)
        self.user_id = 9900


ADMIN = Actor('act01_admin', role='admin', permissions=('search:query', 'system:config'))
USER = Actor('act01_user', role='user')


def _clean():
    from app.actions import registry  # noqa: F401 - ensure registry loaded before load_published

    with chat_engine.begin() as conn:
        conn.execute(text(
            "DELETE FROM office.action_gate WHERE action_run_id IN "
            "(SELECT id FROM ad_chat.action_run WHERE actor_login LIKE 'act01_%')"))
        conn.execute(text("DELETE FROM office.action_token WHERE actor_login LIKE 'act01_%'"))
        conn.execute(text(
            "DELETE FROM ad_chat.chat_action_draft WHERE actor_login LIKE 'act01_%'"))
        conn.execute(text(
            "DELETE FROM ad_chat.action_run WHERE actor_login LIKE 'act01_%'"))
        conn.execute(text(
            "DELETE FROM ad_chat.suizhou_token WHERE login LIKE 'act01_%'"))
        conn.execute(text("DELETE FROM audit_log WHERE actor_name LIKE 'act01_%'"))
        conn.execute(text(
            "DELETE FROM office.tool_def WHERE action_id LIKE 'act01.%' OR builtin = true"))
    office_tools.load_published()
    office_tools.restore_code_builtins()


@pytest.fixture(autouse=True)
def act_env():
    office_init.ensure()
    _clean()
    seeded = office_tools.seed_builtin_tools()
    assert seeded['ok'] is True and not seeded['failed'], seeded
    loaded = office_tools.load_published()
    assert loaded['ok'] is True and not loaded['failed'], loaded
    yield
    _clean()


@pytest.fixture()
def holder():
    return {'actor': ADMIN}


@pytest.fixture()
def client(holder, monkeypatch):
    from app.actions import api as actions_api
    from app.core.config import settings
    from app.core.deps import get_current_actor
    from app.office import admin_tools_api

    monkeypatch.setattr(settings, 'suizhou_base_url', 'http://suizhou.test')
    app = FastAPI()
    app.include_router(actions_api.router, prefix='/api')
    app.include_router(admin_tools_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)


def _tool_body(**over):
    body = {
        'action_id': 'act01.echo',
        'title': 'ACT01 测试写动作',
        'system': 'suizhou',
        'kind': 'write',
        'risk': 'L1',
        'need_confirm': True,
        'http': {'method': 'POST', 'path': '/api/act01/echo'},
        'params_schema': {'type': 'object', 'properties': {
            'id': {'type': 'integer', 'required': True},
            'note': {'type': 'string'}}},
        'timeout_s': 5,
        'idempotency': 'idempotency_key',
        'permission_code': 'search:query',
        'function_code': 'office.module.action',
        'audit_code': 'action.act01.echo',
        'status': 'draft',
        'enabled': True,
    }
    body.update(over)
    return body


def _q(sql: str, **params):
    with chat_engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings().all()]


def test_seed_builtins_idempotent_and_loaded_with_metadata():
    from app.actions import registry

    rows = _q("SELECT action_id, function_code, kind, risk, read_tool_code, read_params, "
              "object_type, object_id_field, second_confirm_rule, permission_code "
              "FROM office.tool_def WHERE builtin = true ORDER BY action_id")
    by = {r['action_id']: r for r in rows}
    for aid in ('budget.dashboard.read', 'cost.engineering.page',
                'budget.adjustment.context', 'budget.adjustment.preview',
                'budget.adjustment.submit', 'budget.adjustment.get',
                'budget.adjustment.page', 'workorder.get', 'workorder.update'):
        assert aid in by, aid
    wu = by['workorder.update']
    assert wu['function_code'] == 'office.module.action'
    assert wu['permission_code'] == 'search:query'
    assert wu['kind'] == 'write' and wu['risk'] == 'L2'
    assert wu['read_tool_code'] == 'workorder.get'
    assert wu['read_params'] == {'id': 'id'}
    assert wu['object_type'] == 'work_order' and wu['object_id_field'] == 'id'
    assert wu['second_confirm_rule'] == {'irreversible': True}
    bs = by['budget.adjustment.submit']
    assert bs['risk'] == 'L1' and bs['read_tool_code'] == 'budget.adjustment.context'
    assert bs['read_params'] == {'countyCompanyId': 'countyCompanyId', 'year': 'year'}
    assert bs['object_type'] == 'budget_adjustment'
    assert bs['object_id_field'] == 'countyCompanyId,year'
    assert bs['second_confirm_rule'] == {'irreversible': True}

    # DB→registry：内置动作带 tool_id 与元数据
    d = registry.get('workorder.update')
    assert d is not None and d.tool_id and d.function_code == 'office.module.action'
    assert d.read_tool_code == 'workorder.get' and d.kind == 'write'

    # 默认策略：每个工具一条 all 允许，max_batch=20
    pol = _q("SELECT p.* FROM office.tool_policy p JOIN office.tool_def t ON t.id = p.tool_id "
             "WHERE t.action_id = 'workorder.update'")
    assert len(pol) == 1
    assert pol[0]['subject_type'] == 'all' and pol[0]['allow'] is True
    assert int(pol[0]['max_batch']) == 20

    # 再 seed 幂等：不新增行
    before = _q("SELECT count(*) AS n FROM office.tool_def WHERE builtin = true")[0]['n']
    again = office_tools.seed_builtin_tools()
    after = _q("SELECT count(*) AS n FROM office.tool_def WHERE builtin = true")[0]['n']
    assert again['inserted'] == 0 and before == after


def test_admin_tools_list_guard_and_builtin_fields(client, holder):
    holder['actor'] = ADMIN
    r = client.get('/api/office/admin/tools')
    assert r.status_code == 200, r.text
    items = r.json()['items']
    by = {x['action_id']: x for x in items}
    assert 'workorder.update' in by and 'budget.adjustment.submit' in by
    wu = by['workorder.update']
    assert wu['builtin'] is True and wu['status'] == 'active' and wu['enabled'] is True
    assert wu['permission_code'] == 'search:query' and wu['timeout_s'] == 180.0
    assert wu['policies'] and wu['policies'][0]['allow'] is True

    # 普通用户没有 office.admin.config → 403
    holder['actor'] = USER
    r2 = client.get('/api/office/admin/tools')
    assert r2.status_code == 403, r2.text
    assert r2.json()['detail']['code'] == 'FUNCTION_FORBIDDEN'
    assert client.post('/api/office/admin/tools', json=_tool_body()).status_code == 403


def test_admin_create_publish_disable_enable_patch_and_audit(client, holder):
    from app.actions import registry

    holder['actor'] = ADMIN
    r = client.post('/api/office/admin/tools', json=_tool_body())
    assert r.status_code == 200, r.text
    tool = r.json()
    tid = tool['id']
    assert tool['status'] == 'draft' and tool['function_code'] == 'office.module.action'
    assert tool['policies'] and tool['policies'][0]['subject_type'] == 'all'
    assert registry.get('act01.echo') is None                  # draft 不可执行
    assert registry.get('act01.echo') is None
    # 未发布：不在白名单
    assert 'act01.echo' not in {x['action_id'] for x in client.get('/api/actions').json()['items']}

    # 发布 → active + 加载 registry
    pub = client.post('/api/office/admin/tools/%d/publish' % tid)
    assert pub.status_code == 200, pub.text
    assert pub.json()['status'] == 'active' and pub.json()['version_no'] == 2
    d = registry.get('act01.echo')
    assert d is not None and d.function_code == 'office.module.action' and d.tool_id == tid

    # 修改 timeout/title → 重载生效
    pat = client.patch('/api/office/admin/tools/%d' % tid,
                       json={'timeout_s': 7.5, 'title': 'ACT01 改名'})
    assert pat.status_code == 200, pat.text
    assert registry.get('act01.echo').timeout_s == 7.5
    assert registry.get('act01.echo').title == 'ACT01 改名'

    # 停用/启用
    dis = client.post('/api/office/admin/tools/%d/disable' % tid)
    assert dis.status_code == 200 and dis.json()['enabled'] is False
    assert registry.get('act01.echo') is None
    en = client.post('/api/office/admin/tools/%d/enable' % tid)
    assert en.status_code == 200 and en.json()['enabled'] is True
    assert registry.get('act01.echo') is not None

    # 测试：静态校验通过，不调业务
    tested = client.post('/api/office/admin/tools/%d/test' % tid)
    assert tested.status_code == 200 and tested.json()['validated'] is True
    assert tested.json()['called'] is False

    # 审计各写操作至少一条
    audits = _q("SELECT action FROM audit_log WHERE actor_name = 'act01_admin' "
                "AND action IN ('tool.update','tool.publish','tool.policy')")
    actions = [a['action'] for a in audits]
    assert actions.count('tool.update') >= 2
    assert actions.count('tool.publish') == 1


def test_admin_tool_validation_errors(client, holder):
    holder['actor'] = ADMIN
    # 功能码不在清单
    r = client.post('/api/office/admin/tools', json=_tool_body(action_id='act01.badfn',
                                                               audit_code='action.act01.badfn',
                                                               function_code='nope'))
    assert r.status_code == 422, r.text
    assert r.json()['detail']['code'] == 'TOOL_INVALID'
    # L0 写动作不符合风险/确认一致性
    r2 = client.post('/api/office/admin/tools', json=_tool_body(
        action_id='act01.badrisk', audit_code='action.act01.badrisk', risk='L1',
        kind='read', need_confirm=False))
    assert r2.status_code == 422, r2.text
    # audit_code 冲突
    r3 = client.post('/api/office/admin/tools', json=_tool_body(
        action_id='act01.dup', audit_code='action.workOrder.update'))
    assert r3.status_code == 409, r3.text
    assert r3.json()['detail']['code'] == 'TOOL_AUDIT_CODE_EXISTS'
    # 重复 action_id
    assert client.post('/api/office/admin/tools', json=_tool_body()).status_code == 200
    r4 = client.post('/api/office/admin/tools', json=_tool_body())
    assert r4.status_code == 409 and r4.json()['detail']['code'] == 'TOOL_EXISTS'


def test_tool_policy_priority_user_role_function_all_and_admin_api(client, holder):
    from app.actions import registry

    holder['actor'] = ADMIN
    tool = client.post('/api/office/admin/tools', json=_tool_body(status='active')).json()
    tid = int(tool['id'])
    assert registry.get('act01.echo') is not None
    admin_policy = tool['policies'][0]

    def policies():
        return client.get('/api/office/admin/tools/%d/policies' % tid).json()['items']

    # 角色 user 拒绝（max_batch=5）
    r = client.post('/api/office/admin/tools/%d/policies' % tid,
                    json={'subject_type': 'role', 'subject_value': 'user',
                          'allow': False, 'max_batch': 5})
    assert r.status_code == 200, r.text
    pols = policies()
    role_row = next(p for p in pols if p['subject_type'] == 'role')
    assert role_row['allow'] is False and role_row['max_batch'] == 5

    pol_user = office_tools.policy_for(USER, registry.get('act01.echo'))
    assert pol_user['allow'] is False and pol_user['reason'] == 'POLICY_DENY'
    assert pol_user['max_batch'] == 5
    other = Actor('act01_other', role_codes=('cto',))
    pol_other = office_tools.policy_for(other, registry.get('act01.echo'))
    assert pol_other['allow'] is True                  # 只命中 all 允许
    assert pol_other['subject_type'] == 'all'

    # user 级允许覆盖 role 级拒绝
    ru = client.post('/api/office/admin/tools/%d/policies' % tid,
                     json={'subject_type': 'user', 'subject_value': 'act01_user',
                           'allow': True, 'max_batch': 8})
    assert ru.status_code == 200, ru.text
    pol_user2 = office_tools.policy_for(USER, registry.get('act01.echo'))
    assert pol_user2['allow'] is True and pol_user2['subject_type'] == 'user'
    assert pol_user2['max_batch'] == 8

    # function 级拒绝：对 user 被 user 级覆盖；对 cto（无 user 级）压过 all 允许
    rf = client.post('/api/office/admin/tools/%d/policies' % tid,
                     json={'subject_type': 'function', 'subject_value': 'office.module.action',
                           'allow': False, 'max_batch': 2})
    assert rf.status_code == 200, rf.text
    assert office_tools.policy_for(USER, registry.get('act01.echo'))['allow'] is True
    pol_other2 = office_tools.policy_for(other, registry.get('act01.echo'))
    assert pol_other2['allow'] is False and pol_other2['subject_type'] == 'function'
    assert pol_other2['max_batch'] == 2

    # 优先级：user 级 max_batch 8 让 user 通过；角色 user 仍拒绝、other 仍拒绝
    assert office_tools.batch_limit(USER, registry.get('act01.echo')) == 8
    assert office_tools.batch_limit(other, registry.get('act01.echo')) == 0

    # 收窄/放开立即生效（改完马上判定，不等配置发布）
    patch = client.patch('/api/office/admin/tools/%d/policies/%d' % (tid, role_row['id']),
                         json={'allow': True, 'max_batch': 3})
    assert patch.status_code == 200, patch.text
    pol_other3 = office_tools.policy_for(other, registry.get('act01.echo'))
    assert pol_other3['allow'] is False and pol_other3['subject_type'] == 'function'

    # 策略校验
    bad = client.post('/api/office/admin/tools/%d/policies' % tid,
                      json={'subject_type': 'role', 'subject_value': '',
                            'allow': True, 'max_batch': 21})
    assert bad.status_code == 422
    # 管理接口策略保存也留审计
    assert any(a['action'] == 'tool.policy' for a in _q(
        "SELECT action FROM audit_log WHERE actor_name = 'act01_admin'"))

    # 收窄执行：把 user 级策略改拒绝 → 确认令牌 403（执行前权限关）
    upid = next(p['id'] for p in policies() if p['subject_type'] == 'user')
    assert client.patch('/api/office/admin/tools/%d/policies/%d' % (tid, upid),
                        json={'allow': False}).status_code == 200
    holder['actor'] = USER
    denied = client.post('/api/actions/act01.echo/confirm', json={'params': {'id': 1}})
    assert denied.status_code == 403, denied.text
    assert denied.json()['detail']['code'] == 'ACTION_FORBIDDEN'


def test_builtin_policy_deny_blocks_execution_and_function_code_checked(client, holder):
    from app.office import policy as office_policy

    holder['actor'] = ADMIN
    # 给内置 workorder.update 加 user 拒绝策略
    items = client.get('/api/office/admin/tools').json()['items']
    wu = next(x for x in items if x['action_id'] == 'workorder.update')
    r = client.post('/api/office/admin/tools/%d/policies' % wu['id'],
                    json={'subject_type': 'user', 'subject_value': 'act01_user',
                          'allow': False})
    assert r.status_code == 200, r.text
    holder['actor'] = USER
    denied = client.post('/api/actions/workorder.update/confirm',
                         json={'params': {'id': 101, 'workStatus': 10}, 'second_ack': True})
    assert denied.status_code == 403, denied.text
    assert denied.json()['detail']['code'] == 'ACTION_FORBIDDEN'
    # 功能码被收窄 → 普通用户 403
    holder['actor'] = ADMIN
    with chat_engine.begin() as conn:
        conn.execute(text(
            "UPDATE office.function_grant SET allowed = false "
            "WHERE role_code = 'user' AND function_code = 'office.module.action'"))
    try:
        holder['actor'] = USER
        denied2 = client.post('/api/actions/workorder.update/confirm',
                              json={'params': {'id': 101, 'workStatus': 10}, 'second_ack': True})
        assert denied2.status_code == 403, denied2.text
    finally:
        with chat_engine.begin() as conn:
            conn.execute(text(
                "UPDATE office.function_grant SET allowed = true "
                "WHERE role_code = 'user' AND function_code = 'office.module.action'"))
    assert office_policy.function_allowed(USER, 'office.module.action') is True
