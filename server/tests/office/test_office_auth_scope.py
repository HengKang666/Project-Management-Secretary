# -*- coding: utf-8 -*-
"""AUTH-01 验收：写操作的数据范围 + 本人随州登录态（工单状态变更闭环）。

独占测试库（TEST_DATABASE_URL 指向 *_test）；不连 11999、不写业务库；随州接口用 FakeBiz 桩。
覆盖：admin 允许；sz010 越权（888091 属所 20，他人 25）拒；sz010 范围内（3001 属所 25）允许；
xgsyjb003 无该数据集策略拒；无策略拒；确认前策略被撤/组织变化时执行前再判拒；
缺本人随州 token 明确报错且不调业务；功能码缺失仍拒；事项（case）在确认单前拒。
"""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.database import chat_engine

DS_CODE = 'suizhou__t_power_work_order'


class Actor:
    type = 'user'

    def __init__(self, username, *, user_id=9601, role_codes=('user',),
                 permissions=('search:query',), is_admin=False):
        self.username = username
        self.display_name = username
        self.user_id = user_id
        self.role_codes = list(role_codes)
        self.permissions = set(permissions)
        self.is_admin = bool(is_admin)


ADMIN = Actor('auth01_admin', user_id=9601, role_codes=['admin'], is_admin=True)
SZ = Actor('auth01_sz010', user_id=9602)
XG = Actor('auth01_xgsyjb003', user_id=9603)
NOPOL = Actor('auth01_nopolicy', user_id=9604)
NOTOK = Actor('auth01_notoken', user_id=9605)
NOFUNC = Actor('auth01_nofunc', user_id=9606, role_codes=['auth01_nofunc_role'])
UNIT = Actor('auth01_unit', user_id=9607)
ALL_ACTORS = [ADMIN, SZ, XG, NOPOL, NOTOK, NOFUNC, UNIT]

IDENT = {
    'auth01_admin': {'dept_id': 1, 'dept_chain': [1], 'dept_subtree': [1],
                     'station_ids': [], 'subtree_station_ids': [], 'unit_ids': [],
                     'roles': []},
    'auth01_sz010': {'dept_id': 39, 'dept_chain': [39, 1], 'dept_subtree': [39],
                     'station_ids': [25], 'subtree_station_ids': [25], 'unit_ids': [],
                     'roles': ['sz']},
    'auth01_xgsyjb003': {'dept_id': 13, 'dept_chain': [13, 1], 'dept_subtree': [13],
                         'station_ids': [], 'subtree_station_ids': [], 'unit_ids': [1],
                         'roles': ['cto']},
    'auth01_nopolicy': {'dept_id': 56, 'dept_chain': [56, 1], 'dept_subtree': [56],
                        'station_ids': [56], 'subtree_station_ids': [56], 'unit_ids': [],
                        'roles': ['codea']},
    'auth01_notoken': {'dept_id': 1, 'dept_chain': [1], 'dept_subtree': [1],
                       'station_ids': [], 'subtree_station_ids': [], 'unit_ids': [],
                       'roles': []},
    'auth01_nofunc': {'dept_id': 1, 'dept_chain': [1], 'dept_subtree': [1],
                      'station_ids': [], 'subtree_station_ids': [], 'unit_ids': [],
                      'roles': []},
    'auth01_unit': {'dept_id': 13, 'dept_chain': [13, 1], 'dept_subtree': [13],
                    'station_ids': [], 'subtree_station_ids': [], 'unit_ids': [1],
                    'roles': ['cto']},
}


def fake_who(login):
    d = IDENT.get(str(login or ''))
    if not d:
        return {'login': login}
    return {'login': login, 'name': login, 'employee_id': 0, 'level': 0, **d}


def _ok(data):
    return 200, json.dumps({'code': 0, 'ok': True, 'msg': '操作成功', 'data': data},
                           ensure_ascii=False)


