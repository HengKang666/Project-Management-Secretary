# -*- coding: utf-8 -*-
"""预警转任务后的「秘书私聊一句话」（T9 / W86）。

预警命中已经由 `services/dispatch_from_digest.dispatch_alerts` 写成
`ad_chat.chat_task`（幂等键 `alert:<batch>:<idx>`）。这里只补后半句：

- 给任务负责人**私聊**发一条：哪条预警、变成了什么任务、什么时候要；
- 私聊落在负责人与秘书的 dm 会话（`ad_chat.conversation.kind='dm'`，成员含 secretary）；
- **不发群消息**：本模块不碰任何 `kind='group'` 会话，也不调 `chat.notify.append_system`；
- 幂等：发送账本用 `chat_task_notice.dedupe_key = <任务幂等键>:notice`，
  同一批预警重跑不会重发；
- 失败降级：私聊发不出去只记日志、撤掉账本（下次可补发），任务本身不受影响。

账本行 `recipient_login=''`：它是「发过没有」的凭据，不塞进谁的未读通知里。
"""
from __future__ import annotations

import logging
from types import SimpleNamespace

from sqlalchemy import select, text

from app.chat.models import Conversation, Message
from app.core.database import SessionLocalChat

logger = logging.getLogger(__name__)

SECRETARY_LOGIN = 'secretary'
TASK_SQL = ('SELECT id, task_no, title, owner_login, owner_name, source_text, '
            'due_at, reply_due_at, dedupe_key FROM ad_chat.chat_task '
            'WHERE id = :i AND deleted_flag = 0')


def _iso(v) -> str:
    return v.isoformat() if hasattr(v, 'isoformat') else ''


def _when(row) -> str:
    """时限从 requirement 文本里取「时限：…」，取不到退回 due_at / 回执时限。"""
    for line in (row['source_text'] or '').splitlines():
        line = line.strip()
        if line.startswith('时限：'):
            v = line[len('时限：'):].strip()
            if v:
                return '要求 %s 前完成' % v
    if row['due_at'] is not None:
        return '要求 %s 前完成' % _iso(row['due_at'])[:16].replace('T', ' ')
    if row['reply_due_at'] is not None:
        return '回执时限 %s' % _iso(row['reply_due_at'])[:16].replace('T', ' ')
    return '时限待定'


def sentence(row) -> str:
    """一句话：哪条预警 → 什么任务 → 什么时候要。"""
    title = (row['title'] or '预警事项').strip()
    task_no = (row['task_no'] or '').strip()
    text = '预警「%s」已转成你的待办' % title
    if task_no:
        text += ' %s' % task_no
    return text + '，%s。' % _when(row)


def _claim(row, key: str) -> bool:
    """抢发送权：写进 notice 账本，返回 True 才是第一次发。"""
    with SessionLocalChat.begin() as db:
        got = db.execute(text(
            'INSERT INTO ad_chat.chat_task_notice '
            '(recipient_login, notice_type, task_id, title, content, dedupe_key) '
            'VALUES (:r, :ty, :t, :ti, :c, :k) '
            "ON CONFLICT (dedupe_key) WHERE dedupe_key <> '' DO NOTHING RETURNING id"),
            {'r': '', 'ty': 'assign', 't': int(row['id']),
             'ti': '预警转任务：%s' % (row['title'] or ''),
             'c': sentence(row), 'k': key}).scalar()
    return got is not None


def _release(key: str) -> None:
    """发送失败退回账本，让下一次重跑还能补发。"""
    try:
        with SessionLocalChat.begin() as db:
            db.execute(text('DELETE FROM ad_chat.chat_task_notice WHERE dedupe_key = :k'),
                       {'k': key})
    except Exception as exc:                        # noqa: BLE001 - 退账本失败只记日志
        logger.warning('alert_dm_release_failed key=%s: %s', key, exc)


def _secretary_dm(login: str, name: str = '', user_id: int | None = None) -> int:
    """负责人与秘书的 dm 会话（没有就建，复用 T1 的幂等 ensure）。"""
    from app.chat import secretary as sec

    with SessionLocalChat() as db:
        actor = SimpleNamespace(username=login, display_name=name or login,
                                user_id=user_id)
        conv, _member = sec.ensure(db, actor)
        return int(conv.id)


def _deliver(conv_id: int, body: str) -> None:
    """在 dm 会话里追加一条秘书消息。"""
    with SessionLocalChat.begin() as db:
        conv = db.execute(select(Conversation).where(Conversation.id == int(conv_id))
                          .with_for_update()).scalars().first()
        if conv is None or conv.deleted_flag:
            raise RuntimeError('秘书私聊不存在或已删除')
        conv.last_seq = int(conv.last_seq) + 1
        db.add(Message(conversation_id=conv.id, seq=conv.last_seq,
                       sender_login=SECRETARY_LOGIN, sender_kind='bot', kind='text',
                       body={'text': body}))


def notify_tasks(tasks: list[dict], *, deliver=None) -> dict:
    """给每条任务的负责人发一句私聊。tasks 是 create_task 的返回行（含 id）。

    返回 `{sent, skipped, failed, errors}`；单条失败不抛，任务照常留着。
    """
    sent = skipped = failed = 0
    errors: list[dict] = []
    for t in tasks or []:
        try:
            with SessionLocalChat() as db:
                row = db.execute(text(TASK_SQL), {'i': int(t['id'])}).mappings().first()
            if row is None or not (row['dedupe_key'] or '').startswith('alert:'):
                skipped += 1
                continue
            owner = (row['owner_login'] or '').strip()
            if not owner:
                skipped += 1
                continue
            key = '%s:notice' % row['dedupe_key']
            if not _claim(row, key):
                skipped += 1
                continue
            try:
                conv_id = _secretary_dm(owner, row['owner_name'] or '')
                (deliver or _deliver)(conv_id, sentence(row))
                sent += 1
            except Exception as exc:                # noqa: BLE001 - 私聊失败不拖累任务
                _release(key)
                failed += 1
                errors.append({'task_id': int(row['id']), 'owner_login': owner,
                               'error': '%s: %s' % (type(exc).__name__, str(exc)[:160])})
                logger.warning('alert_dm_failed task=%s owner=%s: %s',
                               row['id'], owner, exc)
        except Exception as exc:                    # noqa: BLE001 - 逐条兜底
            failed += 1
            errors.append({'task_id': t.get('id'),
                           'error': '%s: %s' % (type(exc).__name__, str(exc)[:160])})
            logger.warning('alert_notify_failed task=%s: %s', t.get('id'), exc)
    return {'sent': sent, 'skipped': skipped, 'failed': failed, 'errors': errors}


def last_sent_at() -> str:
    """运维排障用：最近一次成功发送的时间。"""
    with SessionLocalChat() as db:
        v = db.execute(text("SELECT max(created_at) FROM ad_chat.chat_task_notice "
                            "WHERE dedupe_key LIKE 'alert:%:notice'")).scalar()
    return _iso(v) or ''
