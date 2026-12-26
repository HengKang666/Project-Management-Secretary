# -*- coding: utf-8 -*-
"""ACT-01 / B06 验收（二）：写操作监管——二次确认、状态关、一次性令牌、幂等、超时、
七关、批量上限、撤回、审计。"""
from __future__ import annotations

import copy
import json

import httpx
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
        self.user_id = 9901


ADMIN = Actor('act01_admin', role='admin', permissions=('search:query', 'system:config'))
USER = Actor('act01_user', role='user')


def _ok(data):
    return 200, json.dumps({'code': 0, 'ok': True, 'msg': '操作成功', 'data': data},
                           ensure_ascii=False)


class FakeBiz:
    """mock 随州业务接口：工单 get/updateStatus、预算 context/preview/submit、act01 测试工具。"""

    def __init__(self):
        self.orders = {
            101: {'id': 101, 'projectName': '三河村1台区改造', 'workStatus': 7},
            102: {'id': 102, 'projectName': '二河村2台区改造', 'workStatus': 7},
        }
        self.calls = []
        self.update_count = 0
        self.apply_count = 0
        self.undo_count = 0
        self.fail_update = False
        self.timeout_mode = None                 # None | saved | lost
        self.revision = 3
        self.stations = [
            {'resultId': 101, 'powerStationId': 1001, 'powerStationName': '甲供电所',
             'budgetAmount': '600000.00', 'occupiedAmount': '0.00', 'availableAmount': '600000.00'},
            {'resultId': 102, 'powerStationId': 1002, 'powerStationName': '乙供电所',
             'budgetAmount': '400000.00', 'occupiedAmount': '0.00', 'availableAmount': '400000.00'},
        ]

    def _context(self, county, year):
        return {'allocationId': 11, 'countyCompanyId': county, 'year': year,
                'revision': self.revision, 'totalBudget': '1000000.00',
                'stations': copy.deepcopy(self.stations)}

    def __call__(self, method, url, *, params=None, token='', timeout=10.0):
        from urllib.parse import parse_qs, urlparse

        parsed = urlparse(url)
        path = parsed.path
        q = dict(params or {})
        if not q and parsed.query:
            q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self.calls.append((method, path, q))
        if path.endswith('/power/workOrder/get'):
            order = self.orders.get(int(q.get('id') or 0))
            if not order:
                return 200, json.dumps({'code': 30002, 'ok': False, 'msg': '工单不存在'},
                                       ensure_ascii=False)
            return _ok(dict(order))
        if path.endswith('/power/workOrder/updateStatus'):
            self.update_count += 1
            wid = int(q.get('id') or 0)
            target = int(q.get('workStatus') or 0)
            if self.fail_update:
                return 200, json.dumps({'code': 10001, 'ok': False, 'msg': '工单不存在'},
                                       ensure_ascii=False)
            if self.timeout_mode in ('saved', 'lost'):
                if self.timeout_mode == 'saved':
                    self.orders[wid]['workStatus'] = target
                raise httpx.ReadTimeout('simulated timeout')
            self.orders[wid]['workStatus'] = target
            return _ok(None)
        if path.endswith('/budgetAdjustment/context'):
            return _ok(self._context(int(q.get('countyCompanyId') or 1),
                                     str(q.get('year') or '2026')))
        if path.endswith('/budgetAdjustment/preview'):
            ctx = self._context(int(q.get('countyCompanyId') or 1), str(q.get('year') or '2026'))
            return _ok({
                'context': ctx, 'reason': q.get('reason') or '', 'transferAmount': '1234.56',
                'items': [
                    {'powerStationId': 1001, 'powerStationName': '甲供电所',
                     'beforeAmount': '600000.00', 'delta': '-1234.56',
                     'afterAmount': '598765.44', 'occupiedAmount': '0.00'},
                    {'powerStationId': 1002, 'powerStationName': '乙供电所',
                     'beforeAmount': '400000.00', 'delta': '1234.56',
                     'afterAmount': '401234.56', 'occupiedAmount': '0.00'},
                ]})
        if path.endswith('/budgetAdjustment/submit'):
            return _ok({'id': 88})
        if path.endswith('/api/act01/apply'):
            self.apply_count += 1
            return _ok({'applied': True, 'value': q.get('v')})
        if path.endswith('/api/act01/undo'):
            self.undo_count += 1
            return _ok({'undone': True, 'value': q.get('v')})
        if path.endswith('/api/act01/echo'):
            return _ok({'echo': q.get('note')})
        raise AssertionError('unexpected call: %s %s' % (method, url))


