# -*- coding: utf-8 -*-
"""自然语言记忆模块（QA-FIX-05 / AC-96）：对话里「记住…」「你记得我什么」。

- remember：走 `app.agent.memory.remember` 写本人 `qa.agent_memory`（只本人、source='chat'）；
- recall：只列本人的 active 记忆，没有就明说；
- 群聊里不写个人记忆（群内只读），提示到「我的秘书」私聊再说一次。
"""
from __future__ import annotations

import logging
import re

from app.office.modules.base import ModuleResult, new_result

logger = logging.getLogger(__name__)

_TRIGGER_PREFIXES = (
    '请帮我记住', '帮我记住', '你要记住', '你记住', '请记住', '记住',
    '记一下', '记下来', '记下', '别忘了', '别忘记', '不要忘了', '不要忘记',
)
_MAX_RECALL = 20
_MAX_LINE = 120


def _memory_text(text: str) -> str:
    t = str(text or '').strip()
    for p in _TRIGGER_PREFIXES:
        if t.startswith(p):
            t = t[len(p):]
            break
    t = re.sub(r'^[\s:：，,、]+', '', t).strip()
    t = re.sub(r'[。.!！？?]+$', '', t).strip()
    return t


def _remember(actor, ev: ModuleResult, text: str, channel: str) -> ModuleResult:
    from app.agent import memory as agent_memory

    mtext = _memory_text(text)
    if not mtext:
        ev.update({'status': 'ask', 'missing': ['memory_text'], 'unsure': True,
                   'summary': '要把什么记下来？请说「记住……」，例如「以后周报都周五下午发」。'})
        return ev
    if channel == 'group':
        ev.update({'status': 'done', 'unsure': False,
                   'summary': '群聊里我不写个人记忆；到「我的秘书」私聊再说一次「记住…」，'
                              '我会记到你的名下。'})
        return ev
    uid = int(getattr(actor, 'user_id', 0) or 0)
    try:
        res = agent_memory.remember(
            uid, 'preference', mtext, None, source='chat', source_ref='secretary')
    except Exception as exc:                            # noqa: BLE001
        logger.warning('memory remember failed: %s', exc)
        ev.update({'status': 'error', 'unsure': True,
                   'summary': '记忆写入失败（%s），这次没有记住。' % type(exc).__name__})
        return ev
    if not res.get('ok'):
        ev.update({'status': 'error', 'unsure': True,
                   'summary': '没有记住：%s' % (res.get('error') or '写入失败')})
        return ev
    if res.get('deduped'):
        summary = '这条我已经记过了：%s。可在「我的记忆」里查看或删除。' % mtext[:120]
    else:
        summary = '记住了：%s。可在「我的记忆」里查看或删除。' % mtext[:120]
    ev.update({'status': 'done', 'unsure': False, 'summary': summary,
               'facts': {'memory_action': 'remember', 'memory_id': res.get('id'),
                         'slot': res.get('slot') or '',
                         'superseded': res.get('superseded') or []}})
    ev['cards'].append({'type': 'answer', 'summary': summary,
                        'memory_id': res.get('id'), 'slot': res.get('slot') or ''})
    return ev


def _recall(actor, ev: ModuleResult) -> ModuleResult:
    from app.agent import memory as agent_memory

    uid = int(getattr(actor, 'user_id', 0) or 0)
    try:
        rows = agent_memory.recall(uid, '', top_k=_MAX_RECALL, include_history=False) or []
    except Exception as exc:                            # noqa: BLE001
        logger.warning('memory recall failed: %s', exc)
        ev.update({'status': 'error', 'unsure': True,
                   'summary': '读取个人记忆失败（%s）。' % type(exc).__name__})
        return ev
    items = []
    for r in rows:
        items.append({'id': int(r.get('id') or 0), 'kind': r.get('kind') or '',
                      'slot': r.get('slot') or '',
                      'text': str(r.get('text') or '')[:_MAX_LINE]})
    if not items:
        summary = ('我还没有记住关于你的偏好或事实。你可以对我说「以后都…」或「记住…」，'
                   '记下的内容可在「我的记忆」里查看或删除。')
    else:
        lines = '\n'.join('- %s' % x['text'] for x in items)
        summary = ('我记得这些（%d 条）：\n%s\n\n可在「我的记忆」里查看或删除。'
                   % (len(items), lines))
    ev.update({'status': 'done', 'unsure': False, 'summary': summary,
               'facts': {'memory_action': 'recall', 'memories': items}})
    ev['cards'].append({'type': 'answer', 'summary': summary, 'items': items})
    return ev


def run(actor, params: dict, *, run_id: str | None = None, route: dict | None = None,
        channel: str = 'secretary') -> ModuleResult:
    params = params or {}
    route = route or {}
    ev = new_result(route)
    ev['skip_llm'] = True
    ic = str(route.get('intent_code') or params.get('intent_code') or '').strip()
    text = str(params.get('text') or '')
    if ic == 'memory.recall':
        return _recall(actor, ev)
    return _remember(actor, ev, text, str(params.get('channel') or channel or 'secretary'))
