# -*- coding: utf-8 -*-
"""RUN-01 验收（一）：intent_rule 配置驱动路由——默认种子、关键词/示例/槽位/优先级、
缺槽追问、未配置/无匹配明说、显式引用与追问。"""
from __future__ import annotations

import pytest
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import init as office_init
from app.office import intent as office_intent


class Actor:
    type = 'user'

    def __init__(self, username='run01_user', user_id=8801, is_admin=False, role='user'):
        self.username = username
        self.display_name = username
        self.user_id = user_id
        self.is_admin = bool(is_admin)
        self.role_codes = [role]
        self.permissions = {'search:query'}


def _clean():
    with chat_engine.begin() as conn:
        conn.execute(text(
            "DELETE FROM office.intent_rule WHERE (code = ANY(:codes) "
            "AND updated_by = 'seed') OR code LIKE 'T-RUN01-%'"),
            {'codes': list(office_intent.DEFAULT_CODES)})


@pytest.fixture(autouse=True)
def rules_env():
    office_init.ensure()
    _clean()
    office_intent.ensure_default_rules()
    yield
    _clean()


def test_default_seed_and_rule_routing(monkeypatch):
    # 再 seed 幂等
    assert office_intent.ensure_default_rules() == 0
    with chat_engine.connect() as conn:
        codes = {r[0] for r in conn.execute(text(
            "SELECT code FROM office.intent_rule WHERE code = ANY(:c)"),
            {'c': list(office_intent.DEFAULT_CODES)}).all()}
    assert set(office_intent.DEFAULT_CODES) <= codes

    actor = Actor()
    r = office_intent.route('周五前把分析给我', actor)
    assert r['intent_code'] == 'task.dispatch' and r['intent_rule_code'] == 'RT-TASK'
    assert r['module'] == 'task' and r['status'] == 'matched' and r['confidence'] > 0
    assert r['route_code'] == 'task.dispatch'

    w = office_intent.route('写本周周报', actor)
    assert w['intent_code'] == 'writing' and w['intent_rule_code'] == 'RT-WRITING'
    a = office_intent.route('有哪些超预算预警', actor)
    assert a['intent_code'] == 'alert.manage' and a['intent_rule_code'] == 'RT-ALERT'
    k = office_intent.route('设备验收要哪些材料', actor)
    assert k['intent_code'] == 'kb.ask' and k['intent_rule_code'] == 'RT-KB'
    act = office_intent.route('把工单101改成验收完成', actor)
    assert act['intent_code'] == 'action.write' and act['intent_rule_code'] == 'RT-ACTION'
    assert act['slots'].get('action') == 'workorder.update'
    assert act['slots'].get('object_id') == '101'
    assert act['slots'].get('work_status') == 10
    # QA-FIX-03 P1-2：中文状态别名（按真实可提交枚举 3/6/7/10）
    for txt, wid, expected in (
            ('把这个工单101改成已处理', '101', 10),
            ('把工单147改成已完工', '147', 7),
            ('把工单101改成待处理', '101', 3),
            ('把工单101改成施工中', '101', 6),
            ('把工单101改成完成', '101', 10)):
        rr = office_intent.route(txt, actor)
        assert rr['intent_code'] == 'action.write', (txt, rr)
        assert rr['slots'].get('action') == 'workorder.update', (txt, rr['slots'])
        assert rr['slots'].get('object_id') == wid, (txt, rr['slots'])
        assert rr['slots'].get('work_status') == expected, (txt, rr['slots'])
    # 不认识的状态词不猜（不写 work_status；由模块追问/明说）
    unk = office_intent.route('把工单101改成已驳回', actor)
    assert unk['intent_code'] == 'action.write'
    assert unk['slots'].get('work_status') is None
    assert unk['slots'].get('object_id') == '101'

    # 没有已发布指标：data.query 命中但缺 metric → ask，不瞎查
    q0 = office_intent.route('查一下预算执行', actor)
    assert q0['intent_code'] == 'data.query' and q0['status'] == 'ask'
    assert 'metric' in q0['missing_slots']

    # 有已发布指标/同义词：抽出 metric 槽位
    monkeypatch.setattr(
        'app.office.semantic.list_metrics',
        lambda a: [{'code': 'budget_exec_rate', 'name': '预算执行率',
                    'synonyms': ['预算执行', '执行率'], 'unit': '%', 'version_no': 1}])
    q = office_intent.route('查一下预算执行率', actor)
    assert q['intent_code'] == 'data.query' and q['status'] == 'matched'
    assert q['slots'].get('metric_code') == 'budget_exec_rate'
    assert q['slots'].get('metric') == '预算执行率'
    assert q['missing_slots'] == []


