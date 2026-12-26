# -*- coding: utf-8 -*-
"""FB-02 验收：纠错候选 → 新版本 → config_change 发布/回滚 → 通知/评测题/组织标准/度量。

跑法： cd server;
      $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_fb02_test';
      py -X utf8 -m pytest tests/office/test_office_feedback_publish.py -q
"""
from __future__ import annotations

import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import config as office_config
from app.office import feedback_events as FE
from app.office import org_memory

ADMIN_UID, ADMIN = 997001, 'fb02_admin'
ADMIN2_UID, ADMIN2 = 997002, 'fb02_admin2'
OWNER_UID, OWNER = 997011, 'fb02_owner'
ALICE_UID, ALICE = 997101, 'fb02_alice'
BOB_UID, BOB = 997102, 'fb02_bob'
ALL_UIDS = (ADMIN_UID, ADMIN2_UID, OWNER_UID, ALICE_UID, BOB_UID)

SNAP = {
    'answer_text': '旧回答：执行率 87%。',
    'citations': [{'doc_id': 1, 'chunk_id': 2}],
    'route': 'data.query', 'module': 'secretary', 'tool_names': ['query_metric'],
    'model': 'fb02-model',
    'config_version': {'prompt': {'agent_style': 1}, 'metric': {'FB02-METRIC-A': '1'}},
    'version_captured': 'run_start',
}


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


def _admin(name=ADMIN, uid=ADMIN_UID):
    return FakeActor(name, uid, admin=True)


def _user(name=ALICE, uid=ALICE_UID):
    return FakeActor(name, uid, admin=False)


def _q(sql, **p):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), p).mappings().all()


def _exec(sql, **p):
    with chat_engine.begin() as conn:
        res = conn.execute(text(sql), p)
        return res.scalar() if res.returns_rows else None


def _clean():
    with chat_engine.begin() as conn:
        conn.execute(text('TRUNCATE office.feedback_case, office.feedback_event, '
                          'office.correction_candidate, office.eval_case, '
                          'office.config_change RESTART IDENTITY CASCADE'))
        conn.execute(text('DELETE FROM office.cfg_active'))
        conn.execute(text('DELETE FROM office.cfg_release'))
        conn.execute(text(
            "DELETE FROM office.org_memory WHERE created_by LIKE 'fb02_%' "
            "OR published_by LIKE 'fb02_%' OR text LIKE 'FB02%'"))
        conn.execute(text('DELETE FROM qa.agent_run WHERE user_id = ANY(:u)'),
                     {'u': list(ALL_UIDS)})
        conn.execute(text('DELETE FROM qa.agent_session WHERE user_id = ANY(:u)'),
                     {'u': list(ALL_UIDS)})
        conn.execute(text("DELETE FROM ad_chat.chat_conversation "
                          "WHERE creator_login LIKE 'fb02_%' OR name LIKE 'FB02%'"))
        conn.execute(text("DELETE FROM kb.document_chunk WHERE doc_id IN "
                          "(SELECT id FROM kb.document WHERE filename LIKE 'FB02%')"))
        conn.execute(text("DELETE FROM kb.document WHERE filename LIKE 'FB02%'"))
        conn.execute(text("DELETE FROM kb.knowledge_base WHERE name LIKE 'FB02%'"))
        conn.execute(text("DELETE FROM office.ds_object_map WHERE source_value LIKE "
                          "'FB02%' OR canonical_name LIKE 'FB02%'"))
        conn.execute(text("DELETE FROM office.metric_def WHERE code LIKE 'FB02%'"))
        conn.execute(text("DELETE FROM office.rule_def WHERE code LIKE 'FB02%'"))
        conn.execute(text("DELETE FROM office.intent_rule WHERE code LIKE 'FB02%'"))
        conn.execute(text("DELETE FROM office.tool_def WHERE action_id LIKE 'fb02.%'"))
        conn.execute(text("DELETE FROM cfg.prompt_text WHERE k = 'agent_style'"))
        conn.execute(text("DELETE FROM base.app_user WHERE username LIKE 'fb02_%'"))
        conn.execute(text(
            "DELETE FROM base.audit_log WHERE resource_type IN "
            "('feedback_case','feedback_event','office_correction_candidate',"
            "'config_change','office_org_memory','office_eval_case') "
            "OR action IN ('config.publish','config.rollback','config.change',"
            "'feedback.event','feedback.case','feedback.correction',"
            "'org_memory.submit','org_memory.update','org_memory.publish',"
            "'org_memory.retire','org_memory.rollback','eval_case.approve',"
            "'eval_case.create')"))
    # 本票 tool 发布用例会调 tools.load_published()；清完后把代码侧内置工具装回 registry，
    # 避免污染同进程后续 RUN-01 等用例（假数据里没有内置工具行）。
    try:
        from app.office import tools as office_tools
        office_tools.restore_code_builtins()
    except Exception:                                       # noqa: BLE001
        pass


@pytest.fixture(autouse=True)
def clean_data():
    _clean()
    for uid, login, role in ((ADMIN_UID, ADMIN, 'admin'), (ADMIN2_UID, ADMIN2, 'admin'),
                             (OWNER_UID, OWNER, 'user'), (ALICE_UID, ALICE, 'user'),
                             (BOB_UID, BOB, 'user')):
        _exec("INSERT INTO base.app_user (id, username, display_name, status, role, "
              "password_hash) VALUES (:i, :u, :n, 'active', :r, '') "
              "ON CONFLICT (id) DO NOTHING", i=uid, u=login, n=login, r=role)
    yield
    _clean()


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


def _seed_run(user_id=ALICE_UID, snap=True) -> str:
    rid = uuid.uuid4()
    snap_json = json.dumps(SNAP if snap is True else snap, ensure_ascii=False) \
        if snap is not None else None
    _exec("INSERT INTO qa.agent_run (id, user_id, model, status, intent_code, "
          "release_batch_id, answer_snapshot, context_version) "
          "VALUES (:id, :u, 'fb02-model', 'done', 'data.query', :rel, CAST(:s AS jsonb), "
          "CAST(:ctx AS jsonb))",
          id=str(rid), u=user_id, rel=str(uuid.uuid4()), s=snap_json,
          ctx=json.dumps({'prompt': {'agent_style': 1}}))
    return str(rid)


