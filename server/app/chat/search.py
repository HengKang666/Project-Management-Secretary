# -*- coding: utf-8 -*-
"""消息搜索（W135）：只搜「我是成员」的会话，中文走 `body->>'text' ILIKE '%词%'`。

不用 to_tsvector：PG 内置分词器对连续中文不切词，`simple` 配置会把整句当一个词，「台区」搜不出来。
也不用 pg_trgm 撑中文：本机 PG 的 pg_trgm 对 CJK 不产 trigram（`show_trgm('台区')` 返回空），
中文串只能顺序扫描；1 万条实测 SQL 10~25ms，够 300ms 红线。trigram 表达式索引仍保留，
对含 ≥3 个 ASCII 字符的词（工号、编号）会被规划器选用。
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func, literal_column, select
from sqlalchemy.orm import Session

from app.chat.models import Conversation, Member, Message

CST = timezone(timedelta(hours=8))
SNIPPET = 40          # 命中词前后各留 40 字

# 正文取值：新格式 {"text": "..."} 取 ->>'text'；历史纯字符串标量（body 是 jsonb string）取 #>>'{}'。
# 对象型 body（文件/卡片）不把整段 JSON 当正文，避免搜 "url" 这类键名误命中。
BODY_TEXT = literal_column(
    "coalesce(chat_message.body->>'text', "
    "case when jsonb_typeof(chat_message.body) = 'string' "
    "then chat_message.body #>> '{}' end)")


def message_text(body) -> str:
    """与 SQL 的 BODY_TEXT 同口径：dict 取 text，纯字符串就是正文，其他空。"""
    if isinstance(body, dict):
        value = body.get('text')
    elif isinstance(body, str):
        value = body
    else:
        value = None
    return str(value or '')


def _like(q: str) -> str:
    esc = q.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    return '%' + esc + '%'


def snippet(body: str, q: str) -> str:
    """命中的前后 40 字摘要，命中词用 <em> 包住；非命中的字符先做 HTML 转义。"""
    text = body or ''
    m = re.search(re.escape(q), text, re.IGNORECASE)
    if m is None:
        head = text[:SNIPPET * 2]
        return _esc(head) + ('…' if len(text) > len(head) else '')
    start = max(0, m.start() - SNIPPET)
    end = min(len(text), m.end() + SNIPPET)
    return ''.join((
        '…' if start > 0 else '',
        _esc(text[start:m.start()]),
        '<em>', _esc(text[m.start():m.end()]), '</em>',
        _esc(text[m.end():end]),
        '…' if end < len(text) else '',
    ))


def _esc(value: str) -> str:
    return value.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def _parse_bound(value: str | None, *, end: bool = False) -> datetime | None:
    """`2026-12-14` 或 `2026-12-14T09:00:00`；不带时区按东八区。`end=True` 的纯日期取当天 23:59:59.999999。"""
    raw = (value or '').strip()
    if not raw:
        return None
    if len(raw) == 10:
        day = datetime.strptime(raw, '%Y-%m-%d').replace(tzinfo=CST)
        return day + timedelta(days=1) - timedelta(microseconds=1) if end else day
    dt = datetime.fromisoformat(raw)
    return dt if dt.tzinfo else dt.replace(tzinfo=CST)


def _names(db: Session, login: str, rows: list) -> tuple[dict, dict]:
    """批量取会话展示名（私聊取对端）与发送人展示名，避免逐条查。"""
    conv_ids = {int(r[0].conversation_id) for r in rows}
    dm_ids = {int(r[0].conversation_id) for r in rows if r[2] in ('direct', 'dm')}
    peer: dict[int, str] = {}
    if dm_ids:
        for cid, name, plogin in db.execute(select(
                Member.conversation_id, Member.name, Member.login).where(
                Member.conversation_id.in_(dm_ids), Member.deleted_flag == 0,
                Member.login != login)):
            peer[int(cid)] = name or plogin
    sender: dict[tuple[int, str], str] = {}
    if conv_ids:
        for cid, plogin, name in db.execute(select(
                Member.conversation_id, Member.login, Member.name).where(
                Member.conversation_id.in_(conv_ids), Member.deleted_flag == 0)):
            sender[(int(cid), plogin)] = name
    return peer, sender


def search(db: Session, login: str, q: str, *, conversation_id: int | None = None,
           sender: str | None = None, dt_from: datetime | None = None,
           dt_to: datetime | None = None, limit: int = 20, offset: int = 0) -> dict:
    q = (q or '').strip()
    if not q:
        raise ValueError('EMPTY_QUERY')
    conds = [
        Message.deleted_flag == 0,
        Message.recall_flag == 0,                       # 撤回的不进搜索
        Conversation.deleted_flag == 0,                # 已删除会话不进搜索
        Member.conversation_id == Message.conversation_id,
        Member.login == login,
        Member.deleted_flag == 0,                      # 退群/被踢后搜不到
        BODY_TEXT.ilike(_like(q), escape='\\'),
    ]
    if conversation_id is not None:
        conds.append(Message.conversation_id == int(conversation_id))
    if sender:
        conds.append(Message.sender_login == sender)
    if dt_from is not None:
        conds.append(Message.created_at >= dt_from)
    if dt_to is not None:
        conds.append(Message.created_at <= dt_to)
    base = (select(Message, Conversation.name, Conversation.kind,
                   func.count().over().label('total'))
            .join(Conversation, Conversation.id == Message.conversation_id)
            .join(Member, and_(Member.conversation_id == Message.conversation_id,
                               Member.login == login,
                               Member.deleted_flag == 0))
            .where(*conds))
    # 总数用窗口函数一次算完（少扫一遍）；偏移越界时没有行，再补一次 count
    rows = db.execute(base.order_by(Message.created_at.desc(), Message.id.desc())
                      .limit(int(limit)).offset(int(offset))).all()
    if rows:
        total = int(rows[0][-1])
    elif offset:
        total = int(db.execute(select(func.count()).select_from(
            base.with_only_columns(Message.id).subquery())).scalar_one())
    else:
        total = 0
    if not rows:
        return {'total': total, 'items': []}
    peer, senders = _names(db, login, rows)
    items = []
    for row in rows:
        m, name, kind = row[0], row[1], row[2]
        items.append({
            'conversation_id': int(m.conversation_id),
            'conversation_name': (peer.get(int(m.conversation_id)) if kind in ('direct', 'dm')
                                  else name) or '',
            'message_id': int(m.id),
            'seq': int(m.seq),
            'sender_login': m.sender_login,
            'sender_name': ('秘书' if m.sender_kind == 'bot'
                            else senders.get((int(m.conversation_id), m.sender_login), '')),
            'body': snippet(message_text(m.body), q),
            'created_at': m.created_at.isoformat() if m.created_at else None,
        })
    return {'total': total, 'items': items}
