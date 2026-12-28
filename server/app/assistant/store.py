# -*- coding: utf-8 -*-
"""BE-02/BE-03：助手会话、消息与写操作待确认记录落库（平台级 AI 助手）。

表（office schema，懒建；不动旧 ad_chat 会话/消息表）：
- `office.assistant_conversation`（id / actor_login / title / 时间）
- `office.assistant_message`（conversation_id / role / content / tool_calls / sources / status / model）
- `office.assistant_confirmation`（写操作待确认卡：本人、一次性、过期时间、执行结果/回读）
"""
from __future__ import annotations

import json
import logging
import uuid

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
    ('office.assistant_confirmation', """
        CREATE TABLE IF NOT EXISTS office.assistant_confirmation (
            id                   bigserial PRIMARY KEY,
            confirm_id           varchar(64) NOT NULL UNIQUE,
            conversation_id      bigint NOT NULL REFERENCES office.assistant_conversation(id) ON DELETE CASCADE,
            actor_login          text NOT NULL,
            service_code         varchar(64) NOT NULL,
            tool_name            text NOT NULL,
            arguments            jsonb NOT NULL DEFAULT '{}'::jsonb,
            payload              jsonb NOT NULL DEFAULT '{}'::jsonb,
            status               varchar(16) NOT NULL DEFAULT 'pending'
                                 CHECK (status IN ('pending', 'confirmed', 'cancelled', 'expired')),
            expires_at           timestamptz NOT NULL,
            created_at           timestamptz NOT NULL DEFAULT now(),
            confirmed_at         timestamptz,
            cancelled_at         timestamptz,
            assistant_message_id bigint,
            result               jsonb,
            readback             jsonb,
            readback_ok          boolean,
            error                text NOT NULL DEFAULT '',
            updated_at           timestamptz NOT NULL DEFAULT now()
        )"""),
    ('idx_assistant_confirmation_actor',
     'CREATE INDEX IF NOT EXISTS idx_assistant_confirmation_actor '
     'ON office.assistant_confirmation (actor_login, status, created_at DESC)'),
    ('idx_assistant_confirmation_conv',
     'CREATE INDEX IF NOT EXISTS idx_assistant_confirmation_conv '
     'ON office.assistant_confirmation (conversation_id, id)'),
]

_CONV_COLS = 'id, actor_login, title, created_at, updated_at'
_MSG_COLS = ('id, conversation_id, actor_login, role, content, tool_calls, sources, status, '
             'model, created_at')
_CONF_COLS = ('id, confirm_id, conversation_id, actor_login, service_code, tool_name, arguments, '
              'payload, status, expires_at, created_at, confirmed_at, cancelled_at, '
              'assistant_message_id, result, readback, readback_ok, error, updated_at')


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


def _conf_out(row) -> dict:
    if row is None:
        return None
    d = dict(row)
    d['id'] = int(d['id'])
    d['conversation_id'] = int(d['conversation_id'])
    d['arguments'] = _json(d.get('arguments'), {})
    d['payload'] = _json(d.get('payload'), {})
    d['result'] = _json(d.get('result'), None) if d.get('result') is not None else None
    d['readback'] = _json(d.get('readback'), None) if d.get('readback') is not None else None
    if d.get('assistant_message_id') is not None:
        d['assistant_message_id'] = int(d['assistant_message_id'])
    for k in ('expires_at', 'created_at', 'confirmed_at', 'cancelled_at', 'updated_at'):
        d[k] = _iso(d.get(k))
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


# ── BE-03：写操作待确认记录（本人、一次性、10 分钟过期） ────────────────────
def create_confirmation(*, conversation_id: int, actor_login: str, service_code: str,
                        tool_name: str, arguments: dict, payload: dict, ttl: int) -> dict:
    ensure()
    confirm_id = uuid.uuid4().hex
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            INSERT INTO office.assistant_confirmation
                (confirm_id, conversation_id, actor_login, service_code, tool_name,
                 arguments, payload, status, expires_at)
            VALUES (:cid, :c, :a, :s, :t, CAST(:args AS jsonb), CAST(:p AS jsonb),
                    'pending', now() + make_interval(secs => :ttl))
            RETURNING """ + _CONF_COLS), {
            'cid': confirm_id, 'c': int(conversation_id), 'a': str(actor_login or ''),
            's': str(service_code or ''), 't': str(tool_name or ''),
            'args': json.dumps(arguments or {}, ensure_ascii=False, default=str),
            'p': json.dumps(payload or {}, ensure_ascii=False, default=str),
            'ttl': int(ttl)}).mappings().first()
    return _conf_out(row)


def get_confirmation(confirm_id: str) -> dict | None:
    ensure()
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            'SELECT ' + _CONF_COLS + ' FROM office.assistant_confirmation WHERE confirm_id = :cid'),
            {'cid': str(confirm_id or '').strip()}).mappings().first()
    return _conf_out(row) if row else None


def claim_confirmation(confirm_id: str, actor_login: str) -> dict | None:
    """原子消费：仅本人、仍待确认、未过期的记录；成功后状态置 confirmed。"""
    ensure()
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE office.assistant_confirmation
               SET status = 'confirmed', confirmed_at = now(), updated_at = now()
             WHERE confirm_id = :cid AND actor_login = :a
               AND status = 'pending' AND expires_at > now()
            RETURNING """ + _CONF_COLS), {
            'cid': str(confirm_id or '').strip(), 'a': str(actor_login or '')}).mappings().first()
    return _conf_out(row) if row else None


def cancel_confirmation(confirm_id: str, actor_login: str) -> dict | None:
    """取消：仅本人、仍待确认、未过期；取消后不可再确认。"""
    ensure()
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE office.assistant_confirmation
               SET status = 'cancelled', cancelled_at = now(), updated_at = now()
             WHERE confirm_id = :cid AND actor_login = :a
               AND status = 'pending' AND expires_at > now()
            RETURNING """ + _CONF_COLS), {
            'cid': str(confirm_id or '').strip(), 'a': str(actor_login or '')}).mappings().first()
    return _conf_out(row) if row else None


def expire_confirmation(confirmation_id: int) -> dict | None:
    ensure()
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE office.assistant_confirmation
               SET status = 'expired', updated_at = now()
             WHERE id = :i AND status = 'pending' AND expires_at <= now()
            RETURNING """ + _CONF_COLS), {'i': int(confirmation_id)}).mappings().first()
    return _conf_out(row) if row else None


def finish_confirmation(confirmation_id: int, *, result=None, readback=None,
                        readback_ok=None, error: str = '') -> dict | None:
    ensure()
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE office.assistant_confirmation
               SET result = CAST(:r AS jsonb), readback = CAST(:rb AS jsonb),
                   readback_ok = :ok, error = :e, updated_at = now()
             WHERE id = :i
            RETURNING """ + _CONF_COLS), {
            'r': json.dumps(result, ensure_ascii=False, default=str) if result is not None else None,
            'rb': json.dumps(readback, ensure_ascii=False, default=str) if readback is not None else None,
            'ok': readback_ok, 'e': str(error or '')[:2000], 'i': int(confirmation_id)}).mappings().first()
    return _conf_out(row) if row else None


def attach_confirmation_message(confirm_ids: list[str], message_id: int) -> None:
    if not confirm_ids:
        return
    ensure()
    with chat_engine.begin() as conn:
        for cid in confirm_ids:
            conn.execute(text("""
                UPDATE office.assistant_confirmation
                   SET assistant_message_id = :m, updated_at = now()
                 WHERE confirm_id = :cid"""), {'m': int(message_id), 'cid': str(cid)})
