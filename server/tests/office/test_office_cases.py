# -*- coding: utf-8 -*-
"""CASE-01 验收：事项引擎（槽位追问/续接、身份权限、知识引用、读现状、规则校验、
确认单、确认执行/回执、取消、多事项歧义、配置 API、SSE/落库）。

用独立测试库（TEST_DATABASE_URL=...*_test）；随州业务接口在本文件里用 FakeBiz 桩，
不连 11999、不写真实业务数据。
"""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import init as office_init
from app.office import intent as office_intent
from app.office import tools as office_tools

CID = 'case01_user'
CADMIN = 'case01_admin'
CODES = (CID, CADMIN)


class Actor:
    type = 'user'

    def __init__(self, username, *, user_id=9501, role='user', is_admin=False,
                 permissions=('search:query',), role_codes=None):
        self.username = username
        self.display_name = username
        self.user_id = user_id
        self.role_codes = list(role_codes if role_codes is not None else [role])
        self.is_admin = bool(is_admin or role == 'admin')
        self.permissions = set(permissions)
        self.role = role


USER = Actor(CID, user_id=9501)
ADMIN = Actor(CADMIN, user_id=9502, role='admin',
              permissions=('search:query', 'system:config'))


def _ok(data):
    return 200, json.dumps({'code': 0, 'ok': True, 'msg': '操作成功', 'data': data},
                           ensure_ascii=False)


class FakeBiz:
    """随州工单 get/updateStatus 桩。"""

    def __init__(self):
        self.orders = {
            101: {'id': 101, 'workName': '观音堂十组台区_对地距离不足', 'workStatus': 3},
            102: {'id': 102, 'workName': '三河村1台区_低电压治理', 'workStatus': 7},
            103: {'id': 103, 'workName': '两水供电所_线路消缺', 'workStatus': 6},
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
            order = self.orders.get(int(q.get('id') or 0))
            if not order:
                return 200, json.dumps({'code': 30002, 'ok': False, 'msg': '工单不存在'},
                                       ensure_ascii=False)
            return _ok(dict(order))
        if path.endswith('/power/workOrder/updateStatus'):
            wid = int(q.get('id') or 0)
            target = int(q.get('workStatus') or 0)
            self.writes.append((wid, target))
            order = self.orders.get(wid)
            if not order:
                return 200, json.dumps({'code': 10001, 'ok': False, 'msg': '工单不存在'},
                                       ensure_ascii=False)
            order['workStatus'] = target
            return _ok(None)
        raise AssertionError('unexpected call: %s %s' % (method, url))


def _q(sql, **params):
    with chat_engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings().all()]


