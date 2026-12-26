# -*- coding: utf-8 -*-
"""FB-01 / B09 验收：反馈事件 + 处理单闭环核心（office schema、/api/office 路径）。

覆盖：
1. 显式反馈：run 反馈落库（带快照/版本/模型），缺快照 422，别人的 run 404
2. 显式反馈：消息可见性/归属/非 bot/无快照拒绝/无 run 时从消息正文取快照
3. client_token 幂等
4. 纠错分类 → 处理单（category/target/owner/SLA/due）
5. dedupe_key 并单；已发布旧单再现 → 新单 repeat_of
6. 状态机 new→triaged→assigned→fixing→verified→published、rejected、reopen；非法 409；审计时间线
7. 数据责任人（owner）可处理自己的单、不可改 owner；其他人 403
8. 管理列表筛选 + 我的反馈隔离 + 未登录 401
9. 隐式函数 API（10 类）白名单/去标识/不存正文 + 前端 copy/adopt 接口

跑法： cd server;
      $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_fb01_test';
      py -X utf8 -m pytest tests/office/test_office_feedback.py -q
"""
from __future__ import annotations

import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import feedback_events as FE

ADMIN_UID = 996001
ADMIN_LOGIN = 'fb01_admin'
OWNER_UID = 996011
OWNER_LOGIN = 'fb01_owner'
ALICE_UID = 996101
ALICE_LOGIN = 'fb01_alice'
BOB_UID = 996102
BOB_LOGIN = 'fb01_bob'
CAROL_UID = 996103
CAROL_LOGIN = 'fb01_carol'
ALL_UIDS = (ADMIN_UID, OWNER_UID, ALICE_UID, BOB_UID, CAROL_UID)

DEFAULT_SNAP = {
    'answer_text': '三季度预算执行率 87%，数据截至 12 月 20 日。',
    'citations': [{'doc_id': 1, 'chunk_id': 2, 'heading_path': '预算执行', 'snippet': '执行率'}],
    'route': 'data.query',
    'module': 'secretary',
    'tool_names': ['query_metric'],
    'tool_failures': [],
    'model': 'fb01-test-model',
    'config_version': {'prompt': {'agent_style': 3}},
    'version_captured': 'run_start',
}


class FakeActor:
    type = 'user'

    def __init__(self, username, user_id, role_codes=('user',), is_admin=False):
        self.username = username
        self.user_id = user_id
        self.display_name = username
        self.role_codes = list(role_codes)
        self.is_admin = is_admin
        self.permissions = set()
        self.role_ids = []


def _admin():
    return FakeActor(ADMIN_LOGIN, ADMIN_UID, role_codes=('admin',), is_admin=True)


def _user(login=ALICE_LOGIN, uid=ALICE_UID):
    return FakeActor(login, uid, role_codes=('user',), is_admin=False)


def _q(sql, **params):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), params).mappings().all()


def _exec(sql, **params):
    with chat_engine.begin() as conn:
        res = conn.execute(text(sql), params)
        return res.scalar() if res.returns_rows else None


def _clean():
    with chat_engine.begin() as conn:
        conn.execute(text('TRUNCATE office.feedback_case, office.feedback_event, '
                          'office.eval_case RESTART IDENTITY CASCADE'))
        conn.execute(text('DELETE FROM qa.agent_run WHERE user_id = ANY(:uids)'),
                     {'uids': list(ALL_UIDS)})
        conn.execute(text("DELETE FROM ad_chat.chat_conversation WHERE name LIKE 'FB01%'"))
        conn.execute(text("DELETE FROM office.metric_def WHERE code LIKE 'FB01-%'"))
        conn.execute(text("DELETE FROM office.rule_def WHERE code LIKE 'FB01-%'"))
        conn.execute(text("DELETE FROM base.audit_log WHERE resource_type IN "
                          "('feedback_case', 'feedback_event')"))
        conn.execute(text("DELETE FROM base.app_user WHERE username LIKE 'fb01_%'"))


@pytest.fixture(autouse=True)
def clean_feedback():
    _clean()
    _seed_admin()
    yield
    _clean()


def _seed_admin():
    _exec("INSERT INTO base.app_user (id, username, display_name, status, role, "
          "password_hash) VALUES (:i, :u, :n, 'active', 'admin', '') "
          "ON CONFLICT (id) DO NOTHING",
          i=ADMIN_UID, u=ADMIN_LOGIN, n='FB01 管理员')


