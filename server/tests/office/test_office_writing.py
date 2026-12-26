# -*- coding: utf-8 -*-
"""MOD-01（B08）智能写作：模板+数据/知识注入、docx 产出、引用、模型降级、不改已有文档。"""
from __future__ import annotations

import io
import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

import _mod01 as H
from app.core.database import chat_engine

USER = H.Actor('mod01_user', 8901)
OTHER = H.Actor('mod01_other', 8902)
ADMIN = H.Actor('mod01_admin', 8909, is_admin=True, role='admin')


def _valid_sections(messages, model=None, max_tokens=None, extra_body=None):
    content = messages[-1]['content']
    body = '本周完成工单 12 条 [1]。' if '工单数' in content or 'wo_count' in content \
        else '本周工作按计划推进。'
    return json.dumps({'title': '本周工作周报', 'sections': [
        {'heading': '本周完成', 'body': body},
        {'heading': '主要数据', 'body': '主要数据见正文引用。'},
        {'heading': '存在问题', 'body': '暂无。'},
        {'heading': '下周计划', 'body': '继续推进。'}]}, ensure_ascii=False)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    H.clean()
    H.seed()
    monkeypatch.setattr('app.agent.llm.chat_text', _valid_sections)
    monkeypatch.setattr('app.chat.api._person',
                        lambda login: {'login': login, 'name': login, 'employee_id': 1})
    yield
    H.clean()


@pytest.fixture()
def holder():
    return {'actor': USER}


@pytest.fixture()
def client(holder):
    return H.make_client(holder)


def _patch_semantic(monkeypatch, *, status='ok', frequency='year'):
    metrics = [{'code': 'wo_count', 'name': '工单数', 'unit': '个', 'version_no': 1,
                'synonyms': ['工单数']},
               {'code': 'wo_budget_total', 'name': '工单预算总额', 'unit': '元',
                'version_no': 1, 'synonyms': ['工单预算总额']}]
    monkeypatch.setattr('app.office.semantic.list_metrics', lambda a: metrics)
    calls = []

    def fake_get_metric(actor, code):
        name = {'wo_count': '工单数', 'wo_budget_total': '工单预算总额'}.get(code, code)
        return {'code': code, 'name': name,
                'version': {'version_no': 1, 'frequency': frequency,
                            'time_field': 'year' if frequency == 'year' else 'create_time'}}

    monkeypatch.setattr('app.office.semantic.get_metric', fake_get_metric)

    def fake_query(actor, params, trial=False):
        calls.append(dict(params))
        code = params.get('metric_code') or ''
        if status != 'ok':
            return {'status': status}
        name = {'wo_count': '工单数', 'wo_budget_total': '工单预算总额'}.get(code, code)
        return {'status': 'ok',
                'metric': {'code': code, 'name': name, 'version_no': 1, 'version_id': 21,
                           'unit': '个', 'definition': name + '口径', 'trial': False},
                'columns': ['count'], 'rows': [{'count': 12}], 'row_count': 1,
                'source': {'datasets': [{'id': 1, 'code': 'wo', 'name': '工单数据集'}],
                           'data_time': '2026-12-01'},
                'scope': {'mode': 'all', 'scope_kind': 'all'}}

    monkeypatch.setattr('app.office.semantic.query', fake_query)
    return calls


def _patch_kb_hit(monkeypatch):
    def fake_search(actor=None, query='', top_k=6, kb_ids=None, **kw):
        return {'hit': True, 'total': 1, 'truncated': False, 'note': '',
                'citations': [{'n': 1, 'doc_id': 9001, 'chunk_id': 9101,
                               'doc_name': 'MOD01验收制度', 'version_no': 2,
                               'effective_date': '2026-01-01',
                               'heading_path': '第三章 验收',
                               'snippet': '设备验收应提交验收单、发票、合同。',
                               'has_conflict': False}]}

    monkeypatch.setattr('app.services.kb_citations.search_citations', fake_search)


def _docx_text(path):
    import docx

    d = docx.Document(str(path))
    paras = [p.text for p in d.paragraphs]
    cells = [c.text for t in d.tables for row in t.rows for c in row.cells]
    return '\n'.join(paras + cells), d


