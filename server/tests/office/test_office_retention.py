# -*- coding: utf-8 -*-
"""B12 保留策略：office 新表默认只统计（dry-run），开关打开才真删。

覆盖：
1. run_citation / module_run / action_gate / action_token / feedback_event / config_gap
   到期候选在 dry-run 与默认开关下都只统计不删；
2. RETENTION_OFFICE_PURGE_*=1 时只删到期的：case 关联的 feedback_event、未过期的
   action_token、新数据都不动；
3. 连跑两次幂等。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.agent import db as adb
from app.agent import retention
from app.office import init as office_init

DAYS = 30


def _now() -> datetime:
    return datetime.now(timezone.utc)


@pytest.fixture(scope='module', autouse=True)
def _schema():
    adb.execute('create schema if not exists qa')
    adb.ensure()
    office_init.ensure()


@pytest.fixture()
def office_rows(monkeypatch):
    """造一组到期/未到期行；把 *天数 统一设为 30 天，避免影响库里其它行。"""
    monkeypatch.setenv('RETENTION_OFFICE_RUN_CITATION_DAYS', str(DAYS))
    monkeypatch.setenv('RETENTION_OFFICE_MODULE_RUN_DAYS', str(DAYS))
    monkeypatch.setenv('RETENTION_OFFICE_ACTION_GATE_DAYS', str(DAYS))
    monkeypatch.setenv('RETENTION_OFFICE_ACTION_TOKEN_DAYS', str(DAYS))
    monkeypatch.setenv('RETENTION_OFFICE_FEEDBACK_EVENT_DAYS', str(DAYS))
    monkeypatch.setenv('RETENTION_OFFICE_CONFIG_GAP_DAYS', str(DAYS))
    old = _now() - timedelta(days=DAYS + 1)
    recent = _now() - timedelta(days=5)
    run_id = str(uuid.uuid4())
    ids: dict[str, list[int]] = {}
    made: list[tuple[str, int]] = []

    def add(table: str, sql: str, params):
        row = adb.one(sql + ' returning id', params)
        ids.setdefault(table, []).append(int(row['id']))
        made.append((table, int(row['id'])))

    # run_citation / module_run / config_gap：旧 = 候选，新 = 保留
    for typ, when in (('old', old), ('new', recent)):
        add('run_citation',
            'insert into office.run_citation (run_id, seq, citation_type, ref_id, '
            'version_no, title, snippet, created_at) values (%s::uuid, %s, %s, 1, '
            "'', '', '', %s)",
            (run_id, 1 if typ == 'old' else 2, 'metric', when))
        add('module_run',
            "insert into office.module_run (run_id, module, input, output, status, "
            "created_at) values (%s::uuid, %s, '{}'::jsonb, '{}'::jsonb, 'done', %s)",
            (run_id, 'data', when))
        add('config_gap',
            'insert into office.config_gap (user_login, question, missing_kind, status, '
            'created_at) values (%s, %s, %s, %s, %s)',
            ('re_test', typ, 'metric', 'open', when))
    # action_gate：旧 = 候选（action_run_id 无 FK，随便给个 id）
    for gate_no, when in ((1, old), (2, recent)):
        add('action_gate',
            'insert into office.action_gate (action_run_id, gate_no, gate_code, status, '
            'created_at) values (990001, %s, %s, %s, %s)',
            (gate_no, 'permission', 'passed', when))
    # action_token：过期 used = 候选；未过期 used / 过期 active 都不动
    add('action_token',
        'insert into office.action_token (jti, actor_login, action_id, object_type, '
        'object_id, params_hash, risk, expires_at, used_at, status, created_at) values '
        "(%s::uuid, 're', 'test.write', '', '', 'h', 'L2', %s, %s, 'used', %s)",
        (str(uuid.uuid4()), old, old, old))
    add('action_token',
        'insert into office.action_token (jti, actor_login, action_id, object_type, '
        'object_id, params_hash, risk, expires_at, used_at, status, created_at) values '
        "(%s::uuid, 're', 'test.write', '', '', 'h', 'L2', %s, %s, 'used', %s)",
        (str(uuid.uuid4()), recent, recent, recent))
    add('action_token',
        'insert into office.action_token (jti, actor_login, action_id, object_type, '
        'object_id, params_hash, risk, expires_at, status, created_at) values '
        "(%s::uuid, 're', 'test.write', '', '', 'h', 'L2', %s, 'active', %s)",
        (str(uuid.uuid4()), old, old))
    # feedback_event：旧且无 case = 候选；旧但 case 关联的保留；新 = 保留
    add('feedback_event',
        'insert into office.feedback_event (user_id, user_login, content, created_at) '
        "values (990001, 're', 're old unlinked', %s)", (old,))
    add('feedback_event',
        'insert into office.feedback_event (user_id, user_login, content, case_id, '
        "created_at) values (990001, 're', 're old linked', 990001, %s)", (old,))
    add('feedback_event',
        'insert into office.feedback_event (user_id, user_login, content, created_at) '
        "values (990001, 're', 're new', %s)", (recent,))
    try:
        yield ids, old, recent
    finally:
        for table, row_id in reversed(made):
            adb.execute('delete from office.%s where id = %%s' % table, (row_id,))


def _exists(table: str, row_id: int) -> bool:
    return adb.one('select count(*) as n from office.%s where id = %%s' % table,
                   (row_id,))['n'] == 1


def test_office_retention_dry_run_and_default_off_only_report(office_rows, monkeypatch):
    ids, old, recent = office_rows
    for flag in ('RETENTION_OFFICE_PURGE_RUN_CITATIONS', 'RETENTION_OFFICE_PURGE_MODULE_RUNS',
                 'RETENTION_OFFICE_PURGE_ACTION_GATES', 'RETENTION_OFFICE_PURGE_ACTION_TOKENS',
                 'RETENTION_OFFICE_PURGE_FEEDBACK_EVENTS',
                 'RETENTION_OFFICE_PURGE_CONFIG_GAPS'):
        monkeypatch.delenv(flag, raising=False)

    dry = retention.run(dry_run=True)
    sec = dry['office']
    # 每类至少 1 个到期候选；dry-run 只统计
    for key in ('run_citation', 'module_run', 'action_gate', 'action_token',
                'feedback_event', 'config_gap'):
        assert sec[key]['candidates'] >= 1, (key, sec[key])
        assert sec[key]['purged'] == 0, (key, sec[key])
        assert sec[key]['enabled'] is False, (key, sec[key])
    assert _exists('action_token', ids['action_token'][0])
    assert _exists('feedback_event', ids['feedback_event'][0])
    assert _exists('module_run', ids['module_run'][0])

    # 不开开关的真实 run 也不删
    out = retention.run(dry_run=False)
    for key in sec:
        assert out['office'][key]['purged'] == 0, (key, out['office'][key])
    assert _exists('action_token', ids['action_token'][0])
    assert _exists('feedback_event', ids['feedback_event'][0])
    assert _exists('module_run', ids['module_run'][0])


def test_office_retention_purge_switch_deletes_only_expired(office_rows, monkeypatch):
    ids, old, recent = office_rows
    monkeypatch.setenv('RETENTION_OFFICE_PURGE_RUN_CITATIONS', '1')
    monkeypatch.setenv('RETENTION_OFFICE_PURGE_MODULE_RUNS', '1')
    monkeypatch.setenv('RETENTION_OFFICE_PURGE_ACTION_GATES', '1')
    monkeypatch.setenv('RETENTION_OFFICE_PURGE_ACTION_TOKENS', '1')
    monkeypatch.setenv('RETENTION_OFFICE_PURGE_FEEDBACK_EVENTS', '1')
    monkeypatch.setenv('RETENTION_OFFICE_PURGE_CONFIG_GAPS', '1')

    out = retention.run(dry_run=False)
    sec = out['office']
    for key in ('run_citation', 'module_run', 'action_gate', 'action_token',
                'feedback_event', 'config_gap'):
        assert sec[key]['enabled'] is True
        assert sec[key]['purged'] >= 1, (key, sec[key])

    # 到期的被删
    assert not _exists('run_citation', ids['run_citation'][0])
    assert not _exists('module_run', ids['module_run'][0])
    assert not _exists('action_gate', ids['action_gate'][0])
    assert not _exists('action_token', ids['action_token'][0])
    assert not _exists('feedback_event', ids['feedback_event'][0])
    assert not _exists('config_gap', ids['config_gap'][0])
    # 未到期、case 关联、active 令牌保留
    assert _exists('run_citation', ids['run_citation'][1])
    assert _exists('module_run', ids['module_run'][1])
    assert _exists('action_gate', ids['action_gate'][1])
    assert _exists('action_token', ids['action_token'][1])
    assert _exists('action_token', ids['action_token'][2])
    assert _exists('feedback_event', ids['feedback_event'][1])
    assert _exists('feedback_event', ids['feedback_event'][2])
    assert _exists('config_gap', ids['config_gap'][1])

    again = retention.run(dry_run=False)
    for key in sec:
        assert again['office'][key]['candidates'] == 0, (key, again['office'][key])
        assert again['office'][key]['purged'] == 0, (key, again['office'][key])