@pytest.fixture()
def app():
    from app.core.deps import get_current_actor
    from app.office import admin_feedback_api, api_feedback

    a = FastAPI()
    a.include_router(api_feedback.router, prefix='/api')
    a.include_router(admin_feedback_api.router, prefix='/api')
    holder = {'actor': _user()}
    a.dependency_overrides[get_current_actor] = lambda: holder['actor']
    a.state.holder = holder
    return a


@pytest.fixture()
def client(app):
    return TestClient(app)


def _act(app, actor):
    app.state.holder['actor'] = actor


def _seed_metric(code: str, owner_login: str) -> int:
    row = _exec("INSERT INTO office.metric_def (code, name, category, definition, "
                "owner_login, status, created_by) VALUES (:c, :n, 'budget', '', :o, "
                "'active', 'fb01_test') RETURNING id",
                c=code, n='FB01 指标 ' + code, o=owner_login)
    return int(row)


def _seed_run(user_id, snap=True, *, conversation_id=None, chat_message_id=None,
              model='fb01-test-model') -> str:
    rid = uuid.uuid4()
    if snap is True:
        snap = DEFAULT_SNAP
    snap_json = json.dumps(snap, ensure_ascii=False) if snap is not None else None
    release = uuid.uuid4()
    _exec("INSERT INTO qa.agent_run (id, user_id, model, status, conversation_id, "
          "chat_message_id, intent_code, release_batch_id, answer_snapshot, "
          "context_version) VALUES (:id, :u, :m, 'done', :cid, :mid, 'data.query', :rel, "
          "CAST(:snap AS jsonb), CAST(:ctx AS jsonb))",
          id=str(rid), u=user_id, m=model, cid=conversation_id, mid=chat_message_id,
          rel=str(release), snap=snap_json,
          ctx=json.dumps({'prompt': {'agent_style': 3}}))
    return str(rid)


def _seed_conversation(creator, members, name='FB01-test群'):
    return int(_exec("INSERT INTO ad_chat.chat_conversation (kind, name, creator_login, "
                     "last_seq) VALUES ('group', :n, :c, 1) RETURNING id",
                     n=name, c=creator))


def _add_member(conv_id, login, role='member'):
    _exec("INSERT INTO ad_chat.chat_member (conversation_id, login, name, role) "
          "VALUES (:c, :l, :l, :r) ON CONFLICT DO NOTHING",
          c=conv_id, l=login, r=role)


def _seed_message(conv_id, *, seq=1, sender='secretary', sender_kind='bot',
                  body_text='FB01 旧回答：执行率 85%。', card=None, reply_to_id=None) -> int:
    body = json.dumps({'text': body_text}, ensure_ascii=False) if body_text is not None else '{}'
    card_json = json.dumps(card, ensure_ascii=False) if card is not None else None
    return int(_exec("INSERT INTO ad_chat.chat_message (conversation_id, seq, sender_login, "
                     "sender_kind, kind, body, card_json, reply_to_id) VALUES (:c, :s, :sl, "
                     ":sk, 'text', CAST(:b AS jsonb), CAST(:card AS jsonb), :rid) "
                     "RETURNING id",
                     c=conv_id, s=seq, sl=sender, sk=sender_kind, b=body, card=card_json,
                     rid=reply_to_id))


def _walk_to_published(client, app, case_id):
    _act(app, _admin())
    for status in ('triaged', 'assigned', 'fixing', 'verified', 'published'):
        r = client.patch('/api/office/admin/feedback/cases/%d' % case_id,
                         json={'status': status})
        assert r.status_code == 200, (status, r.text)
    return client.get('/api/office/admin/feedback/cases/%d' % case_id).json()


def _case_of(client, app, run_id, body):
    _act(app, _user())
    r = client.post('/api/office/runs/%s/feedback' % run_id, json=body)
    assert r.status_code == 201, r.text
    return r.json()


# ── 1. 显式 run 反馈 + 快照必填 + 归属 ──────────────────────────────────

