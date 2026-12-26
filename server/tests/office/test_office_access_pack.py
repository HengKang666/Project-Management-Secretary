# -*- coding: utf-8 -*-
"""FIX-AC63 验收：接入包草案生成（字段映射/对象映射/指标口径/验收问题）与幂等、未发布不生效、权限。"""
from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import config as office_config
from app.office import init as office_init
from app.office import semantic


class FakeActor:
    type = 'user'

    def __init__(self, username='ac63_admin', role_codes=('admin',), is_admin=True, user_id=1):
        self.username = username
        self.display_name = username
        self.role_codes = list(role_codes)
        self.is_admin = is_admin
        self.user_id = user_id
        self.permissions = set()
        self.role_ids = []


def _q(sql, **params):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), params).all()


def _exec(sql, **params):
    with chat_engine.begin() as conn:
        return conn.execute(text(sql), params)


def _clean():
    with chat_engine.begin() as conn:
        mids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM office.metric_def WHERE code LIKE 't_ac63_%' "
            "OR code LIKE 'T_AC63_%'")).fetchall()]
        ds_ids = [int(r[0]) for r in conn.execute(text(
            'SELECT id FROM office.ds_dataset WHERE source_id IN ('
            "SELECT id FROM office.ds_source WHERE code LIKE 'T_AC63_%')")).fetchall()]
        if mids:
            conn.execute(text("DELETE FROM office.acceptance_question "
                              "WHERE scope_type = 'metric' AND scope_id = ANY(:ids)"),
                         {'ids': mids})
            conn.execute(text('DELETE FROM office.metric_def WHERE id = ANY(:ids)'),
                         {'ids': mids})
        if ds_ids:
            conn.execute(text('DELETE FROM office.ds_object_map '
                              'WHERE source_dataset_id = ANY(:ids)'), {'ids': ds_ids})
        conn.execute(text(
            "DELETE FROM office.module_run WHERE input->>'metric_code' LIKE 't_ac63_%' "
            "OR input->>'metric_code' LIKE 'T_AC63_%' "
            "OR input->>'question' LIKE '%T-AC63%'"))
        conn.execute(text("DELETE FROM office.config_gap WHERE missing_ref LIKE 't_ac63_%' "
                          "OR missing_ref LIKE 'T_AC63_%'"))
        conn.execute(text("DELETE FROM office.acceptance_question WHERE question LIKE 'T-AC63%'"))
        conn.execute(text("DELETE FROM office.data_policy WHERE updated_by = 'ac63_test'"))
        conn.execute(text("DELETE FROM office.ds_source WHERE code LIKE 'T_AC63_%'"))
        conn.execute(text("DELETE FROM base.audit_log WHERE actor_name LIKE 'ac63_%'"))
    try:
        office_init.ensure()
    except Exception:                                    # noqa: BLE001
        pass
    office_config.invalidate()


def _create_schema():
    with chat_engine.begin() as conn:
        conn.execute(text('DROP SCHEMA IF EXISTS ac63_pack CASCADE'))
        conn.execute(text('CREATE SCHEMA ac63_pack'))
        conn.execute(text(
            'CREATE TABLE ac63_pack.t_orders ('
            'id int PRIMARY KEY, county_company_id int, county_company_name text, '
            'power_station_id int, power_station_name text, power_area_id int, '
            'power_area_name text, year char(4), work_status text, '
            'total_budget numeric(12,2), budget_amount numeric(12,2), create_time timestamp, '
            'phone varchar(32), remark text, deleted_flag int)'))
        conn.execute(text(
            "INSERT INTO ac63_pack.t_orders VALUES "
            "(1, 1, '广水市供电公司', 25, '关庙供电所', 101, '关庙台区', '2026', '7', "
            "100.50, 50.25, '2026-01-10 09:00:00', '13800000001', '备注1', 0),"
            "(2, 1, '广水市供电公司', 25, '关庙供电所', 101, '关庙台区', '2026', '3', "
            "200.25, 80.00, '2026-02-11 10:00:00', '13800000002', '备注2', 0),"
            "(3, 2, '随县供电公司', 31, '厉山供电所', 102, '厉山台区', '2025', '7', "
            "50.00, 20.00, '2025-03-12 11:00:00', '13800000003', '备注3', 0)"))


def _drop_schema():
    with chat_engine.begin() as conn:
        conn.execute(text('DROP SCHEMA IF EXISTS ac63_pack CASCADE'))


