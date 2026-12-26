# -*- coding: utf-8 -*-
"""任务状态 → 原群 system 消息（W78）。

去重账本用 `chat_task_notice.dedupe_key`（不推通知、不发私聊，只当"发过没有"的账）；
同任务同状态只发一条；逾期提醒同任务同自然日只一条。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime

from sqlalchemy import select, text

from app.chat.models import Conversation, Message
from app.core.database import SessionLocalChat

logger = logging.getLogger(__name__)


def _append_system(db, conv_id: int, body: str) -> dict | None:
    conv = db.execute(select(Conversation).where(Conversation.id == int(conv_id))
                      .with_for_update()).scalar_one_or_none()
    if conv is None or conv.deleted_flag:
        return None
    conv.last_seq = int(conv.last_seq) + 1
    msg = Message(conversation_id=conv.id, seq=conv.last_seq, sender_login='secretary',
                  sender_kind='bot', kind='system', body=body)
    db.add(msg)
    db.flush()
    return {'id': msg.id, 'conversation_id': conv.id, 'seq': msg.seq,
            'sender_login': 'secretary', 'sender_name': '秘书', 'sender_kind': 'bot',
            'kind': 'system', 'body': body, 'reply_to_id': None, 'card_json': None,
            'created_at': msg.created_at.isoformat() if msg.created_at else None}


def system_once(task_id: int, key_suffix: str, text_body: str, *,
                notice_type: str = 'assign', recipient: str = '',
                title: str = '') -> dict | None:
    """同任务同 suffix 只发一次；返回新消息（已发过返回 None）。"""
    key = 'grp_status:%d:%s' % (int(task_id), key_suffix)
    with SessionLocalChat.begin() as db:
        row = db.execute(text('SELECT conversation_id, title FROM ad_chat.chat_task '
                              'WHERE id = :i AND deleted_flag = 0'),
                         {'i': int(task_id)}).first()
        if row is None or not row[0]:
            return None
        inserted = db.execute(text(
            'INSERT INTO ad_chat.chat_task_notice '
            '(recipient_login, notice_type, task_id, title, content, dedupe_key) '
            'VALUES (:r, :ty, :t, :ti, :c, :k) '
            "ON CONFLICT (dedupe_key) WHERE dedupe_key <> '' DO NOTHING RETURNING id"),
            {'r': recipient or '', 'ty': notice_type, 't': int(task_id),
             'ti': title or row[1] or '', 'c': text_body, 'k': key}).scalar()
        if inserted is None:
            return None
        return _append_system(db, int(row[0]), text_body)


def append_system(conversation_id: int, text_body: str) -> dict | None:
    with SessionLocalChat.begin() as db:
        return _append_system(db, int(conversation_id), text_body)


def overdue_once(task_id: int, owner_login: str, title: str,
                 conversation_id: int, now=None) -> dict | None:
    """逾期在原群问一句：同任务最近一次问 + 24 小时（滚动窗口，不看自然日）。

    逻辑时间记在 `chat_task_event.payload.at`（测试注入的 now 也能对上），
    账本 dedupe_key 用时间戳保证每次问都是独立一行。
    """
    from datetime import datetime, timedelta

    now = now or datetime.now().astimezone()
    with SessionLocalChat.begin() as db:
        last = db.execute(text(
            "SELECT payload->>'at' FROM ad_chat.chat_task_event "
            "WHERE task_id = :t AND action = 'urge' AND payload->>'source' = 'overdue' "
            'ORDER BY id DESC LIMIT 1'), {'t': int(task_id)}).scalar()
        asked = 0
        if last:
            try:
                last_dt = datetime.fromisoformat(str(last))
            except ValueError:
                last_dt = None
            if last_dt is not None:
                if (now - last_dt) < timedelta(hours=24):
                    return None
                asked = db.execute(text(
                    "SELECT count(*) FROM ad_chat.chat_task_event "
                    "WHERE task_id = :t AND action = 'urge' "
                    "AND payload->>'source' = 'overdue'"), {'t': int(task_id)}).scalar() or 0
        if asked:
            body = '「%s」还没回执，已经问过 %d 次了，还需要吗？' % (title or '', int(asked))
        else:
            body = '「%s」这条今天到期，还需要吗？' % (title or '')
        key = 'overdue:%d:%s' % (int(task_id), now.isoformat())
        inserted = db.execute(text(
            'INSERT INTO ad_chat.chat_task_notice '
            '(recipient_login, notice_type, task_id, title, content, dedupe_key) '
            'VALUES (:r, :ty, :t, :ti, :c, :k) '
            "ON CONFLICT (dedupe_key) WHERE dedupe_key <> '' DO NOTHING RETURNING id"),
            {'r': owner_login or '', 'ty': 'urge', 't': int(task_id),
             'ti': '逾期提醒：%s' % (title or ''), 'c': body, 'k': key}).scalar()
        if inserted is None:
            return None
        db.execute(text(
            'INSERT INTO ad_chat.chat_task_event '
            '(task_id, action, actor_login, actor_name, content, payload) '
            "VALUES (:t, 'urge', 'secretary', '秘书', :c, CAST(:p AS jsonb))"),
            {'t': int(task_id), 'c': body,
             'p': json.dumps({'source': 'overdue', 'at': now.isoformat()},
                             ensure_ascii=False)})
        return _append_system(db, int(conversation_id), body)