def test_explicit_run_feedback_snapshot_required_and_isolation(client, app):
    _act(app, _user())
    rid = _seed_run(ALICE_UID)
    r = client.post('/api/office/runs/%s/feedback' % rid, json={'type': 'useful'})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body['ok'] is True and body['event_id'] > 0
    assert body['case_id'] is None and body['dedupe'] == ''

    ev = _q('SELECT * FROM office.feedback_event WHERE id = :i', i=body['event_id'])[0]
    assert ev['source'] == 'explicit'
    assert ev['signal_type'] == 'useful' and ev['type'] == 'useful'
    assert ev['user_id'] == ALICE_UID and ev['user_login'] == ALICE_LOGIN
    assert str(ev['run_id']) == rid
    assert ev['model'] == 'fb01-test-model' and ev['route_code'] == 'data.query'
    assert ev['release_batch_id'] is not None
    assert ev['answer_snapshot']['answer_text'].startswith('三季度预算执行率')
    assert ev['answer_snapshot']['config_version']['prompt']['agent_style'] == 3
    assert ev['answer_snapshot']['version_captured'] == 'run_start'
    assert ev['processed'] == 'aggregated' and ev['case_id'] is None
    assert ev['actor_ref'] and ev['role_code'] == 'user'

    mine = client.get('/api/office/feedback/mine')
    assert mine.status_code == 200, mine.text
    mb = mine.json()
    assert mb['total'] == 1 and len(mb['events']) == 1
    assert mb['events'][0]['id'] == body['event_id']
    assert mb['events'][0]['source'] == 'explicit'
    assert mb['events'][0]['case_status'] is None

    # 缺快照 → 422，不落事件
    rid2 = _seed_run(ALICE_UID, snap=None)
    before = _q('SELECT count(*) AS n FROM office.feedback_event')[0]['n']
    r2 = client.post('/api/office/runs/%s/feedback' % rid2, json={'type': 'useful'})
    assert r2.status_code == 422
    assert r2.json()['detail']['code'] == 'FEEDBACK_SNAPSHOT_REQUIRED'
    after = _q('SELECT count(*) AS n FROM office.feedback_event')[0]['n']
    assert before == after

    # 别人的 run / 不存在 → 404，不泄露
    rid_b = _seed_run(BOB_UID)
    r3 = client.post('/api/office/runs/%s/feedback' % rid_b, json={'type': 'useful'})
    assert r3.status_code == 404
    assert r3.json()['detail']['code'] == 'FEEDBACK_TARGET_NOT_FOUND'
    r4 = client.post('/api/office/runs/%s/feedback' % uuid.uuid4(), json={'type': 'useful'})
    assert r4.status_code == 404


# ── 2. 消息反馈可见性/归属/非 bot/无 run 快照 ───────────────────────────

def test_message_feedback_visibility_ownership_and_snapshot(client, app):
    cid = _seed_conversation(ALICE_LOGIN, [ALICE_LOGIN, BOB_LOGIN], 'FB01-群消息')
    _add_member(cid, ALICE_LOGIN, 'owner')
    _add_member(cid, BOB_LOGIN)
    mid = _seed_message(cid, body_text='三季度预算执行率 87%。')
    rid = _seed_run(ALICE_UID, conversation_id=cid, chat_message_id=mid)

    _act(app, _user())
    r = client.post('/api/office/messages/%d/feedback' % mid,
                    json={'type': 'useless', 'reason_tags': ['missed'], 'content': '没答到'})
    assert r.status_code == 201, r.text
    ev = _q('SELECT * FROM office.feedback_event WHERE id = :i', i=r.json()['event_id'])[0]
    assert ev['chat_message_id'] == mid and ev['message_id'] == mid
    assert ev['conversation_id'] == cid
    assert str(ev['run_id']) == rid
    assert ev['channel'] == 'im'
    assert ev['answer_snapshot']['answer_text'].startswith('三季度预算执行率')
    assert ev['signal_type'] == 'useless'
    case = _q('SELECT * FROM office.feedback_case WHERE id = :i', i=r.json()['case_id'])[0]
    assert case['category'] == 'answer_quality' and case['target'] == 'eval_ticket'

    # 同群成员但不是 run 本人 → 403
    _act(app, _user(BOB_LOGIN, BOB_UID))
    r_bob = client.post('/api/office/messages/%d/feedback' % mid, json={'type': 'useful'})
    assert r_bob.status_code == 403
    assert r_bob.json()['detail']['code'] == 'FEEDBACK_FORBIDDEN'
    # 非成员 → 404，不泄露
    _act(app, _user(CAROL_LOGIN, CAROL_UID))
    r_carol = client.post('/api/office/messages/%d/feedback' % mid, json={'type': 'useful'})
    assert r_carol.status_code == 404
    # 不存在的消息 → 404
    r_none = client.post('/api/office/messages/99999999/feedback', json={'type': 'useful'})
    assert r_none.status_code == 404

    # 人类消息不能反馈
    _act(app, _user())
    mid_human = _seed_message(cid, seq=2, sender=ALICE_LOGIN, sender_kind='human',
                              body_text='我说的话')
    assert client.post('/api/office/messages/%d/feedback' % mid_human,
                       json={'type': 'useful'}).status_code == 404

    # 无 run 的 bot 消息：快照从消息正文取
    mid_old = _seed_message(cid, seq=3, body_text='旧回答：请查制度。')
    r_old = client.post('/api/office/messages/%d/feedback' % mid_old,
                        json={'type': 'not_found', 'content': '文档里没有'})
    assert r_old.status_code == 201, r_old.text
    ev_old = _q('SELECT * FROM office.feedback_event WHERE id = :i',
                i=r_old.json()['event_id'])[0]
    assert ev_old['answer_snapshot']['answer_text'] == '旧回答：请查制度。'
    assert ev_old['run_id'] is None
    assert _q('SELECT category, target FROM office.feedback_case WHERE id = :i',
              i=r_old.json()['case_id'])[0]['target'] == 'doc'

    # 空消息（无正文/无卡片/无 run）→ 422
    mid_empty = _seed_message(cid, seq=4, body_text=None)
    r_empty = client.post('/api/office/messages/%d/feedback' % mid_empty,
                          json={'type': 'useful'})
    assert r_empty.status_code == 422
    assert r_empty.json()['detail']['code'] == 'FEEDBACK_SNAPSHOT_REQUIRED'


