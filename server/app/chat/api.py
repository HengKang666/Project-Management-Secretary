# -*- coding: utf-8 -*-
"""聊天接口 T1：会话与成员（`/api/chat`）。"""
from __future__ import annotations

import logging
import re
from datetime import date

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.chat.init import ensure
from app.chat.models import Conversation, Draft, Member, Message
from app.core.config import settings
from app.core.database import get_db_chat
from app.core.deps import CurrentActor, get_current_actor

router = APIRouter(prefix='/chat', tags=['聊天'])
logger = logging.getLogger(__name__)

ensure()

# T10：老群补齐秘书成员（幂等，只补没补过的群）
try:
    from app.chat import secretary as _secretary_boot

    _secretary_boot.ensure_group_members()
except Exception as _exc:                        # noqa: BLE001 - 补齐失败不挡启动
    logger.warning('secretary_group_backfill_failed: %s', _exc)


def _err(code: str, status: int, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={'code': code, 'message': message})


def _person(login: str) -> dict:
    from app.services import identity as scope

    return scope.who(login)


def _member(db: Session, conv_id: int, login: str, *, with_conv: bool = False):
    conv = db.get(Conversation, int(conv_id))
    if conv is None or conv.deleted_flag:
        raise _err('NOT_FOUND', 404, '会话不存在')
    m = db.get(Member, {'conversation_id': conv.id, 'login': login})
    if m is None or m.deleted_flag:
        raise _err('NOT_MEMBER', 403, '你不是这个会话的成员')
    return (conv, m) if with_conv else m


def _conv_out(db: Session, conv: Conversation, me: Member) -> dict:
    count = db.execute(select(func.count()).select_from(Member).where(
        Member.conversation_id == conv.id, Member.deleted_flag == 0)).scalar_one()
    name = conv.name
    pinned = False
    if conv.kind in ('direct', 'dm'):
        from app.chat import secretary as secretary_mod

        peer = db.execute(select(Member).where(
            Member.conversation_id == conv.id, Member.login != me.login,
            Member.deleted_flag == 0).limit(1)).scalars().first()
        if peer is not None:
            name = peer.name or peer.login
        pinned = secretary_mod.is_secretary_dm(db, conv)
    return {
        'id': conv.id, 'kind': conv.kind, 'name': name,
        'creator_login': conv.creator_login,
        'agent_session_id': str(conv.agent_session_id) if conv.agent_session_id else None,
        'members': int(count), 'last_seq': conv.last_seq,
        'unread': max(int(conv.last_seq) - int(me.last_read_seq), 0),
        'pinned': bool(pinned),
        'created_at': conv.created_at.isoformat() if conv.created_at else None,
    }


def _member_out(m: Member) -> dict:
    return {'login': m.login, 'name': m.name, 'role': m.role,
            'joined_at': m.joined_at.isoformat() if m.joined_at else None,
            'last_read_seq': m.last_read_seq}


def _members(db: Session, conv_id: int) -> list[dict]:
    rows = db.execute(select(Member).where(Member.conversation_id == conv_id,
                                           Member.deleted_flag == 0)
                      .order_by(Member.role, Member.joined_at)).scalars().all()
    return [_member_out(m) for m in rows]


class ConvIn(BaseModel):
    name: str
    members: list[str] = []


class MembersIn(BaseModel):
    logins: list[str] = []


@router.get('/conversations', summary='我的会话列表')
def list_conversations(actor: CurrentActor = Depends(get_current_actor),
                       db: Session = Depends(get_db_chat)):
    rows = db.execute(
        select(Conversation, Member).join(Member, Member.conversation_id == Conversation.id)
        .where(Member.login == actor.username, Member.deleted_flag == 0,
               Conversation.deleted_flag == 0)
        .order_by(Conversation.created_at.desc())).all()
    items = [_conv_out(db, c, m) for c, m in rows]
    # 「我的秘书」恒排第一，其余维持原顺序（创建时间倒序）
    pinned = [x for x in items if x['pinned']]
    rest = [x for x in items if not x['pinned']]
    if pinned:
        pinned.sort(key=lambda x: x['created_at'] or '', reverse=True)
        items = pinned + rest
    return {'items': items}


@router.get('/secretary', summary='我的秘书私聊（无则建，幂等）')
def my_secretary(actor: CurrentActor = Depends(get_current_actor),
                 db: Session = Depends(get_db_chat)):
    from app.chat import secretary as secretary_mod

    conv, me = secretary_mod.ensure(db, actor)
    return _conv_out(db, conv, me)


@router.get('/secretary/brief', summary='秘书摘要：今天几件、逾期几件、下一条')
def secretary_brief(actor: CurrentActor = Depends(get_current_actor)):
    from datetime import datetime

    from app.chat import task_store
    from app.chat.task_view import CST, rfc3339

    now = rfc3339(datetime.now(CST))
    tasks = task_store.my_open(actor.username, 100)
    overdue = 0
    next_title = None
    for t in tasks:
        due = t.get('due_at')
        if due and str(due) < now:
            overdue += 1
        elif due and next_title is None:
            next_title = t.get('title') or ''
    return {'today': len(tasks), 'overdue': overdue, 'next_due_title': next_title}


@router.post('/conversations', status_code=201, summary='建群')
def create_conversation(body: ConvIn, actor: CurrentActor = Depends(get_current_actor),
                        db: Session = Depends(get_db_chat)):
    login = actor.username
    name = (body.name or '').strip()
    if not name:
        raise _err('BAD_NAME', 400, '群名不能为空')
    people = []
    for m in dict.fromkeys([login, *body.members]):
        p = _person(m)
        if not p.get('employee_id'):
            raise _err('BAD_MEMBER', 400, '找不到员工 %s' % m)
        people.append(p)
    conv = Conversation(kind='group', name=name, creator_login=login)
    db.add(conv)
    db.flush()
    for p in people:
        db.add(Member(conversation_id=conv.id, login=p['login'],
                      name=p.get('name') or '',
                      role='owner' if p['login'] == login else 'member'))
    from app.chat import secretary as secretary_mod

    secretary_mod.add_to_group(db, conv.id)            # 秘书是群成员（role='bot'）
    db.commit()
    return _conv_out(db, conv, db.get(Member, {'conversation_id': conv.id, 'login': login}))


class DirectIn(BaseModel):
    login: str


def _active_employee(login: str) -> dict | None:
    """业务库按登录名查在职员工（已删除/已停用都算查不到）。"""
    from app.core.database import MySQLBusinessSession

    s = MySQLBusinessSession()
    try:
        row = s.execute(text(
            'SELECT login_name, actual_name FROM t_employee '
            'WHERE login_name = :l AND deleted_flag = 0 AND disabled_flag = 0 LIMIT 1'),
            {'l': login}).mappings().first()
    finally:
        s.close()
    if row is None:
        return None
    return {'login': row['login_name'], 'name': row['actual_name'] or ''}


