# -*- coding: utf-8 -*-
"""通知反馈人（FB-02）：复用现有聊天机制，给反馈人的「我的秘书」私聊发一条系统消息。

不建 feedback_notice 表；不推群消息。发送失败只记日志、不抛（不影响发布/驳回）。
"""
from __future__ import annotations

import logging

from sqlalchemy import select, text

from app.core.database import SessionLocalChat, chat_engine

logger = logging.getLogger(__name__)


def send_secretary_message(login: str, body: str, *, user_id=None, name: str = '') -> bool:
    """在 login 的「我的秘书」私聊里追加一条 secretary 系统消息（幂等确保会话）。"""
    login = str(login or '').strip()
    body = str(body or '').strip()
    if not login or not body:
        return False
    try:
        from app.chat import alert_notify, secretary as sec
        from app.chat.models import Conversation, Message

        conv_id = alert_notify._secretary_dm(login, name or login,
                                             user_id=user_id)
        with SessionLocalChat.begin() as db:
            conv = db.execute(
                select(Conversation).where(Conversation.id == int(conv_id))
                .with_for_update()).scalars().first()
            if conv is None or conv.deleted_flag:
                raise RuntimeError('秘书私聊不存在或已删除')
            conv.last_seq = int(conv.last_seq) + 1
            db.add(Message(
                conversation_id=conv.id, seq=conv.last_seq,
                sender_login=sec.SECRETARY_LOGIN, sender_kind='bot', kind='system',
                body={'text': body}))
        return True
    except Exception as exc:                                # noqa: BLE001
        logger.warning('feedback notify failed login=%s: %s', login, exc)
        return False


def notify_case(case_id: int, body: str, *, kind: str = 'case_update') -> dict:
    """给处理单的反馈人发一条系统消息；成功则回写 notified_at。"""
    case_id = int(case_id or 0)
    if not case_id:
        return {'sent': False, 'reason': 'no_case'}
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            'SELECT id, reporter_login, reporter_user_id, title, status, notified_at '
            'FROM office.feedback_case WHERE id = :i'), {'i': case_id}).mappings().first()
    if not row:
        return {'sent': False, 'reason': 'case_not_found'}
    login = str(row.get('reporter_login') or '').strip()
    if not login:
        return {'sent': False, 'reason': 'no_reporter'}
    sent = send_secretary_message(
        login, body, user_id=row.get('reporter_user_id'), name=login)
    if sent:
        try:
            with chat_engine.begin() as conn:
                conn.execute(text(
                    'UPDATE office.feedback_case SET notified_at = now(), '
                    'updated_at = now() WHERE id = :i'), {'i': case_id})
        except Exception as exc:                            # noqa: BLE001
            logger.warning('feedback notify mark failed case=%s: %s', case_id, exc)
    return {'sent': sent, 'case_id': case_id, 'login': login, 'kind': kind}