# ── 3. client_token 幂等 ────────────────────────────────────────────────

def test_client_token_idempotency(client, app):
    _act(app, _user())
    rid = _seed_run(ALICE_UID)
    body = {'type': 'useless', 'content': '数字不对', 'reason_tags': ['wrong_number'],
            'client_token': 'fb01-token-1'}
    r1 = client.post('/api/office/runs/%s/feedback' % rid, json=body)
    assert r1.status_code == 201, r1.text
    r2 = client.post('/api/office/runs/%s/feedback' % rid, json=body)
    assert r2.status_code == 200, r2.text
    b1, b2 = r1.json(), r2.json()
    assert b1['event_id'] == b2['event_id']
    assert b2['dedupe'] == 'duplicate'
    assert b1['case_id'] == b2['case_id']
    assert _q('SELECT count(*) AS n FROM office.feedback_event')[0]['n'] == 1


# ── 4. 分类 → 处理单（owner/SLA/due）────────────────────────────────────

def test_correction_classifies_case_with_owner_and_sla(client, app):
    metric_id = _seed_metric('FB01-METRIC-1', OWNER_LOGIN)
    assert metric_id > 0
    _act(app, _user())
    rid = _seed_run(ALICE_UID)
    r = client.post('/api/office/runs/%s/feedback' % rid, json={
        'type': 'correction', 'flavor': 'correct_metric',
        'content': '预算执行率应为已执行/预算，不是去年同期。',
        'target': {'metric_code': 'FB01-METRIC-1'},
        'query': '三季度预算执行率是多少'})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body['case_id'] and body['dedupe'] == 'created'
    assert body['category'] == 'metric_correction'
    assert body['target'] == 'config'
    assert body['owner_login'] == OWNER_LOGIN
    assert body['due_at']

    ev = _q('SELECT * FROM office.feedback_event WHERE id = :i', i=body['event_id'])[0]
    assert ev['type'] == 'correction' and ev['signal_type'] == 'correct_metric'
    assert ev['processed'] == 'case' and ev['case_id'] == body['case_id']
    assert ev['query_text'] == '三季度预算执行率是多少' and len(ev['query_hash']) == 64
    assert ev['dedupe_key']

    case = _q('SELECT * FROM office.feedback_case WHERE id = :i', i=body['case_id'])[0]
    assert case['status'] == 'new'
    assert case['category'] == 'metric_correction' and case['target'] == 'config'
    assert case['owner_login'] == OWNER_LOGIN and case['owner_kind'] == 'metric_owner'
    assert case['priority'] == 'high' and case['sla_hours'] == 8
    assert case['due_at'] is not None
    assert case['reporter_user_id'] == ALICE_UID and case['reporter_login'] == ALICE_LOGIN
    assert case['event_id'] == body['event_id']
    assert case['source_event_ids'] == [body['event_id']]
    assert case['duplicate_count'] == 0
    assert case['target_ref'] == {'metric_code': 'FB01-METRIC-1'}

    mine = client.get('/api/office/feedback/mine').json()
    assert mine['events'][0]['case_status'] == 'new'
    assert mine['events'][0]['case_owner_login'] == OWNER_LOGIN
    assert mine['cases'][0]['id'] == body['case_id']


