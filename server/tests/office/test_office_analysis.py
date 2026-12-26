# -*- coding: utf-8 -*-
"""MOD-AN-01 智能分析验收：diff/rank/trend/attribution、真实源表核对、边界/权限/module_run。

使用含 DEMO-01 示例配置的测试库（ad_new 克隆，如 ad_new_modan01_test）；不删 DEMO-01 配置。
"""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.core.database import chat_engine
from app.core.deps import CurrentActor
from app.office.modules import analysis as analysis_module

DEMO_METRICS = {'wo_count', 'wo_budget_total', 'budget_result_amount'}


def _actor(username='admin', roles=('admin',), user_id=1):
    return CurrentActor(type='user', user_id=user_id, username=username,
                        display_name=username, role_codes=list(roles), permissions=set())


def _approx(a, b, tol='0.02'):
    try:
        return abs(Decimal(str(a)) - Decimal(str(b))) <= Decimal(tol)
    except Exception:                                    # noqa: BLE001
        return False


def _q(sql, **params):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), params).mappings().all()


def _exec(sql, **params):
    with chat_engine.begin() as conn:
        return conn.execute(text(sql), params)


@pytest.fixture(scope='session', autouse=True)
def _require_demo_config():
    from app.office import config as office_config

    office_config.invalidate()
    snap = office_config.current('metrics') or {}
    codes = {str((it.get('def') or {}).get('code')) for it in snap.get('metrics') or []}
    missing = DEMO_METRICS - codes
    if missing:
        pytest.skip('当前测试库缺少 DEMO-01 示例指标 %s；请使用含 DEMO-01 配置的测试库'
                    '（如 ad_new_modan01_test，由 ad_new 克隆）' % sorted(missing))
    yield
    # 结束时再次确认 DEMO-01 配置未被测试删除
    snap2 = office_config.current('metrics') or {}
    codes2 = {str((it.get('def') or {}).get('code')) for it in snap2.get('metrics') or []}
    assert DEMO_METRICS <= codes2


@pytest.fixture(scope='module')
def mysql_conn():
    try:
        import pymysql

        from app.secretary import config as sec_config

        conn = pymysql.connect(cursorclass=pymysql.cursors.DictCursor, connect_timeout=8,
                               read_timeout=20, charset='utf8mb4', **sec_config.DB)
    except Exception as exc:                             # noqa: BLE001
        pytest.skip('业务库不可达：%s' % exc)
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _cleanup_temp():
    def clean():
        with chat_engine.begin() as conn:
            conn.execute(text("DELETE FROM office.module_run WHERE module = 'analysis'"))
            conn.execute(text("DELETE FROM office.data_policy WHERE updated_by = 'modan01_test'"))
            conn.execute(text("DELETE FROM office.function_grant WHERE updated_by = 'modan01_test'"))

    clean()
    yield
    clean()


