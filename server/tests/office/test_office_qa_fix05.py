# -*- coding: utf-8 -*-
"""QA-FIX-05：自然语言记忆（AC-96）与隐式信号真实调用点（AC-49/97）。"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import text

import _qafix05 as H
from app.core.database import chat_engine
from app.office import intent as office_intent

USER = H.Actor('qafix05_user', 9301)
OTHER = H.Actor('qafix05_other', 9302)
USER2 = H.Actor('qafix05_user2', 9303)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    H.clean()
    H.seed()
    monkeypatch.setattr('app.agent.llm.chat_text', H.ok_llm)
    monkeypatch.setattr('app.chat.api._person',
                        lambda login: {'login': login, 'name': login, 'employee_id': 1})
    monkeypatch.setattr('app.chat.remind.dm_once', lambda *a, **k: None)
    yield
    H.clean()


@pytest.fixture()
def holder():
    return {'actor': USER}


@pytest.fixture()
def client(holder):
    return H.make_client(holder, actions=True)


def _events_of(user_id, signal=None):
    with chat_engine.connect() as conn:
        sql = 'SELECT * FROM office.feedback_event WHERE user_id = :u'
        params = {'u': user_id}
        if signal:
            sql += ' AND signal_type = :s'
            params['s'] = signal
        return [dict(r) for r in conn.execute(text(sql + ' ORDER BY id'),
                                              params).mappings().all()]


def _make_task_draft(login, payload, *, title='草稿') -> tuple[int, int]:
    with chat_engine.begin() as conn:
        conv_id = int(conn.execute(text(
            "INSERT INTO ad_chat.chat_conversation (kind, name, creator_login) "
            "VALUES ('direct', '', :l) RETURNING id"), {'l': login}).scalar())
        conn.execute(text(
            "INSERT INTO ad_chat.chat_member (conversation_id, login, name, role) "
            "VALUES (:c, :l, :l, 'owner')"), {'c': conv_id, 'l': login})
        msg_id = int(conn.execute(text(
            "INSERT INTO ad_chat.chat_message (conversation_id, seq, sender_login, "
            "sender_kind, kind, body) VALUES (:c, 1, :l, 'human', 'text', "
            "CAST(:b AS jsonb)) RETURNING id"),
            {'c': conv_id, 'l': login,
             'b': json.dumps({'text': title}, ensure_ascii=False)}).scalar())
        draft_id = int(conn.execute(text(
            "INSERT INTO ad_chat.chat_task_draft (message_id, conversation_id, payload, "
            "status, created_by) VALUES (:m, :c, CAST(:p AS jsonb), 'pending', :by) "
            "RETURNING id"),
            {'m': msg_id, 'c': conv_id,
             'p': json.dumps(payload, ensure_ascii=False), 'by': login}).scalar())
    return draft_id, conv_id


def test_memory_routes_high_priority_and_original_routes_kept(client):
    assert 'RT-MEMORY-REMEMBER' in office_intent.DEFAULT_CODES
    assert 'RT-MEMORY-RECALL' in office_intent.DEFAULT_CODES
    r = office_intent.route('以后周报都周五下午发', USER)
    assert r['intent_code'] == 'memory.remember' and r['module'] == 'memory'
    assert r['intent_rule_code'] == 'RT-MEMORY-REMEMBER'
    for q in ('记住我喜欢先看结论', '记一下：金额按万元', '别忘了周五前提醒我',
              '以后月报都月底最后一天发'):
        assert office_intent.route(q, USER)['intent_code'] == 'memory.remember', q
    for q in ('你记得我什么', '你还记得什么', '我的记忆', '你记住的关于我的事'):
        assert office_intent.route(q, USER)['intent_code'] == 'memory.recall', q
    # 原 10 条路由不回归
    assert office_intent.route('写本周周报', USER)['intent_rule_code'] == 'RT-WRITING'
    assert office_intent.route('周五前把分析给我', USER)['intent_rule_code'] == 'RT-TASK'
    assert office_intent.route('有哪些超预算预警', USER)['intent_rule_code'] == 'RT-ALERT'
    assert office_intent.route('设备验收要哪些材料', USER)['intent_rule_code'] == 'RT-KB'
    assert office_intent.route('把这个工单改成已处理', USER)['intent_rule_code'] == 'RT-ACTION'
    assert office_intent.route('你好', USER)['intent_rule_code'] == 'RT-CHAT-SMALLTALK'


def test_memory_remember_recall_and_isolation(client, holder):
    ev = H.events(client, {'text': '以后周报都周五下午发'})
    route = H.ev_of(ev, 'route')
    assert route['intent_code'] == 'memory.remember' and route['module'] == 'memory'
    fin = H.ev_of(ev, 'finish')
    assert '记住了' in fin['answer'] and '我的记忆' in fin['answer']
    card = H.ev_of(ev, 'card')['card']
    assert card['type'] == 'answer' and card['route']['intent_code'] == 'memory.remember'
    run_id = fin['run_id']
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT id, kind, text, slot, source, status FROM qa.agent_memory "
            "WHERE user_id = :u AND status = 'active'"), {'u': USER.user_id}).mappings().all()
        assert len(rows) == 1, rows
        assert rows[0]['kind'] == 'preference' and '周五' in rows[0]['text']
        assert rows[0]['source'] == 'chat' and rows[0]['slot']
        assert conn.execute(text(
            "SELECT count(*) FROM ad_chat.chat_task_draft WHERE created_by = :l"),
            {'l': USER.username}).scalar_one() == 0
        assert conn.execute(text(
            "SELECT count(*) FROM ad_chat.chat_action_draft WHERE actor_login = :l"),
            {'l': USER.username}).scalar_one() == 0
        mods = [r[0] for r in conn.execute(text(
            'SELECT module FROM office.module_run WHERE run_id = CAST(:r AS uuid)'),
            {'r': run_id}).all()]
        assert 'memory' in mods and 'writing' not in mods

    # 下次生效：下一轮上下文（instructions）注入本人记忆
    from app.office import context as office_context

    ctx_text = office_context.build_context(
        USER, {'intent_code': 'writing', 'intent_rule_code': 'RT-WRITING',
               'confidence': 0.9, 'missing_slots': [], 'module': 'writing'},
        '写本周周报')['text']
    assert '周五' in ctx_text and '记得的事' in ctx_text

    ev2 = H.events(client, {'text': '你记得我什么'})
    assert H.ev_of(ev2, 'route')['intent_code'] == 'memory.recall'
    fin2 = H.ev_of(ev2, 'finish')
    assert '周五' in fin2['answer'] and '我的记忆' in fin2['answer']

    holder['actor'] = OTHER
    ev3 = H.events(client, {'text': '你记得我什么'})
    fin3 = H.ev_of(ev3, 'finish')
    assert '还没有记住' in fin3['answer'] and '周五' not in fin3['answer']
    with chat_engine.connect() as conn:
        assert conn.execute(text(
            'SELECT count(*) FROM qa.agent_memory WHERE user_id = :u'),
            {'u': OTHER.user_id}).scalar_one() == 0
    # 群聊里不写个人记忆（群内只读）
    holder['actor'] = USER2
    from app.office.modules import memory as office_memory

    res = office_memory.run(USER2, {'text': '记住我喜欢先看结论'},
                            route={'intent_code': 'memory.remember', 'module': 'memory'},
                            channel='group')
    assert '群聊里我不写个人记忆' in res['summary']
    with chat_engine.connect() as conn:
        assert conn.execute(text(
            'SELECT count(*) FROM qa.agent_memory WHERE user_id = :u'),
            {'u': USER2.user_id}).scalar_one() == 0


def test_implicit_reask_rephrase_and_dedupe(client, holder):
    H.events(client, {'text': '查一下我的待办'})
    ev2 = H.events(client, {'text': '查一下我的待办'})
    run2 = H.ev_of(ev2, 'finish')['run_id']
    rows = _events_of(USER.user_id, 'reask')
    assert len(rows) == 1, rows
    ev = rows[0]
    assert ev['source'] == 'implicit' and ev['query_text'] == ''
    assert len(ev['query_hash']) == 64 and ev['actor_ref'] and len(ev['actor_ref']) == 64
    assert ev['actor_ref'] != str(USER.user_id)
    assert float(ev['payload']['similarity']) == 1.0
    assert ev['payload']['previous_run_id'] and ev['payload']['run_id'] == run2
    assert str(ev['run_id']) == ev['payload']['previous_run_id']
    assert ev['conversation_id']
    assert ev['target_type'] == 'answer'

    # 10 分钟内同一问题第三次：不重复写
    H.events(client, {'text': '查一下我的待办'})
    assert len(_events_of(USER.user_id, 'reask')) == 1

    # 换说法：相似度 0.6~0.9 → rephrase
    holder['actor'] = USER2
    H.events(client, {'text': '2026年工单数是多少'})
    H.events(client, {'text': '2026年工单数有多少'})
    rows = _events_of(USER2.user_id, 'rephrase')
    assert len(rows) == 1, rows
    r = rows[0]
    assert r['source'] == 'implicit' and r['query_text'] == ''
    assert 0.6 <= float(r['payload']['similarity']) < 0.9
    assert r['payload']['previous_run_id'] and r['conversation_id']


def test_task_draft_draft_edited_abandon_and_task_cancel(client):
    base = {'owner': {'id': USER.username, 'name': '张三'},
            'due': '2026-12-25T18:00:00+08:00', 'basis': '周五前', 'priority': 'mid'}
    # 1) 确认时 patch 改了 title → draft_edited（只存字段名，不存原文）
    d1, conv1 = _make_task_draft(USER.username, {**base, 'title': '原标题'})
    r = client.post('/api/chat/tasks/%d/confirm' % d1, json={'patch': {'title': '新标题'}})
    assert r.status_code == 200, r.text
    rows = _events_of(USER.user_id, 'draft_edited')
    assert len(rows) == 1, rows
    ev = rows[0]
    assert ev['source'] == 'implicit' and ev['query_text'] == ''
    assert ev['payload']['draft_id'] == d1 and ev['payload']['field_names'] == ['title']
    assert ev['payload']['field_count'] == 1 and ev['payload']['task_id']
    assert '新标题' not in json.dumps(ev['payload'], ensure_ascii=False)
    assert '新标题' not in json.dumps(ev['answer_snapshot'], ensure_ascii=False)

    # 2) 不改内容直接确认 → 不再写 draft_edited
    d2, _ = _make_task_draft(USER.username, {**base, 'title': '原标题'})
    r = client.post('/api/chat/tasks/%d/confirm' % d2, json={})
    assert r.status_code == 200, r.text
    assert len(_events_of(USER.user_id, 'draft_edited')) == 1

    # 3) 忽略草稿 → abandon
    d3, _ = _make_task_draft(USER.username, {**base, 'title': '要忽略'})
    r = client.post('/api/chat/tasks/%d/dismiss' % d3)
    assert r.status_code == 200, r.text
    r2 = client.post('/api/chat/tasks/%d/dismiss' % d3)
    assert r2.status_code == 200, r2.text
    rows = _events_of(USER.user_id, 'abandon')
    assert len(rows) == 1, rows
    assert rows[0]['payload']['draft_id'] == d3
    assert rows[0]['payload']['source_kind'] == 'task_draft'
    assert rows[0]['query_text'] == ''

    # 4) 撤回任务 → cancel
    with chat_engine.connect() as conn:
        task_id = int(conn.execute(text(
            "SELECT task_id FROM ad_chat.chat_task_draft WHERE id = :i"), {'i': d1}).scalar())
    rc = client.post('/api/chat/tasks/%d/cancel' % task_id, json={'reason': '测试撤回'})
    assert rc.status_code == 200, rc.text
    rows = _events_of(USER.user_id, 'cancel')
    assert len(rows) == 1, rows
    assert rows[0]['payload']['task_id'] == task_id
    assert rows[0]['payload']['source_kind'] == 'task'
    assert rows[0]['query_text'] == ''


def test_action_draft_cancel_abandon_and_secretary_stop_cancel(client, holder):
    from app.actions import drafts
    from app.office import runtime as office_runtime

    row, created = drafts.create(USER.username, 'test.qafix05', 'qafix05-req-1',
                                 {'x': 1}, {}, {'type': 'confirm'})
    did = int(row['id'])
    r = client.post('/api/actions/drafts/%d/cancel' % did)
    assert r.status_code == 200, r.text
    rows = _events_of(USER.user_id, 'abandon')
    assert len(rows) == 1, rows
    assert rows[0]['source'] == 'implicit'
    assert rows[0]['payload']['draft_id'] == did
    assert rows[0]['payload']['source_kind'] == 'action_draft'
    assert rows[0]['query_text'] == ''
    r2 = client.post('/api/actions/drafts/%d/cancel' % did)
    assert r2.status_code == 200 and len(_events_of(USER.user_id, 'abandon')) == 1

    # 停止一轮 → cancel（同一 run 重复 stop 只写一次）
    rid = office_runtime._start_run(None, USER, 'qafix05-test')
    r = client.post('/api/office/secretary/stop', json={'run_id': rid})
    assert r.status_code == 200, r.text
    r = client.post('/api/office/secretary/stop', json={'run_id': rid})
    assert r.status_code == 200, r.text
    rows = _events_of(USER.user_id, 'cancel')
    assert len(rows) == 1, rows
    assert str(rows[0]['run_id']) == rid
    assert rows[0]['payload']['source_kind'] == 'stop'
    assert rows[0]['query_text'] == ''
    office_runtime.STOP.discard(rid)


def test_legacy_agent_runtime_and_stop_record_hook(holder):
    import uuid

    from app.agent import runtime as agent_runtime
    from app.agent import trace

    sid = str(uuid.uuid4())
    prev_run = trace.start(sid, USER.user_id, 'qafix05-legacy')
    with chat_engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO qa.agent_session (id, user_id, title) VALUES (CAST(:s AS uuid), :u, 'q')"),
            {'s': sid, 'u': USER.user_id})
        conn.execute(text(
            "INSERT INTO qa.agent_item (session_id, type, payload, tokens, run_id, seq) "
            "VALUES (CAST(:s AS uuid), 'user', CAST(:p AS jsonb), 3, CAST(:r AS uuid), 0)"),
            {'s': sid, 'r': prev_run,
             'p': json.dumps({'role': 'user', 'content': [
                 {'type': 'input_text', 'text': '查一下我的待办'}]}, ensure_ascii=False)})
    cur_run = trace.start(sid, USER.user_id, 'qafix05-legacy')
    agent_runtime._maybe_reask_rephrase(USER, USER.user_id, sid, cur_run, '查一下我的待办')
    rows = _events_of(USER.user_id, 'reask')
    assert len(rows) == 1, rows
    assert rows[0]['channel'] == 'im'
    assert rows[0]['payload']['previous_run_id'] == prev_run
    assert str(rows[0]['run_id']) == prev_run

    # /api/agent/stop → cancel（旧聊天入口）
    client = H.make_client(holder, agent=True)
    r = client.post('/api/agent/stop', json={'run_id': cur_run})
    assert r.status_code == 200, r.text
    rows = _events_of(USER.user_id, 'cancel')
    assert len(rows) == 1, rows
    assert rows[0]['payload']['source_kind'] == 'stop'
    assert str(rows[0]['run_id']) == cur_run
    agent_runtime.STOP.pop(cur_run, None)