# ── 5. dedupe 并单 + 已发布重复错误 repeat_of ───────────────────────────

def test_dedupe_merges_and_repeat_after_published(client, app):
    _seed_metric('FB01-METRIC-2', OWNER_LOGIN)
    _act(app, _user())
    rid = _seed_run(ALICE_UID)
    payload = {
        'type': 'correction', 'flavor': 'correct_metric',
        'content': '口径应为执行数/预算数', 'target': {'metric_code': 'FB01-METRIC-2'},
        'query': '预算执行率怎么算'}
    r1 = client.post('/api/office/runs/%s/feedback' % rid, json=payload)
    assert r1.status_code == 201
    r2 = client.post('/api/office/runs/%s/feedback' % rid,
                     json={**payload, 'client_token': 'fb01-dedupe-2'})
    assert r2.status_code == 201, r2.text
    b1, b2 = r1.json(), r2.json()
    assert b2['dedupe'] == 'merged' and b2['case_id'] == b1['case_id']
    assert _q('SELECT count(*) AS n FROM office.feedback_case')[0]['n'] == 1
    case = _q('SELECT * FROM office.feedback_case WHERE id = :i', i=b1['case_id'])[0]
    assert case['duplicate_count'] == 1
    assert sorted(case['source_event_ids']) == sorted([b1['event_id'], b2['event_id']])
    ev2 = _q('SELECT * FROM office.feedback_event WHERE id = :i', i=b2['event_id'])[0]
    assert ev2['processed'] == 'linked' and ev2['case_id'] == b1['case_id']

    # 非法跳转：new → published 必须 409
    _act(app, _admin())
    bad = client.patch('/api/office/admin/feedback/cases/%d' % b1['case_id'],
                       json={'status': 'published'})
    assert bad.status_code == 409
    assert bad.json()['detail']['code'] == 'CASE_STATE'

    # 走到 published
    _walk_to_published(client, app, b1['case_id'])
    _act(app, _user())
    r3 = client.post('/api/office/runs/%s/feedback' % rid,
                     json={**payload, 'client_token': 'fb01-dedupe-3'})
    assert r3.status_code == 201, r3.text
    b3 = r3.json()
    assert b3['dedupe'] == 'created' and b3['case_id'] != b1['case_id']
    new_case = _q('SELECT * FROM office.feedback_case WHERE id = :i', i=b3['case_id'])[0]
    assert new_case['repeat_of'] == b1['case_id']


# ── 6. 状态机 / 时间戳 / 审计时间线 / rejected / reopen ─────────────────

