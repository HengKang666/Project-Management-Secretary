# -*- coding: utf-8 -*-
"""SRC-01 验收：问数/指标来源业务系统（semantic list/get/query、data 模块、卡片、分析证据、旧指标不误标）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import runtime as office_runtime
from app.office import semantic
from app.office.modules import analysis_engine
from app.office.modules import data as data_module

import test_office_suizhou_package as H


@pytest.fixture
def env(monkeypatch):
    H.bizsys.ensure_schema()
    H.office_init.ensure()
    H._clean()
    from app.services import identity

    def fake_who(login):
        base = {'login': login, 'name': login, 'employee_id': 1, 'dept_id': 0, 'roles': [],
                'level': -1, 'dept_chain': [], 'dept_subtree': [], 'unit_ids': [],
                'station_ids': [], 'subtree_station_ids': []}
        base.update(H.WHO.get(login, {}))
        return base

    monkeypatch.setattr(identity, 'who', fake_who)
    identity.CACHE.clear()
    holder = {'actor': H.FakeActor('ap02_admin', role_codes=('admin',), is_admin=True, user_id=1)}
    e = SimpleNamespace(holder=holder, client=H._client(holder))
    try:
        yield e
    finally:
        H._clean()


def _import_system(env, path, ref, credential):
    r = H._upload(env, path, {ref: credential})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['scan_status'] == 'done', body.get('scan_result', {}).get('errors')
    r = env.client.post('/api/office/admin/access-packages/%d/import' % body['id'])
    assert r.status_code == 200, r.text
    return body, r.json()['import']


def _user_client(actor):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.deps import get_current_actor
    from app.office import api_data

    app = FastAPI()
    app.include_router(api_data.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: actor
    return TestClient(app)


def test_source_system_multi_system_api_module_analysis_and_legacy(env):
    _suizhou_body, suizhou_imp = _import_system(
        env, H.SUIZHOU_PACKAGE, 'SUZHOU_DB_RO', H._suizhou_dsn())
    _ledger_body, ledger_imp = _import_system(
        env, H.LEDGER_PACKAGE, 'DEMO2_DB_RO',
        'postgresql+psycopg://postgres@127.0.0.1:5434/office_demo2')
    actor = env.holder['actor']
    suizhou_name = '随州供电业务系统'
    ledger_name = '本地示例台账系统'

    # list_metrics：随州 / 示例台账各自带来源系统，旧字段保持
    items = {m['code']: m for m in semantic.list_metrics(actor)}
    suizhou_item = items['suizhou.wo_count']
    ledger_item = items['demo_ledger.ledger_amount_total']
    assert suizhou_item['system'] == {'code': 'suizhou', 'name': suizhou_name}
    assert suizhou_item['system_code'] == 'suizhou'
    assert suizhou_item['system_name'] == suizhou_name
    assert suizhou_item['system_legacy'] is False
    assert ledger_item['system'] == {'code': 'demo_ledger', 'name': ledger_name}
    assert ledger_item['system_name'] == ledger_name
    assert ledger_item['system_legacy'] is False
    assert {'code', 'name', 'definition', 'category', 'unit', 'version_no', 'synonyms',
            'owner_login'} <= set(suizhou_item)
    # 两系统都在同一列表，code 全局唯一，不串系统
    assert 'suizhou.budget_amount_total' in items and 'suizhou.ai_wo_count' in items
    assert 'suizhou.ledger_amount_total' not in items
    assert 'demo_ledger.wo_count' not in items

    # get_metric：指标与来源数据集都带系统
    g1 = semantic.get_metric(actor, 'suizhou.wo_count')
    assert g1['system']['name'] == suizhou_name and g1['system_code'] == 'suizhou'
    assert g1['sources'][0]['system']['name'] == suizhou_name
    assert g1['sources'][0]['system_code'] == 'suizhou'
    assert g1['version']['formula'] == 'count(id)' and g1['code'] == 'suizhou.wo_count'
    g2 = semantic.get_metric(actor, 'demo_ledger.ledger_amount_total')
    assert g2['system']['name'] == ledger_name and g2['system_code'] == 'demo_ledger'
    assert g2['sources'][0]['system']['name'] == ledger_name

    # query：结果 metric / 顶层 / source.datasets 都带来源系统，QueryEnvelope 旧字段保留
    for code, period, sys_code, sys_name in (
            ('suizhou.wo_count', '2026', 'suizhou', suizhou_name),
            ('demo_ledger.ledger_amount_total', '2026-11', 'demo_ledger', ledger_name)):
        res = semantic.query(actor, {'metric_code': code, 'period': period})
        assert res['status'] == 'ok'
        assert res['metric']['system'] == {'code': sys_code, 'name': sys_name}
        assert res['metric']['system_name'] == sys_name
        assert res['metric']['system_legacy'] is False
        assert res['system'] == {'code': sys_code, 'name': sys_name}
        assert res['source']['datasets'][0]['system']['name'] == sys_name
        assert res['source']['datasets'][0]['system_code'] == sys_code
        for key in ('columns', 'rows', 'row_count', 'scope', 'metric', 'source'):
            assert key in res
    assert semantic.query(actor, {'metric_code': 'suizhou.wo_count', 'period': '2026'})['rows'][0][
        semantic.query(actor, {'metric_code': 'suizhou.wo_count', 'period': '2026'}
                       )['columns'][-1]] == 1225
    assert float(semantic.query(actor, {
        'metric_code': 'demo_ledger.ledger_amount_total', 'period': '2026-11'})['rows'][0][
        'demo_ledger_ledger_amount_total']) == pytest.approx(4300.50)

    # data 模块：summary/facts/card 都带来源系统
    ev = data_module.run(actor, {'metric_code': 'suizhou.wo_count', 'period': '2026'})
    assert ev['facts']['system']['name'] == suizhou_name
    assert ev['facts']['system_code'] == 'suizhou'
    assert ev['facts']['system_legacy'] is False
    assert ev['facts']['metric']['system']['name'] == suizhou_name
    assert ev['source_system']['name'] == suizhou_name
    assert ev['cards'][0]['source_system'] == {'code': 'suizhou', 'name': suizhou_name}
    assert ev['cards'][0]['system_name'] == suizhou_name
    assert ev['cards'][0]['metric']['system']['name'] == suizhou_name
    assert '来源系统：随州供电业务系统' in ev['summary']
    assert '2026' in ev['summary']
    ev2 = data_module.run(actor, {'metric_code': 'demo_ledger.ledger_amount_total',
                                  'period': '2026-11'})
    assert ev2['cards'][0]['source_system'] == {'code': 'demo_ledger', 'name': ledger_name}
    assert '来源系统：本地示例台账系统' in ev2['summary']
    assert '4300.5' in ev2['summary'] or '4300.50' in ev2['summary']

    # runtime 最终卡片（SSE card / 消息 card_json 复用）保留来源系统字段
    card = office_runtime._final_card(ev, ev['summary'], [], {}, 'src01-test-run')
    assert card['type'] == 'data_table'
    assert card['source_system']['name'] == suizhou_name
    assert card['system_code'] == 'suizhou'
    assert card['metric']['system']['name'] == suizhou_name
    assert card['answer'] == ev['summary']

    # 分析模块证据/引用也带来源系统（evidence.system / system_name）
    analysis = analysis_engine.analyze(actor, {
        'metrics': ['suizhou.wo_count'], 'period': '2026', 'compare': '2025',
        'analysis_type': 'diff'})
    assert analysis['status'] == 'ok', analysis
    finding = analysis['findings'][0]
    assert finding['evidence']['system']['name'] == suizhou_name
    assert finding['evidence']['system_name'] == suizhou_name
    assert finding['evidence']['system_legacy'] is False
    assert finding['citations'][0]['system_name'] == suizhou_name

    # 用户侧 HTTP API 兼容：列表/详情/查询多出 system 字段，原有字段仍在
    client = _user_client(actor)
    r = client.get('/api/office/metrics')
    assert r.status_code == 200
    api_items = {m['code']: m for m in r.json()['items']}
    assert api_items['suizhou.wo_count']['system']['name'] == suizhou_name
    assert api_items['demo_ledger.ledger_amount_total']['system']['name'] == ledger_name
    r = client.get('/api/office/metrics/suizhou.wo_count')
    assert r.status_code == 200 and r.json()['system']['name'] == suizhou_name
    r = client.post('/api/office/data/query', json={
        'metric_code': 'suizhou.wo_count', 'period': '2026'})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'ok' and body['metric']['system']['name'] == suizhou_name
    assert body['system']['name'] == suizhou_name
    assert body['source']['datasets'][0]['system']['name'] == suizhou_name
    assert body['rows'][0][body['columns'][-1]] == 1225
    r = client.post('/api/office/data/query', json={
        'metric_code': 'demo_ledger.ledger_amount_total', 'period': '2026-11'})
    assert r.status_code == 200
    assert r.json()['metric']['system']['name'] == ledger_name

    # 旧 DEMO 类指标（无系统关联）不误标：临时移除该指标及其数据集的系统关联
    with chat_engine.begin() as conn:
        conn.execute(text(
            "DELETE FROM office.biz_system_item WHERE item_type = 'metric' "
            "AND item_key = 'suizhou.budget_amount_total'"))
        conn.execute(text(
            "DELETE FROM office.biz_system_item WHERE item_type = 'dataset' "
            "AND item_key = 'suizhou__t_power_company_budget_result'"))
    legacy_code = 'suizhou.budget_amount_total'
    legacy = {m['code']: m for m in semantic.list_metrics(actor)}[legacy_code]
    assert legacy['system'] is None and legacy['system_code'] == ''
    assert legacy['system_name'] == '' and legacy['system_legacy'] is True
    lg = semantic.get_metric(actor, legacy_code)
    assert lg['system'] is None and lg['system_legacy'] is True
    assert lg['sources'][0]['system'] is None
    lr = semantic.query(actor, {'metric_code': legacy_code, 'period': '2026'})
    assert lr['status'] == 'ok'
    assert lr['metric']['system'] is None and lr['metric']['system_legacy'] is True
    assert lr['system'] is None and lr['source']['datasets'][0]['system'] is None
    lev = data_module.run(actor, {'metric_code': legacy_code, 'period': '2026'})
    assert lev['facts']['system'] is None and lev['facts']['system_legacy'] is True
    assert lev['cards'][0]['source_system'] is None
    assert lev['cards'][0]['system_legacy'] is True
    assert '来源系统：' not in lev['summary']
    assert '随州' not in lev['summary']
    # API 对旧指标同样返回空系统（不硬编随州）
    r = client.get('/api/office/metrics/%s' % legacy_code)
    assert r.status_code == 200 and r.json()['system'] is None
    r = client.post('/api/office/data/query', json={
        'metric_code': legacy_code, 'period': '2026'})
    assert r.status_code == 200 and r.json()['metric']['system'] is None