@router.post('/conversations/direct', summary='打开与某人的私聊（幂等）')
def direct_conversation(body: DirectIn, actor: CurrentActor = Depends(get_current_actor),
                        db: Session = Depends(get_db_chat)):
    me_login = actor.username
    other_login = (body.login or '').strip()
    if not other_login:
        raise _err('BAD_TARGET', 400, '对方登录名不能为空')
    if other_login == me_login:
        raise _err('BAD_TARGET', 400, '不能和自己建会话')
    try:
        peer = _active_employee(other_login)
    except Exception as exc:                # noqa: BLE001 - 业务库不可用不能变 500
        logger.warning('employee_lookup_failed: %s', exc)
        raise _err('EMPLOYEE_DB_UNAVAILABLE', 503, '业务库暂时不可用，稍后再试') from exc
    if peer is None:
        raise _err('BAD_MEMBER', 400, '找不到员工 %s' % other_login)

    # 两人一组加事务锁：并发同时点同一个人，也不会建出两条私聊
    pair = 'direct:%s:%s' % tuple(sorted([me_login, other_login]))
    db.execute(text('SELECT pg_advisory_xact_lock(hashtext(:k))'), {'k': pair})

    conv = db.execute(
        select(Conversation).join(Member, Member.conversation_id == Conversation.id)
        .where(Conversation.kind == 'direct', Conversation.deleted_flag == 0,
               Member.login.in_([me_login, other_login]), Member.deleted_flag == 0)
        .group_by(Conversation.id)
        .having(func.count(func.distinct(Member.login)) == 2)
        .order_by(Conversation.id)).scalars().first()
    if conv is None:
        conv = Conversation(kind='direct', name='', creator_login=me_login)
        db.add(conv)
        db.flush()
        my_name = getattr(actor, 'display_name', None) or actor.name or me_login
        db.add(Member(conversation_id=conv.id, login=me_login,
                      name=my_name, role='owner'))
        db.add(Member(conversation_id=conv.id, login=other_login,
                      name=peer.get('name') or other_login, role='member'))
    db.commit()
    me = db.get(Member, {'conversation_id': conv.id, 'login': me_login})
    return _conv_out(db, conv, me)


@router.get('/conversations/{conv_id}', summary='会话详情（含成员）')
def conversation_detail(conv_id: int, actor: CurrentActor = Depends(get_current_actor),
                        db: Session = Depends(get_db_chat)):
    conv, me = _member(db, conv_id, actor.username, with_conv=True)
    return {**_conv_out(db, conv, me), 'members_detail': _members(db, conv.id)}


@router.delete('/conversations/{conv_id}', summary='删除私聊会话（秘书不可删）')
def delete_conversation(conv_id: int, actor: CurrentActor = Depends(get_current_actor),
                        db: Session = Depends(get_db_chat)):
    from app.chat import secretary as secretary_mod

    conv, me = _member(db, conv_id, actor.username, with_conv=True)
    if secretary_mod.is_secretary_dm(db, conv):
        raise _err('CANNOT_DELETE_SECRETARY', 400, '「我的秘书」不能删除')
    if conv.kind not in ('dm', 'direct'):
        raise _err('DELETE_ONLY_DM', 400, '只能删除私聊会话')
    conv.deleted_flag = 1
    db.commit()
    return {'ok': True}


@router.get('/conversations/{conv_id}/members', summary='成员列表')
def list_members(conv_id: int, actor: CurrentActor = Depends(get_current_actor),
                 db: Session = Depends(get_db_chat)):
    _member(db, conv_id, actor.username)
    return {'items': _members(db, int(conv_id))}


@router.post('/conversations/{conv_id}/members', summary='拉人入群（仅群主）')
def add_members(conv_id: int, body: MembersIn,
                actor: CurrentActor = Depends(get_current_actor),
                db: Session = Depends(get_db_chat)):
    me = _member(db, conv_id, actor.username)
    if me.role != 'owner':
        raise _err('NOT_OWNER', 403, '只有群主能拉人')
    for login in dict.fromkeys(body.logins):
        if login == me.login:
            continue
        p = _person(login)
        if not p.get('employee_id'):
            raise _err('BAD_MEMBER', 400, '找不到员工 %s' % login)
        row = db.get(Member, {'conversation_id': me.conversation_id, 'login': login})
        if row is None:
            db.add(Member(conversation_id=me.conversation_id, login=login,
                          name=p.get('name') or '', role='member'))
        else:
            row.deleted_flag = 0
            row.name = p.get('name') or row.name
    db.commit()
    return {'items': _members(db, me.conversation_id)}


@router.delete('/conversations/{conv_id}/members/{login}', summary='退群 / 踢人')
def remove_member(conv_id: int, login: str, actor: CurrentActor = Depends(get_current_actor),
                  db: Session = Depends(get_db_chat)):
    me = _member(db, conv_id, actor.username)
    from app.chat import secretary as secretary_mod

    if secretary_mod.is_secretary_dm(db, db.get(Conversation, me.conversation_id)):
        raise _err('CANNOT_DELETE_SECRETARY', 400, '「我的秘书」不能删除')
    if login == secretary_mod.SECRETARY_LOGIN:
        raise _err('CANNOT_REMOVE_SECRETARY', 400, '秘书是群成员，不能被移出群聊')
    target = db.get(Member, {'conversation_id': me.conversation_id, 'login': login})
    if target is None or target.deleted_flag:
        raise _err('NOT_MEMBER', 403, '这个人不在群里')
    if login != me.login and me.role != 'owner':
        raise _err('NOT_OWNER', 403, '只有群主能移除别人')
    if login == me.login and me.role == 'owner':
        raise _err('OWNER_CANNOT_LEAVE', 400, '群主不能直接退群（转让/解散本批不做）')
    target.deleted_flag = 1
    db.commit()
    return {'ok': True}


# ── 消息与已读（T2）──────────────────────────────────────────────

class MsgIn(BaseModel):
    kind: str = 'text'
    body: dict | str = {}
    card_json: dict | None = None
    reply_to_id: int | None = None


class ReadIn(BaseModel):
    seq: int = 0


def _msg_out(m: Message, db: Session | None = None) -> dict:
    name = ''
    if m.sender_kind == 'bot':
        name = '秘书'
    elif m.sender_kind == 'human' and db is not None:
        row = db.get(Member, {'conversation_id': m.conversation_id, 'login': m.sender_login})
        name = row.name if row is not None else ''
    recalled = bool(getattr(m, 'recall_flag', 0))
    return {'id': m.id, 'conversation_id': m.conversation_id, 'seq': m.seq,
            'sender_login': m.sender_login, 'sender_name': name,
            'sender_kind': m.sender_kind,
            'kind': m.kind, 'body': {} if recalled else m.body,
            'recalled': recalled,
            'reply_to_id': m.reply_to_id,
            'card_json': m.card_json,
            'created_at': m.created_at.isoformat() if m.created_at else None}