def test_priority_tie_break():
    actor = Actor()
    with chat_engine.begin() as conn:
        for code, pri, ic, module in (('T-RUN01-A', 500, 'kb.ask', 'kb'),
                                      ('T-RUN01-B', 100, 'writing', 'writing')):
            conn.execute(text("""
                INSERT INTO office.intent_rule
                    (code, name, intent_code, module, examples, keywords, required_slots,
                     slot_spec, capabilities, priority, enabled, config, version_no, updated_by)
                VALUES (:c, :n, :ic, :m, '[]'::jsonb, CAST(:kw AS jsonb), '[]'::jsonb,
                        '{}'::jsonb, '[]'::jsonb, :p, 1, '{}'::jsonb, 1, 'run01-test')"""), {
                'c': code, 'n': code, 'ic': ic, 'm': module,
                'kw': '[{"word":"优先级测试","weight":2}]', 'p': pri})
    a = office_intent.route('请做优先级测试', actor)
    assert a['intent_rule_code'] == 'T-RUN01-A' and a['intent_code'] == 'kb.ask'
    assert a['module'] == 'kb'


def test_missing_slots_for_default_and_custom_rule():
    actor = Actor()
    r = office_intent.route('查一下预算执行', actor)
    assert r['status'] == 'ask' and r['missing_slots'] == ['metric']
    assert 'metric' in (r.get('message') or '') or '槽位' in (r.get('message') or '')

    with chat_engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO office.intent_rule
                (code, name, intent_code, module, examples, keywords, required_slots,
                 slot_spec, capabilities, priority, enabled, config, version_no, updated_by)
            VALUES ('T-RUN01-SLOT', '缺槽位测试', 'task.dispatch', 'task', '[]'::jsonb,
                    CAST(:kw AS jsonb), '["owner"]'::jsonb, '{}'::jsonb, '[]'::jsonb,
                    600, 1, '{}'::jsonb, 1, 'run01-test')"""),
            {'kw': '[{"word":"测试派活","weight":2}]'})
    r2 = office_intent.route('测试派活', actor)
    assert r2['intent_rule_code'] == 'T-RUN01-SLOT'
    assert r2['status'] == 'ask' and r2['missing_slots'] == ['owner']


def test_unconfigured_unmatched_and_fallback():
    actor = Actor()
    with chat_engine.begin() as conn:
        conn.execute(text(
            "UPDATE office.intent_rule SET enabled = 0 WHERE updated_by = 'seed' "
            "AND code = ANY(:codes)"), {'codes': list(office_intent.DEFAULT_CODES)})
    r = office_intent.route('随便说一句', actor)
    assert r['status'] == 'not_configured' and r['intent_code'] == ''
    assert '未配置' in (r.get('message') or '')

    # 只留 data.query（无兜底），无匹配 → unmatched
    with chat_engine.begin() as conn:
        conn.execute(text(
            "UPDATE office.intent_rule SET enabled = CASE WHEN code = 'RT-DATA-QUERY' "
            "THEN 1 ELSE 0 END WHERE updated_by = 'seed' AND code = ANY(:codes)"),
            {'codes': list(office_intent.DEFAULT_CODES)})
    r2 = office_intent.route('完全没有关键词的一句话', actor)
    assert r2['status'] == 'unmatched' and r2['intent_code'] == ''
    assert '没有匹配' in (r2.get('message') or '')

    # 打开兜底 → fallback（matched_by=fallback，回答里会明说没匹配到明确路由）
    with chat_engine.begin() as conn:
        conn.execute(text(
            "UPDATE office.intent_rule SET enabled = 1 WHERE updated_by = 'seed' "
            "AND code = 'RT-CHAT-SMALLTALK'"))
    r3 = office_intent.route('完全没有关键词的一句话', actor)
    assert r3['status'] == 'fallback' and r3['matched_by'] == 'fallback'
    assert r3['intent_code'] == 'chat.smalltalk'


def test_explicit_refs_and_followup_previous_route(monkeypatch):
    actor = Actor()
    t = office_intent.route('查一下我的待办', actor, todo_ref='task:7')
    assert t['matched_by'] == 'explicit' and t['intent_code'] == 'task.dispatch'
    assert t['confidence'] == 1.0 and t['intent_rule_id'] is None
    a = office_intent.route('把工单101改成验收完成', actor, draft_id=12)
    assert a['matched_by'] == 'explicit' and a['intent_code'] == 'action.write'
    assert a['slots'].get('draft_id') == '12'

    monkeypatch.setattr(
        'app.office.semantic.list_metrics',
        lambda a: [{'code': 'budget_exec_rate', 'name': '预算执行率',
                    'synonyms': ['预算执行'], 'unit': '%', 'version_no': 1}])
    prev = office_intent.route('查一下预算执行率', actor)
    nxt = office_intent.route('那上个月呢', actor, previous_route=prev)
    assert nxt['matched_by'] == 'followup' and nxt['intent_code'] == 'data.query'
    assert nxt['intent_rule_code'] == 'RT-DATA-QUERY'
    assert nxt['slots'].get('metric_code') == 'budget_exec_rate'
    assert nxt['slots'].get('time')  # 抽出上个月
    # 没有上一轮 → 明说缺上下文
    lone = office_intent.route('那上个月呢', actor, previous_route=None)
    assert lone['status'] == 'ask' and 'context' in lone['missing_slots']