def test_state_machine_timeline_reject_and_reopen(client, app):
    _seed_metric('FB01-METRIC-3', OWNER_LOGIN)
    _act(app, _user())
    rid = _seed_run(ALICE_UID)
    r = client.post('/api/office/runs/%s/feedback' % rid, json={
        'type': 'correction', 'flavor': 'correct_metric', 'content': '口径要改',
        'target': {'metric_code': 'FB01-METRIC-3'}, 'query': '口径问题'})
    case_id = r.json()['case_id']
    _act(app, _admin())
    steps = {}
    for status in ('triaged', 'assigned', 'fixing', 'verified', 'published'):
        resp = client.patch('/api/office/admin/feedback/cases/%d' % case_id,
                            json={'status': status, 'note': 'step ' + status})
        assert resp.status_code == 200, (status, resp.text)
        steps[status] = resp.json()
    assert steps['triaged']['first_triaged_at']
    assert steps['assigned']['assigned_at']
    assert steps['fixing']['fixing_at']
    assert steps['verified']['verified_by'] == ADMIN_LOGIN and steps['verified']['verified_at']
    assert steps['published']['published_by'] == ADMIN_LOGIN and steps['published']['published_at']
    assert steps['published']['status'] == 'published'

    detail = client.get('/api/office/admin/feedback/cases/%d' % case_id).json()
    assert detail['case']['status'] == 'published'
    assert len(detail['events']) == 1
    timeline = detail['timeline']
    assert len(timeline) >= 6
    assert timeline[0]['action'] == 'feedback.case'
    actions = [t['detail'].get('action') for t in timeline]
    assert actions.count('transition') >= 5
    audit_rows = _q("SELECT * FROM base.audit_log WHERE resource_type = 'feedback_case' "
                    "AND resource_id = :i", i=case_id)
    assert len(audit_rows) >= 6

    # published → fixing（回滚 reopen）
    reopened = client.patch('/api/office/admin/feedback/cases/%d' % case_id,
                            json={'status': 'fixing', 'note': '回归失败，重开'})
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()['status'] == 'fixing'
    assert reopened.json()['reopen_count'] == 1

    # 另一个单：rejected 必须写原因；rejected 后不可再迁移
    _act(app, _user())
    rid2 = _seed_run(ALICE_UID)
    c2 = client.post('/api/office/runs/%s/feedback' % rid2, json={
        'type': 'useless', 'content': '没答到要点', 'query': '另一问题'}).json()['case_id']
    _act(app, _admin())
    bad = client.patch('/api/office/admin/feedback/cases/%d' % c2,
                       json={'status': 'rejected'})
    assert bad.status_code == 400
    assert bad.json()['detail']['code'] == 'CASE_REJECT_REASON_REQUIRED'
    ok = client.post('/api/office/admin/feedback/cases/%d/transition' % c2,
                     json={'to': 'rejected', 'reject_reason': '无法复现'})
    assert ok.status_code == 200, ok.text
    assert ok.json()['status'] == 'rejected' and ok.json()['rejected_at']
    again = client.patch('/api/office/admin/feedback/cases/%d' % c2,
                         json={'status': 'triaged'})
    assert again.status_code == 409 and again.json()['detail']['code'] == 'CASE_STATE'


# ── 7. 数据责任人（owner）权限 ──────────────────────────────────────────

def test_owner_can_handle_own_case_others_forbidden(client, app):
    _seed_metric('FB01-METRIC-4', OWNER_LOGIN)
    _act(app, _user())
    rid = _seed_run(ALICE_UID)
    case_id = client.post('/api/office/runs/%s/feedback' % rid, json={
        'type': 'correction', 'flavor': 'correct_metric', 'content': '指标口径',
        'target': {'metric_code': 'FB01-METRIC-4'}, 'query': 'owner 权限'}).json()['case_id']

    _act(app, _admin())
    r = client.patch('/api/office/admin/feedback/cases/%d' % case_id,
                     json={'status': 'triaged'})
    assert r.status_code == 200, r.text

    owner = _user(OWNER_LOGIN, OWNER_UID)
    _act(app, owner)
    listing = client.get('/api/office/admin/feedback/cases')
    assert listing.status_code == 200, listing.text
    lb = listing.json()
    assert lb['total'] == 1 and lb['items'][0]['id'] == case_id
    assert client.get('/api/office/admin/feedback/cases/%d' % case_id).status_code == 200

    # 自己的单可处理：triaged → assigned → fixing
    moved = client.patch('/api/office/admin/feedback/cases/%d' % case_id,
                         json={'status': 'assigned'})
    assert moved.status_code == 200, moved.text
    # 不可改负责人
    reassign = client.patch('/api/office/admin/feedback/cases/%d' % case_id,
                            json={'owner_login': ALICE_LOGIN})
    assert reassign.status_code == 403
    assert reassign.json()['detail']['code'] == 'CASE_FORBIDDEN'
    fixing = client.patch('/api/office/admin/feedback/cases/%d' % case_id,
                          json={'status': 'fixing', 'resolution': {'note': '已修'}})
    assert fixing.status_code == 200 and fixing.json()['status'] == 'fixing'
    assert fixing.json()['resolution'] == {'note': '已修'}

    # 其他人（非管理员、非 owner）→ 403
    other = _user(BOB_LOGIN, BOB_UID)
    _act(app, other)
    assert client.get('/api/office/admin/feedback/cases').status_code == 403
    assert client.get('/api/office/admin/feedback/cases/%d' % case_id).status_code == 403
    assert client.patch('/api/office/admin/feedback/cases/%d' % case_id,
                        json={'status': 'verified'}).status_code == 403


# ── 8. 管理列表筛选 + mine 隔离 + 401 ───────────────────────────────────