def test_weekly_report_with_data_kb_citations_docx_and_render(client, holder, monkeypatch):
    calls = _patch_semantic(monkeypatch)
    _patch_kb_hit(monkeypatch)
    with chat_engine.connect() as conn:
        docs_before = conn.execute(text('SELECT count(*) FROM kb.document')).scalar_one()
    r = client.post('/api/office/writing/draft', json={
        'template_code': 'weekly_report', 'topic': '写本周周报', 'period': '2026-12',
        'data_refs': ['wo_count']})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done' and body['template_code'] == 'weekly_report'
    draft = body['draft']
    assert draft['kind'] == 'docx' and draft['name'].endswith('.docx')
    assert draft['url'].startswith('/api/files/') and draft['file_id']
    assert body['model_status'] == 'ok'
    assert any(c['citation_type'] == 'metric' and c['seq'] == 1 for c in body['citations'])
    assert any(c['citation_type'] == 'chunk' and c['title'] == 'MOD01验收制度'
               for c in body['citations'])
    assert body['data'] and body['data'][0]['rows'] == [{'count': 12}]
    assert '已生成' in body['message'] and '未改动任何已有文档' in body['message']
    assert calls and calls[0]['metric_code'] == 'wo_count'
    # 文件真实落盘且是 docx，含正文与系统提示
    from app.secretary import doc_files

    meta = doc_files.load(draft['file_id'], USER.user_id)
    path = doc_files.orig_path(meta)
    doc_text, d = _docx_text(path)
    assert '本周完成工单 12 条' in doc_text
    assert '本文件由系统辅助生成' in doc_text
    assert len(d.tables) >= 1
    # run/module_run/module citations/answer_snapshot
    run_id = body['run_id']
    with chat_engine.connect() as conn:
        run = conn.execute(text(
            'SELECT user_id, intent_code, answer_snapshot FROM qa.agent_run '
            'WHERE id = CAST(:r AS uuid)'), {'r': run_id}).mappings().one()
        assert run['user_id'] == USER.user_id and run['intent_code'] == 'writing'
        assert run['answer_snapshot']['guard'] == 'ok'
        mr = conn.execute(text(
            "SELECT output FROM office.module_run WHERE run_id = CAST(:r AS uuid) "
            "AND module = 'writing'"), {'r': run_id}).mappings().one()
        assert mr['output']['facts']['draft']['file_id'] == draft['file_id']
        assert conn.execute(text(
            'SELECT count(*) FROM office.run_citation WHERE run_id = CAST(:r AS uuid)'),
            {'r': run_id}).scalar_one() == len(body['citations'])
        assert conn.execute(text('SELECT count(*) FROM kb.document')).scalar_one() == docs_before
    # 本人/管理员可看，他人 403
    assert client.get('/api/office/writing/%s' % run_id).status_code == 200
    holder['actor'] = OTHER
    denied = client.get('/api/office/writing/%s' % run_id)
    assert denied.status_code == 403 and denied.json()['detail']['code'] == 'NOT_RUN_OWNER'
    holder['actor'] = ADMIN
    assert client.get('/api/office/writing/%s' % run_id).status_code == 200
    holder['actor'] = USER
    # 回放能看到这条 run（HTTP 写作 run 也落 qa.agent_run）
    rp = client.get('/api/office/runs/%s' % run_id)
    assert rp.status_code == 200, rp.text
    assert any(m['module'] == 'writing' for m in rp.json()['module_runs'])
    # 重新渲染 md
    rr = client.post('/api/office/writing/%s/render' % run_id, json={'format': 'md'})
    assert rr.status_code == 200, rr.text
    md = rr.json()['draft']
    assert md['kind'] == 'md' and md['name'].endswith('.md')
    assert '本周工作周报' in doc_files.orig_path(
        doc_files.load(md['file_id'], USER.user_id)).read_text(encoding='utf-8')
    # AC-49：对这份写作 run 记隐式信号（前端 beacon adopt）
    fb = client.post('/api/office/feedback/implicit',
                     json={'signal_type': 'adopt', 'run_id': run_id})
    assert fb.status_code in (200, 201), fb.text
    assert fb.json().get('ok') is True
    with chat_engine.connect() as conn:
        assert conn.execute(text(
            "SELECT count(*) FROM office.feedback_event WHERE run_id = CAST(:r AS uuid) "
            "AND signal_type = 'adopt'"), {'r': run_id}).scalar_one() >= 1


