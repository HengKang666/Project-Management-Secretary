# -*- coding: utf-8 -*-
"""ADM-01（B11）管理后台：意图路由 CRUD/发布、审计/回放、运行列表、配置缺口、汇总、异常告警。"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import text

import _adm01 as H
from app.core.database import chat_engine
from app.office import intent as office_intent

ADMIN = H.Actor('adm01_admin', 8951, is_admin=True, role='admin')
USER = H.Actor('adm01_user', 8952)
OWNER = H.Actor('adm01_owner', 8951)


@pytest.fixture(autouse=True)
def env():
    H.clean()
    H.seed()
    yield
    H.clean()


@pytest.fixture()
def holder():
    return {'actor': ADMIN}


@pytest.fixture()
def client(holder):
    return H.make_client(holder)


def _count(sql, params=None):
    with chat_engine.connect() as conn:
        return int(conn.execute(text(sql), params or {}).scalar() or 0)


# ── 1) 意图路由配置 ─────────────────────────────────────────────────────

def test_intent_rules_crud_validation_publish_and_seed_kept(client, holder):
    with chat_engine.connect() as conn:
        codes = {r[0] for r in conn.execute(text(
            'SELECT code FROM office.intent_rule')).all()}
    assert set(office_intent.DEFAULT_CODES) <= codes
    seeds_before = _count("SELECT count(*) FROM office.intent_rule WHERE code = ANY(:c)",
                          {'c': list(office_intent.DEFAULT_CODES)})
    assert seeds_before == len(office_intent.DEFAULT_CODES)

    r = client.get('/api/office/admin/intent-rules')
    assert r.status_code == 200, r.text
    assert r.json()['total'] >= len(office_intent.DEFAULT_CODES)
    assert any(x['code'] == 'RT-TASK' for x in r.json()['items'])

    # 校验：路由码/模块/优先级/槽位/关键词
    bad = [
        {'code': 'T-ADM01-BAD1', 'intent_code': 'not.a.route'},
        {'code': 'T-ADM01-BAD2', 'intent_code': 'kb.ask', 'priority': -1},
        {'code': 'T-ADM01-BAD3', 'intent_code': 'kb.ask', 'required_slots': ['nope']},
        {'code': 'T-ADM01-BAD4', 'intent_code': 'kb.ask',
         'keywords': [{'word': 'x', 'weight': 0}]},
        {'code': 'T-ADM01-BAD5', 'intent_code': 'kb.ask',
         'slot_spec': {'action_map': ['not', 'dict']}},
        {'code': 'bad code!', 'intent_code': 'kb.ask'},
    ]
    for body in bad:
        rb = client.post('/api/office/admin/intent-rules', json=body)
        assert rb.status_code == 400, (body, rb.text)
        assert rb.json()['detail']['code'] == 'BAD_INTENT_RULE'

    body = {
        'code': 'T-ADM01-ROUTE', 'name': '测试路由', 'intent_code': 'kb.ask',
        'module': 'kb', 'examples': ['专线路由问一下'], 'keywords': [{'word': '专线路由', 'weight': 5}],
        'required_slots': [], 'slot_spec': {}, 'capabilities': ['kb_search'],
        'priority': 140, 'enabled': True, 'config': {}}
    r = client.post('/api/office/admin/intent-rules', json=body)
    assert r.status_code == 200, r.text
    rule = r.json()
    assert rule['id'] and rule['code'] == 'T-ADM01-ROUTE' and rule['version_no'] == 1
    assert rule['enabled'] is True and rule['priority'] == 140
    assert rule['release']['batch_id'] and rule['release']['releases']
    rid = int(rule['id'])
    # 保存后路由生效 + routes 域快照/指针 + 审计
    routed = office_intent.route('专线路由', ADMIN)
    assert routed['intent_rule_code'] == 'T-ADM01-ROUTE' and routed['intent_code'] == 'kb.ask'
    with chat_engine.connect() as conn:
        latest = conn.execute(text(
            "SELECT snapshot, batch_id FROM office.cfg_release WHERE domain = 'routes' "
            'ORDER BY id DESC LIMIT 1')).mappings().one()
        snap = latest['snapshot'] if isinstance(latest['snapshot'], dict) else json.loads(
            latest['snapshot'])
        assert any(x.get('code') == 'T-ADM01-ROUTE' for x in snap.get('intent_rules') or [])
        active_rel = conn.execute(text(
            "SELECT release_id FROM office.cfg_active WHERE domain = 'routes'")).scalar()
        assert str(active_rel) in [str(x.get('release_id')) for x in rule['release']['releases']]
    assert _count(
        "SELECT count(*) FROM base.audit_log WHERE action = 'intent_rule.create' "
        "AND resource_name = 'T-ADM01-ROUTE' AND actor_name = 'adm01_admin'") == 1

    # 重复 code / 非管理员
    dup = client.post('/api/office/admin/intent-rules', json=body)
    assert dup.status_code == 409 and dup.json()['detail']['code'] == 'INTENT_RULE_EXISTS'
    holder['actor'] = USER
    assert client.get('/api/office/admin/intent-rules').status_code == 403
    assert client.post('/api/office/admin/intent-rules', json=body).status_code == 403
    holder['actor'] = ADMIN

    # PATCH：version+1、发布、生效
    p = client.patch('/api/office/admin/intent-rules/%d' % rid,
                     json={'priority': 150, 'name': '测试路由2'})
    assert p.status_code == 200, p.text
    up = p.json()
    assert up['version_no'] == 2 and up['priority'] == 150 and up['name'] == '测试路由2'
    assert _count(
        "SELECT count(*) FROM base.audit_log WHERE action = 'intent_rule.update' "
        "AND resource_name = 'T-ADM01-ROUTE' AND actor_name = 'adm01_admin'") == 1
    assert _count(
        "SELECT count(*) FROM office.cfg_release WHERE domain = 'routes' "
        "AND note = 'intent_rule.update T-ADM01-ROUTE'") == 1
    # 非法 PATCH 不改库
    badp = client.patch('/api/office/admin/intent-rules/%d' % rid,
                        json={'required_slots': ['not_a_slot']})
    assert badp.status_code == 400
    with chat_engine.connect() as conn:
        assert conn.execute(text('SELECT version_no FROM office.intent_rule WHERE id = :i'),
                           {'i': rid}).scalar() == 2
    assert client.patch('/api/office/admin/intent-rules/99999999',
                        json={'priority': 1}).status_code == 404

    # 详情
    g = client.get('/api/office/admin/intent-rules/%d' % rid)
    assert g.status_code == 200 and g.json()['code'] == 'T-ADM01-ROUTE'

    # DELETE：路由失效、rows 删除、发布/审计；默认种子保持
    d = client.delete('/api/office/admin/intent-rules/%d' % rid)
    assert d.status_code == 200 and d.json()['ok'] is True
    assert client.get('/api/office/admin/intent-rules/%d' % rid).status_code == 404
    t = office_intent.route('专线路由', ADMIN)
    assert t.get('intent_rule_code') != 'T-ADM01-ROUTE'
    assert _count(
        "SELECT count(*) FROM base.audit_log WHERE action = 'intent_rule.delete' "
        "AND resource_name = 'T-ADM01-ROUTE'") == 1
    assert _count("SELECT count(*) FROM office.intent_rule WHERE code = ANY(:c)",
                  {'c': list(office_intent.DEFAULT_CODES)}) == len(
        office_intent.DEFAULT_CODES)


# ── 2) 审计联合 action_run/action_gate/audit_log ─────────────────────────

def test_admin_audit_merge_filters_gates_and_permissions(client, holder):
    r1 = H.insert_action_run(actor_login='adm01_actor', action_id='T-ADM01-ACT',
                             status='failed', error='ACTION_FORBIDDEN',
                             object_type='work_order', object_id='101',
                             params={'id': 101}, draft_id=77)
    H.insert_gate(r1, 1, 'permission', 'passed', {})
    H.insert_gate(r1, 6, 'result', 'failed', {'message': '无权限'})
    r2 = H.insert_action_run(actor_login='adm01_other', action_id='T-ADM01-ACT2',
                             status='success', object_type='budget_adjustment',
                             object_id='2:2026', created_at='2026-01-02T10:00:00+08:00')
    a1 = H.insert_audit(actor='adm01_actor', action='config.publish', result='success',
                        resource_type='office_cfg_release', resource_id=999,
                        resource_name='T-ADM01-BATCH', detail={'domains': ['routes']})
    a2 = H.insert_audit(actor='adm01_other', action='intent_rule.update', result='failed',
                        resource_type='office_intent_rule', resource_id=998,
                        resource_name='T-ADM01-R',
                        created_at='2026-01-02T11:00:00+08:00')

    r = client.get('/api/office/admin/audit', params={'login': 'adm01_actor'})
    assert r.status_code == 200, r.text
    allr = client.get('/api/office/admin/audit')
    assert allr.status_code == 200, allr.text
    body = allr.json()
    assert body['total'] >= 4 and body['counts']['action_run'] >= 2
    assert body['counts']['audit_log'] >= 2
    srcs = {x['source'] for x in body['items']}
    assert {'action_run', 'audit_log'} <= srcs
    it1 = next(x for x in body['items'] if x['source'] == 'action_run' and x['id'] == r1)
    assert it1['status'] == 'failed' and it1['error'] == 'ACTION_FORBIDDEN'
    assert it1['object_type'] == 'work_order' and it1['object_id'] == '101'
    assert it1['draft_id'] == 77 and len(it1['gates']) == 2
    assert [g['gate_no'] for g in it1['gates']] == [1, 6]
    ash = next(x for x in body['items'] if x['source'] == 'audit_log' and x['id'] == a1)
    assert ash['action'] == 'config.publish' and ash['detail']['domains'] == ['routes']

    # 按人
    fl = client.get('/api/office/admin/audit', params={'login': 'adm01_actor'}).json()
    assert fl['total'] == 2 and all(x['actor'] == 'adm01_actor' for x in fl['items'])
    # 按动作（动作码包含匹配，audit 用完整 action）
    fa = client.get('/api/office/admin/audit', params={
        'source': 'audit_log', 'action': 'config.publish'}).json()
    assert fa['total'] == 1 and fa['items'][0]['id'] == a1
    # 按对象
    fo = client.get('/api/office/admin/audit', params={'object': '101'}).json()
    assert fo['total'] == 1 and fo['items'][0]['id'] == r1
    fot = client.get('/api/office/admin/audit', params={
        'object_type': 'budget_adjustment'}).json()
    assert fot['total'] == 1 and fot['items'][0]['id'] == r2
    # 按状态
    fs = client.get('/api/office/admin/audit', params={'status': 'failed'}).json()
    ids = {(x['source'], x['id']) for x in fs['items']}
    assert ('action_run', r1) in ids and ('audit_log', a2) in ids
    # 按时间
    ft = client.get('/api/office/admin/audit', params={
        'from': '2026-01-01', 'to': '2026-01-03'}).json()
    assert ft['total'] == 2
    assert {(x['source'], x['id']) for x in ft['items']} == {('action_run', r2),
                                                            ('audit_log', a2)}
    # 分页
    pg = client.get('/api/office/admin/audit', params={'limit': 1, 'offset': 1}).json()
    assert pg['total'] == body['total'] and len(pg['items']) == 1
    # 非法参数 / 权限
    assert client.get('/api/office/admin/audit', params={'source': 'x'}).status_code == 400
    assert client.get('/api/office/admin/audit', params={'from': 'bad'}).status_code == 400
    holder['actor'] = USER
    assert client.get('/api/office/admin/audit').status_code == 403
    holder['actor'] = ADMIN


# ── 3) 管理运行列表 + 本人/管理员回放 ──────────────────────────────────

def test_admin_runs_and_replay_permissions(client, holder):
    H.insert_user(8991, 'adm01_login', 'user')
    run1 = H.insert_run(
        user_id=8991, status='done', intent_code='data.query',
        route_trace={'route_code': 'data.query', 'intent_code': 'data.query',
                     'intent_rule_code': 'RT-DATA-QUERY', 'confidence': 0.9,
                     'matched_by': 'rule', 'module': 'data'},
        answer_snapshot={'answer_text': 'T-ADM01 回答', 'citations': [{'seq': 1}],
                         'guard': 'ok', 'unsure': False})
    run2 = H.insert_run(
        user_id=8951, status='failed', intent_code='writing',
        route_trace={'route_code': 'writing', 'intent_code': 'writing', 'module': 'writing'},
        answer_snapshot={'answer_text': '旧回答'}, created_at='2026-01-02T10:00:00+08:00')
    r = client.get('/api/office/admin/runs')
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['total'] >= 2
    it = next(x for x in body['items'] if x['id'] == run1)
    assert it['intent_code'] == 'data.query' and it['route']['intent_rule_code'] == 'RT-DATA-QUERY'
    assert it['route']['module'] == 'data' and it['answer_text'] == 'T-ADM01 回答'
    assert it['citations_count'] == 1 and it['guard'] == 'ok'
    # 筛选：人（adm01_login）/路由/模块/状态/q/时间/分页
    assert client.get('/api/office/admin/runs', params={'login': 'adm01_login'}).json()[
        'total'] == 1
    ic = client.get('/api/office/admin/runs', params={'intent_code': 'writing'}).json()
    assert ic['total'] == 1 and ic['items'][0]['id'] == run2
    mod = client.get('/api/office/admin/runs', params={'module': 'data'}).json()
    assert mod['total'] == 1 and mod['items'][0]['id'] == run1
    st = client.get('/api/office/admin/runs', params={'status': 'failed'}).json()
    assert st['total'] == 1 and st['items'][0]['id'] == run2
    q = client.get('/api/office/admin/runs', params={'q': 'T-ADM01 回答'}).json()
    assert q['total'] == 1 and q['items'][0]['id'] == run1
    tm = client.get('/api/office/admin/runs', params={
        'from': '2026-01-01', 'to': '2026-01-03'}).json()
    assert tm['total'] == 1 and tm['items'][0]['id'] == run2
    pg = client.get('/api/office/admin/runs', params={'limit': 1, 'offset': 1}).json()
    assert pg['total'] == body['total'] and len(pg['items']) == 1
    # run 回放：本人/管理员可看，他人 403；非管理员不能看管理运行列表
    holder['actor'] = OWNER
    d = client.get('/api/office/runs/%s' % run2)
    assert d.status_code == 200, d.text
    assert d.json()['route_trace']['module'] == 'writing'
    rp = client.get('/api/office/runs/%s/replay' % run2)
    assert rp.status_code == 200 and rp.json()['replay'] is True
    assert client.get('/api/office/admin/runs').status_code == 403
    holder['actor'] = H.Actor('adm01_other', 8953)
    bad = client.get('/api/office/runs/%s/replay' % run2)
    assert bad.status_code == 403 and bad.json()['detail']['code'] == 'NOT_RUN_OWNER'
    holder['actor'] = ADMIN
    assert client.get('/api/office/runs/%s' % run1).status_code == 200
    assert client.get('/api/office/runs/%s/replay' % run1).json()['route_trace'][
        'intent_rule_code'] == 'RT-DATA-QUERY'
    assert client.get('/api/office/runs/%s' % run2).status_code == 200


# ── 4) 配置缺口 ─────────────────────────────────────────────────────────

def test_config_gaps_list_filter_claim_resolve_ignore_audit(client, holder):
    g1 = H.insert_gap(user_login='adm01_user', kind='metric', ref='T-ADM01-METRIC')
    g2 = H.insert_gap(user_login='adm01_user', kind='doc', ref='T-ADM01-DOC',
                      question='T-ADM01 没查到的文档')
    listr = client.get('/api/office/admin/config-gaps').json()
    assert listr['total'] == 2
    assert listr['counts']['open'] == 2 and listr['counts']['by_kind'].get('metric') == 1
    assert client.get('/api/office/admin/config-gaps', params={'status': 'open'}).json()[
        'total'] == 2
    assert client.get('/api/office/admin/config-gaps', params={'kind': 'metric'}).json()[
        'total'] == 1
    assert client.get('/api/office/admin/config-gaps', params={'q': 'T-ADM01-DOC'}).json()[
        'total'] == 1
    assert client.get('/api/office/admin/config-gaps',
                      params={'status': 'bad'}).status_code == 400
    assert client.get('/api/office/admin/config-gaps',
                      params={'kind': 'bad'}).status_code == 400
    assert client.get('/api/office/admin/config-gaps',
                      params={'limit': 1, 'offset': 1}).json()['total'] == 2

    # 认领（resolved_by=操作人、status 仍 open、claimed_by 可见）
    c = client.patch('/api/office/admin/config-gaps/%d' % g1, json={'claim': True})
    assert c.status_code == 200, c.text
    cb = c.json()
    assert cb['status'] == 'open' and cb['resolved_by'] == 'adm01_admin'
    assert cb.get('claimed_by') == 'adm01_admin' and cb['resolved_at'] is None
    # claimed 别名
    c2 = client.patch('/api/office/admin/config-gaps/%d' % g1, json={'status': 'claimed'})
    assert c2.status_code == 200 and c2.json()['status'] == 'open'
    # resolved
    rr = client.patch('/api/office/admin/config-gaps/%d' % g1, json={'status': 'resolved'})
    assert rr.status_code == 200 and rr.json()['status'] == 'resolved'
    assert rr.json()['resolved_at'] and rr.json()['resolved_by'] == 'adm01_admin'
    # ignored
    ig = client.patch('/api/office/admin/config-gaps/%d' % g2, json={'status': 'ignored'})
    assert ig.status_code == 200 and ig.json()['status'] == 'ignored'
    # reopen
    op = client.patch('/api/office/admin/config-gaps/%d' % g2, json={'status': 'open'})
    assert op.status_code == 200 and op.json()['status'] == 'open'
    assert op.json()['resolved_by'] == '' and op.json()['resolved_at'] is None
    # 审计
    assert _count("SELECT count(*) FROM base.audit_log WHERE action = 'config_gap.update' "
                  "AND actor_name = 'adm01_admin'") == 5
    # 错误与权限
    assert client.patch('/api/office/admin/config-gaps/%d' % g1, json={}).status_code == 400
    assert client.patch('/api/office/admin/config-gaps/%d' % g1,
                        json={'status': 'bad'}).status_code == 400
    assert client.patch('/api/office/admin/config-gaps/99999999',
                        json={'status': 'resolved'}).status_code == 404
    holder['actor'] = USER
    assert client.get('/api/office/admin/config-gaps').status_code == 403
    assert client.patch('/api/office/admin/config-gaps/%d' % g2,
                        json={'status': 'resolved'}).status_code == 403


# ── 5) 汇总 / 健康 ─────────────────────────────────────────────────────

def test_admin_summary_eval_case_boolean_enabled_count(client):
    """BUG-01：eval_case.enabled 是 boolean，summary 计数不能写 enabled = 1。"""
    with chat_engine.begin() as conn:
        conn.execute(text("DELETE FROM office.eval_case WHERE question LIKE 'T-BUG01-%'"))
        for q, en in (('T-BUG01-on', True), ('T-BUG01-off', False)):
            conn.execute(text(
                'INSERT INTO office.eval_case (question, enabled) VALUES (:q, :e)'),
                {'q': q, 'e': en})
    try:
        r = client.get('/api/office/admin/summary')
        assert r.status_code == 200, r.text
        c = r.json()['counts']['eval_cases']
        assert c['total'] == _count('SELECT count(*) FROM office.eval_case')
        assert c['enabled'] == _count(
            'SELECT count(*) FROM office.eval_case WHERE enabled IS TRUE')
        assert c['enabled'] >= 1
        # 同时存在 true 与 false，确保不是把 false 也算进来
        assert _count("SELECT count(*) FROM office.eval_case WHERE enabled IS FALSE") >= 1
    finally:
        with chat_engine.begin() as conn:
            conn.execute(text("DELETE FROM office.eval_case WHERE question LIKE 'T-BUG01-%'"))


def test_admin_summary_counts_real_and_permissions(client, holder):
    run_id = H.insert_action_run(actor_login='adm01_actor', action_id='T-ADM01-UNK',
                                 status='unknown', error='timeout')
    H.insert_alert(run_id, recipient='adm01_admin', read=False)
    H.insert_gap(ref='T-ADM01-SUM-GAP')
    r = client.get('/api/office/admin/summary')
    assert r.status_code == 200, r.text
    s = r.json()
    assert s['health']['ok'] is True and s['health']['missing'] == []
    c = s['counts']
    # 与库内实算一致（不是写死）
    assert c['intent_rules']['total'] == _count('SELECT count(*) FROM office.intent_rule')
    assert c['intent_rules']['enabled'] == _count(
        'SELECT count(*) FROM office.intent_rule WHERE enabled = 1')
    assert c['sources']['total'] == _count('SELECT count(*) FROM office.ds_source')
    assert c['datasets']['total'] == _count('SELECT count(*) FROM office.ds_dataset')
    assert c['tools']['total'] == _count('SELECT count(*) FROM office.tool_def')
    assert c['releases']['total'] == _count('SELECT count(*) FROM office.cfg_release')
    assert c['config_gaps']['open'] == _count(
        "SELECT count(*) FROM office.config_gap WHERE status = 'open'")
    assert c['function_grants']['total'] == _count(
        'SELECT count(*) FROM office.function_grant')
    assert isinstance(s['releases']['active'], list)
    assert isinstance(s['releases']['recent'], list)
    assert s['gaps']['open'] == c['config_gaps']['open']
    assert s['unreconciled']['count'] == _count(
        "SELECT count(*) FROM ad_chat.action_run WHERE status = 'unknown' AND NOT "
        "(reconcile IS NOT NULL AND (coalesce(reconcile->>'ok','') = 'true' "
        "OR coalesce(reconcile->>'found','') = 'true'))")
    assert s['unreconciled']['count'] >= 1
    assert s['alerts']['total'] == _count('SELECT count(*) FROM ad_chat.action_alert')
    assert s['alerts']['unread'] == _count(
        'SELECT count(*) FROM ad_chat.action_alert WHERE read_at IS NULL')
    assert s['anomalies']['counts']['unreconciled'] == s['unreconciled']['count']
    assert isinstance(s['runs']['total'], int)
    assert s['generated_at']
    holder['actor'] = USER
    assert client.get('/api/office/admin/summary').status_code == 403


# ── 6) 异常告警查询/计数 ────────────────────────────────────────────────

def test_admin_anomalies_counts_items_and_permissions(client, holder):
    H.insert_audit(actor='adm01_actor', action='token.replay', result='denied',
                   resource_type='action_token', resource_name='workorder.update',
                   detail={'reason': 'token_used', 'action_id': 'workorder.update'})
    H.insert_audit(actor='adm01_actor', action='token.invalid', result='denied',
                   resource_type='action_token', resource_name='workorder.update',
                   detail={'reason': 'token_tampered'})
    H.insert_audit(actor='adm01_actor', action='action.batch', result='partial',
                   resource_type='action_batch', resource_name='T-ADM01-BATCH',
                   detail={'batch_id': 'b1', 'draft_ids': [1, 2], 'failed': 1})
    H.insert_audit(actor='adm01_actor', action='action.workOrder.update', result='failed',
                   resource_type='action', resource_name='workorder.update',
                   detail={'action_id': 'workorder.update',
                           'result_summary': '本人无权限：没有权限'})
    for _ in range(3):
        H.insert_action_run(actor_login='adm01_bad', action_id='T-ADM01-FREQ',
                            status='failed', error='boom')
    unk = H.insert_action_run(actor_login='adm01_actor', action_id='T-ADM01-UNK',
                              status='unknown', error='timeout')
    H.insert_alert(unk, recipient='adm01_admin', read=False)
    H.insert_alert(unk, recipient='adm01_admin', title='T-ADM01 告警2', read=True)

    r = client.get('/api/office/admin/anomalies', params={
        'hours': 24, 'fail_threshold': 3, 'limit': 100})
    assert r.status_code == 200, r.text
    b = r.json()
    c = b['counts']
    assert c['token_replay'] >= 1 and c['token_invalid'] >= 1 and c['batch'] >= 1
    assert c['forbidden'] >= 1 and c['action_failed'] >= 3
    assert c['frequent_failed_groups'] >= 1 and c['unreconciled'] >= 1
    assert c['action_alerts'] >= 2 and c['action_alerts_unread'] >= 1
    grp = next(x for x in b['frequent_failed'] if x['actor_login'] == 'adm01_bad'
               and x['action_id'] == 'T-ADM01-FREQ')
    assert grp['count'] == 3 and grp['last_at']
    cats = {x['category'] for x in b['items']}
    assert {'token_replay', 'token_invalid', 'batch', 'forbidden'} <= cats
    assert b['items_total'] >= 4
    assert any(x['run_id'] == unk and x['recipient_login'] == 'adm01_admin'
               for x in b['alerts']['items'])
    only = client.get('/api/office/admin/anomalies', params={
        'category': 'token_replay', 'limit': 100}).json()
    assert only['items_total'] >= 1
    assert all(x['category'] == 'token_replay' for x in only['items'])
    holder['actor'] = USER
    assert client.get('/api/office/admin/anomalies').status_code == 403
