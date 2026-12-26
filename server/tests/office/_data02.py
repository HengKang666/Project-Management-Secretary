# -*- coding: utf-8 -*-
"""DATA-02 测试公共夹具：测试库建数、身份映射、规则/预警造数、清理。"""
from __future__ import annotations

import datetime as dt
import json
import os
from types import SimpleNamespace

from sqlalchemy import text

from app.core.database import chat_engine
from app.office import config as office_config
from app.office import init as office_init


class FakeActor:
    type = 'user'

    def __init__(self, username='data02_admin', role_codes=('admin',), is_admin=True, user_id=1):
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
    'data02_admin': {'dept_id': 1, 'roles': []},
    'data02_other_admin': {'dept_id': 1, 'roles': []},
    'data02_nopolicy': {'dept_id': 99, 'roles': []},
}


def actor_admin(login='data02_admin', is_admin=True):
    return FakeActor(login, role_codes=('admin',) if is_admin else ('user',), is_admin=is_admin,
                     user_id=1)


def actor_sz():
    return FakeActor('sz010', role_codes=('user',), is_admin=False, user_id=101)


def actor_county():
    return FakeActor('xgsyjb003', role_codes=('user',), is_admin=False, user_id=102)


def actor_nobody():
    return FakeActor('data02_nopolicy', role_codes=('user',), is_admin=False, user_id=103)


def exec_sql(sql: str, **params):
    with chat_engine.begin() as conn:
        return conn.execute(text(sql), params)


def q(sql: str, **params):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), params).all()


def cleanup():
    with chat_engine.begin() as conn:
        conn.execute(text("DELETE FROM office.rule_def WHERE code LIKE 'T_DATA02_%'"))
        conn.execute(text("DELETE FROM office.metric_def WHERE code LIKE 'T_DATA02_%'"))
        conn.execute(text("DELETE FROM office.ds_source WHERE code LIKE 'T_DATA02_%'"))
        conn.execute(text('DELETE FROM office.cfg_active'))
        conn.execute(text('DELETE FROM office.cfg_release'))
        conn.execute(text("DELETE FROM office.data_policy WHERE updated_by = 'data02_test'"))
        conn.execute(text("DELETE FROM office.function_grant WHERE updated_by = 'data02_test'"))
        conn.execute(text("DELETE FROM office.config_gap WHERE missing_ref LIKE 'T_DATA02_%'"))
        conn.execute(text(
            "DELETE FROM office.module_run WHERE input::text LIKE '%T_DATA02_%' "
            "OR output::text LIKE '%T_DATA02_%'"))
        conn.execute(text("DELETE FROM base.audit_log WHERE actor_name LIKE 'data02_%'"))
        conn.execute(text(
            "DELETE FROM ad_chat.chat_task WHERE dedupe_key LIKE 'alert:T_DATA02_%'"))
        conn.execute(text(
            "DELETE FROM ad_chat.chat_message WHERE body::text LIKE '%T_DATA02_%'"))
        conn.execute(text("DELETE FROM kb.document WHERE filename LIKE 'T-DATA02-%'"))
        conn.execute(text("DELETE FROM kb.knowledge_base WHERE name = 'T-DATA02-KB'"))
    try:
        office_init.ensure()
    except Exception:                                    # noqa: BLE001
        pass
    office_config.invalidate()
    try:
        from app.office.modules import alert as alert_module

        alert_module.reset_schedule_state()
    except Exception:                                    # noqa: BLE001
        pass


def create_schema():
    with chat_engine.begin() as conn:
        conn.execute(text('DROP SCHEMA IF EXISTS data02_sem CASCADE'))
        conn.execute(text('CREATE SCHEMA data02_sem'))
        conn.execute(text(
            'CREATE TABLE data02_sem.t_orders ('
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
                'INSERT INTO data02_sem.t_orders (id, station_id, county_id, status, budget, '
                'create_time, phone, secret_note) VALUES '
                '(:id, :st, :ct, :status, :budget, CAST(:ts AS timestamp), :phone, :sec)'), {
                'id': row[0], 'st': row[1], 'ct': row[2], 'status': row[3], 'budget': row[4],
                'ts': row[5], 'phone': row[6], 'sec': row[7],
            })


def drop_schema():
    with chat_engine.begin() as conn:
        conn.execute(text('DROP SCHEMA IF EXISTS data02_sem CASCADE'))