def _seed_metric(code='FB02-METRIC-A', owner=OWNER, formula='sum(a)'):
    did = _exec("INSERT INTO office.metric_def (code, name, category, definition, "
                "owner_login, status, created_by) VALUES (:c, :n, 'budget', '旧定义', "
                ":o, 'active', 'fb02_test') RETURNING id",
                c=code, n='FB02 指标 ' + code, o=owner)
    vid = _exec("INSERT INTO office.metric_version (metric_id, version_no, status, formula, "
                "owner_login, confirmed_by, confirmed_at, published_by, published_at, "
                "change_note) VALUES (:m, 1, 'published', :f, :o, 'fb02_test', now(), "
                "'fb02_test', now(), 'initial') RETURNING id",
                m=int(did), f=formula, o=owner)
    _exec("UPDATE office.metric_def SET current_version_id = :v WHERE id = :m",
          v=int(vid), m=int(did))
    return int(did), int(vid)


def _seed_rule(code='FB02-RULE-A', owner=OWNER):
    rid = _exec("INSERT INTO office.rule_def (code, name, kind, owner_login, status) "
                "VALUES (:c, :n, 'prescreen', :o, 'active') RETURNING id",
                c=code, n='FB02 规则 ' + code, o=owner)
    vid = _exec("INSERT INTO office.rule_version (rule_id, version_no, status, condition, "
                "threshold, severity, message_template, suggestion, owner_login, "
                "confirmed_by, confirmed_at, published_by, published_at, change_note) "
                "VALUES (:r, 1, 'published', '{}'::jsonb, '{\"max\": 10}'::jsonb, 'warn', "
                "'旧消息', '', :o, 'fb02_test', now(), 'fb02_test', now(), 'initial') "
                "RETURNING id", r=int(rid), o=owner)
    _exec("UPDATE office.rule_def SET current_version_id = :v WHERE id = :r",
          v=int(vid), r=int(rid))
    return int(rid), int(vid)


def _seed_doc():
    kb = _exec("INSERT INTO kb.knowledge_base (name, embedding_model, embedding_dim, "
               "chunk_size, chunk_overlap, status, qa_enabled) VALUES ('FB02-KB', 'bge', "
               "1024, 500, 50, 'active', true) RETURNING id")
    doc = _exec("INSERT INTO kb.document (kb_id, version_no, is_active, filename, file_ext, "
                "file_size, storage_path, content_hash, parse_status, has_conflict, "
                "chunk_count, visibility, doc_type, tags) VALUES (:kb, 1, true, "
                "'FB02-doc.txt', 'txt', 10, '/tmp/fb02.txt', 'fb02hash', 'done', false, 1, "
                "'private', 'doc', ARRAY[]::varchar[]) RETURNING id", kb=int(kb))
    _exec("INSERT INTO kb.document_chunk (doc_id, kb_id, chunk_index, content, heading_path, "
          "embedding_model, embedding, tags, is_retrievable) VALUES (:d, :kb, 0, '旧内容', "
          "'', 'bge', NULL, ARRAY[]::varchar[], true)", d=int(doc), kb=int(kb))
    return int(doc), int(kb)


def _correction_feedback(client, app, rid, metric_code='FB02-METRIC-A', query='预算执行率怎么算'):
    _act(app, _user())
    r = client.post('/api/office/runs/%s/feedback' % rid, json={
        'type': 'correction', 'flavor': 'correct_metric', 'content': '口径应改为 sum(a)',
        'target': {'metric_code': metric_code}, 'query': query})
    assert r.status_code == 201, r.text
    body = r.json()
    rows = _q('SELECT * FROM office.correction_candidate WHERE case_id = :c',
              c=body['case_id'])
    assert rows, '纠错类反馈应自动生成纠错候选草稿'
    return body['case_id'], rows[0]


def _approve_candidate(client, app, corr_id, proposer=None, reviewer=None):
    if proposer is not None:
        _act(app, proposer)
        r = client.post('/api/office/admin/feedback/corrections/%d/submit' % corr_id)
        assert r.status_code == 200, r.text
    _act(app, reviewer or _admin())
    r = client.post('/api/office/admin/feedback/corrections/%d/review' % corr_id,
                    json={'decision': 'approve'})
    assert r.status_code == 200, r.text
    assert r.json()['status'] == 'approved'
    return r.json()


def _notification_texts(login):
    rows = _q("SELECT m.body, m.kind FROM ad_chat.chat_message m JOIN ad_chat.chat_member mem "
              "ON mem.conversation_id = m.conversation_id WHERE mem.login = :l "
              "AND m.sender_login = 'secretary' ORDER BY m.id DESC", l=login)
    return [str((r['body'] or {}).get('text') or '') for r in rows]


# ── 1. 自动候选 + 评测题 ─────────────────────────────────────────────────

