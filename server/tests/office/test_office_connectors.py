# -*- coding: utf-8 -*-
"""DATA-01 连接器验收：api/db/file 连通测试、读结构草稿、凭证不泄露、只读与 admin 接口。"""
from __future__ import annotations

import csv
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import connectors, init as office_init
from app.office.connectors import api as api_connector
from app.office.connectors import db as db_connector
from app.office.connectors.base import ConnectorError


class FakeActor:
    type = 'user'

    def __init__(self, username='data01_admin', role_codes=('admin',), is_admin=True, user_id=1):
        self.username = username
        self.display_name = username
        self.role_codes = list(role_codes)
        self.is_admin = is_admin
        self.user_id = user_id
        self.permissions = set()
        self.role_ids = []


def _exec(sql: str, **params):
    with chat_engine.begin() as conn:
        return conn.execute(text(sql), params)


def _q(sql: str, **params):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), params).all()


def _clean():
    with chat_engine.begin() as conn:
        conn.execute(text("DELETE FROM office.ds_source WHERE code LIKE 'T_DATA01_%'"))
        conn.execute(text("DELETE FROM office.acceptance_question WHERE question LIKE 'T-DATA01%'"))
        conn.execute(text("DELETE FROM office.metric_def WHERE code LIKE 'T_DATA01_%'"))
        conn.execute(text('DELETE FROM office.cfg_active'))
        conn.execute(text('DELETE FROM office.cfg_release'))
        conn.execute(text("DELETE FROM office.data_policy WHERE updated_by = 'data01_test'"))
        conn.execute(text("DELETE FROM office.function_grant WHERE updated_by = 'data01_test'"))
        conn.execute(text("DELETE FROM office.config_gap WHERE missing_ref LIKE 'T_DATA01_%'"))
        conn.execute(text("DELETE FROM office.module_run WHERE module = 'data' "
                          "AND input->>'metric_code' LIKE 'T_DATA01_%'"))
        conn.execute(text("DELETE FROM base.audit_log WHERE actor_name LIKE 'data01_%'"))
    try:
        office_init.ensure()
    except Exception:                                    # noqa: BLE001
        pass
    from app.office import config as office_config
    office_config.invalidate()