def insert_source(code, kind, config, credential_ref='', status='active', enabled=1):
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            INSERT INTO office.ds_source (code, name, kind, config, credential_ref, status, enabled)
            VALUES (:c, :n, :k, CAST(:cfg AS jsonb), :cred, :st, :en)
            RETURNING *"""), {
            'c': code, 'n': code, 'k': kind, 'cfg': json.dumps(config or {}),
            'cred': credential_ref, 'st': status, 'en': enabled,
        }).mappings().first()
    return dict(row)


def seed_dataset(source_id, code, kind, locator, default_scope=None, status='active'):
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


def seed_fields(dataset_id, fields):
    for i, f in enumerate(fields):
        with chat_engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO office.ds_field
                    (dataset_id, source_name, display_name, dtype, semantic_role, nullable, pk,
                     watermark, sensitive_level, mask_rule, sort_no)
                VALUES (:d, :sn, :dn, :dt, :sr, :nl, :pk, :wm, :sl, :mr, :so)"""), {
                'd': int(dataset_id), 'sn': f['source_name'],
                'dn': f.get('display_name', f['source_name']), 'dt': f.get('dtype', 'text'),
                'sr': f.get('semantic_role', 'text'), 'nl': True, 'pk': bool(f.get('pk', False)),
                'wm': bool(f.get('watermark', False)),
                'sl': f.get('sensitive_level', 'none'), 'mr': f.get('mask_rule', 'none'),
                'so': i,
            })


def add_policy(subject_type, subject_value, dataset_id, scope_kind, metric_code=None,
               field_masks=None, row_limit=2000):
    with chat_engine.begin() as conn:
        return int(conn.execute(text("""
            INSERT INTO office.data_policy
                (subject_type, subject_value, dataset_id, metric_code, scope_kind,
                 field_masks, row_limit, enabled, updated_by)
            VALUES (:st, :sv, :di, :mc, :sk, CAST(:fm AS jsonb), :rl, 1, 'data02_test')
            RETURNING id"""), {
            'st': subject_type, 'sv': subject_value, 'di': int(dataset_id),
            'mc': metric_code, 'sk': scope_kind, 'fm': json.dumps(field_masks or {}),
            'rl': row_limit,
        }).scalar())


def seed_metric(code, formula, ds_id, *, dimensions=None, time_field='create_time',
                filters=None, org_field='', unit='', status='published', publish=False,
                name=None):
    with chat_engine.begin() as conn:
        mid = int(conn.execute(text("""
            INSERT INTO office.metric_def (code, name, category, definition, owner_login, status)
            VALUES (:c, :n, 'test', '测试口径', 'data02_admin', :st)
            RETURNING id"""), {
            'c': code, 'n': name or code,
            'st': 'active' if status == 'published' else 'draft',
        }).scalar())
        now = dt.datetime.now().astimezone()
        confirmed = status in ('confirmed', 'published')
        published = status == 'published'
        vid = int(conn.execute(text("""
            INSERT INTO office.metric_version
                (metric_id, version_no, status, formula, source_refs, dimensions, filters,
                 time_field, org_field, unit, frequency, synonyms, owner_login, confirmed_by,
                 confirmed_at, published_by, published_at)
            VALUES (:m, 1, :st, :f, CAST(:refs AS jsonb), CAST(:dims AS jsonb),
                    CAST(:flt AS jsonb), :tf, :of, :unit, 'year', '[]'::jsonb,
                    'data02_admin', :cb, :ca, :pb, :pa)
            RETURNING id"""), {
            'm': mid, 'st': status, 'f': formula,
            'refs': json.dumps([{'dataset_id': int(ds_id), 'role': 'fact'}]),
            'dims': json.dumps(dimensions or []), 'flt': json.dumps(filters or []),
            'tf': time_field, 'of': org_field, 'unit': unit,
            'cb': 'data02_admin' if confirmed else '', 'ca': now if confirmed else None,
            'pb': 'data02_admin' if published else '', 'pa': now if published else None,
        }).scalar())
        if published:
            conn.execute(text('UPDATE office.metric_def SET current_version_id = :v WHERE id = :m'),
                         {'v': vid, 'm': mid})
    if publish:
        office_config.publish_domains(['metrics', 'data_access'], 'data02_admin')
    return {'metric_id': mid, 'version_id': vid}


def publish(domains=None):
    return office_config.publish_domains(domains or ['metrics', 'data_access'], 'data02_admin')


def make_kb_doc(name='T-DATA02-制度.txt'):
    with chat_engine.begin() as conn:
        kb = int(conn.execute(text("""
            INSERT INTO kb.knowledge_base
                (name, embedding_model, embedding_dim, chunk_size, chunk_overlap, status,
                 qa_enabled)
            VALUES ('T-DATA02-KB', 'mock', 1024, 512, 64, 'active', false)
            RETURNING id""")).scalar())
        doc = int(conn.execute(text("""
            INSERT INTO kb.document
                (kb_id, version_no, is_active, filename, file_ext, file_size, storage_path,
                 content_hash, parse_status, has_conflict, chunk_count, visibility, owner_id)
            VALUES (:kb, 1, true, :fn, 'txt', 1, '', '', 'ready', false, 0, 'public', 0)
            RETURNING id"""), {'kb': kb, 'fn': name}).scalar())
    return doc


