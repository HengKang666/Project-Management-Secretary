# -*- coding: utf-8 -*-
"""AGENT-01：助手会话与消息落库。

表（office schema，懒建；不动旧 ad_chat 会话/消息表）：
- `office.assistant_conversation`（id / actor_login / title / 时间）
- `office.assistant_message`（conversation_id / role / content / tool_calls / sources / status / model）
"""
from __future__ import annotations

import json
import logging

from sqlalchemy import text

from app.core.database import chat_engine

logger = logging.getLogger(__name__)

_DDL = [
    ('assistant schema', 'CREATE SCHEMA IF NOT EXISTS office'),
    ('office.assistant_conversation', """
        CREATE TABLE IF NOT EXISTS office.assistant_conversation (
            id          bigserial PRIMARY KEY,
            actor_login text NOT NULL,
            title       text NOT NULL DEFAULT '',
            created_at  timestamptz NOT NULL DEFAULT now(),
            updated_at  timestamptz NOT NULL DEFAULT now()
        )"""),
    ('office.assistant_message', """
        CREATE TABLE IF NOT EXISTS office.assistant_message (
            id              bigserial PRIMARY KEY,
            conversation_id bigint NOT NULL REFERENCES office.assistant_conversation(id) ON DELETE CASCADE,
            actor_login     text NOT NULL DEFAULT '',
            role            varchar(16) NOT NULL,
            content         text NOT NULL DEFAULT '',
            tool_calls      jsonb NOT NULL DEFAULT '[]'::jsonb,
            sources         jsonb NOT NULL DEFAULT '[]'::jsonb,
            status          varchar(24) NOT NULL DEFAULT 'done',
            model           varchar(128) NOT NULL DEFAULT '',
            created_at      timestamptz NOT NULL DEFAULT now()
        )"""),
    ('idx_assistant_conversation_actor',
     'CREATE INDEX IF NOT EXISTS idx_assistant_conversation_actor '
     'ON office.assistant_conversation (actor_login, updated_at DESC)'),
    ('idx_assistant_message_conv',
     'CREATE INDEX IF NOT EXISTS idx_assistant_message_conv '
     'ON office.assistant_message (conversation_id, id)'),
]

_CONV_COLS = 'id, actor_login, title, created_at, updated_at'
_MSG_COLS = ('id, conversation_id, actor_login, role, content, tool_calls, sources, status, '
             'model, created_at')


def _json(v, default):
    if v is None:
        return default
    if isinstance(v, (list, dict)):
        return v
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return default
    return default


def _iso(v):
    return v.isoformat() if hasattr(v, 'isoformat') else v


def _conv_out(row) -> dict:
    d = dict(row)
    d['id'] = int(d['id'])
    for k in ('created_at', 'updated_at'):
        d[k] = _iso(d.get(k))
    return d


def _msg_out(row) -> dict:
    d = dict(row)
    d['id'] = int(d['id'])
    d['conversation_id'] = int(d['conversation_id'])
    d['tool_calls'] = _json(d.get('tool_calls'), [])
    d['sources'] = _json(d.get('sources'), [])
    d['created_at'] = _iso(d.get('created_at'))
    return d


def ensure() -> None:
    """幂等建表（首次调用时懒建）。"""
    with chat_engine.begin() as conn:
        for label, sql in _DDL:
            try:
                conn.execute(text(sql))
            except Exception as exc:                    # noqa: BLE001 - 单条失败不挡其它
                logger.warning('assistant ddl %s failed: %s', label, exc)


def create_conversation(actor_login: str, title: str) -> dict:
    ensure()
    with chat_engine.begin() as conn:
        row = conn.execute(text(
            'INSERT INTO office.assistant_conversation (actor_login, title) '
            'VALUES (:a, :t) RETURNING ' + _CONV_COLS),
            {'a': actor_login, 't': (title or '')[:120]}).mappings().first()
    return _conv_out(row)


def get_conversation(conversation_id: int, actor_login: str) -> dict | None:
    ensure()
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            'SELECT ' + _CONV_COLS + ' FROM office.assistant_conversation '
            'WHERE id = :i AND actor_login = :a'),
            {'i': int(conversation_id), 'a': actor_login}).mappings().first()
    return _conv_out(row) if row else None


def list_conversations(actor_login: str, *, limit: int = 20) -> list[dict]:
    ensure()
    n = max(1, min(int(limit or 20), 100))
    with chat_engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT c.id, c.actor_login, c.title, c.created_at, c.updated_at,
                   (SELECT count(*) FROM office.assistant_message m
                     WHERE m.conversation_id = c.id) AS message_count,
                   (SELECT m.content FROM office.assistant_message m
                     WHERE m.conversation_id = c.id ORDER BY m.id DESC LIMIT 1) AS last_message
              FROM office.assistant_conversation c
             WHERE c.actor_login = :a
             ORDER BY c.updated_at DESC, c.id DESC
             LIMIT :n"""), {'a': actor_login, 'n': n}).mappings().all()
    out = []
    for r in rows:
        d = _conv_out(r)
        d['message_count'] = int(d.get('message_count') or 0)
        d['last_message'] = str(d.get('last_message') or '')[:200]
        out.append(d)
    return out


def append_message(conversation_id: int, actor_login: str, role: str, content: str, *,
                   tool_calls=None, sources=None, status: str = 'done',
                   model: str = '') -> dict:
    ensure()
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            INSERT INTO office.assistant_message
                (conversation_id, actor_login, role, content, tool_calls, sources, status, model)
            VALUES (:c, :a, :r, :t, CAST(:tc AS jsonb), CAST(:s AS jsonb), :st, :m)
            RETURNING """ + _MSG_COLS), {
            'c': int(conversation_id), 'a': actor_login, 'r': str(role),
            't': str(content or ''),
            'tc': json.dumps(tool_calls or [], ensure_ascii=False, default=str),
            's': json.dumps(sources or [], ensure_ascii=False, default=str),
            'st': str(status or 'done'), 'm': str(model or '')[:128]}).mappings().first()
    return _msg_out(row)


def recent_messages(conversation_id: int, *, limit: int = 20) -> list[dict]:
    """最近 N 条消息，按时间正序返回（给多轮上下文用）。"""
    ensure()
    n = max(1, min(int(limit or 20), 200))
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            'SELECT ' + _MSG_COLS + ' FROM (SELECT ' + _MSG_COLS +
            ' FROM office.assistant_message WHERE conversation_id = :c '
            'ORDER BY id DESC LIMIT :n) t ORDER BY id ASC'),
            {'c': int(conversation_id), 'n': n}).mappings().all()
    return [_msg_out(r) for r in rows]


def list_messages(conversation_id: int, *, limit: int = 100) -> list[dict]:
    """最近 limit 条历史消息，按时间正序返回。"""
    return recent_messages(conversation_id, limit=limit)


def touch_conversation(conversation_id: int) -> None:
    with chat_engine.begin() as conn:
        conn.execute(text(
            'UPDATE office.assistant_conversation SET updated_at = now() WHERE id = :i'),
            {'i': int(conversation_id)})
