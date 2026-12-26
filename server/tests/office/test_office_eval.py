# -*- coding: utf-8 -*-
"""EVAL-01 验收：评测题源审核 → 入 suite → 跑分 → 对比；判据扩展；secretary_runtime 适配器。

跑法： cd server;
      $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_eval_test';
      py -X utf8 -m pytest tests/office/test_office_eval.py -q
"""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api.v1 import eval as eval_mod
from app.core.database import chat_engine
from app.office import eval_cases
from app.office import feedback_events as FE

ADMIN_UID, ADMIN = 998001, 'ev01_admin'
USER_UID, USER = 998101, 'ev01_user'
ALL_UIDS = (ADMIN_UID, USER_UID)


class FakeActor:
    type = 'user'

    def __init__(self, username, user_id, admin=False):
        self.username = username
        self.user_id = user_id
        self.display_name = username
        self.role_codes = ['admin' if admin else 'user']
        self.is_admin = admin
        self.permissions = set()
        self.role_ids = []


def _admin():
    return FakeActor(ADMIN, ADMIN_UID, admin=True)


def _user():
    return FakeActor(USER, USER_UID, admin=False)


def _q(sql, **p):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), p).mappings().all()


def _exec(sql, **p):
    with chat_engine.begin() as conn:
        res = conn.execute(text(sql), p)
        return res.scalar() if res.returns_rows else None


def _clean():
    from app.office import intent as office_intent

    with chat_engine.begin() as conn:
        # 本文件会 ensure_default_rules()；默认规则属于种子，别留给后面的 config snapshot 用例
        conn.execute(text(
            "DELETE FROM office.intent_rule WHERE (code = ANY(:codes) "
            "AND updated_by = 'seed') OR code LIKE 'T-EV01B-%'"),
            {'codes': list(office_intent.DEFAULT_CODES)})
        conn.execute(text('TRUNCATE office.eval_case RESTART IDENTITY CASCADE'))
        conn.execute(text('TRUNCATE qa.eval_suite, qa.eval_run, qa.eval_item '
                          'RESTART IDENTITY CASCADE'))
        conn.execute(text("DELETE FROM office.feedback_case WHERE title LIKE 'EV01%' "
                          "OR reporter_login LIKE 'ev01_%'"))
        conn.execute(text("DELETE FROM office.feedback_event WHERE user_login LIKE 'ev01_%'"))
        conn.execute(text("DELETE FROM base.audit_log WHERE resource_type = 'office_eval_case' "
                          "OR action LIKE 'eval_case.%'"))
        # EVAL-01B：进程内 secretary_runtime 实测产生的 run/引用/会话/消息/审计
        run_ids = [str(r[0]) for r in conn.execute(text(
            'SELECT id FROM qa.agent_run WHERE user_id = :u'), {'u': ADMIN_UID}).all()]
        conv_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_conversation WHERE creator_login LIKE 'ev01b_%' "
            "OR id IN (SELECT conversation_id FROM ad_chat.chat_member "
            "WHERE login LIKE 'ev01b_%')")).all()]
        if run_ids:
            conn.execute(text(
                'DELETE FROM office.run_citation WHERE run_id = ANY(CAST(:r AS uuid[]))'),
                {'r': run_ids})
            conn.execute(text(
                'DELETE FROM office.module_run WHERE run_id = ANY(CAST(:r AS uuid[]))'),
                {'r': run_ids})
            conn.execute(text(
                'DELETE FROM qa.agent_span WHERE run_id = ANY(CAST(:r AS uuid[]))'),
                {'r': run_ids})
        conn.execute(text('DELETE FROM qa.agent_run WHERE user_id = :u'), {'u': ADMIN_UID})
        if conv_ids:
            conn.execute(text('DELETE FROM ad_chat.chat_task_draft '
                              'WHERE conversation_id = ANY(:c)'), {'c': conv_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_message '
                              'WHERE conversation_id = ANY(:c)'), {'c': conv_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_member '
                              'WHERE conversation_id = ANY(:c)'), {'c': conv_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_conversation '
                              'WHERE id = ANY(:c)'), {'c': conv_ids})
        conn.execute(text("DELETE FROM ad_chat.chat_action_draft "
                          "WHERE actor_login LIKE 'ev01b_%'"))
        conn.execute(text("DELETE FROM ad_chat.action_run WHERE actor_login LIKE 'ev01b_%'"))
        conn.execute(text('DELETE FROM qa.agent_session WHERE user_id = :u'), {'u': ADMIN_UID})
        conn.execute(text("DELETE FROM office.feedback_event WHERE user_id = :u "
                          "OR user_login LIKE 'ev01b_%'"), {'u': ADMIN_UID})
        conn.execute(text("DELETE FROM office.feedback_case "
                          "WHERE reporter_login LIKE 'ev01b_%'"))
        conn.execute(text("DELETE FROM base.audit_log WHERE actor_name LIKE 'ev01b_%' "
                          "OR actor_id = :u"), {'u': ADMIN_UID})
        conn.execute(text("DELETE FROM base.app_user WHERE id = :u "
                          "AND username LIKE 'ev01b_%'"), {'u': ADMIN_UID})