def seed_rule(code, condition, *, kind='prescreen', threshold=None, severity='warn',
              message_template='', suggestion='', basis_doc_id=None, basis_clause='',
              trigger=None, measure_refs=None, status='published', owner_login='data02_admin',
              publish=True, name=None):
    published = status == 'published'
    now = dt.datetime.now().astimezone()
    with chat_engine.begin() as conn:
        rid = int(conn.execute(text("""
            INSERT INTO office.rule_def (code, name, kind, scope, owner_login, status)
            VALUES (:c, :n, :k, '{}'::jsonb, :o, :st)
            RETURNING id"""), {
            'c': code, 'n': name or code, 'k': kind, 'o': owner_login,
            'st': 'active' if published else 'draft',
        }).scalar())
        vid = int(conn.execute(text("""
            INSERT INTO office.rule_version
                (rule_id, version_no, status, condition, threshold, severity, message_template,
                 suggestion, basis_doc_id, basis_clause, trigger, measure_refs, owner_login,
                 confirmed_by, confirmed_at, published_by, published_at)
            VALUES (:r, 1, :st, CAST(:cond AS jsonb), CAST(:thr AS jsonb), :sev, :msg,
                    :sug, :bdi, :bcl, CAST(:trig AS jsonb), CAST(:mref AS jsonb), :owner,
                    :cb, :ca, :pb, :pa)
            RETURNING id"""), {
            'r': rid, 'st': status, 'cond': json.dumps(condition),
            'thr': json.dumps(threshold if threshold is not None else {}),
            'sev': severity, 'msg': message_template, 'sug': suggestion,
            'bdi': basis_doc_id, 'bcl': basis_clause,
            'trig': json.dumps(trigger or {}), 'mref': json.dumps(measure_refs or []),
            'owner': owner_login,
            'cb': 'data02_admin' if status in ('confirmed', 'published') else '',
            'ca': now if status in ('confirmed', 'published') else None,
            'pb': 'data02_admin' if published else '',
            'pa': now if published else None,
        }).scalar())
        if published:
            conn.execute(text(
                'UPDATE office.rule_def SET current_version_id = :v WHERE id = :r'),
                {'v': vid, 'r': rid})
    if publish and published:
        office_config.publish_domains(['rules'], 'data02_admin')
    return {'rule_id': rid, 'version_id': vid}


def setup(monkeypatch):
    cleanup()
    create_schema()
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
    monkeypatch.setenv('DATA02_PG_DSN', dsn)
    monkeypatch.delenv('OFFICE_DB_READONLY_DSN', raising=False)
    source = insert_source('T_DATA02_SRC', 'db',
                           {'dialect': 'postgres', 'schema': 'data02_sem'}, 'DATA02_PG_DSN')
    ds_id = seed_dataset(
        source['id'], 'T_DATA02_ORDERS', 'db_table',
        {'schema': 'data02_sem', 'view_or_table': 't_orders'},
        default_scope={'org_field': 'station_id', 'unit_field': 'county_id'})
    seed_fields(ds_id, [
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
    add_policy('user', 'sz010', ds_id, 'org')
    add_policy('user', 'xgsyjb003', ds_id, 'unit')
    add_policy('role', 'admin', ds_id, 'all')
    count_m = seed_metric('T_DATA02_COUNT', 'count(*)', ds_id,
                          dimensions=['status', 'station_id', 'county_id'], unit='条')
    budget_m = seed_metric('T_DATA02_BUDGET', 'sum(budget)', ds_id,
                           dimensions=['status', 'station_id', 'county_id'], unit='元')
    publish(['metrics', 'data_access'])
    return SimpleNamespace(ds_id=ds_id, source_id=source['id'],
                           count_metric_id=count_m['metric_id'],
                           budget_metric_id=budget_m['metric_id'])


def teardown():
    cleanup()
    drop_schema()


def reset_schedule_state():
    from app.office.modules import alert as alert_module

    alert_module.reset_schedule_state()


def admin_client(holder):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.deps import get_current_actor
    from app.office import admin_rules_api

    app = FastAPI()
    app.include_router(admin_rules_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)


def user_client(holder):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.deps import get_current_actor
    from app.office import api_rules

    app = FastAPI()
    app.include_router(api_rules.router, prefix='/api/office')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)
