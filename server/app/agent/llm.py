# -*- coding: utf-8 -*-
"""智能体自己的模型调用：同步一进一出，不带工具。

只给会话压缩用（`session.maybe_compact` 在子线程里跑）。智能体的主循环走
`runtime.py` 的 Agents SDK，不经过这里。2026-12-02 前这里借的是问数线的
`agent._chat`；现在两条线各用各的。
"""
from __future__ import annotations

from openai import OpenAI

from app.agent import config

_CLIENTS: dict[str, OpenAI] = {}


def _client(base: str, key: str) -> OpenAI:
    c = _CLIENTS.get(base + '|' + key[-8:])
    if c is None:
        c = OpenAI(base_url=base, api_key=key, timeout=180.0)
        _CLIENTS[base + '|' + key[-8:]] = c
    return c


def chat_text(messages: list[dict], model: str | None = None,
              max_tokens: int | None = None,
              extra_body: dict | None = None) -> str:
    """问一次，返回正文（空串 = 模型没给出内容）。

    `extra_body` 原样透传给网关（W125：群内识别用 enable_thinking=False 压时延）。
    """
    base, key, name = config.llm()
    kwargs = {}
    if max_tokens:
        kwargs['max_tokens'] = int(max_tokens)
    if extra_body:
        kwargs['extra_body'] = extra_body
    resp = _client(base, key).chat.completions.create(
        model=model or name, messages=messages, temperature=0, **kwargs)
    return (resp.choices[0].message.content or '').strip()
