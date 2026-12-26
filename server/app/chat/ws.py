# -*- coding: utf-8 -*-
"""聊天 WebSocket（T3）：`/ws/chat?ticket=&after_seq=`。

- 鉴权（SEC-01）：优先 `?ticket=`（`POST /api/chat/ws-ticket` 用现有 JWT 认证签发，60 秒、一次性、绑定用户）；
  过渡期保留 `?token=`（JWT）保证当前前端不断，`WS_ALLOW_LEGACY_TOKEN=0` 可关闭旧通道；
  鉴权失败关闭码 4401，并用 close reason 区分 missing/invalid/expired/reused。
- 访问日志脱敏：给 uvicorn.access / uvicorn.error 装过滤器，query 里 token/ticket 的值与整段 JWT 记为 ***。
- 订阅：按成员关系推送；连接建立后用 `after_seq` 补发断线期间的消息
- 心跳：`HEARTBEAT_SECONDS` 发 ping，`PONG_TIMEOUT` 内没 pong 即断开（默认 30s / 10s）
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app.chat.models import Member, Message
from app.core.database import SessionLocalChat
from app.core.deps import CurrentActor, get_current_actor
from app.core.security import decode_access_token

router = APIRouter()

HEARTBEAT_SECONDS = 30.0
PONG_TIMEOUT = 10.0

# ── SEC-01：一次性 WebSocket 票据（只存哈希，内存短 TTL）─────────────────
WS_TICKET_TTL = 60.0
_MAX_TICKETS = 4096
_TICKETS: dict[str, tuple[str, float]] = {}   # sha256(ticket) -> (login, expires_at monotonic)
_USED: dict[str, float] = {}                  # sha256(ticket) -> expires_at monotonic
_TICKET_LOCK = threading.Lock()


def _ticket_digest(ticket: str) -> str:
    return hashlib.sha256(ticket.encode("utf-8")).hexdigest()


def _prune_tickets(now: float) -> None:
    for key in [k for k, (_, exp) in _TICKETS.items() if exp <= now]:
        _TICKETS.pop(key, None)
    for key in [k for k, exp in _USED.items() if exp <= now]:
        _USED.pop(key, None)


def issue_ticket(login: str, ttl_seconds: float | None = None) -> tuple[str, int]:
    """签发一次性票据，绑定 user login；返回 (票据明文, 有效秒数)。"""
    login = str(login or "").strip()
    if not login:
        raise ValueError("login required")
    ttl = float(WS_TICKET_TTL if ttl_seconds is None else ttl_seconds)
    if ttl <= 0:
        ttl = 0.001
    ticket = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _TICKET_LOCK:
        if len(_TICKETS) >= _MAX_TICKETS:
            _prune_tickets(now)
            while len(_TICKETS) >= _MAX_TICKETS:
                _TICKETS.pop(next(iter(_TICKETS)))
        _TICKETS[_ticket_digest(ticket)] = (login, now + ttl)
    return ticket, max(1, int(round(ttl)))


def consume_ticket(ticket: str | None) -> tuple[str, str | None]:
    """一次性消费票据；返回 (status, login)，status: ok / expired / reused / invalid。"""
    raw = str(ticket or "").strip()
    if not raw:
        return "invalid", None
    digest = _ticket_digest(raw)
    now = time.monotonic()
    with _TICKET_LOCK:
        rec = _TICKETS.get(digest)
        if rec is not None:
            login, exp = rec
            if exp <= now:
                _TICKETS.pop(digest, None)
                return "expired", None
            _TICKETS.pop(digest, None)
            _USED[digest] = exp
            return "ok", login
        if digest in _USED:
            return "reused", None
    return "invalid", None


@router.post("/api/chat/ws-ticket", summary="签发一次性 WebSocket 票据（60 秒，一次性，绑定当前用户）")
def ws_ticket(response: Response,
              actor: CurrentActor = Depends(get_current_actor)) -> dict:
    login = str(getattr(actor, "username", "") or "").strip()
    if not login:
        raise HTTPException(status_code=401,
                            detail={"code": "NOT_AUTHENTICATED", "message": "缺少访问凭证"})
    ticket, expires_in = issue_ticket(login)
    response.headers["Cache-Control"] = "no-store"
    return {"ticket": ticket, "expires_in": expires_in}


# ── 访问日志脱敏（uvicorn.access / uvicorn.error）────────────────────────
_QUERY_SECRET_RE = re.compile(r'([?&](?:token|ticket|access_token)=)[^&\s"\'<>]*', re.I)
_JWT_RE = re.compile(r'\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\b')


def _redact_log_value(value):
    if not isinstance(value, str):
        return value
    value = _QUERY_SECRET_RE.sub(r"\1***", value)
    return _JWT_RE.sub("***", value)


class _SensitiveQueryFilter(logging.Filter):
    """把访问日志（含 WebSocket accepted）里的 token/ticket 与 JWT 替换成 ***。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                record.msg = _redact_log_value(record.msg)
            if isinstance(record.args, tuple):
                record.args = tuple(_redact_log_value(a) for a in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: _redact_log_value(v) for k, v in record.args.items()}
        except Exception:                               # noqa: BLE001 - 脱敏失败不改变日志行为
            pass
        return True