def test_admin_list_filters_mine_isolation_and_auth(client, app):
    _act(app, _user())
    rid_a = _seed_run(ALICE_UID)
    ra = client.post('/api/office/runs/%s/feedback' % rid_a, json={
        'type': 'not_found', 'content': '制度文件里没有', 'query': '差旅报销标准'}).json()
    _act(app, _user(BOB_LOGIN, BOB_UID))
    rid_b = _seed_run(BOB_UID)
    rb_b = client.post('/api/office/runs/%s/feedback' % rid_b, json={
        'type': 'useless', 'content': '没答到', 'query': '其他问题'}).json()

    # mine 只看到自己
    _act(app, _user())
    mine_a = client.get('/api/office/feedback/mine').json()
    assert [e['id'] for e in mine_a['events']] == [ra['event_id']]
    assert [c['id'] for c in mine_a['cases']] == [ra['case_id']]
    _act(app, _user(BOB_LOGIN, BOB_UID))
    mine_b = client.get('/api/office/feedback/mine').json()
    assert [e['id'] for e in mine_b['events']] == [rb_b['event_id']]
    assert all(e['user_id'] == BOB_UID for e in mine_b['events'])

    # 管理员看全部 + 筛选
    _act(app, _admin())
    all_cases = client.get('/api/office/admin/feedback/cases').json()
    assert all_cases['total'] == 2
    by_cat = client.get('/api/office/admin/feedback/cases',
                        params={'category': 'missing_doc'}).json()
    assert by_cat['total'] == 1 and by_cat['items'][0]['id'] == ra['case_id']
    assigned = client.patch('/api/office/admin/feedback/cases/%d' % ra['case_id'],
                            json={'owner_login': OWNER_LOGIN})
    assert assigned.status_code == 200, assigned.text
    by_owner = client.get('/api/office/admin/feedback/cases',
                          params={'owner': OWNER_LOGIN}).json()
    assert by_owner['total'] == 1 and by_owner['items'][0]['id'] == ra['case_id']
    reclass = client.patch('/api/office/admin/feedback/cases/%d' % ra['case_id'],
                           json={'category': 'config_gap', 'target': 'config',
                                 'priority': 'low'})
    assert reclass.status_code == 200, reclass.text
    assert reclass.json()['category'] == 'config_gap'
    assert reclass.json()['target'] == 'config' and reclass.json()['priority'] == 'low'
    by_reporter = client.get('/api/office/admin/feedback/cases',
                             params={'q': BOB_LOGIN}).json()
    assert by_reporter['total'] == 1 and by_reporter['items'][0]['id'] == rb_b['case_id']
    # overdue 过滤
    _exec("UPDATE office.feedback_case SET due_at = now() - interval '2 hours' WHERE id = :i",
          i=ra['case_id'])
    overdue = client.get('/api/office/admin/feedback/cases', params={'overdue': '1'}).json()
    assert overdue['total'] == 1 and overdue['items'][0]['id'] == ra['case_id']
    assert overdue['items'][0]['overdue'] is True
    # 分页
    page = client.get('/api/office/admin/feedback/cases',
                      params={'limit': 1, 'offset': 1}).json()
    assert page['total'] == 2 and len(page['items']) == 1

    # 未登录 401（不带依赖覆盖）
    from app.core.deps import get_current_actor

    _act(app, _admin())
    saved = app.dependency_overrides.pop(get_current_actor)
    raw = TestClient(app)
    try:
        assert raw.get('/api/office/feedback/mine').status_code == 401
        assert raw.get('/api/office/admin/feedback/cases').status_code == 401
        assert raw.post('/api/office/runs/%s/feedback' % rid_a,
                        json={'type': 'useful'}).status_code == 401
    finally:
        app.dependency_overrides[get_current_actor] = saved


# ── 9. 隐式函数 API + 前端 copy/adopt ───────────────────────────────────

