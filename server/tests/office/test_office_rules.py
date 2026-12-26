# -*- coding: utf-8 -*-
"""DATA-02 规则引擎 / 预审验收：DSL、版本生效、未配置、重复一致、依据、权限。"""
from __future__ import annotations

import json

import pytest

import _data02 as H
from app.office import rules as office_rules
from app.office.rules import RuleEvalError, RuleValidationError


def _item(condition, *, threshold=None, severity='warn', template='', suggestion='',
          basis_doc_id=None, basis_clause=''):
    return {
        'def': {'id': 1, 'code': 'T_DATA02_DSL', 'name': 'DSL 规则', 'kind': 'prescreen',
                'owner_login': 'data02_admin'},
        'version': {'id': 11, 'version_no': 1, 'condition': condition,
                    'threshold': threshold if threshold is not None else {},
                    'severity': severity, 'message_template': template,
                    'suggestion': suggestion, 'basis_doc_id': basis_doc_id,
                    'basis_clause': basis_clause},
    }


@pytest.fixture
def env(monkeypatch):
    e = H.setup(monkeypatch)
    try:
        yield e
    finally:
        H.teardown()


# ── DSL 求值（不依赖库）──────────────────────────────────────────────────

def test_dsl_operators_groups_metric_ref_threshold_and_message():
    actor = H.actor_admin('data02_admin')

    all_cond = {'all': [{'field': 'a', 'op': '>', 'value': 4},
                        {'field': 'b', 'op': 'in', 'value': ['open', 'doing']},
                        {'field': 'd', 'op': '>=', 'value': 9}]}
    item = _item(all_cond, template='实际 {actual} 超过阈值 {threshold}', suggestion='请处理')
    res = office_rules.evaluate_rule(item, actor=actor,
                                     facts={'a': 5, 'b': 'open', 'd': '10'})
    assert res['hit'] is True and res['error'] is None
    f = res['finding']
    assert set(f) == {'rule_code', 'rule_version', 'severity', 'actual', 'threshold',
                      'message', 'basis', 'suggestion'}
    assert f['rule_code'] == 'T_DATA02_DSL' and f['rule_version'] == 1
    assert f['actual'] == 5 and f['threshold'] == 4
    assert f['message'] == '实际 5 超过阈值 4'
    assert f['suggestion'] == '请处理'
    assert f['basis'] == {'doc_id': None, 'clause': '', 'doc_name': None}
    assert office_rules.evaluate_rule(item, actor=actor,
                                      facts={'a': 5, 'b': 'open', 'd': '10'})['finding'] == f

    # any / not / between / not_in / is_null
    any_cond = {'any': [{'field': 'a', 'op': '<', 'value': 0},
                        {'field': 'b', 'op': '=', 'value': 'open'}]}
    ra = office_rules.evaluate_rule(_item(any_cond), actor=actor,
                                    facts={'a': 5, 'b': 'open'})
    assert ra['hit'] is True and ra['actual'] == 'open' and ra['threshold'] == 'open'

    rn = office_rules.evaluate_rule(_item({'not': {'field': 'a', 'op': '>', 'value': 9}}),
                                    actor=actor, facts={'a': 5})
    assert rn['hit'] is True
    rb = office_rules.evaluate_rule(
        _item({'field': 'a', 'op': 'between', 'value': [5, 6]}), actor=actor, facts={'a': 5})
    assert rb['hit'] is True
    rni = office_rules.evaluate_rule(
        _item({'field': 'b', 'op': 'not_in', 'value': ['closed']}), actor=actor,
        facts={'b': 'open'})
    assert rni['hit'] is True
    rnull = office_rules.evaluate_rule(_item({'field': 'c', 'op': 'is_null'}), actor=actor,
                                       facts={'c': None})
    assert rnull['hit'] is True
    rmissing_null = office_rules.evaluate_rule(_item({'field': 'zzz', 'op': 'is_null'}),
                                               actor=actor, facts={})
    assert rmissing_null['hit'] is True
    rmissing_eq = office_rules.evaluate_rule(
        _item({'field': 'zzz', 'op': '!=', 'value': 1}), actor=actor, facts={})
    assert rmissing_eq['hit'] is False

    # metric ref + query 参数透传
    calls = []

    def loader(code, extra):
        calls.append((code, extra or {}))
        return 80

    m_item = _item({'all': [{'ref': 'metric:T_DATA02_BUDGET', 'op': '<', 'value': 100,
                             'query': {'period': '2026'}}]})
    rm = office_rules.evaluate_rule(m_item, actor=actor, facts={}, loader=loader)
    assert rm['hit'] is True and rm['actual'] == 80 and rm['threshold'] == 100
    assert calls == [('T_DATA02_BUDGET', {'period': '2026'})]

    # 显式 threshold 覆盖叶子 value（按 label 匹配）；metric ref 用 value 键
    rt = office_rules.evaluate_rule(
        _item({'field': 'a', 'op': '>', 'value': 4}, threshold={'a': 3}), actor=actor,
        facts={'a': 5})
    assert rt['hit'] is True and rt['threshold'] == 3
    rmt = office_rules.evaluate_rule(_item(
        {'ref': 'metric:T_DATA02_BUDGET', 'op': '<', 'value': 100},
        threshold={'value': 90}), actor=actor, facts={}, loader=loader)
    assert rmt['threshold'] == 90

    # 指标取值错误不误判为命中
    def bad_loader(code, extra):
        raise RuleEvalError(403, 'DATA_SCOPE_FORBIDDEN', '当前账号无权访问该数据集')

    rerr = office_rules.evaluate_rule(
        _item({'ref': 'metric:T_DATA02_BUDGET', 'op': '>', 'value': 0}), actor=actor,
        facts={}, loader=bad_loader)
    assert rerr['hit'] is False and rerr['finding'] is None
    assert rerr['error']['code'] == 'DATA_SCOPE_FORBIDDEN'

    assert office_rules.first_metric_ref(all_cond) == ''
    assert office_rules.first_metric_ref(m_item['version']['condition']) == 'T_DATA02_BUDGET'


