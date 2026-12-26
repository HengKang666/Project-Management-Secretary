# -*- coding: utf-8 -*-
"""AP-01 接入包验收：规范/解析/校验、扫描（API+DB 连通/结构/草案）、导入、凭证不回显、幂等、版本、多系统。"""
from __future__ import annotations

import base64
import io
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import yaml
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import bizsys
from app.office import config as office_config
from app.office import init as office_init
from app.office import semantic


class FakeActor:
    type = 'user'

    def __init__(self, username='ap01_admin', role_codes=('admin',), is_admin=True, user_id=1):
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
        sys_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM office.biz_system WHERE code LIKE 't_ap01%'")).fetchall()]
        src_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM office.ds_source WHERE code LIKE 't_ap01%'")).fetchall()]
        ds_ids = [int(r[0]) for r in conn.execute(text(
            'SELECT id FROM office.ds_dataset WHERE source_id = ANY(:ids)'),
            {'ids': src_ids}).fetchall()] if src_ids else []
        mids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM office.metric_def WHERE code LIKE 't_ap01%.%'")).fetchall()]
        rids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM office.rule_def WHERE code LIKE 't_ap01%.%'")).fetchall()]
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
        conn.execute(text("DELETE FROM office.acceptance_question WHERE question LIKE 'AP01%'"))
        conn.execute(text("DELETE FROM office.case_def WHERE code LIKE 't_ap01%'"))
        if sys_ids:
            conn.execute(text('DELETE FROM office.biz_system WHERE id = ANY(:ids)'),
                         {'ids': sys_ids})
        conn.execute(text("DELETE FROM office.access_credential WHERE ref LIKE 'PKG_t_ap01%'"))
        if src_ids:
            conn.execute(text('DELETE FROM office.ds_source WHERE id = ANY(:ids)'),
                         {'ids': src_ids})
        conn.execute(text("DELETE FROM office.data_policy WHERE updated_by = 'ap01_admin'"))
        conn.execute(text("DELETE FROM office.function_grant WHERE updated_by = 'ap01_admin'"))
        conn.execute(text("DELETE FROM office.module_run WHERE input->>'metric_code' "
                          "LIKE 't_ap01%.%' OR input::text LIKE '%AP01%'"))
        conn.execute(text("DELETE FROM office.config_gap WHERE missing_ref LIKE 't_ap01%.%' "
                          "OR missing_ref LIKE 't_ap01%'"))
        conn.execute(text('DELETE FROM office.cfg_active'))
        conn.execute(text('DELETE FROM office.cfg_release'))
        conn.execute(text("DELETE FROM base.audit_log WHERE actor_name = 'ap01_admin'"))
    try:
        office_init.ensure()
    except Exception:                                    # noqa: BLE001
        pass
    office_config.invalidate()


def _create_schema():
    with chat_engine.begin() as conn:
        conn.execute(text('DROP SCHEMA IF EXISTS ap01_src CASCADE'))
        conn.execute(text('CREATE SCHEMA ap01_src'))
        conn.execute(text(
            'CREATE TABLE ap01_src.t_orders ('
            'id int PRIMARY KEY, county_company_id int, county_company_name text, '
            'power_station_id int, power_station_name text, power_area_id int, '
            'power_area_name text, year char(4), work_status text, '
            'total_budget numeric(12,2), create_time timestamp, phone varchar(32), '
            'remark text, deleted_flag int)'))
        conn.execute(text(
            "INSERT INTO ap01_src.t_orders VALUES "
            "(1, 1, '广水市供电公司', 25, '关庙供电所', 101, '关庙台区', '2026', '7', "
            "100.50, '2026-01-10 09:00:00', '13800000001', '备注1', 0),"
            "(2, 1, '广水市供电公司', 25, '关庙供电所', 101, '关庙台区', '2026', '3', "
            "200.25, '2026-02-11 10:00:00', '13800000002', '备注2', 0),"
            "(3, 2, '随县供电公司', 31, '厉山供电所', 102, '厉山台区', '2025', '7', "
            "50.00, '2025-03-12 11:00:00', '13800000003', '备注3', 0)"))


