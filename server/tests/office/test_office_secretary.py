# -*- coding: utf-8 -*-
"""RUN-01 验收（二）：我的秘书 SSE、上下文/路由/卡片/模型护栏、运行回放、群 @秘书、文件搜索。"""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.database import SessionLocalChat, chat_engine
from app.office import init as office_init
from app.office import intent as office_intent
from app.office import runtime as office_runtime


class Actor:
    type = 'user'

    def __init__(self, username='run01_user', user_id=8801, is_admin=False, role='user'):
        self.username = username
        self.display_name = username
        self.user_id = user_id
        self.is_admin = bool(is_admin)
        self.role_codes = [role]
        self.permissions = {'search:query'}


USER = Actor('run01_user', 8801)
ADMIN = Actor('run01_admin', 8802, True, 'admin')
OTHER = Actor('run01_other', 8803)


def _clean():
    office_init.ensure()
    with chat_engine.begin() as conn:
        run_ids = [str(r[0]) for r in conn.execute(text(
            "SELECT id FROM qa.agent_run WHERE user_id BETWEEN 8801 AND 8899")).all()]
        conv_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_conversation WHERE creator_login LIKE 'run01_%'"
        )).all()]
        if run_ids:
            conn.execute(text('DELETE FROM office.run_citation WHERE run_id = ANY(CAST(:r AS uuid[]))'),
                         {'r': run_ids})
            conn.execute(text('DELETE FROM office.module_run WHERE run_id = ANY(CAST(:r AS uuid[]))'),
                         {'r': run_ids})
            conn.execute(text('DELETE FROM qa.agent_span WHERE run_id = ANY(CAST(:r AS uuid[]))'),
                         {'r': run_ids})
            conn.execute(text('DELETE FROM qa.agent_run WHERE id = ANY(CAST(:r AS uuid[]))'),
                         {'r': run_ids})
        if conv_ids:
            conn.execute(text('DELETE FROM ad_chat.chat_task_draft WHERE conversation_id = ANY(:c)'),
                         {'c': conv_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_message WHERE conversation_id = ANY(:c)'),
                         {'c': conv_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_member WHERE conversation_id = ANY(:c)'),
                         {'c': conv_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_conversation WHERE id = ANY(:c)'),
                         {'c': conv_ids})
        task_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_task WHERE creator_login LIKE 'run01_%' "
            "OR owner_login LIKE 'run01_%'")).all()]
        if task_ids:
            for tbl in ('chat_task_notice', 'chat_task_receipt', 'chat_task_event'):
                conn.execute(text('DELETE FROM ad_chat.%s WHERE task_id = ANY(:t)' % tbl),
                             {'t': task_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_task WHERE id = ANY(:t)'), {'t': task_ids})
        conn.execute(text(
            "DELETE FROM ad_chat.chat_action_draft WHERE actor_login LIKE 'run01_%'"))
        conn.execute(text("DELETE FROM ad_chat.action_run WHERE actor_login LIKE 'run01_%'"))
        conn.execute(text("DELETE FROM ad_chat.suizhou_token WHERE login LIKE 'run01_%'"))
        conn.execute(text(
            "DELETE FROM qa.agent_session WHERE user_id BETWEEN 8801 AND 8899"))
        conn.execute(text(
            "DELETE FROM audit_log WHERE actor_name LIKE 'run01_%'"))
        conn.execute(text(
            "DELETE FROM office.intent_rule WHERE (code = ANY(:codes) "
            "AND updated_by = 'seed') OR code LIKE 'T-RUN01-%'"),
            {'codes': list(office_intent.DEFAULT_CODES)})


@pytest.fixture(autouse=True)
def run_env(monkeypatch):
    _clean()
    office_intent.ensure_default_rules()

    def _ok_llm(messages, model=None, max_tokens=None, extra_body=None):
        return json.dumps({'answer': '已按本轮证据回答。', 'citations': [], 'unsure': False},
                          ensure_ascii=False)

    monkeypatch.setattr('app.agent.llm.chat_text', _ok_llm)
    yield
    _clean()


@pytest.fixture()
def holder():
    return {'actor': USER}


@pytest.fixture()
def client(holder, monkeypatch):
    from app.actions import api as actions_api
    from app.chat import api as chat_api
    from app.core.config import settings
    from app.core.deps import get_current_actor
    from app.office import api as office_api

    monkeypatch.setattr(settings, 'suizhou_base_url', 'http://suizhou.test')
    app = FastAPI()
    app.include_router(office_api.router, prefix='/api')
    app.include_router(actions_api.router, prefix='/api')
    app.include_router(chat_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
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


def _types(events):
    return [e.get('type') for e in events]


def _run_row(run_id):
    with SessionLocalChat() as db:
        return dict(db.execute(text('SELECT * FROM qa.agent_run WHERE id = CAST(:r AS uuid)'),
                               {'r': run_id}).mappings().one())


def _messages(conv_id):
    with SessionLocalChat() as db:
        return [dict(r) for r in db.execute(text(
            'SELECT id, seq, sender_login, sender_kind, kind, body, card_json, reply_to_id '
            'FROM ad_chat.chat_message WHERE conversation_id = :c ORDER BY seq'),
            {'c': int(conv_id)}).mappings().all()]


def _metric_patch(monkeypatch, *, rows=None):
    metric = {'code': 'budget_exec_rate', 'name': '预算执行率', 'version_no': 1,
              'version_id': 11, 'unit': '%', 'definition': '预算执行率口径',
              'trial': False, 'synonyms': ['预算执行']}
    monkeypatch.setattr(
        'app.office.semantic.list_metrics',
        lambda a: [{k: metric[k] for k in ('code', 'name', 'synonyms', 'unit', 'version_no')}])
    calls = []

    def fake_query(actor, params, trial=False):
        calls.append(dict(params))
        return {
            'status': 'ok', 'metric': metric, 'columns': ['count'],
            'rows': rows if rows is not None else [{'count': 7}], 'row_count': 1,
            'source': {'datasets': [{'id': 1, 'code': 'ds_run01', 'name': '测试数据集'}],
                       'data_time': '2026-12-01'},
            'scope': {'mode': 'all', 'scope_kind': 'all', 'policy_id': 1,
                      'row_limit': 100, 'limit': 100},
        }

    monkeypatch.setattr('app.office.semantic.query', fake_query)
    return calls


def test_same_conversation_context_run_fields_and_replay(client, holder, monkeypatch):
    calls = _metric_patch(monkeypatch)

    def fake_llm(messages, model=None, max_tokens=None, extra_body=None):
        content = messages[-1]['content']
        if 'budget_exec_rate' in content or '预算执行率' in content:
            return json.dumps({'answer': '预算执行率口径查询到 7。', 'citations': [1],
                               'unsure': False}, ensure_ascii=False)
        return json.dumps({'answer': '已按本轮证据回答。', 'citations': [], 'unsure': False},
                          ensure_ascii=False)

    monkeypatch.setattr('app.agent.llm.chat_text', fake_llm)
    ev1 = _events(client, {'text': '查一下预算执行率'})
    types = _types(ev1)
    for t in ('run', 'route', 'text-delta', 'tool-call-start', 'tool-call-result',
              'citation', 'card', 'finish'):
        assert t in types, (t, types)
    run1 = next(e for e in ev1 if e['type'] == 'run')
    route1 = next(e for e in ev1 if e['type'] == 'route')
    assert route1['intent_code'] == 'data.query'
    assert route1['intent_rule_code'] == 'RT-DATA-QUERY' and route1['confidence'] > 0
    assert route1['missing_slots'] == []
    fin1 = next(e for e in ev1 if e['type'] == 'finish')
    assert '7' in fin1['answer'] and fin1['guard']['model'] == 'ok'
    assert fin1['route']['intent_code'] == 'data.query'
    card1 = next(e for e in ev1 if e['type'] == 'card')['card']
    assert card1['type'] == 'data_table' and card1['run_id'] == run1['run_id']
    assert card1['metric_codes'] == ['budget_exec_rate']
    cite = next(e for e in ev1 if e['type'] == 'citation')
    assert cite['seq'] == 1 and cite['citation_type'] == 'metric'
    assert calls and calls[0]['metric_code'] == 'budget_exec_rate'
    # 同会话第二轮
    ev2 = _events(client, {'text': '查一下我的待办'})
    run2 = next(e for e in ev2 if e['type'] == 'run')
    route2 = next(e for e in ev2 if e['type'] == 'route')
    assert route2['intent_code'] == 'task.dispatch'
    assert run2['conversation_id'] == run1['conversation_id']
    assert run2['session_id'] == run1['session_id']
    conv_id = run1['conversation_id']
    msgs = _messages(conv_id)
    assert sum(1 for m in msgs if m['sender_kind'] == 'human') == 2
    bots = [m for m in msgs if m['sender_kind'] == 'bot']
    assert len(bots) == 2
    for m in bots:
        assert m['sender_login'] == 'secretary' and m['kind'] == 'card'
        assert m['card_json']['run_id'] in (run1['run_id'], run2['run_id'])
    # qa.agent_run 字段
    row = _run_row(run1['run_id'])
    assert row['conversation_id'] == conv_id
    assert row['intent_code'] == 'data.query' and row['intent_rule_id']
    assert row['route_trace']['intent_rule_code'] == 'RT-DATA-QUERY'
    assert row['answer_snapshot']['answer_text'] and row['answer_snapshot']['citations']
    assert row['answer_snapshot']['route']['intent_code'] == 'data.query'
    assert row['answer_snapshot']['guard'] == 'ok'
    assert row['context_version'] and row['context_version'].get('intent_rule_code') == \
        'RT-DATA-QUERY'
    with SessionLocalChat() as db:
        assert db.execute(text(
            'SELECT count(*) FROM office.run_citation WHERE run_id = CAST(:r AS uuid)'),
            {'r': run1['run_id']}).scalar_one() == 1
        assert db.execute(text(
            'SELECT count(*) FROM office.module_run WHERE run_id = CAST(:r AS uuid) '
            "AND module = 'data'"), {'r': run1['run_id']}).scalar_one() >= 1
    # 回放：本人/管理员可看，其他人 403
    detail = client.get('/api/office/runs/%s' % run1['run_id'])
    assert detail.status_code == 200, detail.text
    d = detail.json()
    assert d['route_trace']['intent_code'] == 'data.query'
    assert d['citations'] and d['module_runs'] and 'answer_snapshot' in d
    rep = client.get('/api/office/runs/%s/replay' % run1['run_id'])
    assert rep.status_code == 200 and rep.json()['replay'] is True
    holder['actor'] = ADMIN
    assert client.get('/api/office/runs/%s' % run1['run_id']).status_code == 200
    holder['actor'] = OTHER
    denied = client.get('/api/office/runs/%s' % run1['run_id'])
    assert denied.status_code == 403 and denied.json()['detail']['code'] == 'NOT_RUN_OWNER'
    holder['actor'] = USER
    mine = client.get('/api/office/runs')
    assert mine.status_code == 200 and mine.json()['total'] >= 2


def test_missing_slot_ask_and_unconfigured(client):
    # 无已发布指标：缺 metric → 追问，不调 semantic.query
    ev = _events(client, {'text': '查一下预算执行'})
    route = next(e for e in ev if e['type'] == 'route')
    assert route['intent_code'] == 'data.query' and route['status'] == 'ask'
    assert route['missing_slots'] == ['metric']
    fin = next(e for e in ev if e['type'] == 'finish')
    assert '请补充' in fin['answer'] and '指标' in fin['answer']
    assert not any(t == 'tool-call-start' for t in _types(ev))
    assert fin['guard']['model'] == 'skipped'

    # 没有任何启用的规则 → 明说未配置（只动本测试 seed 的默认规则）
    with chat_engine.begin() as conn:
        conn.execute(text(
            "UPDATE office.intent_rule SET enabled = 0 WHERE updated_by = 'seed' "
            "AND code = ANY(:codes)"), {'codes': list(office_intent.DEFAULT_CODES)})
    ev2 = _events(client, {'text': '随便说一句'})
    route2 = next(e for e in ev2 if e['type'] == 'route')
    assert route2['status'] == 'not_configured'
    fin2 = next(e for e in ev2 if e['type'] == 'finish')
    assert '未配置' in fin2['answer']


def test_model_output_invalid_and_unavailable_degrade(client, monkeypatch):
    # 模型输出非法 JSON → 规则模板降级 + error 事件
    monkeypatch.setattr('app.agent.llm.chat_text',
                        lambda *a, **k: '这不是 JSON')
    ev = _events(client, {'text': '有哪些超预算预警'})
    fin = next(e for e in ev if e['type'] == 'finish')
    assert fin['guard']['model'] == 'model_output_invalid'
    assert '模型输出未通过校验' in fin['answer']
    assert any(e.get('type') == 'error' and e.get('code') == 'MODEL_OUTPUT_INVALID'
               for e in ev)
    assert next(e for e in ev if e['type'] == 'route')['intent_code'] == 'alert.manage'

    # 模型不可用 → 只读降级明示
    def boom(*a, **k):
        raise RuntimeError('model down')

    monkeypatch.setattr('app.agent.llm.chat_text', boom)
    ev2 = _events(client, {'text': '查一下我的待办'})
    fin2 = next(e for e in ev2 if e['type'] == 'finish')
    assert fin2['guard']['model'] == 'model_unavailable'
    assert '模型暂时不可用' in fin2['answer']
    assert any(e.get('type') == 'error' and e.get('code') == 'MODEL_UNAVAILABLE' for e in ev2)

    # 写操作：模型不可用也只是待确认草稿（不执行），不产生执行账本
    from app.actions import executor as actions_executor

    def fake_draft(db, actor, action_id, params, task_id=None):
        return {'draft_id': 555, 'id': 555, 'action_id': action_id,
                'payload': params or {}, 'status': 'pending', 'created': True,
                'card': {'type': 'confirm', 'title': '修改工单状态（提交前确认）',
                         'before_status': 7, 'after_status': 10, 'reversible': False,
                         'reversible_text': '提交后不可撤销'},
                'need_second_confirm': True, 'risk_level': 'L2',
                'request_id': 'run01-draft', 'expires_at': '2026-12-23T20:00:00+08:00'}

    monkeypatch.setattr('app.actions.drafts.create_from_request', fake_draft)

    def forbidden_execute(*a, **k):
        raise AssertionError('写操作不允许在运行时执行')

    monkeypatch.setattr(actions_executor, 'execute', forbidden_execute)
    ev3 = _events(client, {'text': '把工单101改成验收完成'})
    card = next(e for e in ev3 if e['type'] == 'card')['card']
    assert card['type'] == 'confirm' and card['draft_id'] == 555
    fin3 = next(e for e in ev3 if e['type'] == 'finish')
    assert '模型暂时不可用' in fin3['answer']
    assert '未执行任何写操作' in fin3['answer']
    conv_id = next(e for e in ev3 if e['type'] == 'run')['conversation_id']
    bots = [m for m in _messages(conv_id) if m['sender_kind'] == 'bot']
    assert bots[-1]['card_json']['type'] == 'confirm'
    assert bots[-1]['card_json']['draft_id'] == 555


def test_action_only_confirm_card_no_execute(client, monkeypatch):
    from app.actions import executor as actions_executor

    def fake_draft(db, actor, action_id, params, task_id=None):
        return {'draft_id': 556, 'id': 556, 'action_id': action_id,
                'payload': params or {}, 'status': 'pending', 'created': True,
                'card': {'type': 'confirm', 'title': '修改工单状态（提交前确认）',
                         'reversible': False, 'reversible_text': '提交后不可撤销'},
                'need_second_confirm': True, 'risk_level': 'L2',
                'request_id': 'run01-draft2'}

    monkeypatch.setattr('app.actions.drafts.create_from_request', fake_draft)

    def forbidden_execute(*a, **k):
        raise AssertionError('写操作不允许在运行时执行')

    monkeypatch.setattr(actions_executor, 'execute', forbidden_execute)
    ev = _events(client, {'text': '把工单101改成验收完成'})
    route = next(e for e in ev if e['type'] == 'route')
    assert route['intent_code'] == 'action.write'
    assert any(e.get('type') == 'tool-call-start' and e.get('name') == 'action_draft_create'
               for e in ev)
    card = next(e for e in ev if e['type'] == 'card')['card']
    assert card['type'] == 'confirm' and card['draft_id'] == 556
    assert card['action_id'] == 'workorder.update'
    fin = next(e for e in ev if e['type'] == 'finish')
    assert '待确认' in fin['answer']
    conv_id = next(e for e in ev if e['type'] == 'run')['conversation_id']
    bot = [m for m in _messages(conv_id) if m['sender_kind'] == 'bot'][-1]
    assert bot['card_json']['type'] == 'confirm' and bot['card_json']['draft_id'] == 556
    assert bot['card_json']['run_id'] == fin['run_id']


def test_followup_uses_previous_route_and_slots(client, monkeypatch):
    calls = _metric_patch(monkeypatch)

    def fake_llm(messages, model=None, max_tokens=None, extra_body=None):
        return json.dumps({'answer': '已重新查询。', 'citations': [], 'unsure': False},
                          ensure_ascii=False)

    monkeypatch.setattr('app.agent.llm.chat_text', fake_llm)
    _events(client, {'text': '查一下预算执行率'})
    ev = _events(client, {'text': '那上个月呢'})
    route = next(e for e in ev if e['type'] == 'route')
    assert route['matched_by'] == 'followup' and route['intent_code'] == 'data.query'
    assert route['slots'].get('metric_code') == 'budget_exec_rate'
    assert route['slots'].get('time')
    assert len(calls) >= 2 and calls[-1].get('period')


def test_group_trigger_reply_idempotent_silent_and_card(client, holder, monkeypatch):
    from app.actions import executor as actions_executor

    def fake_person(login):
        return {'login': login, 'name': login, 'employee_id': 1}

    monkeypatch.setattr('app.chat.api._person', fake_person)

    def fake_draft(db, actor, action_id, params, task_id=None):
        return {'draft_id': 777, 'id': 777, 'action_id': action_id,
                'payload': params or {}, 'status': 'pending', 'created': True,
                'card': {'type': 'confirm', 'title': '修改工单状态（提交前确认）',
                         'reversible': False, 'reversible_text': '提交后不可撤销'},
                'need_second_confirm': True, 'risk_level': 'L2'}

    monkeypatch.setattr('app.actions.drafts.create_from_request', fake_draft)

    def forbidden_execute(*a, **k):
        raise AssertionError('群内写操作不允许执行')

    monkeypatch.setattr(actions_executor, 'execute', forbidden_execute)
    r = client.post('/api/chat/conversations', json={'name': 'RUN01群', 'members': []})
    assert r.status_code == 201, r.text
    cid = r.json()['id']

    # 普通消息（不 @）不触发；任务识别边界不变
    r1 = client.post('/api/chat/conversations/%d/messages' % cid,
                     json={'kind': 'text', 'body': '今天天气不错'})
    assert r1.status_code == 201
    mid1 = r1.json()['id']
    assert not [m for m in _messages(cid) if m['reply_to_id'] == mid1]

    # @秘书 + 闲聊 → 沉默
    r2 = client.post('/api/chat/conversations/%d/messages' % cid,
                     json={'kind': 'text', 'body': '@我的秘书 今天天气不错'})
    mid2 = r2.json()['id']
    assert not [m for m in _messages(cid) if m['reply_to_id'] == mid2]

    # @秘书 + 查待办 → 一条回复
    r3 = client.post('/api/chat/conversations/%d/messages' % cid,
                     json={'kind': 'text', 'body': '@我的秘书 帮我看下这周有什么逾期的'})
    mid3 = r3.json()['id']
    replies = [m for m in _messages(cid) if m['reply_to_id'] == mid3 and
               m['sender_login'] == 'secretary']
    assert len(replies) == 1
    assert replies[0]['sender_kind'] == 'bot' and replies[0]['card_json']['type'] == 'task'
    # 同一源消息重复触发 → 幂等（不再发）
    again = office_runtime.group_reply(cid, mid3, USER, '帮我看下这周有什么逾期的')
    assert again is None
    assert len([m for m in _messages(cid) if m['reply_to_id'] == mid3]) == 1

    # @秘书 + 写操作 → 只回确认卡，不执行
    r4 = client.post('/api/chat/conversations/%d/messages' % cid,
                     json={'kind': 'text', 'body': '@我的秘书 把工单101改成验收完成'})
    mid4 = r4.json()['id']
    reply4 = [m for m in _messages(cid) if m['reply_to_id'] == mid4 and
              m['sender_login'] == 'secretary']
    assert len(reply4) == 1
    assert reply4[0]['card_json']['type'] == 'confirm'
    assert reply4[0]['card_json']['draft_id'] == 777
    with SessionLocalChat() as db:
        n = db.execute(text("SELECT count(*) FROM ad_chat.action_run WHERE actor_login = "
                            "'run01_user' AND action_id = 'workorder.update'")).scalar_one()
    assert n == 0


def test_files_search_only_member_conversations(client, holder, monkeypatch):
    def fake_person(login):
        return {'login': login, 'name': login, 'employee_id': 1}

    monkeypatch.setattr('app.chat.api._person', fake_person)

    def _group(name, actor):
        holder['actor'] = actor
        r = client.post('/api/chat/conversations', json={'name': name, 'members': []})
        assert r.status_code == 201, r.text
        return r.json()['id']

    c_mine = _group('RUN01我的群', USER)
    c_other = _group('RUN01别人的群', OTHER)
    # 直接写两条文件消息（避免真实上传）
    with SessionLocalChat.begin() as db:
        for cid, fn in ((c_mine, 'RUN01预算表.xlsx'), (c_other, 'RUN01预算表-别人.xlsx')):
            seq = db.execute(text('SELECT last_seq FROM ad_chat.chat_conversation WHERE id = :c '
                                  'FOR UPDATE'), {'c': cid}).scalar_one() + 1
            db.execute(text('UPDATE ad_chat.chat_conversation SET last_seq = :s WHERE id = :c'),
                       {'s': seq, 'c': cid})
            db.execute(text(
                "INSERT INTO ad_chat.chat_message (conversation_id, seq, sender_login, "
                "sender_kind, kind, body) VALUES (:c, :s, 'run01_other', 'human', 'file', "
                "CAST(:b AS jsonb))"), {'c': cid, 's': seq,
                                         'b': json.dumps({'url': 'https://x/%s' % fn,
                                                          'file_name': fn,
                                                          'file_size': 10})})
    holder['actor'] = USER
    res = client.get('/api/chat/search/files', params={'q': 'RUN01预算表'})
    assert res.status_code == 200, res.text
    items = res.json()['items']
    assert items and all(x['conversation_id'] == c_mine for x in items)
    assert any('RUN01预算表.xlsx' == x['file_name'] for x in items)
    assert not any(x['conversation_id'] == c_other for x in items)
    # 指定非成员会话 → 403，不泄露
    bad = client.get('/api/chat/search/files', params={'q': 'RUN01预算表',
                                                       'conversation_id': c_other})
    assert bad.status_code == 403
    assert bad.json()['detail']['code'] == 'NOT_MEMBER'


def test_action_status_aliases_confirm_card_and_unknown_status_ask(client, monkeypatch):
    """QA-FIX-03 P1-2：已处理/已完工 能出确认卡；不认识的状态词追问，不调用建草稿。"""
    calls = []

    def fake_draft(db, actor, action_id, params, task_id=None):
        calls.append((action_id, dict(params or {})))
        return {'draft_id': 900 + len(calls), 'id': 900 + len(calls),
                'action_id': action_id, 'payload': dict(params or {}), 'status': 'pending',
                'created': True,
                'card': {'type': 'confirm', 'title': '修改工单状态（提交前确认）',
                         'work_order_id': (params or {}).get('id'),
                         'after_status': (params or {}).get('workStatus'),
                         'reversible': False, 'reversible_text': '提交后不可撤销'},
                'need_second_confirm': True, 'risk_level': 'L2'}

    monkeypatch.setattr('app.actions.drafts.create_from_request', fake_draft)

    ev = _events(client, {'text': '把这个工单101改成已处理'})
    route = next(e for e in ev if e['type'] == 'route')
    assert route['intent_code'] == 'action.write'
    card = next(e for e in ev if e['type'] == 'card')['card']
    assert card['type'] == 'confirm' and card['draft_id'] == 901
    assert calls[-1] == ('workorder.update', {'id': 101, 'workStatus': 10})
    fin = next(e for e in ev if e['type'] == 'finish')
    assert '待确认' in fin['answer'] and '未执行' in fin['answer']

    ev2 = _events(client, {'text': '把工单147改成已完工'})
    card2 = next(e for e in ev2 if e['type'] == 'card')['card']
    assert card2['type'] == 'confirm' and card2['draft_id'] == 902
    assert calls[-1] == ('workorder.update', {'id': 147, 'workStatus': 7})

    n = len(calls)
    ev3 = _events(client, {'text': '把工单101改成已驳回'})
    fin3 = next(e for e in ev3 if e['type'] == 'finish')
    assert '什么状态' in fin3['answer'] and '支持' in fin3['answer']
    assert '验收完成' in fin3['answer']
    assert len(calls) == n
    card3 = next(e for e in ev3 if e['type'] == 'card')['card']
    assert card3['type'] != 'confirm'

    ev4 = _events(client, {'text': '把这个工单改成已处理'})
    fin4 = next(e for e in ev4 if e['type'] == 'finish')
    assert '工单编号' in fin4['answer']
    assert len(calls) == n