def test_writing_model_unavailable_invalid_and_no_data_fallback(client, monkeypatch):
    _patch_semantic(monkeypatch, status='not_configured')

    def boom(*a, **k):
        raise RuntimeError('model down')

    monkeypatch.setattr('app.agent.llm.chat_text', boom)
    r = client.post('/api/office/writing/draft', json={
        'template_code': 'approval_opinion', 'topic': '关于设备验收的审批意见',
        'sources': []})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b['status'] == 'done' and b['model_status'] == 'model_unavailable'
    assert '模型暂时不可用' in b['message'] and '不代签' in b['message']
    assert b['draft']['kind'] == 'docx'
    got = client.get('/api/office/writing/%s' % b['run_id']).json()
    joined = '\n'.join(s['body'] for s in got['facts']['sections'])
    assert '不代签' in joined and '提交仍回原业务系统' in joined

    monkeypatch.setattr('app.agent.llm.chat_text', lambda *a, **k: '这不是 JSON')
    r2 = client.post('/api/office/writing/draft', json={
        'template_code': 'notice', 'topic': '设备验收工作通知', 'sources': []})
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2['status'] == 'done' and b2['model_status'] == 'model_output_invalid'
    assert '模型输出未通过' in b2['message']
    assert b2['draft']['kind'] == 'docx'

    def no_numbers(*a, **k):
        return json.dumps({'title': '本周工作周报', 'sections': [
            {'heading': '本周完成', 'body': '本周工作按计划推进。'}]}, ensure_ascii=False)

    monkeypatch.setattr('app.agent.llm.chat_text', no_numbers)
    r3 = client.post('/api/office/writing/draft', json={
        'template_code': 'weekly_report', 'topic': '写本周周报', 'period': '2026-12',
        'data_refs': ['wo_count']})
    assert r3.status_code == 200, r3.text
    b3 = r3.json()
    assert b3['status'] == 'done'
    assert b3['data'] and b3['data'][0]['status'] == 'not_configured'
    assert '未写入任何数字' in b3['message']


def test_secretary_writing_turn_lands_doc_card_in_chat_message(client, monkeypatch):
    calls = _patch_semantic(monkeypatch)
    _patch_kb_hit(monkeypatch)
    ev = H.events(client, {'text': '写本周周报'})
    route = H.ev_of(ev, 'route')
    assert route['intent_code'] == 'writing'
    assert route['slots'].get('template_code') == 'weekly_report'
    fin = H.ev_of(ev, 'finish')
    card = H.ev_of(ev, 'card')['card']
    assert card['type'] == 'doc' and card['run_id'] == fin['run_id']
    draft = card['draft']
    assert draft['file_id'] and draft['name'].endswith('.docx')
    assert calls and len(calls) >= 1
    assert any(e.get('type') == 'citation' for e in ev)
    conv_id = H.ev_of(ev, 'run')['conversation_id']
    with chat_engine.connect() as conn:
        cj = conn.execute(text(
            "SELECT card_json FROM ad_chat.chat_message WHERE conversation_id = :c "
            "AND sender_kind = 'bot' ORDER BY id DESC LIMIT 1"),
            {'c': conv_id}).scalar_one()
        assert cj['type'] == 'doc' and cj['run_id'] == fin['run_id']
        assert cj['draft']['file_id'] == draft['file_id']
        mr = conn.execute(text(
            "SELECT output FROM office.module_run WHERE run_id = CAST(:r AS uuid) "
            "AND module = 'writing'"), {'r': fin['run_id']}).mappings().one()
        assert mr['output']['facts']['draft']['file_id'] == draft['file_id']
        assert conn.execute(text(
            'SELECT count(*) FROM office.run_citation WHERE run_id = CAST(:r AS uuid)'),
            {'r': fin['run_id']}).scalar_one() >= 2