def _q(sql: str, **params):
    with chat_engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings().all()]


def _clean():
    from app.office import config as office_config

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
        # QA-FIX-03：测试规则 + 它发布的 rules 快照/active 指针
        rel_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM office.cfg_release WHERE domain = 'rules' "
            "AND note = 'act01-rule-gate'")).all()]
        if rel_ids:
            cur = conn.execute(text(
                "SELECT release_id FROM office.cfg_active WHERE domain = 'rules'")).scalar()
            if cur is not None and int(cur) in rel_ids:
                prev = conn.execute(text(
                    "SELECT id FROM office.cfg_release WHERE domain = 'rules' "
                    "AND id <> ALL(:ids) ORDER BY id DESC LIMIT 1"), {'ids': rel_ids}).scalar()
                if prev is None:
                    conn.execute(text("DELETE FROM office.cfg_active WHERE domain = 'rules'"))
                else:
                    conn.execute(text(
                        "UPDATE office.cfg_active SET release_id = :r, updated_at = now() "
                        "WHERE domain = 'rules'"), {'r': int(prev)})
            conn.execute(text("DELETE FROM office.cfg_release WHERE id = ANY(:ids)"),
                         {'ids': rel_ids})
        conn.execute(text("DELETE FROM office.rule_def WHERE code LIKE 'T-QAFIX03-%'"))
        conn.execute(text("DELETE FROM office.config_gap WHERE missing_ref LIKE 'T-QAFIX03-%'"))
    office_config.invalidate()
    office_tools.load_published()
    office_tools.restore_code_builtins()


def _seed_gate_rules(rules):
    """写入并发布 prescreen 规则（发布 rules 域后执行器/草稿才能看到）。"""
    import datetime

    from app.office import config as office_config

    now = datetime.datetime.now().astimezone()
    with chat_engine.begin() as conn:
        for r in rules:
            rid = int(conn.execute(text(
                "INSERT INTO office.rule_def (code, name, kind, scope, owner_login, status) "
                "VALUES (:c, :n, 'prescreen', CAST(:sc AS jsonb), 'act01_admin', 'active') "
                "RETURNING id"), {'c': r['code'], 'n': r.get('name') or r['code'],
                                  'sc': json.dumps(r.get('scope') or {})}).scalar())
            vid = int(conn.execute(text(
                "INSERT INTO office.rule_version "
                "(rule_id, version_no, status, condition, threshold, severity, message_template, "
                " suggestion, basis_clause, trigger, measure_refs, owner_login, confirmed_by, "
                " confirmed_at, published_by, published_at) "
                "VALUES (:r, 1, 'published', CAST(:cond AS jsonb), CAST(:thr AS jsonb), :sev, "
                " :msg, :sug, :clause, '{}'::jsonb, '[]'::jsonb, 'act01_admin', 'act01_admin', "
                " :now, 'act01_admin', :now) RETURNING id"),
                {'r': rid, 'cond': json.dumps(r['condition']),
                 'thr': json.dumps(r.get('threshold') or {}),
                 'sev': r.get('severity') or 'critical',
                 'msg': r.get('message_template') or '', 'sug': r.get('suggestion') or '',
                 'clause': r.get('basis_clause') or '', 'now': now}).scalar())
            conn.execute(text(
                "UPDATE office.rule_def SET current_version_id = :v WHERE id = :r"),
                {'v': vid, 'r': rid})
    office_config.publish_domains(['rules'], 'act01_admin', note='act01-rule-gate')


@pytest.fixture(autouse=True)
def act_env():
    office_init.ensure()
    _clean()
    seeded = office_tools.seed_builtin_tools()
    assert seeded['ok'] is True and not seeded['failed'], seeded
    loaded = office_tools.load_published()
    assert loaded['ok'] is True and not loaded['failed'], loaded
    from app.chat import suizhou_token

    suizhou_token.save(USER.username, 'act01-user-token')
    yield
    suizhou_token.invalidate(USER.username)
    _clean()