def _drop_schema():
    with chat_engine.begin() as conn:
        conn.execute(text('DROP SCHEMA IF EXISTS ap01_src CASCADE'))


class _Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith('/health'):
            self._send(200, {'ok': True})
        elif self.path.startswith('/orders'):
            self._send(200, {'data': {'rows': [{'id': 1}], 'total': 1}})
        else:
            self._send(404, {'ok': False})

    def do_POST(self):
        self._send(200, {'ok': True})

    def log_message(self, *args):                        # noqa: D102
        return


@pytest.fixture
def env(monkeypatch):
    bizsys.ensure_schema()
    office_init.ensure()
    _clean()
    _create_schema()
    server = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    dsn = os.environ.get('TEST_DATABASE_URL') or os.environ['DATABASE_URL']
    monkeypatch.delenv('OFFICE_DB_READONLY_DSN', raising=False)
    holder = {'actor': FakeActor('ap01_admin', role_codes=('admin',), is_admin=True, user_id=1)}
    client = _client(holder)
    e = SimpleNamespace(port=int(server.server_address[1]), dsn=dsn, holder=holder,
                        client=client)
    try:
        yield e
    finally:
        server.shutdown()
        server.server_close()
        _clean()
        _drop_schema()


def _client(holder):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.deps import get_current_actor
    from app.office import admin_data_api

    app = FastAPI()
    app.include_router(admin_data_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)


def _package(port: int, code: str = 't_ap01', ref: str = 'AP01_DB_RO', with_excel_metric=True):
    pkg = {
        'package_version': 1,
        'system': {'code': code, 'name': 'AP01 测试系统', 'owner': 'ap01_admin',
                   'description': '接入包通用引擎测试', 'env': 'test'},
        'connections': [
            {'key': 'api', 'type': 'http', 'base_url': 'http://127.0.0.1:%d' % port,
             'test_path': '/health', 'auth': {'mode': 'none'}},
            {'key': 'db', 'type': 'postgres', 'host': '127.0.0.1', 'port': 5434,
             'schema': 'ap01_src', 'readonly': True, 'credential_ref': ref},
        ],
        'apis': [
            {'key': 'orders.get', 'name': '查询工单', 'method': 'POST', 'path': '/orders/get',
             'mode': 'read', 'connection': 'api', 'object': 'work_order',
             'input': {'properties': {'id': {'type': 'integer'}}},
             'output': {'properties': {'id': {'type': 'integer'}}}},
            {'key': 'orders.update', 'name': '修改工单', 'method': 'POST',
             'path': '/orders/update', 'mode': 'write', 'connection': 'api', 'risk': 'L2',
             'confirm': True, 'object': 'work_order'},
        ],
        'tables': [
            {'name': 't_orders', 'connection': 'db', 'object': 'work_order',
             'time_field': 'year', 'description': '工单表',
             'org_fields': {'station': 'power_station_id', 'county': 'county_company_id'}},
        ],
        'metrics': [
            {'code': 'wo_count', 'name': '工单数', 'formula': 'count(id)', 'table': 't_orders',
             'dimensions': ['work_status', 'power_station_id', 'county_company_id'],
             'time_field': 'year', 'unit': '个', 'synonyms': ['工单数量'],
             'owner': 'ap01_admin', 'definition': '工单数量'},
            {'code': 'wo_budget', 'name': '工单预算合计', 'formula': 'sum(total_budget)',
             'table': 't_orders',
             'dimensions': ['work_status', 'power_station_id', 'county_company_id'],
             'time_field': 'year', 'unit': '元', 'owner': 'ap01_admin'},
        ],
        'cases': [
            {'code': 't_ap01_case', 'name': '工单状态变更', 'owner': 'ap01_admin',
             'examples': ['把工单 1 的状态改成已处理'],
             'slots': {'wo_id': {'ask': '哪张工单？', 'type': 'integer', 'required': True},
                       'target': {'ask': '改成什么状态？', 'type': 'string', 'required': True}},
             'read': ['orders.get'], 'write': 'orders.update',
             'confirm': {'title': '确认修改工单', 'fields': ['wo_id', 'target']},
             'follow_up': {'notify': ['ap01_admin']}},
        ],
        'rules': [
            {'code': 'wo_budget_positive', 'name': '工单预算必须大于0', 'kind': 'prescreen',
             'condition': {'all': [{'field': 'total_budget', 'op': '>', 'value': 0}]},
             'severity': 'warn', 'message': '工单预算异常', 'suggestion': '检查预算',
             'owner': 'ap01_admin'},
        ],
        'permissions': {
            'functions': [{'role': 'user', 'function': 'office.module.data_query',
                           'allowed': True}],
            'data_policies': [{'subject_type': 'role', 'subject_value': 'admin',
                               'table': 't_orders', 'scope_kind': 'all'}],
        },
        'acceptance_questions': [
            {'scope': 'metric', 'ref': 'wo_count', 'question': 'AP01 2026 年工单数是多少？',
             'expected': {'query': {'period': '2026'}, 'expect': {'value': 2}}},
            {'scope': 'metric', 'ref': 'wo_budget', 'question': 'AP01 工单预算合计（待填）',
             'expected': {}},
        ],
        'docs': [{'name': '工单流程说明', 'path': 'docs/wo.md', 'kind': 'process'}],
    }
    return pkg


