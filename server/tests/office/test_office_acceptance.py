# -*- coding: utf-8 -*-
"""ADM-02 验收：验收问题 dataset/rule/tool 试跑 + 发布前 preflight 阻断/通过/未配置/权限。"""
from __future__ import annotations

import pytest
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import semantic

import _data02 as H


def _q(sql, **params):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), params).all()


def _exec(sql, **params):
    with chat_engine.begin() as conn:
        return conn.execute(text(sql), params)


def _active_rows():
    return [tuple(r) for r in _q(
        'SELECT domain, release_id, updated_by, updated_at FROM office.cfg_active ORDER BY domain')]


def _release_count():
    return int(_q('SELECT count(*) FROM office.cfg_release')[0][0])


def _clean():
    with chat_engine.begin() as conn:
        conn.execute(text("DELETE FROM office.acceptance_question WHERE question LIKE 'T-ADM02%'"))
        conn.execute(text("DELETE FROM office.rule_def WHERE code LIKE 'T_ADM02_%'"))
        conn.execute(text("DELETE FROM office.tool_def WHERE action_id LIKE 'T_ADM02_%'"))
        conn.execute(text(
            "DELETE FROM office.module_run WHERE input->>'question' LIKE 'T-ADM02%' "
            "OR input::text LIKE '%T_ADM02_%' OR output::text LIKE '%T_ADM02_%'"))
        conn.execute(text("DELETE FROM base.audit_log WHERE actor_name LIKE 'adm02_%'"))
    H.cleanup()


def _client(holder):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.deps import get_current_actor
    from app.office import admin_data_api

    app = FastAPI()
    app.include_router(admin_data_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)


def _insert_tool(action_id, kind, status='draft'):
    with chat_engine.begin() as conn:
        return int(conn.execute(text("""
            INSERT INTO office.tool_def
                (action_id, title, kind, risk, need_confirm, http, params_schema, enabled, status,
                 owner_login, created_by)
            VALUES (:a, :t, :k, :r, :nc, CAST(:http AS jsonb), CAST(:ps AS jsonb), 1, :st,
                    'adm02_admin', 'adm02_admin')
            RETURNING id"""), {
            'a': action_id, 't': action_id, 'k': kind,
            'r': 'L1' if kind == 'write' else 'L0', 'nc': kind == 'write',
            'http': '{"method":"post","path":"/x"}' if kind == 'write' else '{}',
            'ps': '{"type":"object","properties":{"id":{"type":"integer"}},"required":["id"]}',
            'st': status,
        }).scalar())


def _create(client, scope_type, scope_id, expected, question='T-ADM02 验收问题'):
    r = client.post('/api/office/admin/acceptance-questions', json={
        'scope_type': scope_type, 'scope_id': scope_id,
        'question': question, 'expected': expected})
    assert r.status_code == 200, r.text
    return r.json()['id']


def _run(client, qid):
    r = client.post('/api/office/admin/acceptance-questions/%d/run' % qid)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def env(monkeypatch):
    _clean()
    e = H.setup(monkeypatch)
    holder = {'actor': H.FakeActor('adm02_admin', role_codes=('admin',), is_admin=True, user_id=1)}
    e.holder = holder
    e.client = _client(holder)
    try:
        yield e
    finally:
        _clean()
        H.drop_schema()


# ── metric scope：保留 DATA-01 行为，补 module_run 证据 ─────────────────

def test_metric_acceptance_pass_fail_and_module_run(env):
    qid = _create(env.client, 'metric', env.count_metric_id, {
        'query': {'period': '2026'}, 'expect': {'value': 12}},
        question='T-ADM02 2026 年订单数应为 12')
    out = _run(env.client, qid)
    assert out['passed'] is True and out['ok'] is True
    assert out['scope_type'] == 'metric'
    assert out['module_run_id']
    assert out['checks'][0]['actual'] == 12
    row = _q('SELECT id, module, status, input, output FROM office.module_run WHERE id = :i',
             i=out['module_run_id'])[0]
    assert row[1] == 'data' and row[2] == 'done'
    assert row[3]['acceptance_question_id'] == qid
    assert row[3]['metric_code'] == 'T_DATA02_COUNT'
    assert row[4]['passed'] is True

    r = env.client.patch('/api/office/admin/acceptance-questions/%d' % qid, json={
        'expected': {'query': {'period': '2026'}, 'expect': {'value': 999}}})
    assert r.status_code == 200, r.text
    out = _run(env.client, qid)
    assert out['passed'] is False and out['ok'] is True
    assert out['checks'][0]['expected'] == 999 and out['checks'][0]['actual'] == 12
    row = _q('SELECT status, output FROM office.module_run WHERE id = :i',
             i=out['module_run_id'])[0]
    assert row[0] == 'done' and row[1]['passed'] is False