def _insert_source():
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            INSERT INTO office.ds_source (code, name, kind, config, credential_ref, status,
                                          enabled, owner_login, created_by)
            VALUES ('T_AC63_DB', 'AC63 测试源', 'db', CAST(:cfg AS jsonb), 'AC63_PG_DSN',
                    'active', 1, 'ac63_admin', 'ac63_admin')
            RETURNING *"""), {
            'cfg': json.dumps({'dialect': 'postgres', 'schema': 'ac63_pack'}),
        }).mappings().first()
    return dict(row)


def _client(holder):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.deps import get_current_actor
    from app.office import admin_data_api

    app = FastAPI()
    app.include_router(admin_data_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)


@pytest.fixture
def env(monkeypatch):
    _clean()
    _create_schema()
    dsn = os.environ.get('TEST_DATABASE_URL') or os.environ['DATABASE_URL']
    monkeypatch.setenv('AC63_PG_DSN', dsn)
    monkeypatch.delenv('OFFICE_DB_READONLY_DSN', raising=False)
    source = _insert_source()
    holder = {'actor': FakeActor('ac63_admin', role_codes=('admin',), is_admin=True, user_id=1)}
    e = SimpleNamespace(source=source, holder=holder, client=_client(holder))
    try:
        yield e
    finally:
        _clean()
        _drop_schema()


def _introspect(env):
    r = env.client.post('/api/office/admin/sources/%d/introspect' % env.source['id'])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['created'] == 1, body
    ds = body['datasets'][0]
    _exec("INSERT INTO office.data_policy (subject_type, subject_value, dataset_id, "
          "metric_code, scope_kind, field_masks, row_limit, enabled, updated_by) "
          "VALUES ('role', 'admin', :d, NULL, 'all', '{}'::jsonb, 2000, 1, 'ac63_test')",
          d=ds['id'])
    return ds


def _fields(dataset_id):
    rows = _q('SELECT * FROM office.ds_field WHERE dataset_id = :d ORDER BY sort_no, id',
              d=dataset_id)
    return {r._mapping['source_name']: dict(r._mapping) for r in rows}


def _cfg_state():
    active = [tuple(r) for r in _q(
        'SELECT domain, release_id, updated_by, updated_at FROM office.cfg_active ORDER BY domain')]
    releases = int(_q('SELECT count(*) FROM office.cfg_release')[0][0])
    return active, releases


def test_draft_access_pack_fields_maps_metrics_and_acceptance(env):
    ds = _introspect(env)
    ds_id = int(ds['id'])
    ds_code = ds['code']
    # 已有内容保留：自填中文名/密级/人工映射不应被覆盖
    _exec("UPDATE office.ds_field SET display_name = '自定义备注', sensitive_level = 'internal', "
          "mask_rule = 'none' WHERE dataset_id = :d AND source_name = 'remark'", d=ds_id)
    _exec("UPDATE office.ds_field SET mapped_object_type = 'custom', mapped_object_field = 'ts' "
          "WHERE dataset_id = :d AND source_name = 'create_time'", d=ds_id)
    before_active, before_releases = _cfg_state()

    r = env.client.post('/api/office/admin/sources/%d/draft-access-pack' % env.source['id'])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['source_id'] == env.source['id']
    assert len(body['datasets']) == 1 and body['datasets'][0]['code'] == ds_code

    # 字段中文名/语义角色/密级/对象映射（已有则保留）
    f = _fields(ds_id)
    assert f['county_company_id']['display_name'] == '县公司ID'
    assert f['county_company_id']['mapped_object_type'] == 'org'
    assert f['county_company_id']['mapped_object_field'] == '县'
    assert f['county_company_id']['semantic_role'] == 'dimension'
    assert f['power_station_id']['display_name'] == '供电所ID'
    assert f['power_station_id']['mapped_object_type'] == 'org'
    assert f['power_station_id']['mapped_object_field'] == '所'
    assert f['power_area_id']['display_name'] == '台区ID'
    assert f['power_area_id']['mapped_object_type'] == 'taiqu'
    assert f['year']['display_name'] == '年度'
    assert f['year']['mapped_object_type'] == 'time'
    assert f['year']['mapped_object_field'] == 'year'
    assert f['total_budget']['display_name'] == '工单预算'
    assert f['total_budget']['semantic_role'] == 'measure'
    assert f['phone']['sensitive_level'] == 'sensitive'
    assert f['phone']['mask_rule'] == 'mask_middle'
    assert f['remark']['display_name'] == '自定义备注'
    assert f['remark']['sensitive_level'] == 'internal'
    assert f['remark']['mask_rule'] == 'none'
    assert f['create_time']['mapped_object_type'] == 'custom'
    assert f['create_time']['mapped_object_field'] == 'ts'
    updated = {x['source_name']: x['changes'] for x in body['fields']['updated']}
    assert 'county_company_id' in updated and updated['county_company_id']['display_name'] == '县公司ID'
    assert 'remark' not in updated

    # 对象映射草案（来自样例真实值，按字段归类，带名称）
    maps = [dict(r._mapping) for r in _q(
        'SELECT object_type, source_field, source_value, canonical_key, canonical_name '
        'FROM office.ds_object_map WHERE source_dataset_id = :d '
        'ORDER BY object_type, source_field, source_value', d=ds_id)]
    got = {(m['object_type'], m['source_field'], m['source_value']): m['canonical_name']
           for m in maps}
    assert got[('org', 'county_company_id', '1')] == '广水市供电公司'
    assert got[('org', 'county_company_id', '2')] == '随县供电公司'
    assert got[('org', 'power_station_id', '25')] == '关庙供电所'
    assert got[('org', 'power_station_id', '31')] == '厉山供电所'
    assert got[('taiqu', 'power_area_id', '101')] == '关庙台区'
    assert got[('taiqu', 'power_area_id', '102')] == '厉山台区'
    assert all(k[1] not in ('year', 'create_time') for k in got)
    assert len(body['created']['object_maps']) == 6

    # 指标口径草案（measure 数值字段 → sum，draft、未确认未发布）
    created_metrics = {m['field']: m for m in body['created']['metrics']}
    assert set(created_metrics) == {'total_budget', 'budget_amount'}
    tb = created_metrics['total_budget']
    assert tb['code'] == _metric_code(ds_code, 'total_budget')
    assert tb['formula'] == 'sum(total_budget)' and tb['status'] == 'draft'
    assert tb['name'] == '工单预算合计'
    mrow = dict(_q('SELECT * FROM office.metric_def WHERE id = :i', i=tb['id'])[0]._mapping)
    assert mrow['status'] == 'draft' and mrow['name'] == '工单预算合计'
    assert mrow['current_version_id'] is None
    vrow = dict(_q('SELECT * FROM office.metric_version WHERE id = :i',
                   i=tb['version_id'])[0]._mapping)
    assert vrow['status'] == 'draft'
    assert vrow['formula'] == 'sum(total_budget)'
    assert vrow['time_field'] == 'year'
    assert vrow['source_refs'][0]['dataset_id'] == ds_id
    assert not vrow['confirmed_by'] and not vrow['published_by']

    # 验收问题草案：expected 用真实数据算出的真值（2026 年两行 100.50 + 200.25）
    questions = {}
    for item in body['created']['acceptance_questions']:
        questions[item['metric_code']] = item
    assert set(questions) == {tb['code'], created_metrics['budget_amount']['code']}
    q_tb = questions[tb['code']]
    assert '2026' in q_tb['question'] and '工单预算合计' in q_tb['question']
    assert q_tb['pending'] is False
    assert q_tb['expected']['expect']['value'] == pytest.approx(300.75)
    assert q_tb['expected']['query']['period'] == '2026'
    q_ba = questions[created_metrics['budget_amount']['code']]
    assert q_ba['expected']['expect']['value'] == pytest.approx(130.25)
    saved_q = dict(_q('SELECT * FROM office.acceptance_question WHERE id = :i',
                      i=q_tb['id'])[0]._mapping)
    assert saved_q['scope_type'] == 'metric' and saved_q['scope_id'] == tb['id']
    assert saved_q['enabled'] == 1
    assert saved_q['expected']['expect']['value'] == pytest.approx(300.75)

    # 不发布、不改 cfg_active/cfg_release
    after_active, after_releases = _cfg_state()
    assert after_active == before_active and after_releases == before_releases
    snap = office_config.current('metrics') or {}
    assert tb['code'] not in {i.get('def', {}).get('code') for i in snap.get('metrics') or []}

    # 未发布不生效：问数 not_configured；验收问题试跑提示未确认
    res = semantic.query(env.holder['actor'], {'metric_code': tb['code'], 'period': '2026'})
    assert res['status'] == 'not_configured'
    r = env.client.post('/api/office/admin/acceptance-questions/%d/run' % q_tb['id'])
    assert r.status_code == 200, r.text
    run = r.json()
    assert run['passed'] is False
    assert run['error']['code'] == 'METRIC_NOT_CONFIRMED'


def test_draft_access_pack_pending_expected_and_existing_metric(env):
    ds = _introspect(env)
    ds_id = int(ds['id'])
    with chat_engine.begin() as conn:
        mid = int(conn.execute(text(
            "INSERT INTO office.metric_def (code, name, owner_login, status, created_by) "
            "VALUES ('t_ac63_existing_calc', '已有复杂口径', 'ac63_admin', 'draft', 'ac63_admin') "
            "RETURNING id")).scalar())
        conn.execute(text("""
            INSERT INTO office.metric_version
                (metric_id, version_no, status, formula, source_refs, dimensions, filters,
                 time_field)
            VALUES (:m, 1, 'draft', 'sum(total_budget) + sum(budget_amount)',
                    CAST(:refs AS jsonb), '[]'::jsonb, '[]'::jsonb, 'year')"""), {
            'm': mid, 'refs': json.dumps([{'dataset_id': ds_id, 'role': 'fact'}])})
    r = env.client.post('/api/office/admin/sources/%d/draft-access-pack' % env.source['id'])
    assert r.status_code == 200, r.text
    body = r.json()
    # 自动指标仍生成 2 个；已登记指标也生成验收问题，但复杂公式算不了 → 明确待管理员填
    assert len(body['created']['metrics']) == 2
    by_code = {x['metric_code']: x for x in body['created']['acceptance_questions']}
    assert 't_ac63_existing_calc' in by_code
    item = by_code['t_ac63_existing_calc']
    assert item['metric_id'] == mid
    assert item['pending'] is True
    assert '2026' in item['question'] and '已有复杂口径' in item['question']
    assert 'expect' not in item['expected']
    assert item['expected']['pending'] is True
    assert '待管理员填写期望值' in item['expected']['note']
    saved = dict(_q('SELECT * FROM office.acceptance_question WHERE id = :i',
                    i=item['id'])[0]._mapping)
    assert saved['scope_type'] == 'metric' and saved['scope_id'] == mid
    assert saved['expected']['pending'] is True


def test_draft_access_pack_idempotent(env):
    ds = _introspect(env)
    ds_id = int(ds['id'])
    url = '/api/office/admin/sources/%d/draft-access-pack' % env.source['id']
    first = env.client.post(url)
    assert first.status_code == 200, first.text
    one = first.json()
    assert len(one['created']['metrics']) == 2
    assert len(one['created']['acceptance_questions']) == 2
    assert len(one['created']['object_maps']) == 6
    assert one['fields']['updated']
    metric_count = int(_q("SELECT count(*) FROM office.metric_def WHERE code LIKE 't_ac63_%'")[0][0])
    q_count = int(_q('SELECT count(*) FROM office.acceptance_question WHERE scope_type = \'metric\' '
                     'AND scope_id IN (SELECT id FROM office.metric_def '
                     "WHERE code LIKE 't_ac63_%')")[0][0])

    second = env.client.post(url)
    assert second.status_code == 200, second.text
    two = second.json()
    assert two['created'] == {'object_maps': [], 'metrics': [], 'acceptance_questions': []}
    assert two['fields']['updated'] == []
    assert len(two['skipped']['metrics']) == 2
    assert all(x['reason'] == 'metric_exists' for x in two['skipped']['metrics'])
    assert len(two['skipped']['acceptance_questions']) == 2
    assert all(x['reason'] == 'acceptance_exists'
               for x in two['skipped']['acceptance_questions'])
    assert len(two['skipped']['object_maps']) == 6
    assert all(x['reason'] == 'exists' for x in two['skipped']['object_maps'])
    assert int(_q("SELECT count(*) FROM office.metric_def WHERE code LIKE 't_ac63_%'")[0][0]) \
        == metric_count
    assert int(_q('SELECT count(*) FROM office.acceptance_question WHERE scope_type = \'metric\' '
                  'AND scope_id IN (SELECT id FROM office.metric_def '
                  "WHERE code LIKE 't_ac63_%')")[0][0]) == q_count
    assert _fields(ds_id)['county_company_id']['display_name'] == '县公司ID'


def test_draft_access_pack_no_datasets_and_permission(env):
    # 还没读结构/登记数据集：不报错，明确提示
    r = env.client.post('/api/office/admin/sources/%d/draft-access-pack' % env.source['id'])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['datasets'] == []
    assert body['created'] == {'object_maps': [], 'metrics': [], 'acceptance_questions': []}
    assert any('暂无已登记数据集' in n for n in body['notes'])

    # 无 office.admin.config 功能码 → 403
    env.holder['actor'] = FakeActor('ac63_user', role_codes=('user',), is_admin=False, user_id=2)
    r = env.client.post('/api/office/admin/sources/%d/draft-access-pack' % env.source['id'])
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'FUNCTION_FORBIDDEN'


def _metric_code(dataset_code, field_name):
    base = ('%s__%s_sum' % (dataset_code, field_name)).lower()
    if len(base) <= 64:
        return base
    import hashlib

    digest = hashlib.sha1(base.encode('utf-8')).hexdigest()[:10]
    return base[:53] + '_' + digest