def _xlsx_b64():
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = '指标口径'
    ws.append(['指标编码', '名称', '公式', '来源表', '维度', '时间字段', '单位', '同义词'])
    ws.append(['wo_budget_excel', '工单预算（Excel口径）', 'sum(total_budget)', 't_orders',
               'work_status,power_station_id', 'year', '元', '预算'])
    bio = io.BytesIO()
    wb.save(bio)
    return base64.b64encode(bio.getvalue()).decode('ascii')


def _upload(env, content: str, *, fmt='yaml', credentials=None, attachments=None,
            auto_scan=True):
    return env.client.post('/api/office/admin/access-packages', json={
        'content': content, 'format': fmt, 'filename': '接入包.' + fmt,
        'credentials': credentials or {},
        'attachments': attachments or [], 'auto_scan': auto_scan})


def test_upload_scan_import_credentials_and_real_query(env):
    pkg = _package(env.port)
    content = yaml.safe_dump(pkg, allow_unicode=True, sort_keys=False)
    r = _upload(env, content, fmt='yaml', credentials={'AP01_DB_RO': env.dsn},
                attachments=[{'filename': '口径表.xlsx', 'content_base64': _xlsx_b64()}])
    assert r.status_code == 200, r.text
    body = r.json()
    assert env.dsn not in json.dumps(body, ensure_ascii=False)
    assert body['version_no'] == 1
    assert body['parse_status'] == 'ok' and body['scan_status'] == 'done', body.get('scan_result')
    assert body['credentials_configured'] == ['AP01_DB_RO']
    assert body['attachments'][0]['filename'] == '口径表.xlsx'
    assert body['attachments'][0]['metrics_parsed'] == 1
    assert body['raw_content'] == content
    # raw 中无明文凭证，密文在独立表且不回显
    assert 'AP01_DB_RO' in body['raw_content'] and env.dsn not in body['raw_content']
    cred = _q("SELECT ref, value_enc FROM office.access_credential WHERE ref = :r",
              r='PKG_t_ap01_AP01_DB_RO')
    assert len(cred) == 1 and cred[0][1] and env.dsn not in cred[0][1]

    scan = body['scan_result']
    assert scan['ok'] is True
    assert {c['key'] for c in scan['connections']} == {'api', 'db'}
    assert all(c['ok'] for c in scan['connections'])
    assert scan['summary']['tables'] == 1 and scan['summary']['apis'] == 2
    assert {m['code'] for m in scan['metrics']} == {'wo_count', 'wo_budget', 'wo_budget_excel'}
    table = scan['tables'][0]
    assert table['dataset_code'] == 't_ap01__t_orders'
    assert table['default_scope'] == {'org_field': 'power_station_id',
                                      'unit_field': 'county_company_id'}
    fields = {f['source_name']: f for f in table['fields']}
    assert fields['county_company_id']['mapped_object_type'] == 'org'
    assert fields['county_company_id']['mapped_object_field'] == '县'
    assert fields['power_station_id']['mapped_object_field'] == '所'
    assert fields['id']['mapped_object_type'] == 'work_order'
    assert fields['id']['mapped_object_field'] == 'id'
    assert fields['total_budget']['semantic_role'] == 'measure'
    assert fields['phone']['sensitive_level'] == 'sensitive'
    assert scan['summary']['object_maps'] >= 6
    assert scan['cases'][0]['code'] == 't_ap01_case'
    assert scan['rules'][0]['code'] == 'wo_budget_positive'
    assert {q['ref'] for q in scan['acceptance_questions']} == {'wo_count', 'wo_budget'}
    pending = {q['ref']: q for q in scan['acceptance_questions']}['wo_budget']
    assert pending['pending'] is True

    pkg_id = body['id']
    r = env.client.post('/api/office/admin/access-packages/%d/import' % pkg_id)
    assert r.status_code == 200, r.text
    imp = r.json()['import']
    assert imp['system_code'] == 't_ap01'
    assert 't_ap01__db' in imp['created']['sources']
    assert 't_ap01__t_orders' in imp['created']['datasets']
    assert set(imp['created']['metrics']) == {
        't_ap01.wo_count', 't_ap01.wo_budget', 't_ap01.wo_budget_excel'}
    assert 't_ap01.wo_budget_positive' in imp['created']['rules']
    assert len(imp['created']['acceptance_questions']) == 2
    assert imp['deferred_cases'] == []
    assert imp['created']['cases'] == ['t_ap01_case']
    assert r.json()['package']['import_status'] == 'imported'
    cd = _q("SELECT id, system FROM office.case_def WHERE code = 't_ap01_case'")
    assert len(cd) == 1 and cd[0][1] == 't_ap01'
    assert imp['batch_id']

    # 指标/数据集/字段/对象映射/规则落库
    mt = {r._mapping['code']: dict(r._mapping) for r in _q(
        "SELECT m.code, m.status, m.current_version_id, v.status AS vstatus, v.formula, "
        "v.time_field FROM office.metric_def m JOIN office.metric_version v "
        "ON v.id = m.current_version_id WHERE m.code LIKE 't_ap01.%'")}
    assert set(mt) == {'t_ap01.wo_count', 't_ap01.wo_budget', 't_ap01.wo_budget_excel'}
    assert all(x['status'] == 'active' and x['vstatus'] == 'published' for x in mt.values())
    assert mt['t_ap01.wo_count']['formula'] == 'count(id)'
    assert mt['t_ap01.wo_budget']['formula'] == 'sum(total_budget)'
    assert mt['t_ap01.wo_budget']['time_field'] == 'year'
    ds = _q("SELECT id, status, default_scope FROM office.ds_dataset "
            "WHERE code = 't_ap01__t_orders'")[0]
    assert ds[1] == 'active' and ds[2]['org_field'] == 'power_station_id'
    assert int(_q("SELECT count(*) FROM office.ds_field WHERE dataset_id = :d", d=ds[0])[0][0]) >= 10
    assert int(_q("SELECT count(*) FROM office.ds_object_map WHERE source_dataset_id = :d",
                  d=ds[0])[0][0]) >= 6
    assert _q("SELECT status FROM office.rule_def WHERE code = 't_ap01.wo_budget_positive'")[0][0] \
        == 'active'
    assert _q("SELECT status FROM office.rule_version WHERE rule_id = "
              "(SELECT id FROM office.rule_def WHERE code = 't_ap01.wo_budget_positive')")[0][0] \
        == 'published'

    # 导入即问数可用：真实数据 2026 年 2 条、预算合计 300.75
    actor = env.holder['actor']
    res = semantic.query(actor, {'metric_code': 't_ap01.wo_count', 'period': '2026'})
    assert res['status'] == 'ok'
    assert res['rows'][0][res['columns'][-1]] == 2
    res2 = semantic.query(actor, {'metric_code': 't_ap01.wo_budget', 'period': '2026'})
    assert res2['rows'][0][res2['columns'][-1]] == pytest.approx(300.75)

    # 验收问题可试跑（真值）
    qid = imp['created']['acceptance_questions'][0]
    r = env.client.post('/api/office/admin/acceptance-questions/%d/run' % qid)
    assert r.status_code == 200, r.text
    run = r.json()
    assert run['passed'] is True and run['checks'][0]['actual'] == 2

    # 业务系统列表/详情与挂接项
    systems = env.client.get('/api/office/admin/biz-systems').json()['items']
    sys_row = next(s for s in systems if s['code'] == 't_ap01')
    assert sys_row['status'] == 'active' and sys_row['metric_count'] == 3
    assert sys_row['dataset_count'] == 1 and sys_row['api_count'] == 2
    assert sys_row['case_count'] == 1 and sys_row['rule_count'] == 1
    detail = env.client.get('/api/office/admin/biz-systems/%d' % sys_row['id']).json()
    assert detail['items']['case'][0]['item_key'] == 't_ap01_case'
    assert detail['items']['case'][0]['item_id'] == cd[0][0]
    cases = env.client.get('/api/office/admin/biz-systems/%d/cases' % sys_row['id']).json()
    assert cases['items'][0]['write']['action_id'] == 'orders.update'
    # 凭证不回显在系统详情
    assert env.dsn not in json.dumps(detail, ensure_ascii=False)


