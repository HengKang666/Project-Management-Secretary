# -*- coding: utf-8 -*-
"""W139 验收：偏好写入槽位化 + 冲突状态机（superseded / superseded_by / 只注入 active）。

覆盖：
1. 槽位分类：称呼/汇报风格/时间口径/格式偏好/常用对象/底线/其他
2. 「以后周报都周五下午发」→ 时间口径；换说法「周报记得周五给我」→ 同槽位更新，不新增 active
3. 「以后月报也周五」→ 同槽位不同对象共存，周报不被覆盖
4. 周报周五 → 改口周四：旧条 superseded、superseded_by 指向新条，about/注入里只有周四
5. 历史可查：recall(include_history=True) 与 GET /api/chat/memory?include_history=1
6. 没对象键的槽位（格式/风格）按内容相似度更新；称呼单值直接覆盖
7. fact 不进槽位、按原文去重；forget-all 连历史一起清

跑法： cd server; $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_mem2_test';
      py -X utf8 -m pytest tests/chat/test_chat_memory_slots.py -q
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

UID = 991001
UID_B = 991002


@pytest.fixture(autouse=True)
def clean_memory(chat_db):
    from app.core.database import SessionLocalChat

    def _wipe():
        with SessionLocalChat.begin() as db:
            db.execute(text('DELETE FROM qa.agent_memory WHERE user_id IN (:a, :b)'),
                       {'a': UID, 'b': UID_B})

    _wipe()
    yield
    _wipe()


@pytest.fixture()
def mem_client():
    from app.chat import memory_api
    from app.core.deps import get_current_actor

    a = FastAPI()
    a.include_router(memory_api.router, prefix='/api')
    actor = SimpleNamespace(username='mem_slot_user', user_id=UID, is_admin=False)
    a.dependency_overrides[get_current_actor] = lambda: actor
    return TestClient(a)


@pytest.mark.parametrize('text,slot', [
    ('叫我老周', '称呼'),
    ('以后周报都周五下午发', '时间口径'),
    ('周报记得周五给我', '时间口径'),
    ('以后月报也周五', '时间口径'),
    ('金额一律万元、两位小数', '格式偏好'),
    ('先用表格再写结论，先结论后细节', '格式偏好'),
    ('先结论后细节', '汇报风格'),
    ('别在群里提金额', '底线'),
    ('财务文件发给李娜', '常用对象'),
    ('空调温度 26 度比较合适', '其他'),
])
def test_classify_slot(text, slot):
    from app.agent import memory

    assert memory.classify_slot(text) == slot


def test_week_report_same_slot_updates_not_adds():
    from app.agent import memory

    r1 = memory.remember(UID, 'preference', '以后周报都周五下午发')
    assert r1['ok'] and r1['slot'] == '时间口径' and r1['id'] > 0
    assert not r1.get('deduped') and r1.get('superseded') == []

    r2 = memory.remember(UID, 'preference', '周报记得周五给我')
    assert r2['slot'] == '时间口径' and r2['id'] != r1['id']
    assert r2.get('superseded') == [r1['id']]

    history = memory.recall(UID, '周报', 10, include_history=True)
    assert len(history) == 2
    rows = {m['id']: m for m in history}
    assert rows[r1['id']]['status'] == 'superseded'
    assert rows[r1['id']]['superseded_by'] == r2['id']
    assert rows[r2['id']]['status'] == 'active'
    assert rows[r2['id']]['superseded_by'] is None
    # 默认只回 active（1 条）
    assert [m['id'] for m in memory.recall(UID, '周报', 10)] == [r2['id']]


def test_different_object_in_same_slot_coexists():
    from app.agent import memory
    from app.chat import memory_store

    r1 = memory.remember(UID, 'preference', '以后周报都周五下午发')
    r2 = memory.remember(UID, 'preference', '以后月报也周五')
    assert r2['slot'] == '时间口径'
    assert r1['id'] not in (r2.get('superseded') or [])
    active = memory_store.list_for_user(UID)
    assert len(active) == 2
    assert {m['text'] for m in active} == {'以后周报都周五下午发', '以后月报也周五'}

    # 改周报不动月报
    r3 = memory.remember(UID, 'preference', '以后周报改成周四发')
    assert r3.get('superseded') == [r1['id']]
    active = memory_store.list_for_user(UID)
    assert {m['text'] for m in active} == {'以后月报也周五', '以后周报改成周四发'}


def test_conflict_only_active_injected():
    from app.agent import memory
    from app.chat import memory_store

    memory.remember(UID, 'preference', '以后周报都周五下午发')
    memory.remember(UID, 'preference', '以后周报改成周四发')

    about = memory.about(UID, 10)
    assert '周四' in about and '周五' not in about

    injected = [m for m in memory_store.list_for_user(UID, 50) if m['type'] == 'preference']
    assert [m['text'] for m in injected] == ['以后周报改成周四发']
    assert all(m['status'] == 'active' for m in injected)


def test_api_default_active_and_history_param(mem_client):
    from app.agent import memory

    r1 = memory.remember(UID, 'preference', '以后周报都周五下午发')
    r2 = memory.remember(UID, 'preference', '以后周报改成周四发')

    r = mem_client.get('/api/chat/memory')
    assert r.status_code == 200
    body = r.json()
    assert body['total'] == 1 and body['include_history'] is False
    item = body['items'][0]
    assert item['id'] == r2['id'] and item['type'] == 'preference'
    assert item['slot'] == '时间口径' and item['status'] == 'active'
    assert item['superseded_by'] is None

    r = mem_client.get('/api/chat/memory', params={'include_history': 1})
    assert r.status_code == 200
    body = r.json()
    assert body['total'] == 2 and body['include_history'] is True
    rows = {m['id']: m for m in body['items']}
    assert rows[r1['id']]['status'] == 'superseded'
    assert rows[r1['id']]['superseded_by'] == r2['id']

    # 另一个账号看不到这两条
    from app.chat import memory_store

    assert memory_store.list_for_user(UID_B) == []


def test_similarity_updates_within_slot_without_object_key():
    from app.agent import memory
    from app.chat import memory_store

    a = memory.remember(UID, 'preference', '金额一律万元、两位小数')
    b = memory.remember(UID, 'preference', '金额统一万元')
    assert a['slot'] == b['slot'] == '格式偏好'
    assert b.get('superseded') == [a['id']]

    c = memory.remember(UID, 'preference', '先结论后细节')
    d = memory.remember(UID, 'preference', '先结论、后细节')
    assert c['slot'] == d['slot'] == '汇报风格'
    assert d.get('superseded') == [c['id']]

    active = memory_store.list_for_user(UID)
    assert {m['text'] for m in active} == {'金额统一万元', '先结论、后细节'}


def test_single_value_address_slot_overwrites():
    from app.agent import memory
    from app.chat import memory_store

    a = memory.remember(UID, 'preference', '叫我老周')
    b = memory.remember(UID, 'preference', '叫我周总')
    assert a['slot'] == b['slot'] == '称呼'
    assert b.get('superseded') == [a['id']]
    active = memory_store.list_for_user(UID)
    assert [m['text'] for m in active] == ['叫我周总']


def test_fact_has_no_slot_and_dedupes_by_text():
    from app.agent import memory
    from app.chat import memory_store

    r1 = memory.remember(UID, 'fact', '我在营销部，负责资金盘子')
    assert r1['ok'] and r1['slot'] is None
    r2 = memory.remember(UID, 'fact', '我在营销部，负责资金盘子')
    assert r2.get('deduped') is True
    r3 = memory.remember(UID, 'fact', '十月报表.xlsx 已经交过')
    assert r3['id'] != r1['id']
    active = memory_store.list_for_user(UID)
    assert len(active) == 2 and all(m['slot'] is None and m['status'] == 'active' for m in active)


def test_forget_all_clears_history_too():
    from app.agent import memory
    from app.chat import memory_store

    memory.remember(UID, 'preference', '以后周报都周五下午发')
    memory.remember(UID, 'preference', '以后周报改成周四发')
    assert len(memory_store.list_for_user(UID, include_history=True)) == 2
    assert memory_store.forget_all_for_user(UID) == 2
    assert memory_store.list_for_user(UID, include_history=True) == []
