# -*- coding: utf-8 -*-
"""DATA-01 指标口径与受控查询验收：范围注入、脱敏、越权、超限/超时、发布切版、验收试跑。"""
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
from app.office.semantic import SemanticError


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


WHO = {
    'sz010': {'dept_id': 39, 'roles': ['sz'], 'dept_chain': [39, 13, 1],
              'dept_subtree': [39], 'unit_ids': [1], 'station_ids': [25],
              'subtree_station_ids': [25]},
    'xgsyjb003': {'dept_id': 13, 'roles': ['cto'], 'dept_chain': [13, 1],
                  'dept_subtree': [13, 35, 36], 'unit_ids': [1], 'station_ids': [],
                  'subtree_station_ids': [25, 21]},
    'data01_admin': {'dept_id': 1, 'roles': []},
    'data01_other_admin': {'dept_id': 1, 'roles': []},
    'data01_nopolicy': {'dept_id': 99, 'roles': []},
}


def _exec(sql: str, **params):
    with chat_engine.begin() as conn:
        return conn.execute(text(sql), params)


def _q(sql: str, **params):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), params).all()


def _clean():
    with chat_engine.begin() as conn:
        conn.execute(text("DELETE FROM office.acceptance_question WHERE question LIKE 'T-DATA01%'"))
        conn.execute(text("DELETE FROM office.metric_def WHERE code LIKE 'T_DATA01_%'"))
        conn.execute(text("DELETE FROM office.ds_source WHERE code LIKE 'T_DATA01_%'"))
        conn.execute(text('DELETE FROM office.cfg_active'))
        conn.execute(text('DELETE FROM office.cfg_release'))
        conn.execute(text("DELETE FROM office.data_policy WHERE updated_by = 'data01_test'"))
        conn.execute(text("DELETE FROM office.function_grant WHERE updated_by = 'data01_test'"))
        conn.execute(text("DELETE FROM office.config_gap WHERE missing_ref LIKE 'T_DATA01_%'"))
        conn.execute(text("DELETE FROM office.module_run WHERE module = 'data' "
                          "AND (input->>'metric_code' LIKE 'T_DATA01_%' "
                          "OR input->>'dataset_code' LIKE 'T_DATA01_%' "
                          "OR input->>'question' LIKE 'T-DATA01%')"))
        conn.execute(text("DELETE FROM base.audit_log WHERE actor_name LIKE 'data01_%'"))
    try:
        office_init.ensure()
    except Exception:                                    # noqa: BLE001
        pass
    office_config.invalidate()


def _create_sem_schema():
    with chat_engine.begin() as conn:
        conn.execute(text('DROP SCHEMA IF EXISTS data01_sem CASCADE'))
        conn.execute(text('CREATE SCHEMA data01_sem'))
        conn.execute(text(
            'CREATE TABLE data01_sem.t_orders ('
            'id int PRIMARY KEY, station_id int, county_id int, status varchar(8), '
            'budget numeric(12,2), create_time timestamp, phone varchar(32), '
            'secret_note varchar(64))'))
        rows = [
            (1, 25, 1, '7', 10, '2026-01-10 09:00:00', '13800000001', 's1'),
            (2, 25, 1, '7', 20, '2026-02-11 10:00:00', '13800000002', 's2'),
            (3, 25, 1, '7', 30, '2026-03-12 11:00:00', '13800000003', 's3'),
            (4, 25, 1, '3', 40, '2026-04-13 12:00:00', '13800000004', 's4'),
            (5, 25, 1, '3', 50, '2026-05-14 13:00:00', '13800000005', 's5'),
            (6, 21, 1, '7', 5, '2026-02-01 09:00:00', '13900000006', 's6'),
            (7, 21, 1, '3', 5, '2026-02-02 09:00:00', '13900000007', 's7'),
            (8, 21, 1, '3', 5, '2026-02-03 09:00:00', '13900000008', 's8'),
            (9, 31, 2, '7', 1, '2026-01-05 09:00:00', '13700000009', 's9'),
            (10, 31, 2, '7', 2, '2026-01-06 09:00:00', '13700000010', 's10'),
            (11, 31, 2, '7', 3, '2026-01-07 09:00:00', '13700000011', 's11'),
            (12, 31, 2, '7', 4, '2026-01-08 09:00:00', '13700000012', 's12'),
            (13, 25, 1, '7', 100, '2025-06-01 09:00:00', '13800000013', 's13'),
            (14, 25, 1, '7', 100, '2025-06-02 09:00:00', '13800000014', 's14'),
        ]
        for row in rows:
            conn.execute(text(
                'INSERT INTO data01_sem.t_orders (id, station_id, county_id, status, budget, '
                'create_time, phone, secret_note) VALUES '
                '(:id, :st, :ct, :status, :budget, CAST(:ts AS timestamp), :phone, :sec)'), {
                'id': row[0], 'st': row[1], 'ct': row[2], 'status': row[3], 'budget': row[4],
                'ts': row[5], 'phone': row[6], 'sec': row[7],
            })


def _drop_sem_schema():
    with chat_engine.begin() as conn:
        conn.execute(text('DROP SCHEMA IF EXISTS data01_sem CASCADE'))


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


def _seed_dataset(source_id, code, kind, locator, default_scope=None, status='active'):
    with chat_engine.begin() as conn:
        did = int(conn.execute(text("""
            INSERT INTO office.ds_dataset
                (source_id, code, name, kind, locator, default_scope, status, enabled)
            VALUES (:sid, :c, :n, :k, CAST(:loc AS jsonb), CAST(:ds AS jsonb), :st, 1)
            RETURNING id"""), {
            'sid': int(source_id), 'c': code, 'n': code, 'k': kind,
            'loc': json.dumps(locator), 'ds': json.dumps(default_scope) if default_scope else None,
            'st': status,
        }).scalar())
    return did