def _clean():
    with chat_engine.begin() as conn:
        run_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM office.case_run WHERE actor_login LIKE 'case01_%'")).all()]
        conv_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_conversation WHERE creator_login LIKE 'case01_%'"
        )).all()]
        draft_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_action_draft WHERE actor_login LIKE 'case01_%'"
        )).all()]
        if run_ids:
            conn.execute(text('DELETE FROM office.case_run WHERE id = ANY(:i)'),
                         {'i': run_ids})
        if draft_ids:
            conn.execute(text(
                'DELETE FROM office.action_gate WHERE action_run_id IN (SELECT id FROM '
                'ad_chat.action_run WHERE draft_id = ANY(:d))'), {'d': draft_ids})
        conn.execute(text(
            "DELETE FROM office.action_token WHERE actor_login LIKE 'case01_%'"))
        conn.execute(text(
            "DELETE FROM ad_chat.chat_action_draft WHERE actor_login LIKE 'case01_%'"))
        conn.execute(text(
            "DELETE FROM ad_chat.action_run WHERE actor_login LIKE 'case01_%'"))
        conn.execute(text("DELETE FROM ad_chat.suizhou_token WHERE login LIKE 'case01_%'"))
        conn.execute(text("DELETE FROM audit_log WHERE actor_name LIKE 'case01_%'"))
        run_ids_all = [str(r[0]) for r in conn.execute(text(
            'SELECT id FROM qa.agent_run WHERE user_id BETWEEN 9501 AND 9599')).all()]
        if run_ids_all:
            conn.execute(text('DELETE FROM office.run_citation WHERE run_id = '
                              'ANY(CAST(:r AS uuid[]))'), {'r': run_ids_all})
            conn.execute(text('DELETE FROM office.module_run WHERE run_id = '
                              'ANY(CAST(:r AS uuid[]))'), {'r': run_ids_all})
            conn.execute(text('DELETE FROM qa.agent_span WHERE run_id = '
                              'ANY(CAST(:r AS uuid[]))'), {'r': run_ids_all})
            conn.execute(text('DELETE FROM qa.agent_run WHERE id = '
                              'ANY(CAST(:r AS uuid[]))'), {'r': run_ids_all})
        conn.execute(text(
            "DELETE FROM office.metric_version WHERE metric_id IN "
            "(SELECT id FROM office.metric_def WHERE code LIKE 'case01_%')"))
        if conv_ids:
            conn.execute(text(
                'DELETE FROM ad_chat.chat_message WHERE conversation_id = ANY(:c)'),
                {'c': conv_ids})
            conn.execute(text(
                'DELETE FROM ad_chat.chat_member WHERE conversation_id = ANY(:c)'),
                {'c': conv_ids})
            conn.execute(text(
                'DELETE FROM ad_chat.chat_conversation WHERE id = ANY(:c)'),
                {'c': conv_ids})
        conn.execute(text(
            "DELETE FROM qa.agent_session WHERE user_id BETWEEN 9501 AND 9599"))
        conn.execute(text(
            "DELETE FROM office.case_def WHERE code LIKE 'case01.%'"))
        conn.execute(text(
            "DELETE FROM office.function_grant WHERE role_code LIKE 'case01_%'"))
        if conn.execute(text("SELECT to_regclass('office.notification')")).scalar():
            conn.execute(text(
                "DELETE FROM office.notification WHERE recipient_login LIKE 'case01_%' "
                "OR sender_login LIKE 'case01_%'"))
        if conn.execute(text("SELECT to_regclass('office.notification_batch')")).scalar():
            conn.execute(text(
                "DELETE FROM office.notification_batch WHERE sender_login LIKE 'case01_%'"))
        conn.execute(text(
            "DELETE FROM office.intent_rule WHERE (code = ANY(:codes) "
            "AND updated_by = 'seed') OR code LIKE 'T-CASE01-%'"),
            {'codes': list(office_intent.DEFAULT_CODES)})


def _fake_identity(login):
    if login == CID:
        return {'login': login, 'name': '张三', 'employee_id': 9501, 'dept_id': 11,
                'roles': ['user'], 'level': -1}
    if login == CADMIN:
        return {'login': login, 'name': '管理员', 'employee_id': 9502, 'dept_id': 1,
                'roles': ['admin'], 'level': 0}
    return {}


@pytest.fixture(autouse=True)
def case_env(monkeypatch):
    office_init.ensure()
    _clean()
    office_intent.ensure_default_rules()
    from app.chat import suizhou_token

    monkeypatch.setattr('app.services.identity._from_business_db', _fake_identity)
    suizhou_token.save(CID, 'case01-token')
    suizhou_token.save(CADMIN, 'case01-admin-token')
    yield
    suizhou_token.invalidate(CID)
    suizhou_token.invalidate(CADMIN)
    _clean()
    office_tools.restore_code_builtins()


@pytest.fixture()
def biz(monkeypatch):
    from app.actions import executor
    from app.core.config import settings

    monkeypatch.setattr(settings, 'suizhou_base_url', 'http://suizhou.test')
    f = FakeBiz()
    monkeypatch.setattr(executor, '_http', f)
    return f


@pytest.fixture()
def holder():
    return {'actor': USER}


@pytest.fixture()
def client(holder):
    from app.actions import api as actions_api
    from app.core.deps import get_current_actor
    from app.office import admin_api
    from app.office import api as office_api

    app = FastAPI()
    app.include_router(office_api.router, prefix='/api')
    app.include_router(admin_api.router, prefix='/api')
    app.include_router(actions_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)


