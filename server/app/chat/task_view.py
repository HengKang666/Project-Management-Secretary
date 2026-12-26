# -*- coding: utf-8 -*-
"""聊天侧任务出参映射：chat_task → 契约 v0.2 的 `Task`（12 字段，不多不少）。"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))


def rfc3339(dt) -> str | None:
    if dt is None:
        return None
    if isinstance(dt, str):
        try:
            dt = parse_due(dt)
        except (ValueError, TypeError):
            return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CST)
    return dt.astimezone(CST).isoformat(timespec='seconds')


def _owner(t: dict) -> dict | None:
    for p in t.get('assignees') or []:
        if p.get('part') == 'owner' and p.get('login_name'):
            return {'id': p['login_name'], 'name': p.get('name') or ''}
    return None


def to_task(t: dict, *, extra: dict | None = None) -> dict:
    out = {
        'id': t.get('id'),
        'title': t.get('title') or '',
        'owner': _owner(t),
        'due': rfc3339(t.get('due_at')),
        'status': t.get('status'),
        'priority': t.get('level'),
        'done_way': t.get('done_way'),
        'standard': t.get('standard'),
        'basis': t.get('basis'),
        'advice': t.get('advice_json'),
        'source_message_id': t.get('message_id'),
        'conversation_id': t.get('conversation_id'),
        'source_kind': t.get('source_kind') or 'chat',
    }
    if extra:
        out.update(extra)
    return out


def parse_due(value) -> datetime | None:
    """RFC3339（必须带 T 与时区偏移）→ datetime；空值 None；其他一律 ValueError。"""
    if value in (None, ''):
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError('datetime 必须带时区')
        return value
    text = str(value).strip()
    if 'T' not in text and 't' not in text:
        raise ValueError('must be RFC3339 date-time')
    if not (text.endswith('Z') or text.endswith('z')
            or re.search(r'[+-]\d{2}:\d{2}$', text)):
        raise ValueError('must carry timezone offset')
    if text.endswith('Z') or text.endswith('z'):
        text = text[:-1] + '+00:00'
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise ValueError('must carry timezone offset')
    return dt