# ── dataset scope：样本/统计查询、脱敏、数据范围 ─────────────────────────

def test_dataset_acceptance_pass_fail_and_scope(env):
    expected = {
        'query': {
            'fields': ['id', 'station_id', 'budget'],
            'filters': [{'field': 'station_id', 'op': '=', 'value': 25}],
            'order_by': ['id'], 'limit': 50,
        },
        'expect': {'row_count': 7, 'sum': 350, 'columns': ['id', 'station_id', 'budget']},
    }
    qid = _create(env.client, 'dataset', env.ds_id, expected,
                  question='T-ADM02 数据集样本：所 25 共 7 条、预算合计 350')
    out = _run(env.client, qid)
    assert out['passed'] is True and out['ok'] is True
    assert out['scope_type'] == 'dataset'
    assert out['module_run_id']
    assert out['result']['dataset']['code'] == 'T_DATA02_ORDERS'
    assert out['result']['row_count'] == 7
    assert out['result']['rows'][0]['id'] == 1
    checks = {c['key']: c for c in out['checks']}
    assert set(checks) == {'row_count', 'sum', 'columns'}
    assert checks['sum']['actual'] == 350
    row = _q('SELECT module, status, input FROM office.module_run WHERE id = :i',
             i=out['module_run_id'])[0]
    assert row[0] == 'data' and row[1] == 'done'
    assert row[2]['dataset_code'] == 'T_DATA02_ORDERS'

    r = env.client.patch('/api/office/admin/acceptance-questions/%d' % qid, json={
        'expected': {**expected, 'expect': {'sum': 999}}})
    assert r.status_code == 200, r.text
    out = _run(env.client, qid)
    assert out['passed'] is False and out['ok'] is True
    assert out['checks'][0]['actual'] == 350 and out['checks'][0]['expected'] == 999

    # 直接以 sy010（所 25）身份跑：数据范围强制注入，只出 station_id=25
    q_row = {
        'id': None, 'scope_type': 'dataset', 'scope_id': env.ds_id,
        'question': 'T-ADM02 数据范围', 'expected': {
            'query': {'fields': ['id', 'station_id'], 'order_by': ['id']},
            'expect': {'row_count': 7}}}
    scoped = semantic.run_acceptance_question(q_row, H.actor_sz())
    assert scoped['passed'] is True
    assert scoped['result']['scope']['mode'] == 'org_ids'
    assert {r['station_id'] for r in scoped['result']['rows']} == {25}


# ── rule scope：命中/不命中/失败、发布快照与发布前试跑 ──────────────────