@pytest.fixture(autouse=True)
def clean_data():
    _clean()
    yield
    _clean()


@pytest.fixture()
def app():
    from app.core.deps import get_current_actor
    from app.office import admin_eval_api

    a = FastAPI()
    a.include_router(admin_eval_api.router, prefix='/api')
    a.include_router(eval_mod.router, prefix='/api/v1')
    holder = {'actor': _admin()}
    a.dependency_overrides[get_current_actor] = lambda: holder['actor']
    a.state.holder = holder
    return a


@pytest.fixture()
def client(app):
    return TestClient(app)


def _act(app, actor):
    app.state.holder['actor'] = actor


def _seed_feedback_case(question='预算执行率是多少'):
    evid = _exec(
        "INSERT INTO office.feedback_event (source, channel, type, content, signal_type, "
        "target_type, user_id, user_login, query_text, answer_snapshot, processed) "
        "VALUES ('explicit','secretary','useless','没答到','useless','answer',1,"
        " 'ev01_reporter', :q, '{}'::jsonb, 'case') RETURNING id", q=question)
    case_id = _exec(
        "INSERT INTO office.feedback_case (event_id, type, category, title, detail, target, "
        "status, owner_login, reporter_user_id, reporter_login) VALUES (:e, 'useless', "
        "'answer_quality', 'EV01 反馈题', '没答到', 'eval_ticket', 'new', 'ev01_owner', 1, "
        "'ev01_reporter') RETURNING id", e=int(evid))
    return int(case_id), int(evid)


def _make_case(client, question='EV01 独立题', expect=None, status=None):
    r = client.post('/api/office/admin/eval/cases', json={
        'question': question,
        'expect': expect or {'must_contain': ['正确'], 'judge': 'substring'},
        'category': 'data_query'})
    assert r.status_code == 201, r.text
    cid = r.json()['id']
    if status == 'approved':
        rr = client.post('/api/office/admin/eval/cases/%d/approve' % cid)
        assert rr.status_code == 200, rr.text
    return cid


# ── 1. 题源管理：新增/来源/审核/退役/权限 ────────────────────────────────