@pytest.fixture()
def fake(monkeypatch):
    from app.actions import executor
    from app.core.config import settings

    monkeypatch.setattr(settings, 'suizhou_base_url', 'http://suizhou.test')
    f = FakeBiz()
    monkeypatch.setattr(executor, '_http', f)
    return f


@pytest.fixture()
def holder():
    return {'actor': USER}


@pytest.fixture()
def client(holder):
    from app.actions import api as actions_api
    from app.core.deps import get_current_actor
    from app.office import admin_tools_api

    app = FastAPI()
    app.include_router(actions_api.router, prefix='/api')
    app.include_router(admin_tools_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)


WO = {'id': 101, 'workStatus': 10}


def _draft(client, params=None, action='workorder.update'):
    r = client.post('/api/actions/drafts', json={'action_id': action, 'params': params or WO})
    assert r.status_code == 201, r.text
    return r.json()


def _confirm(client, draft_id, second_ack=True):
    return client.post('/api/actions/drafts/%d/confirm' % draft_id,
                       json={'second_ack': second_ack})


def _last_run(actor='act01_user', action='workorder.update'):
    rows = _q("SELECT * FROM ad_chat.action_run WHERE actor_login = :a AND action_id = :x "
              "ORDER BY id DESC LIMIT 1", a=actor, x=action)
    return rows[0] if rows else None


def _gates(run_id):
    return _q("SELECT gate_no, gate_code, status, detail FROM office.action_gate "
              "WHERE action_run_id = :r ORDER BY gate_no", r=int(run_id))


def _tokens_for_draft(draft_id):
    return _q("SELECT * FROM office.action_token WHERE draft_id = :d ORDER BY id",
              d=int(draft_id))


def test_second_confirm_gates_snapshots_and_audit(client, fake):
    d = _draft(client)
    draft_id = int(d['draft_id'])
    assert d['status'] == 'pending' and d['need_second_confirm'] is True
    assert d['state_hash'] and d['object_type'] == 'work_order'
    assert d['object_id'] == '101' and d['risk_level'] == 'L2'
    assert _tokens_for_draft(draft_id) == []                  # 未二次确认不签发令牌

    r = _confirm(client, draft_id, second_ack=False)
    assert r.status_code == 409, r.text
    assert r.json()['detail']['code'] == 'SECOND_CONFIRM_REQUIRED'
    assert fake.update_count == 0
    assert _tokens_for_draft(draft_id) == []
    assert _last_run() is None                                # 未建执行账本

    ok = _confirm(client, draft_id, second_ack=True)
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body['status'] == 'submitted'
    assert fake.update_count == 1 and fake.orders[101]['workStatus'] == 10

    run = _last_run()
    assert run['status'] == 'success' and run['draft_id'] == draft_id
    assert run['token_id'] and run['object_type'] == 'work_order'
    assert run['object_id'] == '101' and run['before_snapshot']
    assert run['before_snapshot']['workStatus'] == 7

    gates = _gates(run['id'])
    assert [g['gate_no'] for g in gates] == [1, 2, 3, 4, 5, 6, 7]
    assert [g['gate_code'] for g in gates] == [
        'permission', 'current_state', 'rule', 'preview_confirmed',
        'execute', 'result', 'audit']
    assert [g['status'] for g in gates] == [
        'passed', 'passed', 'passed', 'passed', 'passed', 'passed', 'passed']
    # QA-FIX-03：无规则时预览也不阻断（basis/rule_blocked 形状固定）
    assert d['preview']['rule_blocked'] is False
    assert d['preview']['rule_findings'] == []
    assert d['preview']['basis'] == {'rules': [], 'docs': []}

    toks = _tokens_for_draft(draft_id)
    assert len(toks) == 1
    t = toks[0]
    assert t['status'] == 'used' and t['actor_login'] == 'act01_user'
    assert t['action_id'] == 'workorder.update' and t['object_type'] == 'work_order'
    assert t['object_id'] == '101' and t['state_hash'] == d['state_hash']
    assert t['params_hash'] and t['need_second_confirm'] is True
    assert t['second_confirmed_at'] is not None
    span = _q("SELECT extract(epoch FROM expires_at - created_at) AS s "
              "FROM office.action_token WHERE id = :i", i=t['id'])[0]['s']
    assert 595 <= float(span) <= 605

    audits = _q("SELECT action, result, detail FROM audit_log WHERE action = "
                "'action.workOrder.update' AND actor_name = 'act01_user'")
    assert len(audits) == 1 and audits[0]['result'] == 'success'
    detail = audits[0]['detail']
    assert detail['idempotency_key'] == d['request_id']
    assert detail['draft_id'] == draft_id and detail['token_id'] == t['id']
    assert detail['object_type'] == 'work_order' and detail['object_id'] == '101'
    assert detail['state_hash'] == d['state_hash']
    assert detail['function_code'] == 'office.module.action'
    assert detail['policy_id'] is not None                    # 命中 seeded all 策略
    assert detail['before_snapshot'] and 'workStatus' in detail['before_snapshot']


