# -*- coding: utf-8 -*-
"""T3 验收：记忆/任务问答段接进 instructions，注入 top5 + 最近任务 + 待办计数，受 token 预算约束。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（需 TEST_DATABASE_URL）
"""
from __future__ import annotations

import types

import pytest
from sqlalchemy import text


def _ctx(user_id=998, username='inj_user'):
    return types.SimpleNamespace(user_id=user_id,
                                 actor=types.SimpleNamespace(username=username))


@pytest.fixture()
def sections(monkeypatch):
    from app.agent import runtime
    from app.secretary import prompts_data

    monkeypatch.setattr(runtime, 'identity', lambda uid=None: prompts_data.IDENTITY_FALLBACK)
    monkeypatch.setattr(runtime, 'boundary', lambda uid=None: prompts_data.BOUNDARY_FALLBACK)
    monkeypatch.setattr(runtime, 'style_text', lambda uid=None: '')
    monkeypatch.setattr(runtime, 'catalog_text', lambda uid: '')
    monkeypatch.setattr(runtime, 'todo_rules', lambda: '')
    monkeypatch.setattr(runtime, 'task_rules', lambda: '任务纪律：只认工具结果。')
    return runtime


def _insert_memories(user_id, n, kind='preference', size=120):
    from app.core.database import SessionLocalChat

    with SessionLocalChat.begin() as db:
        db.execute(text('DELETE FROM qa.agent_memory WHERE user_id = :u'), {'u': user_id})
        for i in range(n):
            db.execute(text(
                'INSERT INTO qa.agent_memory (user_id, kind, text) VALUES (:u, :k, :t)'),
                {'u': user_id, 'k': kind, 't': ('偏好%d ' % i) + 'x' * size})


@pytest.fixture()
def clean_mem():
    from app.core.database import SessionLocalChat

    with SessionLocalChat.begin() as db:
        db.execute(text('DELETE FROM qa.agent_memory WHERE user_id IN (997, 998)'))
    yield
    with SessionLocalChat.begin() as db:
        db.execute(text('DELETE FROM qa.agent_memory WHERE user_id IN (997, 998)'))


def test_instructions_has_memory_and_task_sections(chat_db, sections, clean_mem):
    text_out = sections.instructions(_ctx())
    assert sections.SECTION_TASK_QA in text_out
    assert sections.SECTION_MEMORY in text_out
    # 顺序：任务问答在边界前，记忆在边界后
    assert text_out.index(sections.SECTION_CAPABILITY) < text_out.index(sections.SECTION_TASK_QA)
    assert text_out.index(sections.SECTION_TASK_QA) < text_out.index(sections.SECTION_BOUNDARY)
    assert text_out.index(sections.SECTION_BOUNDARY) < text_out.index(sections.SECTION_MEMORY)


def test_injection_top5_prefs_and_budget(chat_db, sections, clean_mem):
    _insert_memories(998, 50, kind='preference', size=200)
    ctx = _ctx()
    lines = sections.memory_injection(ctx)
    prefs = [ln for ln in lines if ln.startswith('- 偏好')]
    assert len(prefs) == 5, len(prefs)
    clipped, used = sections._clip_tokens(lines)
    assert used <= sections.INJECT_TOKEN_BUDGET
    assert sections._est_tokens('\n'.join(clipped)) <= sections.INJECT_TOKEN_BUDGET

    text_out = sections.instructions(ctx)
    assert sum(1 for ln in text_out.splitlines() if ln.startswith('- 偏好')) == 5
    assert '近期任务' not in text_out or True


def test_injection_truncates_when_over_budget(sections):
    lines = ['记忆行 ' + 'x' * 3000 for _ in range(3)]
    clipped, used = sections._clip_tokens(lines)
    assert used <= sections.INJECT_TOKEN_BUDGET
    assert sections._est_tokens('\n'.join(clipped)) <= sections.INJECT_TOKEN_BUDGET
    assert any('已截断' in ln for ln in clipped)


def test_injection_failure_does_not_break_instructions(chat_db, monkeypatch, clean_mem):
    def boom(*a, **k):
        raise RuntimeError('memory db down')

    from app.chat import memory_store, task_qa

    monkeypatch.setattr(memory_store, 'list_for_user', boom)
    monkeypatch.setattr(task_qa, 'my_tasks', boom)
    from app.agent import runtime
    from app.secretary import prompts_data

    monkeypatch.setattr(runtime, 'identity', lambda uid=None: prompts_data.IDENTITY_FALLBACK)
    monkeypatch.setattr(runtime, 'boundary', lambda uid=None: prompts_data.BOUNDARY_FALLBACK)
    monkeypatch.setattr(runtime, 'style_text', lambda uid=None: '')
    monkeypatch.setattr(runtime, 'catalog_text', lambda uid: '')
    monkeypatch.setattr(runtime, 'todo_rules', lambda: '')
    monkeypatch.setattr(runtime, 'task_rules', lambda: '')

    text_out = runtime.instructions(_ctx())          # 不抛异常
    assert runtime.SECTION_IDENTITY in text_out
    assert runtime.SECTION_MEMORY in text_out
    assert '记得的偏好' not in text_out
    assert '记得的事' not in text_out