def _member_logins(db: Session, conv_id: int) -> list[str]:
    return list(db.execute(select(Member.login).where(
        Member.conversation_id == conv_id, Member.deleted_flag == 0)).scalars())


def _append(db: Session, conv: Conversation, *, login: str, kind: str = 'text',
            body=None, sender_kind: str = 'human',
            card_json: dict | None = None, reply_to_id: int | None = None) -> dict:
    conv.last_seq = int(conv.last_seq) + 1
    msg = Message(conversation_id=conv.id, seq=conv.last_seq, sender_login=login,
                  sender_kind=sender_kind, kind=kind, body=body,
                  reply_to_id=reply_to_id, card_json=card_json)
    db.add(msg)
    db.flush()
    return _msg_out(msg, db)


def _locked_conv(db: Session, conv_id: int) -> Conversation | None:
    return db.execute(select(Conversation).where(Conversation.id == int(conv_id))
                      .with_for_update()).scalar_one_or_none()


_RECEIPT = re.compile(r'^(好了|好了[。！!]?|完成了?|做完了?|搞定了?|办好了?|已办)$')


def _is_receipt(text: str) -> bool:
    return bool(_RECEIPT.match((text or '').strip()))


def _body_text(body) -> str:
    if isinstance(body, str):
        return body
    if isinstance(body, dict):
        return str(body.get('text') or '')
    return ''


def _check_body(kind: str, body, card_json: dict | None):
    if kind not in ('text', 'file', 'image', 'card', 'system'):
        raise _err('BAD_KIND', 400, 'kind 只能是 text/file/image/card/system')
    if kind == 'text' and not _body_text(body).strip():
        raise _err('BAD_BODY', 400, '文字消息没有内容')
    if kind in ('file', 'image'):
        if not isinstance(body, dict) or not str(body.get('url') or '').strip():
            raise _err('BAD_FILE', 400, '文件消息缺 url')
        return {'url': str(body.get('url')).strip(),
                'file_name': str(body.get('file_name') or body.get('name') or '').strip(),
                'file_size': int(body.get('file_size') or body.get('size') or 0),
                'mime': str(body.get('mime') or body.get('file_type') or '').strip(),
                'file_id': str(body.get('file_id') or '').strip()}
    if kind == 'card' and not card_json:
        raise _err('BAD_BODY', 400, '任务卡缺 card_json')
    return body


@router.post('/conversations/{conv_id}/messages', status_code=201, summary='发消息')
async def post_message(conv_id: int, body: MsgIn,
                       actor: CurrentActor = Depends(get_current_actor),
                       db: Session = Depends(get_db_chat)):
    me = _member(db, conv_id, actor.username)
    raw = body.body if isinstance(body.body, str) else dict(body.body or {})
    raw = _check_body(body.kind, raw, body.card_json)
    conv = db.execute(select(Conversation).where(Conversation.id == me.conversation_id)
                      .with_for_update()).scalar_one()
    out = _append(db, conv, login=me.login, kind=body.kind, body=raw,
                  card_json=body.card_json, reply_to_id=body.reply_to_id)
    logins = _member_logins(db, conv.id)
    db.commit()

    from app.chat import intake, ws

    text = _body_text(raw)
    # T8：负责人回一句带时间的短话 = 改期；认领了就不再走草稿识别
    resched = None
    if body.kind == 'text' and text.strip():
        try:
            resched = intake.handle_reschedule(
                conv.id, me={'login': me.login, 'name': me.name}, text=text)
        except Exception as exc:                    # noqa: BLE001 - 改期失败不影响消息
            logger.warning('reschedule_error: %s', exc)
            db.rollback()
    draft = None
    try:
        draft = None if resched is not None else intake.maybe_draft(
            body.kind, text, message_id=out['id'],
            conversation_id=conv.id, login=me.login, name=me.name,
            is_group=(conv.kind == 'group'))
        if draft is not None:
            # W68：建议异步回填，POST 不等模型
            from app.chat import draft_advice

            draft_advice.schedule(draft, text, logins)
    except Exception as exc:                        # noqa: BLE001 - 识别失败不影响消息
        logger.warning('intake_error: %s', exc)

    sys_out = None
    if body.kind == 'text' and _is_receipt(text):
        try:
            from app.chat import task_store as store

            hit = store.latest_task_for(conv.id, me.login)
            if hit is not None:
                task = store.close_by_receipt({'login': me.login}, hit['id'],
                                              text=text, source_message_id=out['id'])
                sys_out = _append(db, conv, login='secretary', kind='system',
                                  sender_kind='bot',
                                  body='「%s」已回执并关闭' % task['title'])
                db.commit()
        except Exception as exc:                    # noqa: BLE001 - 回执失败不影响消息
            logger.warning('receipt_error: %s', exc)
            db.rollback()

    await ws.push_message(logins, out)
    if sys_out is not None:
        await ws.push_message(logins, sys_out)
    resched_msg = (resched or {}).get('message')
    if resched_msg is not None:
        # 任务来源群可能不是当前会话（私聊里改期），推给来源群的成员
        await ws.push_message(_member_logins(db, resched_msg['conversation_id']),
                              resched_msg)
    # RUN-01：群内显式 @秘书 触发一次回复（不改既有任务识别边界；任务识别仍照旧先跑）
    if conv.kind == 'group' and body.kind == 'text':
        try:
            import asyncio

            from app.office import runtime as office_runtime

            cleaned = office_runtime.strip_trigger(text)
            if cleaned:
                reply = await asyncio.to_thread(
                    office_runtime.group_reply, conv.id, out['id'], actor, cleaned)
                if reply:
                    await ws.push_message(_member_logins(db, conv.id), reply)
        except Exception as exc:                    # noqa: BLE001 - 秘书群回复失败不影响发消息
            logger.warning('office_group_secretary_failed: %s', exc)
    return out


@router.get('/conversations/{conv_id}/messages',
            summary='拉消息（before_seq / after_seq / around_message_id）')