def test_writing_function_permission_denied(client, holder):
    with chat_engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO office.function_grant (role_code, function_code, allowed, updated_by) "
            "VALUES ('mod01_nowrite', 'office.module.writing', false, 'mod01_test') "
            "ON CONFLICT (role_code, function_code) DO UPDATE SET allowed = false, "
            "updated_by = 'mod01_test'"))
    holder['actor'] = H.Actor('mod01_nowrite', 8903, role='mod01_nowrite')
    r = client.post('/api/office/writing/draft', json={
        'template_code': 'notice', 'topic': '设备验收工作通知'})
    assert r.status_code == 403
    assert r.json()['detail']['function_code'] == 'office.module.writing'


def test_http_writing_default_auto_data_and_weekly_period_fallback(client, monkeypatch):
    """QA-FIX-03 P1-4：HTTP 省略 data_refs 也自动取数；年度粒度周报写明数据期间，非本周。"""
    calls = _patch_semantic(monkeypatch, frequency='year')

    def no_numbers(*a, **k):
        return json.dumps({'title': '本周工作周报', 'sections': [
            {'heading': '本周完成', 'body': '本周工作按计划推进。'}]}, ensure_ascii=False)

    monkeypatch.setattr('app.agent.llm.chat_text', no_numbers)
    year = str(datetime.now().year)
    r = client.post('/api/office/writing/draft', json={
        'template_code': 'weekly_report', 'topic': '本周工作', 'format': 'docx',
        'sources': []})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done'
    assert body['data'] and all(d['status'] == 'ok' for d in body['data'])
    assert len(body['data']) == 2                                # 自动取全部可用指标（≤3）
    assert calls and all(c.get('period') == year for c in calls)
    assert all(c.get('time_from') is None and c.get('time_to') is None for c in calls)
    for d in body['data']:
        assert d['period'] == year and d['data_granularity'] == 'year'
        assert '年度粒度' in d['period_note'] and '非本周' in d['period_note']
    metric_cites = [c for c in body['citations'] if c['citation_type'] == 'metric']
    assert len(metric_cites) == 2
    assert '数据期间说明' in body['message'] and '非本周' in body['message']
    # 草稿/回放里也写明数据期间，并有数据说明章节
    got = client.get('/api/office/writing/%s' % body['run_id']).json()
    facts = got['facts']
    assert facts['period_notes']
    assert any(s['heading'] == '数据说明' and '非本周' in s['body']
               for s in facts['sections'])
    # docx 可下载且正文写明数据期间（不能把全年数字当本周）
    from app.secretary import doc_files

    draft = body['draft']
    text, d = _docx_text(doc_files.orig_path(doc_files.load(draft['file_id'], USER.user_id)))
    assert '数据说明' in text and '年度粒度' in text and '非本周' in text
    assert '数据期间' in text
    assert draft['kind'] == 'docx' and draft['name'].endswith('.docx')
    assert len(d.tables) >= 1


def test_writing_weekly_uses_week_range_when_metric_supports_week(client, monkeypatch):
    """QA-FIX-03 P1-4：指标支持周/日粒度时周报按本周日期范围取数。"""
    calls = _patch_semantic(monkeypatch, frequency='week')

    def no_numbers(*a, **k):
        return json.dumps({'title': '本周工作周报', 'sections': [
            {'heading': '本周完成', 'body': '本周工作按计划推进。'}]}, ensure_ascii=False)

    monkeypatch.setattr('app.agent.llm.chat_text', no_numbers)
    r = client.post('/api/office/writing/draft', json={
        'template_code': 'weekly_report', 'topic': '写本周周报', 'sources': []})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['status'] == 'done' and body['data']
    assert calls and all(c.get('time_from') and c.get('time_to') and not c.get('period')
                         for c in calls)
    for c in calls:
        start = datetime.fromisoformat(c['time_from'])
        end = datetime.fromisoformat(c['time_to'])
        assert (end - start).days == 6
        assert start.weekday() == 0                        # 周一 ~ 周日
    for d in body['data']:
        assert d['data_granularity'] == 'week'
        assert '本周' in (d['data_period'] or '')
        assert not d.get('period_note')
    assert [c for c in body['citations'] if c['citation_type'] == 'metric']
