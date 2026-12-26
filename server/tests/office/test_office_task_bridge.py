# -*- coding: utf-8 -*-
"""MOD-01（B08）任务督办桥接：对话草稿→确认建任务→source_run_id；待办查询与催办。"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import text
from sqlalchemy import text as sa_text

import _mod01 as H
from app.core.database import chat_engine

USER = H.Actor('mod01_user', 8901, display_name='张三')


@pytest.fixture(autouse=True)
def env(monkeypatch):
    H.clean()
    H.seed()
    monkeypatch.setattr('app.agent.llm.chat_text', H.ok_llm)
    monkeypatch.setattr('app.chat.api._person',
                        lambda login: {'login': login, 'name': login, 'employee_id': 1})
    yield
    H.clean()


@pytest.fixture()
def holder():
    return {'actor': USER}


@pytest.fixture()
def client(holder):
    return H.make_client(holder, actions=True)


def _fake_intake(monkeypatch):
    calls = []

    def fake_maybe_draft(kind, text, *, message_id, conversation_id, login, name='',
                         is_group=False):
        calls.append({'text': text, 'message_id': message_id,
                      'conversation_id': conversation_id, 'login': login})
        payload = {'title': '预算分析', 'owner': {'id': login, 'name': '王建国'},
                   'due': '2026-12-25T18:00:00+08:00', 'basis': '周五前', 'priority': 'mid'}
        with chat_engine.begin() as conn:
            draft_id = int(conn.execute(sa_text(
                "INSERT INTO ad_chat.chat_task_draft (message_id, conversation_id, payload, "
                "status, created_by) VALUES (:m, :c, CAST(:p AS jsonb), 'pending', :by) "
                "RETURNING id"), {'m': int(message_id), 'c': int(conversation_id),
                                  'p': json.dumps(payload, ensure_ascii=False),
                                  'by': login}).scalar())
        return {'id': draft_id, 'draft_id': draft_id, 'title': '预算分析', 'created': True,
                'conversation_id': conversation_id, 'message_id': message_id,
                'payload': dict(payload)}

    monkeypatch.setattr('app.chat.intake.maybe_draft', fake_maybe_draft)
    return calls


def test_dispatch_draft_confirm_links_source_run_then_list_and_urge(client, monkeypatch):
    calls = _fake_intake(monkeypatch)
    ev = H.events(client, {'text': '周五前把预算分析给我'})
    route = H.ev_of(ev, 'route')
    assert route['intent_code'] == 'task.dispatch'
    fin = H.ev_of(ev, 'finish')
    run_id = fin['run_id']
    card = H.ev_of(ev, 'card')['card']
    assert card['type'] == 'task' and card['draft_id'] and card['status'] == 'pending', (fin, card)
    assert calls and calls[0]['login'] == 'mod01_user'
    draft_id = int(card['draft_id'])
    # 确认草稿 → 建任务；source_run_id 回指这轮 run
    r = client.post('/api/chat/tasks/%d/confirm' % draft_id, json={})
    assert r.status_code == 200, r.text
    task = r.json()['task']
    task_id = int(task['id'])
    with chat_engine.connect() as conn:
        src = conn.execute(text(
            'SELECT source_run_id FROM ad_chat.chat_task WHERE id = :i'),
            {'i': task_id}).scalar_one()
        assert str(src) == run_id
        pl = conn.execute(text(
            'SELECT payload FROM ad_chat.chat_task_draft WHERE id = :i'),
            {'i': draft_id}).scalar_one()
        assert pl.get('_source_run_id') == run_id
    # /api/chat/todo/my 与 /api/office/home 同口径
    my = client.get('/api/chat/todo/my')
    assert my.status_code == 200 and any(int(x['id']) == task_id
                                         for x in my.json()['items'])
    # 秘书对话查待办
    ev2 = H.events(client, {'text': '查一下我的待办'})
    fin2 = H.ev_of(ev2, 'finish')
    card2 = H.ev_of(ev2, 'card')['card']
    assert card2['type'] == 'task' and any(int(x['id']) == task_id for x in card2['items'])
    with chat_engine.connect() as conn:
        mr = conn.execute(text(
            "SELECT output FROM office.module_run WHERE run_id = CAST(:r AS uuid) "
            "AND module = 'task'"), {'r': fin2['run_id']}).mappings().one()
        assert any(int(x['id']) == task_id for x in mr['output']['facts']['tasks'])
    # 催办（负责人 王建国）
    ev3 = H.events(client, {'text': '催一下王建国'})
    card3 = H.ev_of(ev3, 'card')['card']
    assert card3['type'] == 'task' and card3['title'] == '已催办'
    with chat_engine.connect() as conn:
        n = conn.execute(text(
            "SELECT count(*) FROM ad_chat.chat_task_notice WHERE task_id = :i "
            "AND notice_type = 'urge'"), {'i': task_id}).scalar_one()
        assert n == 1