def test_dsl_validation_rejects_bad_conditions():
    bad = [
        'not-a-dict', {}, [], {'all': []}, {'any': 'x'},
        {'field': 'a', 'op': 'like', 'value': 1},
        {'field': 'a', 'op': '>'},
        {'ref': 'foo:bar', 'op': '>', 'value': 1},
        {'ref': 'metric:T_DATA02_BUDGET', 'op': 'in', 'value': 1},
        {'field': 'a', 'ref': 'metric:T_DATA02_BUDGET', 'op': '>', 'value': 1},
        {'field': 'a', 'op': 'between', 'value': [1]},
        {'field': 'a', 'op': 'in', 'value': 'open'},
        {'field': '', 'op': '=', 'value': 1},
    ]
    for cond in bad:
        with pytest.raises(RuleValidationError):
            office_rules.validate_condition(cond)
    ok = office_rules.validate_condition(
        {'all': [{'field': 'a', 'op': '==', 'value': 1},
                 {'not': {'ref': 'metric:T_DATA02_BUDGET', 'op': 'in', 'value': [1, 2],
                          'query': {'period': '2026'}}}]})
    assert ok['all'][0]['op'] == '='
    assert ok['all'][1]['not']['ref'] == 'metric:T_DATA02_BUDGET'
    for t in ('x', {'mode': 'bad'}, {'owners': 'sz010'}, {'fields': 'id'},
              {'schedule': []}):
        with pytest.raises(RuleValidationError):
            office_rules.validate_trigger(t)


# ── 预审（payload / 指标引用 / 范围 / 权限）────────────────────────────────

