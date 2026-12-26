# -*- coding: utf-8 -*-
"""T2 验收：秘书身份 / 能力 / 边界三段提示词 + 闲聊不识别。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（需 TEST_DATABASE_URL）
"""
from __future__ import annotations

import types

from app.secretary import prompts_data


def test_instructions_has_three_marked_sections(monkeypatch):
    """组装结果里能断言到【身份】【能力】【边界】三段标记。"""
    from app.agent import runtime

    ctx = types.SimpleNamespace(user_id=1)
    monkeypatch.setattr(runtime, 'identity', lambda uid=None: prompts_data.IDENTITY_FALLBACK)
    monkeypatch.setattr(runtime, 'boundary', lambda uid=None: prompts_data.BOUNDARY_FALLBACK)
    monkeypatch.setattr(runtime.memory, 'about', lambda *a, **k: '')
    monkeypatch.setattr(runtime, 'catalog_text', lambda uid: '')
    monkeypatch.setattr(runtime, 'style_text', lambda uid=None: '')
    monkeypatch.setattr(runtime, 'todo_rules', lambda: '')
    monkeypatch.setattr(runtime, 'disabled_tools', lambda: set())

    text = runtime.instructions(ctx)
    assert runtime.SECTION_IDENTITY in text
    assert runtime.SECTION_CAPABILITY in text
    assert runtime.SECTION_BOUNDARY in text
    # 三段顺序：身份 → 能力 → 边界
    assert text.index(runtime.SECTION_IDENTITY) < text.index(runtime.SECTION_CAPABILITY)
    assert text.index(runtime.SECTION_CAPABILITY) < text.index(runtime.SECTION_BOUNDARY)


def test_identity_says_personal_secretary():
    text = prompts_data.IDENTITY_FALLBACK
    assert '秘书' in text
    assert '私人' in text or '这个人的' in text
    assert '主动' in text
    assert '口语' in text or '像同事' in text
    assert '智能助手' not in text and 'AI 助手' not in text


def test_boundary_covers_five_rules():
    text = prompts_data.BOUNDARY_FALLBACK
    for token in ('不代他给第三方发消息', '期限', '优先级', '群里只做三件事',
                  '闲聊', '不跨用户泄露记忆'):
        assert token in text, token


def test_no_message_sending_tool():
    """不代用户给第三方发消息：工具集里根本没有发消息的工具。"""
    from app.agent.tools import TOOLS

    names = [str(getattr(t, 'name', '') or '') for t in TOOLS]
    assert names, '工具列表为空'
    assert not any(('send' in n) or ('message' in n) or ('chat' in n) for n in names)


def test_chatter_is_silent_real_task_hits():
    """群里闲聊不进识别（0 回复的根），真任务话照常命中。"""
    from app.chat import intake

    for text in ('今天天气不错', '中午吃啥', '哈哈哈', '在吗', '谢谢'):
        assert intake.rule_filter(text)['hit'] is False, text
    assert intake.rule_filter('下周一前把三季度预算执行分析发我，数据口径按上次那张表。')['hit'] is True