def _insert_source(code, kind, config, credential_ref='', status='active', enabled=1):
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            INSERT INTO office.ds_source (code, name, kind, config, credential_ref, status, enabled)
            VALUES (:c, :n, :k, CAST(:cfg AS jsonb), :cred, :st, :en)
            RETURNING *"""), {
            'c': code, 'n': code, 'k': kind, 'cfg': json.dumps(config or {}),
            'cred': credential_ref, 'st': status, 'en': enabled,
        }).mappings().first()
    return dict(row)


def _create_conn_schema():
    with chat_engine.begin() as conn:
        conn.execute(text('DROP SCHEMA IF EXISTS data01_conn CASCADE'))
        conn.execute(text('CREATE SCHEMA data01_conn'))
        conn.execute(text(
            'CREATE TABLE data01_conn.t_orders ('
            'id int PRIMARY KEY, station_id int, county_id int, budget numeric(12,2), '
            'status varchar(8), create_time timestamp, phone varchar(32))'))
        conn.execute(text(
            "INSERT INTO data01_conn.t_orders VALUES "
            "(1, 25, 1, 10.50, '7', '2026-01-10 09:00:00', '13800001234'),"
            "(2, 21, 1, 20.00, '3', '2026-02-11 10:00:00', '13900005678'),"
            "(3, 31, 2, 30.00, '7', '2026-03-12 11:00:00', '13700009999')"))
        conn.execute(text('CREATE VIEW data01_conn.v_orders AS SELECT * FROM data01_conn.t_orders'))
        conn.execute(text(
            'CREATE OR REPLACE FUNCTION data01_conn.try_insert() RETURNS int '
            'LANGUAGE plpgsql AS $$ BEGIN '
            "INSERT INTO data01_conn.t_orders(id, station_id, county_id, budget, status, "
            "create_time, phone) VALUES (999, 25, 1, 1, '7', now(), '13800000000'); "
            'RETURN 1; END $$'))


def _drop_conn_schema():
    with chat_engine.begin() as conn:
        conn.execute(text('DROP SCHEMA IF EXISTS data01_conn CASCADE'))


@pytest.fixture
def conn_env(monkeypatch, tmp_path):
    _clean()
    _create_conn_schema()
    dsn = os.environ.get('TEST_DATABASE_URL') or os.environ['DATABASE_URL']
    monkeypatch.setenv('DATA01_PG_DSN', dsn)
    monkeypatch.setenv('OFFICE_IMPORT_DIR', str(tmp_path / 'imports'))
    monkeypatch.delenv('OFFICE_DB_READONLY_DSN', raising=False)
    monkeypatch.delenv('DATA01_API_TOKEN', raising=False)
    try:
        yield tmp_path
    finally:
        _clean()
        _drop_conn_schema()


# ── db 连接器 ───────────────────────────────────────────────────────────

def test_db_connector_test_introspect_readonly_guard_timeout(conn_env):
    source = _insert_source('T_DATA01_DB', 'db',
                            {'dialect': 'postgres', 'schema': 'data01_conn',
                             'objects': ['v_orders', 't_orders']}, 'DATA01_PG_DSN')
    res = connectors.test_source(source)
    assert res['ok'] is True, res
    assert '成功' in res['message'] and res['warning'] == ''
    assert res['elapsed_ms'] >= 0

    first = db_connector.introspect(source)
    assert first['created'] == 2 and first['existing'] == 0, first
    by_table = {d['locator']['view_or_table']: d for d in first['datasets']}
    ds = by_table['v_orders']
    tds = by_table['t_orders']
    assert ds['kind'] == 'db_view' and ds['status'] == 'draft'
    assert tds['kind'] == 'db_table'
    assert ds['locator'] == {'schema': 'data01_conn', 'view_or_table': 'v_orders'}
    fields = {f['source_name']: f for f in ds['fields']}
    tfields = {f['source_name']: f for f in tds['fields']}
    assert fields['id']['semantic_role'] == 'key'
    assert tfields['id']['pk'] is True and tfields['id']['semantic_role'] == 'key'
    assert fields['budget']['semantic_role'] == 'measure' and fields['budget']['dtype'] == 'number'
    assert fields['status']['semantic_role'] == 'dimension'
    assert fields['create_time']['semantic_role'] == 'time'
    assert fields['phone']['sensitive_level'] == 'sensitive'
    assert fields['phone']['mask_rule'] == 'mask_middle'

    second = db_connector.introspect(source)
    assert second['created'] == 0 and second['existing'] == 2
    assert {d['id'] for d in second['datasets']} == {ds['id'], tds['id']}
    got = {d['locator']['view_or_table']: d for d in second['datasets']}
    assert len(got['v_orders']['fields']) == len(fields)

    # 只读事务：SELECT 里调用会写表的函数 → 被数据库只读事务拒绝
    before = int(_q('SELECT count(*) FROM data01_conn.t_orders')[0][0])
    with pytest.raises(ConnectorError) as exc:
        db_connector.execute_readonly(source, 'SELECT data01_conn.try_insert()', guard=False)
    assert exc.value.code == 'CONTROLLED_QUERY_REJECTED'
    assert '只读' in exc.value.message
    after = int(_q('SELECT count(*) FROM data01_conn.t_orders')[0][0])
    assert after == before

    # 语句闸：非 SELECT / 多语句 / 注释一律拒绝
    for bad in ('DELETE FROM data01_conn.t_orders',
                'SELECT 1; DROP TABLE data01_conn.t_orders',
                'SELECT 1 -- comment'):
        with pytest.raises(ConnectorError) as exc2:
            db_connector.execute_readonly(source, bad)
        assert exc2.value.code == 'CONTROLLED_QUERY_REJECTED', bad

    # 超时：只读会话 statement_timeout 生效
    with pytest.raises(ConnectorError) as exc3:
        db_connector.execute_readonly(source, 'SELECT pg_sleep(0.6)', timeout_ms=100,
                                      guard=False)
    assert exc3.value.code == 'QUERY_TIMEOUT'
    assert '超时' in exc3.value.message

    # 失败如实报错：连接失败 / 凭证引用未配置
    bad = _insert_source('T_DATA01_BAD', 'db', {'dialect': 'postgres'}, 'DATA01_BAD_DSN')
    import os as _os
    _os.environ['DATA01_BAD_DSN'] = 'postgresql+psycopg://nobody:SuperSecretPwd@127.0.0.1:1/nope'
    try:
        bad_res = connectors.test_source(bad)
        assert bad_res['ok'] is False and bad_res['message']
        assert 'SuperSecretPwd' not in bad_res['message']
    finally:
        _os.environ.pop('DATA01_BAD_DSN', None)
    missing = _insert_source('T_DATA01_MISSING', 'db', {}, 'DATA01_NOT_CONFIGURED_ENV')
    miss_res = connectors.test_source(missing)
    assert miss_res['ok'] is False
    assert '凭证引用未配置' in miss_res['message']

    # 读结构配置校验：未给 objects 时读 schema 下全部表/视图；空数组/不存在的对象报错
    noobj = _insert_source('T_DATA01_DB_NOOBJ', 'db',
                           {'dialect': 'postgres', 'schema': 'data01_conn'}, 'DATA01_PG_DSN')
    auto = db_connector.introspect(noobj)
    assert auto['created'] == 2
    assert {d['locator']['view_or_table'] for d in auto['datasets']} == {'t_orders', 'v_orders'}
    empty = _insert_source('T_DATA01_DB_EMPTYOBJ', 'db',
                           {'dialect': 'postgres', 'schema': 'data01_conn', 'objects': []},
                           'DATA01_PG_DSN')
    with pytest.raises(ConnectorError) as exc4:
        db_connector.introspect(empty)
    assert exc4.value.status == 400 and exc4.value.code == 'BAD_INTROSPECT_CONFIG'
    badobj = _insert_source('T_DATA01_DB_BADOBJ', 'db',
                            {'dialect': 'postgres', 'schema': 'data01_conn',
                             'objects': ['no_such_table']}, 'DATA01_PG_DSN')
    with pytest.raises(ConnectorError) as exc5:
        db_connector.introspect(badobj)
    assert exc5.value.status == 400
    assert '表/视图不存在' in exc5.value.message


# ── file 连接器 ─────────────────────────────────────────────────────────

def test_file_connector_introspect_sample_and_errors(conn_env, tmp_path):
    root = tmp_path / 'imports'
    base = root / 'T_DATA01_FILE'
    base.mkdir(parents=True)
    with open(base / 'orders.csv', 'w', encoding='utf-8', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(['station_id', 'budget', 'phone'])
        w.writerow([25, 10.5, '13800001234'])
        w.writerow([21, 20, '13900005678'])
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = '明细'
    ws.append(['station_id', 'status'])
    ws.append([25, '7'])
    ws.append([21, '3'])
    wb.save(base / 'extra.xlsx')

    source = _insert_source('T_DATA01_FILE', 'file', {})
    res = connectors.test_source(source)
    assert res['ok'] is True and '2 个表格文件' in res['message']

    intro = connectors.introspect(source)
    assert intro['created'] == 2
    by_loc = {(d['locator']['file'], d['locator']['sheet']): d for d in intro['datasets']}
    csv_ds = by_loc[('orders.csv', '')]
    xlsx_ds = by_loc[('extra.xlsx', '明细')]
    assert csv_ds['kind'] == 'file_sheet'
    cfields = {f['source_name']: f for f in csv_ds['fields']}
    assert set(cfields) == {'station_id', 'budget', 'phone'}
    assert cfields['phone']['sensitive_level'] == 'sensitive'
    assert {f['source_name'] for f in xlsx_ds['fields']} == {'station_id', 'status'}

    sample = connectors.sample_rows(source, csv_ds, csv_ds['fields'], 1)
    assert sample['row_count'] == 1
    assert sample['rows'][0]['station_id'] == '25'
    assert sample['rows'][0]['phone'] == '13800001234'

    again = connectors.introspect(source)
    assert again['created'] == 0 and again['existing'] == 2

    # 目录不存在如实失败；不把绝对路径拼进文案
    nodir = _insert_source('T_DATA01_NODIR', 'file', {})
    nr = connectors.test_source(nodir)
    assert nr['ok'] is False
    assert '文件目录不存在' in nr['message'] and str(tmp_path) not in nr['message']

    # 目录穿越
    traversal = {'code': '../evil', 'kind': 'file', 'config': {}}
    tr = connectors.test_source(traversal)
    assert tr['ok'] is False
    assert '字母/数字/下划线' in tr['message']


# ── api 连接器 ──────────────────────────────────────────────────────────

OPENAPI = {
    'openapi': '3.0.1',
    'paths': {
        '/api/items': {
            'get': {
                'summary': '条目列表',
                'parameters': [{'name': 'station_id', 'in': 'query',
                                'schema': {'type': 'integer'}}],
                'responses': {'200': {'content': {'application/json': {'schema': {
                    'type': 'object',
                    'properties': {'data': {
                        'type': 'object',
                        'properties': {'items': {
                            'type': 'array',
                            'items': {'$ref': '#/components/schemas/Item'}}}}}}}}}},
            },
            'post': {'summary': '写接口', 'responses': {'200': {'description': 'ok'}}},
        },
        '/api/items/{id}': {
            'get': {
                'summary': '条目详情',
                'responses': {'200': {'content': {'application/json': {
                    'schema': {'$ref': '#/components/schemas/Item'}}}}},
            }
        },
    },
    'components': {'schemas': {'Item': {
        'type': 'object',
        'properties': {
            'id': {'type': 'integer'}, 'station_id': {'type': 'integer'},
            'budget': {'type': 'number'}, 'status': {'type': 'string'},
        }}}},
}


class _Handler(BaseHTTPRequestHandler):
    token = 'secret-token-123'
    rows = [{'id': 1, 'station_id': 25, 'budget': 1.5, 'status': '7'},
            {'id': 2, 'station_id': 21, 'budget': 2.25, 'status': '3'}]

    def log_message(self, *args):                        # noqa: D401
        return

    def _send(self, status: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith('/health'):
            self._send(200, {'ok': True})
            return
        auth = self.headers.get('Authorization') or ''
        if auth != 'Bearer ' + self.token:
            self._send(401, {'message': '未登录'})
            return
        if self.path.endswith('/openapi.json'):
            self._send(200, OPENAPI)
            return
        if self.path.startswith('/api/items'):
            self._send(200, {'data': {'items': self.rows}})
            return
        self._send(404, {'message': 'not found'})


def _start_server():
    server = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def test_api_connector_test_introspect_sample_and_auth(conn_env, monkeypatch):
    server = _start_server()
    base_url = 'http://127.0.0.1:%d' % server.server_address[1]
    try:
        monkeypatch.setenv('DATA01_API_TOKEN', _Handler.token)
        source = _insert_source(
            'T_DATA01_API', 'api',
            {'base_url': base_url, 'health_path': '/health',
             'openapi_path': '/openapi.json'}, 'DATA01_API_TOKEN')
        res = connectors.test_source(source)
        assert res['ok'] is True, res
        assert '连通成功' in res['message']

        intro = api_connector.introspect(source)
        assert intro['created'] == 2, intro
        assert _Handler.token not in json.dumps(intro, ensure_ascii=False)
        by_path = {d['locator']['path']: d for d in intro['datasets']}
        assert set(by_path) == {'/api/items', '/api/items/{id}'}
        item_ds = by_path['/api/items']
        assert item_ds['kind'] == 'api'
        names = {f['source_name'] for f in item_ds['fields']}
        assert {'id', 'station_id', 'budget', 'status'} <= names
        assert by_path['/api/items/{id}']['fields']

        sample = connectors.sample_rows(source, item_ds, item_ds['fields'], 10)
        assert sample['row_count'] == 2
        assert sample['columns'][0] == 'id'
        assert sample['rows'][0]['budget'] == 1.5

        # 鉴权失败如实报错
        monkeypatch.setenv('DATA01_API_TOKEN', 'wrong-token')
        with pytest.raises(ConnectorError) as exc:
            api_connector.introspect(source)
        assert exc.value.code == 'DATASOURCE_UNAVAILABLE'
        assert 'HTTP 401' in exc.value.message

        # 凭证引用未配置
        monkeypatch.delenv('DATA01_API_TOKEN', raising=False)
        with pytest.raises(ConnectorError) as exc2:
            api_connector.introspect(source)
        assert exc2.value.code == 'DATASOURCE_UNAVAILABLE'
        assert '凭证引用未配置' in exc2.value.message

        # 连通失败如实给原因
        monkeypatch.setenv('DATA01_API_TOKEN', _Handler.token)
        bad = _insert_source('T_DATA01_API_BAD', 'api',
                             {'base_url': 'http://127.0.0.1:1', 'health_path': '/health'},
                             'DATA01_API_TOKEN')
        bad_res = connectors.test_source(bad)
        assert bad_res['ok'] is False and bad_res['message']
    finally:
        server.shutdown()
        server.server_close()


# ── 管理接口 ────────────────────────────────────────────────────────────

def _client(holder):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.deps import get_current_actor
    from app.office import admin_data_api

    app = FastAPI()
    app.include_router(admin_data_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)


def test_admin_data_api_sources_datasets_fields_sample(conn_env, monkeypatch):
    holder = {'actor': FakeActor('data01_user', role_codes=('user',), is_admin=False, user_id=9)}
    client = _client(holder)
    assert client.get('/api/office/admin/sources').status_code == 403

    holder['actor'] = FakeActor('data01_admin')
    dsn = os.environ.get('TEST_DATABASE_URL') or os.environ['DATABASE_URL']
    body = {'code': 'T_DATA01_API_SRC', 'name': '连接器测试 PG', 'kind': 'db',
            'config': {'dialect': 'postgres', 'schema': 'data01_conn',
                       'objects': ['v_orders']},
            'credential_ref': 'DATA01_PG_DSN'}
    r = client.post('/api/office/admin/sources', json=body)
    assert r.status_code == 200, r.text
    src = r.json()
    assert src['credential_ref'] == 'DATA01_PG_DSN'
    assert src['readonly_warning'] == ''
    assert dsn not in r.text and 'postgres@' not in r.text
    sid = src['id']

    # 明文凭证被拒
    bad = client.post('/api/office/admin/sources', json={
        'code': 'T_DATA01_RAWCRED', 'kind': 'db',
        'credential_ref': 'postgresql://user:pass@host/db'})
    assert bad.status_code == 400
    assert bad.json()['detail']['code'] == 'BAD_CREDENTIAL_REF'

    r = client.patch('/api/office/admin/sources/%d' % sid, json={'status': 'active'})
    assert r.status_code == 200 and r.json()['status'] == 'active'

    r = client.post('/api/office/admin/sources/%d/test' % sid)
    assert r.status_code == 200 and r.json()['ok'] is True, r.text
    detail = client.get('/api/office/admin/sources/%d' % sid).json()
    assert detail['last_test_ok'] is True and detail['last_test_msg']
    assert dsn not in json.dumps(detail, ensure_ascii=False)

    r = client.post('/api/office/admin/sources/%d/introspect' % sid)
    assert r.status_code == 200, r.text
    intro = r.json()
    assert intro['created'] == 1
    ds = intro['datasets'][0]
    did = ds['id']
    assert ds['status'] == 'draft'

    r = client.post('/api/office/admin/datasets', json={
        'source_id': sid, 'code': 'T_DATA01_MANUAL', 'name': '手登记',
        'kind': 'db_table', 'locator': {'schema': 'data01_conn', 'view_or_table': 'v_orders'}})
    assert r.status_code == 200, r.text
    manual = r.json()
    assert manual['status'] == 'draft'
    badloc = client.post('/api/office/admin/datasets', json={
        'source_id': sid, 'code': 'T_DATA01_BADLOC', 'kind': 'db_table',
        'locator': {'schema': 'x; drop', 'view_or_table': 'v_orders'}})
    assert badloc.status_code == 400 and badloc.json()['detail']['code'] == 'BAD_LOCATOR'
    badkind = client.post('/api/office/admin/datasets', json={
        'source_id': sid, 'code': 'T_DATA01_BADKIND', 'kind': 'api',
        'locator': {'method': 'GET', 'path': '/x'}})
    assert badkind.status_code == 400

    r = client.post('/api/office/admin/datasets/%d/fields' % did, json={'fields': [
        {'source_name': 'phone', 'display_name': '联系电话', 'dtype': 'text',
         'semantic_role': 'dimension', 'sensitive_level': 'sensitive',
         'mask_rule': 'mask_middle'},
        {'source_name': 'budget', 'display_name': '预算', 'dtype': 'number',
         'semantic_role': 'measure'},
    ]})
    assert r.status_code == 200, r.text
    assert r.json()['saved'] == 2
    fields = client.get('/api/office/admin/datasets/%d/fields' % did).json()['items']
    by_name = {f['source_name']: f for f in fields}
    assert by_name['phone']['display_name'] == '联系电话'
    assert by_name['budget']['semantic_role'] == 'measure'

    r = client.get('/api/office/admin/datasets/%d/sample' % did, params={'limit': 5})
    assert r.status_code == 200, r.text
    sample = r.json()
    assert sample['row_count'] == 3
    assert sample['rows'][0]['phone'] == '138****1234'
    assert '13800001234' not in r.text

    # 未配只读 DSN 的回落告警（不含凭证）
    r = client.post('/api/office/admin/sources', json={
        'code': 'T_DATA01_FALLBACK', 'kind': 'db', 'config': {'dialect': 'mysql'}})
    assert r.status_code == 200, r.text
    assert r.json()['readonly_warning']
    lst = client.get('/api/office/admin/sources', params={'q': 'T_DATA01_FALLBACK'}).json()
    assert lst['total'] == 1 and lst['warning']
    assert 'OFFICE_DB_READONLY_DSN' in lst['warning']

    # 连通失败如实回 + 落 last_test_ok=false
    bad_src = client.post('/api/office/admin/sources', json={
        'code': 'T_DATA01_BADSRC', 'kind': 'db',
        'config': {'dialect': 'postgres'}, 'credential_ref': 'DATA01_BAD_DSN'}).json()
    monkeypatch.setenv('DATA01_BAD_DSN', 'postgresql+psycopg://u:TopSecretPwd@127.0.0.1:1/x')
    r = client.post('/api/office/admin/sources/%d/test' % bad_src['id'])
    assert r.status_code == 200 and r.json()['ok'] is False
    assert 'TopSecretPwd' not in r.text
    assert client.get('/api/office/admin/sources/%d' % bad_src['id']).json()['last_test_ok'] is False

    # 对象映射：同键旧行自动关闭
    m1 = client.post('/api/office/admin/object-maps', json={
        'object_type': 'station', 'source_dataset_id': did, 'source_field': 'station_id',
        'source_value': '25', 'canonical_key': 'S25', 'canonical_name': '关庙供电所'})
    assert m1.status_code == 200, m1.text
    m2 = client.post('/api/office/admin/object-maps', json={
        'object_type': 'station', 'source_dataset_id': did, 'source_field': 'station_id',
        'source_value': '25', 'canonical_key': 'S25', 'canonical_name': '关庙供电所（新）'})
    assert m2.status_code == 200
    active = client.get('/api/office/admin/object-maps', params={'object_type': 'station'}).json()
    assert active['total'] == 1 and active['items'][0]['canonical_name'] == '关庙供电所（新）'
    d = client.delete('/api/office/admin/object-maps/%d' % m2.json()['id'])
    assert d.status_code == 200

    # 列表/详情/删除数据源
    assert client.get('/api/office/admin/sources').json()['total'] >= 3
    assert client.get('/api/office/admin/sources/%d' % sid).status_code == 200
    assert client.delete('/api/office/admin/sources/%d' % bad_src['id']).status_code == 200
    assert client.get('/api/office/admin/sources/%d' % bad_src['id']).status_code == 404