def test_implicit_function_api_whitelist_and_frontend_copy_adopt(client, app):
    rid = _seed_run(ALICE_UID)
    alice = _user()
    r = FE.record_draft_edited(
        alice, run_id=rid, target_type='draft', target_id='5',
        payload={'draft_id': 5, 'field_names': ['title', 'due'], 'text': '机密正文',
                 'answer_text': '不该存', 'nested': {'x': 1}},
        query_text='我的手机号13800138000', context={
            'route': 'task.draft', 'tool_names': ['tool_a'],
            'answer_text': '不该存', 'citations': [{'doc_id': 1}]})
    assert r['event_id'] > 0
    ev = _q('SELECT * FROM office.feedback_event WHERE id = :i', i=r['event_id'])[0]
    assert ev['source'] == 'implicit' and ev['signal_type'] == 'draft_edited'
    assert ev['user_id'] == ALICE_UID
    assert ev['actor_ref'] and len(ev['actor_ref']) == 64 and ev['actor_ref'] != str(ALICE_UID)
    assert ev['query_text'] == '' and len(ev['query_hash']) == 64
    assert ev['answer_snapshot'].get('route') == 'task.draft'
    assert ev['answer_snapshot'].get('tool_names') == ['tool_a']
    assert 'answer_text' not in ev['answer_snapshot']
    assert 'citations' not in ev['answer_snapshot']
    assert ev['payload'].get('draft_id') == 5
    assert ev['payload'].get('field_names') == ['title', 'due']
    assert 'text' not in ev['payload'] and 'answer_text' not in ev['payload']
    assert 'nested' not in ev['payload']
    assert ev['processed'] == 'aggregated'
    assert ev['route_code'] == 'data.query'  # 从 run 元数据补的

    # 10 类隐式信号函数都能写
    wrappers = {
        'reask': FE.record_reask, 'rephrase': FE.record_rephrase,
        'cancel': FE.record_cancel, 'abandon': FE.record_abandon,
        'adopt': FE.record_adopt, 'copy': FE.record_copy,
        'tool_failed': FE.record_tool_failed, 'no_result': FE.record_no_result,
        'repeat_question': FE.record_repeat_question,
    }
    for signal, func in wrappers.items():
        out = func(alice, payload={'count': 1, 'tool_name': 'tool_a'},
                   query_text='13800138000')
        row = _q('SELECT source, signal_type, query_text, payload FROM office.feedback_event '
                 'WHERE id = :i', i=out['event_id'])[0]
        assert row['source'] == 'implicit' and row['signal_type'] == signal
        assert row['query_text'] == ''
        assert row['payload'].get('count') == 1

    # 前端只允许 copy/adopt，且目标必须属于自己
    _act(app, alice)
    copy = client.post('/api/office/feedback/implicit',
                       json={'signal_type': 'copy', 'run_id': rid,
                             'client_token': 'fb01-copy-1'})
    assert copy.status_code == 201, copy.text
    dup = client.post('/api/office/feedback/implicit',
                      json={'signal_type': 'copy', 'run_id': rid,
                            'client_token': 'fb01-copy-1'})
    assert dup.status_code == 200 and dup.json()['dedupe'] == 'duplicate'
    not_allowed = client.post('/api/office/feedback/implicit',
                              json={'signal_type': 'reask', 'run_id': rid})
    assert not_allowed.status_code == 400
    assert not_allowed.json()['detail']['code'] == 'FEEDBACK_SIGNAL_NOT_ALLOWED'
    no_target = client.post('/api/office/feedback/implicit', json={'signal_type': 'copy'})
    assert no_target.status_code == 400
    assert no_target.json()['detail']['code'] == 'FEEDBACK_TARGET_REQUIRED'
    rid_bob = _seed_run(BOB_UID)
    other = client.post('/api/office/feedback/implicit',
                        json={'signal_type': 'copy', 'run_id': rid_bob})
    assert other.status_code == 404

    # /mine 不含隐式事件
    mine = client.get('/api/office/feedback/mine').json()
    assert mine['total'] == 0 and mine['events'] == []


# ── 10. 参数校验 ────────────────────────────────────────────────────────

def test_type_validation_and_bad_channel(client, app):
    _act(app, _user())
    rid = _seed_run(ALICE_UID)
    bad_type = client.post('/api/office/runs/%s/feedback' % rid,
                           json={'type': 'remember_preference'})
    assert bad_type.status_code == 400
    assert bad_type.json()['detail']['code'] == 'FEEDBACK_TYPE_INVALID'
    bad_channel = client.post('/api/office/runs/%s/feedback' % rid,
                              json={'type': 'useful', 'channel': 'weird'})
    assert bad_channel.status_code == 400
    assert bad_channel.json()['detail']['code'] == 'FEEDBACK_BAD_CHANNEL'
    assert _q('SELECT count(*) AS n FROM office.feedback_event')[0]['n'] == 0