def test_eval_case_management_review_and_permissions(client, app):
    case_id, evid = _seed_feedback_case('预算执行率是多少')
    # 从反馈处理单建题（写来源 case/event）
    r = client.post('/api/office/admin/eval/cases', json={
        'case_id': case_id, 'question': None,
        'expect': {'must_contain': ['87%'], 'judge': 'substring'},
        'context': {'route': 'data.query'}})
    assert r.status_code == 201, r.text
    ev = r.json()
    cid = ev['id']
    assert ev['source_feedback_case_id'] == case_id and ev['case_id'] == case_id
    assert ev['event_id'] == evid and ev['question'] == '预算执行率是多少'
    assert ev['status'] == 'new'

    # 独立新增 + PATCH
    cid2 = _make_case(client, 'EV01 题库题')
    p = client.patch('/api/office/admin/eval/cases/%d' % cid2, json={
        'expect': {'must_contain': ['A', 'B'], 'must_not': ['C'], 'judge': 'substring'},
        'difficulty': 'easy'})
    assert p.status_code == 200, p.text
    assert p.json()['expect']['must_not'] == ['C']

    # 列表/筛选/详情
    lst = client.get('/api/office/admin/eval/cases').json()
    assert lst['total'] == 2
    f = client.get('/api/office/admin/eval/cases',
                   params={'category': 'data_query', 'q': '题库'}).json()
    assert f['total'] == 1 and f['items'][0]['id'] == cid2
    assert client.get('/api/office/admin/eval/cases/%d' % cid).status_code == 200

    # 审核：approve / reject / retire 与非法迁移
    ap = client.post('/api/office/admin/eval/cases/%d/approve' % cid)
    assert ap.status_code == 200 and ap.json()['status'] == 'approved'
    # 重复 approve 幂等
    assert client.post('/api/office/admin/eval/cases/%d/approve' % cid).status_code == 200
    rj = client.post('/api/office/admin/eval/cases/%d/reject' % cid2,
                     json={'note': '证据不足'})
    assert rj.status_code == 200 and rj.json()['status'] == 'rejected'
    assert client.post('/api/office/admin/eval/cases/%d/approve' % cid2).status_code == 409
    cid3 = _make_case(client, 'EV01 待退役', status='approved')
    rt = client.post('/api/office/admin/eval/cases/%d/retire' % cid3)
    assert rt.status_code == 200 and rt.json()['status'] == 'retired'
    # retire 幂等；retired 后不能再 reject/approve（in_suite→retired 是合法路径）
    assert client.post('/api/office/admin/eval/cases/%d/retire' % cid3).status_code == 200
    assert client.post('/api/office/admin/eval/cases/%d/reject' % cid3).status_code == 409

    # 权限：普通用户 403；未登录 401
    _act(app, _user())
    assert client.get('/api/office/admin/eval/cases').status_code == 403
    assert client.post('/api/office/admin/eval/cases',
                       json={'question': 'x'}).status_code == 403
    from app.core.deps import get_current_actor
    saved = app.dependency_overrides.pop(get_current_actor)
    raw = TestClient(app)
    try:
        assert raw.get('/api/office/admin/eval/cases').status_code == 401
    finally:
        app.dependency_overrides[get_current_actor] = saved


# ── 2. 入 suite（幂等）+ target/expect 落题项 ────────────────────────────