def test_import_idempotent_and_new_version(env):
    content = yaml.safe_dump(_package(env.port), allow_unicode=True, sort_keys=False)
    r = _upload(env, content, credentials={'AP01_DB_RO': env.dsn})
    assert r.status_code == 200, r.text
    pkg = r.json()
    pkg_id = pkg['id']
    first = env.client.post('/api/office/admin/access-packages/%d/import' % pkg_id)
    assert first.status_code == 200, first.text
    counts = {
        'sources': int(_q("SELECT count(*) FROM office.ds_source WHERE code LIKE 't_ap01%'")[0][0]),
        'datasets': int(_q("SELECT count(*) FROM office.ds_dataset "
                           "WHERE code LIKE 't_ap01%'")[0][0]),
        'metrics': int(_q("SELECT count(*) FROM office.metric_def "
                          "WHERE code LIKE 't_ap01.%'")[0][0]),
        'versions': int(_q("SELECT count(*) FROM office.metric_version v JOIN office.metric_def m "
                           "ON m.id = v.metric_id WHERE m.code LIKE 't_ap01.%'")[0][0]),
        'rules': int(_q("SELECT count(*) FROM office.rule_def "
                        "WHERE code LIKE 't_ap01.%'")[0][0]),
        'acceptance': int(_q("SELECT count(*) FROM office.acceptance_question "
                             "WHERE question LIKE 'AP01%'")[0][0]),
        'items': int(_q("SELECT count(*) FROM office.biz_system_item")[0][0]),
    }
    second = env.client.post('/api/office/admin/access-packages/%d/import' % pkg_id)
    assert second.status_code == 200, second.text
    imp2 = second.json()['import']
    assert imp2['created']['sources'] == [] and imp2['created']['datasets'] == []
    assert imp2['created']['metrics'] == [] and imp2['created']['rules'] == []
    # 幂等：版本数不增、验收题不重复、系统项不重复
    assert int(_q("SELECT count(*) FROM office.metric_version v JOIN office.metric_def m "
                  "ON m.id = v.metric_id WHERE m.code LIKE 't_ap01.%'")[0][0]) == counts['versions']
    assert int(_q("SELECT count(*) FROM office.acceptance_question "
                  "WHERE question LIKE 'AP01%'")[0][0]) == counts['acceptance']
    assert int(_q("SELECT count(*) FROM office.biz_system_item")[0][0]) == counts['items']

    # 编辑包 → 新版本 + 重新扫描 + 导入更新
    pkg2 = _package(env.port)
    pkg2['metrics'].append({'code': 'wo_max_budget', 'name': '单笔最大预算',
                            'formula': 'max(total_budget)', 'table': 't_orders',
                            'dimensions': ['work_status'], 'time_field': 'year', 'unit': '元'})
    r = env.client.put('/api/office/admin/access-packages/%d' % pkg_id, json={
        'content': json.dumps(pkg2, ensure_ascii=False), 'format': 'json',
        'credentials': {'AP01_DB_RO': env.dsn}, 'auto_scan': True})
    assert r.status_code == 200, r.text
    v2 = r.json()
    assert v2['version_no'] == 2 and v2['previous_package_id'] == pkg_id
    assert v2['scan_status'] == 'done'
    old = env.client.get('/api/office/admin/access-packages/%d' % pkg_id).json()
    assert old['version_no'] == 1 and old['raw_content'] == content
    r = env.client.post('/api/office/admin/access-packages/%d/import' % v2['id'])
    assert r.status_code == 200, r.text
    imp3 = r.json()['import']
    assert 't_ap01.wo_max_budget' in imp3['created']['metrics']
    assert int(_q("SELECT count(*) FROM office.metric_def WHERE code LIKE 't_ap01.%'")[0][0]) \
        == counts['metrics'] + 1
    detail = env.client.get('/api/office/admin/biz-systems/%d' % imp3['system_id']).json()
    assert detail['current_package_id'] == v2['id']
    assert len(detail['packages']) == 2
    assert {p['version_no'] for p in detail['packages']} == {1, 2}