def _install_log_redaction() -> None:
    flt = _SensitiveQueryFilter()
    for name in ("uvicorn.access", "uvicorn.error",
                 "websockets", "websockets.server", "websockets.legacy.server"):
        target = logging.getLogger(name)
        if not any(isinstance(f, _SensitiveQueryFilter) for f in target.filters):
            target.addFilter(flt)


_install_log_redaction()


def _legacy_token_allowed() -> bool:
    raw = (os.environ.get("WS_ALLOW_LEGACY_TOKEN", "1") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _authenticate_ws(ticket: str | None, token: str | None) -> tuple[str, str]:
    if ticket:
        status, login = consume_ticket(ticket)
        if status == "ok" and login:
            return login, ""
        reasons = {"expired": "ticket expired", "reused": "ticket already used",
                   "invalid": "invalid ticket"}
        return "", reasons.get(status, "invalid ticket")
    if token:
        if not _legacy_token_allowed():
            return "", "legacy token disabled"
        payload = decode_access_token(token)
        login = str((payload or {}).get("username") or "").strip()
        if payload and login:
            return login, ""
        return "", "invalid or expired token"
    return "", "missing credentials"


async def _reject_ws(ws: WebSocket, reason: str) -> None:
    try:
        await ws.accept()
        await ws.close(code=4401, reason=reason)
    except Exception:                                   # noqa: BLE001 - 对端已断开
        pass


class Conn:
    def __init__(self, ws: WebSocket, login: str):
        self.ws = ws
        self.login = login
        self.pong = asyncio.Event()

    async def send(self, data: dict) -> None:
        await self.ws.send_json(data)


_conns: dict[str, set[Conn]] = {}


def _add(conn: Conn) -> None:
    _conns.setdefault(conn.login, set()).add(conn)


def _remove(conn: Conn) -> None:
    group = _conns.get(conn.login)
    if group is not None:
        group.discard(conn)
        if not group:
            _conns.pop(conn.login, None)


def count() -> int:
    return sum(len(v) for v in _conns.values())


async def _send_logins(logins: list[str], event: dict) -> None:
    for login in logins:
        for conn in list(_conns.get(login, ())):
            try:
                await conn.send(event)
            except Exception:                       # noqa: BLE001 - 单个连接坏了不拖累其他
                _remove(conn)


async def push_message(logins: list[str], msg: dict) -> None:
    await _send_logins(logins, {'type': 'message', 'conversation_id': msg['conversation_id'],
                                'seq': msg['seq'], 'message': msg})


async def push_read(logins: list[str], info: dict) -> None:
    await _send_logins(logins, {'type': 'read', **info})


async def push_event(logins: list[str], event: dict) -> None:
    await _send_logins(logins, event)


def _msg_dict(m: Message) -> dict:
    return {'id': m.id, 'conversation_id': m.conversation_id, 'seq': m.seq,
            'sender_login': m.sender_login, 'sender_kind': m.sender_kind,
            'kind': m.kind, 'body': m.body or {}, 'reply_to_id': m.reply_to_id,
            'card_json': m.card_json,
            'created_at': m.created_at.isoformat() if m.created_at else None}


def _backlog(login: str, after_seq: int) -> list[dict]:
    with SessionLocalChat() as db:
        convs = list(db.execute(select(Member.conversation_id).where(
            Member.login == login, Member.deleted_flag == 0)).scalars())
        if not convs:
            return []
        rows = db.execute(select(Message).where(
            Message.conversation_id.in_(convs), Message.seq > int(after_seq),
            Message.deleted_flag == 0).order_by(Message.conversation_id, Message.seq)
            .limit(200)).scalars().all()
        return [_msg_dict(m) for m in rows]


async def _reader(conn: Conn) -> None:
    while True:
        raw = await conn.ws.receive_text()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get('type') == 'pong':
            conn.pong.set()


@router.websocket('/ws/chat')
async def ws_chat(ws: WebSocket, token: str | None = Query(default=None),
                  ticket: str | None = Query(default=None), after_seq: int = 0):
    login, reason = _authenticate_ws(ticket, token)
    if not login:
        await _reject_ws(ws, reason)
        return

    await ws.accept()
    conn = Conn(ws, login)
    _add(conn)
    reader = None
    try:
        for msg in _backlog(login, int(after_seq or 0)):
            await ws.send_json({'type': 'message', 'conversation_id': msg['conversation_id'],
                                'seq': msg['seq'], 'message': msg})
        reader = asyncio.create_task(_reader(conn))
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            conn.pong.clear()
            await ws.send_json({'type': 'ping'})
            try:
                await asyncio.wait_for(conn.pong.wait(), timeout=PONG_TIMEOUT)
            except TimeoutError:
                await ws.close(code=4408)
                break
    except WebSocketDisconnect:
        pass
    finally:
        if reader is not None:
            reader.cancel()
        _remove(conn)