def test_case_to_suite_and_suite_management(client, app):
    cid = _make_case(client, 'EV01 入套题', expect={
        'must_contain': ['2.75', '亿元'], 'must_not': ['2.57'], 'judge': 'substring'},
        status='approved')
    r = client.post('/api/office/admin/eval/cases/%d/to-suite' % cid, json={})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b['appended'] is True
    assert b['suite_name'] == '反馈回归集'
    suite_id = b['suite_id']
    item = b['item']
    assert item['q'] == 'EV01 入套题' and item['eval_case_id'] == cid
    assert item['target'] == 'secretary_runtime'
    assert item['expect']['must_not'] == ['2.57']
    assert b['eval_case']['status'] == 'in_suite' and b['eval_case']['suite_id'] == suite_id

    # 重复入套幂等
    r2 = client.post('/api/office/admin/eval/cases/%d/to-suite' % cid, json={})
    assert r2.status_code == 200 and r2.json()['appended'] is False
    suite = client.get('/api/office/admin/eval/suites/%d' % suite_id).json()
    assert len(suite['questions']) == 1

    # 新建题集 + 列表
    s = client.post('/api/office/admin/eval/suites', json={
        'name': 'EV01 专项', 'note': '小样本',
        'questions': [{'q': '1+1', 'cls': '闲聊', 'target': 'ask'}]})
    assert s.status_code == 201 and s.json()['n'] == 1
    items = client.get('/api/office/admin/eval/suites').json()['items']
    assert any(x['name'] == 'EV01 专项' for x in items)
    # 非 approved 不能入套
    cid2 = _make_case(client, 'EV01 未审题')
    bad = client.post('/api/office/admin/eval/cases/%d/to-suite' % cid2, json={})
    assert bad.status_code == 409 and bad.json()['detail']['code'] == 'EVAL_CASE_STATE'
    # suite 带 target 覆盖
    cid3 = _make_case(client, 'EV01 ask 入套', status='approved')
    r3 = client.post('/api/office/admin/eval/cases/%d/to-suite' % cid3,
                     json={'suite_id': suite_id, 'target': 'ask'})
    assert r3.status_code == 200 and r3.json()['item']['target'] == 'ask'
    assert len(client.get('/api/office/admin/eval/suites/%d' % suite_id).json()[
        'questions']) == 2


# ── 3. 判据扩展 + 对比（monkeypatch ask，确定性、快）──────────────────────