def list_messages(conv_id: int, before_seq: int | None = None, after_seq: int | None = None,
                  around_message_id: int | None = None, limit: int = 30,
                  actor: CurrentActor = Depends(get_current_actor),
                  db: Session = Depends(get_db_chat)):
    me = _member(db, conv_id, actor.username)
    limit = max(1, min(int(limit), 100))
    base = select(Message).where(Message.conversation_id == me.conversation_id,
                                 Message.deleted_flag == 0)
    if around_message_id is not None:
        hit = db.execute(base.where(Message.id == int(around_message_id))).scalars().first()
        if hit is None:
            elsewhere = db.execute(select(Message.id).where(
                Message.id == int(around_message_id), Message.deleted_flag == 0).limit(1)).first()
            if elsewhere is not None:
                raise _err('NOT_MEMBER', 403, '这条消息不在当前会话')
            raise _err('MSG_NOT_FOUND', 404, '消息不存在或已删除')
        before = db.execute(base.where(Message.seq < hit.seq).order_by(Message.seq.desc())
                            .limit(limit)).scalars().all()
        after = db.execute(base.where(Message.seq > hit.seq).order_by(Message.seq)
                           .limit(limit)).scalars().all()
        items = list(reversed(before)) + [hit] + list(after)
        return {'items': [_msg_out(m, db) for m in items],
                'hit_message_id': int(around_message_id), 'hit_seq': hit.seq}
    if after_seq is not None:
        rows = db.execute(base.where(Message.seq > int(after_seq)).order_by(Message.seq)
                          .limit(limit + 1)).scalars().all()
        has_more = len(rows) > limit
        rows = rows[:limit]
    else:
        before = int(before_seq) if before_seq is not None else 10 ** 18
        rows = db.execute(base.where(Message.seq < before).order_by(Message.seq.desc())
                          .limit(limit + 1)).scalars().all()
        has_more = len(rows) > limit
        rows = list(reversed(rows[:limit]))
    return {'items': [_msg_out(m, db) for m in rows], 'has_more': has_more}


@router.get('/search', summary='搜消息（只搜我是成员的会话）')
def search_messages(q: str = '', conversation_id: int | None = None,
                    sender: str | None = None,
                    dt_from: str | None = Query(None, alias='from'),
                    dt_to: str | None = Query(None, alias='to'),
                    limit: int = 20, offset: int = 0,
                    actor: CurrentActor = Depends(get_current_actor),
                    db: Session = Depends(get_db_chat)):
    from app.chat import search as search_mod

    if not (q or '').strip():
        raise _err('BAD_QUERY', 400, '搜索关键词不能为空')
    try:
        start = search_mod._parse_bound(dt_from)
        end = search_mod._parse_bound(dt_to, end=True)
    except ValueError as exc:
        raise _err('BAD_TIME', 400,
                   '时间格式应为 2026-12-14 或 2026-12-14T09:00:00') from exc
    try:
        return search_mod.search(
            db, actor.username, q, conversation_id=conversation_id, sender=sender,
            dt_from=start, dt_to=end,
            limit=max(1, min(int(limit), 50)), offset=max(0, int(offset)))
    except ValueError as exc:
        raise _err('BAD_QUERY', 400, '搜索关键词不能为空') from exc


@router.get('/search/files', summary='按文件名搜我所在会话的附件（只我所在会话）')
def search_files(q: str = '', conversation_id: int | None = None,
                 limit: int = 20, offset: int = 0,
                 actor: CurrentActor = Depends(get_current_actor),
                 db: Session = Depends(get_db_chat)):
    kw = (q or '').strip()
    if not kw:
        raise _err('BAD_QUERY', 400, '搜索关键词不能为空')
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    params = {'l': actor.username, 'kw': '%' + kw + '%', 'lim': limit + 1, 'off': offset}
    conv_sql = ''
    if conversation_id is not None:
        _member(db, conversation_id, actor.username)
        conv_sql = ' AND m.conversation_id = :c'
        params['c'] = int(conversation_id)
    where = (" FROM ad_chat.chat_message m "
             "JOIN ad_chat.chat_conversation c ON c.id = m.conversation_id AND c.deleted_flag = 0 "
             "JOIN ad_chat.chat_member me ON me.conversation_id = m.conversation_id "
             " AND me.login = :l AND me.deleted_flag = 0 "
             "WHERE m.deleted_flag = 0 AND m.recall_flag = 0 AND m.kind IN ('file', 'image') "
             "AND (coalesce(m.body->>'file_name', '') ILIKE :kw "
             " OR coalesce(m.card_json->>'file_name', '') ILIKE :kw)" + conv_sql)
    total = int(db.execute(text('SELECT count(*)' + where), params).scalar() or 0)
    rows = db.execute(text(
        "SELECT m.id, m.conversation_id, m.seq, m.sender_login, m.kind, m.body, m.card_json, "
        "m.created_at, c.kind AS conv_kind, c.name AS conv_name" + where +
        " ORDER BY m.created_at DESC, m.id DESC LIMIT :lim OFFSET :off"), params).mappings().all()
    has_more = len(rows) > limit
    items = []
    for r in rows[:limit]:
        body = r['body'] if isinstance(r['body'], dict) else {}
        card = r['card_json'] if isinstance(r['card_json'], dict) else {}
        fname = str(body.get('file_name') or body.get('name')
                    or card.get('file_name') or '')
        if kw.lower() not in fname.lower():
            continue
        items.append({
            'message_id': int(r['id']), 'conversation_id': int(r['conversation_id']),
            'seq': int(r['seq']), 'sender_login': r['sender_login'],
            'kind': r['kind'], 'file_name': fname,
            'url': body.get('url') or card.get('url') or '',
            'file_size': body.get('file_size') or body.get('size') or 0,
            'mime': body.get('mime') or body.get('content_type') or '',
            'conv_kind': r['conv_kind'], 'conv_name': r['conv_name'] or '',
            'created_at': r['created_at'].isoformat() if r['created_at'] else None,
        })
    return {'items': items, 'total': total, 'has_more': has_more}


@router.post('/files', status_code=201,
             summary='上传聊天附件（转随州文件服务，用服务端存的随州登录态）')
def upload_attachment(file: UploadFile = File(...),
                      token: str = Header(default='', alias='X-Suizhou-Token'),
                      actor: CurrentActor = Depends(get_current_actor)):
    from app.chat import files as chat_files

    max_bytes = settings.max_upload_mb * 1024 * 1024
    content = file.file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise _err('FILE_TOO_LARGE', 400, '文件超过大小上限（%d MB）' % settings.max_upload_mb)
    if not content:
        raise _err('EMPTY_FILE', 400, '文件是空的')
    try:
        return chat_files.upload(file.filename or 'unnamed', content,
                                 file.content_type or '', login=actor.username,
                                 token=token)
    except chat_files.ChatFileError as exc:
        raise _err(exc.code, exc.status, exc.message) from exc