def _admin_client():
    from app.actions import api as actions_api
    from app.core.deps import get_current_actor
    from app.office import admin_api

    app = FastAPI()
    app.include_router(admin_api.router, prefix='/api')
    app.include_router(actions_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: ADMIN
    return TestClient(app)


def _events(client, payload):
    with client.stream('POST', '/api/office/secretary/turns', json=payload) as r:
        assert r.status_code == 200, r.read()
        raw = ''.join(r.iter_text())
    out = []
    for block in raw.split('\n\n'):
        for line in block.splitlines():
            if line.startswith('data: '):
                out.append(json.loads(line[len('data: '):]))
    return out


def _case_event(events):
    hits = [e for e in events if e.get('type') == 'case']
    assert hits, [e.get('type') for e in events]
    return hits[-1]['case']


def _complete_case(client, *, work_order_id=101, status_word='验收完成',
                   reason='现场缺陷已处理完毕', conv_id=None):
    """走到待确认：触发 → 工单号 → 目标状态 → 原因。返回最后一次事件与 case。"""
    payload = {'text': '帮我改下工单状态'}
    if conv_id:
        payload['conversation_id'] = conv_id
    ev = _events(client, payload)
    c = _case_event(ev)
    conv_id = payload.get('conversation_id') or c.get('conversation_id')
    assert c['status'] == 'collecting' and c.get('ask')
    ev = _events(client, {'text': str(work_order_id),
                          'conversation_id': ev[0].get('conversation_id')})
    assert _case_event(ev)['status'] == 'collecting'
    ev = _events(client, {'text': status_word,
                          'conversation_id': ev[0].get('conversation_id')})
    assert _case_event(ev)['status'] == 'collecting'
    ev = _events(client, {'text': reason,
                          'conversation_id': ev[0].get('conversation_id')})
    c = _case_event(ev)
    return ev, c


# ── 1. 槽位追问/续接 + 确认单结构 + SSE/落库 ────────────────────────────

def test_slots_ask_resume_confirm_sheet(client, biz):
    ev = _events(client, {'text': '帮我改下工单状态'})
    types = [e.get('type') for e in ev]
    assert 'route' in types and 'case' in types and 'card' in types
    route = next(e for e in ev if e.get('type') == 'route')
    assert route['module'] == 'case' and route['intent_code'] == 'case.run'
    c = _case_event(ev)
    assert c['status'] == 'collecting' and '工单编号' in c['ask']
    run_id = c['case_run_id']
    row = _q('SELECT * FROM office.case_run WHERE id = :i', i=run_id)[0]
    assert row['status'] == 'collecting' and row['draft_id'] is None
    assert _q('SELECT count(*) AS n FROM ad_chat.chat_action_draft '
              "WHERE actor_login = :l", l=CID)[0]['n'] == 0

    conv = ev[0]['conversation_id']
    ev = _events(client, {'text': '101', 'conversation_id': conv})
    c = _case_event(ev)
    assert c['status'] == 'collecting' and '什么状态' in c['ask']
    assert c['slots'].get('work_order_id') == 101
    ev = _events(client, {'text': '验收完成', 'conversation_id': conv})
    c = _case_event(ev)
    assert c['status'] == 'collecting' and '原因' in c['ask']
    assert c['slots'].get('target_status') == 10
    ev = _events(client, {'text': '现场缺陷已处理完毕', 'conversation_id': conv})
    c = _case_event(ev)
    assert c['status'] == 'await_confirm'
    sheet = c['confirm']
    assert sheet['title'] == '修改工单状态确认单'
    assert sheet['action_draft_id'] and sheet['draft_id'] == c['draft_id']
    labels = {kf['label']: kf['value'] for kf in sheet['key_fields']}
    assert labels['工单编号'] == '101'
    assert '观音堂' in labels['工单名称']
    assert '验收完成' in labels['目标状态']
    assert sheet['sections'] and sheet['warnings']
    sec_items = {it['label']: it['value'] for s in sheet['sections'] for it in s['items']}
    assert sec_items.get('将调用接口', '').startswith('workorder.update')
    assert sec_items.get('影响范围', '').find('101') >= 0
    assert sec_items.get('变更原因', '').find('现场缺陷') >= 0
    assert sheet['reversible'] is False
    assert isinstance(sheet['basis'], dict) and 'rules' in sheet['basis'] \
        and 'docs' in sheet['basis']
    assert sheet['need_second_confirm'] is True
    steps = [s['key'] for s in c['steps']]
    assert 'identity' in steps and 'read' in steps and 'validate' in steps \
        and 'confirm' in steps
    run = _q('SELECT * FROM office.case_run WHERE id = :i', i=run_id)[0]
    assert run['status'] == 'await_confirm' and run['draft_id'] == sheet['draft_id']
    draft = _q('SELECT * FROM ad_chat.chat_action_draft WHERE id = :i',
               i=sheet['action_draft_id'])[0]
    assert draft['status'] == 'pending' and draft['action_id'] == 'workorder.update'
    dp = draft['payload']
    dp = dp if isinstance(dp, dict) else json.loads(dp)
    assert dp == {'id': 101, 'workStatus': 10}
    assert biz.writes == []           # 只出确认单，不写业务
    # 卡片/消息落库
    msg = _q("SELECT card_json FROM ad_chat.chat_message WHERE conversation_id = :c "
             "AND sender_login = 'secretary' ORDER BY id DESC LIMIT 1", c=conv)[0]
    card = msg['card_json'] if isinstance(msg['card_json'], dict) else \
        json.loads(msg['card_json'])
    assert card['type'] == 'case' and card['case_run_id'] == run_id
    # 运行/引用/模块记账
    run_id_str = [r['run_id'] for r in _q(
        'SELECT run_id FROM office.case_run WHERE id = :i', i=run_id)][0]
    assert _q('SELECT count(*) AS n FROM office.module_run WHERE run_id = CAST(:r AS uuid) '
              "AND module = 'case'", r=str(run_id_str))[0]['n'] >= 1


# ── 2. 身份/权限拒绝 ────────────────────────────────────────────────────

def test_identity_permission_denied(client, biz, holder):
    with chat_engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO office.function_grant (role_code, function_code, allowed, updated_by) "
            "VALUES ('case01_denied', 'office.module.action', false, 'test') "
            "ON CONFLICT (role_code, function_code) DO UPDATE SET allowed = false"))
    denied = Actor('case01_denied_user', user_id=9503, role='case01_denied',
                   role_codes=['case01_denied'])
    holder['actor'] = denied
    try:
        ev = _events(client, {'text': '帮我改下工单状态'})
        c = _case_event(ev)
        assert c['status'] == 'failed'
        ans = next(e for e in reversed(ev) if e.get('type') == 'finish')['answer']
        assert '没有' in ans and '功能权限' in ans
        assert any(e.get('type') == 'error' and e.get('code') == 'FUNCTION_FORBIDDEN'
                   for e in ev)
        assert _q('SELECT count(*) AS n FROM ad_chat.chat_action_draft '
                  "WHERE actor_login = 'case01_denied_user'")[0]['n'] == 0
        assert biz.writes == []
    finally:
        with chat_engine.begin() as conn:
            conn.execute(text(
                "DELETE FROM office.function_grant WHERE role_code = 'case01_denied'"))