def test_expect_judges_and_compare(client, app, monkeypatch):
    from app.secretary import agent

    responses = {
        'q-contain': {'answer': '执行率 2.75 亿元，不是旧值。', 'model': 'fake-model'},
        'q-ban': {'answer': '执行率 2.57 亿元。', 'model': 'fake-model'},
        'q-metric-info': {'answer': '指标值为 2.75', 'model': 'fake-model',
                          'metric_refs': [{'code': 'MN-1', 'value': '2.75',
                                           'version': '2026-12-02'}],
                          'config_version': {'metric': {'MN-1': '2026-12-02'}}},
        'q-metric-bad': {'answer': '指标值为 2.75', 'model': 'fake-model',
                         'metric_refs': [{'code': 'MN-1', 'value': '2.75',
                                          'version': '2026-12-01'}],
                         'config_version': {'metric': {'MN-1': '2026-12-01'}}},
        'q-cite': {'answer': '依据文件', 'model': 'fake-model',
                   'citations': [{'doc_id': 12, 'chunk_id': 34,
                                  'heading_path': '预算执行'}]},
        'q-cite-bad': {'answer': '依据文件', 'model': 'fake-model',
                       'citations': [{'doc_id': 99, 'chunk_id': 34}]},
        'q-human': {'answer': '主观题回答', 'model': 'fake-model'},
    }

    def fake_ask(q, **kw):
        return responses.get(q, {'answer': '默认回答', 'model': 'fake-model'})

    monkeypatch.setattr(agent, 'ask', fake_ask)

    questions = [
        {'q': 'q-contain', 'cls': '查数', 'target': 'ask',
         'expect': {'must_contain': ['2.75', '亿元'], 'must_not': ['2.57'],
                    'expected_answer': '2.75 亿元', 'judge': 'substring'}},
        {'q': 'q-ban', 'cls': '查数', 'target': 'ask',
         'expect': {'must_contain': ['亿元'], 'must_not': ['2.57']}},
        {'q': 'q-metric-info', 'cls': '查数', 'target': 'ask',
         'expect': {'judge': 'substring',
                    'expect_metric': {'code': 'MN-1', 'version': '2026-12-02',
                                      'value': '2.75'}}},
        {'q': 'q-metric-bad', 'cls': '查数', 'target': 'ask',
         'expect': {'expect_metric': {'code': 'MN-1', 'version': '2026-12-02',
                                      'value': '2.75'}}},
        {'q': 'q-cite', 'cls': '查数', 'target': 'ask',
         'expect': {'expect_citation': {'doc_id': 12, 'chunk_id': 34}}},
        {'q': 'q-cite-bad', 'cls': '查数', 'target': 'ask',
         'expect': {'expect_citation': {'doc_id': 12}}},
        {'q': 'q-human', 'cls': '书面', 'target': 'ask',
         'expect': {'judge': 'human'}},
    ]
    s = client.post('/api/office/admin/eval/suites',
                    json={'name': 'EV01 判据', 'questions': questions})
    suite_id = s.json()['id']

    r = client.post('/api/v1/eval/run', json={'suite_id': suite_id, 'tag': 'ev01-run-a'})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['total'] == 7
    detail = client.get('/api/office/admin/eval/runs/%d' % out['run_id']).json()
    by_q = {i['question']: i for i in detail['items']}
    assert by_q['q-contain']['passed'] is True
    assert by_q['q-ban']['passed'] is False and '禁用' in by_q['q-ban']['verdict']
    assert by_q['q-metric-info']['passed'] is True
    assert by_q['q-metric-bad']['passed'] is False
    assert '版本' in by_q['q-metric-bad']['verdict']
    assert by_q['q-cite']['passed'] is True
    assert by_q['q-cite-bad']['passed'] is False
    assert by_q['q-human']['passed'] is False
    assert '人工' in by_q['q-human']['verdict']
    assert by_q['q-contain']['extra']['target'] == 'ask'
    assert by_q['q-contain']['extra']['checks']['must_contain']['passed'] is True
    assert out['passed'] == 3 and out['score'] == round(3 * 100.0 / 7, 2)

    # 第二轮：修好 q-ban / q-metric-bad；对比应 gained=2, lost=0
    responses['q-ban'] = {'answer': '执行率 2.75 亿元。', 'model': 'fake-model'}
    responses['q-metric-bad'] = {'answer': '指标值为 2.75', 'model': 'fake-model',
                                 'metric_refs': [{'code': 'MN-1', 'value': '2.75',
                                                  'version': '2026-12-02'}],
                                 'config_version': {'metric': {'MN-1': '2026-12-02'}}}
    r2 = client.post('/api/office/admin/eval/run',
                     json={'suite_id': suite_id, 'tag': 'ev01-run-b'})
    assert r2.status_code == 200, r2.text
    b = r2.json()
    assert b['passed'] == 5
    cmp = client.get('/api/office/admin/eval/compare',
                     params={'a': out['run_id'], 'b': b['run_id']}).json()
    assert cmp['gained'] == 2 and cmp['lost'] == 0
    assert cmp['score_before'] < cmp['score_after']
    assert len(cmp['rows']) == 7
    # 旧 /api/v1/eval/compare 仍可用
    cmp2 = client.get('/api/v1/eval/compare',
                      params={'a': out['run_id'], 'b': b['run_id']})
    assert cmp2.status_code == 200 and cmp2.json()['gained'] == 2

    # 题目关联 eval_case：把一道题从 eval_case 入套后跑，eval_item.case_id 落值
    cid = _make_case(client, 'q-contain', expect={'must_contain': ['2.75']},
                     status='approved')
    client.post('/api/office/admin/eval/cases/%d/to-suite' % cid,
                json={'suite_id': suite_id, 'target': 'ask'})
    detail_suite = client.get('/api/office/admin/eval/suites/%d' % suite_id).json()
    assert len(detail_suite['questions']) == 8
    r3 = client.post('/api/office/admin/eval/run',
                     json={'suite_id': suite_id, 'tag': 'ev01-run-c'})
    d3 = client.get('/api/office/admin/eval/runs/%d' % r3.json()['run_id']).json()
    linked = [i for i in d3['items'] if i['question'] == 'q-contain' and i['case_id'] == cid]
    assert linked and linked[0]['passed'] is True
    assert linked[0]['extra']['eval_case_id'] == cid


# ── 4. secretary_runtime 适配器（mock）+ 集成用例（未就绪 skip）───────────