@router.post('/messages/{message_id}/recall', summary='撤回自己发的消息（2 分钟内）')
async def recall_message(message_id: int, actor: CurrentActor = Depends(get_current_actor),
                         db: Session = Depends(get_db_chat)):
    from datetime import datetime as _dt
    from datetime import timezone as _tz

    m = db.get(Message, int(message_id))
    if m is None or m.deleted_flag:
        raise _err('MSG_NOT_FOUND', 404, '消息不存在或已删除')
    _member(db, m.conversation_id, actor.username)
    if m.sender_login != actor.username:
        raise _err('NOT_SENDER', 403, '只能撤回自己发的消息')
    if not m.recall_flag:
        created = m.created_at
        if created is not None and created.tzinfo is None:
            created = created.replace(tzinfo=_tz.utc)
        if created is not None and (_dt.now(_tz.utc) - created).total_seconds() > 120:
            raise _err('RECALL_TOO_LATE', 400, '超过 2 分钟，消息不能撤回')
        m.recall_flag = 1
        m.body = {}
        db.commit()
        from app.chat import ws

        await ws.push_event(_member_logins(db, m.conversation_id),
                            {'type': 'message_recall', 'conversation_id': m.conversation_id,
                             'message_id': m.id, 'seq': m.seq})
    return {'ok': True, 'message_id': m.id, 'conversation_id': m.conversation_id,
            'recalled': True}


@router.post('/conversations/{conv_id}/read', summary='已读游标')
async def mark_read(conv_id: int, body: ReadIn,
                    actor: CurrentActor = Depends(get_current_actor),
                    db: Session = Depends(get_db_chat)):
    me = _member(db, conv_id, actor.username)
    conv = db.get(Conversation, me.conversation_id)
    try:
        seq = int(body.seq)
    except (TypeError, ValueError):
        raise _err('BAD_SEQ', 400, 'seq 必须是整数')
    if seq < 0:
        raise _err('BAD_SEQ', 400, 'seq 不能为负')
    seq = min(seq, int(conv.last_seq))
    if seq > me.last_read_seq:
        me.last_read_seq = seq
    db.commit()
    out = {'conversation_id': conv.id, 'login': me.login,
           'last_read_seq': me.last_read_seq,
           'unread': max(int(conv.last_seq) - int(me.last_read_seq), 0)}

    from app.chat import ws

    await ws.push_read(_member_logins(db, conv.id), out)
    return out


# ── 确认条（T6）──────────────────────────────────────────────────

class PatchIn(BaseModel):
    patch: dict = {}


def _todo_me(actor: CurrentActor) -> dict:
    from app.services import identity as scope

    return scope.of(actor)


def _due_text(value) -> str:
    """due_at → 「明天 18:00 / 12月18日 18:00」；没有期限给「尽快」。"""
    from datetime import datetime, timedelta

    if not value:
        return '尽快'
    try:
        d = datetime.fromisoformat(str(value))
    except ValueError:
        return str(value)
    local = d.astimezone()
    today = datetime.now().astimezone().date()
    if local.date() == today:
        head = '今天'
    elif local.date() == today + timedelta(days=1):
        head = '明天'
    else:
        head = '%d月%d日' % (local.month, local.day)
    return '%s %02d:%02d' % (head, local.hour, local.minute)


def _draft_out(d: Draft) -> dict:    return {'id': d.id, 'message_id': d.message_id, 'conversation_id': d.conversation_id,
            'payload': d.payload or {}, 'status': d.status, 'task_id': d.task_id,
            'created_by': d.created_by,
            'created_at': d.created_at.isoformat() if d.created_at else None}



@router.get('/tasks/drafts', summary='草稿列表')
def list_drafts(conversation_id: int, status: str | None = None,
                actor: CurrentActor = Depends(get_current_actor),
                db: Session = Depends(get_db_chat)):
    me = _member(db, conversation_id, actor.username)
    q = select(Draft).where(Draft.conversation_id == me.conversation_id)
    if status:
        q = q.where(Draft.status == status)
    rows = db.execute(q.order_by(Draft.id.desc())).scalars().all()
    return {'items': [_draft_out(d) for d in rows]}