def test_state_changed_409_keeps_pending_and_does_not_write(client, fake):
    d = _draft(client)
    draft_id = int(d['draft_id'])
    fake.orders[101]['workStatus'] = 6                        # 预览后被人改了状态
    r = _confirm(client, draft_id, second_ack=True)
    assert r.status_code == 409, r.text
    assert r.json()['detail']['code'] == 'STATE_CHANGED'
    assert fake.update_count == 0
    assert client.get('/api/actions/drafts/%d' % draft_id).json()['status'] == 'pending'
    assert _tokens_for_draft(draft_id) == []                  # 状态关失败不签发令牌
    assert _last_run() is None
    assert [c[1].rsplit('/', 1)[-1] for c in fake.calls][-1] == 'get'

    # 状态回到预览时 → 可以正常确认（草稿未丢）
    fake.orders[101]['workStatus'] = 7
    ok = _confirm(client, draft_id, second_ack=True)
    assert ok.status_code == 200, ok.text
    assert ok.json()['status'] == 'submitted' and fake.update_count == 1


def test_token_one_time_used_expired_params_and_replay(client, holder, fake):
    # 两步：签发→执行
    c = client.post('/api/actions/workorder.update/confirm',
                    json={'params': {'id': 102, 'workStatus': 10}, 'second_ack': True})
    assert c.status_code == 200, c.text
    tok = c.json()
    assert tok['expires_in'] == 600 and tok['need_second_confirm'] is True
    body = {'params': {'id': 102, 'workStatus': 10}, 'confirm_token': tok['confirm_token'],
            'idempotency_key': 'act01-token-1'}
    first = client.post('/api/actions/workorder.update/execute', json=body)
    assert first.status_code == 200, first.text
    assert first.json()['status'] == 'success' and fake.update_count == 1

    # 同令牌 + 同幂等键 → 重放首次结果（deduped），不调业务
    again = client.post('/api/actions/workorder.update/execute', json=body)
    assert again.status_code == 200, again.text
    assert again.json()['deduped'] is True
    assert again.json()['run_id'] == first.json()['run_id']
    assert fake.update_count == 1

    # 同令牌 + 换幂等键 → CONFIRM_USED；审计 token.replay
    other_key = {'params': {'id': 102, 'workStatus': 10},
                 'confirm_token': tok['confirm_token'],
                 'idempotency_key': 'act01-token-2'}
    used = client.post('/api/actions/workorder.update/execute', json=other_key)
    assert used.status_code == 409, used.text
    assert used.json()['detail']['code'] == 'CONFIRM_USED'
    assert fake.update_count == 1
    assert _q("SELECT action FROM audit_log WHERE action = 'token.replay' "
              "AND actor_name = 'act01_user'")

    # 改参数 → CONFIRM_INVALID（参数 hash 绑定）
    c2 = client.post('/api/actions/workorder.update/confirm',
                     json={'params': {'id': 102, 'workStatus': 10}, 'second_ack': True})
    tok2 = c2.json()['confirm_token']
    bad = client.post('/api/actions/workorder.update/execute', json={
        'params': {'id': 102, 'workStatus': 3}, 'confirm_token': tok2,
        'idempotency_key': 'act01-token-3'})
    assert bad.status_code == 409 and bad.json()['detail']['code'] == 'CONFIRM_INVALID'
    assert fake.update_count == 1

    # 过期 → CONFIRM_EXPIRED；审计 token.invalid
    jti = c2.json()['jti']
    with chat_engine.begin() as conn:
        conn.execute(text("UPDATE office.action_token SET expires_at = now() - "
                          "interval '1 minute' WHERE jti = CAST(:j AS uuid)"), {'j': jti})
    old = client.post('/api/actions/workorder.update/execute', json={
        'params': {'id': 102, 'workStatus': 10}, 'confirm_token': tok2,
        'idempotency_key': 'act01-token-4'})
    assert old.status_code == 409 and old.json()['detail']['code'] == 'CONFIRM_EXPIRED'
    assert fake.update_count == 1
    assert _q("SELECT action FROM audit_log WHERE action = 'token.invalid' "
              "AND actor_name = 'act01_user'")

    # 别人拿这个令牌（未过期新令牌）→ CONFIRM_INVALID（身份绑定）
    other = Actor('act01_other', role='user')
    c3 = client.post('/api/actions/workorder.update/confirm',
                     json={'params': {'id': 102, 'workStatus': 10}, 'second_ack': True})
    tok3 = c3.json()['confirm_token']
    holder['actor'] = other
    try:
        stolen = client.post('/api/actions/workorder.update/execute', json={
            'params': {'id': 102, 'workStatus': 10}, 'confirm_token': tok3,
            'idempotency_key': 'act01-token-5'})
    finally:
        holder['actor'] = USER
    assert stolen.status_code == 409, stolen.text
    assert stolen.json()['detail']['code'] == 'CONFIRM_INVALID'
    assert fake.update_count == 1