def test_rule_acceptance_hit_nohit_fail_and_trial(env):
    rule = H.seed_rule(
        'T_ADM02_PS_BUDGET', {'all': [{'field': 'budget', 'op': '>', 'value': 100}]},
        kind='prescreen', threshold={'value': 100}, severity='critical',
        message_template='T-ADM02 预算 {actual} 超阈值 {threshold}', publish=True)

    q1 = _create(env.client, 'rule', rule['rule_id'], {
        'payload': {'budget': 150},
        'expect': {'hit': True, 'value': 150, 'rule_code': 'T_ADM02_PS_BUDGET'}})
    out = _run(env.client, q1)
    assert out['passed'] is True and out['ok'] is True
    assert out['scope_type'] == 'rule'
    assert out['module_run_id']
    assert out['result']['rule']['trial'] is False
    assert out['result']['hit'] is True and out['result']['actual'] == 150
    assert out['result']['findings'][0]['rule_code'] == 'T_ADM02_PS_BUDGET'
    row = _q('SELECT module, status, input FROM office.module_run WHERE id = :i',
             i=out['module_run_id'])[0]
    assert row[0] == 'prescreen' and row[1] == 'done'
    assert row[2]['rule_code'] == 'T_ADM02_PS_BUDGET'

    q2 = _create(env.client, 'rule', rule['rule_id'], {
        'payload': {'budget': 50}, 'expect': {'hit': False, 'pass': True}})
    out2 = _run(env.client, q2)
    assert out2['passed'] is True and out2['result']['hit'] is False
    assert out2['result']['findings'] == []

    q3 = _create(env.client, 'rule', rule['rule_id'], {
        'payload': {'budget': 150}, 'expect': {'hit': False}})
    out3 = _run(env.client, q3)
    assert out3['passed'] is False and out3['ok'] is True
    assert out3['checks'][0]['actual'] is True and out3['checks'][0]['expected'] is False

    # 已确认未发布：按发布前试跑，trial=true
    trial_rule = H.seed_rule(
        'T_ADM02_PS_TRIAL', {'all': [{'field': 'budget', 'op': '>', 'value': 100}]},
        kind='prescreen', threshold={'value': 100}, status='confirmed', publish=False)
    q4 = _create(env.client, 'rule', trial_rule['rule_id'], {
        'payload': {'budget': 150}, 'expect': {'hit': True}})
    out4 = _run(env.client, q4)
    assert out4['passed'] is True and out4['result']['rule']['trial'] is True

    # 未确认版本不能用于试跑/预审
    draft_rule = H.seed_rule(
        'T_ADM02_PS_DRAFT', {'all': [{'field': 'budget', 'op': '>', 'value': 100}]},
        kind='prescreen', status='draft', publish=False)
    q5 = _create(env.client, 'rule', draft_rule['rule_id'], {
        'payload': {'budget': 150}, 'expect': {'hit': True}})
    out5 = _run(env.client, q5)
    assert out5['passed'] is False
    assert out5['error']['code'] == 'RULE_NOT_CONFIRMED'


# ── tool scope：只做登记/参数校验，写工具绝不执行，做不到明说 ───────────

def test_tool_acceptance_static_validation_write_never_executed(env):
    wid = _insert_tool('T_ADM02_TOOL_WRITE', 'write')
    q1 = _create(env.client, 'tool', wid, {
        'params': {'id': 1},
        'expect': {'registered': True, 'params_valid': True, 'kind': 'write',
                   'executed': False, 'status': 'draft'}})
    out = _run(env.client, q1)
    assert out['passed'] is True and out['ok'] is True
    assert out['scope_type'] == 'tool'
    assert out['module_run_id']
    assert out['result']['executed'] is False
    assert out['result']['execute_supported'] is False
    assert out['result']['params_valid'] is True
    row = _q('SELECT module, status, input FROM office.module_run WHERE id = :i',
             i=out['module_run_id'])[0]
    assert row[0] == 'action' and row[1] == 'done'
    assert row[2]['action_id'] == 'T_ADM02_TOOL_WRITE'

    # 参数 Schema 校验失败
    q2 = _create(env.client, 'tool', wid, {
        'params': {}, 'expect': {'params_valid': True}})
    out2 = _run(env.client, q2)
    assert out2['passed'] is False
    assert out2['result']['params_valid'] is False
    assert any('缺少必填参数' in e for e in out2['result']['params_errors'])

    # 声称要执行：明确 unsupported，写工具不执行
    q3 = _create(env.client, 'tool', wid, {
        'params': {'id': 1}, 'execute': True, 'expect': {'executed': True}})
    out3 = _run(env.client, q3)
    assert out3['passed'] is False and out3['ok'] is False
    assert out3['error']['code'] == 'TOOL_EXECUTION_UNSUPPORTED'
    assert out3['error']['unsupported'] is True
    assert out3['result']['executed'] is False

    # 只读工具同样只做静态校验，不调用执行
    rid = _insert_tool('T_ADM02_TOOL_READ', 'read')
    q4 = _create(env.client, 'tool', rid, {
        'params': {'id': 1}, 'expect': {'kind': 'read', 'executed': False,
                                        'registered': True, 'params_valid': True}})
    out4 = _run(env.client, q4)
    assert out4['passed'] is True
    assert out4['result']['read_only'] is True and out4['result']['executed'] is False

    # 未登记工具 → 明确失败
    q5 = _create(env.client, 'tool', None, {
        'action_id': 'T_ADM02_TOOL_NOPE', 'expect': {'registered': True}})
    out5 = _run(env.client, q5)
    assert out5['passed'] is False and out5['error']['code'] == 'TOOL_NOT_FOUND'


