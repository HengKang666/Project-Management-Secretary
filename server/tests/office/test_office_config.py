# -*- coding: utf-8 -*-
"""CORE-01 / B02 验收：office 配置发布、active 快照缓存、回滚、审计与接口。"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date, datetime

import pytest
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import config as office_config

DOMAINS = list(office_config.DOMAINS)


class FakeActor:
    type = 'user'

    def __init__(self, username: str = 'core01_admin', permissions=('system:config',),
                 is_admin: bool = True, user_id: int = 9001):
        self.username = username
        self.display_name = username
        self.permissions = set(permissions)
        self.is_admin = is_admin
        self.user_id = user_id
        self.role_codes = ['admin'] if is_admin else ['user']


def _q(sql: str, **params):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), params).all()


def _exec(sql: str, **params):
    with chat_engine.begin() as conn:
        return conn.execute(text(sql), params)


def _json_default(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, uuid.UUID):
        return str(v)
    return str(v)


def _canonical(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                      default=_json_default)


def _checksum(snapshot) -> str:
    return hashlib.sha256(_canonical(snapshot).encode('utf-8')).hexdigest()


def _clean() -> None:
    with chat_engine.begin() as conn:
        conn.execute(text('DELETE FROM office.cfg_active'))
        conn.execute(text('DELETE FROM office.cfg_release'))
        conn.execute(text("DELETE FROM office.intent_rule WHERE code LIKE 'T-CORE01-%'"))
        conn.execute(text("DELETE FROM office.ds_object_map WHERE owner_login = 'core01-test'"))
        conn.execute(text("DELETE FROM office.metric_def WHERE code LIKE 'T-CORE01-%'"))
        conn.execute(text("DELETE FROM office.rule_def WHERE code LIKE 'T-CORE01-%'"))
        conn.execute(text("DELETE FROM office.ds_source WHERE code LIKE 'T-CORE01-%'"))
        conn.execute(text("DELETE FROM office.tool_def WHERE action_id LIKE 'tcore01.%'"))
        conn.execute(text("DELETE FROM office.data_policy WHERE updated_by = 'core01-test'"))
        conn.execute(text("DELETE FROM office.doc_policy WHERE updated_by = 'core01-test'"))
        conn.execute(text(
            "DELETE FROM base.audit_log WHERE action IN ('config.publish','config.rollback')"))


@pytest.fixture(autouse=True)
def clean_office_config():
    _clean()
    office_config.invalidate()
    yield
    _clean()
    office_config.invalidate()


def _seed_all() -> dict:
    """造一套测试配置（各域都有内容 + 一些不该进快照的停用/草稿行）。"""
    with chat_engine.begin() as conn:
        sid = int(conn.execute(text("""
            INSERT INTO office.ds_source (code, name, kind, config, credential_ref, status, enabled)
            VALUES ('T-CORE01-SRC', '测试源', 'api', CAST(:cfg AS jsonb), 'REF_ONLY', 'active', 1)
            RETURNING id"""), {'cfg': json.dumps({
                'base_url': 'http://example.invalid',
                'api_key': 'SECRET-XYZ',
                'nested': {'token': 'T0KEN'},
            })}).scalar())
        conn.execute(text("""
            INSERT INTO office.ds_source (code, name, kind, status, enabled)
            VALUES ('T-CORE01-DRAFT', '草稿源', 'api', 'draft', 1)"""))
        did = int(conn.execute(text("""
            INSERT INTO office.ds_dataset (source_id, code, name, kind, locator, status, enabled)
            VALUES (:s, 'T-CORE01-DS', '测试集', 'api', CAST(:loc AS jsonb), 'active', 1)
            RETURNING id"""), {'s': sid, 'loc': json.dumps({'method': 'GET', 'path': '/x'})}).scalar())
        conn.execute(text("""
            INSERT INTO office.ds_field (dataset_id, source_name, display_name, dtype,
                                         semantic_role, unit)
            VALUES (:d, 'amount', '金额', 'numeric', 'measure', '元')"""), {'d': did})
        conn.execute(text("""
            INSERT INTO office.ds_object_map (object_type, source_dataset_id, source_field,
                                              source_value, canonical_key, owner_login)
            VALUES ('taiqu', :d, 'name', '测试台区', 'TQ-1', 'core01-test')"""), {'d': did})

        mid = int(conn.execute(text("""
            INSERT INTO office.metric_def (code, name, status, owner_login)
            VALUES ('T-CORE01-M1', '测试指标', 'active', 'core01-test') RETURNING id""")).scalar())
        vid = int(conn.execute(text("""
            INSERT INTO office.metric_version (metric_id, version_no, status, formula, unit)
            VALUES (:m, 1, 'published', 'sum(amount)', '元') RETURNING id"""), {'m': mid}).scalar())
        conn.execute(text('UPDATE office.metric_def SET current_version_id = :v WHERE id = :m'),
                     {'v': vid, 'm': mid})
        # 当前版本仍是 draft 的指标不能进快照
        m2 = int(conn.execute(text("""
            INSERT INTO office.metric_def (code, name, status, owner_login)
            VALUES ('T-CORE01-M2', '草稿版本指标', 'active', 'core01-test') RETURNING id""")).scalar())
        v2 = int(conn.execute(text("""
            INSERT INTO office.metric_version (metric_id, version_no, status, formula)
            VALUES (:m, 1, 'draft', 'sum(amount)') RETURNING id"""), {'m': m2}).scalar())
        conn.execute(text('UPDATE office.metric_def SET current_version_id = :v WHERE id = :m'),
                     {'v': v2, 'm': m2})

        rid = int(conn.execute(text("""
            INSERT INTO office.rule_def (code, name, kind, status, owner_login)
            VALUES ('T-CORE01-R1', '测试规则', 'prescreen', 'active', 'core01-test')
            RETURNING id""")).scalar())
        rvid = int(conn.execute(text("""
            INSERT INTO office.rule_version (rule_id, version_no, status, condition,
                                             severity, message_template)
            VALUES (:r, 1, 'published', CAST(:cond AS jsonb), 'warn', '测试命中')
            RETURNING id"""), {'r': rid, 'cond': json.dumps({'all': []})}).scalar())
        conn.execute(text('UPDATE office.rule_def SET current_version_id = :v WHERE id = :r'),
                     {'v': rvid, 'r': rid})

        conn.execute(text("""
            INSERT INTO office.intent_rule (code, name, intent_code, module, priority, enabled)
            VALUES ('T-CORE01-RT1', '测试路由', 'data.query', 'data', 10, 1)"""))
        conn.execute(text("""
            INSERT INTO office.intent_rule (code, name, intent_code, module, priority, enabled)
            VALUES ('T-CORE01-RT-OFF', '停用路由', 'data.query', 'data', 10, 0)"""))

        tid = int(conn.execute(text("""
            INSERT INTO office.tool_def (action_id, title, system, kind, risk, need_confirm,
                                         http, params_schema, status, enabled, function_code,
                                         audit_code)
            VALUES ('tcore01.read', '测试只读', 'suizhou', 'read', 'L0', false,
                    CAST(:http AS jsonb), '{}'::jsonb, 'active', 1,
                    'office.module.data_query', 'action.tcore01.read')
            RETURNING id"""), {'http': json.dumps({'method': 'GET', 'path': '/x'})}).scalar())
        conn.execute(text("""
            INSERT INTO office.tool_policy (tool_id, subject_type, subject_value, allow, updated_by)
            VALUES (:t, 'all', '', true, 'core01-test')"""), {'t': tid})
        conn.execute(text("""
            INSERT INTO office.tool_policy (tool_id, subject_type, subject_value, allow,
                                            enabled, effective_to, updated_by)
            VALUES (:t, 'role', 'user', true, 1, now() - interval '1 day', 'core01-test')"""),
                     {'t': tid})
        conn.execute(text("""
            INSERT INTO office.data_policy (subject_type, subject_value, dataset_id, scope_kind,
                                            enabled, updated_by)
            VALUES ('role', 'user', :d, 'all', 1, 'core01-test')"""), {'d': did})
        conn.execute(text("""
            INSERT INTO office.data_policy (subject_type, subject_value, dataset_id, scope_kind,
                                            enabled, updated_by)
            VALUES ('role', 'user', :d, 'all', 0, 'core01-test')"""), {'d': did})
        conn.execute(text("""
            INSERT INTO office.doc_policy (doc_id, subject_type, subject_value, effect, updated_by)
            VALUES (999, 'role', 'user', 'deny', 'core01-test')"""))
    return {'sid': sid, 'did': did, 'mid': mid, 'vid': vid, 'rid': rid, 'rvid': rvid,
            'tid': tid}


def _release_rows(domain: str | None = None):
    sql = ("SELECT id, batch_id, domain, version_no, snapshot, checksum, created_by, "
           "published_by, published_at FROM office.cfg_release")
    if domain:
        return _q(sql + ' WHERE domain = :d ORDER BY id', d=domain)
    return _q(sql + ' ORDER BY id')


def _audit_rows(action: str):
    return _q("SELECT id, action, resource_type, resource_id, resource_name, detail, result "
              "FROM base.audit_log WHERE action = :a ORDER BY id", a=action)


# ── 1. 发布：快照/checksum/active/审计 ──────────────────────────────────

def test_publish_snapshots_checksums_active_and_audit():
    ids = _seed_all()
    actor = FakeActor()
    detail = office_config.publish_domains_detail(DOMAINS, actor, 'unit test publish')
    batch_id = detail['batch_id']
    assert uuid.UUID(str(batch_id))
    assert detail['dry_run'] is False
    assert len(detail['releases']) == 6
    assert {r['domain'] for r in detail['releases']} == set(DOMAINS)
    assert all(r['version_no'] == 1 for r in detail['releases'])

    rows = _release_rows()
    assert len(rows) == 6
    assert {str(r.batch_id) for r in rows} == {batch_id}
    by_domain = {r.domain: r for r in rows}
    for r in rows:
        snap = r.snapshot
        assert _checksum(snap) == r.checksum
        assert r.checksum == next(x['checksum'] for x in detail['releases']
                                  if x['domain'] == r.domain)
        assert r.created_by == 'core01_admin' and r.published_by == 'core01_admin'

    # data_access：只收 active+enabled；config 里的敏感键被脱敏；孤儿草稿源不进
    da = by_domain['data_access'].snapshot
    assert [s['code'] for s in da['sources']] == ['T-CORE01-SRC']
    assert da['sources'][0]['credential_ref'] == 'REF_ONLY'
    blob = json.dumps(da, ensure_ascii=False)
    assert 'SECRET-XYZ' not in blob and 'T0KEN' not in blob
    assert [d['code'] for d in da['datasets']] == ['T-CORE01-DS']
    assert [f['source_name'] for f in da['fields']] == ['amount']
    assert [m['canonical_key'] for m in da['object_maps']] == ['TQ-1']

    # metrics/rules：只收 status=published 的当前版本
    met = by_domain['metrics'].snapshot
    assert [m['def']['code'] for m in met['metrics']] == ['T-CORE01-M1']
    assert met['metrics'][0]['version']['status'] == 'published'
    rules = by_domain['rules'].snapshot
    assert [r['def']['code'] for r in rules['rules']] == ['T-CORE01-R1']
    assert rules['rules'][0]['version']['severity'] == 'warn'

    # routes：只收 enabled=1
    routes = by_domain['routes'].snapshot
    assert [r['code'] for r in routes['intent_rules']] == ['T-CORE01-RT1']

    # tools：active+enabled + 当前生效策略（过期策略不进）
    tools = by_domain['tools'].snapshot
    assert [t['def']['action_id'] for t in tools['tools']] == ['tcore01.read']
    assert len(tools['tools'][0]['policies']) == 1
    assert tools['tools'][0]['policies'][0]['subject_value'] == ''

    # permissions：function_grant 全量 + 仅 enabled 的 data_policy + doc_policy
    perms = by_domain['permissions'].snapshot
    assert len(perms['function_grants']) >= 25
    assert 'office.admin.config' in {g['function_code'] for g in perms['function_grants']
                                     if g['role_code'] == 'admin'}
    assert len(perms['data_policies']) == 1 and perms['data_policies'][0]['enabled'] == 1
    assert len(perms['doc_policies']) == 1 and perms['doc_policies'][0]['effect'] == 'deny'

    # cfg_active 指向新 release（6 个域）
    active = _q('SELECT domain, release_id, updated_by FROM office.cfg_active ORDER BY domain')
    assert len(active) == 6
    assert {a.domain for a in active} == set(DOMAINS)
    for a in active:
        assert int(a.release_id) == int(by_domain[a.domain].id)
        assert a.updated_by == 'core01_admin'

    # 审计：一条 config.publish
    audit = _audit_rows('config.publish')
    assert len(audit) == 1
    assert audit[0].resource_type == 'office_cfg_release'
    assert audit[0].resource_name == batch_id
    assert set(audit[0].detail['domains']) == set(DOMAINS)
    assert len(audit[0].detail['releases']) == 6
    assert audit[0].result == 'success'

    # 读 active：第一次读库进缓存，第二次命中缓存
    rel = office_config.current_release('routes')
    assert rel['release_id'] == int(by_domain['routes'].id)
    assert rel['cached'] is False
    assert rel['snapshot']['intent_rules'][0]['code'] == 'T-CORE01-RT1'
    rel2 = office_config.current_release('routes')
    assert rel2['cached'] is True
    assert office_config.cache_state()['routes'] == int(by_domain['routes'].id)
    assert office_config.current('routes') == routes
    assert office_config.current('metrics')['metrics'][0]['def']['code'] == 'T-CORE01-M1'


def test_publish_domains_returns_batch_id_and_get_batch():
    _seed_all()
    actor = FakeActor()
    batch_id = office_config.publish_domains(['routes', 'permissions'], actor, 'via-simple')
    assert isinstance(batch_id, str) and uuid.UUID(batch_id)
    got = office_config.get_batch(batch_id)
    assert {r['domain'] for r in got} == {'routes', 'permissions'}
    assert all(r['version_no'] == 1 for r in got)
    active = office_config.active_map()
    assert active['routes']['batch_id'] == batch_id
    assert active['permissions']['batch_id'] == batch_id
    listed = office_config.list_releases(domain='routes', limit=10, offset=0)
    assert listed['total'] == 1 and listed['items'][0]['is_active'] is True
    assert 'snapshot' not in listed['items'][0]


# ── 2. 重复发布：内容相同 → checksum 相同、不改配置内容 ───────────────

def test_repeated_publish_same_content_checksum_equal_and_config_unchanged():
    _seed_all()
    actor = FakeActor()
    d1 = office_config.publish_domains_detail(['routes', 'permissions'], actor, 'publish-1')
    d2 = office_config.publish_domains_detail(['routes', 'permissions'], actor, 'publish-2')
    assert d1['batch_id'] != d2['batch_id']
    c1 = {r['domain']: r['checksum'] for r in d1['releases']}
    c2 = {r['domain']: r['checksum'] for r in d2['releases']}
    assert c1 == c2
    assert {r['domain']: r['version_no'] for r in d2['releases']} == {'routes': 2, 'permissions': 2}
    # 配置内容行没有因重复发布而增加/修改
    assert int(_q("SELECT count(*) FROM office.intent_rule WHERE code LIKE 'T-CORE01-%'")[0][0]) == 2
    assert int(_q('SELECT count(*) FROM office.function_grant')[0][0]) == 25
    # 快照逐字节一致（除发布时间外）
    s1 = _q("SELECT snapshot FROM office.cfg_release WHERE batch_id = CAST(:b AS uuid) AND domain = 'routes'",
            b=d1['batch_id'])[0][0]
    s2 = _q("SELECT snapshot FROM office.cfg_release WHERE batch_id = CAST(:b AS uuid) AND domain = 'routes'",
            b=d2['batch_id'])[0][0]
    assert _canonical(s1) == _canonical(s2)
    # 旧 release 保留、active 指向最新
    assert int(_q("SELECT count(*) FROM office.cfg_release WHERE domain = 'routes'")[0][0]) == 2
    act = _q("SELECT release_id FROM office.cfg_active WHERE domain = 'routes'")[0][0]
    assert int(act) == int(next(r['release_id'] for r in d2['releases'] if r['domain'] == 'routes'))
    assert len(_audit_rows('config.publish')) == 2


# ── 3. 缓存：发布后立即生效；每请求校验 active 版本 ─────────────────────

def test_cache_refresh_after_publish_and_per_request_version_check():
    _seed_all()
    actor = FakeActor()
    d1 = office_config.publish_domains_detail(['routes'], actor, 'v1')
    rid1 = int(d1['releases'][0]['release_id'])
    assert office_config.current_release('routes')['cached'] is False
    assert office_config.current_release('routes')['cached'] is True

    _exec("""INSERT INTO office.intent_rule (code, name, intent_code, module, priority, enabled)
             VALUES ('T-CORE01-RT2', '新增路由', 'data.query', 'data', 10, 1)""")
    # 没发布：缓存仍是旧快照，不偷读未发布内容
    codes = [r['code'] for r in office_config.current('routes')['intent_rules']]
    assert 'T-CORE01-RT2' not in codes

    # 发布第二次：不等重启/手工清缓存，读到的就是新快照
    d2 = office_config.publish_domains_detail(['routes'], actor, 'v2')
    rid2 = int(d2['releases'][0]['release_id'])
    rel = office_config.current_release('routes')
    assert rel['release_id'] == rid2 != rid1
    assert rel['cached'] is False
    assert 'T-CORE01-RT2' in [r['code'] for r in rel['snapshot']['intent_rules']]
    assert office_config.cache_state()['routes'] == rid2

    # 模拟另一个 worker 把 cfg_active 改回旧 release：本进程每请求校验版本，立即换成旧快照
    _exec("UPDATE office.cfg_active SET release_id = :r WHERE domain = 'routes'", r=rid1)
    rel_old = office_config.current_release('routes')
    assert rel_old['release_id'] == rid1
    assert 'T-CORE01-RT2' not in [r['code'] for r in rel_old['snapshot']['intent_rules']]
    assert office_config.cache_state()['routes'] == rid1


# ── 4. 回滚：指回旧快照、不删旧 release、各一条审计 ─────────────────────

def test_rollback_points_active_back_keeps_releases_and_audits_once():
    _seed_all()
    actor = FakeActor()
    d1 = office_config.publish_domains_detail(['routes'], actor, 'v1')
    rid1 = int(d1['releases'][0]['release_id'])
    _exec("""INSERT INTO office.intent_rule (code, name, intent_code, module, priority, enabled)
             VALUES ('T-CORE01-RT2', '新增路由', 'data.query', 'data', 10, 1)""")
    d2 = office_config.publish_domains_detail(['routes'], actor, 'v2')
    rid2 = int(d2['releases'][0]['release_id'])
    assert 'T-CORE01-RT2' in [r['code'] for r in office_config.current('routes')['intent_rules']]

    out = office_config.rollback_release(d1['batch_id'], actor, '回滚到 v1')
    assert out['batch_id'] == d1['batch_id']
    assert len(out['changed']) == 1
    ch = out['changed'][0]
    assert ch['domain'] == 'routes'
    assert ch['from_release_id'] == rid2 and ch['to_release_id'] == rid1
    assert ch['version_no'] == 1
    assert out['already_active'] == []
    assert office_config.current_release('routes')['release_id'] == rid1
    assert 'T-CORE01-RT2' not in [r['code'] for r in office_config.current('routes')['intent_rules']]
    # 旧 release 不删
    assert int(_q("SELECT count(*) FROM office.cfg_release WHERE domain = 'routes'")[0][0]) == 2
    # 审计各一条（发布 2 + 回滚 1）
    assert len(_audit_rows('config.publish')) == 2
    rb = _audit_rows('config.rollback')
    assert len(rb) == 1
    assert rb[0].resource_name == d1['batch_id']
    assert rb[0].detail['changed'][0]['to_release_id'] == rid1

    # 再回滚同一批次：已生效，无变更、不重复写审计
    again = office_config.rollback_release(d1['batch_id'], actor)
    assert again['changed'] == []
    assert again['already_active'][0]['release_id'] == rid1
    assert len(_audit_rows('config.rollback')) == 1

    # 回滚到 v2（正向恢复）
    fwd = office_config.rollback_release(d2['batch_id'], actor)
    assert fwd['changed'][0]['to_release_id'] == rid2
    assert 'T-CORE01-RT2' in [r['code'] for r in office_config.current('routes')['intent_rules']]
    assert len(_audit_rows('config.rollback')) == 2

    # 非法批次
    with pytest.raises(office_config.ConfigError) as e1:
        office_config.rollback_release('00000000-0000-0000-0000-000000000000', actor)
    assert e1.value.status == 404 and e1.value.code == 'RELEASE_NOT_FOUND'
    with pytest.raises(office_config.ConfigError) as e2:
        office_config.rollback_release('not-a-uuid', actor)
    assert e2.value.status == 400 and e2.value.code == 'BAD_BATCH_ID'


# ── 5. 空域也发布 + 参数校验 ────────────────────────────────────────────

def test_empty_domain_publishes_and_invalid_inputs_rejected():
    actor = FakeActor()
    out = office_config.publish_domains_detail(['metrics'], actor, 'empty')
    assert out['batch_id'] and out['releases'][0]['version_no'] == 1
    assert out['releases'][0]['checksum'] == _checksum({'metrics': []})
    assert office_config.current('metrics') == {'metrics': []}
    row = _q("SELECT snapshot FROM office.cfg_release WHERE domain = 'metrics'")[0][0]
    assert row == {'metrics': []}

    before = int(_q('SELECT count(*) FROM office.cfg_release')[0][0])
    with pytest.raises(office_config.ConfigError) as e:
        office_config.publish_domains_detail(['routes', 'bogus'], actor)
    assert e.value.status == 400 and e.value.code == 'BAD_DOMAINS'
    with pytest.raises(office_config.ConfigError) as e2:
        office_config.publish_domains_detail([], actor)
    assert e2.value.status == 400 and e2.value.code == 'BAD_DOMAINS'
    assert int(_q('SELECT count(*) FROM office.cfg_release')[0][0]) == before
    with pytest.raises(office_config.ConfigError):
        office_config.current_release('bogus')
    with pytest.raises(office_config.ConfigError):
        office_config.list_releases(domain='bogus')


# ── 6. 接口：管理员守卫 / 列表 / 发布 / 回滚 / dry-run / 错误码 ─────────

def test_api_releases_guard_publish_rollback_and_errors():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.deps import get_current_actor
    from app.office import admin_system_api

    _seed_all()
    app = FastAPI()
    app.include_router(admin_system_api.router, prefix='/api')
    holder = {'actor': FakeActor('core01_user', permissions=('search:query',),
                                 is_admin=False, user_id=9002)}
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    client = TestClient(app)

    # 普通用户：管理员守卫 403
    assert client.get('/api/office/admin/releases/active').status_code == 403
    assert client.post('/api/office/admin/releases',
                       json={'domains': ['routes']}).status_code == 403

    holder['actor'] = FakeActor()
    r = client.post('/api/office/admin/releases',
                    json={'domains': ['routes'], 'note': 'api publish'})
    assert r.status_code == 200, r.text
    d1 = r.json()
    assert uuid.UUID(d1['batch_id'])
    assert d1['releases'][0]['domain'] == 'routes'
    assert d1['releases'][0]['version_no'] == 1
    assert d1['active'][0]['domain'] == 'routes'

    a = client.get('/api/office/admin/releases/active')
    assert a.status_code == 200
    items = a.json()['items']
    assert [x['domain'] for x in items] == ['routes']
    assert items[0]['batch_id'] == d1['batch_id']

    lst = client.get('/api/office/admin/releases', params={'domain': 'routes'})
    assert lst.status_code == 200
    body = lst.json()
    assert body['total'] == 1 and len(body['items']) == 1
    assert body['items'][0]['is_active'] is True
    assert 'snapshot' not in body['items'][0]

    # 改配置后再发布 v2，然后回滚 v1
    _exec("""INSERT INTO office.intent_rule (code, name, intent_code, module, priority, enabled)
             VALUES ('T-CORE01-RT2', '新增路由', 'data.query', 'data', 10, 1)""")
    r2 = client.post('/api/office/admin/releases', json={'domains': ['routes']})
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    assert d2['releases'][0]['version_no'] == 2
    assert d2['releases'][0]['checksum'] != d1['releases'][0]['checksum']

    rb = client.post('/api/office/admin/releases/%s/rollback' % d1['batch_id'],
                     json={'note': 'api rollback'})
    assert rb.status_code == 200, rb.text
    rb_body = rb.json()
    assert rb_body['changed'][0]['domain'] == 'routes'
    assert rb_body['changed'][0]['to_release_id'] == d1['releases'][0]['release_id']
    assert client.get('/api/office/admin/releases/active').json()['items'][0]['batch_id'] == \
        d1['batch_id']

    # dry-run 不落库
    before = int(_q('SELECT count(*) FROM office.cfg_release')[0][0])
    dry = client.post('/api/office/admin/releases',
                      json={'domains': ['routes'], 'dry_run': True})
    assert dry.status_code == 200
    dj = dry.json()
    assert dj['dry_run'] is True and dj['batch_id'] is None
    assert dj['releases'][0]['version_no'] == 3
    assert int(_q('SELECT count(*) FROM office.cfg_release')[0][0]) == before

    # 错误码
    e1 = client.post('/api/office/admin/releases', json={'domains': ['bogus']})
    assert e1.status_code == 400 and e1.json()['detail']['code'] == 'BAD_DOMAINS'
    e2 = client.post('/api/office/admin/releases/not-a-uuid/rollback', json={})
    assert e2.status_code == 400 and e2.json()['detail']['code'] == 'BAD_BATCH_ID'
    e3 = client.post(
        '/api/office/admin/releases/00000000-0000-0000-0000-000000000000/rollback', json={})
    assert e3.status_code == 404 and e3.json()['detail']['code'] == 'RELEASE_NOT_FOUND'
    e4 = client.get('/api/office/admin/releases', params={'domain': 'bogus'})
    assert e4.status_code == 400 and e4.json()['detail']['code'] == 'BAD_DOMAINS'
