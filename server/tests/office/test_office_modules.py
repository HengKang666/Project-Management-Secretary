# -*- coding: utf-8 -*-
"""MOD-01（B08）模块适配：问数卡/口径版本/引用、模块功能码门禁、未配置明说。"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import text

import _mod01 as H
from app.core.database import chat_engine

USER = H.Actor('mod01_user', 8901)
NODATA = H.Actor('mod01_nodata', 8902, role='mod01_nodata')


@pytest.fixture(autouse=True)
def env(monkeypatch):
    H.clean()
    H.seed()
    monkeypatch.setattr('app.agent.llm.chat_text', H.ok_llm)
    yield
    H.clean()


@pytest.fixture()
def holder():
    return {'actor': USER}


@pytest.fixture()
def client(holder):
    return H.make_client(holder, actions=True)


def _metrics(*codes):
    names = {'wo_count': '工单数', 'wo_budget_total': '工单预算总额',
             'budget_result_amount': '预算金额'}
    return [{'code': c, 'name': names[c], 'unit': '个', 'version_no': 1,
             'synonyms': [names[c]]} for c in codes]


def _patch_semantic(monkeypatch, *, status='ok', rows=None):
    monkeypatch.setattr('app.office.semantic.list_metrics',
                        lambda a: _metrics('wo_count', 'wo_budget_total',
                                           'budget_result_amount'))
    calls = []

    def fake_query(actor, params, trial=False):
        calls.append(dict(params))
        code = params.get('metric_code') or ''
        if status != 'ok':
            return {'status': status}
        name = {'wo_count': '工单数', 'wo_budget_total': '工单预算总额',
                'budget_result_amount': '预算金额'}.get(code, code)
        return {
            'status': 'ok',
            'metric': {'code': code, 'name': name, 'version_no': 1, 'version_id': 11,
                       'unit': '个', 'definition': name + '口径', 'trial': False},
            'columns': ['count'], 'rows': rows if rows is not None else [{'count': 7}],
            'row_count': 1,
            'source': {'datasets': [{'id': 1, 'code': 'wo', 'name': '工单数据集'}],
                       'data_time': '2026-12-01'},
            'scope': {'mode': 'all', 'scope_kind': 'all', 'policy_id': 1,
                      'row_limit': 100, 'limit': 100},
        }

    monkeypatch.setattr('app.office.semantic.query', fake_query)
    return calls


def test_data_module_card_metric_version_citation_and_chat_message(client, monkeypatch):
    calls = _patch_semantic(monkeypatch)

    def fake_llm(messages, model=None, max_tokens=None, extra_body=None):
        content = messages[-1]['content']
        if 'wo_count' in content or '工单数' in content:
            return json.dumps({'answer': '工单数为 7。', 'citations': [1],
                               'unsure': False}, ensure_ascii=False)
        return H.ok_llm(messages)

    monkeypatch.setattr('app.agent.llm.chat_text', fake_llm)
    ev = H.events(client, {'text': '查一下工单数'})
    route = H.ev_of(ev, 'route')
    assert route['intent_code'] == 'data.query'
    assert route['slots'].get('metric_code') == 'wo_count'
    fin = H.ev_of(ev, 'finish')
    assert fin['guard']['model'] == 'ok' and '7' in fin['answer']
    card = H.ev_of(ev, 'card')['card']
    assert card['type'] == 'data_table' and card['run_id'] == fin['run_id']
    assert card['metric_codes'] == ['wo_count']
    assert card['metric']['version_no'] == 1
    assert card['rows'] == [{'count': 7}]
    assert card['source']['datasets'][0]['code'] == 'wo'
    assert card['data_time'] == '2026-12-01'
    cite = H.ev_of(ev, 'citation')
    assert cite['citation_type'] == 'metric' and cite['seq'] == 1
    assert calls and calls[0]['metric_code'] == 'wo_count'
    # run / module_run / run_citation / 消息卡片
    with chat_engine.connect() as conn:
        run = conn.execute(text(
            'SELECT intent_code, answer_snapshot, route_trace FROM qa.agent_run '
            'WHERE id = CAST(:r AS uuid)'), {'r': fin['run_id']}).mappings().one()
        assert run['intent_code'] == 'data.query'
        assert run['answer_snapshot']['citations'][0]['citation_type'] == 'metric'
        mr = conn.execute(text(
            "SELECT output FROM office.module_run WHERE run_id = CAST(:r AS uuid) "
            "AND module = 'data' ORDER BY id DESC LIMIT 1"),
            {'r': fin['run_id']}).mappings().one()
        assert mr['output']['facts']['metric']['version_no'] == 1
        assert conn.execute(text(
            'SELECT count(*) FROM office.run_citation WHERE run_id = CAST(:r AS uuid)'),
            {'r': fin['run_id']}).scalar_one() == 1
        conv_id = H.ev_of(ev, 'run')['conversation_id']
        card_json = conn.execute(text(
            "SELECT card_json FROM ad_chat.chat_message WHERE conversation_id = :c "
            "AND sender_kind = 'bot' ORDER BY id DESC LIMIT 1"), {'c': conv_id}).scalar_one()
        assert card_json['type'] == 'data_table' and card_json['run_id'] == fin['run_id']


def test_data_unconfigured_says_not_configured_no_number(client, monkeypatch):
    _patch_semantic(monkeypatch, status='not_configured')
    ev = H.events(client, {'text': '查一下工单数'})
    route = H.ev_of(ev, 'route')
    assert route['intent_code'] == 'data.query' and route['status'] == 'matched'
    fin = H.ev_of(ev, 'finish')
    assert '未配置口径' in fin['answer']
    card = H.ev_of(ev, 'card')['card']
    assert card['type'] != 'data_table'
    assert not [e for e in ev if e.get('type') == 'citation']


def test_module_function_gate_blocks_data(client, holder, monkeypatch):
    _patch_semantic(monkeypatch)
    with chat_engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO office.function_grant (role_code, function_code, allowed, updated_by) "
            "VALUES ('mod01_nodata', 'office.module.data_query', false, 'mod01_test') "
            "ON CONFLICT (role_code, function_code) DO UPDATE SET allowed = false, "
            "updated_by = 'mod01_test'"))
    holder['actor'] = NODATA
    ev = H.events(client, {'text': '查一下工单数'})
    route = H.ev_of(ev, 'route')
    assert route['intent_code'] == 'data.query'
    fin = H.ev_of(ev, 'finish')
    assert '没有使用' in fin['answer'] and '功能权限' in fin['answer']
    assert 'office.module.data_query' in fin['answer']
    assert any(e.get('type') == 'error' and e.get('code') == 'FUNCTION_FORBIDDEN' for e in ev)
    assert not [e for e in ev if e.get('type') == 'tool-call-start']
    assert H.ev_of(ev, 'card')['card']['type'] != 'data_table'