def test_business_failure_gates_failed_and_no_retry(client, fake):
    d = _draft(client)
    draft_id = int(d['draft_id'])
    fake.fail_update = True
    r = _confirm(client, draft_id, second_ack=True)
    assert r.status_code == 422, r.text
    detail = r.json()['detail']
    assert detail['code'] == 'ACTION_FAILED' and '工单不存在' in detail['message']
    assert fake.update_count == 1
    got = client.get('/api/actions/drafts/%d' % draft_id).json()
    assert got['status'] == 'failed' and '工单不存在' in got['error']
    run = _last_run()
    assert run['status'] == 'failed'
    gates = _gates(run['id'])
    assert len(gates) == 7
    assert gates[3]['status'] == 'passed'               # gate4 preview_confirmed
    assert gates[4]['status'] == 'passed'               # gate5 execute（业务调用完成）
    assert gates[5]['status'] == 'failed'               # gate6 result（业务失败）
    audits = _q("SELECT result FROM audit_log WHERE action = 'action.workOrder.update' "
                "AND actor_name = 'act01_user'")
    assert [a['result'] for a in audits] == ['failed']
    # 再确认同一草稿：幂等重放失败结果，不重新调业务
    again = _confirm(client, draft_id, second_ack=True)
    assert again.status_code == 422
    assert fake.update_count == 1


def test_timeout_unknown_reconciles_failed_gate_and_recovers_without_retry(client, fake):
    fake.timeout_mode = 'lost'
    d = _draft(client)
    draft_id = int(d['draft_id'])
    r = _confirm(client, draft_id, second_ack=True)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['status'] == 'unknown' and out['reconcile']['found'] is True
    assert out['reconcile']['ok'] is False
    assert fake.update_count == 1
    run = _last_run()
    assert run['status'] == 'unknown' and fake.orders[101]['workStatus'] == 7
    gates = _gates(run['id'])
    assert [g['status'] for g in gates] == [
        'passed', 'passed', 'passed', 'passed', 'failed', 'warned', 'passed']
    audits = _q("SELECT result FROM audit_log WHERE action = 'action.workOrder.update' "
                "AND actor_name = 'act01_user'")
    assert [a['result'] for a in audits] == ['unknown']
    assert sum(1 for c in fake.calls if c[1].endswith('/updateStatus')) == 1

    # 业务其实已生效（或人工确认已改到位）→ 再确认只重放 unknown + 对账，不重发写
    fake.timeout_mode = None
    fake.orders[101]['workStatus'] = 10
    again = _confirm(client, draft_id, second_ack=True)
    assert again.status_code == 200, again.text
    out2 = again.json()
    assert out2['status'] == 'submitted'
    assert out2['reconcile']['found'] is True and out2['reconcile']['ok'] is True
    assert fake.update_count == 1
    run2 = _last_run()
    assert run2['id'] == run['id'] and run2['status'] == 'unknown'
    assert _gates(run2['id'])[-2]['status'] == 'warned'