# ── preflight：全部通过才 passed；失败阻断；不改 cfg_active/cfg_release ──

def test_preflight_pass_block_and_no_config_change(env):
    qid = _create(env.client, 'metric', env.count_metric_id, {
        'query': {'period': '2026'}, 'expect': {'value': 12}},
        question='T-ADM02 preflight 指标')
    before_active = _active_rows()
    before_releases = _release_count()
    assert before_active

    r = env.client.post('/api/office/admin/releases/preflight', json={'domains': ['metrics']})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['passed'] is True and body['status'] == 'passed'
    assert body['total'] == 1 and body['passed_count'] == 1
    assert body['failed_count'] == 0 and body['not_configured_count'] == 0
    item = body['items'][0]
    assert item['id'] == qid and item['scope_type'] == 'metric' and item['status'] == 'passed'
    assert item['module_run_id']
    assert item['checks'][0]['expected'] == 12 and item['checks'][0]['actual'] == 12
    assert _active_rows() == before_active
    assert _release_count() == before_releases

    # 失败 → 阻断（不发布、不改 cfg_active/cfg_release），明细可见
    r = env.client.patch('/api/office/admin/acceptance-questions/%d' % qid, json={
        'expected': {'query': {'period': '2026'}, 'expect': {'value': 999}}})
    assert r.status_code == 200, r.text
    r = env.client.post('/api/office/admin/releases/preflight',
                        json={'acceptance_questions': [qid]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['passed'] is False and body['status'] == 'failed'
    assert body['failed_count'] == 1 and body['failed'] == [qid]
    item = body['items'][0]
    assert item['status'] == 'failed'
    assert item['checks'][0]['actual'] == 12 and item['checks'][0]['expected'] == 999
    assert item['module_run_id']
    assert _active_rows() == before_active
    assert _release_count() == before_releases

    # 指定域没有任何验收问题 → 未配置、不通过
    body = env.client.post('/api/office/admin/releases/preflight',
                           json={'domains': ['tools']}).json()
    assert body['passed'] is False and body['status'] == 'not_configured'
    assert body['total'] == 0

    r = env.client.post('/api/office/admin/releases/preflight', json={'domains': ['bogus']})
    assert r.status_code == 400 and r.json()['detail']['code'] == 'BAD_DOMAINS'
    r = env.client.post('/api/office/admin/releases/preflight',
                        json={'acceptance_questions': [99999999]})
    assert r.status_code == 404 and r.json()['detail']['code'] == 'ACCEPTANCE_NOT_FOUND'


# ── preflight：未配置明细、无权限 ────────────────────────────────────────

def test_preflight_not_configured_item_and_permission(env):
    qid = _create(env.client, 'rule', None, {
        'rule_code': 'T_ADM02_RULE_NOPE', 'expect': {'hit': True}},
        question='T-ADM02 未登记规则')
    body = env.client.post('/api/office/admin/releases/preflight',
                           json={'acceptance_questions': [qid]}).json()
    assert body['passed'] is False
    assert body['not_configured_count'] == 1 and body['not_configured'] == [qid]
    assert body['items'][0]['status'] == 'not_configured'
    assert body['items'][0]['error']['code'] == 'RULE_NOT_FOUND'

    env.holder['actor'] = H.FakeActor('adm02_user', role_codes=('user',), is_admin=False,
                                      user_id=2)
    r = env.client.post('/api/office/admin/releases/preflight', json={'domains': ['metrics']})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'FUNCTION_FORBIDDEN'
    r = env.client.post('/api/office/admin/acceptance-questions', json={
        'scope_type': 'metric', 'scope_id': env.count_metric_id,
        'question': 'T-ADM02 无权新建', 'expected': {'value': 12}})
    assert r.status_code == 403