def test_auto_candidate_and_eval_case_from_feedback(client, app):
    did, vid = _seed_metric()
    rid = _seed_run()
    case_id, cand = _correction_feedback(client, app, rid)
    assert cand['status'] == 'draft' and cand['target_type'] == 'metric'
    assert cand['target_code'] == 'FB02-METRIC-A'
    assert cand['base_version'] == '1'
    assert cand['proposed_by'] == ALICE
    before = cand['before_snapshot']
    assert before['version']['formula'] == 'sum(a)'
    assert before['def']['code'] == 'FB02-METRIC-A'

    ev = _q('SELECT * FROM office.eval_case WHERE case_id = :c', c=case_id)
    assert len(ev) == 1
    ev = ev[0]
    assert ev['question'] == '预算执行率怎么算'
    assert ev['correction_id'] == cand['id']
    assert ev['source_feedback_case_id'] == case_id
    assert ev['context']['route'] == 'data.query'
    assert ev['expect']['judge'] in ('human', 'substring', 'metric')
    assert ev['status'] == 'new'

    # 差评（useless）也沉淀评测题（无纠错候选）
    _act(app, _user())
    rid2 = _seed_run()
    r2 = client.post('/api/office/runs/%s/feedback' % rid2, json={
        'type': 'useless', 'content': '没答到要点', 'query': '差评问题是什么'})
    assert r2.status_code == 201, r2.text
    case2 = r2.json()['case_id']
    ev2 = _q('SELECT * FROM office.eval_case WHERE case_id = :c', c=case2)
    assert len(ev2) == 1 and ev2[0]['question'] == '差评问题是什么'
    assert ev2[0]['correction_id'] is None and ev2[0]['expect']['judge'] == 'human'


# ── 2. 候选审核权限/四眼/驳回 ───────────────────────────────────────────

def test_correction_review_permissions_and_four_eyes(client, app):
    _seed_metric()
    rid = _seed_run()
    case_id, cand = _correction_feedback(client, app, rid)
    cid = cand['id']

    _act(app, _user())
    r = client.post('/api/office/admin/feedback/corrections/%d/submit' % cid)
    assert r.status_code == 200 and r.json()['status'] == 'submitted'

    _act(app, _user(BOB, BOB_UID))
    r = client.post('/api/office/admin/feedback/corrections/%d/review' % cid,
                    json={'decision': 'approve'})
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'FUNCTION_FORBIDDEN'

    # 管理员审核（不是提交人）→ approved
    _act(app, _admin())
    r = client.post('/api/office/admin/feedback/corrections/%d/review' % cid,
                    json={'decision': 'approve', 'note': 'ok'})
    assert r.status_code == 200, r.text
    assert r.json()['status'] == 'approved'
    assert r.json()['reviewed_by'] == ADMIN

    # 管理员自己提交的候选，不能自己审（四眼）
    _act(app, _admin())
    r = client.post('/api/office/admin/feedback/cases/%d/corrections' % case_id, json={
        'target_type': 'metric', 'target_code': 'FB02-METRIC-A',
        'after_snapshot': {'formula': 'sum(b)'}})
    assert r.status_code == 201, r.text
    cid2 = r.json()['id']
    assert client.post('/api/office/admin/feedback/corrections/%d/submit'
                       % cid2).status_code == 200
    r = client.post('/api/office/admin/feedback/corrections/%d/review' % cid2,
                    json={'decision': 'approve'})
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'CORRECTION_FOUR_EYES'
    _act(app, _admin(ADMIN2, ADMIN2_UID))
    r = client.post('/api/office/admin/feedback/corrections/%d/review' % cid2,
                    json={'decision': 'approve'})
    assert r.status_code == 200 and r.json()['status'] == 'approved'

    # 驳回路径
    _act(app, _admin())
    r = client.post('/api/office/admin/feedback/cases/%d/corrections' % case_id, json={
        'target_type': 'metric', 'target_code': 'FB02-METRIC-A',
        'after_snapshot': {'formula': 'sum(c)'}})
    cid3 = r.json()['id']
    client.post('/api/office/admin/feedback/corrections/%d/submit' % cid3)
    _act(app, _admin(ADMIN2, ADMIN2_UID))
    rej = client.post('/api/office/admin/feedback/corrections/%d/review' % cid3,
                      json={'decision': 'reject', 'note': '口径不对'})
    assert rej.status_code == 200 and rej.json()['status'] == 'rejected'
    _act(app, _admin())
    bad = client.post('/api/office/admin/feedback/corrections/%d/publish' % cid3)
    assert bad.status_code == 409 and bad.json()['detail']['code'] == 'CORRECTION_STATE'


# ── 3. 口径发布 / 回滚 / 旧回答不动 / 通知 ──────────────────────────────