@router.post('/tasks/{draft_id}/confirm', summary='确认草稿（幂等）')
async def confirm_draft(draft_id: int, body: PatchIn,
                        actor: CurrentActor = Depends(get_current_actor),
                        db: Session = Depends(get_db_chat)):
    from app.chat import task_store as store
    from app.chat.task_view import parse_due, to_task

    d = db.get(Draft, int(draft_id))
    if d is None:
        raise _err('DRAFT_NOT_FOUND', 404, '草稿不存在')
    me = _member(db, d.conversation_id, actor.username)
    me_todo = _todo_me(actor)
    payload = {**(d.payload or {}), **(body.patch or {})}
    owner = payload.get('owner')
    owner_login = owner.get('id') if isinstance(owner, dict) else (owner or me.login)
    owner_name = (owner.get('name') if isinstance(owner, dict) else '') or ''
    if not owner_name:
        om = db.get(Member, {'conversation_id': d.conversation_id, 'login': owner_login})
        owner_name = (om.name if om else '') or ''
    creator_login = d.created_by or me.login
    # W91：发起人确认＝派单，负责人确认＝接单；其他人 403
    if me.login not in (creator_login, owner_login):
        raise _err('NOT_PARTICIPANT', 403, '只有发起人或这条任务的负责人能确认')
    owner_accept = me.login == owner_login and me.login != creator_login
    if d.status == 'confirmed':
        task = None
        if d.task_id:
            try:
                task = to_task(store.task_detail(me_todo['login'], d.task_id,
                                                 is_admin=me_todo.get('is_admin', False)))
            except store.TodoError:
                task = None
        return {'draft': _draft_out(d), 'task': task or {'id': d.task_id}}
    if d.status == 'dismissed':
        raise _err('DRAFT_CLOSED', 409, '这条草稿已忽略')

    creator = db.get(Member, {'conversation_id': d.conversation_id, 'login': creator_login})
    try:
        due_at = parse_due(payload.get('due'))
    except (ValueError, TypeError):
        raise _err('BAD_DUE', 400, 'due 必须是 RFC3339 或 null')
    try:
        task = store.create_task(
            {'login': creator_login, 'name': (creator.name if creator else '') or ''},
            title=payload.get('title') or '未命名任务',
            requirement=payload.get('basis') or '',
            owner_login=owner_login,
            owner_name=owner_name,
            conversation_id=d.conversation_id, message_id=d.message_id,
            done_way=payload.get('done_way') or '', standard=payload.get('standard') or '',
            basis=payload.get('basis') or '',
            level=payload.get('priority') or 'mid',
            advice_json=payload.get('advice'),
            due_at=due_at, dedupe_key='draft:%d' % d.id)
    except store.TodoError as exc:
        raise _err(exc.code, exc.status, exc.message) from exc
    # B08 任务督办桥接：秘书对话里生成的草稿确认后，任务回指来源 run
    src_run = str(payload.get('_source_run_id') or '').strip()
    if src_run:
        try:
            db.execute(
                text('UPDATE ad_chat.chat_task SET source_run_id = CAST(:r AS uuid) '
                     'WHERE id = :i'), {'r': src_run, 'i': int(task['id'])})
        except Exception as exc:                    # noqa: BLE001 - 留痕失败不挡确认
            logger.warning('task_source_run_failed task=%s: %s', task['id'], exc)
    if owner_accept:
        try:
            task = store.accept_by_owner({'login': me.login, 'name': me.name}, task['id'])
        except store.TodoError as exc:
            logger.warning('accept_failed: %s', exc.message)
    d.status = 'confirmed'
    d.task_id = task['id']
    db.commit()
    # QA-FIX-05：确认前用 patch 改了草稿关键字段 → draft_edited 隐式信号（不存原文）
    try:
        changed = [k for k in ('title', 'due', 'owner', 'standard', 'advice', 'basis',
                               'done_way', 'priority')
                   if (d.payload or {}).get(k) != payload.get(k)]
        if changed:
            from app.office import feedback_events as FE

            FE.record_draft_edited(
                actor, conversation_id=d.conversation_id, message_id=d.message_id,
                target_type='draft', target_id=str(d.id),
                payload={'draft_id': d.id, 'task_id': task['id'],
                         'field_names': changed, 'field_count': len(changed)},
                context={'route': 'task.draft'}, channel='im', dedupe_minutes=10)
    except Exception as exc:                        # noqa: BLE001 - 埋点失败不挡确认
        logger.warning('draft_edited_feedback_failed draft=%s: %s', d.id, exc)
    # 3.6「查了什么」：建任务时记一条 trace 事件（建议还没好就写 pending 占位，
    # 后台回填完成后再更新同一条，不重复插）
    try:
        store.set_advice_trace(task['id'],
                               store.advice_trace_payload(payload.get('advice')))
    except Exception as exc:                        # noqa: BLE001 - 留痕失败不挡确认
        logger.warning('advice_trace_failed task=%s: %s', task['id'], exc)
    logins = _member_logins(db, d.conversation_id)

    # W78：任务确认 → 原群说一句（同任务同状态只一次）；负责人接单单独一句
    try:
        from app.chat import notify

        if owner_accept:
            notify.system_once(task['id'], 'accepted',
                               '%s 已接单：「%s」' % (me.name or me.login,
                                                   task.get('title') or ''),
                               notice_type='assign', recipient=creator_login,
                               title=task.get('title') or '')
        else:
            notify.system_once(task['id'], 'confirmed',
                               '任务已确认：「%s」' % (task.get('title') or ''),
                               notice_type='assign', recipient=owner_login,
                               title=task.get('title') or '')
    except Exception as exc:                        # noqa: BLE001 - 状态消息不挡确认
        logger.warning('status_message_failed: %s', exc)

    # W91：负责人私聊收到一条（任务名 + 截止；同任务同一天只一条）
    dm_msg = None
    try:
        from datetime import date

        from app.chat import remind

        due_txt = _due_text(task.get('due_at'))
        dm_msg = remind.dm_once(
            {'id': task['id']},
            '新任务：「%s」，%s 截止。' % (task.get('title') or '', due_txt),
            'confirmdm:%s:%s:%s' % (task['id'], owner_login, date.today().isoformat()))
    except Exception as exc:                        # noqa: BLE001 - 私聊失败不挡确认
        logger.warning('confirm_dm_failed: %s', exc)

    from app.chat import ws

    await ws.push_event(logins, {'type': 'task_card', 'conversation_id': d.conversation_id,
                                 'draft_id': d.id, 'task_id': task['id']})
    if dm_msg is not None:
        await ws.push_message(_member_logins(db, dm_msg['conversation_id']), dm_msg)
    return {'draft': _draft_out(d), 'task': to_task(task)}


@router.post('/tasks/{draft_id}/dismiss', summary='忽略草稿')
def dismiss_draft(draft_id: int, actor: CurrentActor = Depends(get_current_actor),
                  db: Session = Depends(get_db_chat)):
    d = db.get(Draft, int(draft_id))
    if d is None:
        raise _err('DRAFT_NOT_FOUND', 404, '草稿不存在')
    me = _member(db, d.conversation_id, actor.username)
    if d.status == 'confirmed':
        raise _err('DRAFT_CLOSED', 409, '这条草稿已确认，不能忽略')
    if d.status == 'pending':
        d.status = 'dismissed'
        db.commit()
        try:
            from app.office import feedback_events as FE

            FE.record_abandon(
                actor, conversation_id=d.conversation_id, message_id=d.message_id,
                target_type='draft', target_id=str(d.id),
                payload={'draft_id': d.id, 'source_kind': 'task_draft',
                         'reason': 'dismiss'},
                context={'route': 'task.draft'}, channel='im', dedupe_minutes=10)
        except Exception as exc:                    # noqa: BLE001 - 埋点失败不挡忽略
            logger.warning('draft_abandon_feedback_failed draft=%s: %s', d.id, exc)
    return {'draft': _draft_out(d)}

# ── 聊天里的待办与回执（T7）────────────────────────────────────────

class ReceiptIn(BaseModel):
    text: str = ''
    files: list = []


class UrgeIn(BaseModel):
    text: str = ''


class CancelIn(BaseModel):
    reason: str = ''


def _todo_error(fn, *a, **kw):
    from app.chat import task_store as store

    try:
        return fn(*a, **kw)
    except store.TodoError as exc:
        raise _err(exc.code, exc.status, exc.message) from exc


@router.get('/todo/my', summary='我的待办（按截止排，逾期在前）')
def my_todo(actor: CurrentActor = Depends(get_current_actor)):
    from datetime import datetime

    from app.chat import task_store as store
    from app.chat.task_view import CST, rfc3339, to_task

    now = rfc3339(datetime.now(CST))
    items = []
    for t in store.my_open(_todo_me(actor)['login']):
        overdue = bool(t.get('due_at') and str(t['due_at']) < now)
        items.append(to_task(t, extra={'overdue': overdue}))
    return {'items': items}


@router.get('/todo/sent', summary='我发出的（只读）')
def sent_todo(actor: CurrentActor = Depends(get_current_actor)):
    from datetime import datetime

    from app.chat import task_store as store
    from app.chat.task_view import CST, rfc3339, to_task

    now = rfc3339(datetime.now(CST))
    items = []
    for t in store.sent(_todo_me(actor)['login']):
        overdue = bool(t.get('due_at') and str(t['due_at']) < now)
        items.append(to_task(t, extra={
            'overdue': overdue, 'readonly': True,
            'voucher_count': t.get('voucher_count') or 0,
            'receipt_files': t.get('receipt_files') or [],
            'receipt_text': t.get('receipt_text') or '',
            'closed_at': t.get('closed_at'),
        }))
    return {'items': items}


