# -*- coding: utf-8 -*-
"""W68 验收：advice 异步回填（POST 不等模型）+ WS draft_update。

单测不连真模型：`conftest.fake_people` 已把 `advice._model_advice` 换成抛错，
所以后台默认走模板；要测模型成功/慢，用例里自己再 patch。
跑法： cd server && python -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

import time

import pytest

from app.chat import draft_advice as _draft_advice

_REAL_SCHEDULE = _draft_advice.schedule

SENTENCE = '下周一前把三季度预算执行分析发我，数据口径按上次那张表。'
KEYS = {'steps', 'basis', 'risks', 'missing'}
# T12 起 advice 多两个键：知识库出处 sources + 无出处标记 generic
T12_KEYS = {'sources', 'generic'}
# W118 起多一个 trace：引擎/耗时/命中文档（写进任务事件，用来展示「查了什么」）
TRACE_KEYS = {'trace'}
FULL_KEYS = KEYS | T12_KEYS | TRACE_KEYS

MODEL_ADVICE = {
    'steps': ['找王建国确认口径表版本', '按九月口径汇总数据', '出一页结论加附表'],
    'basis': ['原话：下周一前', '原话：口径按上次那张表'],
    'risks': ['口径表可能已更新'],
    'missing': ['九月口径表最新版'],
}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, fake_people):
    monkeypatch.delenv('CHAT_INTAKE_MODEL', raising=False)
    monkeypatch.setattr(_draft_advice, 'schedule', _REAL_SCHEDULE)
    # 单测不连知识库检索：默认按「没查到」走（generic=True），
    # 需要验证有出处路径的用例自己再 patch。
    from app.chat import advice as chat_advice

    monkeypatch.setattr(chat_advice, '_kb_sources', lambda *a, **kw: [])


def _group(client, acting):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': '建议群', 'members': ['b']})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _send(client, acting, cid, text=SENTENCE):
    acting('a')
    started = time.monotonic()
    r = client.post('/api/chat/conversations/%d/messages' % cid,
                    json={'kind': 'text', 'body': {'text': text}})
    elapsed = time.monotonic() - started
    assert r.status_code == 201, r.text
    return elapsed


def _drafts(client, cid):
    r = client.get('/api/chat/tasks/drafts',
                   params={'conversation_id': cid, 'status': 'pending'})
    assert r.status_code == 200, r.text
    return r.json()['items']


def _wait_advice(client, cid, timeout=3.0):
    """后台回填：轮询草稿（含已确认的），最多等 3 秒；返回 (advice, 等待秒数)。"""
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        r = client.get('/api/chat/tasks/drafts', params={'conversation_id': cid})
        for d in r.json().get('items', []):
            advice = (d.get('payload') or {}).get('advice')
            if advice:
                return advice, time.monotonic() - started
        time.sleep(0.05)
    return None, time.monotonic() - started


def test_post_returns_fast_and_advice_backfills(client, acting, chat_db, monkeypatch):
    from app.chat import advice as chat_advice

    def slow_model(text, payload):
        time.sleep(1.0)
        import copy

        return copy.deepcopy(MODEL_ADVICE)

    monkeypatch.setattr(chat_advice, '_model_advice', slow_model)
    monkeypatch.setattr(chat_advice, '_model_available', lambda: True)

    cid = _group(client, acting)
    elapsed = _send(client, acting, cid)
    assert elapsed < 0.5, 'POST 被建议生成拖住了：%.2fs' % elapsed

    items = _drafts(client, cid)
    assert items and not (items[0].get('payload') or {}).get('advice'), '建议不该同步生成'

    advice, waited = _wait_advice(client, cid)
    # T12：模型路径同样要带 sources/generic；单测里知识库被 stub 成未命中，
    # 因此 basis 末尾会补「通用做法，无公司依据」，模型给的其余字段保持不变。
    assert advice['steps'] == MODEL_ADVICE['steps']
    assert advice['risks'] == MODEL_ADVICE['risks']
    assert advice['missing'] == MODEL_ADVICE['missing']
    assert advice['basis'][:2] == MODEL_ADVICE['basis']
    assert any('通用做法' in x for x in advice['basis'])
    assert advice['sources'] == [] and advice['generic'] is True
    assert waited < 3.0
    keys = {'id', 'message_id', 'conversation_id', 'payload', 'status', 'task_id',
            'created_by', 'created_at'}
    assert set(_drafts(client, cid)[0]) == keys


def test_template_backfill_and_confirm_persists(client, acting, chat_db, monkeypatch):
    cid = _group(client, acting)
    _send(client, acting, cid)
    advice, waited = _wait_advice(client, cid)
    assert advice is not None and set(advice) == FULL_KEYS
    assert 3 <= len(advice['steps']) <= 5
    assert advice['steps'][0].startswith('按模板建议')
    assert advice['basis'], 'basis 不能为空'
    # 未命中知识库：generic=true、sources 空、basis 里有「通用做法，无公司依据」
    assert advice['generic'] is True and advice['sources'] == []
    assert any('通用做法' in x for x in advice['basis'])
    assert waited < 3.0

    draft = _drafts(client, cid)[0]
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['task']['advice'] == advice

    acting('a')
    items = client.get('/api/chat/todo/my').json()['items']
    item = next(x for x in items if x['id'] == body['task']['id'])
    assert item['advice'] == advice

    # T12 有出处路径：知识库命中时 sources 非空、generic=false（直接调生成，不依赖库数据）
    from app.chat import advice as chat_advice

    fake = [{'n': 1, 'doc_id': 2, 'chunk_id': 3, 'doc_name': '预算执行分析模板.md',
             'version_no': 1, 'heading_path': '预算执行分析模板 > 第一章 总则',
             'snippet': '公司要求：每周五 17:00 前报送财务部，正文不超过三页。'}]
    monkeypatch.setattr(chat_advice, '_kb_sources', lambda *a, **kw: fake)
    hit = chat_advice.generate(SENTENCE, {'title': '预算执行分析'})
    assert set(hit) == FULL_KEYS
    assert hit['sources'] == fake and hit['generic'] is False


def test_confirm_before_advice_ready_is_allowed(client, acting, chat_db, monkeypatch):
    from app.chat import advice as chat_advice

    monkeypatch.setattr(chat_advice, '_model_advice',
                        lambda text, payload: time.sleep(2) or MODEL_ADVICE)
    monkeypatch.setattr(chat_advice, '_model_available', lambda: True)

    cid = _group(client, acting)
    _send(client, acting, cid)
    draft = _drafts(client, cid)[0]
    assert not (draft.get('payload') or {}).get('advice')
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert r.status_code == 200, r.text
    assert r.json()['task']['advice'] in (None, {},)
    # 等后台回填跑完，别把任务和熔断状态带到下一个用例
    backfilled, _ = _wait_advice(client, cid)
    assert backfilled is not None


def test_slow_model_backfills_template_within_budget(client, acting, chat_db, monkeypatch):
    from app.chat import advice as chat_advice

    monkeypatch.setattr(chat_advice, '_model_advice',
                        lambda text, payload: time.sleep(3) or MODEL_ADVICE)
    monkeypatch.setattr(chat_advice, '_model_available', lambda: True)

    cid = _group(client, acting)
    elapsed = _send(client, acting, cid)
    assert elapsed < 0.5
    advice, waited = _wait_advice(client, cid, timeout=3.0)
    assert advice is not None and advice['steps'][0].startswith('按模板建议')
    assert waited < 3.0, '慢模型回填超过 3s：%.2fs' % waited


def test_ws_draft_update_event(client, acting, chat_db, monkeypatch):
    from app.chat import advice as chat_advice
    from app.chat import draft_advice

    monkeypatch.setattr(chat_advice, '_model_advice', lambda text, payload: MODEL_ADVICE)
    monkeypatch.setattr(chat_advice, '_model_available', lambda: True)

    events = []

    def fake_deliver(logins, event, loop):
        events.append(event)

    monkeypatch.setattr(draft_advice, '_deliver', fake_deliver)

    cid = _group(client, acting)
    _send(client, acting, cid)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not events:
        time.sleep(0.05)
    assert events, '没收到 WS 事件'
    ev = events[-1]
    assert ev['type'] == 'draft_update'
    assert ev['conversation_id'] == cid
    adv = ev['draft']['payload']['advice']
    # T12：WS 推的 advice 也带 sources/generic；单测知识库 stub 为未命中
    assert adv['steps'] == MODEL_ADVICE['steps']
    assert adv['risks'] == MODEL_ADVICE['risks']
    assert adv['basis'][:2] == MODEL_ADVICE['basis']
    assert adv['sources'] == [] and adv['generic'] is True
    assert set(ev['draft']) == {'id', 'message_id', 'conversation_id', 'payload',
                                'status', 'task_id', 'created_by', 'created_at'}


def test_advice_legacy_reasons_maps_to_basis(client, acting, chat_db):
    cid = _group(client, acting)
    _send(client, acting, cid)
    draft = _drafts(client, cid)[0]
    legacy = {'steps': ['确认口径'], 'reasons': ['王建国发过口径表'],
              'risks': [], 'missing': []}
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'],
                    json={'patch': {'advice': legacy}})
    assert r.status_code == 200, r.text
    got = r.json()['task']['advice']
    assert got == {'steps': ['确认口径'], 'basis': ['王建国发过口径表'],
                   'risks': [], 'missing': []}