def test_metric_publish_rollback_old_answer_and_notify(client, app):
    did, vid = _seed_metric()
    # 先发一版初始配置（B1），给回滚提供旧 cfg 快照
    init = office_config.publish_domains_detail(['metrics', 'data_access'], _admin(),
                                                note='FB02 init')
    b1 = init['batch_id']
    assert b1
    b1_metrics = {r['domain']: r['release_id'] for r in init['releases']}['metrics']

    rid = _seed_run()
    case_id, cand = _correction_feedback(client, app, rid)
    cid = cand['id']
    _act(app, _user())
    p = client.patch('/api/office/admin/feedback/corrections/%d' % cid, json={
        'after_snapshot': {'formula': 'sum(new_value)', 'change_note': '新口径'}})
    assert p.status_code == 200, p.text
    _act(app, _user())
    assert client.post('/api/office/admin/feedback/corrections/%d/submit'
                       % cid).status_code == 200
    _act(app, _admin())
    rv = client.post('/api/office/admin/feedback/corrections/%d/review' % cid,
                     json={'decision': 'approve'})
    assert rv.status_code == 200
    pub = client.post('/api/office/admin/feedback/corrections/%d/publish' % cid, json={
        'passed': True, 'eval_result': {'passed': True, 'target_pass': True},
        'eval_run_id': 123, 'summary': '口径修复'})
    assert pub.status_code == 200, pub.text
    body = pub.json()
    change_id = body['config_change_id']
    assert body['config_change']['status'] == 'published'
    assert body['config_change']['from_version'] == '1'
    assert body['config_change']['to_version'] == '2'
    assert body['config_change']['eval_result']['passed'] is True
    assert body['publish']['batch_id']

    # 新版本生效，旧版本保留
    vs = _q('SELECT * FROM office.metric_version WHERE metric_id = :m ORDER BY version_no',
            m=did)
    assert [(x['version_no'], x['status']) for x in vs] == [(1, 'retired'), (2, 'published')]
    assert vs[1]['formula'] == 'sum(new_value)'
    assert _q('SELECT current_version_id FROM office.metric_def WHERE id = :m',
              m=did)[0]['current_version_id'] == vs[1]['id']
    active = _q("SELECT * FROM office.cfg_active WHERE domain = 'metrics'")[0]
    assert active['release_id'] != b1_metrics
    snap = office_config.current('metrics')
    items = snap.get('metrics') or []
    assert any(i['def']['code'] == 'FB02-METRIC-A' and i['version']['formula'] == 'sum(new_value)'
               for i in items)

    # 候选/处理单/审计/通知
    assert _q('SELECT status FROM office.correction_candidate WHERE id = :i',
              i=cid)[0]['status'] == 'published'
    case = _q('SELECT * FROM office.feedback_case WHERE id = :i', i=case_id)[0]
    assert case['status'] == 'published' and case['notified_at'] is not None
    assert case['published_by'] == ADMIN
    assert 'config_change_ids' in (case['resolution'] or {})
    ev = _q('SELECT answer_snapshot FROM office.feedback_event WHERE case_id = :c',
            c=case_id)[0]
    assert ev['answer_snapshot']['answer_text'].startswith('旧回答')
    assert _q('SELECT answer_snapshot FROM qa.agent_run WHERE id = :r',
              r=rid)[0]['answer_snapshot']['answer_text'].startswith('旧回答')
    assert any('已发布' in t for t in _notification_texts(ALICE))
    audit = _q("SELECT * FROM base.audit_log WHERE action = 'config.publish' "
               "AND resource_type = 'config_change' AND resource_id = :i", i=change_id)
    assert len(audit) == 1
    assert _q("SELECT count(*) AS n FROM base.audit_log WHERE action = 'feedback.correction' "
              "AND resource_id = :i", i=cid)[0]['n'] >= 1

    # 回滚：生效版本切回 v1，cfg_active 指回 B1 的 release，旧回答不变
    _act(app, _admin())
    rb = client.post('/api/office/config-changes/%d/rollback' % change_id,
                     json={'reason': '新口径报错'})
    assert rb.status_code == 200, rb.text
    rb_body = rb.json()
    assert rb_body['rollback_change']['rollback_of'] == change_id
    assert rb_body['rollback_change']['status'] == 'published'
    assert rb_body['original_change']['status'] == 'rolled_back'
    assert rb_body['original_change']['rolled_back_by'] == rb_body['rollback_change']['id']
    assert rb_body['cfg']['method'] == 'rollback_release'
    assert _q('SELECT current_version_id FROM office.metric_def WHERE id = :m',
              m=did)[0]['current_version_id'] == vid
    restored = _q('SELECT status FROM office.metric_version WHERE id = :v', v=vid)[0]
    assert restored['status'] == 'published'
    assert _q('SELECT status FROM office.metric_version WHERE id = :v',
              v=vs[1]['id'])[0]['status'] == 'retired'
    active2 = _q("SELECT * FROM office.cfg_active WHERE domain = 'metrics'")[0]
    assert active2['release_id'] == b1_metrics
    snap2 = office_config.current('metrics')
    assert any(i['def']['code'] == 'FB02-METRIC-A' and i['version']['formula'] == 'sum(a)'
               for i in (snap2.get('metrics') or []))
    case2 = _q('SELECT * FROM office.feedback_case WHERE id = :i', i=case_id)[0]
    assert case2['status'] == 'fixing' and case2['reopen_count'] == 1
    assert any('回滚' in t for t in _notification_texts(ALICE))
    assert _q("SELECT count(*) AS n FROM base.audit_log WHERE action = 'config.rollback' "
              "AND resource_type = 'config_change' AND resource_id = :i",
              i=rb_body['rollback_change']['id'])[0]['n'] == 1
    assert _q('SELECT answer_snapshot FROM qa.agent_run WHERE id = :r',
              r=rid)[0]['answer_snapshot']['answer_text'].startswith('旧回答')


# ── 4. config_change 状态机 / rejected / 评测不通过 ─────────────────────

def test_config_change_state_machine_and_eval_gate(client, app):
    _seed_metric()
    rid = _seed_run()
    case_id, cand = _correction_feedback(client, app, rid)
    _approve_candidate(client, app, cand['id'], proposer=_user(), reviewer=_admin())
    _act(app, _admin())
    r = client.post('/api/office/admin/feedback/corrections/%d/publish' % cand['id'])
    # 无自动回归 → evaluated(gate=not_run) 允许人工批准发布
    assert r.status_code == 200, r.text

    # 再建一个手工 config_change 走状态机
    _act(app, _user())
    case2 = client.post('/api/office/runs/%s/feedback' % _seed_run(), json={
        'type': 'useless', 'content': '格式差', 'query': '格式问题'}).json()['case_id']
    _act(app, _admin())
    r = client.post('/api/office/admin/feedback/cases/%d/corrections' % case2, json={
        'target_type': 'metric', 'target_code': 'FB02-METRIC-A',
        'after_snapshot': {'formula': 'sum(z)'}})
    cid2 = r.json()['id']
    client.post('/api/office/admin/feedback/corrections/%d/submit' % cid2)
    _act(app, _admin(ADMIN2, ADMIN2_UID))
    client.post('/api/office/admin/feedback/corrections/%d/review' % cid2,
                json={'decision': 'approve'})
    _act(app, _admin())
    r = client.post('/api/office/config-changes', json={'correction_id': cid2})
    assert r.status_code == 201, r.text
    ch = r.json()['id']
    assert r.json()['status'] == 'draft'

    # 非法迁移
    assert client.post('/api/office/config-changes/%d/publish' % ch).status_code == 409
    assert client.post('/api/office/config-changes/%d/approve' % ch).status_code == 409
    ev = client.post('/api/office/config-changes/%d/evaluate' % ch)
    assert ev.status_code == 200 and ev.json()['status'] == 'evaluated'
    assert ev.json()['eval_result']['gate'] == 'not_run'
    assert client.post('/api/office/config-changes/%d/evaluate' % ch).status_code == 409
    ap = client.post('/api/office/config-changes/%d/approve' % ch)
    assert ap.status_code == 200 and ap.json()['status'] == 'approved'
    rj = client.post('/api/office/config-changes/%d/reject' % ch,
                     json={'reason': '暂不发布'})
    assert rj.status_code == 200 and rj.json()['status'] == 'rejected'
    assert client.post('/api/office/config-changes/%d/publish' % ch).status_code == 409
    assert client.post('/api/office/config-changes/%d/reject' % ch).status_code == 409

    # 评测 passed=false 阻止批准
    r = client.post('/api/office/admin/feedback/cases/%d/corrections' % case2, json={
        'target_type': 'metric', 'target_code': 'FB02-METRIC-A',
        'after_snapshot': {'formula': 'sum(y)'}})
    cid3 = r.json()['id']
    client.post('/api/office/admin/feedback/corrections/%d/submit' % cid3)
    _act(app, _admin(ADMIN2, ADMIN2_UID))
    client.post('/api/office/admin/feedback/corrections/%d/review' % cid3,
                json={'decision': 'approve'})
    _act(app, _admin())
    ch3 = client.post('/api/office/config-changes',
                      json={'correction_id': cid3}).json()['id']
    ev3 = client.post('/api/office/config-changes/%d/evaluate' % ch3,
                      json={'passed': False, 'eval_result': {'checked': 1}})
    assert ev3.status_code == 200
    bad = client.post('/api/office/config-changes/%d/approve' % ch3)
    assert bad.status_code == 409 and bad.json()['detail']['code'] == 'CONFIG_EVAL_FAILED'