class FakeBiz:
    def __init__(self):
        self.orders = {
            888091: {'id': 888091, 'workName': '模拟工单-新城所', 'workStatus': 3,
                     'powerCompanyId': 20, 'powerCompanyName': '新城供电所',
                     'workCode': 'SIM-888091'},
            3001: {'id': 3001, 'workName': '关庙所范围工单', 'workStatus': 3,
                   'powerCompanyId': 25, 'powerCompanyName': '关庙供电所',
                   'workCode': 'SIM-3001'},
        }
        self.calls = []
        self.writes = []

    def __call__(self, method, url, *, params=None, token='', timeout=10.0):
        from urllib.parse import parse_qs, urlparse

        parsed = urlparse(url)
        path = parsed.path
        q = dict(params or {})
        if not q and parsed.query:
            q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self.calls.append((method, path, q))
        if path.endswith('/power/workOrder/get'):
            o = self.orders.get(int(q.get('id') or 0))
            if not o:
                return 200, json.dumps({'code': 30002, 'ok': False, 'msg': '工单不存在'},
                                       ensure_ascii=False)
            return _ok(dict(o))
        if path.endswith('/power/workOrder/updateStatus'):
            wid = int(q.get('id') or 0)
            target = int(q.get('workStatus') or 0)
            self.writes.append((wid, target))
            if wid not in self.orders:
                return 200, json.dumps({'code': 10001, 'ok': False, 'msg': '工单不存在'},
                                       ensure_ascii=False)
            self.orders[wid]['workStatus'] = target
            return _ok(None)
        raise AssertionError('unexpected call: %s %s' % (method, url))


def _q(sql, **params):
    with chat_engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings().all()]


def _ensure_dataset():
    """确保数据集存在；返回 (ds_id, created_dataset)。"""
    with chat_engine.begin() as conn:
        src = conn.execute(text(
            "SELECT id FROM office.ds_source WHERE code = 'auth01_src'")).scalar()
        src_created = False
        if src is None:
            src = conn.execute(text(
                "INSERT INTO office.ds_source (code, name, kind, status) "
                "VALUES ('auth01_src', 'AUTH01 测试源', 'api', 'active') RETURNING id"
            )).scalar()
            src_created = True
        ds = conn.execute(text(
            'SELECT id FROM office.ds_dataset WHERE code = :c'), {'c': DS_CODE}).scalar()
        created = False
        if ds is None:
            ds = conn.execute(text(
                "INSERT INTO office.ds_dataset (source_id, code, name, kind, "
                "default_scope, status, enabled) VALUES (:s, :c, '工单', 'db_table', "
                "CAST(:sc AS jsonb), 'active', 1) RETURNING id"),
                {'s': int(src), 'c': DS_CODE,
                 'sc': json.dumps({'org_field': 'power_company_id',
                                   'unit_field': 'county_company_id'})}).scalar()
            created = True
    return int(ds), {'dataset_created': created, 'source_created': src_created}