def test_multisystem_and_credentials_isolated(env):
    for code, ref in (('t_ap01', 'AP01_DB_RO'), ('t_ap01b', 'AP01B_DB_RO')):
        pkg = _package(env.port, code=code, ref=ref)
        pkg['metrics'] = [pkg['metrics'][0]]
        pkg['cases'] = []
        pkg['acceptance_questions'] = []
        pkg['docs'] = []
        content = json.dumps(pkg, ensure_ascii=False)
        r = _upload(env, content, fmt='json', credentials={ref: env.dsn})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body['scan_status'] == 'done', body.get('scan_result')
        r = env.client.post('/api/office/admin/access-packages/%d/import' % body['id'])
        assert r.status_code == 200, r.text
        assert r.json()['import']['system_code'] == code
    systems = env.client.get('/api/office/admin/biz-systems').json()['items']
    codes = {s['code'] for s in systems}
    assert {'t_ap01', 't_ap01b'} <= codes
    assert int(_q("SELECT count(*) FROM office.ds_dataset "
                  "WHERE code IN ('t_ap01__t_orders','t_ap01b__t_orders')")[0][0]) == 2
    assert int(_q("SELECT count(*) FROM office.metric_def "
                  "WHERE code IN ('t_ap01.wo_count','t_ap01b.wo_count')")[0][0]) == 2
    # 两个系统各自凭证都还能解开，互不覆盖
    assert int(_q("SELECT count(*) FROM office.access_credential WHERE ref IN "
                  "('PKG_t_ap01_AP01_DB_RO','PKG_t_ap01b_AP01B_DB_RO')")[0][0]) == 2
    rows = _q("SELECT value_enc FROM office.access_credential WHERE ref LIKE 'PKG_t_ap01%'")
    assert all(env.dsn not in r[0] for r in rows)