def test_prescreen_payload_findings_basis_repeat_and_get_run(env):
    doc_id = H.make_kb_doc()
    H.seed_rule(
        'T_DATA02_PS_BUDGET',
        {'all': [{'field': 'budget', 'op': '>', 'value': 100},
                 {'field': 'status', 'op': 'in', 'value': ['7']}]},
        kind='prescreen', threshold={'budget': 100}, severity='critical',
        message_template='预算 {actual} 超过阈值 {threshold}', suggestion='请核减预算',
        basis_doc_id=doc_id, basis_clause='第3条')
    holder = {'actor': H.actor_sz()}
    client = H.user_client(holder)
    body = {'object_type': 'wo', 'payload': {'budget': 150, 'status': 7}}
    r = client.post('/api/office/prescreen', json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['status'] == 'ok' and out['pass'] is False and out['blocked'] is True
    assert len(out['findings']) == 1
    f = out['findings'][0]
    assert set(f) == {'rule_code', 'rule_version', 'severity', 'actual', 'threshold',
                      'message', 'basis', 'suggestion'}
    assert f['rule_code'] == 'T_DATA02_PS_BUDGET' and f['rule_version'] == 1
    assert f['severity'] == 'critical' and f['actual'] == 150 and f['threshold'] == 100
    assert f['message'] == '预算 150 超过阈值 100'
    assert f['suggestion'] == '请核减预算'
    assert f['basis'] == {'doc_id': doc_id, 'clause': '第3条',
                          'doc_name': 'T-DATA02-制度.txt'}
    assert len(out['checked_rules']) == 1
    assert out['checked_rules'][0]['status'] == 'checked'
    assert out['checked_rules'][0]['hit'] is True
    run_id = out['run_id']

    # 同版本重复预审结果一致（不含 run_id）
    out2 = client.post('/api/office/prescreen', json=body).json()
    assert out2['findings'] == out['findings']
    assert out2['checked_rules'] == out['checked_rules']
    assert out2['run_id'] != run_id

    # 本人可读；他人不可读；管理员可读
    assert client.get('/api/office/prescreen/%s' % run_id).json()['findings'] == out['findings']
    holder['actor'] = H.actor_county()
    r = client.get('/api/office/prescreen/%s' % run_id)
    assert r.status_code == 403 and r.json()['detail']['code'] == 'NOT_RUN_OWNER'
    holder['actor'] = H.actor_admin('data02_admin')
    assert client.get('/api/office/prescreen/%s' % run_id).status_code == 200
    assert client.get('/api/office/prescreen/not-a-uuid').status_code == 404

    # 未命中
    holder['actor'] = H.actor_sz()
    nh = client.post('/api/office/prescreen', json={
        'object_type': 'wo', 'payload': {'budget': 50, 'status': 7}}).json()
    assert nh['status'] == 'ok' and nh['pass'] is True and nh['findings'] == []

    # 未配置该类规则：明说不审
    nq = client.post('/api/office/prescreen', json={
        'object_type': 'wo', 'payload': {'budget': 150}, 'rule_kind': 'quality'})
    assert nq.status_code == 200
    q = nq.json()
    assert q['status'] == 'not_configured' and q['message'] == '未配置规则，不审'
    assert q['checked_rules'] == [] and q['findings'] == [] and q['pass'] is True

    # module_run 已记录
    n = int(H.q("SELECT count(*) FROM office.module_run WHERE module = 'prescreen' "
                "AND input->>'rule_kind' = 'prescreen' AND input->>'actor_login' = 'sz010'"
                )[0][0])
    assert n >= 3
    # 无 payload/object_id 也没有规则时 not_configured；有规则时缺参报 400
    r = client.post('/api/office/prescreen', json={'object_type': 'wo'})
    assert r.status_code == 400


def test_prescreen_metric_ref_applies_scope_and_function_guard(env):
    H.seed_rule(
        'T_DATA02_PS_METRIC',
        {'all': [{'ref': 'metric:T_DATA02_BUDGET', 'op': '>', 'value': 100,
                  'query': {'period': '2026'}}]},
        kind='prescreen', threshold={'value': 100}, severity='critical',
        message_template='预算合计 {actual} 超过 {threshold}', suggestion='检查预算')
    holder = {'actor': H.actor_sz()}
    client = H.user_client(holder)

    def run():
        r = client.post('/api/office/prescreen', json={'object_type': 'wo', 'payload': {}})
        assert r.status_code == 200, r.text
        return r.json()

    sz = run()
    assert sz['pass'] is False and sz['findings'][0]['actual'] == 150
    assert sz['findings'][0]['threshold'] == 100
    holder['actor'] = H.actor_county()
    assert run()['findings'][0]['actual'] == 165
    holder['actor'] = H.actor_admin('data02_admin')
    assert run()['findings'][0]['actual'] == 175

    # 无数据范围：规则报错，不瞎判命中
    holder['actor'] = H.actor_nobody()
    nb = run()
    assert nb['status'] == 'ok' and nb['pass'] is True and nb['findings'] == []
    assert nb['errors'] and nb['errors'][0]['error']['code'] == 'DATA_SCOPE_FORBIDDEN'
    assert nb['checked_rules'][0]['status'] == 'error'

    # 功能码显式 false 拒绝
    H.exec_sql("INSERT INTO office.function_grant (role_code, function_code, allowed, updated_by) "
               "VALUES ('no_ps', 'office.module.prescreen', false, 'data02_test') "
               "ON CONFLICT (role_code, function_code) DO UPDATE SET allowed = false, "
               "updated_by = 'data02_test'")
    holder['actor'] = H.FakeActor('xgsyjb003', role_codes=('user', 'no_ps'), is_admin=False,
                                  user_id=102)
    r = client.post('/api/office/prescreen', json={'object_type': 'wo', 'payload': {}})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'FUNCTION_FORBIDDEN'


def test_prescreen_object_id_scope_and_missing_mapping(env):
    H.exec_sql('UPDATE office.ds_dataset SET default_scope = default_scope || CAST(:o AS jsonb) '
               'WHERE id = :d', o=json.dumps({'object_type': 'wo'}), d=env.ds_id)
    H.publish(['data_access'])
    H.seed_rule('T_DATA02_PS_OBJ', {'all': [{'field': 'budget', 'op': '>', 'value': 40}]},
                kind='prescreen', threshold={'budget': 40}, suggestion='检查预算')
    holder = {'actor': H.actor_sz()}
    client = H.user_client(holder)

    r = client.post('/api/office/prescreen', json={'object_type': 'wo', 'object_id': 5})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['pass'] is False and out['findings'][0]['actual'] == 50
    assert out['findings'][0]['threshold'] == 40
    assert out['object_id'] == '5'

    # 对象在本人范围外：不返回数据，按不存在处理
    r = client.post('/api/office/prescreen', json={'object_type': 'wo', 'object_id': 6})
    assert r.status_code == 404
    assert r.json()['detail']['code'] == 'PRESCREEN_OBJECT_NOT_FOUND'

    r = client.post('/api/office/prescreen', json={'object_type': 'wo', 'object_id': 1})
    assert r.status_code == 200 and r.json()['pass'] is True

    r = client.post('/api/office/prescreen', json={'object_type': 'unknown_obj', 'object_id': 1})
    assert r.status_code == 400 and r.json()['detail']['code'] == 'OBJECT_NOT_RESOLVABLE'


# ── 规则配置接口与版本生效 ──────────────────────────────────────────────

def test_admin_rules_lifecycle_confirm_publish_and_version_switch(env):
    holder = {'actor': H.actor_admin('data02_admin')}
    client = H.admin_client(holder)
    r = client.post('/api/office/admin/rules', json={
        'code': 'T_DATA02_LIFE', 'name': '预算预审', 'kind': 'prescreen',
        'owner_login': 'data02_admin'})
    assert r.status_code == 200, r.text
    rid = r.json()['id']
    body = {
        'condition': {'all': [{'field': 'budget', 'op': '>', 'value': 100}]},
        'threshold': {'budget': 100}, 'severity': 'warn',
        'message_template': '预算 {actual} 超过 {threshold}', 'suggestion': '请核减',
        'trigger': {},
    }
    r = client.post('/api/office/admin/rules/%d/versions' % rid, json=body)
    assert r.status_code == 200, r.text
    v1 = r.json()
    assert v1['version_no'] == 1 and v1['status'] == 'draft'

    r = client.post('/api/office/admin/rules/%d/publish' % rid, json={'version_id': v1['id']})
    assert r.status_code == 409 and r.json()['detail']['code'] == 'RULE_NOT_CONFIRMED'

    holder['actor'] = H.actor_admin('data02_other_admin')
    r = client.post('/api/office/admin/rules/%d/versions/%d/confirm' % (rid, v1['id']))
    assert r.status_code == 403 and r.json()['detail']['code'] == 'NOT_RULE_OWNER'
    holder['actor'] = H.actor_admin('data02_admin')
    r = client.post('/api/office/admin/rules/%d/versions/%d/confirm' % (rid, v1['id']))
    assert r.status_code == 200 and r.json()['status'] == 'confirmed'

    # 已确认但未发布：不能用于判断
    pre = office_rules.evaluate_rules('prescreen', H.actor_admin('data02_admin'),
                                      facts={'budget': 150})
    assert pre['status'] == 'not_configured'

    r = client.post('/api/office/admin/rules/%d/publish' % rid, json={'version_id': v1['id']})
    assert r.status_code == 200, r.text
    pub = r.json()
    assert pub['batch_id'] and {x['domain'] for x in pub['releases']} == {'rules'}
    assert 'rules' in {x['domain'] for x in pub['active']}
    assert pub['version']['status'] == 'published'
    assert pub['rule']['current_version_id'] == v1['id']

    res = office_rules.evaluate_rules('prescreen', H.actor_admin('data02_admin'),
                                      facts={'budget': 150})
    assert res['status'] == 'ok' and len(res['findings']) == 1
    f = res['findings'][0]
    assert f['rule_version'] == 1 and f['actual'] == 150 and f['threshold'] == 100
    assert office_rules.evaluate_rules('prescreen', H.actor_admin('data02_admin'),
                                       facts={'budget': 50})['pass'] is True

    # v2 确认发布后下一次按 v2 判
    r = client.post('/api/office/admin/rules/%d/versions' % rid, json={
        **body, 'condition': {'all': [{'field': 'budget', 'op': '>', 'value': 200}]},
        'threshold': {'budget': 200}})
    v2 = r.json()
    assert v2['version_no'] == 2
    assert client.post('/api/office/admin/rules/%d/versions/%d/confirm'
                       % (rid, v2['id'])).status_code == 200
    assert client.post('/api/office/admin/rules/%d/versions/%d/publish'
                       % (rid, v2['id'])).status_code == 200
    assert office_rules.evaluate_rules('prescreen', H.actor_admin('data02_admin'),
                                       facts={'budget': 150})['pass'] is True
    hit = office_rules.evaluate_rules('prescreen', H.actor_admin('data02_admin'),
                                      facts={'budget': 250})
    assert hit['findings'][0]['rule_version'] == 2
    assert hit['findings'][0]['threshold'] == 200
    assert H.q('SELECT status FROM office.rule_version WHERE id = :v', v=v1['id'])[0][0] == 'retired'

    # v3 已确认未发布：仍按 v2
    r = client.post('/api/office/admin/rules/%d/versions' % rid, json={
        **body, 'condition': {'all': [{'field': 'budget', 'op': '>', 'value': 1000}]},
        'threshold': {'budget': 1000}})
    v3 = r.json()
    assert client.post('/api/office/admin/rules/%d/versions/%d/confirm'
                       % (rid, v3['id'])).status_code == 200
    hit2 = office_rules.evaluate_rules('prescreen', H.actor_admin('data02_admin'),
                                       facts={'budget': 250})
    assert hit2['findings'][0]['rule_version'] == 2

    # v4 草稿不能发布
    r = client.post('/api/office/admin/rules/%d/versions' % rid, json=body)
    v4 = r.json()
    r = client.post('/api/office/admin/rules/%d/publish' % rid, json={'version_id': v4['id']})
    assert r.status_code == 409

    # 非法版本配置
    for bad_body, code in [
        ({**body, 'condition': {}}, 'BAD_RULE_CONDITION'),
        ({**body, 'condition': {'all': []}}, 'BAD_RULE_CONDITION'),
        ({**body, 'condition': {'field': 'budget', 'op': 'like', 'value': 1}}, 'BAD_RULE_CONDITION'),
        ({**body, 'condition': {'ref': 'foo:bar', 'op': '>', 'value': 1}}, 'BAD_RULE_CONDITION'),
        ({**body, 'severity': 'fatal'}, 'BAD_SEVERITY'),
        ({**body, 'trigger': {'mode': 'bad'}}, 'BAD_TRIGGER'),
    ]:
        r = client.post('/api/office/admin/rules/%d/versions' % rid, json=bad_body)
        assert r.status_code == 400, (bad_body, r.text)
        assert r.json()['detail']['code'] == code, (bad_body, r.text)

    lst = client.get('/api/office/admin/rules', params={'kind': 'prescreen', 'q': 'T_DATA02_LIFE'})
    assert lst.status_code == 200 and lst.json()['total'] == 1
    assert lst.json()['items'][0]['current_version_no'] == 2
    detail = client.get('/api/office/admin/rules/%d' % rid)
    assert detail.status_code == 200 and len(detail.json()['versions']) == 4
    patch = client.patch('/api/office/admin/rules/%d' % rid, json={'name': '预算预审（改）'})
    assert patch.status_code == 200 and patch.json()['name'] == '预算预审（改）'
    dup = client.post('/api/office/admin/rules', json={'code': 'T_DATA02_LIFE'})
    assert dup.status_code == 409 and dup.json()['detail']['code'] == 'RULE_CODE_EXISTS'

    # 删除规则并刷新 rules 快照后不再生效
    assert client.delete('/api/office/admin/rules/%d' % rid).status_code == 200
    gone = office_rules.evaluate_rules('prescreen', H.actor_admin('data02_admin'),
                                       facts={'budget': 250})
    assert gone['status'] == 'not_configured'
    aud = int(H.q("SELECT count(*) FROM base.audit_log WHERE actor_name LIKE 'data02_%' "
                  "AND action IN ('rule.create','rule.confirm','rule.publish','rule.delete')"
                  )[0][0])
    assert aud >= 4
