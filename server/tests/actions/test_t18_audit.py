# -*- coding: utf-8 -*-
"""T18 验收：动作审计列表、未对账列表、管理员告警（站内通知，不推群）。

覆盖：
1. 造 3 个不同动作的执行记录 → 审计列表 3 条，字段齐全（人/动作/参数摘要/结果摘要/耗时/幂等键/时间/状态）
2. 筛选与分页：按 login / action_id / status / from-to / limit-offset
3. 普通用户只看自己的；管理员能看全部；普通用户传别人 login → 403
4. 造 unknown 超时记录 → 未对账列表出现；对账成功后消失
5. 未对账超过 N 小时（默认 2，可配）→ 每个管理员一条站内通知，幂等、不推群
6. 未登录 → 401

跑法： cd server;
      $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_t18_test';
      py -X utf8 -m pytest tests/actions -q
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text


class Actor:
    type = 'user'

    def __init__(self, username: str = 't18_u1', is_admin: bool = False):
        self.username = username
        self.display_name = username
        self.permissions = {'search:query'}
        self.is_admin = is_admin
        self.user_id = 9918


def _seed_run(*, action_id='test.audit.a', actor_login='t18_u1', status='success',
              params=None, result=None, error='', elapsed_ms=100, key='',
              reconcile=None, reconciled_at=None, created_at=None, updated_at=None) -> int:
    from app.actions import audit_api, store
    from app.core.database import SessionLocalChat

    audit_api.ensure_schema()
    store.ensure_schema()
    now = datetime.now(timezone.utc)
    ca = created_at or now
    with SessionLocalChat.begin() as db:
        return int(db.execute(text(
            'INSERT INTO ad_chat.action_run '
            '(action_id, actor_login, idempotency_key, params, params_hash, status, http_status, '
            'result, error, elapsed_ms, reconcile, reconciled_at, created_at, updated_at) '
            'VALUES (:a, :l, :k, CAST(:p AS jsonb), :ph, :s, :h, CAST(:r AS jsonb), :e, :ms, '
            'CAST(:rc AS jsonb), :ra, :ca, :ua) RETURNING id'),
            {'a': action_id, 'l': actor_login, 'k': key,
             'p': json.dumps(params or {}, ensure_ascii=False), 'ph': 'hash',
             's': status, 'h': 200 if status == 'success' else None,
             'r': json.dumps(result, ensure_ascii=False) if result is not None else None,
             'e': error, 'ms': int(elapsed_ms),
             'rc': json.dumps(reconcile, ensure_ascii=False) if reconcile is not None else None,
             'ra': reconciled_at, 'ca': ca, 'ua': updated_at or ca}).scalar())


_ADMIN_IDS = {'t18_admin': 991800, 't18_admin_a': 991801, 't18_admin_b': 991802,
              't18_admin_c': 991803, 't18_admin_d': 991804}


def _seed_admin(login: str, role: str = 'admin', status: str = 'active') -> None:
    from app.core.database import SessionLocalChat

    with SessionLocalChat.begin() as db:
        db.execute(text(
            "INSERT INTO public.app_user (id, username, display_name, status, role, password_hash) "
            "VALUES (:i, :u, :n, :s, :r, '') ON CONFLICT (id) DO NOTHING"),
            {'i': _ADMIN_IDS.get(login, 991899), 'u': login, 'n': login,
             's': status, 'r': role})


@pytest.fixture(autouse=True)
def clean_audit(actions_env):
    from app.actions import audit_api
    from app.core.database import SessionLocalChat

    audit_api.ensure_schema()

    def _wipe():
        with SessionLocalChat.begin() as db:
            db.execute(text("DELETE FROM ad_chat.action_alert WHERE recipient_login LIKE 't18_%'"))
            db.execute(text("DELETE FROM public.app_user WHERE username LIKE 't18_%'"))

    _wipe()
    yield
    _wipe()


@pytest.fixture()
def audit_app(actions_env):
    from app.actions import audit_api

    a = FastAPI()
    a.include_router(audit_api.router, prefix='/api')
    return a


@pytest.fixture()
def audit_client(audit_app):
    return TestClient(audit_app)


@pytest.fixture()
def acting(audit_app):
    def set_actor(login: str = 't18_u1', is_admin: bool = False):
        from app.core.deps import get_current_actor

        actor = Actor(login, is_admin)
        audit_app.dependency_overrides[get_current_actor] = lambda: actor
        return actor

    return set_actor


def _alert_rows(run_id: int | None = None):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        if run_id is None:
            rows = db.execute(text(
                "SELECT id, run_id, recipient_login, title, content, dedupe_key, read_at "
                "FROM ad_chat.action_alert WHERE recipient_login LIKE 't18_%' ORDER BY id")).mappings().all()
        else:
            rows = db.execute(text(
                "SELECT id, run_id, recipient_login, title, content, dedupe_key, read_at "
                "FROM ad_chat.action_alert WHERE run_id = :r ORDER BY id"), {'r': run_id}).mappings().all()
    return [dict(r) for r in rows]


# ── 1. 审计列表 3 条、字段齐全 ─────────────────────────────────

def test_audit_list_three_runs_with_full_fields(audit_client, acting):
    rid1 = _seed_run(action_id='test.audit.preview', actor_login='t18_audit1', status='success',
                     params={'year': 2026, 'amount': 12345.67},
                     result={'id': 'B-2026-1', 'ok': True}, elapsed_ms=321, key='k1')
    rid2 = _seed_run(action_id='test.audit.submit', actor_login='t18_audit1', status='failed',
                     params={'year': 2026}, error='HTTP 500', elapsed_ms=88, key='k2')
    rid3 = _seed_run(action_id='test.audit.read', actor_login='t18_audit1', status='unknown',
                     params={'keyword': '预算', 'limit': 20}, elapsed_ms=5000, key='k3',
                     reconcile={'performed': True, 'ok': False, 'error': 'TimeoutError'})

    acting('t18_admin', is_admin=True)
    r = audit_client.get('/api/actions/audit', params={'login': 't18_audit1'})
    assert r.status_code == 200
    body = r.json()
    assert body['total'] == 3 and len(body['items']) == 3
    by_id = {x['id']: x for x in body['items']}
    a = by_id[rid1]
    for k in ('id', 'actor_login', 'action_id', 'status', 'params_summary', 'result_summary',
              'elapsed_ms', 'idempotency_key', 'created_at', 'http_status'):
        assert k in a, k
    assert a['actor_login'] == 't18_audit1' and a['action_id'] == 'test.audit.preview'
    assert a['status'] == 'success' and a['http_status'] == 200
    assert '2026' in a['params_summary'] and 'B-2026-1' in a['result_summary']
    assert a['elapsed_ms'] == 321 and a['idempotency_key'] == 'k1'
    assert a['created_at'].endswith('+08:00')
    assert 'HTTP 500' in by_id[rid2]['result_summary']
    assert 'TimeoutError' in by_id[rid3]['result_summary']
    # 时间倒序：后造的在前
    assert [x['id'] for x in body['items']] == [rid3, rid2, rid1]


# ── 2. 筛选与分页 ──────────────────────────────────────────────

def test_audit_filters_and_pagination(audit_client, acting):
    now = datetime.now(timezone.utc)
    r_old = _seed_run(action_id='test.audit.old', actor_login='t18_f1', status='success',
                      params={'n': 1}, result={'r': 1}, key='f1',
                      created_at=now - timedelta(hours=3), updated_at=now - timedelta(hours=3))
    r_mid = _seed_run(action_id='test.audit.mid', actor_login='t18_f1', status='failed',
                      params={'n': 2}, error='boom', key='f2',
                      created_at=now - timedelta(hours=2), updated_at=now - timedelta(hours=2))
    r_new = _seed_run(action_id='test.audit.mid', actor_login='t18_f1', status='success',
                      params={'n': 3}, result={'r': 3}, key='f3',
                      created_at=now - timedelta(hours=1), updated_at=now - timedelta(hours=1))

    acting('t18_f1')                                     # 普通用户：只能看自己
    r = audit_client.get('/api/actions/audit',
                         params={'action_id': 'test.audit.mid'})
    assert r.status_code == 200 and r.json()['total'] == 2
    assert {x['id'] for x in r.json()['items']} == {r_mid, r_new}

    r = audit_client.get('/api/actions/audit', params={'status': 'failed'})
    assert r.json()['total'] == 1 and r.json()['items'][0]['id'] == r_mid

    r = audit_client.get('/api/actions/audit', params={
        'from': (now - timedelta(hours=2, minutes=30)).isoformat(),
        'to': (now - timedelta(minutes=30)).isoformat()})
    ids = {x['id'] for x in r.json()['items']}
    assert r_old not in ids and r_mid in ids and r_new in ids

    r = audit_client.get('/api/actions/audit', params={'limit': 2, 'offset': 0})
    assert len(r.json()['items']) == 2 and r.json()['total'] == 3
    r2 = audit_client.get('/api/actions/audit', params={'limit': 2, 'offset': 2})
    assert len(r2.json()['items']) == 1

    # 非法参数
    assert audit_client.get('/api/actions/audit', params={'status': 'weird'}).status_code == 400
    assert audit_client.get('/api/actions/audit', params={'from': 'not-a-date'}).status_code == 400
    assert audit_client.get('/api/actions/audit', params={
        'from': now.isoformat(), 'to': (now - timedelta(hours=1)).isoformat()}).status_code == 400


# ── 3. 权限：用户只看自己，管理员看全部 ─────────────────────────

def test_audit_permissions(audit_client, acting):
    a1 = _seed_run(action_id='test.audit.a', actor_login='t18_u1', status='success',
                   params={'x': 1}, result={'ok': True}, key='a1')
    a2 = _seed_run(action_id='test.audit.b', actor_login='t18_u1', status='failed',
                   params={'x': 2}, error='x', key='a2')
    b1 = _seed_run(action_id='test.audit.c', actor_login='t18_u2', status='success',
                   params={'x': 3}, result={'ok': True}, key='b1')

    acting('t18_u1')
    r = audit_client.get('/api/actions/audit')
    body = r.json()
    assert r.status_code == 200
    assert {x['id'] for x in body['items']} >= {a1, a2}
    assert all(x['actor_login'] == 't18_u1' for x in body['items'])
    assert b1 not in {x['id'] for x in body['items']}

    acting('t18_u2')
    body2 = audit_client.get('/api/actions/audit').json()
    assert {x['id'] for x in body2['items']} >= {b1}
    assert all(x['actor_login'] == 't18_u2' for x in body2['items'])

    acting('t18_u1')
    r = audit_client.get('/api/actions/audit', params={'login': 't18_u2'})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'AUDIT_FORBIDDEN'

    acting('t18_admin', is_admin=True)
    all_body = audit_client.get('/api/actions/audit', params={'limit': 200}).json()
    ids = {x['id'] for x in all_body['items']}
    assert {a1, a2, b1} <= ids
    assert {'t18_u1', 't18_u2'} <= {x['actor_login'] for x in all_body['items']}


def test_audit_requires_auth(audit_app):
    assert TestClient(audit_app).get('/api/actions/audit').status_code == 401
    assert TestClient(audit_app).get('/api/actions/unreconciled').status_code == 401


def test_router_paths():
    from app.actions import audit_api

    paths = {(next(iter(r.methods)) if getattr(r, 'methods', None) else '', getattr(r, 'path', ''))
             for r in audit_api.router.routes}
    assert ('GET', '/actions/audit') in paths
    assert ('GET', '/actions/unreconciled') in paths
    assert ('GET', '/actions/alerts') in paths


# ── 4. 未对账列表：出现 → 对账成功后消失 ─────────────────────────

def test_unreconciled_appears_then_disappears_after_reconcile(audit_client, acting):
    from app.actions import store

    now = datetime.now(timezone.utc)
    unknown_id = _seed_run(action_id='test.audit.timeout', actor_login='t18_u1', status='unknown',
                           params={'id': 9}, elapsed_ms=5000, key='u1',
                           error='timeout', updated_at=now - timedelta(minutes=10))
    unknown_b_id = _seed_run(action_id='test.audit.timeout', actor_login='t18_u2',
                             status='unknown', params={'id': 10}, elapsed_ms=5000,
                             error='timeout', updated_at=now - timedelta(minutes=5))
    # 已对账成功（reconcile.ok=true）与正常成功的不应出现
    _seed_run(action_id='test.audit.done', actor_login='t18_u1', status='unknown',
              params={'id': 11}, reconcile={'ok': True, 'summary': '已查到单号'}, key='u3')
    _seed_run(action_id='test.audit.ok', actor_login='t18_u1', status='success',
              params={'id': 12}, result={'ok': True}, key='u4')

    acting('t18_admin', is_admin=True)
    r = audit_client.get('/api/actions/unreconciled')
    assert r.status_code == 200
    body = r.json()
    by_id = {x['id']: x for x in body['items']}
    assert unknown_id in by_id and unknown_b_id in by_id
    item = by_id[unknown_id]
    assert item['status'] == 'unknown' and item['error'] == 'timeout'
    assert item['elapsed_ms'] == 5000
    assert item['overdue_seconds'] >= 600 and item['overdue_hours'] >= 0.15
    assert body['threshold_hours'] == 2.0

    # 普通用户只看到自己的 unknown
    acting('t18_u1')
    mine = audit_client.get('/api/actions/unreconciled').json()
    assert {x['actor_login'] for x in mine['items']} == {'t18_u1'}
    assert unknown_id in {x['id'] for x in mine['items']}
    assert unknown_b_id not in {x['id'] for x in mine['items']}

    # 对账成功 → 从列表消失
    store.set_reconcile(unknown_id, {'ok': True, 'found': True, 'summary': '业务单已提交'})
    acting('t18_admin', is_admin=True)
    after = audit_client.get('/api/actions/unreconciled').json()
    assert unknown_id not in {x['id'] for x in after['items']}
    assert unknown_b_id in {x['id'] for x in after['items']}


# ── 5. 超过 N 小时的 unknown → 管理员站内通知（幂等、不推群）─────

def test_overdue_unknown_notifies_admins_once_without_group_message(audit_client, acting, monkeypatch):
    from app.core.database import SessionLocalChat

    _seed_admin('t18_admin_a')
    _seed_admin('t18_admin_b')
    monkeypatch.setenv('ACTION_UNRECONCILED_HOURS', '2')
    now = datetime.now(timezone.utc)
    old_id = _seed_run(action_id='test.audit.timeout', actor_login='t18_u1', status='unknown',
                       params={'id': 21}, elapsed_ms=5000, error='timeout',
                       updated_at=now - timedelta(hours=3))
    fresh_id = _seed_run(action_id='test.audit.timeout', actor_login='t18_u1', status='unknown',
                         params={'id': 22}, elapsed_ms=5000, error='timeout',
                         updated_at=now - timedelta(minutes=30))

    def _msg_count():
        with SessionLocalChat() as db:
            return db.execute(text('SELECT count(*) FROM ad_chat.chat_message')).scalar()

    before_msgs = _msg_count()
    acting('t18_admin_a', is_admin=True)
    r = audit_client.get('/api/actions/unreconciled')
    assert r.status_code == 200

    alerts = [a for a in _alert_rows() if a['run_id'] == old_id]
    assert {a['recipient_login'] for a in alerts} == {'t18_admin_a', 't18_admin_b'}
    assert all(a['dedupe_key'] == 'action.unreconciled:%d:%s' % (old_id, a['recipient_login'])
               for a in alerts)
    assert all('test.audit.timeout' in a['content'] and 't18_u1' in a['content'] for a in alerts)
    # 未超 N 小时的不发
    assert [a for a in _alert_rows() if a['run_id'] == fresh_id] == []

    # 再扫一次：不重复发（每个管理员仍 1 条）
    audit_client.get('/api/actions/unreconciled')
    alerts2 = [a for a in _alert_rows() if a['run_id'] == old_id]
    assert len(alerts2) == 2

    # 管理员在站内通知里能看到；普通账号看不到别人的
    me = audit_client.get('/api/actions/alerts').json()
    assert me['total'] == 1 and me['items'][0]['run_id'] == old_id
    assert me['items'][0]['read_at'] is None and '未对账' in me['items'][0]['title']
    acting('t18_u1')
    assert audit_client.get('/api/actions/alerts').json()['total'] == 0

    # 不推群消息
    assert _msg_count() == before_msgs


def test_alert_threshold_is_configurable(audit_client, acting, monkeypatch):
    _seed_admin('t18_admin_c')
    monkeypatch.setenv('ACTION_UNRECONCILED_HOURS', '5')
    now = datetime.now(timezone.utc)
    three_h = _seed_run(action_id='test.audit.timeout', actor_login='t18_u1', status='unknown',
                        params={'id': 31}, error='timeout',
                        updated_at=now - timedelta(hours=3))
    six_h = _seed_run(action_id='test.audit.timeout', actor_login='t18_u1', status='unknown',
                      params={'id': 32}, error='timeout',
                      updated_at=now - timedelta(hours=6))
    acting('t18_admin_c', is_admin=True)
    r = audit_client.get('/api/actions/unreconciled')
    assert r.status_code == 200 and r.json()['threshold_hours'] == 5.0
    ids = {a['run_id'] for a in _alert_rows()}
    assert six_h in ids and three_h not in ids


def test_jobs_tick_scans_unreconciled_without_opening_view(actions_env, monkeypatch):
    """W153 P1-3：jobs.tick 每轮主动扫描未对账 unknown，管理员不打开页面也收到通知；幂等。"""
    from app.chat import jobs

    _seed_admin('t18_admin_tick')
    monkeypatch.setenv('ACTION_UNRECONCILED_HOURS', '2')
    now = datetime.now(timezone.utc)
    rid = _seed_run(action_id='test.audit.tick', actor_login='t18_tick_u', status='unknown',
                    params={'id': 41}, error='timeout',
                    updated_at=now - timedelta(hours=3))
    late = _seed_run(action_id='test.audit.tick', actor_login='t18_tick_u', status='unknown',
                     params={'id': 42}, error='timeout',
                     updated_at=now - timedelta(minutes=5))

    jobs.tick()                                      # 不调 GET /unreconciled
    alerts = [a for a in _alert_rows() if a['run_id'] == rid]
    assert 't18_admin_tick' in {a['recipient_login'] for a in alerts}
    assert all('test.audit.tick' in a['content'] for a in alerts)
    assert [a for a in _alert_rows() if a['run_id'] == late] == []

    before = len([a for a in _alert_rows() if a['run_id'] == rid])
    jobs.tick()                                      # 再扫一轮：不重复发
    after = len([a for a in _alert_rows() if a['run_id'] == rid])
    assert after == before