def test_empty_schema_auto_creates_tables_and_404():
    """全新库（biz 表不存在）时查询入口自动建表，返回空态；不存在的 id 返回 404。"""
    office_init.ensure()
    with chat_engine.begin() as conn:
        conn.execute(text('DROP TABLE IF EXISTS office.access_package CASCADE'))
        conn.execute(text('DROP TABLE IF EXISTS office.biz_system_item CASCADE'))
        conn.execute(text('DROP TABLE IF EXISTS office.biz_system CASCADE'))
        conn.execute(text('DROP TABLE IF EXISTS office.access_credential CASCADE'))
    bizsys.reset_schema_cache()
    holder = {'actor': FakeActor('ap01_admin', role_codes=('admin',), is_admin=True, user_id=1)}
    client = _client(holder)

    r = client.get('/api/office/admin/biz-systems')
    assert r.status_code == 200, r.text
    assert r.json()['items'] == [] and r.json()['total'] == 0
    r = client.get('/api/office/admin/access-packages')
    assert r.status_code == 200, r.text
    assert r.json()['items'] == [] and r.json()['total'] == 0

    for path in ('/api/office/admin/biz-systems/999999',
                 '/api/office/admin/biz-systems/999999/cases',
                 '/api/office/admin/access-packages/999999'):
        rr = client.get(path)
        assert rr.status_code == 404, (path, rr.status_code, rr.text)
    for path in ('/api/office/admin/access-packages/999999/scan',
                 '/api/office/admin/access-packages/999999/import'):
        rr = client.post(path)
        assert rr.status_code == 404, (path, rr.status_code, rr.text)
    rr = client.post('/api/office/admin/access-packages/999999/credentials',
                     json={'credentials': {'AP01_DB_RO': 'x'}})
    assert rr.status_code == 404, rr.text
    rr = client.patch('/api/office/admin/biz-systems/999999', json={'name': 'x'})
    assert rr.status_code == 404, rr.text

    with chat_engine.connect() as conn:
        tables = {row[0] for row in conn.execute(text(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'office' "
            "AND table_name IN ('biz_system', 'access_package', 'biz_system_item', "
            "'access_credential')")).fetchall()}
        counts = {t: int(conn.execute(text('SELECT count(*) FROM office.' + t)).scalar() or 0)
                  for t in tables}
    assert tables == {'biz_system', 'access_package', 'biz_system_item', 'access_credential'}
    assert all(v == 0 for v in counts.values()), counts


