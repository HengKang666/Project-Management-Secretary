# -*- coding: utf-8 -*-
"""QA-FIX-01：记忆来源——工具写入带 source='tool'，remember 支持 source/source_ref 落库。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import text

UID = 994101


@pytest.fixture(autouse=True)
def clean_memory(chat_db):
    from app.core.database import SessionLocalChat

    def _wipe():
        with SessionLocalChat.begin() as db:
            db.execute(text('DELETE FROM qa.agent_memory WHERE user_id = :u'), {'u': UID})

    _wipe()
    yield
    _wipe()


def _rows() -> list[dict]:
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        rows = db.execute(text(
            'SELECT id, kind, text, slot, status, source, source_ref '
            'FROM qa.agent_memory WHERE user_id = :u ORDER BY id'), {'u': UID}).mappings().all()
    return [dict(r) for r in rows]


def test_remember_persists_source_and_source_ref():
    from app.agent import memory

    r = memory.remember(UID, 'preference', '以后周报都周五下午发', source='tool')
    assert r['ok'] is True and r['source'] == 'tool'
    rows = _rows()
    assert len(rows) == 1
    assert rows[0]['source'] == 'tool' and rows[0]['source_ref'] == ''
    assert rows[0]['kind'] == 'preference' and rows[0]['slot'] == '时间口径'

    r2 = memory.remember(UID, 'fact', '三河村台区改造由李工负责',
                         source='feedback', source_ref='case:7')
    assert r2['ok'] is True and r2['source'] == 'feedback'
    fact = next(x for x in _rows() if x['kind'] == 'fact')
    assert fact['source'] == 'feedback' and fact['source_ref'] == 'case:7'

    # 老/直接调用不传 source 时落空串（历史/未标注，不伪造来源）
    r3 = memory.remember(UID, 'fact', '默认来源测试')
    assert r3['ok'] is True
    default_row = next(x for x in _rows() if x['text'] == '默认来源测试')
    assert default_row['source'] == '' and default_row['source_ref'] == ''

    # 去重命中不改原写入者来源
    r4 = memory.remember(UID, 'preference', '以后周报都周五下午发', source='user')
    assert r4.get('deduped') is True
    pref = next(x for x in _rows() if x['kind'] == 'preference')
    assert pref['source'] == 'tool'


def test_agent_remember_tool_marks_source_tool():
    from agents.tool import ToolContext

    from app.agent import tools
    from app.agent.tools import Ctx

    actor = SimpleNamespace(username='qafix01_user', display_name='qafix01_user',
                            user_id=UID, is_admin=False)
    c = Ctx(user_id=UID, session_id='qafix01', out_dir='qafix01', actor=actor)
    tctx = ToolContext(context=c, tool_name='remember', tool_call_id='qafix01-call',
                       tool_arguments='{}')
    raw = asyncio.run(tools.remember.on_invoke_tool(tctx, json.dumps(
        {'kind': 'preference', 'text': '以后月报也周五下午发'}, ensure_ascii=False)))
    out = json.loads(raw)
    assert out['ok'] is True
    rows = _rows()
    assert len(rows) == 1
    assert rows[0]['source'] == 'tool' and rows[0]['source_ref'] == ''
    assert rows[0]['text'] == '以后月报也周五下午发'