def _seed_fields(dataset_id, fields):
    for i, f in enumerate(fields):
        with chat_engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO office.ds_field
                    (dataset_id, source_name, display_name, dtype, semantic_role, nullable, pk,
                     watermark, sensitive_level, mask_rule, sort_no)
                VALUES (:d, :sn, :dn, :dt, :sr, :nl, :pk, :wm, :sl, :mr, :so)"""), {
                'd': int(dataset_id), 'sn': f['source_name'], 'dn': f.get('display_name', f['source_name']),
                'dt': f.get('dtype', 'text'), 'sr': f.get('semantic_role', 'text'),
                'nl': True, 'pk': bool(f.get('pk', False)), 'wm': bool(f.get('watermark', False)),
                'sl': f.get('sensitive_level', 'none'), 'mr': f.get('mask_rule', 'none'),
                'so': i,
            })


def _add_policy(subject_type, subject_value, dataset_id, scope_kind, metric_code=None,
                field_masks=None, row_limit=2000):
    with chat_engine.begin() as conn:
        return int(conn.execute(text("""
            INSERT INTO office.data_policy
                (subject_type, subject_value, dataset_id, metric_code, scope_kind,
                 field_masks, row_limit, enabled, updated_by)
            VALUES (:st, :sv, :di, :mc, :sk, CAST(:fm AS jsonb), :rl, 1, 'data01_test')
            RETURNING id"""), {
            'st': subject_type, 'sv': subject_value, 'di': int(dataset_id),
            'mc': metric_code, 'sk': scope_kind, 'fm': json.dumps(field_masks or {}),
            'rl': row_limit,
        }).scalar())


def _seed_metric(code, formula, ds_id, *, dimensions=None, time_field='create_time',
                 filters=None, org_field='', unit='', synonyms=None, status='published',
                 publish=True, name=None):
    with chat_engine.begin() as conn:
        mid = int(conn.execute(text("""
            INSERT INTO office.metric_def (code, name, category, definition, owner_login, status)
            VALUES (:c, :n, 'test', '测试口径', 'data01_admin', :st)
            RETURNING id"""), {
            'c': code, 'n': name or code,
            'st': 'active' if status == 'published' else 'draft',
        }).scalar())
        import datetime as _dt

        confirmed = status in ('confirmed', 'published')
        published = status == 'published'
        now = _dt.datetime.now().astimezone()
        vid = int(conn.execute(text("""
            INSERT INTO office.metric_version
                (metric_id, version_no, status, formula, source_refs, dimensions, filters,
                 time_field, org_field, unit, frequency, synonyms, owner_login, confirmed_by,
                 confirmed_at, published_by, published_at)
            VALUES (:m, 1, :st, :f, CAST(:refs AS jsonb), CAST(:dims AS jsonb),
                    CAST(:flt AS jsonb), :tf, :of, :unit, 'year', CAST(:syn AS jsonb),
                    'data01_admin', :cb, :ca, :pb, :pa)
            RETURNING id"""), {
            'm': mid, 'st': status, 'f': formula,
            'refs': json.dumps([{'dataset_id': int(ds_id), 'role': 'fact'}]),
            'dims': json.dumps(dimensions or []), 'flt': json.dumps(filters or []),
            'tf': time_field, 'of': org_field, 'unit': unit,
            'syn': json.dumps(synonyms or []),
            'cb': 'data01_admin' if confirmed else '',
            'ca': now if confirmed else None,
            'pb': 'data01_admin' if published else '',
            'pa': now if published else None,
        }).scalar())
        if status == 'published':
            conn.execute(text('UPDATE office.metric_def SET current_version_id = :v WHERE id = :m'),
                         {'v': vid, 'm': mid})
    if publish and status == 'published':
        office_config.publish_domains(['metrics', 'data_access'], 'data01_admin')
    return {'metric_id': mid, 'version_id': vid}


def _publish():
    return office_config.publish_domains(['metrics', 'data_access'], 'data01_admin')


def _sz():
    return FakeActor('sz010', role_codes=('user',), is_admin=False, user_id=101)


def _county():
    return FakeActor('xgsyjb003', role_codes=('user',), is_admin=False, user_id=102)


def _admin():
    return FakeActor('data01_admin', role_codes=('admin',), is_admin=True, user_id=1)


def _nobody():
    return FakeActor('data01_nopolicy', role_codes=('user',), is_admin=False, user_id=103)


@pytest.fixture
def sem_env(monkeypatch):
    _clean()
    _create_sem_schema()
    from app.services import identity

    def fake_who(login):
        base = {'login': login, 'name': login, 'employee_id': 1, 'dept_id': 0, 'roles': [],
                'level': -1, 'dept_chain': [], 'dept_subtree': [], 'unit_ids': [],
                'station_ids': [], 'subtree_station_ids': []}
        base.update(WHO.get(login, {}))
        return base

    monkeypatch.setattr(identity, 'who', fake_who)
    identity.CACHE.clear()
    dsn = os.environ.get('TEST_DATABASE_URL') or os.environ['DATABASE_URL']
    monkeypatch.setenv('DATA01_PG_DSN', dsn)
    monkeypatch.delenv('OFFICE_DB_READONLY_DSN', raising=False)
    source = _insert_source('T_DATA01_SRC', 'db',
                            {'dialect': 'postgres', 'schema': 'data01_sem'}, 'DATA01_PG_DSN')
    ds_id = _seed_dataset(
        source['id'], 'T_DATA01_ORDERS', 'db_table',
        {'schema': 'data01_sem', 'view_or_table': 't_orders'},
        default_scope={'org_field': 'station_id', 'unit_field': 'county_id'})
    _seed_fields(ds_id, [
        {'source_name': 'id', 'semantic_role': 'key', 'dtype': 'int', 'pk': True},
        {'source_name': 'station_id', 'semantic_role': 'dimension', 'dtype': 'int'},
        {'source_name': 'county_id', 'semantic_role': 'dimension', 'dtype': 'int'},
        {'source_name': 'status', 'semantic_role': 'dimension', 'dtype': 'text'},
        {'source_name': 'budget', 'semantic_role': 'measure', 'dtype': 'number'},
        {'source_name': 'create_time', 'semantic_role': 'time', 'dtype': 'datetime',
         'watermark': True},
        {'source_name': 'phone', 'semantic_role': 'dimension', 'dtype': 'text',
         'sensitive_level': 'sensitive', 'mask_rule': 'mask_middle'},
        {'source_name': 'secret_note', 'semantic_role': 'text', 'dtype': 'text',
         'sensitive_level': 'secret', 'mask_rule': 'hide'},
    ])
    _add_policy('user', 'sz010', ds_id, 'org')
    _add_policy('user', 'xgsyjb003', ds_id, 'unit')
    _add_policy('role', 'admin', ds_id, 'all')
    env = SimpleNamespace(ds_id=ds_id, source_id=source['id'])
    try:
        yield env
    finally:
        _clean()
        _drop_sem_schema()


# ── 查询与数据范围 ──────────────────────────────────────────────────────

def test_query_scope_org_unit_all_envelope_and_time(sem_env):
    _seed_metric('T_DATA01_COUNT', 'count(*)', sem_env.ds_id,
                 dimensions=['status', 'station_id', 'county_id'], unit='条', publish=False)
    _seed_metric('T_DATA01_BUDGET', 'sum(budget)', sem_env.ds_id,
                 dimensions=['status', 'station_id', 'county_id'], unit='元', publish=False)
    _publish()

    res = semantic.query(_admin(), {'metric_code': 'T_DATA01_COUNT', 'period': '2026',
                                    'include_sql': True})
    assert res['status'] == 'ok'
    assert res['row_count'] == 1 and res['rows'][0]['t_data01_count'] == 12
    assert res['metric']['code'] == 'T_DATA01_COUNT'
    assert res['metric']['version_no'] == 1 and res['metric']['unit'] == '条'
    assert res['source']['datasets'][0]['code'] == 'T_DATA01_ORDERS'
    assert str(res['source']['data_time']).startswith('2026-05-14')
    assert res['scope']['mode'] == 'all'
    assert res['sql']['sql'].lower().startswith('select')

    sz = semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'period': '2026',
                                'include_sql': True})
    assert sz['row_count'] == 1 and sz['rows'][0]['t_data01_count'] == 5
    assert sz['scope']['mode'] == 'org_ids' and 'sql' not in sz
    county = semantic.query(_county(), {'metric_code': 'T_DATA01_COUNT', 'period': '2026'})
    assert county['rows'][0]['t_data01_count'] == 8
    assert county['scope']['mode'] == 'unit_ids'
    assert res['rows'][0]['t_data01_count'] == 12

    assert semantic.query(_admin(), {'metric_code': 'T_DATA01_BUDGET', 'period': '2026'}
                          )['rows'][0]['t_data01_budget'] == pytest.approx(175)
    assert semantic.query(_sz(), {'metric_code': 'T_DATA01_BUDGET', 'period': '2026'}
                          )['rows'][0]['t_data01_budget'] == pytest.approx(150)
    assert semantic.query(_county(), {'metric_code': 'T_DATA01_BUDGET', 'period': '2026'}
                          )['rows'][0]['t_data01_budget'] == pytest.approx(165)

    # 前端改范围参数无效（多余字段被忽略）
    fake = semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'period': '2026',
                                  'scope_kind': 'all', 'org_ids': [], 'user_id': 1,
                                  'role': 'admin', 'data_scope': 'all'})
    assert fake['rows'][0]['t_data01_count'] == 5

    grouped = semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'period': '2026',
                                     'dims': ['status']})
    by_status = {r['status']: r['t_data01_count'] for r in grouped['rows']}
    assert by_status == {'7': 3, '3': 2}
    assert grouped['columns'] == ['status', 't_data01_count']

    assert semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT'})['rows'][0]['t_data01_count'] == 7
    ranged = semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT',
                                    'time_from': '2026-01-01', 'time_to': '2026-03-31'})
    assert ranged['rows'][0]['t_data01_count'] == 3
    assert semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'period': '2026-03'}
                          )['rows'][0]['t_data01_count'] == 1
    assert semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'period': '2026-Q1'}
                          )['rows'][0]['t_data01_count'] == 3

    filtered = semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'period': '2026',
                                      'filters': {'status': ['7', '3']}})
    assert filtered['rows'][0]['t_data01_count'] == 5
    inj = semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'period': '2026',
                                 'filters': {'status': "7' OR 1=1 --"}})
    assert inj['rows'][0]['t_data01_count'] == 0
    assert int(_q('SELECT count(*) FROM data01_sem.t_orders')[0][0]) == 14


def test_masking_sensitive_secret_and_policy_masks(sem_env):
    _seed_metric('T_DATA01_PHONE', 'count(*)', sem_env.ds_id,
                 dimensions=['phone'], time_field='create_time', unit='条', publish=False)
    _seed_metric('T_DATA01_BUDGET', 'sum(budget)', sem_env.ds_id,
                 dimensions=['status'], publish=False)
    _seed_metric('T_DATA01_SECRET', 'count(secret_note)', sem_env.ds_id,
                 dimensions=[], publish=False)
    _publish()

    res = semantic.query(_sz(), {'metric_code': 'T_DATA01_PHONE', 'period': '2026',
                                 'dims': ['phone']})
    assert res['row_count'] == 5
    phones = [r['phone'] for r in res['rows']]
    assert all(p.startswith('138****000') for p in phones), phones
    assert '13800000001' not in json.dumps(res, ensure_ascii=False)
    assert 'secret_note' not in json.dumps(res, ensure_ascii=False)

    _exec("UPDATE office.data_policy SET field_masks = CAST(:fm AS jsonb) "
          "WHERE subject_type = 'user' AND subject_value = 'sz010' "
          "AND dataset_id = :d AND updated_by = 'data01_test'",
          fm=json.dumps({'T_DATA01_BUDGET': 'hide'}), d=sem_env.ds_id)
    masked = semantic.query(_sz(), {'metric_code': 'T_DATA01_BUDGET', 'period': '2026'})
    assert masked['rows'][0]['t_data01_budget'] is None

    with pytest.raises(SemanticError) as exc:
        semantic.query(_admin(), {'metric_code': 'T_DATA01_SECRET', 'period': '2026'})
    assert exc.value.status == 400 and exc.value.code == 'CONTROLLED_QUERY_REJECTED'
    assert 'secret' in exc.value.message


def test_list_and_detail_respect_scope_and_publish(sem_env):
    _seed_metric('T_DATA01_COUNT', 'count(*)', sem_env.ds_id,
                 dimensions=['status', 'station_id'], publish=False)
    _seed_metric('T_DATA01_BUDGET', 'sum(budget)', sem_env.ds_id,
                 dimensions=['status'], publish=False)
    _seed_metric('T_DATA01_DRAFT', 'sum(budget)', sem_env.ds_id,
                 dimensions=[], status='draft', publish=False)
    _publish()

    codes_sz = {m['code'] for m in semantic.list_metrics(_sz())}
    assert codes_sz == {'T_DATA01_COUNT', 'T_DATA01_BUDGET'}
    assert {m['code'] for m in semantic.list_metrics(_admin())} == {
        'T_DATA01_COUNT', 'T_DATA01_BUDGET'}
    assert semantic.list_metrics(_nobody()) == []
    assert 'T_DATA01_DRAFT' not in {m['code'] for m in semantic.list_metrics(_admin())}

    detail = semantic.get_metric(_sz(), 'T_DATA01_COUNT')
    assert detail['version']['formula'] == 'count(*)'
    assert detail['dimensions'] == ['status', 'station_id']
    assert detail['sources'][0]['code'] == 'T_DATA01_ORDERS'
    with pytest.raises(SemanticError) as exc:
        semantic.get_metric(_nobody(), 'T_DATA01_COUNT')
    assert exc.value.status == 403 and exc.value.code == 'DATA_SCOPE_FORBIDDEN'
    with pytest.raises(SemanticError) as exc2:
        semantic.get_metric(_admin(), 'T_DATA01_NOPE')
    assert exc2.value.status == 404 and exc2.value.code == 'METRIC_NOT_FOUND'


# ── 错误与边界 ──────────────────────────────────────────────────────────

def test_not_configured_limit_timeout_and_rejections(sem_env):
    _seed_metric('T_DATA01_COUNT', 'count(*)', sem_env.ds_id,
                 dimensions=['status', 'station_id', 'county_id'], publish=False)
    _seed_metric('T_DATA01_PHONE', 'count(*)', sem_env.ds_id,
                 dimensions=['phone'], publish=False)
    _seed_metric('T_DATA01_NOTIME', 'count(*)', sem_env.ds_id,
                 dimensions=[], time_field='', publish=False)
    _publish()

    res = semantic.query(_sz(), {'metric_code': 'T_DATA01_NOPE', 'question': '不存在的指标'})
    assert res['status'] == 'not_configured' and res['message'] == '未配置口径'
    assert res['rows'] == [] and res['row_count'] == 0
    gap = _q("SELECT missing_kind, missing_ref FROM office.config_gap WHERE id = :i",
             i=res['gap_id'])[0]
    assert gap[0] == 'metric' and gap[1] == 'T_DATA01_NOPE'

    with pytest.raises(SemanticError) as exc:
        semantic.query(_sz(), {})
    assert exc.value.status == 400
    with pytest.raises(SemanticError) as exc2:
        semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'dims': ['budget']})
    assert exc2.value.status == 400 and exc2.value.code == 'CONTROLLED_QUERY_REJECTED'
    with pytest.raises(SemanticError) as exc3:
        semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'filters': {'secret_note': 's1'}})
    assert exc3.value.code == 'CONTROLLED_QUERY_REJECTED'
    with pytest.raises(SemanticError) as exc4:
        semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'filters': {'nope': 1}})
    assert exc4.value.code == 'CONTROLLED_QUERY_REJECTED'
    with pytest.raises(SemanticError) as exc5:
        semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'limit': 0})
    assert exc5.value.status == 400
    with pytest.raises(SemanticError) as exc6:
        semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'limit': 6000})
    assert exc6.value.status == 400
    with pytest.raises(SemanticError) as exc7:
        semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'period': '2026-13'})
    assert exc7.value.code == 'BAD_TIME_RANGE'
    with pytest.raises(SemanticError) as exc8:
        semantic.query(_sz(), {'metric_code': 'T_DATA01_NOTIME', 'period': '2026'})
    assert exc8.value.code == 'CONFIG_MISSING_FIELD'

    # 口径未声明 dimensions 时，允许 ds_field 中 dimension 角色的字段，但仍拒绝 measure
    open_dims = semantic.query(_sz(), {'metric_code': 'T_DATA01_NOTIME', 'dims': ['status']})
    assert open_dims['row_count'] == 2
    with pytest.raises(SemanticError) as exc8b:
        semantic.query(_sz(), {'metric_code': 'T_DATA01_NOTIME', 'dims': ['budget']})
    assert exc8b.value.code == 'CONTROLLED_QUERY_REJECTED'

    # 行数上限：超过阈值拒绝，不返回部分数据
    with pytest.raises(SemanticError) as exc9:
        semantic.query(_sz(), {'metric_code': 'T_DATA01_PHONE', 'period': '2026',
                               'dims': ['phone'], 'limit': 2})
    assert exc9.value.status == 400 and '上限' in exc9.value.message
    ok_small = semantic.query(_sz(), {'metric_code': 'T_DATA01_PHONE', 'period': '2026',
                                      'dims': ['phone'], 'limit': 5})
    assert ok_small['row_count'] == 5

    _exec("UPDATE office.data_policy SET row_limit = 2 WHERE subject_type = 'user' "
          "AND subject_value = 'sz010' AND dataset_id = :d AND updated_by = 'data01_test'",
          d=sem_env.ds_id)
    with pytest.raises(SemanticError) as exc10:
        semantic.query(_sz(), {'metric_code': 'T_DATA01_PHONE', 'period': '2026',
                               'dims': ['phone']})
    assert exc10.value.status == 400 and '上限' in exc10.value.message

    # 无数据范围策略 → 403，不返回数据
    with pytest.raises(SemanticError) as exc11:
        semantic.query(_nobody(), {'metric_code': 'T_DATA01_COUNT', 'period': '2026'})
    assert exc11.value.status == 403 and exc11.value.code == 'DATA_SCOPE_FORBIDDEN'

    # 查询超时映射
    _exec("UPDATE office.data_policy SET row_limit = 2000 WHERE subject_type = 'user' "
          "AND subject_value = 'sz010' AND dataset_id = :d AND updated_by = 'data01_test'",
          d=sem_env.ds_id)
    from app.office.connectors.base import ConnectorError

    def boom(*args, **kwargs):
        raise ConnectorError(408, 'QUERY_TIMEOUT', '查询超时（3000 ms）')

    orig = semantic.db_connector.execute_readonly
    semantic.db_connector.execute_readonly = boom
    try:
        with pytest.raises(SemanticError) as exc12:
            semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'period': '2026'})
        assert exc12.value.status == 408 and exc12.value.code == 'QUERY_TIMEOUT'
    finally:
        semantic.db_connector.execute_readonly = orig

    def boom2(*args, **kwargs):
        raise ConnectorError(503, 'DATASOURCE_UNAVAILABLE', '业务库连接失败')

    semantic.db_connector.execute_readonly = boom2
    try:
        with pytest.raises(SemanticError) as exc13:
            semantic.query(_sz(), {'metric_code': 'T_DATA01_COUNT', 'period': '2026'})
        assert exc13.value.status == 503 and exc13.value.code == 'DATASOURCE_UNAVAILABLE'
    finally:
        semantic.db_connector.execute_readonly = orig


# ── 指标口径管理接口与发布切版 ──────────────────────────────────────────

def _client(holder):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.deps import get_current_actor
    from app.office import admin_data_api

    app = FastAPI()
    app.include_router(admin_data_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)


def test_admin_metric_lifecycle_confirm_publish_and_next_request(sem_env):
    holder = {'actor': _admin()}
    client = _client(holder)

    r = client.post('/api/office/admin/metrics', json={
        'code': 'T_DATA01_LIFE', 'name': '预算合计', 'definition': '测试口径',
        'owner_login': 'data01_admin'})
    assert r.status_code == 200, r.text
    metric = r.json()
    mid = metric['id']
    assert metric['status'] == 'draft'

    body = {'formula': 'sum(budget)',
            'source_refs': [{'dataset_id': sem_env.ds_id}],
            'dimensions': ['status', 'station_id', 'county_id'],
            'time_field': 'create_time', 'unit': '元'}
    r = client.post('/api/office/admin/metrics/%d/versions' % mid, json=body)
    assert r.status_code == 200, r.text
    v1 = r.json()
    assert v1['version_no'] == 1 and v1['status'] == 'draft'

    # 未发布不能被问数使用，并记缺口
    before = semantic.query(_sz(), {'metric_code': 'T_DATA01_LIFE', 'period': '2026'})
    assert before['status'] == 'not_configured'
    gap = _q("SELECT missing_ref FROM office.config_gap WHERE id = :i", i=before['gap_id'])[0]
    assert gap[0] == 'T_DATA01_LIFE'

    r = client.post('/api/office/admin/metrics/%d/publish' % mid, json={'version_id': v1['id']})
    assert r.status_code == 409 and r.json()['detail']['code'] == 'METRIC_NOT_CONFIRMED'

    holder['actor'] = _county()
    assert client.post('/api/office/admin/metrics/%d/versions/%d/confirm'
                       % (mid, v1['id'])).status_code == 403
    holder['actor'] = FakeActor('data01_other_admin', role_codes=('admin',), is_admin=True,
                                user_id=77)
    r = client.post('/api/office/admin/metrics/%d/versions/%d/confirm' % (mid, v1['id']))
    assert r.status_code == 403 and r.json()['detail']['code'] == 'NOT_METRIC_OWNER'
    holder['actor'] = _admin()

    r = client.post('/api/office/admin/metrics/%d/versions/%d/confirm' % (mid, v1['id']))
    assert r.status_code == 200, r.text
    assert r.json()['status'] == 'confirmed' and r.json()['confirmed_by'] == 'data01_admin'

    # 已确认但未发布仍不能用于问数
    assert semantic.query(_sz(), {'metric_code': 'T_DATA01_LIFE', 'period': '2026'}
                          )['status'] == 'not_configured'

    r = client.post('/api/office/admin/metrics/%d/publish' % mid, json={'version_id': v1['id']})
    assert r.status_code == 200, r.text
    pub = r.json()
    assert pub['batch_id'] and pub['version']['status'] == 'published'
    assert pub['metric']['current_version_id'] == v1['id']
    domains = {x['domain'] for x in pub['releases']}
    assert domains == {'metrics', 'data_access'}
    active = {x['domain'] for x in pub['active']}
    assert {'metrics', 'data_access'} <= active

    res1 = semantic.query(_sz(), {'metric_code': 'T_DATA01_LIFE', 'period': '2026'})
    assert res1['rows'][0]['t_data01_life'] == pytest.approx(150)
    assert res1['metric']['version_no'] == 1

    # v2：确认并发布后下一次查询即新版本，无需重启
    r = client.post('/api/office/admin/metrics/%d/versions' % mid, json={
        **body, 'formula': 'count(*)'})
    assert r.status_code == 200, r.text
    v2 = r.json()
    assert v2['version_no'] == 2
    assert client.post('/api/office/admin/metrics/%d/versions/%d/confirm'
                       % (mid, v2['id'])).status_code == 200
    r = client.post('/api/office/admin/metrics/%d/publish' % mid, json={'version_id': v2['id']})
    assert r.status_code == 200, r.text
    res2 = semantic.query(_sz(), {'metric_code': 'T_DATA01_LIFE', 'period': '2026'})
    assert res2['rows'][0]['t_data01_life'] == 5
    assert res2['metric']['version_no'] == 2
    old = _q('SELECT status FROM office.metric_version WHERE id = :v', v=v1['id'])[0]
    assert old[0] == 'retired'

    # v3 未确认不能发布
    r = client.post('/api/office/admin/metrics/%d/versions' % mid, json=body)
    v3 = r.json()
    r = client.post('/api/office/admin/metrics/%d/publish' % mid, json={'version_id': v3['id']})
    assert r.status_code == 409

    # 口径校验：secret/非聚合/未知字段/注入/量纲维度
    for bad_body, code in [
        ({**body, 'formula': 'sum(secret_note)'}, 'BAD_FORMULA'),
        ({**body, 'formula': 'budget'}, 'BAD_FORMULA'),
        ({**body, 'formula': 'sum(nope)'}, 'CONFIG_MISSING_FIELD'),
        ({**body, 'formula': 'sum(budget); DROP TABLE office.metric_def'}, 'BAD_FORMULA'),
        ({**body, 'dimensions': ['budget']}, 'BAD_DIMENSIONS'),
        ({**body, 'filters': [{'field': 'secret_note', 'op': '=', 'value': 'x'}]}, 'BAD_FILTERS'),
    ]:
        r = client.post('/api/office/admin/metrics/%d/versions' % mid, json=bad_body)
        assert r.status_code == 400, (bad_body, r.text)
        assert r.json()['detail']['code'] == code, (bad_body, r.text)

    # 列表 / 详情 / 改名
    lst = client.get('/api/office/admin/metrics', params={'q': 'T_DATA01_LIFE'})
    assert lst.status_code == 200 and lst.json()['total'] == 1
    detail = client.get('/api/office/admin/metrics/%d' % mid)
    assert detail.status_code == 200 and len(detail.json()['versions']) == 3
    patched = client.patch('/api/office/admin/metrics/%d' % mid, json={'name': '预算合计（改）'})
    assert patched.status_code == 200 and patched.json()['name'] == '预算合计（改）'
    dup = client.post('/api/office/admin/metrics', json={'code': 'T_DATA01_LIFE'})
    assert dup.status_code == 409 and dup.json()['detail']['code'] == 'METRIC_CODE_EXISTS'


# ── 用户侧 HTTP 接口 ────────────────────────────────────────────────────

def test_user_api_query_metrics_and_function_denial(sem_env):
    _seed_metric('T_DATA01_COUNT', 'count(*)', sem_env.ds_id,
                 dimensions=['status', 'station_id', 'county_id'], publish=False)
    _seed_metric('T_DATA01_BUDGET', 'sum(budget)', sem_env.ds_id,
                 dimensions=['status'], publish=False)
    _publish()

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.deps import get_current_actor
    from app.office import api_data

    app = FastAPI()
    app.include_router(api_data.router, prefix='/api')
    holder = {'actor': _sz()}
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    client = TestClient(app)

    lst = client.get('/api/office/metrics')
    assert lst.status_code == 200
    assert {m['code'] for m in lst.json()['items']} == {'T_DATA01_COUNT', 'T_DATA01_BUDGET'}

    r = client.post('/api/office/data/query', json={'metric_code': 'T_DATA01_COUNT',
                                                      'period': '2026'})
    assert r.status_code == 200, r.text
    body = r.json()
    for key in ('status', 'columns', 'rows', 'row_count', 'metric', 'source', 'scope', 'run_id'):
        assert key in body, key
    assert body['rows'][0]['t_data01_count'] == 5
    assert body['metric']['version_no'] == 1
    run_id = body['run_id']
    assert run_id
    row = _q("SELECT module, status, input FROM office.module_run WHERE run_id = CAST(:r AS uuid)",
             r=run_id)
    assert len(row) == 1 and row[0][0] == 'data' and row[0][1] == 'done'
    assert row[0][2]['metric_code'] == 'T_DATA01_COUNT'

    r = client.post('/api/office/data/query', json={'metric_code': 'T_DATA01_COUNT',
                                                      'period': '2026', 'include_sql': True})
    assert r.status_code == 200 and 'sql' not in r.json()

    d = client.get('/api/office/metrics/T_DATA01_COUNT')
    assert d.status_code == 200 and d.json()['version']['formula'] == 'count(*)'
    miss = client.get('/api/office/metrics/T_DATA01_NOPE')
    assert miss.status_code == 404 and miss.json()['detail']['code'] == 'METRIC_NOT_FOUND'

    r = client.post('/api/office/data/query', json={'metric_code': 'T_DATA01_NOPE'})
    assert r.status_code == 200 and r.json()['status'] == 'not_configured'

    r = client.post('/api/office/data/query', json={'metric_code': 'T_DATA01_COUNT',
                                                      'filters': {'secret_note': 's1'}})
    assert r.status_code == 400 and r.json()['detail']['code'] == 'CONTROLLED_QUERY_REJECTED'

    # 超限 → 400
    r = client.post('/api/office/data/query', json={
        'metric_code': 'T_DATA01_COUNT', 'period': '2026',
        'dims': ['status', 'station_id'], 'limit': 1})
    assert r.status_code == 400
    assert r.json()['detail']['code'] == 'CONTROLLED_QUERY_REJECTED'

    # 功能码收窄：任一角色显式 false 即拒
    _exec("INSERT INTO office.function_grant (role_code, function_code, allowed, updated_by) "
          "VALUES ('no_data', 'office.module.data_query', false, 'data01_test') "
          "ON CONFLICT (role_code, function_code) DO UPDATE SET allowed = false, "
          "updated_by = 'data01_test'")
    holder['actor'] = FakeActor('xgsyjb003', role_codes=('user', 'no_data'),
                                is_admin=False, user_id=102)
    r = client.post('/api/office/data/query', json={'metric_code': 'T_DATA01_COUNT',
                                                      'period': '2026'})
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'FUNCTION_FORBIDDEN'


# ── 验收问题试跑 / 对账 ─────────────────────────────────────────────────

def test_acceptance_question_run_reconcile_and_prepublish_trial(sem_env):
    seeded = _seed_metric('T_DATA01_COUNT', 'count(*)', sem_env.ds_id,
                          dimensions=['status', 'station_id', 'county_id'], publish=False)
    _publish()
    holder = {'actor': _admin()}
    client = _client(holder)

    r = client.post('/api/office/admin/acceptance-questions', json={
        'scope_type': 'metric', 'scope_id': seeded['metric_id'],
        'question': 'T-DATA01 2026 年订单数应为 12',
        'expected': {'query': {'period': '2026'}, 'expect': {'value': 12}}})
    assert r.status_code == 200, r.text
    qid = r.json()['id']

    r = client.post('/api/office/admin/acceptance-questions/%d/run' % qid)
    assert r.status_code == 200, r.text
    run = r.json()
    assert run['passed'] is True and run['ok'] is True
    assert run['checks'][0]['key'] == 'value'
    assert run['checks'][0]['actual'] == 12 and run['checks'][0]['passed'] is True
    assert run['result']['metric']['version_no'] == 1
    saved = _q("SELECT last_run, last_run_at FROM office.acceptance_question WHERE id = :i",
               i=qid)[0]
    assert saved[1] is not None and saved[0]['passed'] is True

    # 改期望 → 对账失败并留痕
    r = client.patch('/api/office/admin/acceptance-questions/%d' % qid, json={
        'expected': {'query': {'period': '2026'}, 'expect': {'value': 999}}})
    assert r.status_code == 200, r.text
    r = client.post('/api/office/admin/acceptance-questions/%d/run' % qid)
    fail = r.json()
    assert fail['passed'] is False and fail['checks'][0]['expected'] == 999
    assert fail['checks'][0]['actual'] == 12

    r = client.post('/api/office/admin/acceptance-questions/run', json={'ids': [qid]})
    assert r.status_code == 200 and r.json()['total'] == 1 and r.json()['passed'] == 0

    # 发布前试跑：新指标未确认 → 失败；确认后按已确认版本试跑；发布后走正常快照
    r = client.post('/api/office/admin/metrics', json={
        'code': 'T_DATA01_TRIAL', 'name': '试跑指标', 'owner_login': 'data01_admin'})
    mid = r.json()['id']
    r = client.post('/api/office/admin/metrics/%d/versions' % mid, json={
        'formula': 'count(*)', 'source_refs': [{'dataset_id': sem_env.ds_id}],
        'dimensions': ['status', 'station_id', 'county_id'], 'time_field': 'create_time'})
    vid = r.json()['id']
    r = client.post('/api/office/admin/acceptance-questions', json={
        'scope_type': 'metric', 'scope_id': mid,
        'question': 'T-DATA01 试跑 2026 订单数应为 12',
        'expected': {'query': {'period': '2026'}, 'expect': {'value': 12}}})
    tq = r.json()['id']

    r = client.post('/api/office/admin/acceptance-questions/%d/run' % tq)
    pre = r.json()
    assert pre['passed'] is False and pre['error']['code'] == 'METRIC_NOT_CONFIRMED'

    assert client.post('/api/office/admin/metrics/%d/versions/%d/confirm'
                       % (mid, vid)).status_code == 200
    r = client.post('/api/office/admin/acceptance-questions/%d/run' % tq)
    trial = r.json()
    assert trial['passed'] is True and trial['result']['metric']['trial'] is True
    assert trial['result']['metric']['version_no'] == 1
    assert trial['result']['rows'][0]['t_data01_trial'] == 12
    assert trial['checks'][0]['actual'] == 12

    assert client.post('/api/office/admin/metrics/%d/publish' % mid,
                       json={'version_id': vid}).status_code == 200
    r = client.post('/api/office/admin/acceptance-questions/%d/run' % tq)
    normal = r.json()
    assert normal['passed'] is True and normal['result']['metric']['trial'] is False
    assert normal['checks'][0]['actual'] == 12

    # ADM-02：dataset scope 已支持试跑（原 DATA-01 记为未实现）
    r = client.post('/api/office/admin/acceptance-questions', json={
        'scope_type': 'dataset', 'scope_id': sem_env.ds_id,
        'question': 'T-DATA01 数据集行数应为 14', 'expected': {'expect': {'row_count': 14}}})
    dq = r.json()['id']
    r = client.post('/api/office/admin/acceptance-questions/%d/run' % dq)
    assert r.json()['passed'] is True
    assert r.json()['result']['dataset']['code'] == 'T_DATA01_ORDERS'
    assert r.json()['result']['row_count'] == 14

    lst = client.get('/api/office/admin/acceptance-questions',
                     params={'scope_type': 'metric', 'scope_id': seeded['metric_id']})
    assert lst.status_code == 200 and lst.json()['total'] == 1
    assert client.delete('/api/office/admin/acceptance-questions/%d' % dq).status_code == 200


# ── 真实业务库（RES-01 映射）验证 ────────────────────────────────────────

def test_real_mysql_business_counts_by_scope(sem_env):
    try:
        import pymysql

        from app.secretary import config as sec_config

        mysql = pymysql.connect(cursorclass=pymysql.cursors.DictCursor, connect_timeout=6,
                                read_timeout=15, charset='utf8mb4', **sec_config.DB)
    except Exception as exc:                            # noqa: BLE001
        pytest.skip('业务库不可达：%s' % exc)
    try:
        cur = mysql.cursor()

        def direct(sql):
            cur.execute(sql)
            return cur.fetchone()

        t = 'dlj_data.t_power_ai_work_order'
        total_all = int(direct('SELECT count(*) AS n FROM ' + t)['n'])
        st25_all = int(direct('SELECT count(*) AS n FROM ' + t +
                              ' WHERE power_station_id = 25')['n'])
        ct1_all = int(direct('SELECT count(*) AS n FROM ' + t +
                             ' WHERE county_company_id = 1')['n'])
        total_2026 = int(direct("SELECT count(*) AS n FROM " + t +
                                " WHERE year = '2026'")['n'])
        st25_2026 = int(direct("SELECT count(*) AS n FROM " + t +
                               " WHERE year = '2026' AND power_station_id = 25")['n'])
        ct1_2026 = int(direct("SELECT count(*) AS n FROM " + t +
                              " WHERE year = '2026' AND county_company_id = 1")['n'])
        st25_budget = direct("SELECT SUM(total_budget) AS s FROM " + t +
                             " WHERE year = '2026' AND power_station_id = 25")['s']
    finally:
        mysql.close()

    # 只读业务库兜底连接（未配 OFFICE_DB_READONLY_DSN）需要提示
    from app.office.connectors.base import readonly_fallback_warning
    assert readonly_fallback_warning()

    source = _insert_source('T_DATA01_REAL', 'db',
                            {'dialect': 'mysql', 'schema': 'dlj_data'}, '')
    ds_id = _seed_dataset(
        source['id'], 'T_DATA01_REAL_WO', 'db_table',
        {'schema': 'dlj_data', 'view_or_table': 't_power_ai_work_order'},
        default_scope={'org_field': 'power_station_id', 'unit_field': 'county_company_id'})
    _seed_fields(ds_id, [
        {'source_name': 'id', 'semantic_role': 'key', 'dtype': 'int', 'pk': True},
        {'source_name': 'power_station_id', 'semantic_role': 'dimension', 'dtype': 'int'},
        {'source_name': 'county_company_id', 'semantic_role': 'dimension', 'dtype': 'int'},
        {'source_name': 'year', 'semantic_role': 'time', 'dtype': 'text'},
        {'source_name': 'total_budget', 'semantic_role': 'measure', 'dtype': 'number'},
    ])
    _add_policy('user', 'sz010', ds_id, 'org')
    _add_policy('user', 'xgsyjb003', ds_id, 'unit')
    _add_policy('role', 'admin', ds_id, 'all')
    _seed_metric('T_DATA01_REAL_COUNT', 'count(*)', ds_id,
                 dimensions=['power_station_id', 'county_company_id'],
                 time_field='year', unit='条', publish=False)
    _seed_metric('T_DATA01_REAL_BUDGET', 'sum(total_budget)', ds_id,
                 dimensions=['power_station_id', 'county_company_id'],
                 time_field='year', unit='元', publish=False)
    _publish()

    sz_all = semantic.query(_sz(), {'metric_code': 'T_DATA01_REAL_COUNT'})
    ct_all = semantic.query(_county(), {'metric_code': 'T_DATA01_REAL_COUNT'})
    ad_all = semantic.query(_admin(), {'metric_code': 'T_DATA01_REAL_COUNT'})
    assert sz_all['rows'][0]['t_data01_real_count'] == st25_all
    assert ct_all['rows'][0]['t_data01_real_count'] == ct1_all
    assert ad_all['rows'][0]['t_data01_real_count'] == total_all
    assert st25_all <= ct1_all <= total_all and st25_all < total_all

    sz26 = semantic.query(_sz(), {'metric_code': 'T_DATA01_REAL_COUNT', 'period': '2026'})
    ct26 = semantic.query(_county(), {'metric_code': 'T_DATA01_REAL_COUNT', 'period': '2026'})
    ad26 = semantic.query(_admin(), {'metric_code': 'T_DATA01_REAL_COUNT', 'period': '2026'})
    assert sz26['rows'][0]['t_data01_real_count'] == st25_2026
    assert ct26['rows'][0]['t_data01_real_count'] == ct1_2026
    assert ad26['rows'][0]['t_data01_real_count'] == total_2026
    assert sz26['scope']['mode'] == 'org_ids'
    assert ct26['scope']['mode'] == 'unit_ids'

    # 维度分组：县级账号不能看到县 2（曾都）
    grouped = semantic.query(_county(), {'metric_code': 'T_DATA01_REAL_COUNT', 'period': '2026',
                                         'dims': ['county_company_id']})
    counties = {int(r['county_company_id']) for r in grouped['rows']}
    assert counties == {1}, counties

    budget = semantic.query(_sz(), {'metric_code': 'T_DATA01_REAL_BUDGET', 'period': '2026'})
    assert float(budget['rows'][0]['t_data01_real_budget']) == pytest.approx(float(st25_budget or 0))
    assert budget['source']['data_time'] is not None