# ── 5. 规则 / prompt / mapping / intent_rule / tool / doc ───────────────

def _manual_candidate(client, app, case_id, target_type, target_code, after):
    _act(app, _admin())
    r = client.post('/api/office/admin/feedback/cases/%d/corrections' % case_id, json={
        'target_type': target_type, 'target_code': target_code,
        'after_snapshot': after})
    assert r.status_code == 201, r.text
    cid = r.json()['id']
    assert client.post('/api/office/admin/feedback/corrections/%d/submit'
                       % cid).status_code == 200
    _act(app, _admin(ADMIN2, ADMIN2_UID))
    rv = client.post('/api/office/admin/feedback/corrections/%d/review' % cid,
                     json={'decision': 'approve'})
    assert rv.status_code == 200, rv.text
    _act(app, _admin())
    return cid


def _new_case_id(client, app, query='若干问题'):
    _act(app, _user())
    r = client.post('/api/office/runs/%s/feedback' % _seed_run(), json={
        'type': 'useless', 'content': '没答到', 'query': query})
    assert r.status_code == 201, r.text
    return r.json()['case_id']


def test_rule_prompt_mapping_intent_tool_doc_publish_and_rollback(client, app):
    case_id = _new_case_id(client, app, '多目标问题')

    # 规则
    rule_id, rule_v1 = _seed_rule()
    cid = _manual_candidate(client, app, case_id, 'rule', 'FB02-RULE-A', {
        'threshold': {'max': 5}, 'message_template': '新消息'})
    pub = client.post('/api/office/admin/feedback/corrections/%d/publish' % cid,
                      json={'passed': True})
    assert pub.status_code == 200, pub.text
    ch = pub.json()['config_change_id']
    rv = _q('SELECT * FROM office.rule_version WHERE rule_id = :r ORDER BY version_no',
            r=rule_id)
    assert [(x['version_no'], x['status']) for x in rv] == [(1, 'retired'), (2, 'published')]
    assert rv[1]['message_template'] == '新消息'
    assert _q('SELECT current_version_id FROM office.rule_def WHERE id = :r',
              r=rule_id)[0]['current_version_id'] == rv[1]['id']
    rb = client.post('/api/office/config-changes/%d/rollback' % ch, json={'reason': 'r'})
    assert rb.status_code == 200, rb.text
    assert _q('SELECT current_version_id FROM office.rule_def WHERE id = :r',
              r=rule_id)[0]['current_version_id'] == rule_v1
    assert _q('SELECT status FROM office.rule_version WHERE id = :v', v=rule_v1)[0]['status'] \
        == 'published'

    # prompt（真实 prompt_text 表；回滚写新版本）
    _exec("INSERT INTO cfg.prompt_text (k, body, version_no, updated_by, updated_at) "
          "VALUES ('agent_style', 'old style', 1, 'fb02_test', now())")
    cid = _manual_candidate(client, app, case_id, 'prompt', 'agent_style',
                            {'body': 'new style'})
    pub = client.post('/api/office/admin/feedback/corrections/%d/publish' % cid,
                      json={'passed': True})
    assert pub.status_code == 200, pub.text
    ch = pub.json()['config_change_id']
    row = _q("SELECT * FROM cfg.prompt_text WHERE k = 'agent_style'")[0]
    assert row['body'] == 'new style' and row['version_no'] == 2
    rb = client.post('/api/office/config-changes/%d/rollback' % ch, json={'reason': 'p'})
    assert rb.status_code == 200, rb.text
    row2 = _q("SELECT * FROM cfg.prompt_text WHERE k = 'agent_style'")[0]
    assert row2['body'] == 'old style' and row2['version_no'] == 3

    # mapping（旧行关闭、新行生效；回滚反向）
    old_map = _exec("INSERT INTO office.ds_object_map (object_type, source_field, "
                    "source_value, canonical_key, canonical_name, effective_from) VALUES "
                    "('mapping', 'station', 'FB02-S1', 'old-key', '旧名', now()) RETURNING id")
    cid = _manual_candidate(client, app, case_id, 'mapping', 'FB02-S1', {
        'object_type': 'mapping', 'source_field': 'station', 'source_value': 'FB02-S1',
        'canonical_key': 'new-key', 'canonical_name': '新名'})
    pub = client.post('/api/office/admin/feedback/corrections/%d/publish' % cid,
                      json={'passed': True})
    assert pub.status_code == 200, pub.text
    ch = pub.json()['config_change_id']
    assert _q('SELECT effective_to FROM office.ds_object_map WHERE id = :i',
              i=old_map)[0]['effective_to'] is not None
    active_map = _q("SELECT * FROM office.ds_object_map WHERE source_value = 'FB02-S1' "
                    "AND effective_to IS NULL")
    assert len(active_map) == 1 and active_map[0]['canonical_name'] == '新名'
    rb = client.post('/api/office/config-changes/%d/rollback' % ch, json={'reason': 'm'})
    assert rb.status_code == 200, rb.text
    assert _q('SELECT effective_to FROM office.ds_object_map WHERE id = :i',
              i=old_map)[0]['effective_to'] is None
    assert not _q("SELECT * FROM office.ds_object_map WHERE source_value = 'FB02-S1' "
                  "AND effective_to IS NULL AND id <> :i", i=old_map)

    # intent_rule
    intent_id = _exec("INSERT INTO office.intent_rule (code, name, intent_code, module, "
                      "examples, keywords, priority, enabled, version_no) VALUES "
                      "('FB02-ROUTE', 'FB02 路由', 'data.query', 'data', '[\"旧例句\"]'::jsonb, "
                      "'[]'::jsonb, 100, 1, 1) RETURNING id")
    cid = _manual_candidate(client, app, case_id, 'intent_rule', 'FB02-ROUTE', {
        'examples': ['新例句'], 'keywords': ['新词']})
    pub = client.post('/api/office/admin/feedback/corrections/%d/publish' % cid,
                      json={'passed': True})
    assert pub.status_code == 200, pub.text
    ch = pub.json()['config_change_id']
    row = _q('SELECT * FROM office.intent_rule WHERE id = :i', i=intent_id)[0]
    assert row['version_no'] == 2 and row['examples'] == ['新例句']
    rb = client.post('/api/office/config-changes/%d/rollback' % ch, json={'reason': 'i'})
    assert rb.status_code == 200, rb.text
    row2 = _q('SELECT * FROM office.intent_rule WHERE id = :i', i=intent_id)[0]
    assert row2['examples'] == ['旧例句'] and row2['version_no'] == 3

    # tool
    tool_id = _exec("INSERT INTO office.tool_def (action_id, title, system, kind, risk, "
                    "need_confirm, http, params_schema, response_schema, permission_code, "
                    "function_code, audit_code, status, enabled, version_no, owner_login) "
                    "VALUES ('fb02.tool', '旧工具', '测试', 'read', 'L0', false, '{}'::jsonb, "
                    "'{}'::jsonb, '{}'::jsonb, '', '', '', 'draft', 1, 1, 'fb02_owner') "
                    "RETURNING id")
    cid = _manual_candidate(client, app, case_id, 'tool', 'fb02.tool',
                            {'title': '新工具'})
    pub = client.post('/api/office/admin/feedback/corrections/%d/publish' % cid,
                      json={'passed': True})
    assert pub.status_code == 200, pub.text
    ch = pub.json()['config_change_id']
    row = _q('SELECT * FROM office.tool_def WHERE id = :i', i=int(tool_id))[0]
    assert row['title'] == '新工具' and row['status'] == 'active' and row['version_no'] == 2
    rb = client.post('/api/office/config-changes/%d/rollback' % ch, json={'reason': 't'})
    assert rb.status_code == 200, rb.text
    row2 = _q('SELECT * FROM office.tool_def WHERE id = :i', i=int(tool_id))[0]
    assert row2['title'] == '旧工具' and row2['status'] == 'draft'

    # 文档（新版本行 + 切片复制；旧版本保留）
    doc_id, kb_id = _seed_doc()
    cid = _manual_candidate(client, app, case_id, 'doc', str(doc_id),
                            {'filename': 'FB02-doc-v2.txt'})
    pub = client.post('/api/office/admin/feedback/corrections/%d/publish' % cid,
                      json={'passed': True})
    assert pub.status_code == 200, pub.text
    ch = pub.json()['config_change_id']
    docs = _q("SELECT * FROM kb.document WHERE filename LIKE 'FB02%' ORDER BY version_no")
    assert [(d['filename'], d['version_no'], d['is_active']) for d in docs] == [
        ('FB02-doc.txt', 1, False), ('FB02-doc-v2.txt', 2, True)]
    assert _q('SELECT count(*) AS n FROM kb.document_chunk WHERE doc_id = :d',
              d=int(docs[1]['id']))[0]['n'] == 1
    rb = client.post('/api/office/config-changes/%d/rollback' % ch, json={'reason': 'd'})
    assert rb.status_code == 200, rb.text
    d1 = _q('SELECT * FROM kb.document WHERE id = :i', i=doc_id)[0]
    assert d1['is_active'] is True and d1['superseded_by'] is None
    assert _q('SELECT is_active FROM kb.document WHERE id = :i', i=int(docs[1]['id']))[0][
        'is_active'] is False