def test_secretary_runtime_runner_via_mock(client, app, monkeypatch):
    cid = _make_case(client, 'EV01 runtime 题',
                     expect={'must_contain': ['新口径'], 'judge': 'substring'},
                     status='approved')
    r = client.post('/api/office/admin/eval/cases/%d/to-suite' % cid, json={})
    suite_id = r.json()['suite_id']

    def fake_runtime(question, actor, *, base_url=None, timeout=180.0):
        return {'answer': '新口径：执行率 87%', 'run_id': 'run-mock-1',
                'citations': [{'doc_id': 7}], 'cards': [],
                'route': 'data.query', 'model': 'rt-model', 'error': '',
                'source': 'secretary_runtime'}

    monkeypatch.setattr(eval_mod, '_secretary_runtime_http', fake_runtime)
    r = client.post('/api/office/admin/eval/run',
                    json={'suite_id': suite_id, 'tag': 'ev01-runtime'})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['total'] == 1 and out['passed'] == 1
    detail = client.get('/api/office/admin/eval/runs/%d' % out['run_id']).json()
    it = detail['items'][0]
    assert it['passed'] is True and it['case_id'] == cid
    assert it['extra']['target'] == 'secretary_runtime'
    assert it['extra']['source'] == 'secretary_runtime'
    assert it['extra']['runtime_run_id'] == 'run-mock-1'


def test_secretary_runtime_sse_parser():
    lines = [
        'event: message',
        'data: {"type":"run","run_id":"rt-1","session_id":"s-1"}',
        '',
        'data: {"type":"route","intent_code":"data.query"}',
        'data: {"type":"text-delta","text":"新口径"}',
        'data: {"type":"text-delta","text":" 87%"}',
        'data: {"type":"citation","citation_type":"chunk","ref_id":34,"title":"预算"}',
        'data: {"type":"card","card":{"type":"answer","summary":"ok"}}',
        'data: {"type":"finish","run_id":"rt-1","answer":"新口径 87%"}',
        'data: [DONE]',
    ]
    out = eval_mod._parse_runtime_sse(lines)
    assert out['answer'] == '新口径 87%'
    assert out['run_id'] == 'rt-1' and out['route'] == 'data.query'
    assert out['citations'][0]['chunk_id'] == 34
    assert out['cards'][0]['type'] == 'answer'
    assert out['source'] == 'secretary_runtime'
    err = eval_mod._parse_runtime_sse([
        'data: {"type":"error","run_id":"rt-2","code":"MODEL_UNAVAILABLE",'
        '"message":"模型暂时不可用"}'])
    assert err['error'] == '模型暂时不可用'


def _ensure_runtime_user():
    _exec(
        "INSERT INTO base.app_user (id, username, display_name, password_hash, status, role) "
        "VALUES (:u, 'ev01b_admin', 'ev01b_admin', '', 'active', 'admin') "
        "ON CONFLICT DO NOTHING", u=ADMIN_UID)


def _start_inproc_runtime():
    """进程内起真实 uvicorn（只挂 office/chat 路由，不做身份替身），返回 (server, base, thread)。"""
    import socket
    import threading
    import time

    import uvicorn
    from app.chat import api as chat_api
    from app.office import api as office_api

    rt_app = FastAPI()
    rt_app.include_router(office_api.router, prefix='/api')
    rt_app.include_router(chat_api.router, prefix='/api')
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(
        rt_app, host='127.0.0.1', port=port, log_level='warning', lifespan='off'))
    th = threading.Thread(target=server.run, daemon=True, name='ev01b-runtime')
    th.start()
    deadline = time.time() + 20
    while time.time() < deadline and not server.started:
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError('进程内 uvicorn 未能在 20s 内启动')
    return server, 'http://127.0.0.1:%d' % port, th


