# -*- coding: utf-8 -*-
"""T5 验收：规则预筛 + 抽取字段 + 模型占位与失败兜底。

跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.chat import intake

DATA = Path(__file__).resolve().parent / 'data' / 'chitchat.txt'

TASK_PHRASES = [
    '@wang 下周一前把三季度预算执行分析发我',
    '请明天中午前把资金盘子说明整理好发群里',
    '后天上午十点前把会议材料发我',
    '本周五下班前提交调度会进度表',
    '下个月底前汇总全年预算执行情况',
    '请把上季度的数据核对一遍，明天给我',
    '12月31日前报送年度总结',
    '尽快把口径表整理出来发我',
    '需要你明天下午前确认材料模板',
    '本周内把资金盘子说明写出来',
]

SELF_PHRASES = [
    '我明天做报价表',
    '我明天交报告',
    '我周五来做汇报材料',
    '我负责这件事，下周一前弄完',
    '我后天上午处理清单',
    '我来整理数据，明天给你',
    '我本周写一份说明',
    '我下午发材料到群里',
    '我月底前完成台账',
    '我明天准备开会材料',
]


@pytest.fixture()
def model_calls(monkeypatch):
    calls = []

    def fake(text, base, model):
        calls.append((text, model))
        return {}

    monkeypatch.setenv('CHAT_INTAKE_MODEL', 'fake-model')
    monkeypatch.setattr(intake, '_model_extract', fake)
    return calls


def test_chitchat_skipped_without_model_calls(model_calls):
    lines = [line.strip() for line in DATA.read_text(encoding='utf-8').splitlines() if line.strip()]
    assert len(lines) >= 100
    hits = [line for line in lines if intake.rule_filter(line)['hit']]
    assert hits == []
    assert model_calls == []


def test_task_phrases_produce_drafts(monkeypatch):
    monkeypatch.delenv('CHAT_INTAKE_MODEL', raising=False)
    ok = 0
    for text in TASK_PHRASES:
        payload = intake.extract(text, {'login': 'me'})
        required = ('title', 'owner', 'due', 'standard', 'done_way', 'priority', 'basis')
        assert all(payload[k] for k in required), (text, payload)
        if text.lstrip().startswith('@'):
            assert payload['owner']['id'] == 'wang'
        ok += 1
    assert ok >= 9


def test_rule_only_without_model(monkeypatch):
    monkeypatch.delenv('CHAT_INTAKE_MODEL', raising=False)
    payload = intake.extract('请明天中午前把材料发我', {'login': 'a'})
    assert payload['owner'] == {'id': 'a', 'name': ''}
    assert payload['due'].startswith('20') and '+08:00' in payload['due']
    assert payload['title'].startswith('请') or payload['title']


def test_self_subject_owner_is_speaker(monkeypatch):
    monkeypatch.delenv('CHAT_INTAKE_MODEL', raising=False)
    for text in SELF_PHRASES:
        assert intake.extract(text, {'login': 'me'})['owner']['id'] == 'me'


def test_model_error_keeps_message(client, acting, chat_db, monkeypatch, caplog):
    """W125：模型报错/超时按规则降级——消息照常落库、确认条照常出。"""
    monkeypatch.setenv('CHAT_INTAKE_MODEL', 'fake-model')

    def boom(text, base, model):
        raise TimeoutError('model timeout')

    monkeypatch.setattr(intake, '_model_extract', boom)
    acting('a', 'A')
    cid = client.post('/api/chat/conversations',
                      json={'name': '识别群', 'members': ['b']}).json()['id']
    with caplog.at_level(logging.INFO):
        r = client.post('/api/chat/conversations/%d/messages' % cid,
                        json={'kind': 'text', 'body': {'text': '下周一前把材料发我'}})
    assert r.status_code == 201
    assert any('intake_model_fallback' in rec.message for rec in caplog.records)
    drafts = client.get('/api/chat/tasks/drafts',
                        params={'conversation_id': cid}).json()['items']
    assert len(drafts) == 1
    assert drafts[0]['payload']['model_used'] is False