def _make_orders(fake, ids):
    for i in ids:
        fake.orders[i] = {'id': i, 'projectName': '批量工单%s' % i, 'workStatus': 7}


def _tool_body(action_id, *, path, reversible=False, undo_tool_code=''):
    return {
        'action_id': action_id, 'title': action_id + ' 测试', 'system': 'suizhou',
        'kind': 'write', 'risk': 'L1', 'need_confirm': True,
        'http': {'method': 'POST', 'path': path},
        'params_schema': {'type': 'object', 'properties': {
            'v': {'type': 'string'}, 'id': {'type': 'integer'}, 'note': {'type': 'string'}}},
        'timeout_s': 5, 'idempotency': 'idempotency_key',
        'permission_code': 'search:query', 'function_code': 'office.module.action',
        'audit_code': 'action.' + action_id, 'reversible': reversible,
        'undo_tool_code': undo_tool_code, 'status': 'active', 'enabled': True,
    }


def test_single_request_batch_limit_20(client, fake):
    items = [{'powerStationId': 1001, 'delta': '1.00'}] * 21
    r = client.post('/api/actions/drafts', json={
        'action_id': 'budget.adjustment.submit',
        'params': {'countyCompanyId': 4, 'year': '2026', 'reason': '批量上限测试',
                   'items': items}})
    assert r.status_code == 400, r.text
    assert r.json()['detail']['code'] == 'BATCH_TOO_LARGE'
    assert not any(c[1].endswith('/budgetAdjustment/preview') for c in fake.calls)
    assert not any(c[1].endswith('/budgetAdjustment/submit') for c in fake.calls)


def test_batch_confirm_limit_policy_second_ack_and_audit(client, holder, fake):
    _make_orders(fake, (201, 202, 203))
    d1 = _draft(client, {'id': 201, 'workStatus': 10})
    d2 = _draft(client, {'id': 202, 'workStatus': 10})
    ids = [int(d1['draft_id']), int(d2['draft_id'])]

    # 缺 second_ack → 409，整批不执行
    r = client.post('/api/actions/drafts/batch-confirm',
                    json={'draft_ids': ids, 'second_ack': False})
    assert r.status_code == 409, r.text
    assert r.json()['detail']['code'] == 'SECOND_CONFIRM_REQUIRED'
    assert fake.update_count == 0

    # 工具策略把 user 的批量上限收到 1 → 400，整批不执行
    holder['actor'] = ADMIN
    wu = next(x for x in client.get('/api/office/admin/tools').json()['items']
              if x['action_id'] == 'workorder.update')
    pr = client.post('/api/office/admin/tools/%d/policies' % wu['id'],
                     json={'subject_type': 'user', 'subject_value': 'act01_user',
                           'allow': True, 'max_batch': 1})
    assert pr.status_code == 200, pr.text
    holder['actor'] = USER
    big = client.post('/api/actions/drafts/batch-confirm',
                      json={'draft_ids': ids, 'second_ack': True})
    assert big.status_code == 400, big.text
    assert big.json()['detail']['code'] == 'BATCH_TOO_LARGE'
    assert fake.update_count == 0

    # 恢复 20 → 两条成功；审计 action.batch
    holder['actor'] = ADMIN
    pid = next(p['id'] for p in client.get(
        '/api/office/admin/tools/%d/policies' % wu['id']).json()['items']
        if p['subject_type'] == 'user')
    assert client.patch('/api/office/admin/tools/%d/policies/%d' % (wu['id'], pid),
                        json={'max_batch': 20}).status_code == 200
    holder['actor'] = USER
    ok = client.post('/api/actions/drafts/batch-confirm',
                     json={'draft_ids': ids, 'second_ack': True})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body['total'] == 2 and body['succeeded'] == 2 and body['failed'] == 0
    assert fake.update_count == 2
    assert fake.orders[201]['workStatus'] == 10 and fake.orders[202]['workStatus'] == 10
    batch_audit = _q("SELECT result, detail FROM audit_log WHERE action = 'action.batch' "
                     "AND actor_name = 'act01_user' ORDER BY id DESC LIMIT 1")
    assert batch_audit and batch_audit[0]['result'] == 'success'
    assert batch_audit[0]['detail']['total'] == 2
    assert batch_audit[0]['detail']['succeeded'] == 2

    # 全局硬上限 20：21 条直接 400，整批不执行
    more = list(range(301, 322))
    _make_orders(fake, more)
    many = [int(_draft(client, {'id': i, 'workStatus': 10})['draft_id']) for i in more]
    before_updates = fake.update_count
    too_many = client.post('/api/actions/drafts/batch-confirm',
                           json={'draft_ids': many, 'second_ack': True})
    assert too_many.status_code == 400, too_many.text
    assert too_many.json()['detail']['code'] == 'BATCH_TOO_LARGE'
    assert fake.update_count == before_updates
    assert all(client.get('/api/actions/drafts/%d' % i).json()['status'] == 'pending'
               for i in many)