# ── 6. 组织标准审核/注入/回滚 ───────────────────────────────────────────

def test_org_memory_submit_publish_inject_retire_rollback(client, app):
    # 普通用户提交 → pending，不注入
    _act(app, _user())
    r = client.post('/api/office/memory/standards', json={
        'kind': 'standard', 'text': 'FB02 周报周五下午交', 'role_codes': ['user']})
    assert r.status_code == 201, r.text
    s1 = r.json()['id']
    assert r.json()['status'] == 'pending'
    assert org_memory.inject_text(_user()) == ''
    assert org_memory.published_for(_user()) == []

    # 非管理员不能发布
    _act(app, _user())
    assert client.post('/api/office/memory/standards/%d/publish' % s1).status_code == 403
    assert client.get('/api/office/admin/memory-standards').status_code == 403

    # 管理员发布 → 命中 role=user 的用户可见
    _act(app, _admin())
    p = client.post('/api/office/memory/standards/%d/publish' % s1, json={'note': 'ok'})
    assert p.status_code == 200, p.text
    assert p.json()['status'] == 'published' and p.json()['version_no'] == 1
    assert 'FB02 周报周五下午交' in org_memory.inject_text(_user())
    # admin 角色不在 role_codes=['user'] 内，不命中
    assert org_memory.published_for(_admin()) == []

    # 提交 v2（replaces_id=s1）并发布 → v1 retired，v2 注入
    r2 = client.post('/api/office/admin/memory-standards', json={
        'kind': 'standard', 'text': 'FB02 周报周五上午交', 'role_codes': ['user'],
        'replaces_id': s1})
    assert r2.status_code == 201, r2.text
    s2 = r2.json()['id']
    p2 = client.post('/api/office/memory/standards/%d/publish' % s2)
    assert p2.status_code == 200 and p2.json()['version_no'] == 2
    assert '上午' in org_memory.inject_text(_user())
    assert '下午' not in org_memory.inject_text(_user())
    v1 = _q('SELECT * FROM office.org_memory WHERE id = :i', i=s1)[0]
    assert v1['status'] == 'retired' and v1['superseded_by'] == s2

    # 回滚 s2 → 新 published 版本（内容回到 v1），版本号递增
    rb = client.post('/api/office/memory/standards/%d/rollback' % s2,
                     json={'note': '回滚'})
    assert rb.status_code == 200, rb.text
    s3 = rb.json()['id']
    assert rb.json()['status'] == 'published' and rb.json()['version_no'] == 3
    assert '下午' in org_memory.inject_text(_user())
    assert '上午' not in org_memory.inject_text(_user())
    assert _q("SELECT status, superseded_by FROM office.org_memory WHERE id = :i",
              i=s2)[0]['status'] == 'retired'

    # 停用 → 不再注入；审计
    rt = client.post('/api/office/memory/standards/%d/retire' % s3, json={'note': '停用'})
    assert rt.status_code == 200 and rt.json()['status'] == 'retired'
    assert org_memory.inject_text(_user()) == ''
    actions = {r['action'] for r in _q(
        "SELECT action FROM base.audit_log WHERE resource_type = 'office_org_memory'")}
    assert {'org_memory.submit', 'org_memory.publish', 'org_memory.rollback',
            'org_memory.retire'} <= actions

    # 不存在的上一版本 → 409
    r4 = client.post('/api/office/admin/memory-standards', json={
        'kind': 'standard', 'text': 'FB02 独立标准', 'role_codes': ['user']})
    s4 = r4.json()['id']
    client.post('/api/office/memory/standards/%d/publish' % s4)
    bad = client.post('/api/office/memory/standards/%d/rollback' % s4)
    assert bad.status_code == 409 and bad.json()['detail']['code'] == 'ORG_MEMORY_NO_PREVIOUS'