@pytest.fixture
def api():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.deps import get_current_actor
    from app.office import api_data
    from app.office import config as office_config

    office_config.invalidate()
    holder = {'actor': _actor('admin', ['admin'], 1)}
    app = FastAPI()
    app.include_router(api_data.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return SimpleNamespace(client=TestClient(app), holder=holder)


def _mysql_one(conn, sql, params=None):
    with conn.cursor() as cur:
        cur.execute(sql, params or ())
        row = cur.fetchone()
    if not row:
        return None
    return list(row.values())[0]


def _mysql_rows(conn, sql, params=None):
    with conn.cursor() as cur:
        cur.execute(sql, params or ())
        return list(cur.fetchall())


def _direct_scalar(conn, metric, year, station=None):
    if metric == 'wo_count':
        sql = 'SELECT COUNT(id) AS v FROM dlj_data.t_power_ai_work_order WHERE year=%s'
        params = [str(year)]
        if station is not None:
            sql += ' AND power_station_id=%s'
            params.append(station)
        return _mysql_one(conn, sql, params)
    if metric == 'wo_budget_total':
        sql = 'SELECT SUM(total_budget) AS v FROM dlj_data.t_power_ai_work_order WHERE year=%s'
        params = [str(year)]
        if station is not None:
            sql += ' AND power_station_id=%s'
            params.append(station)
        return _mysql_one(conn, sql, params)
    if metric == 'budget_result_amount':
        sql = ('SELECT SUM(budget_amount) AS v FROM dlj_data.t_power_company_budget_result '
               'WHERE deleted_flag=0 AND year=%s')
        params = [str(year)]
        if station is not None:
            sql += ' AND power_station_id=%s'
            params.append(station)
        return _mysql_one(conn, sql, params)
    raise AssertionError(metric)


def test_analysis_diff_real_values_scope_get_and_module_run(api, mysql_conn, monkeypatch):
    # 显式参数：2 个指标 diff；与源表核对
    r = api.client.post('/api/office/analysis', json={
        'metrics': ['wo_count', 'wo_budget_total'], 'period': '2026', 'compare': '2025',
        'analysis_type': 'diff'})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'ok' and body['run_id']
    assert len(body['findings']) == 2
    by_metric = {f['evidence']['metric']: f for f in body['findings']}
    for code in ('wo_count', 'wo_budget_total'):
        f = by_metric[code]
        assert f['type'] == 'diff'
        ev = f['evidence']
        for key in ('metric', 'version', 'value', 'calc', 'current', 'base', 'diff',
                    'source'):
            assert key in ev, key
        assert ev['metric'] == code and ev['version'] == 1
        cur = _direct_scalar(mysql_conn, code, '2026')
        base = _direct_scalar(mysql_conn, code, '2025')
        assert _approx(ev['current'], cur), (code, ev['current'], cur)
        assert _approx(ev['base'], base), (code, ev['base'], base)
        assert _approx(ev['diff'], Decimal(str(cur)) - Decimal(str(base)))
        assert _approx(ev['value'], ev['diff'])
        assert code in ev['calc'] and 'diff=' in ev['calc']
        assert f['citations'] and f['citations'][0]['citation_type'] == 'metric'
        assert f['citations'][0]['metric_code'] == code
        assert str(f['citations'][0]['version_no']) == '1'
        assert str(cur) in f['claim'] or f['claim']
    assert 'wo_count' in body['answer'] and 'wo_budget_total' in body['answer']

    # 问句解析 diff
    r = api.client.post('/api/office/analysis', json={'question': '2026年工单数比2025年差多少'})
    assert r.status_code == 200, r.text
    q = r.json()
    assert q['status'] == 'ok' and q['findings'][0]['type'] == 'diff'
    assert q['findings'][0]['evidence']['metric'] == 'wo_count'
    assert _approx(q['findings'][0]['evidence']['current'], _direct_scalar(mysql_conn, 'wo_count', '2026'))
    assert _approx(q['findings'][0]['evidence']['base'], _direct_scalar(mysql_conn, 'wo_count', '2025'))
    run_id = q['run_id']

    # 数据范围：sz010（所 25）只看本所数据
    from app.services import identity

    def fake_who(login):
        if login == 'sz010':
            return {'login': login, 'name': login, 'dept_id': 39, 'dept_chain': [39, 13, 1],
                    'dept_subtree': [39], 'unit_ids': [1], 'station_ids': [25],
                    'subtree_station_ids': [25], 'roles': ['sz'], 'level': 0}
        return {'login': login, 'name': login, 'dept_id': 0, 'dept_chain': [],
                'dept_subtree': [], 'unit_ids': [], 'station_ids': [],
                'subtree_station_ids': [], 'roles': [], 'level': -1}

    monkeypatch.setattr(identity, 'who', fake_who)
    identity.CACHE.clear()
    api.holder['actor'] = _actor('sz010', ['user'], None)
    r = api.client.post('/api/office/analysis', json={
        'metrics': ['wo_count'], 'period': '2026', 'compare': '2025',
        'analysis_type': 'diff'})
    assert r.status_code == 200, r.text
    sz = r.json()['findings'][0]['evidence']
    assert _approx(sz['current'], _direct_scalar(mysql_conn, 'wo_count', '2026', station=25))
    assert _approx(sz['base'], _direct_scalar(mysql_conn, 'wo_count', '2025', station=25))
    assert sz['scope']['mode'] == 'org_ids'

    # 模块直接调用签名
    api.holder['actor'] = _actor('admin', ['admin'], 1)
    out = analysis_module.run(api.holder['actor'], {
        'metrics': ['wo_count'], 'period': '2026', 'compare': '2025', 'analysis_type': 'diff'})
    assert out['status'] == 'ok' and out['run_id'] and out['findings'][0]['type'] == 'diff'

    # 读取分析记录：本人/管理员可读，他人不可读
    r = api.client.get('/api/office/analysis/%s' % run_id)
    assert r.status_code == 200, r.text
    assert r.json()['findings'] == q['findings']
    api.holder['actor'] = _actor('modan01_other', ['user'], 99)
    r = api.client.get('/api/office/analysis/%s' % run_id)
    assert r.status_code == 403 and r.json()['detail']['code'] == 'NOT_RUN_OWNER'
    api.holder['actor'] = _actor('admin', ['admin'], 1)
    assert api.client.get('/api/office/analysis/%s' % run_id).status_code == 200
    assert api.client.get('/api/office/analysis/not-a-uuid').status_code == 404

    # module_run 已写（ok 记录）
    rows = _q("SELECT status, output->>'status' AS out_status FROM office.module_run "
              "WHERE run_id = CAST(:r AS uuid) AND module = 'analysis'", r=run_id)
    assert len(rows) == 1 and rows[0]['out_status'] == 'ok'


def test_analysis_rank_question_real_values(api, mysql_conn):
    r = api.client.post('/api/office/analysis', json={'question': '2026 年各供电所工单数排名'})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'ok'
    assert body['params']['analysis_type'] == 'rank'
    assert body['params']['resolved'][0]['dims'] == ['power_station_id']
    findings = body['findings']
    assert findings and all(f['type'] == 'rank' for f in findings)
    # 源表：2026 年按所计数
    rows = _mysql_rows(mysql_conn,
        "SELECT power_station_id AS k, COUNT(id) AS v FROM dlj_data.t_power_ai_work_order "
        "WHERE year='2026' GROUP BY power_station_id")
    pairs = sorted([(int(r0['k']) if r0['k'] is not None else None, int(r0['v']))
                    for r0 in rows], key=lambda x: (-x[1], x[0] is None, x[0] or 0))
    top_station, top_val = pairs[0]
    top = findings[0]
    ev = top['evidence']
    assert ev['metric'] == 'wo_count' and ev['version'] == 1
    assert ev['value'] == top_val and ev['rank'] == 1
    assert ev['group'] == 'power_station_id=%s' % top_station
    assert ev['group_count'] == len(pairs)
    assert 'rank=1/%d' % len(pairs) in ev['calc']
    assert findings[0]['citations'][0]['metric_code'] == 'wo_count'
    # 排名降序
    vals = [f['evidence']['value'] for f in findings]
    assert vals == sorted(vals, reverse=True)
    assert str(top_val) in body['answer']


def test_analysis_trend_question_and_explicit(api, mysql_conn):
    r = api.client.post('/api/office/analysis', json={'question': '2024 到 2026 年工单数趋势'})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'ok'
    assert body['params']['analysis_type'] == 'trend'
    assert body['params']['resolved'][0]['periods'] == ['2024', '2025', '2026']
    f = body['findings'][0]
    assert f['type'] == 'trend'
    ev = f['evidence']
    assert ev['metric'] == 'wo_count' and ev['version'] == 1
    series = ev['series']
    assert [x['period'] for x in series] == ['2024', '2025', '2026']
    for x in series:
        assert x['value'] == _direct_scalar(mysql_conn, 'wo_count', x['period'])
    assert len(ev['changes']) == 2
    assert ev['changes'][0]['diff'] == series[1]['value'] - series[0]['value']
    assert ev['changes'][1]['diff'] == series[2]['value'] - series[1]['value']
    assert ev['value'] == series[-1]['value']
    assert 'wo_count(2024)' in ev['calc']

    # 显式参数 + 预算金额趋势（deleted_flag=0）
    r = api.client.post('/api/office/analysis', json={
        'metrics': ['budget_result_amount'], 'compare': ['2024', '2025', '2026'],
        'analysis_type': 'trend'})
    assert r.status_code == 200, r.text
    b2 = r.json()
    assert b2['status'] == 'ok'
    ev2 = b2['findings'][0]['evidence']
    assert ev2['metric'] == 'budget_result_amount'
    for x in ev2['series']:
        expected = _direct_scalar(mysql_conn, 'budget_result_amount', x['period'])
        assert _approx(x['value'], expected, '0.05'), (x, expected)


def test_analysis_attribution_total_equals_group_sum(api, mysql_conn):
    r = api.client.post('/api/office/analysis', json={
        'question': '2026 年预算金额为什么比 2025 年多，按县公司看'})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'ok'
    assert body['params']['analysis_type'] == 'attribution'
    assert body['params']['resolved'][0]['dims'] == ['county_company_id']
    findings = body['findings']
    assert findings and all(f['type'] == 'attribution' for f in findings)
    summary = findings[0]['evidence']
    assert summary['metric'] == 'budget_result_amount' and summary['version'] == 1
    assert summary['dimensions'] == ['county_company_id']
    assert summary['reconciled'] is True

    # 源表按县分组（deleted_flag=0）
    def grouped(year):
        rows = _mysql_rows(mysql_conn,
            "SELECT county_company_id AS k, SUM(budget_amount) AS v "
            "FROM dlj_data.t_power_company_budget_result "
            "WHERE deleted_flag=0 AND year=%s GROUP BY county_company_id", [str(year)])
        return {(int(r0['k']) if r0['k'] is not None else None): Decimal(str(r0['v']))
                for r0 in rows}

    cur_map, base_map = grouped('2026'), grouped('2025')
    keys = sorted(set(cur_map) | set(base_map), key=lambda k: (k is None, k or 0))
    cur_total = sum((cur_map.get(k) or Decimal(0) for k in keys), Decimal(0))
    base_total = sum((base_map.get(k) or Decimal(0) for k in keys), Decimal(0))
    diffs = {k: (cur_map.get(k) or Decimal(0)) - (base_map.get(k) or Decimal(0)) for k in keys}
    total_diff = sum(diffs.values(), Decimal(0))
    top_key = max(keys, key=lambda k: abs(diffs[k]))
    top_label = 'county_company_id=%s' % ('NULL' if top_key is None else top_key)

    assert _approx(summary['current_total'], cur_total, '0.05')
    assert _approx(summary['base_total'], base_total, '0.05')
    assert _approx(summary['total_diff'], total_diff, '0.05')
    assert _approx(summary['sum_group_diff'], total_diff, '0.05')
    assert summary['group_count'] == len(keys)
    assert summary['top_contributor']['group'] == top_label
    assert _approx(summary['top_contributor']['diff'], diffs[top_key], '0.05')
    if total_diff != 0:
        assert _approx(summary['top_contributor']['share_pct'],
                       diffs[top_key] / total_diff * Decimal(100), '0.1')
    assert top_label in summary['calc'] and 'Σ各组差' in summary['calc']

    # 各分组 finding 的差之和 = 总差
    group_findings = findings[1:]
    assert len(group_findings) == len(keys)
    gdiffs = {}
    for f in group_findings:
        ev = f['evidence']
        label = ev['group']
        k = None if label.endswith('=NULL') else int(label.split('=', 1)[1])
        gdiffs[k] = Decimal(str(ev['diff']))
        assert _approx(ev['diff'], diffs[k], '0.05')
        assert ev['metric'] == 'budget_result_amount' and ev['version'] == 1
    assert _approx(sum(gdiffs.values(), Decimal(0)), summary['total_diff'], '0.05')
    top_finding = next(f for f in group_findings if f['evidence']['group'] == top_label)
    assert _approx(top_finding['evidence']['diff'], diffs[top_key], '0.05')


def test_analysis_no_data_unconfigured_forbidden_and_validation(api):
    # 未配置口径
    r = api.client.post('/api/office/analysis', json={
        'metrics': ['T_MODAN01_NOT_CONFIGURED'], 'period': '2026'})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b['status'] == 'not_configured' and b['findings'] == []
    assert '未配置口径' in b['answer']
    assert b['run_id']
    rows = _q("SELECT status, output->>'status' AS os FROM office.module_run "
              "WHERE run_id = CAST(:r AS uuid) AND module = 'analysis'", r=b['run_id'])
    assert len(rows) == 1 and rows[0]['os'] == 'not_configured'
    # 问句识别不到指标
    r = api.client.post('/api/office/analysis', json={'question': '不存在的口径是什么'})
    assert r.status_code == 200 and r.json()['status'] == 'not_configured'

    # 无数据（1999 年无分组行）
    r = api.client.post('/api/office/analysis', json={
        'metrics': ['wo_count'], 'dims': ['power_station_id'], 'period': '1999',
        'analysis_type': 'rank'})
    assert r.status_code == 200, r.text
    nd = r.json()
    assert nd['status'] == 'no_data' and nd['findings'] == []
    assert '无法' in nd['answer'] or '空' in nd['answer']
    assert int(_q("SELECT count(*) AS n FROM office.module_run WHERE run_id = CAST(:r AS uuid) "
                  "AND module = 'analysis'", r=nd['run_id'])[0]['n']) == 1

    # 参数错误
    r = api.client.post('/api/office/analysis', json={
        'metrics': ['wo_count'], 'analysis_type': 'bad'})
    assert r.status_code == 400 and r.json()['detail']['code'] == 'BAD_ANALYSIS_TYPE'
    r = api.client.post('/api/office/analysis', json={})
    assert r.status_code == 400 and r.json()['detail']['code'] == 'BAD_REQUEST'

    # 越权：临时 user 策略（org 范围但本人无供电所）→ 403 DATA_SCOPE_FORBIDDEN
    before_runs = int(_q("SELECT count(*) AS n FROM office.module_run "
                         "WHERE module = 'analysis'")[0]['n'])
    _exec("INSERT INTO office.data_policy (subject_type, subject_value, scope_kind, "
          "enabled, updated_by) VALUES ('user', 'modan01_noscope', 'org', 1, 'modan01_test')")
    api.holder['actor'] = _actor('modan01_noscope', ['user'], None)
    r = api.client.post('/api/office/analysis', json={
        'metrics': ['wo_count'], 'period': '2026', 'analysis_type': 'diff'})
    assert r.status_code == 403, r.text
    assert r.json()['detail']['code'] == 'DATA_SCOPE_FORBIDDEN'
    assert int(_q("SELECT count(*) AS n FROM office.module_run "
                  "WHERE module = 'analysis'")[0]['n']) == before_runs

    # 功能码显式 false
    _exec("INSERT INTO office.function_grant (role_code, function_code, allowed, updated_by) "
          "VALUES ('no_analysis', 'office.module.analysis', false, 'modan01_test') "
          "ON CONFLICT (role_code, function_code) DO UPDATE SET allowed = false, "
          "updated_by = 'modan01_test'")
    api.holder['actor'] = _actor('xgsyjb003', ['user', 'no_analysis'], None)
    r = api.client.post('/api/office/analysis', json={
        'metrics': ['wo_count'], 'period': '2026', 'analysis_type': 'diff'})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'FUNCTION_FORBIDDEN'