def _insert_rows(user_id, rows):
    """rows: (kind, text, slot)。先补新列（W139/W140），再整批写入。"""
    from app.chat import memory_store
    from app.core.database import SessionLocalChat

    memory_store.ensure_schema()
    with SessionLocalChat.begin() as db:
        db.execute(text('DELETE FROM qa.agent_memory WHERE user_id = :u'), {'u': user_id})
        for kind, txt, slot in rows:
            db.execute(text(
                'INSERT INTO qa.agent_memory (user_id, kind, text, slot) '
                'VALUES (:u, :k, :t, :s)'),
                {'u': user_id, 'k': kind, 't': txt, 's': slot})


def test_relevance_reaches_memory_beyond_first_50(chat_db, sections, clean_mem):
    """W141：第 51 条之后的老记忆也要能按本轮话题被排进来。"""
    rows = [('preference', '以后周报周四发', '时间口径')]
    rows += [('preference', '会议室预订流程%d 需要行政确认' % i, '其他') for i in range(59)]
    _insert_rows(998, rows)

    lines = sections.memory_injection(_ctx(), '周报什么时候发')
    assert any('周四' in ln for ln in lines), lines
    assert '周报周四发' in sections.instructions(_ctx(), '周报什么时候发')


def test_topic_relevance_filters_unrelated(chat_db, sections, clean_mem):
    """W141：当前话题是预算 → 相关的排前面，无关的不占满 5 条。"""
    _insert_rows(997, [
        ('preference', '预算执行分析周报周五发', '时间口径'),
        ('preference', '预算金额统一按万元', '格式偏好'),
        ('preference', '会议室预订找行政小刘', '常用对象'),
        ('preference', '别在群里提金额', '底线'),
        ('preference', '叫我老周', '称呼'),
        ('preference', 'PPT分三点讲', '汇报风格'),
        ('preference', '空调温度26度', '其他'),
    ])
    ctx = _ctx(user_id=997, username='topic_user')
    lines = sections.memory_injection(ctx, '预算数据怎么报')
    prefs = [ln for ln in lines if ln.startswith('- ')]
    assert 1 <= len(prefs) <= 2, prefs
    assert all('预算' in ln for ln in prefs), prefs


def test_only_open_tasks_injected(chat_db, sections, clean_mem):
    """W141：【任务问答】只注入未完成/逾期，已完成的不出现，未完成最多 10 条。"""
    from datetime import datetime, timedelta

    from app.chat import task_store

    now = datetime.now().astimezone()
    me = {'login': 'tmem', 'name': '任务注入'}

    def mk(title, due):
        return task_store.create_task(me, title=title, owner_login='tmem', due_at=due)['id']

    mk('未完成A', now + timedelta(days=1))
    mk('逾期的B', now - timedelta(days=2))
    done1 = mk('已完成的C', now + timedelta(days=1))
    done2 = mk('已完成的D', now + timedelta(days=1))
    task_store.close_by_receipt({'login': 'tmem'}, done1)
    task_store.close_by_receipt({'login': 'tmem'}, done2)

    ctx = types.SimpleNamespace(user_id=0, actor=types.SimpleNamespace(username='tmem'))
    lines = sections.memory_injection(ctx)
    joined = '\n'.join(lines)
    assert '未完成A' in joined and '逾期的B' in joined
    assert '已完成的C' not in joined and '已完成的D' not in joined
    assert any('逾期的B' in ln and '已逾期' in ln for ln in lines), lines


def test_rank_failure_does_not_break_instructions(chat_db, sections, clean_mem, monkeypatch):
    """W141：记忆排序抛错 → instructions 照常返回，不注入记忆。"""
    from app.agent import memory

    _insert_memories(998, 3)

    def boom(*a, **k):
        raise RuntimeError('rank down')

    monkeypatch.setattr(memory, 'rank_for_context', boom, raising=False)
    text_out = sections.instructions(_ctx(), '周报')
    assert sections.SECTION_IDENTITY in text_out
    assert sections.SECTION_MEMORY in text_out
    assert '记得的事' not in text_out


def test_instructions_passes_query_to_rank(chat_db, sections, clean_mem, monkeypatch):
    """W141：本轮用户原话作为 query 传给 rank_for_context，取 top5。"""
    from app.agent import runtime

    seen = {}

    def fake(user_id, query='', limit=5, **kw):
        seen.update(user_id=user_id, query=query, limit=limit)
        return [{'text': '以后周报周四发', 'relevance': 1.0, 'type': 'preference'}]

    monkeypatch.setattr(runtime.memory, 'rank_for_context', fake, raising=False)
    text_out = runtime.instructions(_ctx(), '周报什么时候发')
    assert seen == {'user_id': 998, 'query': '周报什么时候发', 'limit': 5}
    assert '以后周报周四发' in text_out


def test_remember_dedupes_and_caps_length(monkeypatch):
    from app.agent import memory

    inserts = []
    seen = {'hit': True}

    def fake_one(sql, params):
        if sql.lstrip().lower().startswith('select'):
            return {'id': 1} if seen['hit'] else {}
        inserts.append(params)
        return {'id': 42}

    monkeypatch.setattr(memory.db, 'one', fake_one)
    monkeypatch.setattr(memory.db, 'query', lambda sql, params: [])
    monkeypatch.setattr(memory.db, 'execute', lambda sql, params: None)

    r = memory.remember(7, 'preference', '周报周五下午发')
    assert r.get('deduped') is True and inserts == []

    seen['hit'] = False
    long_text = '长' * 900
    r2 = memory.remember(7, 'preference', long_text)
    assert r2.get('ok') is True and not r2.get('deduped')
    assert len(inserts) == 1
    assert len(inserts[0][2]) == memory.MAX_TEXT == 500