def _clean(mark: dict | None = None):
    with chat_engine.begin() as conn:
        ids = [int(r['id']) for r in conn.execute(text(
            "SELECT id FROM ad_chat.action_run WHERE actor_login LIKE 'auth01_%'"
        )).mappings().all()]
        if ids:
            conn.execute(text(
                'DELETE FROM office.action_gate WHERE action_run_id = ANY(:i)'), {'i': ids})
        conn.execute(text(
            "DELETE FROM audit_log WHERE actor_name LIKE 'auth01_%'"))
        conn.execute(text(
            "DELETE FROM office.action_token WHERE actor_login LIKE 'auth01_%'"))
        conn.execute(text(
            "DELETE FROM ad_chat.chat_action_draft WHERE actor_login LIKE 'auth01_%'"))
        conn.execute(text(
            "DELETE FROM ad_chat.action_run WHERE actor_login LIKE 'auth01_%'"))
        conn.execute(text(
            "DELETE FROM ad_chat.suizhou_token WHERE login LIKE 'auth01_%'"))
        run_ids = [str(r['id']) for r in conn.execute(text(
            'SELECT id FROM qa.agent_run WHERE user_id BETWEEN 9601 AND 9699'
        )).mappings().all()]
        if run_ids:
            conn.execute(text('DELETE FROM office.run_citation WHERE run_id = '
                              'ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
            conn.execute(text('DELETE FROM office.module_run WHERE run_id = '
                              'ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
            conn.execute(text('DELETE FROM qa.agent_span WHERE run_id = '
                              'ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
            conn.execute(text('DELETE FROM qa.agent_run WHERE id = '
                              'ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
        conn.execute(text(
            "DELETE FROM office.case_run WHERE actor_login LIKE 'auth01_%'"))
        conn.execute(text(
            "DELETE FROM office.data_policy WHERE subject_value LIKE 'auth01_%'"))
        conn.execute(text(
            "DELETE FROM office.function_grant WHERE role_code = 'auth01_nofunc_role'"))
        convs = [int(r['id']) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_conversation WHERE creator_login LIKE 'auth01_%'"
        )).mappings().all()]
        if convs:
            conn.execute(text(
                'DELETE FROM ad_chat.chat_message WHERE conversation_id = ANY(:c)'),
                {'c': convs})
            conn.execute(text(
                'DELETE FROM ad_chat.chat_member WHERE conversation_id = ANY(:c)'),
                {'c': convs})
            conn.execute(text(
                'DELETE FROM ad_chat.chat_conversation WHERE id = ANY(:c)'), {'c': convs})
    if mark and mark.get('dataset_created'):
        with chat_engine.begin() as conn:
            ds_id = conn.execute(text(
                'SELECT id FROM office.ds_dataset WHERE code = :c'), {'c': DS_CODE}).scalar()
            if ds_id is not None:
                left = int(conn.execute(text(
                    'SELECT count(*) FROM office.data_policy WHERE dataset_id = :d'),
                    {'d': int(ds_id)}).scalar() or 0)
                rel = int(conn.execute(text(
                    'SELECT count(*) FROM office.ds_dataset_rel WHERE '
                    'left_dataset_id = :d OR right_dataset_id = :d'),
                    {'d': int(ds_id)}).scalar() or 0)
                if left == 0 and rel == 0:
                    conn.execute(text(
                        'DELETE FROM office.ds_dataset WHERE id = :d'),
                        {'d': int(ds_id)})
                    conn.execute(text(
                        "DELETE FROM office.ds_source WHERE code = 'auth01_src' "
                        'AND NOT EXISTS (SELECT 1 FROM office.ds_dataset d '
                        'WHERE d.source_id = office.ds_source.id)'))


def _seed_policies(ds_id: int):
    with chat_engine.begin() as conn:
        conn.execute(text(
            "DELETE FROM office.data_policy WHERE subject_value LIKE 'auth01_%'"))
        for who, kind in (('auth01_admin', 'all'), ('auth01_sz010', 'org'),
                          ('auth01_notoken', 'all'), ('auth01_nofunc', 'all'),
                          ('auth01_unit', 'unit')):
            conn.execute(text(
                "INSERT INTO office.data_policy (subject_type, subject_value, dataset_id, "
                "scope_kind, enabled, updated_by) VALUES ('user', :u, :d, :k, 1, 'auth01')"),
                {'u': who, 'd': int(ds_id), 'k': kind})
        conn.execute(text(
            "INSERT INTO office.function_grant (role_code, function_code, allowed, "
            "updated_by) VALUES ('auth01_nofunc_role', 'office.module.action', false, "
            "'auth01') ON CONFLICT (role_code, function_code) DO UPDATE SET allowed = false"))


@pytest.fixture()
def auth_env(monkeypatch):
    from app.actions import executor
    from app.chat import suizhou_token
    from app.chat.init import ensure as chat_ensure
    from app.core.config import settings
    from app.office import init as office_init
    from app.office import tools as office_tools

    chat_ensure()
    office_init.ensure()
    office_tools.restore_code_builtins()
    _clean()
    ds_id, mark = _ensure_dataset()
    _seed_policies(ds_id)
    monkeypatch.setattr('app.services.identity.who', fake_who)
    monkeypatch.setattr(settings, 'suizhou_base_url', 'http://suizhou.test')
    biz = FakeBiz()
    monkeypatch.setattr(executor, '_http', biz)
    for a in ALL_ACTORS:
        if a is not NOTOK:
            suizhou_token.save(a.username, 'auth01-token-' + a.username)
    holder = {'actor': ADMIN}
    yield {'ds_id': ds_id, 'mark': mark, 'biz': biz, 'holder': holder}
    for a in ALL_ACTORS:
        suizhou_token.invalidate(a.username)
    _clean(mark)
    office_tools.restore_code_builtins()


def _app(holder):
    from app.actions import api as actions_api
    from app.core.deps import get_current_actor
    from app.office import api as office_api

    app = FastAPI()
    app.include_router(actions_api.router, prefix='/api')
    app.include_router(office_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)


def _draft(client, wid):
    return client.post('/api/actions/drafts', json={
        'action_id': 'workorder.update', 'params': {'id': wid, 'workStatus': 6}})


def _confirm(client, draft_id):
    return client.post('/api/actions/drafts/%d/confirm' % draft_id,
                       json={'second_ack': True})


def _writes(biz):
    return [c for c in biz.calls if c[1].endswith('/workOrder/updateStatus')]


# ── 1. admin scope=all 允许；第 1 关带 data_scope；写进 mock 业务接口 ──────

def test_admin_all_scope_allowed(auth_env):
    holder, biz = auth_env['holder'], auth_env['biz']
    holder['actor'] = ADMIN
    c = _app(holder)
    r = _draft(c, 888091)
    assert r.status_code == 201, r.text
    did = r.json()['draft_id']
    r = _confirm(c, did)
    assert r.status_code == 200, r.text
    assert biz.writes == [(888091, 6)]
    gates = _q("SELECT g.gate_no, g.status, g.detail FROM office.action_gate g "
               "JOIN ad_chat.action_run a ON a.id = g.action_run_id "
               "WHERE a.draft_id = :d AND g.gate_no = 1", d=did)
    assert gates and gates[0]['status'] == 'passed'
    ds = gates[0]['detail'].get('data_scope') or {}
    assert ds.get('checked') is True and ds.get('allowed') is True
    assert ds.get('scope_kind') == 'all'


# ── 2. sz010 → 888091（所 20 不在范围 25）被拒，无写调用 ─────────────────

def test_sz010_out_of_scope_denied(auth_env):
    holder, biz = auth_env['holder'], auth_env['biz']
    holder['actor'] = SZ
    c = _app(holder)
    r = _draft(c, 888091)
    assert r.status_code == 403, r.text
    d = r.json()['detail']
    assert d['code'] == 'ACTION_FORBIDDEN'
    assert '超出你的数据范围' in d['message'] and '未提交任何修改' in d['message']
    assert d['data_scope']['allowed'] is False
    assert d['data_scope']['reason'] == 'ORG_OUT_OF_SCOPE'
    assert biz.writes == []
    assert _writes(biz) == []
    assert not _q("SELECT 1 FROM ad_chat.action_run WHERE actor_login = :l "
                  "AND action_id = 'workorder.update'", l=SZ.username)


# ── 3. sz010 → 3001（所 25 在范围）允许 ──────────────────────────────────

def test_sz010_in_scope_allowed(auth_env):
    holder, biz = auth_env['holder'], auth_env['biz']
    holder['actor'] = SZ
    c = _app(holder)
    r = _draft(c, 3001)
    assert r.status_code == 201, r.text
    did = r.json()['draft_id']
    r = _confirm(c, did)
    assert r.status_code == 200, r.text
    assert biz.writes == [(3001, 6)]
    gates = _q("SELECT g.detail FROM office.action_gate g "
               "JOIN ad_chat.action_run a ON a.id = g.action_run_id "
               "WHERE a.draft_id = :d AND g.gate_no = 1", d=did)
    ds = gates[0]['detail'].get('data_scope') or {}
    assert ds.get('allowed') is True and ds.get('scope_kind') == 'org'
    assert ds.get('org_ids') == [25] and ds.get('target_org_ids') == [25]


# ── 3b. unit 范围：目标县必须在范围内（供电所→县映射；本用例用桩）───────

def test_unit_scope_matches_target_unit(auth_env, monkeypatch):
    from app.actions import write_scope

    holder, biz = auth_env['holder'], auth_env['biz']
    holder['actor'] = UNIT
    c = _app(holder)
    monkeypatch.setattr(write_scope, '_units_for_station',
                        lambda sid: [1] if int(sid) == 25 else [2])
    # 3001 属所 25 → 县 1，在 unit_ids=[1] 范围内 → 允许
    r = _draft(c, 3001)
    assert r.status_code == 201, r.text
    did = r.json()['draft_id']
    r = _confirm(c, did)
    assert r.status_code == 200, r.text
    assert biz.writes == [(3001, 6)]
    # 888091 属所 20 → 县 2，超出 → 拒
    r = _draft(c, 888091)
    assert r.status_code == 403, r.text
    d = r.json()['detail']
    assert d['code'] == 'ACTION_FORBIDDEN'
    assert d['data_scope']['reason'] == 'UNIT_OUT_OF_SCOPE'
    assert d['data_scope']['scope_kind'] == 'unit'
    assert '超出你的数据范围' in d['message']
    assert biz.writes == [(3001, 6)]


# ── 4. 确认执行前再判：草稿后策略被撤销 → 403，不写，草稿 failed ──────────

def test_scope_rechecked_at_confirm_after_policy_revoked(auth_env):
    holder, biz = auth_env['holder'], auth_env['biz']
    holder['actor'] = SZ
    c = _app(holder)
    r = _draft(c, 3001)
    assert r.status_code == 201, r.text
    did = r.json()['draft_id']
    with chat_engine.begin() as conn:
        conn.execute(text(
            "DELETE FROM office.data_policy WHERE subject_value = 'auth01_sz010'"))
    r = _confirm(c, did)
    assert r.status_code == 403, r.text
    d = r.json()['detail']
    assert d['code'] == 'ACTION_FORBIDDEN'
    assert '超出你的数据范围' in d['message']
    assert biz.writes == []
    row = _q('SELECT status, error FROM ad_chat.chat_action_draft WHERE id = :d',
             d=did)[0]
    assert row['status'] == 'failed'
    ar = _q("SELECT id, status, error FROM ad_chat.action_run WHERE draft_id = :d "
            "AND action_id = 'workorder.update'", d=did)
    assert ar and ar[0]['status'] == 'failed' and ar[0]['error'] == 'DATA_SCOPE_DENIED'
    g = _q('SELECT gate_no, status, detail FROM office.action_gate '
           'WHERE action_run_id = :r AND gate_no = 1', r=ar[0]['id'])
    assert g and g[0]['status'] == 'failed'
    assert (g[0]['detail'].get('data_scope') or {}).get('reason') == 'NO_POLICY'


# ── 5. xgsyjb003（该数据集无策略）拒；无策略账号拒 ───────────────────────

def test_no_policy_actors_denied(auth_env):
    holder, biz = auth_env['holder'], auth_env['biz']
    for actor in (XG, NOPOL):
        holder['actor'] = actor
        c = _app(holder)
        r = _draft(c, 888091)
        assert r.status_code == 403, (actor.username, r.text)
        d = r.json()['detail']
        assert d['code'] == 'ACTION_FORBIDDEN'
        assert '超出你的数据范围' in d['message']
        assert d['data_scope']['reason'] == 'NO_POLICY'
    assert biz.writes == []
    assert not _q("SELECT 1 FROM ad_chat.action_run WHERE actor_login = ANY(:ls) "
                  "AND action_id = 'workorder.update'",
                  ls=[XG.username, NOPOL.username])


# ── 6. 缺本人随州 token → 明确报错，不调 11999（连 get 都不调）───────────

def test_missing_own_suizhou_token_rejected_without_call(auth_env):
    holder, biz = auth_env['holder'], auth_env['biz']
    holder['actor'] = NOTOK
    c = _app(holder)
    r = _draft(c, 888091)
    assert r.status_code == 401, r.text
    d = r.json()['detail']
    assert d['code'] == 'SUIZHOU_LOGIN_REQUIRED'
    assert '重新登录并授权随州' in d['message']
    assert biz.calls == [] and biz.writes == []


# ── 7. 功能码缺失仍拒（先于数据范围）────────────────────────────────────

def test_missing_function_still_denied(auth_env):
    holder, biz = auth_env['holder'], auth_env['biz']
    holder['actor'] = NOFUNC
    c = _app(holder)
    r = _draft(c, 888091)
    assert r.status_code == 403, r.text
    d = r.json()['detail']
    assert d['code'] == 'ACTION_FORBIDDEN'
    assert '功能权限' in d['message']
    assert biz.calls == [] and biz.writes == []


# ── 8. 事项：自然句进 case；确认单前按数据范围拒（不出草稿、不写）─────────

def test_case_scope_denied_before_confirm_sheet(auth_env):
    holder, biz = auth_env['holder'], auth_env['biz']
    holder['actor'] = SZ
    c = _app(holder)

    def sse(text, conv=None):
        body = {'text': text}
        if conv:
            body['conversation_id'] = conv
        with c.stream('POST', '/api/office/secretary/turns', json=body) as r:
            assert r.status_code == 200, r.read()
            raw = ''.join(r.iter_text())
        out = []
        for block in raw.split('\n\n'):
            for line in block.splitlines():
                if line.startswith('data: '):
                    out.append(json.loads(line[6:]))
        return out

    ev = sse('把工单 888091 改成已处理')
    route = next(e for e in ev if e.get('type') == 'route')
    assert route['module'] == 'case', route
    case = next(e for e in ev if e.get('type') == 'case')['case']
    assert case['status'] == 'collecting' and '原因' in case['ask']
    conv = next(e for e in ev if e.get('type') == 'finish')['conversation_id']
    ev = sse('现场已处理', conv)
    case = next(e for e in ev if e.get('type') == 'case')['case']
    assert case['status'] == 'failed'
    assert '超出你的数据范围' in (case.get('summary') or '')
    assert any(e.get('type') == 'error' and e.get('code') == 'DATA_SCOPE_DENIED'
               for e in ev)
    run = _q('SELECT status, error, draft_id FROM office.case_run WHERE id = :i',
             i=case['case_run_id'])[0]
    assert run['status'] == 'failed' and run['draft_id'] is None
    assert '超出你的数据范围' in (run['error'] or '')
    assert not _q("SELECT 1 FROM ad_chat.chat_action_draft WHERE actor_login = :l",
                  l=SZ.username)
    assert biz.writes == []