def test_undo_reversible_tool_gates_and_audit(client, holder, fake):
    holder['actor'] = ADMIN
    a = client.post('/api/office/admin/tools',
                    json=_tool_body('act01.reversible', path='/api/act01/apply',
                                    reversible=True, undo_tool_code='act01.undo'))
    assert a.status_code == 200, a.text
    b = client.post('/api/office/admin/tools',
                    json=_tool_body('act01.undo', path='/api/act01/undo'))
    assert b.status_code == 200, b.text

    holder['actor'] = USER
    d = client.post('/api/actions/drafts',
                    json={'action_id': 'act01.reversible', 'params': {'v': 'abc'}})
    assert d.status_code == 201, d.text
    draft = d.json()
    assert draft['need_second_confirm'] is False
    assert draft['card']['reversible'] is True
    did = int(draft['draft_id'])
    c = _confirm(client, did, second_ack=False)
    assert c.status_code == 200, c.text
    assert c.json()['status'] == 'submitted' and fake.apply_count == 1
    run = _last_run(action='act01.reversible')
    assert run['status'] == 'success' and run['after_snapshot'] == {
        'applied': True, 'value': 'abc'}
    assert len(_gates(run['id'])) == 7

    u = client.post('/api/actions/drafts/%d/undo' % did)
    assert u.status_code == 200, u.text
    ub = u.json()
    assert ub['status'] == 'undone' and ub['action_id'] == 'act01.undo'
    assert fake.undo_count == 1
    urun = _last_run(action='act01.undo')
    assert urun['status'] == 'success'
    assert urun['after_snapshot'] == {'undone': True, 'value': 'abc'}
    assert len(_gates(urun['id'])) == 7
    assert _q("SELECT action FROM audit_log WHERE action = 'action.act01.undo' "
              "AND actor_name = 'act01_user'")
    assert _q("SELECT action FROM audit_log WHERE action = 'action.undo' "
              "AND actor_name = 'act01_user'")

    # 重复撤回：幂等键命中首次结果，不再调撤回接口
    u2 = client.post('/api/actions/drafts/%d/undo' % did)
    assert u2.status_code == 200, u2.text
    assert fake.undo_count == 1

    # 不可撤销的工单动作 → 409 UNDO_NOT_AVAILABLE
    wd = _draft(client)
    assert _confirm(client, int(wd['draft_id']), second_ack=True).status_code == 200
    nu = client.post('/api/actions/drafts/%d/undo' % int(wd['draft_id']))
    assert nu.status_code == 409, nu.text
    assert nu.json()['detail']['code'] == 'UNDO_NOT_AVAILABLE'