# ── 7. 评测题列表/审核 ──────────────────────────────────────────────────

def test_eval_case_list_and_approve_permissions(client, app):
    _act(app, _user())
    r = client.post('/api/office/runs/%s/feedback' % _seed_run(), json={
        'type': 'useless', 'content': '答案有误', 'query': '评测题来源问题'})
    assert r.status_code == 201
    ev = _q('SELECT * FROM office.eval_case ORDER BY id')[0]
    eid = int(ev['id'])
    _act(app, _user())
    assert client.get('/api/office/admin/feedback/eval-cases').status_code == 403
    _act(app, _admin())
    lst = client.get('/api/office/admin/feedback/eval-cases')
    assert lst.status_code == 200 and lst.json()['total'] == 1
    assert lst.json()['items'][0]['question'] == '评测题来源问题'
    ap = client.post('/api/office/admin/feedback/eval-cases/%d/approve' % eid,
                     json={'question': '审核通过'})
    assert ap.status_code == 200 and ap.json()['status'] == 'approved'
    # 同一处理单手工补全（不新增重复题）
    case_id = int(ev['case_id'])
    r = client.post('/api/office/admin/feedback/cases/%d/eval-cases' % case_id, json={
        'question': '人工补的问题', 'expect': {'must_contain': ['正确数字'], 'judge': 'substring'},
        'context': {'source': 'manual'}})
    assert r.status_code == 201, r.text
    assert r.json()['question'] == '人工补的问题'
    assert r.json()['expect']['must_contain'] == ['正确数字']
    assert _q('SELECT count(*) AS n FROM office.eval_case WHERE case_id = :c',
              c=case_id)[0]['n'] == 1


# ── 8. 度量 ─────────────────────────────────────────────────────────────

