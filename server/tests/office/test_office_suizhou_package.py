# -*- coding: utf-8 -*-
"""AP-02 验收：随州真实接入包 + 示例第二系统（本机 PG office_demo2）在隔离测试库上传/扫描/导入/问数。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
import yaml
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import bizsys
from app.office import cases as office_cases
from app.office import config as office_config
from app.office import init as office_init
from app.office import semantic

SUIZHOU_PACKAGE = Path(r'D:\秘书智能体\docs\06-口径与数据\2026-12-23-随州供电业务系统接入包.yaml')
LEDGER_PACKAGE = Path(r'D:\秘书智能体\docs\06-口径与数据\2026-12-23-示例台账系统接入包.yaml')


class FakeActor:
    type = 'user'

    def __init__(self, username='ap02_admin', role_codes=('admin',), is_admin=True, user_id=1):
        self.username = username
        self.display_name = username
        self.role_codes = list(role_codes)
        self.is_admin = is_admin
        self.user_id = user_id
        self.permissions = set()
        self.role_ids = []


WHO = {
    'sz010': {'dept_id': 39, 'roles': ['sz'], 'dept_chain': [39, 13, 1],
              'dept_subtree': [39], 'unit_ids': [1], 'station_ids': [25],
              'subtree_station_ids': [25]},
    'xgsyjb003': {'dept_id': 13, 'roles': ['cto'], 'dept_chain': [13, 1],
                  'dept_subtree': [13, 35, 36], 'unit_ids': [1], 'station_ids': [],
                  'subtree_station_ids': [25, 21]},
}


def _q(sql, **params):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), params).all()


def _clean():
    with chat_engine.begin() as conn:
        sys_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM office.biz_system WHERE code IN ('suizhou','demo_ledger')")).fetchall()]
        src_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM office.ds_source WHERE code LIKE 'suizhou__%' "
            "OR code LIKE 'demo_ledger__%'")).fetchall()]
        ds_ids = [int(r[0]) for r in conn.execute(text(
            'SELECT id FROM office.ds_dataset WHERE source_id = ANY(:ids)'),
            {'ids': src_ids}).fetchall()] if src_ids else []
        mids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM office.metric_def WHERE code LIKE 'suizhou.%' "
            "OR code LIKE 'demo_ledger.%'")).fetchall()]
        rids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM office.rule_def WHERE code LIKE 'suizhou.%' "
            "OR code LIKE 'demo_ledger.%'")).fetchall()]
        if ds_ids:
            conn.execute(text('DELETE FROM office.ds_object_map '
                              'WHERE source_dataset_id = ANY(:ids)'), {'ids': ds_ids})
            conn.execute(text("DELETE FROM office.acceptance_question WHERE scope_type = 'dataset' "
                              'AND scope_id = ANY(:ids)'), {'ids': ds_ids})
        if mids:
            conn.execute(text("DELETE FROM office.acceptance_question WHERE scope_type = 'metric' "
                              'AND scope_id = ANY(:ids)'), {'ids': mids})
            conn.execute(text('DELETE FROM office.metric_def WHERE id = ANY(:ids)'), {'ids': mids})
        if rids:
            conn.execute(text("DELETE FROM office.acceptance_question WHERE scope_type = 'rule' "
                              'AND scope_id = ANY(:ids)'), {'ids': rids})
            conn.execute(text('DELETE FROM office.rule_def WHERE id = ANY(:ids)'), {'ids': rids})
        conn.execute(text("DELETE FROM office.case_def WHERE code = 'workorder.update'"))
        if sys_ids:
            conn.execute(text('DELETE FROM office.biz_system WHERE id = ANY(:ids)'),
                         {'ids': sys_ids})
        conn.execute(text("DELETE FROM office.access_credential "
                          "WHERE ref LIKE 'PKG_suizhou%' OR ref LIKE 'PKG_demo_ledger%'"))
        if src_ids:
            conn.execute(text('DELETE FROM office.ds_source WHERE id = ANY(:ids)'),
                         {'ids': src_ids})
        conn.execute(text("DELETE FROM office.data_policy WHERE updated_by = 'ap02_admin'"))
        conn.execute(text("DELETE FROM office.function_grant WHERE updated_by = 'ap02_admin'"))
        conn.execute(text("DELETE FROM office.module_run WHERE input->>'metric_code' "
                          "LIKE 'suizhou.%' OR input->>'metric_code' LIKE 'demo_ledger.%' "
                          "OR input::text LIKE '%AP02%'"))
        conn.execute(text("DELETE FROM office.config_gap WHERE missing_ref LIKE 'suizhou.%' "
                          "OR missing_ref LIKE 'demo_ledger.%'"))
        conn.execute(text('DELETE FROM office.cfg_active'))
        conn.execute(text('DELETE FROM office.cfg_release'))
        conn.execute(text("DELETE FROM base.audit_log WHERE actor_name = 'ap02_admin'"))
    try:
        office_init.ensure()
        office_cases.ensure_defaults()
    except Exception:                                    # noqa: BLE001
        pass
    office_config.invalidate()


def _client(holder):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.deps import get_current_actor
    from app.office import admin_data_api

    app = FastAPI()
    app.include_router(admin_data_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)


def _suizhou_dsn():
    from app.secretary import config as sec

    db = dict(sec.DB or {})
    return 'mysql+pymysql://%s:%s@%s:%s/%s' % (
        quote(str(db.get('user') or ''), safe=''),
        quote(str(db.get('password') or ''), safe=''),
        db.get('host'), int(db.get('port') or 3306), 'dlj_data')


def _mysql_one(sql):
    from app.secretary import config as sec
    import pymysql

    db = dict(sec.DB or {})
    conn = pymysql.connect(host=db['host'], port=int(db.get('port') or 3306), user=db['user'],
                           password=db['password'], database=db.get('db') or 'ai_data',
                           charset='utf8mb4', read_timeout=20)
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            row = cur.fetchone()
            return row[0] if row else None
    finally:
        conn.close()


def _pg_one(dbname, sql):
    import psycopg

    with psycopg.connect(host='127.0.0.1', port=5434, user='postgres', dbname=dbname) as c:
        row = c.execute(sql).fetchone()
        return row[0] if row else None


def _loose(v):
    return float(v) if v is not None else None


@pytest.fixture
def env(monkeypatch):
    bizsys.ensure_schema()
    office_init.ensure()
    _clean()
    from app.services import identity

    def fake_who(login):
        base = {'login': login, 'name': login, 'employee_id': 1, 'dept_id': 0, 'roles': [],
                'level': -1, 'dept_chain': [], 'dept_subtree': [], 'unit_ids': [],
                'station_ids': [], 'subtree_station_ids': []}
        base.update(WHO.get(login, {}))
        return base

    monkeypatch.setattr(identity, 'who', fake_who)
    identity.CACHE.clear()
    holder = {'actor': FakeActor('ap02_admin', role_codes=('admin',), is_admin=True, user_id=1)}
    e = SimpleNamespace(holder=holder, client=_client(holder))
    try:
        yield e
    finally:
        _clean()


def _upload(env, path: Path, credentials: dict, *, auto_scan=True):
    content = path.read_text(encoding='utf-8')
    return env.client.post('/api/office/admin/access-packages', json={
        'content': content, 'format': 'yaml', 'filename': path.name,
        'credentials': credentials, 'auto_scan': auto_scan})


def _query(actor, code, period):
    return semantic.query(actor, {'metric_code': code, 'period': period})


def _value(res):
    assert res['status'] == 'ok', res
    return res['rows'][0][res['columns'][-1]]


def test_suizhou_real_package_scan_import_and_query(env):
    r = _upload(env, SUIZHOU_PACKAGE, {'SUZHOU_DB_RO': _suizhou_dsn()})
    assert r.status_code == 200, r.text
    body = r.json()
    assert 'mysql+pymysql://' not in json.dumps(body, ensure_ascii=False)
    assert body['scan_status'] == 'done', body.get('scan_result', {}).get('errors')
    scan = body['scan_result']
    assert scan['ok'] is True
    con = {c['key']: c for c in scan['connections']}
    assert set(con) == {'api', 'db_dlj', 'db_ai'}
    assert all(c['ok'] for c in con.values()), scan['connections']
    assert {t['name'] for t in scan['tables']} == {
        't_power_work_order', 't_power_company_budget_result', 't_power_ai_work_order'}
    tmap = {t['name']: t for t in scan['tables']}
    assert tmap['t_power_work_order']['dataset_code'] == 'suizhou__t_power_work_order'
    assert tmap['t_power_work_order']['locator']['schema'] == 'dlj_data'
    assert tmap['t_power_company_budget_result']['locator']['schema'] == 'dlj_data'
    assert tmap['t_power_ai_work_order']['locator']['schema'] == 'ai_data'
    wo_fields = {f['source_name']: f for f in tmap['t_power_work_order']['fields']}
    assert 'deleted_flag' in wo_fields and 'create_time' in wo_fields
    assert wo_fields['power_company_id']['mapped_object_type'] == 'org'
    assert wo_fields['power_company_id']['mapped_object_field'] == '所'
    assert wo_fields['budget_total']['semantic_role'] == 'measure'
    ai_fields = {f['source_name']: f for f in tmap['t_power_ai_work_order']['fields']}
    assert 'deleted_flag' not in ai_fields and 'create_time' not in ai_fields
    assert ai_fields['work_status']['semantic_role'] == 'dimension'
    assert {m['code'] for m in scan['metrics']} == {
        'wo_count', 'wo_budget_total', 'budget_amount_total', 'ai_wo_count'}
    assert scan['cases'][0]['code'] == 'workorder.update'
    assert scan['cases'][0]['system'] == 'suizhou'
    assert {q['ref'] for q in scan['acceptance_questions']} == {
        'wo_count', 'budget_amount_total', 'ai_wo_count'}
    assert scan['docs'] and len(scan['docs']) == 3

    r = env.client.post('/api/office/admin/access-packages/%d/import' % body['id'])
    assert r.status_code == 200, r.text
    imp = r.json()['import']
    assert imp['system_code'] == 'suizhou'
    assert imp['deferred_cases'] == [] and imp['case_def_ids'].get('workorder.update')
    assert r.json()['package']['import_status'] == 'imported'
    assert set(imp['created']['sources']) == {'suizhou__api', 'suizhou__db_dlj',
                                             'suizhou__db_ai'}
    assert set(imp['created']['datasets']) == {
        'suizhou__t_power_work_order', 'suizhou__t_power_company_budget_result',
        'suizhou__t_power_ai_work_order'}
    assert set(imp['created']['metrics']) == {
        'suizhou.wo_count', 'suizhou.wo_budget_total', 'suizhou.budget_amount_total',
        'suizhou.ai_wo_count'}
    # 事项落 CASE-01 case_def 并挂系统
    cd = _q("SELECT id, code, system, version_no FROM office.case_def "
            "WHERE code = 'workorder.update'")
    assert len(cd) == 1 and cd[0][2] == 'suizhou'
    item = _q("SELECT item_id FROM office.biz_system_item WHERE system_id = :s "
              "AND item_type = 'case' AND item_key = 'workorder.update'",
              s=imp['system_id'])
    assert item and int(item[0][0]) == int(cd[0][0])
    assert imp['case_def_ids']['workorder.update'] == int(cd[0][0])

    # 接入包导入后的 case_def 与 CASE-01 最终默认实现一致
    imported = office_cases.get_def(code='workorder.update')
    default = office_cases.default_case_defs()[0]
    for key in ('code', 'name', 'description', 'system', 'trigger', 'slots', 'identity',
                'knowledge', 'read', 'validate', 'write', 'confirm', 'follow_up'):
        assert imported[key] == default[key], (key, imported.get(key), default.get(key))
    for text_ok in ('把工单 833 改成已处理', '把工单 833 改成施工中',
                    '把工单状态改一下，工单 833 改成已处理'):
        assert office_cases.trigger_score(imported, text_ok) > 0, text_ok
    assert office_cases.trigger_score(imported, '把工单 101 改成验收完成') == 0
    # 重扫/重导不报错，事项仍落同一 case_def
    r = env.client.post('/api/office/admin/access-packages/%d/scan' % body['id'])
    assert r.status_code == 200, r.text
    r = env.client.post('/api/office/admin/access-packages/%d/import' % body['id'])
    assert r.status_code == 200, r.text
    imp_again = r.json()['import']
    assert imp_again['deferred_cases'] == []
    assert imp_again['case_def_ids'].get('workorder.update') == imp['case_def_ids']['workorder.update']

    actor = env.holder['actor']
    # 指标真实值与同库同 SQL 直查一致
    direct = {
        'suizhou.wo_count': _mysql_one(
            "select count(*) from dlj_data.t_power_work_order where deleted_flag='0' "
            "and create_time >= '2026-01-01' and create_time < '2027-01-01'"),
        'suizhou.wo_budget_total': _mysql_one(
            "select coalesce(sum(budget_total),0) from dlj_data.t_power_work_order "
            "where deleted_flag='0' and create_time >= '2026-01-01' "
            "and create_time < '2027-01-01'"),
        'suizhou.budget_amount_total': _mysql_one(
            "select coalesce(sum(budget_amount),0) from dlj_data.t_power_company_budget_result "
            "where deleted_flag=0 and year='2026'"),
        'suizhou.ai_wo_count': _mysql_one(
            "select count(*) from ai_data.t_power_ai_work_order where year='2026'"),
    }
    assert int(direct['suizhou.wo_count']) == 1225
    assert _loose(direct['suizhou.wo_budget_total']) == pytest.approx(38576592.35)
    assert _loose(direct['suizhou.budget_amount_total']) == pytest.approx(27500000.00)
    assert int(direct['suizhou.ai_wo_count']) == 1150
    for code, want in direct.items():
        got = _value(_query(actor, code, '2026'))
        if isinstance(want, int):
            assert int(got) == int(want), code
        else:
            assert _loose(got) == pytest.approx(_loose(want)), code
    # 验收问题按包内真值通过
    for qid in imp['created']['acceptance_questions']:
        r = env.client.post('/api/office/admin/acceptance-questions/%d/run' % qid)
        assert r.status_code == 200, r.text
        run = r.json()
        assert run['passed'] is True, run
        assert run['module_run_id']

    # 数据范围：sz010 所 25 / xgsyjb003 县 1
    sz = FakeActor('sz010', role_codes=('user',), is_admin=False, user_id=101)
    got_sz = int(_value(_query(sz, 'suizhou.wo_count', '2026')))
    direct_sz = int(_mysql_one(
        "select count(*) from dlj_data.t_power_work_order where deleted_flag='0' "
        "and create_time >= '2026-01-01' and create_time < '2027-01-01' "
        "and power_company_id=25"))
    assert got_sz == direct_sz == 17
    county = FakeActor('xgsyjb003', role_codes=('user',), is_admin=False, user_id=102)
    got_cb = _loose(_value(_query(county, 'suizhou.budget_amount_total', '2026')))
    got_ai = int(_value(_query(county, 'suizhou.ai_wo_count', '2026')))
    direct_cb = _loose(_mysql_one(
        "select coalesce(sum(budget_amount),0) from dlj_data.t_power_company_budget_result "
        "where deleted_flag=0 and year='2026' and county_company_id=1"))
    direct_ai = int(_mysql_one(
        "select count(*) from ai_data.t_power_ai_work_order "
        "where year='2026' and county_company_id=1"))
    assert got_cb == pytest.approx(direct_cb) == pytest.approx(9000000.00)
    assert got_ai == direct_ai == 266


def test_two_systems_coexist_and_ledger_query(env):
    # 先接入随州，再接入示例台账（两个系统并存，来源可区分）
    r = _upload(env, SUIZHOU_PACKAGE, {'SUZHOU_DB_RO': _suizhou_dsn()})
    assert r.status_code == 200, r.text
    b1 = r.json()
    assert b1['scan_status'] == 'done'
    r = env.client.post('/api/office/admin/access-packages/%d/import' % b1['id'])
    assert r.status_code == 200, r.text

    r = _upload(env, LEDGER_PACKAGE, {'DEMO2_DB_RO': 'postgresql+psycopg://postgres@127.0.0.1:5434/office_demo2'})
    assert r.status_code == 200, r.text
    b2 = r.json()
    assert b2['scan_status'] == 'done', b2.get('scan_result', {}).get('errors')
    scan2 = b2['scan_result']
    assert scan2['connections'][0]['ok'] is True
    assert [t['name'] for t in scan2['tables']] == ['ledger_ledger']
    assert scan2['metrics'][0]['code'] == 'ledger_amount_total'
    assert scan2['cases'] == []
    assert b2['parsed']['system']['description'].startswith('示例第二系统')
    r = env.client.post('/api/office/admin/access-packages/%d/import' % b2['id'])
    assert r.status_code == 200, r.text
    imp2 = r.json()['import']
    assert imp2['system_code'] == 'demo_ledger'
    assert 'demo_ledger__ledger_ledger' in imp2['created']['datasets']
    assert 'demo_ledger.ledger_amount_total' in imp2['created']['metrics']
    assert imp2['case_def_ids'] == {}

    actor = env.holder['actor']
    # 示例第二系统某期间金额合计与直查 office_demo2 一致
    for period, want in (('2026-11', 4300.50), ('2026-12', 6000.25)):
        got = _loose(_value(_query(actor, 'demo_ledger.ledger_amount_total', period)))
        direct = _loose(_pg_one('office_demo2', (
            "select coalesce(sum(amount),0) from public.ledger_ledger "
            "where period >= '%s-01' and period < (date '%s-01' + interval '1 month')"
            % (period, period))))
        assert got == pytest.approx(direct) == pytest.approx(want)
    # 随州系统在同一配置下仍可问数
    assert int(_value(_query(actor, 'suizhou.wo_count', '2026'))) == 1225

    systems = env.client.get('/api/office/admin/biz-systems').json()['items']
    by_code = {s['code']: s for s in systems}
    assert {'suizhou', 'demo_ledger'} <= set(by_code)
    assert by_code['suizhou']['name'] == '随州供电业务系统'
    assert by_code['demo_ledger']['name'] == '本地示例台账系统'
    assert by_code['suizhou']['metric_count'] == 4
    assert by_code['demo_ledger']['metric_count'] == 1
    assert by_code['demo_ledger']['case_count'] == 0
    # 来源区分：指标编码前缀/系统关联
    assert by_code['suizhou']['dataset_count'] == 3
    assert by_code['demo_ledger']['dataset_count'] == 1