@router.get('/tasks/{task_id}', summary='任务详情（含回执凭证，仅发起人/负责人）')
def task_detail(task_id: int, actor: CurrentActor = Depends(get_current_actor)):
    from app.chat import task_store as store
    from app.chat.task_view import to_task

    me = _todo_me(actor)
    t = _todo_error(store.task_detail, me['login'], task_id,
                    is_admin=me.get('is_admin', False))
    owner = (t.get('assignees') or [{}])[0].get('login_name') or ''
    # P2：执行建议只对负责人/管理员随详情返回；发起人要走 /advice 单独取
    advice_visible = bool(me.get('is_admin') or me['login'] == owner)
    out = to_task(t, extra={
        'voucher_count': t.get('voucher_count') or 0,
        'receipt_files': t.get('receipt_files') or [],
        'receipt_text': t.get('receipt_text') or '',
        'receipt_at': t.get('receipt_at'),
        'closed_at': t.get('closed_at'),
        'close_reason': t.get('close_reason'),
        'creator': {'id': t.get('creator_login'), 'name': t.get('creator_name')},
        'events': list(reversed(t.get('events') or [])),   # 详情按时间升序
        'advice_visible': advice_visible,
    })
    if not advice_visible:
        out['advice'] = None
    return out


@router.get('/tasks/{task_id}/advice', summary='任务执行建议（发起人/负责人/管理员可看）')
def task_advice(task_id: int, actor: CurrentActor = Depends(get_current_actor)):
    from app.chat import task_store as store

    me = _todo_me(actor)
    t = _todo_error(store.task_detail, me['login'], task_id,
                    is_admin=me.get('is_admin', False))
    advice = t.get('advice_json') or {}
    return {'task_id': t.get('id'), 'advice': advice, 'ready': bool(advice),
            'advice_visible': True}


@router.post('/messages/{message_id}/to_task', summary='把一条消息转成任务草稿（人工触发）')
async def message_to_task(message_id: int, actor: CurrentActor = Depends(get_current_actor),
                          db: Session = Depends(get_db_chat)):
    from app.chat import intake

    m = db.get(Message, int(message_id))
    if m is None or m.deleted_flag:
        raise _err('MSG_NOT_FOUND', 404, '消息不存在或已删除')
    me = _member(db, m.conversation_id, actor.username)          # 非成员 403
    if m.recall_flag:
        raise _err('MSG_RECALLED', 409, '这条消息已撤回，不能转任务')

    exist = db.execute(select(Draft).where(Draft.message_id == m.id)).scalars().first()
    if exist is not None:                                       # 幂等：返回已有草稿
        return {'draft': _draft_out(exist), 'created': False}

    text = _body_text(m.body)
    if m.kind != 'text' or not text.strip():
        raise _err('NOT_A_TASK', 422, '只有文字消息能转任务')
    conv = db.get(Conversation, m.conversation_id)
    res = intake.manual_draft(text, message_id=m.id, conversation_id=m.conversation_id,
                              login=me.login, name=me.name,
                              is_group=bool(conv is not None and conv.kind == 'group'))
    if not res['ok']:
        raise _err('NOT_A_TASK', 422, res['message'])
    # 与自动识别链路同一处调度：后台生成建议回填 + WS 推 draft_update
    from app.chat import draft_advice

    draft_advice.schedule(res['draft'], text, _member_logins(db, m.conversation_id))
    return {'draft': res['draft'], 'created': True}


@router.post('/tasks/{task_id}/receipt', summary='交回执（负责人）')
async def task_receipt(task_id: int, body: ReceiptIn,
                       actor: CurrentActor = Depends(get_current_actor),
                       db: Session = Depends(get_db_chat)):
    from app.chat import task_store as store
    from app.chat.task_view import to_task

    deliveries = []
    task = _todo_error(store.close_by_receipt, _todo_me(actor), task_id,
                       text=body.text, files=body.files, deliveries_out=deliveries)
    msg = None
    conv_id = task.get('conversation_id')
    if conv_id:
        conv = _locked_conv(db, int(conv_id))
        if conv is not None:
            msg = _append(db, conv, login='secretary', kind='system', sender_kind='bot',
                          body='「%s」已回执并关闭' % task['title'],
                          reply_to_id=task.get('message_id'))
            logins = _member_logins(db, conv.id)
            db.commit()

            from app.chat import ws

            await ws.push_message(logins, msg)
            await ws.push_event(logins, {'type': 'receipt', 'conversation_id': conv.id,
                                         'task_id': task['id']})
    if deliveries:
        from app.office import notifications

        await notifications.push_deliveries(deliveries)
    return {'task': to_task(task), 'message': msg}


@router.post('/tasks/{task_id}/cancel', summary='发起人撤回任务（未关闭）')
async def cancel_task(task_id: int, body: CancelIn | None = None,
                      actor: CurrentActor = Depends(get_current_actor),
                      db: Session = Depends(get_db_chat)):
    from app.chat import task_store as store
    from app.chat.task_view import to_task

    deliveries = []
    res = _todo_error(store.cancel_by_creator, _todo_me(actor), task_id,
                      reason=(body.reason if body else ''), deliveries_out=deliveries)
    task = res['task']
    try:
        from app.office import feedback_events as FE

        FE.record_cancel(
            actor, conversation_id=task.get('conversation_id'),
            target_type='task', target_id=str(task['id']),
            payload={'task_id': task['id'], 'source_kind': 'task', 'reason': 'withdraw'},
            context={'route': 'task.dispatch'}, channel='im', dedupe_minutes=10)
    except Exception as exc:                        # noqa: BLE001 - 埋点失败不挡撤回
        logger.warning('task_cancel_feedback_failed task=%s: %s', task.get('id'), exc)
    logins = []
    conv_id = task.get('conversation_id')
    if conv_id:
        try:
            from app.chat import notify

            if res['was'] == 'doing':
                text_body = '「%s」已撤回（负责人已接单，这条不用做了）' % (task.get('title') or '')
            else:
                text_body = '任务已撤回：「%s」' % (task.get('title') or '')
            notify.system_once(task['id'], 'cancelled', text_body, notice_type='assign',
                               recipient=task.get('creator_login') or '',
                               title=task.get('title') or '')
        except Exception as exc:                    # noqa: BLE001 - 回话失败不挡撤回
            logger.warning('cancel_message_failed: %s', exc)
        logins = _member_logins(db, int(conv_id))

    from app.chat import ws

    if logins:
        await ws.push_event(logins, {'type': 'task_update', 'conversation_id': int(conv_id),
                                     'task_id': task['id'], 'status': 'cancelled'})
    if deliveries:
        from app.office import notifications

        await notifications.push_deliveries(deliveries)
    return {'task': to_task(task), 'was': res['was']}