def test_metrics_endpoint_computes_from_data(client, app):
    # 直接用合成行控数
    with chat_engine.begin() as conn:
        for _ in range(3):
            conn.execute(text(
                "INSERT INTO office.feedback_event (source, type, signal_type, user_id, "
                "user_login, answer_snapshot) VALUES ('explicit','useful','useful',1,'u','{}')"))
        conn.execute(text(
            "INSERT INTO office.feedback_event (source, type, signal_type, user_id, "
            "user_login, answer_snapshot) VALUES ('explicit','useless','useless',1,'u','{}')"))
        for sig in ('tool_failed', 'no_result', 'reask', 'reask'):
            conn.execute(text(
                "INSERT INTO office.feedback_event (source, type, signal_type, user_id, "
                "user_login, answer_snapshot, processed) VALUES ('implicit', :t, :s, 1, 'u', "
                "'{}', 'aggregated')"), {'t': sig, 's': sig})
        # 发布单（处理时长 2h，首响 1h）+ 重复错误单 + 一个超时未结
        conn.execute(text(
            "INSERT INTO office.feedback_case (type, category, title, detail, target, "
            "priority, status, owner_login, reporter_user_id, reporter_login, due_at, "
            "created_at, first_triaged_at, published_at, updated_at, published_by) VALUES "
            "('useless', 'answer_quality', 't1', 'd', 'eval_ticket', 'high', 'published', "
            "'fb02_owner', 1, 'u', now() - interval '1 hour', now() - interval '3 hours', "
            "now() - interval '2 hours', now() - interval '1 hour', now(), 'fb02_admin')"))
        conn.execute(text(
            "INSERT INTO office.feedback_case (type, category, title, detail, target, "
            "priority, status, owner_login, reporter_user_id, reporter_login, repeat_of, "
            "due_at, created_at, updated_at) VALUES ('useless', 'answer_quality', 't2', "
            "'d', 'eval_ticket', 'normal', 'published', 'fb02_owner', 1, 'u', 1, "
            "now() + interval '1 day', now() - interval '2 hours', now())"))
        conn.execute(text(
            "INSERT INTO office.feedback_case (type, category, title, detail, target, "
            "priority, status, owner_login, reporter_user_id, reporter_login, due_at, "
            "created_at, updated_at) VALUES ('useless', 'answer_quality', 't3', 'd', "
            "'eval_ticket', 'normal', 'new', 'fb02_owner', 1, 'u', "
            "now() - interval '1 hour', now() - interval '2 hours', now())"))
        conn.execute(text(
            "INSERT INTO office.correction_candidate (case_id, target_type, status) "
            "VALUES (1, 'metric', 'submitted')"))
        conn.execute(text(
            "INSERT INTO office.correction_candidate (case_id, target_type, status) "
            "VALUES (1, 'metric', 'published')"))
        conn.execute(text(
            "INSERT INTO office.config_change (change_kind, target_type, status) VALUES "
            "('metric', 'metric', 'published')"))
        conn.execute(text(
            "INSERT INTO office.config_change (change_kind, target_type, status) VALUES "
            "('rule', 'rule', 'rolled_back')"))
        conn.execute(text(
            "INSERT INTO office.config_change (change_kind, target_type, status, rollback_of) "
            "VALUES ('metric', 'metric', 'published', 1)"))

    _act(app, _admin())
    r = client.get('/api/office/feedback/metrics')
    assert r.status_code == 200, r.text
    b = r.json()
    cards = b['cards']
    assert cards['adoption_rate']['value'] == 0.75
    assert cards['adoption_rate']['useful'] == 3
    assert cards['adoption_rate']['useless'] == 1
    assert cards['repeat_error_rate']['value'] == 0.5   # 1 repeat / 2 published
    assert cards['case_mttr']['n'] == 1
    assert 1.9 <= cards['case_mttr']['median_hours'] <= 2.1
    assert cards['time_to_triage']['n'] == 1
    assert 0.9 <= cards['time_to_triage']['median_hours'] <= 1.1
    assert cards['sla_overdue_rate']['overdue'] == 1 and cards['sla_overdue_rate']['open_cases'] == 1
    assert cards['sla_overdue_rate']['value'] == 1.0
    assert cards['correction_publish_rate']['value'] == 0.5
    assert cards['rollback_rate']['value'] == 0.5
    assert cards['implicit_quality']['tool_failure_rate'] == 0.25
    assert cards['implicit_quality']['no_result_rate'] == 0.25
    assert cards['implicit_quality']['reask_rate'] == 0.5
    assert cards['counts']['feedback_events'] == 8

    g = client.get('/api/office/feedback/metrics', params={'group_by': 'day'})
    assert g.status_code == 200 and len(g.json()['series']) >= 1
    g2 = client.get('/api/office/feedback/metrics', params={'group_by': 'category'})
    assert g2.status_code == 200
    bucket = {x['bucket']: x['values'] for x in g2.json()['series']}
    assert bucket['answer_quality']['cases'] == 3

    _act(app, _user())
    assert client.get('/api/office/feedback/metrics').status_code == 403
    _act(app, _admin())
    assert client.get('/api/office/feedback/metrics',
                      params={'from': 'not-a-date'}).status_code == 400


# ── 9. 越权 / 未登录 / stale ────────────────────────────────────────────

def test_permissions_unauth_and_stale_correction(client, app):
    _act(app, _user())
    assert client.get('/api/office/config-changes').status_code == 403
    assert client.post('/api/office/config-changes',
                       json={'change_kind': 'metric'}).status_code == 403
    assert client.get('/api/office/admin/memory-standards').status_code == 403
    assert client.post('/api/office/admin/memory-standards',
                       json={'text': 'x'}).status_code == 403

    from app.core.deps import get_current_actor
    saved = app.dependency_overrides.pop(get_current_actor)
    raw = TestClient(app)
    try:
        assert raw.get('/api/office/config-changes').status_code == 401
        assert raw.get('/api/office/feedback/metrics').status_code == 401
    finally:
        app.dependency_overrides[get_current_actor] = saved

    # 过期检测：候选基于 v1，目标已到 v2 → 409 CORRECTION_STALE
    did, vid = _seed_metric()
    rid = _seed_run()
    case_id, cand = _correction_feedback(client, app, rid)
    _approve_candidate(client, app, cand['id'], proposer=_user(), reviewer=_admin())
    # 模拟别人已发布 v2
    v2 = _exec("INSERT INTO office.metric_version (metric_id, version_no, status, formula, "
               "owner_login, confirmed_by, confirmed_at, published_by, published_at) "
               "VALUES (:m, 2, 'published', 'sum(other)', 'fb02_owner', 'x', now(), 'x', now()) "
               "RETURNING id", m=did)
    _exec("UPDATE office.metric_version SET status='retired' WHERE id = :v", v=vid)
    _exec("UPDATE office.metric_def SET current_version_id = :v WHERE id = :m",
          v=int(v2), m=did)
    _act(app, _admin())
    r = client.post('/api/office/admin/feedback/corrections/%d/publish' % cand['id'])
    assert r.status_code == 409
    assert r.json()['detail']['code'] == 'CORRECTION_STALE'