def test_rule_gate_preview_blocks_confirm_409_and_business_unchanged(client, fake):
    # QA-FIX-03 P1-1：prescreen 规则按 object_type 匹配；命中即预览阻断 + 确认 409 不提交
    _seed_gate_rules([
        {'code': 'T-QAFIX03-WO-BLOCK', 'name': '工单目标状态阻断',
         'scope': {'object_type': 'wo'},
         'condition': {'all': [{'field': 'workStatus', 'op': '>=', 'value': 10}]},
         'threshold': {'workStatus': 10}, 'severity': 'critical',
         'message_template': '目标状态 {actual} 命中阻断规则 {rule_code}',
         'suggestion': '请改为施工中或待验收', 'basis_clause': '第 3.1 条 验收前状态校验'},
        {'code': 'T-QAFIX03-BUDGET-ONLY', 'name': '预算专用规则（不匹配工单）',
         'scope': {'object_type': 'budget_adjustment'},
         'condition': {'all': [{'field': 'workStatus', 'op': '>=', 'value': 0}]},
         'severity': 'critical', 'message_template': '预算专属',
         'basis_clause': '预算条款'},
    ])
    d = _draft(client, {'id': 101, 'workStatus': 10})
    draft_id = int(d['draft_id'])
    pv = d['preview']
    assert pv['rule_blocked'] is True and pv['rule_status'] == 'ok'
    finding_codes = [f['rule_code'] for f in pv['rule_findings']]
    assert finding_codes == ['T-QAFIX03-WO-BLOCK'], finding_codes
    assert any('T-QAFIX03-WO-BLOCK' in x and '阈值' in x and '第 3.1 条' in x
               for x in pv['basis']['rules']), pv['basis']
    assert pv['basis']['docs'] and any('第 3.1 条' in x for x in pv['basis']['docs'])
    assert d['card']['rule_blocked'] is True
    assert fake.update_count == 0 and fake.orders[101]['workStatus'] == 7

    # 确认：执行器第 3 关重新求值 → 409 WRITE_BLOCKED_BY_RULE，业务不变
    r = _confirm(client, draft_id, second_ack=True)
    assert r.status_code == 409, r.text
    detail = r.json()['detail']
    assert detail['code'] == 'WRITE_BLOCKED_BY_RULE'
    assert detail['rule_blocked'] is True
    assert any(f['rule_code'] == 'T-QAFIX03-WO-BLOCK'
               for f in detail['rule_findings'])
    assert fake.update_count == 0
    assert fake.orders[101]['workStatus'] == 7
    assert client.get('/api/actions/drafts/%d' % draft_id).json()['status'] == 'pending'
    run = _last_run()
    assert run['status'] == 'failed' and run['error'] == 'WRITE_BLOCKED_BY_RULE'
    gates = _gates(run['id'])
    assert [g['status'] for g in gates] == [
        'passed', 'passed', 'failed', 'passed', 'skipped', 'skipped', 'passed']
    assert gates[2]['gate_code'] == 'rule'
    gd = gates[2]['detail']
    assert gd['blocked'] is True and gd['object_type'] == 'work_order'
    assert any(f['rule_code'] == 'T-QAFIX03-WO-BLOCK' for f in gd['findings'])

    # 未命中规则的草稿不阻断，确认正常提交（业务调用 1 次）
    d2 = _draft(client, {'id': 102, 'workStatus': 6})
    pv2 = d2['preview']
    assert pv2['rule_blocked'] is False and pv2['rule_findings'] == []
    # 非匹配 object_type 的预算规则不参与工单求值
    checked_codes = [c.get('rule_code') for c in (pv2.get('rule_checked') or [])]
    assert 'T-QAFIX03-WO-BLOCK' in checked_codes
    assert 'T-QAFIX03-BUDGET-ONLY' not in checked_codes
    ok = _confirm(client, int(d2['draft_id']), second_ack=True)
    assert ok.status_code == 200, ok.text
    assert ok.json()['status'] == 'submitted' and fake.update_count == 1
    assert fake.orders[102]['workStatus'] == 6
    run2 = _last_run()
    assert run2['status'] == 'success'
    gates2 = _gates(run2['id'])
    assert gates2[2]['gate_code'] == 'rule' and gates2[2]['status'] == 'passed'
    assert gates2[2]['detail']['blocked'] is False