def test_secretary_runtime_integration(client, monkeypatch):
    """真实 HTTP + 真实 JWT 跑通 secretary_runtime runner（EVAL-01B）。

    不再把假 JWT 打到 live 8202：测试进程的站点 sid 与 8202 不同，签出的票必然
    INVALID_TOKEN。这里起进程内真实 uvicorn，对测试库里真实存在的 admin 行
    (998001/ev01b_admin) 签票，由真实 get_current_actor 校验后走
    POST /api/office/secretary/turns。模型用桩控耗时/稳定性；真实模型由 ask 用例覆盖。
    """
    from app.agent import llm as agent_llm
    from app.office import init as office_init
    from app.office import intent as office_intent

    office_init.ensure()
    office_intent.ensure_default_rules()
    _ensure_runtime_user()

    def fake_chat_text(messages, model=None, max_tokens=None, extra_body=None):
        return json.dumps({'answer': '评测连通', 'citations': [], 'unsure': False},
                          ensure_ascii=False)

    monkeypatch.setattr(agent_llm, 'chat_text', fake_chat_text)

    server, base, th = _start_inproc_runtime()
    try:
        monkeypatch.setenv('OFFICE_EVAL_RUNTIME_URL', base)
        cid = _make_case(client, '你好', expect={'must_contain': ['评测连通']},
                         status='approved')
        r = client.post('/api/office/admin/eval/cases/%d/to-suite' % cid, json={})
        assert r.status_code == 200, r.text
        assert r.json()['item']['target'] == 'secretary_runtime'
        suite_id = r.json()['suite_id']
        rr = client.post('/api/office/admin/eval/run',
                         json={'suite_id': suite_id, 'tag': 'ev01b-runtime-real-http'})
        assert rr.status_code == 200, rr.text
        out = rr.json()
        assert out['total'] == 1 and out['passed'] == 1 and out['errors'] == 0, out
        detail = client.get('/api/office/admin/eval/runs/%d' % out['run_id']).json()
        it = detail['items'][0]
        assert it['passed'] is True, it
        assert it['answer'].strip() == '评测连通'
        assert it['extra']['target'] == 'secretary_runtime'
        assert it['extra']['source'] == 'secretary_runtime'
        rt_run = it['extra']['runtime_run_id']
        assert rt_run, it['extra']
        assert it['extra']['route'] == 'chat.smalltalk'
        row = _q('SELECT id, user_id, intent_code FROM qa.agent_run '
                 'WHERE id = CAST(:r AS uuid)', r=rt_run)
        assert row and row[0]['user_id'] == ADMIN_UID
        assert row[0]['intent_code'] == 'chat.smalltalk'
    finally:
        server.should_exit = True
        th.join(timeout=10)


# ── 5. ask target 真实跑一组（小样本，真实调 agent.ask）──────────────────

def test_ask_target_real_run_small_sample(client, app, monkeypatch):
    # 控制耗时：真实调用 agent.ask，但把单轮步数压到 1（避免模型反复调工具跑满 100 轮）
    from app.secretary import config as sec_config

    monkeypatch.setattr(sec_config, 'MAX_STEPS', 1)
    s = client.post('/api/office/admin/eval/suites', json={
        'name': 'EV01 真实小样本',
        'questions': [{'q': '请只回复：评测连通', 'cls': '闲聊', 'target': 'ask'}]})
    assert s.status_code == 201
    suite_id = s.json()['id']
    r = client.post('/api/v1/eval/run',
                    json={'suite_id': suite_id, 'tag': 'ev01-real-ask', 'limit': 1})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['run_id'] > 0 and out['total'] == 1
    detail = client.get('/api/v1/eval/run/%d' % out['run_id']).json()
    it = detail['items'][0]
    assert it['question'] == '请只回复：评测连通'
    assert it['extra']['target'] == 'ask'
    if out.get('errors') or str(it.get('verdict') or '').startswith('异常'):
        pytest.skip('真实 ask 运行环境不可用（模型/网络）：%s' % str(it.get('verdict'))[:120])
    assert str(it['answer']).strip(), '真实 ask 应返回非空回答'
    assert it['passed'] is True