# ── 3. 确认执行 + 令牌/七关/审计 + 回执回读 ─────────────────────────────

def test_confirm_executes_with_guards_and_receipt(client, biz):
    ev, c = _complete_case(client)
    run_id = c['case_run_id']
    draft_id = c['confirm']['action_draft_id']
    # 未二次确认 → 409，不写业务、令牌不消费
    r = client.post('/api/office/cases/runs/%d/confirm' % run_id, json={})
    assert r.status_code == 409 and r.json()['detail']['code'] == 'SECOND_CONFIRM_REQUIRED'
    assert biz.writes == []
    # 二次确认 → 真提交
    r = client.post('/api/office/cases/runs/%d/confirm' % run_id,
                    json={'second_ack': True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['run']['status'] == 'done', body
    receipt = body['run']['receipt']
    assert receipt['status'] == 'success'
    assert receipt['follow_up']['ok'] is True
    assert receipt['follow_up']['actual'] == 10
    assert biz.writes == [(101, 10)]
    assert biz.orders[101]['workStatus'] == 10
    draft = _q('SELECT * FROM ad_chat.chat_action_draft WHERE id = :i', i=draft_id)[0]
    assert draft['status'] == 'submitted'
    run = _q('SELECT * FROM office.case_run WHERE id = :i', i=run_id)[0]
    assert run['status'] == 'done'
    # 七关/审计/令牌
    ar = _q('SELECT * FROM ad_chat.action_run WHERE draft_id = :d', d=draft_id)
    assert len(ar) >= 1 and ar[0]['status'] == 'success'
    gates = _q('SELECT gate_no, gate_code, status FROM office.action_gate '
               "WHERE action_run_id = :r ORDER BY gate_no", r=ar[0]['id'])
    assert [g['gate_no'] for g in gates] == [1, 2, 3, 4, 5, 6, 7]
    assert _q("SELECT count(*) AS n FROM office.action_token WHERE actor_login = :l "
              "AND draft_id = :d AND status = 'used'", l=CID, d=draft_id)[0]['n'] == 1
    assert _q("SELECT count(*) AS n FROM audit_log WHERE actor_name = :l "
              "AND action LIKE 'action.%'", l=CID)[0]['n'] >= 1
    # 重复确认幂等：不再写
    r2 = client.post('/api/office/cases/runs/%d/confirm' % run_id,
                     json={'second_ack': True})
    assert r2.status_code == 200 and r2.json()['run']['status'] == 'done'
    assert len(biz.writes) == 1
    # 回执消息写回会话（N-01 通知中心卡片，或回退 case_receipt 卡片）
    conv = _q('SELECT conversation_id FROM office.case_run WHERE id = :i',
              i=run_id)[0]['conversation_id']
    last = _q("SELECT card_json FROM ad_chat.chat_message WHERE conversation_id = :c "
              "AND sender_login = 'secretary' ORDER BY id DESC LIMIT 1", c=conv)[0]
    card = last['card_json'] if isinstance(last['card_json'], dict) \
        else json.loads(last['card_json'])
    assert card['type'] in ('case_receipt', 'notification'), card
    # 通知中心逐人一条（N-01）
    n = _q("SELECT type, target_kind, target_id FROM office.notification "
           "WHERE recipient_login = :l AND target_kind = 'case' AND target_id = :t "
           "ORDER BY id DESC LIMIT 1", l=CID, t=str(run_id))
    assert n and n[0]['type'] == 'case'


# ── 4. 取消（不提交、撤回草稿）──────────────────────────────────────────

def test_cancel_in_chat_and_api(client, biz):
    ev, c = _complete_case(client, work_order_id=103, status_word='验收完成')
    conv = ev[0]['conversation_id']
    run_id = c['case_run_id']
    draft_id = c['confirm']['action_draft_id']
    ev = _events(client, {'text': '算了', 'conversation_id': conv})
    c2 = _case_event(ev)
    assert c2['status'] == 'cancelled'
    run = _q('SELECT * FROM office.case_run WHERE id = :i', i=run_id)[0]
    assert run['status'] == 'cancelled' and run['closed_at'] is not None
    draft = _q('SELECT status FROM ad_chat.chat_action_draft WHERE id = :i', i=draft_id)[0]
    assert draft['status'] == 'cancelled'
    assert biz.writes == []
    r = client.post('/api/office/cases/runs/%d/confirm' % run_id,
                    json={'second_ack': True})
    assert r.status_code == 409 and r.json()['detail']['code'] == 'CASE_STATE'


# ── 5. 规则校验（当前状态=目标状态 → 阻断，不出确认单）──────────────────

def test_rule_validate_blocks_same_status(client, biz):
    # 工单 102 当前 7；说「完工」映射到 7 → 规则拦截
    ev = _events(client, {'text': '把工单102的状态改成完工'})
    conv = ev[0]['conversation_id']
    ev = _events(client, {'text': '无', 'conversation_id': conv})
    c = _case_event(ev)
    assert c['status'] == 'failed'
    run = _q('SELECT * FROM office.case_run WHERE id = :i', i=c['case_run_id'])[0]
    assert '已是这个状态' in (run['error'] or '')
    assert run['draft_id'] is None
    assert biz.writes == []
    assert _q('SELECT count(*) AS n FROM ad_chat.chat_action_draft '
              "WHERE actor_login = :l", l=CID)[0]['n'] == 0


# ── 6. 多事项歧义反问 ───────────────────────────────────────────────────

def test_multi_case_ambiguity_asks(client, biz):
    ev = _events(client, {'text': '帮我改下工单状态'})
    conv = ev[0]['conversation_id']
    run1 = _case_event(ev)['case_run_id']
    # 人为再开一件同会话在办事项（另一事项定义）
    cid = office_init  # 仅为占位，不引用
    with chat_engine.begin() as conn:
        def_id = int(conn.execute(text(
            "SELECT id FROM office.case_def WHERE code = 'workorder.update'")).scalar())
        run2 = int(conn.execute(text(
            "INSERT INTO office.case_run (case_def_id, case_code, conversation_id, "
            "user_id, actor_login, status) VALUES (:d, 'workorder.update', :c, 9501, :l, "
            "'collecting') RETURNING id"), {'d': def_id, 'c': conv, 'l': CID}).scalar())
    ev = _events(client, {'text': '101', 'conversation_id': conv})
    c = _case_event(ev)
    assert c['status'] == 'collecting' and '多件事项' in c['ask']
    assert len(c.get('candidates') or []) == 2
    assert run1 in [x['case_run_id'] for x in c['candidates']]
    assert run2 in [x['case_run_id'] for x in c['candidates']]
    assert biz.writes == []


# ── 7. 知识引用与依据 ───────────────────────────────────────────────────

def test_knowledge_citation_in_basis_and_run(client, biz, monkeypatch):
    calls = []

    def fake_search(actor, query, top_k=6, kb_ids=None):
        calls.append((query, top_k))
        return {'hit': True, 'total': 1,
                'citations': [{'chunk_id': 7001, 'doc_id': 700, 'doc_name': '工单状态流转规定',
                               'version_no': 2, 'snippet': '施工完成并验收后状态变更为验收完成',
                               'heading_path': '3.2', 'effective_date': None}]}

    monkeypatch.setattr('app.services.kb_citations.search_citations', fake_search)
    ev, c = _complete_case(client)
    sheet = c['confirm']
    titles = [d['title'] for d in sheet['basis']['docs']]
    assert '工单状态流转规定' in titles
    assert calls and '工单' in calls[0][0]
    run_id = c['case_run_id']
    run = _q('SELECT run_id FROM office.case_run WHERE id = :i', i=run_id)[0]
    cits = _q('SELECT title, snippet FROM office.run_citation WHERE run_id = CAST(:r AS uuid)',
              r=str(run['run_id']))
    assert any(x['title'] == '工单状态流转规定' for x in cits)


# ── 8. 配置/查询 API（用户 + 管理，含权限与审计）────────────────────────

def test_defs_runs_and_admin_api(client, biz, holder):
    defs = client.get('/api/office/cases/defs')
    assert defs.status_code == 200 and defs.json()['items'], defs.text
    assert any(d['code'] == 'workorder.update' for d in defs.json()['items'])
    ev, c = _complete_case(client)
    runs = client.get('/api/office/cases/runs')
    assert runs.status_code == 200 and any(r['id'] == c['case_run_id']
                                           for r in runs.json()['items'])
    one = client.get('/api/office/cases/runs/%d' % c['case_run_id'])
    assert one.status_code == 200 and one.json()['status'] == 'await_confirm'
    # 非本人不能看
    holder['actor'] = Actor('case01_other', user_id=9509)
    try:
        other = client.get('/api/office/cases/runs/%d' % c['case_run_id'])
        assert other.status_code == 403 and other.json()['detail']['code'] == 'CASE_FORBIDDEN'
    finally:
        holder['actor'] = USER
    # 管理 API：列表/新建/改/停用，写审计
    ad = _admin_client()
    lst = ad.get('/api/office/admin/cases')
    assert lst.status_code == 200 and lst.json()['total'] >= 1
    spec = {
        'code': 'case01.demo', 'name': '测试事项', 'system': 'suizhou',
        'trigger': {'keywords': [{'word': '测试事项', 'weight': 3}]},
        'slots': [{'key': 'no', 'label': '编号', 'type': 'integer', 'required': True,
                   'ask': '编号？'}],
        'read': {'action_id': 'workorder.get', 'params': {'id': '{no}'}},
        'write': {'action_id': 'workorder.update',
                  'params': {'id': '{no}', 'workStatus': 10}},
        'confirm': {'title': '测试确认单', 'key_fields': [
            {'key': 'no', 'label': '编号', 'template': '{no}'}]},
    }
    r = ad.post('/api/office/admin/cases', json=spec)
    assert r.status_code == 200 and r.json()['created'] is True, r.text
    new_id = r.json()['id']
    spec['name'] = '测试事项（改）'
    spec['trigger'] = {'keywords': [{'word': '测试事项2', 'weight': 3}]}
    r = ad.put('/api/office/admin/cases/%d' % new_id, json=spec)
    assert r.status_code == 200 and r.json()['version_no'] == 2, r.text
    r = ad.post('/api/office/admin/cases/%d/toggle' % new_id, json={'enabled': False})
    assert r.status_code == 200 and r.json()['enabled'] is False
    got = ad.get('/api/office/admin/cases/%d' % new_id)
    assert got.status_code == 200 and got.json()['name'] == '测试事项（改）' \
        and got.json()['enabled'] is False
    # 校验失败 → 400
    bad = ad.post('/api/office/admin/cases', json={'code': 'x y', 'name': ''})
    assert bad.status_code == 400 and bad.json()['detail']['code'] == 'BAD_CASE_DEF'
    aud = _q("SELECT action FROM audit_log WHERE actor_name = :l "
             "AND resource_type = 'office_case_def' ORDER BY id", l=CADMIN)
    acts = [a['action'] for a in aud]
    assert 'case_def.create' in acts and 'case_def.update' in acts \
        and 'case_def.toggle' in acts
    # 非管理员访问管理 API → 403
    holder['actor'] = USER
    r = client.get('/api/office/admin/cases')
    assert r.status_code == 403


# ── 9. 兼容：原“把工单101改成验收完成”仍走 action 模块，不被事项劫持 ──────

def test_legacy_action_phrase_not_hijacked(client, biz):
    ev = _events(client, {'text': '把工单101改成验收完成'})
    route = next(e for e in ev if e.get('type') == 'route')
    assert route['module'] == 'action' and route['intent_code'] == 'action.write'
    card = next(e for e in reversed(ev) if e.get('type') == 'card')['card']
    assert card['type'] == 'confirm' and card['action_id'] == 'workorder.update'


def test_legacy_referential_phrases_still_action(client, biz):
    for text in ('把这个工单101改成已处理', '把工单147改成已完工'):
        ev = _events(client, {'text': text})
        route = next(e for e in ev if e.get('type') == 'route')
        assert route['module'] == 'action', (text, route)


# ── 10. QA-06-pre：自然口语（带工单号+目标状态）必须命中事项 ──────────────

def test_trigger_natural_phrases_and_guards(client, biz):
    from app.office import cases as office_cases

    d = office_cases.default_case_defs()[0]
    assert office_cases.trigger_score(d, '把工单 888091 改成已处理') > 0
    assert office_cases.trigger_score(d, '把工单888091改成施工中') > 0
    assert office_cases.trigger_score(d, '工单号888091改成审核通过待施工') > 0
    # 旧 action 话术/指代句不新开事项
    assert office_cases.trigger_score(d, '把工单101改成验收完成') == 0
    assert office_cases.trigger_score(d, '把工单147改成已完工') == 0
    assert office_cases.trigger_score(d, '把这个工单101改成已处理') == 0


def test_natural_phrase_enters_case_with_mapped_status(client, biz):
    from app.office import cases as office_cases

    ev = _events(client, {'text': '把工单 888091 改成已处理'})
    route = next(e for e in ev if e.get('type') == 'route')
    assert route['module'] == 'case' and route['intent_code'] == 'case.run', route
    c = _case_event(ev)
    assert c['status'] == 'collecting' and '原因' in c['ask']
    assert c['slots'].get('work_order_id') == 888091
    assert c['slots'].get('target_status') == 6      # 已处理 → 施工中(6)
    ev2 = _events(client, {'text': '把工单888091改成施工中'})
    c2 = _case_event(ev2)
    assert c2['slots'].get('target_status') == 6
    # 确认单文案：平台本次不可撤销/不回滚，但允许另一次经确认的改回；令牌 600 秒
    assert '不提供撤销/回滚入口' in ' '.join(office_cases.default_case_defs()[0]
                                             ['confirm']['warnings'])
    assert office_cases.default_case_defs()[0]['confirm']['reversible_text'].find(
        '再次发起') >= 0