@router.post('/tasks/{task_id}/urge', summary='催办（发起人）')
async def task_urge(task_id: int, body: UrgeIn,
                    actor: CurrentActor = Depends(get_current_actor),
                    db: Session = Depends(get_db_chat)):
    from app.chat import task_store as store

    deliveries = []
    res = _todo_error(store.urge, _todo_me(actor), task_id, text=body.text,
                      deliveries_out=deliveries)
    task = res['task']
    msg = None
    conv_id = task.get('conversation_id')
    if conv_id:
        conv = _locked_conv(db, int(conv_id))
        if conv is not None:
            msg = _append(db, conv, login='secretary', kind='system', sender_kind='bot',
                          body='催办：「%s」请尽快回执' % task['title'])
            logins = _member_logins(db, conv.id)
            db.commit()

            from app.chat import ws

            await ws.push_message(logins, msg)
            await ws.push_event(logins, {'type': 'task_update', 'conversation_id': conv.id,
                                         'task_id': task['id']})
    if deliveries:
        from app.office import notifications

        await notifications.push_deliveries(deliveries)
    return {'notice_id': res['notice_id'], 'message': msg}


# ── 员工检索（T9：聊天工作台「加成员」）──────────────────────────────

_EMPLOYEE_FROM = ('SELECT employee_id, login_name, actual_name, department_id '
                  'FROM t_employee')


def _employee_filter(q: str) -> tuple[str, dict]:
    from app.chat.secretary import SECRETARY_LOGIN

    where, params = (' WHERE deleted_flag = 0 AND disabled_flag = 0 '
                     'AND login_name <> :sec'), {'sec': SECRETARY_LOGIN}
    keyword = (q or '').strip()
    if keyword:
        where += ' AND (login_name LIKE :kw OR actual_name LIKE :kw)'
        params['kw'] = '%' + keyword + '%'
    return where, params


def _search_employees(q: str, limit: int, offset: int = 0) -> dict:
    """按姓名/登录名分页查业务库在职员工，返回 {items, total}。

    total 是同一过滤条件下的总人数，不受 limit/offset 影响。连不上就让异常往上抛，接口层转 503。
    """
    from app.core.database import MySQLBusinessSession

    where, params = _employee_filter(q)
    s = MySQLBusinessSession()
    try:
        total = int(s.execute(text('SELECT COUNT(*) FROM t_employee' + where),
                              params).scalar_one())
        rows = s.execute(
            text(_EMPLOYEE_FROM + where + ' ORDER BY employee_id LIMIT :limit OFFSET :offset'),
            {**params, 'limit': int(limit), 'offset': int(offset)}).mappings().all()
    finally:
        s.close()

    def _dept_name(dept_id: int) -> str:
        try:
            from app.services import identity as scope

            return scope.dept_name(int(dept_id or 0)) or ''
        except Exception:                       # noqa: BLE001 - 部门名只是展示，取不到给空串
            return ''

    return {'items': [{'login': r['login_name'], 'name': r['actual_name'] or '',
                       'dept_id': int(r['department_id'] or 0),
                       'dept_name': _dept_name(int(r['department_id'] or 0)),
                       'employee_id': int(r['employee_id'])} for r in rows],
            'total': total}


@router.get('/employees', summary='检索在职员工（聊天加成员用）')
def search_employees(q: str = '', offset: int = 0, limit: int = 20,
                     actor: CurrentActor = Depends(get_current_actor)):
    limit = max(1, min(int(limit), 50))
    offset = max(0, int(offset))
    try:
        data = _search_employees(q, limit, offset)
    except Exception as exc:                    # noqa: BLE001 - 业务库不可用不能丢 500 堆栈
        logger.warning('employee_search_failed: %s', exc)
        raise _err('EMPLOYEE_DB_UNAVAILABLE', 503, '业务库暂时不可用，稍后再试') from exc
    # 秘书不是同事：SQL 已排除，这里再兜一层（测试会 patch _search_employees）
    from app.chat.secretary import SECRETARY_LOGIN

    items = [x for x in data.get('items') or [] if x.get('login') != SECRETARY_LOGIN]
    removed = len(data.get('items') or []) - len(items)
    if removed:
        return {'items': items, 'total': max(0, int(data.get('total') or 0) - removed)}
    return data


# ── W150：周期任务规则（周报/月报这类固定周期自动生成待办）────────────────

class RuleIn(BaseModel):
    title: str = ''
    owner_login: str = ''
    cycle: str = 'weekly'
    day: int = 1
    time: str = '09:00'
    done_way: str = ''
    standard: str = ''
    enabled: bool = True


class RulePatch(BaseModel):
    title: str | None = None
    owner_login: str | None = None
    cycle: str | None = None
    day: int | None = None
    time: str | None = None
    done_way: str | None = None
    standard: str | None = None
    enabled: bool | None = None


def _check_rule_owner(login: str) -> None:
    p = _person((login or '').strip())
    if not p.get('employee_id'):
        raise _err('BAD_MEMBER', 400, '找不到员工 %s' % (login or ''))


@router.get('/task-rules', summary='周期任务规则列表（本人；管理员 all=1 看全部）')
def list_task_rules(all_rules: int = Query(0, alias='all'),
                    actor: CurrentActor = Depends(get_current_actor),
                    db: Session = Depends(get_db_chat)):
    from app.chat import periodic

    try:
        return {'items': periodic.list_rules(actor, bool(int(all_rules or 0)))}
    except periodic.RuleError as exc:
        raise _err(exc.code, exc.status, exc.message) from exc


@router.post('/task-rules', status_code=201, summary='新建周期任务规则（本人）')
def create_task_rule(body: RuleIn, actor: CurrentActor = Depends(get_current_actor),
                     db: Session = Depends(get_db_chat)):
    from app.chat import periodic

    _check_rule_owner(body.owner_login)
    try:
        return periodic.create_rule(actor, body.model_dump())
    except periodic.RuleError as exc:
        raise _err(exc.code, exc.status, exc.message) from exc


@router.patch('/task-rules/{rule_id}', summary='改周期任务规则（发起人/负责人/管理员）')
def patch_task_rule(rule_id: int, body: RulePatch,
                    actor: CurrentActor = Depends(get_current_actor),
                    db: Session = Depends(get_db_chat)):
    from app.chat import periodic

    data = body.model_dump(exclude_unset=True)
    if 'owner_login' in data and data.get('owner_login'):
        _check_rule_owner(data['owner_login'])
    try:
        return periodic.patch_rule(actor, int(rule_id), data)
    except periodic.RuleError as exc:
        raise _err(exc.code, exc.status, exc.message) from exc


@router.delete('/task-rules/{rule_id}', summary='删除周期任务规则（发起人/负责人/管理员）')
def delete_task_rule(rule_id: int, actor: CurrentActor = Depends(get_current_actor),
                     db: Session = Depends(get_db_chat)):
    from app.chat import periodic

    try:
        return periodic.delete_rule(actor, int(rule_id))
    except periodic.RuleError as exc:
        raise _err(exc.code, exc.status, exc.message) from exc