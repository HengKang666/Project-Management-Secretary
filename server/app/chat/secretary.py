# -*- coding: utf-8 -*-
"""「我的秘书」私聊（T1 / W75）。

- 每个人一条 `kind='dm'` 的私聊，成员 = 本人 + 秘书虚拟账号；按「本人 + 秘书」幂等。
- 秘书不是员工账号（不进业务库、不进同事列表），登录名用 `CHAT_SECRETARY_LOGIN` 配，
  默认 `secretary`。
- `chat_conversation.agent_session_id` 已改为 uuid（W75），直接绑
  `qa.agent_session.id`；不再写 `qa.agent_alias` 映射。
"""
from __future__ import annotations

import logging
import os
import uuid

from sqlalchemy import func, select, text

logger = logging.getLogger(__name__)

SECRETARY_LOGIN = (os.getenv('CHAT_SECRETARY_LOGIN') or 'secretary').strip()
SECRETARY_NAME = '秘书'


def is_secretary_dm(db, conv) -> bool:
    """这条会话是不是「本人 + 秘书」的私聊。"""
    if conv is None or conv.kind != 'dm':
        return False
    from app.chat.models import Member

    row = db.execute(
        select(Member).where(
            Member.conversation_id == conv.id,
            Member.login == SECRETARY_LOGIN,
            Member.deleted_flag == 0)).scalars().first()
    return row is not None


def _new_agent_session(db, user_id: int | None):
    """建一条 qa.agent_session（标题「我的秘书」），失败不挡会话；返回 uuid 或 None。"""
    if not user_id:
        return None
    sid = uuid.uuid4()
    try:
        with db.begin_nested():
            db.execute(text(
                'INSERT INTO qa.agent_session (id, user_id, title) '
                'VALUES (CAST(:id AS uuid), :u, :t) ON CONFLICT (id) DO NOTHING'),
                {'id': str(sid), 'u': int(user_id), 't': '我的秘书'})
        return sid
    except Exception as exc:                                # noqa: BLE001 - 记忆绑定可后补
        logger.warning('secretary_agent_session_bind_failed: %s', exc)
        return None


def add_to_group(db, conv_id: int) -> None:
    """群里补一条秘书成员（role='bot'）；已在群就不动。调用方负责 commit。"""
    from app.chat.models import Member

    row = db.get(Member, {'conversation_id': int(conv_id), 'login': SECRETARY_LOGIN})
    if row is None:
        db.add(Member(conversation_id=int(conv_id), login=SECRETARY_LOGIN,
                      name=SECRETARY_NAME, role='bot'))
    elif row.deleted_flag:
        row.deleted_flag = 0
        row.role = 'bot'
        row.name = SECRETARY_NAME


def ensure_group_members() -> int:
    """一次性补齐：所有现存群都补上秘书成员。返回补了几条（幂等）。"""
    from sqlalchemy import text

    from app.core.database import SessionLocalChat

    with SessionLocalChat.begin() as db:
        rows = db.execute(text(
            "SELECT c.id FROM ad_chat.chat_conversation c "
            "WHERE c.kind = 'group' AND c.deleted_flag = 0 "
            "AND NOT EXISTS (SELECT 1 FROM ad_chat.chat_member m "
            "                WHERE m.conversation_id = c.id AND m.login = :s "
            "                  AND m.deleted_flag = 0)"), {'s': SECRETARY_LOGIN}).scalars().all()
        for cid in rows:
            add_to_group(db, int(cid))
    return len(rows)


def ensure(db, actor) -> tuple:
    """取/建我的秘书私聊，返回 (conversation, my_member)。幂等；无绑定时补绑。"""
    from app.chat.models import Conversation, Member

    login = actor.username
    user_id = getattr(actor, 'user_id', None)
    conv = db.execute(
        select(Conversation).join(Member, Member.conversation_id == Conversation.id)
        .where(Conversation.kind == 'dm', Conversation.deleted_flag == 0,
               Member.login.in_([login, SECRETARY_LOGIN]), Member.deleted_flag == 0)
        .group_by(Conversation.id)
        .having(func.count(func.distinct(Member.login)) == 2)
        .order_by(Conversation.id)).scalars().first()
    if conv is None:
        conv = Conversation(kind='dm', name='', creator_login=login)
        db.add(conv)
        db.flush()
        my_name = getattr(actor, 'display_name', None) or actor.username
        db.add(Member(conversation_id=conv.id, login=login, name=my_name, role='owner'))
        db.add(Member(conversation_id=conv.id, login=SECRETARY_LOGIN,
                      name=SECRETARY_NAME, role='member'))
        conv.agent_session_id = _new_agent_session(db, user_id)
        db.commit()
        return conv, db.get(Member, {'conversation_id': conv.id, 'login': login})
    if conv.agent_session_id is None and user_id:
        conv.agent_session_id = _new_agent_session(db, user_id)
        db.commit()
    return conv, db.get(Member, {'conversation_id': conv.id, 'login': login})