def test_package_validation_permission_and_scan_block(env):
    # 明文凭证/缺 system/版本不对 → 400 且不落库
    bad = _package(env.port)
    bad['connections'][1]['password'] = 'secret-value'
    r = _upload(env, yaml.safe_dump(bad, allow_unicode=True), credentials=None)
    assert r.status_code == 400
    detail = r.json()['detail']
    assert detail['code'] == 'BAD_PACKAGE'
    assert any('明文凭证' in e for e in detail['errors'])
    assert int(_q("SELECT count(*) FROM office.biz_system WHERE code = 't_ap01'")[0][0]) == 0
    assert int(_q("SELECT count(*) FROM office.access_package")[0][0]) == 0
    bad2 = {'package_version': 2, 'system': {'code': 't_ap01'}, 'connections': []}
    r = _upload(env, json.dumps(bad2), fmt='json')
    assert r.status_code == 400
    assert any('package_version' in e for e in r.json()['detail']['errors'])

    # 扫描失败（DB 连不上）→ 阻断导入
    broken = _package(env.port)
    content = yaml.safe_dump(broken, allow_unicode=True)
    r = _upload(env, content, credentials={
        'AP01_DB_RO': 'postgresql+psycopg://postgres@127.0.0.1:1/nope'})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b['scan_status'] == 'failed'
    assert any('连通失败' in e for e in b['scan_result']['errors'])
    r = env.client.post('/api/office/admin/access-packages/%d/import' % b['id'])
    assert r.status_code == 409
    assert r.json()['detail']['code'] in ('SCAN_REQUIRED', 'SCAN_FAILED')

    # 无 office.admin.config → 403（上传/列表）
    env.holder['actor'] = FakeActor('ap01_user', role_codes=('user',), is_admin=False,
                                    user_id=2)
    r = _upload(env, content)
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'FUNCTION_FORBIDDEN'
    assert env.client.get('/api/office/admin/biz-systems').status_code == 403

    # 无数据集时也允许上传解析/扫描（无表无连接即可）
    env.holder['actor'] = FakeActor('ap01_admin', role_codes=('admin',), is_admin=True, user_id=1)
    minimal = {'package_version': 1, 'system': {'code': 't_ap01min', 'name': '最小包'},
               'connections': [], 'apis': [], 'tables': [], 'metrics': [], 'cases': []}
    r = _upload(env, json.dumps(minimal), fmt='json')
    assert r.status_code == 200, r.text
    m = r.json()
    assert m['scan_status'] == 'done' and m['scan_result']['summary']['tables'] == 0
    # 清掉最小包系统（t_ap01min 不匹配 t_ap01%? 实际匹配 t_ap01%，由 fixture 清）
