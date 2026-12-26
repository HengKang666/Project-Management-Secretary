# -*- coding: utf-8 -*-
"""聊天库（PG schema `ad_chat`）的两张表：会话 + 成员。

- `chat_conversation`：群（kind=group）与私聊话题（kind=dm，`agent_session_id` 绑 `qa.agent_session`）
- `chat_member`：一人一行，`last_read_seq` 兼作已读游标（不单建已读表）
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger, DateTime, ForeignKey, Index, SmallInteger, Text, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import ChatBase as Base

SCHEMA = 'ad_chat'


def _ts():
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Conversation(Base):
    __tablename__ = 'chat_conversation'
    __table_args__ = (
        Index('idx_chat_conv_kind', 'kind', text('created_at DESC')),
        Index('idx_chat_conv_creator', 'creator_login'),
        {'schema': SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False, default='group',
                                      server_default=text("'group'"))
    name: Mapped[str] = mapped_column(Text, nullable=False, default='',
                                      server_default=text("''"))
    creator_login: Mapped[str] = mapped_column(Text, nullable=False)
    agent_session_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    last_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0,
                                          server_default=text('0'))
    created_at: Mapped[datetime] = _ts()
    deleted_flag: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0,
                                              server_default=text('0'))


class Member(Base):
    __tablename__ = 'chat_member'
    __table_args__ = (
        Index('idx_chat_member_login', 'login', 'deleted_flag'),
        {'schema': SCHEMA},
    )

    conversation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey('ad_chat.chat_conversation.id', ondelete='CASCADE',
                               name='fk_chat_member_conv'), primary_key=True)
    login: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, default='',
                                      server_default=text("''"))
    role: Mapped[str] = mapped_column(Text, nullable=False, default='member',
                                      server_default=text("'member'"))
    joined_at: Mapped[datetime] = _ts()
    last_read_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0,
                                               server_default=text('0'))
    deleted_flag: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0,
                                              server_default=text('0'))


class Message(Base):
    __tablename__ = 'chat_message'
    __table_args__ = (
        UniqueConstraint('conversation_id', 'seq', name='uk_chat_message_seq'),
        Index('idx_chat_message_conv', 'conversation_id', text('seq DESC')),
        {'schema': SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey('ad_chat.chat_conversation.id', ondelete='CASCADE',
                               name='fk_chat_message_conv'), nullable=False)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sender_login: Mapped[str] = mapped_column(Text, nullable=False)
    sender_kind: Mapped[str] = mapped_column(Text, nullable=False, default='human',
                                             server_default=text("'human'"))
    kind: Mapped[str] = mapped_column(Text, nullable=False, default='text',
                                      server_default=text("'text'"))
    body: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict,
                                       server_default=text("'{}'::jsonb"))
    reply_to_id: Mapped[int | None] = mapped_column(BigInteger)
    card_json: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _ts()
    deleted_flag: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0,
                                              server_default=text('0'))
    # W99：撤回态（1 = 已撤回，内容不再返回）；不动 deleted_flag，列表里仍能看到「已撤回」
    recall_flag: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0,
                                             server_default=text('0'))


class Draft(Base):
    """任务识别草稿：一条消息最多一条待确认草稿。"""

    __tablename__ = 'chat_task_draft'
    __table_args__ = (
        Index('idx_chat_draft_conv', 'conversation_id', 'status'),
        {'schema': SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    conversation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey('ad_chat.chat_conversation.id', ondelete='CASCADE',
                               name='fk_chat_draft_conv'), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict,
                                          server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(Text, nullable=False, default='pending',
                                        server_default=text("'pending'"))
    task_id: Mapped[int | None] = mapped_column(BigInteger)
    created_by: Mapped[str] = mapped_column(Text, nullable=False, default='',
                                            server_default=text("''"))
    created_at: Mapped[datetime] = _ts()


TABLES = [Conversation, Member, Message, Draft]
