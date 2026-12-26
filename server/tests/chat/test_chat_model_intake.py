# -*- coding: utf-8 -*-
"""W125 验收：群内任务识别接外网模型（规则预筛 → 模型抽取 → 依据片段）。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

import json
import time

SENTENCE = '下周一前把三季度预算执行分析发我，数据口径按上次那张表'


def _group(client, acting, members=('b',)):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': '模型群', 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _send(client, acting, cid, body):
    acting('a', 'A')
    started = time.monotonic()
    r = client.post('/api/chat/conversations/%d/messages' % cid,
                    json={'kind': 'text', 'body': {'text': body}})
    return r, time.monotonic() - started


def _pending(client, cid):
    r = client.get('/api/chat/tasks/drafts',
                   params={'conversation_id': cid, 'status': 'pending'})
    return r.json()['items']


def _fake_model(monkeypatch, payload: dict, delay: float = 0.0):
    from app.agent import llm

    calls = {'n': 0}

    def fake(messages, model=None, max_tokens=None, extra_body=None):
        calls['n'] += 1
        calls['extra_body'] = extra_body
        if delay:
            time.sleep(delay)
        return json.dumps(payload, ensure_ascii=False)

    monkeypatch.setattr(llm, 'chat_text', fake)
    return calls


def test_model_extract_is_used(client, acting, chat_db, monkeypatch):
    from datetime import datetime, timedelta

    monkeypatch.setenv('CHAT_INTAKE_MODEL', 'deepseek-v4.1-flash')
    # 模型给的截止时间跑成「过去时间」时 _guard_due 会丢弃；用明天的 17:00 保持确定性
    due_at = (datetime.now().astimezone().replace(hour=17, minute=0, second=0, microsecond=0)
              + timedelta(days=1)).isoformat()
    _fake_model(monkeypatch, {
        'is_task': True,
        'title': '三季度预算执行分析',
        'owner_login': None,
        'due_at': due_at,
        'done_way': '按上次口径表汇总成一页结论',
        'standard': '材料发出且对方确认收到',
        'basis': '数据口径按上次那张表',
        'priority': 'high',
    })
    cid = _group(client, acting)
    r, elapsed = _send(client, acting, cid, SENTENCE)
    assert r.status_code == 201
    assert elapsed < 2.0, elapsed
    payload = _pending(client, cid)[0]['payload']
    assert payload['model_used'] is True
    assert payload['model_ms'] >= 0
    assert payload['title'] == '三季度预算执行分析'
    assert payload['due'] == due_at
    assert payload['priority'] == 'high'
    assert payload['basis'] == '数据口径按上次那张表'


def test_model_basis_must_be_substring(client, acting, chat_db, monkeypatch):
    monkeypatch.setenv('CHAT_INTAKE_MODEL', 'deepseek-v4.1-flash')
    _fake_model(monkeypatch, {
        'is_task': True, 'title': '预算分析', 'due_at': None,
        'basis': '这是模型编的依据，原文里没有',           # 不是原话子串
        'priority': 'mid',
    })
    from app.chat import intake

    payload = intake.extract(SENTENCE, {'login': 'a'})
    assert payload['model_used'] is True
    assert payload['basis'] == '下周一前'                  # 编造片段被丢弃，回落到规则依据


def test_model_not_task_creates_no_draft(client, acting, chat_db, monkeypatch):
    monkeypatch.setenv('CHAT_INTAKE_MODEL', 'deepseek-v4.1-flash')
    calls = _fake_model(monkeypatch, {'is_task': False, 'title': '', 'basis': ''})
    cid = _group(client, acting)
    r, _ = _send(client, acting, cid, SENTENCE)
    assert r.status_code == 201
    assert calls['n'] == 1
    assert _pending(client, cid) == []


def test_model_timeout_falls_back_to_rules(client, acting, chat_db, monkeypatch):
    monkeypatch.setenv('CHAT_INTAKE_MODEL', 'deepseek-v4.1-flash')
    monkeypatch.setenv('CHAT_INTAKE_TIMEOUT', '0.1')
    _fake_model(monkeypatch, {'is_task': True, 'title': '不该用'}, delay=1.0)
    cid = _group(client, acting)
    r, elapsed = _send(client, acting, cid, SENTENCE)
    assert r.status_code == 201
    assert elapsed < 1.0, elapsed                          # 超时立即出确认条
    payload = _pending(client, cid)[0]['payload']
    assert payload['model_used'] is False
    assert payload['title'].startswith('下周一前把三季度预算执行分析')


def test_chitchat_never_calls_model(client, acting, chat_db, monkeypatch):
    monkeypatch.setenv('CHAT_INTAKE_MODEL', 'deepseek-v4.1-flash')
    calls = _fake_model(monkeypatch, {'is_task': True, 'title': '不该被用'})
    cid = _group(client, acting)
    r, elapsed = _send(client, acting, cid, '今天天气不错')
    assert r.status_code == 201
    assert calls['n'] == 0
    assert _pending(client, cid) == []


def test_maybe_level_goes_to_model(client, acting, chat_db, monkeypatch):
    """W131：没有时间/派工词、但有交付动作 → 送模型判，模型说是就出确认条。"""
    monkeypatch.setenv('CHAT_INTAKE_MODEL', 'deepseek-v4.1-flash')
    calls = _fake_model(monkeypatch, {
        'is_task': True, 'title': '把审计问题清单列出来', 'due_at': None,
        'basis': '把审计问题清单列出来给我', 'priority': 'mid'})
    cid = _group(client, acting)
    r, elapsed = _send(client, acting, cid, '把审计问题清单列出来给我')
    assert r.status_code == 201
    assert calls['n'] == 1
    items = _pending(client, cid)
    assert len(items) == 1
    assert items[0]['payload']['model_used'] is True


def test_maybe_level_without_model_does_not_guess(client, acting, chat_db,
                                                  monkeypatch):
    monkeypatch.delenv('CHAT_INTAKE_MODEL', raising=False)
    cid = _group(client, acting)
    _send(client, acting, cid, '把审计问题清单列出来给我')
    assert _pending(client, cid) == []


def test_maybe_level_model_says_not_task(client, acting, chat_db, monkeypatch):
    monkeypatch.setenv('CHAT_INTAKE_MODEL', 'deepseek-v4.1-flash')
    calls = _fake_model(monkeypatch, {'is_task': False, 'title': '', 'basis': ''})
    cid = _group(client, acting)
    _send(client, acting, cid, '把审计问题清单列出来给我')
    assert calls['n'] == 1
    assert _pending(client, cid) == []


def test_group_chitchat_20_no_draft_no_message(client, acting, chat_db, monkeypatch):
    monkeypatch.setenv('CHAT_INTAKE_MODEL', 'deepseek-v4.1-flash')
    calls = _fake_model(monkeypatch, {'is_task': True, 'title': '不该被用'})
    cid = _group(client, acting)
    lines = ['今天天气不错', '中午吃啥', '哈哈哈', '收到', '好的', '辛苦了', '在吗',
             '谢谢大家', '这个图好看', '嗯嗯', '知道了', '早点下班', '外面下雨了',
             '有人一起吃饭吗', '刚看到消息', '我这边没问题', '晚点说', '好的收到',
             '马上到', '这个太慢了']
    for line in lines:
        _send(client, acting, cid, line)
    assert calls['n'] == 0
    assert _pending(client, cid) == []
    msgs = client.get('/api/chat/conversations/%d/messages' % cid).json()['items']
    assert [m for m in msgs if m['sender_kind'] in ('bot', 'system')] == []
