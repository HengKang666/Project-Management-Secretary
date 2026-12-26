# -*- coding: utf-8 -*-
"""W140 验收：注入排序（0.5×相关性 + 0.3×重要度 + 0.2×新近）与使用反馈。

覆盖：
1. 8 条记忆（2 条与 query「周报」相关、6 条无关）→ rank_for_context top5 相关排前，带分数
2. 重复命中 3 次 → usage_count +3、last_used_at 更新
3. last_used_at 改到 120 天前 → 分数减半、仍出现在列表（不删除、可见）
4. 50 条记忆只返回 5 条，且不是单纯按 id 最新取（理由见 relevance/importance/recency/score）
5. recall 命中也记使用；默认仍只回 active

跑法： cd server;
      $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_mem3_test';
      py -X utf8 -m pytest tests/chat/test_chat_memory_rank.py -q
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

UID = 993001
UID_B = 993002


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


def _seed(uid, rows):
    """rows: dict(text, kind='preference', slot='其他', created_at, updated_at, last_used_at, usage_count)"""
    from app.chat import memory_store
    from app.core.database import SessionLocalChat

    memory_store.ensure_schema()
    now = datetime.now(timezone.utc)
    with SessionLocalChat.begin() as db:
        for r in rows:
            ca = r.get('created_at') or now
            db.execute(text(
                'INSERT INTO qa.agent_memory '
                '(user_id, kind, text, slot, status, usage_count, last_used_at, created_at, updated_at) '
                'VALUES (:u, :k, :t, :s, :st, :uc, :lu, :ca, :ua)'),
                {'u': uid, 'k': r.get('kind', 'preference'), 't': r['text'],
                 's': r.get('slot', '其他'), 'st': r.get('status', 'active'),
                 'uc': r.get('usage_count', 0), 'lu': r.get('last_used_at'),
                 'ca': ca, 'ua': r.get('updated_at') or ca})


def _rows(uid):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return [dict(r._mapping) for r in db.execute(text(
            'SELECT id, kind, text, slot, status, usage_count, last_used_at, updated_at '
            'FROM qa.agent_memory WHERE user_id = :u ORDER BY id'), {'u': uid}).all()]


def test_rank_related_first_with_scores():
    from app.agent import memory

    related = [{'text': '以后周报都周五下午发', 'slot': '时间口径'},
               {'text': '周报先写结论再列数据', 'slot': '汇报风格'}]
    unrelated = [{'text': '别在群里提金额', 'slot': '底线'},
                 {'text': '叫我老周', 'slot': '称呼'},
                 {'text': '金额一律万元、两位小数', 'slot': '格式偏好'},
                 {'text': '财务文件发给李娜', 'slot': '常用对象'},
                 {'text': '空调温度 26 度比较合适', 'slot': '其他'},
                 {'text': '会议室上午九点开', 'slot': '时间口径'}]
    _seed(UID, related + unrelated)
    ranked = memory.rank_for_context(UID, '周报', 5, touch=False)
    assert len(ranked) == 5
    assert [x['text'] for x in ranked[:2]] == ['以后周报都周五下午发', '周报先写结论再列数据']
    assert all(x['relevance'] == 1.0 for x in ranked[:2])
    assert all(x['relevance'] == 0.0 for x in ranked[2:])
    assert all('score' in x for x in ranked)
    scores = [x['score'] for x in ranked]
    assert scores == sorted(scores, reverse=True)
    assert min(scores[:2]) > max(scores[2:])


def test_repeat_hits_increase_usage_count_and_last_used():
    from app.agent import memory

    r = memory.remember(UID, 'preference', '以后周报都周五下午发')
    before = _rows(UID)[0]
    assert before['usage_count'] == 0 and before['last_used_at'] is None

    for _ in range(3):
        out = memory.rank_for_context(UID, '周报', 5)
        assert any(x['id'] == r['id'] for x in out)

    after = _rows(UID)[0]
    assert after['usage_count'] == 3
    assert after['last_used_at'] is not None
    # usage_count 在接口列表里也带出来
    from app.chat import memory_store

    items = memory_store.list_for_user(UID)
    assert items[0]['usage_count'] == 3 and items[0]['last_used_at']


def test_90_days_unused_is_downweighted_not_deleted():
    from app.agent import memory
    from app.chat import memory_store

    now = datetime.now(timezone.utc)
    _seed(UID, [
        {'text': '以后周报都周五下午发', 'slot': '时间口径',
         'created_at': now, 'updated_at': now, 'last_used_at': now},
        {'text': '以后周报都周五上午发', 'slot': '时间口径',
         'created_at': now, 'updated_at': now, 'last_used_at': now - timedelta(days=120)},
    ])
    ranked = memory.rank_for_context(UID, '周报', 5, touch=False)
    assert len(ranked) == 2
    fresh = next(x for x in ranked if x['text'] == '以后周报都周五下午发')
    stale = next(x for x in ranked if x['text'] == '以后周报都周五上午发')
    assert fresh['unused_decay'] == 1.0 and stale['unused_decay'] == 0.5
    assert stale['relevance'] == fresh['relevance'] == 1.0
    assert stale['score'] < fresh['score']
    assert abs(stale['score'] - fresh['score'] / 2) < 0.001
    # 降权不删：列表仍可见、仍 active
    items = memory_store.list_for_user(UID)
    assert len(items) == 2 and all(x['status'] == 'active' for x in items)


def test_50_memories_returns_5_not_just_newest():
    from app.agent import memory

    rows = [{'text': '以后周报都周五下午发', 'slot': '时间口径'},
            {'text': '周报先写结论再列数据', 'slot': '汇报风格'}]
    for i in range(48):
        rows.append({'text': '无关偏好条目%d：食堂菜谱提前一天定' % i, 'slot': '其他'})
    _seed(UID, rows)
    all_rows = _rows(UID)
    newest5 = {r['id'] for r in all_rows[-5:]}

    ranked = memory.rank_for_context(UID, '周报', 5, touch=False)
    assert len(ranked) == 5
    picked = {x['id'] for x in ranked}
    assert picked != newest5                       # 不是单纯按 id 最新取
    assert {x['text'] for x in ranked[:2]} == {'以后周报都周五下午发', '周报先写结论再列数据'}
    # 被选中的理由：相关 2 条 relevance=1，其余按重要度/新近补足
    for x in ranked:
        assert set(['score', 'relevance', 'importance', 'recency', 'usage_count']) <= set(x)
    assert all(x['score'] < 1.0 for x in ranked)


def test_recall_marks_used_and_keeps_active_only():
    from app.agent import memory

    memory.remember(UID, 'preference', '以后周报都周五下午发')
    memory.remember(UID, 'preference', '以后周报改成周四发')      # 旧条 superseded
    out = memory.recall(UID, '周报', 10)
    assert len(out) == 1 and out[0]['text'] == '以后周报改成周四发'
    row = next(r for r in _rows(UID) if r['status'] == 'active')
    assert row['usage_count'] == 1 and row['last_used_at'] is not None

    memory.recall(UID, '周报', 10)
    row = next(r for r in _rows(UID) if r['status'] == 'active')
    assert row['usage_count'] == 2

    hist = memory.recall(UID, '周报', 10, include_history=True)
    assert len(hist) == 2


def test_importance_weights():
    from app.agent import memory

    assert memory.importance('preference', '底线') == 1.0
    assert memory.importance('preference', '称呼') == 0.3
    assert memory.importance('preference', '时间口径') == 0.8
    assert memory.importance('fact', None) == 0.5
    assert memory.importance('artifact', None) == 0.4
    assert memory.relevance('以后周报都周五下午发', '周报') == 1.0
    assert memory.relevance('别在群里提金额', '周报') == 0.0
    assert memory.relevance('随便什么', '') == 0.0


def test_rank_kinds_filter():
    from app.agent import memory

    _seed(UID, [
        {'text': '以后周报都周五下午发', 'slot': '时间口径', 'kind': 'preference'},
        {'text': '周报数据在财务快报里', 'slot': '其他', 'kind': 'fact'},
    ])
    all_ranked = memory.rank_for_context(UID, '周报', 5, touch=False)
    assert {x['kind'] for x in all_ranked} == {'preference', 'fact'}
    prefs = memory.rank_for_context(UID, '周报', 5, touch=False, kinds=('preference',))
    assert len(prefs) == 1 and prefs[0]['kind'] == 'preference'
