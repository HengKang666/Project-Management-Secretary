# -*- coding: utf-8 -*-
"""反馈事件层（FB-01 / B09）：显式反馈的目标/快照组装 + 隐式信号函数 API。

- 显式反馈目标：
  - run：`qa.agent_run` 必须属于当前用户，回答快照取 `answer_snapshot`（含 model/route/version 兜底）；
  - message：`ad_chat.chat_message` 必须是会话成员可见的 bot 回答；有绑定 run 时校验 run 属于本人，
    快照优先取 run，否则取消息正文/card。
  - 针对回答的显式反馈必须有「能用于复盘的回答快照」，取不到抛 422 `FEEDBACK_SNAPSHOT_REQUIRED`。
- 隐式信号：`source='implicit'`，只存白名单字段；`query_text` 不落原文（只存 hash），
  `actor_ref=HMAC-SHA256(盐, 'fb:'+user_id)`；`answer_snapshot` 只留 route/工具/模型/版本摘要。
- 隐式函数 API（供 B07/B08 钩子调用）：
    record_implicit(signal_type, user, *, run_id=None, message_id=None, conversation_id=None,
                    session_id=None, agent_item_id=None, query_text='', target_type='',
                    target_id='', payload=None, context=None, channel='secretary',
                    client_token='', release_batch_id=None) -> dict
  以及 10 个便捷函数：record_draft_edited / record_reask / record_rephrase / record_cancel /
  record_abandon / record_adopt / record_copy / record_tool_failed / record_no_result /
  record_repeat_question。`user` 可为 CurrentActor、登录名字符串、{'login','user_id'} 或 user_id。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import text

from app.core.database import chat_engine

logger = logging.getLogger(__name__)


class FeedbackError(Exception):
    """反馈业务错（API 层转 HTTPException）。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


CHANNELS = ('secretary', 'im', 'module', 'page', 'admin')
CORRECTION_FLAVORS = ('correct_answer', 'correct_metric', 'correct_rule',
                      'correct_mapping', 'missing_doc')
IMPLICIT_SIGNALS = ('draft_edited', 'reask', 'rephrase', 'cancel', 'abandon',
                    'adopt', 'copy', 'tool_failed', 'no_result', 'repeat_question')
IMPLICIT_SIGNAL_SET = frozenset(IMPLICIT_SIGNALS)
FRONTEND_IMPLICIT_SIGNALS = ('copy', 'adopt')
EXPLICIT_SIGNALS = ('useful', 'useless', 'not_found') + CORRECTION_FLAVORS

DEFAULT_TARGET_TYPE = {
    'draft_edited': 'draft', 'abandon': 'draft', 'cancel': 'draft',
    'adopt': 'answer', 'copy': 'answer', 'reask': 'answer', 'rephrase': 'answer',
    'repeat_question': 'answer', 'tool_failed': 'answer', 'no_result': 'answer',
}

# 隐式事件白名单：只收与改进有关、可聚合的特征；正文/引用/inline 一律不收
_IMPLICIT_SNAPSHOT_KEYS = ('route', 'route_code', 'module', 'tool_names', 'tool_failures',
                           'model', 'config_version', 'version_captured')
_IMPLICIT_PAYLOAD_KEYS = frozenset((
    'count', 'interval_seconds', 'similarity', 'field_names', 'fields_changed',
    'field_count', 'tool_name', 'tool_names', 'error_code', 'error_class', 'ok', 'status',
    'result', 'draft_id', 'task_id', 'target_id', 'run_id', 'previous_run_id',
    'action', 'page', 'target_type', 'source_kind', 'minutes_idle', 'seconds_idle',
    'expired', 'reason', 'from_status', 'to_status', 'client', 'metric_code',
    'rule_code', 'doc_id', 'item_id', 'signal_at', 'kind', 'name', 'tool_call_id',
    'attempt', 'http_status', 'similarity_score',
))

_PHONE_RE = re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)')
_ID_CARD_RE = re.compile(r'(?<![0-9A-Za-z])\d{17}[\dXx](?![0-9A-Za-z])')
_EMAIL_RE = re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+')
_PUNCT_RE = re.compile(r'[\s，。、；：,.!！?？;:()（）\[\]【】"“”\'‘’—\-_/\\]+')


# ── 小工具 ──────────────────────────────────────────────────────────────

def jsonable(value):
    """把 datetime/uuid/Decimal 等转成 JSON 可序列化值。"""
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode('utf-8', 'replace')
    return value


def iso(value):
    if value is None:
        return None
    return value.isoformat() if hasattr(value, 'isoformat') else str(value)


def _dumps(value) -> str:
    return json.dumps(jsonable(value if value is not None else {}),
                      ensure_ascii=False, default=str)


def _uuid_or_none(value):
    if value is None or value == '':
        return None
    try:
        return uuid.UUID(str(value).strip())
    except (ValueError, TypeError, AttributeError):
        return None


def _int_or_none(value):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def normalize_query(query) -> str:
    return _PUNCT_RE.sub('', str(query or '').strip().lower())


def query_hash_of(query) -> str:
    norm = normalize_query(query)
    if not norm:
        return ''
    return hashlib.sha256(norm.encode('utf-8')).hexdigest()


def mask_pii(value) -> str:
    s = str(value or '')
    s = _EMAIL_RE.sub('***', s)
    s = _ID_CARD_RE.sub('***', s)
    s = _PHONE_RE.sub('***', s)
    return s


def _login_of(user) -> str:
    if isinstance(user, str):
        return user.strip()
    if isinstance(user, dict):
        return str(user.get('login') or user.get('username') or '').strip()
    return str(getattr(user, 'username', '') or '').strip()


def resolve_user(user) -> tuple[int, str]:
    """返回 (user_id, login)；user 可为 CurrentActor / 登录名 / dict / user_id。"""
    uid = 0
    login = _login_of(user)
    if isinstance(user, int) and not isinstance(user, bool):
        uid = user
    elif not isinstance(user, str):
        raw = user.get('user_id') if isinstance(user, dict) else getattr(user, 'user_id', None)
        try:
            uid = int(raw or 0)
        except (TypeError, ValueError):
            uid = 0
    with chat_engine.connect() as conn:
        if not uid and login:
            uid = int(conn.execute(text(
                "SELECT id FROM public.app_user WHERE username = :l "
                "AND status = 'active' LIMIT 1"), {'l': login}).scalar() or 0)
        if uid and not login:
            login = str(conn.execute(text(
                'SELECT username FROM public.app_user WHERE id = :i LIMIT 1'),
                {'i': uid}).scalar() or '')
    return uid, login


def role_code_of(user, login: str) -> str:
    roles = getattr(user, 'role_codes', None)
    if isinstance(user, dict):
        roles = user.get('role_codes') or roles
    is_admin = bool(getattr(user, 'is_admin', False)) or (
        isinstance(user, dict) and bool(user.get('is_admin')))
    names = [str(x) for x in (roles or [])]
    if is_admin or 'admin' in names:
        return 'admin'
    if names:
        return names[0]
    if login:
        try:
            with chat_engine.connect() as conn:
                role = conn.execute(text(
                    "SELECT role FROM base.app_user WHERE username = :l "
                    "AND status = 'active' LIMIT 1"), {'l': login}).scalar()
            if role:
                return str(role)
        except Exception as exc:                                # noqa: BLE001
            logger.warning('feedback role lookup failed: %s', exc)
    return 'user'


def as_actor(user):
    """把登录名/dict/user_id 转成 services.audit 可用的 actor（已有 username 的直接用）。"""
    if hasattr(user, 'username') and hasattr(user, 'role_codes'):
        return user
    from app.core.deps import CurrentActor

    uid, login = resolve_user(user)
    return CurrentActor(type='user', user_id=uid or None, username=login,
                        display_name=login)


def actor_ref_of(user_id) -> str:
    uid = int(user_id or 0)
    if not uid:
        return ''
    salt = (os.getenv('FEEDBACK_SALT') or '').strip()
    if not salt:
        try:
            from app.core.site import jwt_key
            salt = jwt_key()
        except Exception:                                       # noqa: BLE001
            salt = 'office-feedback-salt'
    return hmac.new(salt.encode('utf-8'), ('fb:%d' % uid).encode('utf-8'),
                    hashlib.sha256).hexdigest()


# ── 回答快照 ────────────────────────────────────────────────────────────

def _snapshot_has_answer(snap) -> bool:
    if not isinstance(snap, dict) or not snap:
        return False
    if str(snap.get('answer_text') or '').strip():
        return True
    if snap.get('citations'):
        return True
    if snap.get('card') or snap.get('cards'):
        return True
    return False


def build_run_snapshot(run) -> dict:
    """从 qa.agent_run 组装回答快照（不编：缺的字段就空/省略）。"""
    raw = run.get('answer_snapshot')
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    snap: dict = {}
    answer = (raw.get('answer_text') if raw.get('answer_text') is not None
              else (raw.get('answer') or raw.get('text') or ''))
    if answer:
        snap['answer_text'] = str(answer)[:2000]
    if raw.get('citations'):
        snap['citations'] = raw.get('citations')
    for key in ('route', 'module', 'tool_names', 'tool_failures', 'model',
                'config_version', 'version_captured', 'card', 'cards', 'data_time',
                'query_text', 'query_hash'):
        if raw.get(key) is not None:
            snap[key] = raw.get(key)
    if not snap.get('model') and run.get('model'):
        snap['model'] = run.get('model')
    if not snap.get('route') and run.get('intent_code'):
        snap['route'] = run.get('intent_code')
    if run.get('context_version') is not None:
        if not snap.get('config_version'):
            snap['config_version'] = run.get('context_version')
        if not snap.get('version_captured'):
            snap['version_captured'] = 'run_start'
    if not snap.get('version_captured'):
        snap['version_captured'] = 'event_time'
    return snap


def _text_of_body(body, card) -> str:
    for source in (body, card):
        if not isinstance(source, dict):
            continue
        for key in ('text', 'answer_text', 'answer', 'content', 'message'):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ''


def snapshot_from_message(msg) -> dict:
    body = msg.get('body')
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except (ValueError, TypeError):
            body = {'text': body}
    body = body if isinstance(body, dict) else {}
    card = msg.get('card_json')
    if isinstance(card, str):
        try:
            card = json.loads(card)
        except (ValueError, TypeError):
            card = None
    card = card if isinstance(card, dict) else None
    snap: dict = {}
    text = _text_of_body(body, card or {})
    if text:
        snap['answer_text'] = text[:2000]
    citations = body.get('citations') or (card or {}).get('citations')
    if citations:
        snap['citations'] = citations
    if card:
        snap['card'] = card
    for key in ('route', 'module', 'tool_names', 'model', 'config_version'):
        value = body.get(key)
        if value is None and isinstance(card, dict):
            value = card.get(key)
        if value is not None:
            snap[key] = value
    snap['version_captured'] = 'event_time'
    return snap


def _merge_run_meta(snap: dict, run) -> dict:
    if not run:
        return snap
    if not snap.get('model') and run.get('model'):
        snap['model'] = run.get('model')
    if not snap.get('route') and run.get('intent_code'):
        snap['route'] = run.get('intent_code')
    if run.get('context_version') is not None and not snap.get('config_version'):
        snap['config_version'] = run.get('context_version')
    return snap


_RUN_SELECT = (
    'SELECT id, session_id, user_id, model, status, error, tokens, ms, created_at, '
    'conversation_id, chat_message_id, intent_code, intent_rule_id, confidence, '
    'route_trace, release_batch_id, answer_snapshot, finished_at, context_version '
    'FROM qa.agent_run ')


def _load_run(conn, *, run_id=None, chat_message_id=None):
    if run_id is not None:
        rid = _uuid_or_none(run_id)
        if not rid:
            return None
        return conn.execute(
            text(_RUN_SELECT + 'WHERE id = :r'), {'r': rid}).mappings().first()
    if chat_message_id is not None:
        return conn.execute(
            text(_RUN_SELECT + 'WHERE chat_message_id = :m '
                 'ORDER BY created_at DESC NULLS LAST LIMIT 1'),
            {'m': int(chat_message_id)}).mappings().first()
    return None


def _run_id_from_card(card_json, body):
    for source in (card_json, body):
        if isinstance(source, str):
            try:
                source = json.loads(source)
            except (ValueError, TypeError):
                source = None
        if isinstance(source, dict):
            rid = _uuid_or_none(source.get('run_id'))
            if rid:
                return rid
    return None


def resolve_run_target(conn, run_id, user, *, require_snapshot: bool = True) -> dict:
    """校验 run 属于本人并组装目标信息；不满足抛 FeedbackError。"""
    uid, login = resolve_user(user)
    run = _load_run(conn, run_id=run_id) if uid else None
    if not run or int(run.get('user_id') or 0) != uid:
        raise FeedbackError(404, 'FEEDBACK_TARGET_NOT_FOUND', '没有这条回答，或者不是你自己的')
    snap = build_run_snapshot(run)
    if require_snapshot and not _snapshot_has_answer(snap):
        raise FeedbackError(422, 'FEEDBACK_SNAPSHOT_REQUIRED',
                            '这条回答缺少回答快照，不能提交可复盘的反馈')
    msg_id = _int_or_none(run.get('chat_message_id'))
    return {
        'run_id': run.get('id'),
        'session_id': run.get('session_id'),
        'conversation_id': _int_or_none(run.get('conversation_id')),
        'chat_message_id': msg_id,
        'message_id': msg_id,
        'agent_item_id': None,
        'snapshot': snap,
        'query_text': str(snap.get('query_text') or snap.get('query') or ''),
        'query_hash': str(snap.get('query_hash') or ''),
        'release_batch_id': run.get('release_batch_id'),
        'route_code': str(run.get('intent_code') or snap.get('route') or ''),
        'intent_rule_id': _int_or_none(run.get('intent_rule_id')),
        'model': str(run.get('model') or snap.get('model') or ''),
        'user_id': uid,
        'user_login': login,
        'role_code': role_code_of(user, login),
    }


def _parent_query_text(conn, parent_id) -> str:
    if not parent_id:
        return ''
    row = conn.execute(text(
        'SELECT body, card_json FROM ad_chat.chat_message WHERE id = :p'),
        {'p': int(parent_id)}).mappings().first()
    if not row:
        return ''
    body = row.get('body')
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except (ValueError, TypeError):
            body = {'text': body}
    return _text_of_body(body, row.get('card_json') or {})


def resolve_message_target(conn, message_id, user, *, require_snapshot: bool = True) -> dict:
    """校验消息可见（会话成员）且是 bot 回答；有绑定 run 时只允许 run 本人反馈。"""
    uid, login = resolve_user(user)
    msg_id = _int_or_none(message_id)
    if not msg_id:
        raise FeedbackError(404, 'FEEDBACK_TARGET_NOT_FOUND', '没有这条消息')
    msg = conn.execute(text(
        'SELECT m.id, m.conversation_id, m.sender_login, m.sender_kind, m.kind, m.body, '
        'm.card_json, m.reply_to_id, m.deleted_flag, m.recall_flag, m.created_at '
        'FROM ad_chat.chat_message m '
        'JOIN ad_chat.chat_conversation c ON c.id = m.conversation_id '
        'WHERE m.id = :m AND m.deleted_flag = 0 AND m.recall_flag = 0 '
        'AND c.deleted_flag = 0'), {'m': msg_id}).mappings().first()
    if not msg:
        raise FeedbackError(404, 'FEEDBACK_TARGET_NOT_FOUND', '没有这条消息')
    member = False
    if login:
        member = bool(conn.execute(text(
            'SELECT 1 FROM ad_chat.chat_member WHERE conversation_id = :c '
            "AND login = :l AND deleted_flag = 0 LIMIT 1"),
            {'c': int(msg['conversation_id']), 'l': login}).scalar())
    if not member:
        raise FeedbackError(404, 'FEEDBACK_TARGET_NOT_FOUND', '没有这条消息')
    if str(msg.get('sender_kind') or '') != 'bot':
        raise FeedbackError(404, 'FEEDBACK_TARGET_NOT_FOUND', '只能对秘书/机器人的回答反馈')

    body = msg.get('body')
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except (ValueError, TypeError):
            body = {}
    card = msg.get('card_json')
    if isinstance(card, str):
        try:
            card = json.loads(card)
        except (ValueError, TypeError):
            card = None
    run = _load_run(conn, chat_message_id=msg_id)
    if not run:
        rid = _run_id_from_card(card, body)
        if rid:
            run = _load_run(conn, run_id=rid)
    if run and int(run.get('user_id') or 0) != uid:
        raise FeedbackError(403, 'FEEDBACK_FORBIDDEN', '只能反馈自己的回答')

    if run:
        snap = build_run_snapshot(run)
        if not _snapshot_has_answer(snap):
            snap = _merge_run_meta(snapshot_from_message(msg), run)
    else:
        snap = snapshot_from_message(msg)
    if require_snapshot and not _snapshot_has_answer(snap):
        raise FeedbackError(422, 'FEEDBACK_SNAPSHOT_REQUIRED',
                            '这条回答缺少回答快照，不能提交可复盘的反馈')
    query_text = str(snap.get('query_text') or snap.get('query') or '')
    if not query_text:
        query_text = _parent_query_text(conn, msg.get('reply_to_id'))
    return {
        'run_id': run.get('id') if run else None,
        'session_id': run.get('session_id') if run else None,
        'conversation_id': _int_or_none(msg.get('conversation_id')),
        'chat_message_id': msg_id,
        'message_id': msg_id,
        'agent_item_id': None,
        'snapshot': snap,
        'query_text': query_text,
        'query_hash': str(snap.get('query_hash') or ''),
        'release_batch_id': run.get('release_batch_id') if run else None,
        'route_code': str((run.get('intent_code') if run else '') or snap.get('route') or ''),
        'intent_rule_id': _int_or_none(run.get('intent_rule_id')) if run else None,
        'model': str((run.get('model') if run else '') or snap.get('model') or ''),
        'user_id': uid,
        'user_login': login,
        'role_code': role_code_of(user, login),
        'sender_login': str(msg.get('sender_login') or ''),
    }


# ── 事件写入 ────────────────────────────────────────────────────────────

def find_event_by_token(conn, client_token: str):
    token = str(client_token or '').strip()
    if not token:
        return None
    return conn.execute(text(
        'SELECT * FROM office.feedback_event WHERE client_token = :t LIMIT 1'),
        {'t': token}).mappings().first()


_EVENT_INSERT = (
    'INSERT INTO office.feedback_event '
    '(source, channel, type, content, signal_type, target_type, target_id, run_id, '
    ' session_id, conversation_id, chat_message_id, message_id, agent_item_id, user_id, '
    ' user_login, actor_ref, role_code, query_text, query_hash, answer_snapshot, payload, '
    ' client_token, dedupe_key, processed, processed_at, release_batch_id, route_code, '
    ' intent_rule_id, metric_refs, model) '
    'VALUES (:source, :channel, :type, :content, :signal_type, :target_type, :target_id, '
    ' CAST(:run_id AS uuid), CAST(:session_id AS uuid), :conversation_id, :chat_message_id, '
    ' :message_id, :agent_item_id, :user_id, :user_login, :actor_ref, :role_code, '
    ' :query_text, :query_hash, CAST(:answer_snapshot AS jsonb), CAST(:payload AS jsonb), '
    ' :client_token, :dedupe_key, :processed, :processed_at, CAST(:release_batch_id AS uuid), '
    ' :route_code, :intent_rule_id, CAST(:metric_refs AS jsonb), :model) RETURNING *'
)


def insert_event(conn, **kw) -> dict:
    """插一条 office.feedback_event（调用方负责事务）；返回行 dict。"""
    source = str(kw.get('source') or 'explicit')
    processed = str(kw.get('processed') or 'pending')
    now = datetime.now(timezone.utc)
    processed_at = kw.get('processed_at')
    if processed_at is None and processed != 'pending':
        processed_at = now
    params = {
        'source': source,
        'channel': str(kw.get('channel') or 'secretary'),
        'type': str(kw.get('type') or ''),
        'content': str(kw.get('content') or ''),
        'signal_type': str(kw.get('signal_type') or ''),
        'target_type': str(kw.get('target_type') or 'answer'),
        'target_id': str(kw.get('target_id') or ''),
        'run_id': _uuid_or_none(kw.get('run_id')),
        'session_id': _uuid_or_none(kw.get('session_id')),
        'conversation_id': _int_or_none(kw.get('conversation_id')),
        'chat_message_id': _int_or_none(kw.get('chat_message_id')),
        'message_id': _int_or_none(kw.get('message_id')),
        'agent_item_id': _int_or_none(kw.get('agent_item_id')),
        'user_id': int(kw.get('user_id') or 0),
        'user_login': str(kw.get('user_login') or ''),
        'actor_ref': str(kw.get('actor_ref') or ''),
        'role_code': str(kw.get('role_code') or ''),
        'query_text': str(kw.get('query_text') or ''),
        'query_hash': str(kw.get('query_hash') or ''),
        'answer_snapshot': _dumps(kw.get('answer_snapshot') or {}),
        'payload': _dumps(kw.get('payload') or {}),
        'client_token': str(kw.get('client_token') or '')[:200],
        'dedupe_key': str(kw.get('dedupe_key') or ''),
        'processed': processed,
        'processed_at': processed_at,
        'release_batch_id': _uuid_or_none(kw.get('release_batch_id')),
        'route_code': str(kw.get('route_code') or '')[:64],
        'intent_rule_id': _int_or_none(kw.get('intent_rule_id')),
        'metric_refs': _dumps(kw.get('metric_refs') or []),
        'model': str(kw.get('model') or '')[:80],
    }
    row = conn.execute(text(_EVENT_INSERT), params).mappings().first()
    return dict(row) if row else {}


# ── 隐式信号 ────────────────────────────────────────────────────────────

def _sanitize_scalar(value, limit: int = 200):
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (list, tuple)):
        return [_sanitize_scalar(v, limit) for v in list(value)[:20]
                if not isinstance(v, (dict, list, tuple))]
    if isinstance(value, dict):
        return None
    return mask_pii(str(value))[:limit]


def sanitize_implicit_payload(payload) -> dict:
    if not isinstance(payload, dict):
        return {}
    out = {}
    for key, value in payload.items():
        if key not in _IMPLICIT_PAYLOAD_KEYS:
            continue
        clean = _sanitize_scalar(value)
        if clean is not None:
            out[key] = clean
    return out


def _sanitize_config_version(value):
    if not isinstance(value, dict):
        return None
    out = {}
    for k, v in list(value.items())[:20]:
        if isinstance(v, dict):
            out[str(k)] = {str(k2): _sanitize_scalar(v2, 80)
                           for k2, v2 in list(v.items())[:20]}
        else:
            out[str(k)] = _sanitize_scalar(v, 80)
    return out


def sanitize_implicit_snapshot(context) -> dict:
    if not isinstance(context, dict):
        return {}
    out = {}
    for key in _IMPLICIT_SNAPSHOT_KEYS:
        if key not in context or context.get(key) is None:
            continue
        value = context.get(key)
        if key == 'tool_names':
            out[key] = [mask_pii(str(x))[:80] for x in list(value)[:20]] \
                if isinstance(value, (list, tuple)) else []
        elif key == 'tool_failures':
            items = []
            for item in list(value)[:10] if isinstance(value, (list, tuple)) else []:
                if not isinstance(item, dict):
                    continue
                row = {}
                for kk in ('name', 'error', 'error_code', 'count'):
                    if kk in item and item.get(kk) is not None:
                        row[kk] = _sanitize_scalar(item.get(kk), 120)
                if row:
                    items.append(row)
            out[key] = items
        elif key == 'config_version':
            out[key] = _sanitize_config_version(value)
        else:
            out[key] = _sanitize_scalar(value)
    return out


def _implicit_entity(payload: dict, query_hash: str, run_id, message_id) -> str:
    for key in ('tool_name', 'target_id', 'draft_id', 'task_id', 'item_id',
                'metric_code', 'rule_code', 'doc_id'):
        value = payload.get(key)
        if value not in (None, ''):
            return '%s:%s' % (key, value)
    if query_hash:
        return 'q:' + query_hash
    if run_id:
        return 'run:' + str(run_id)
    if message_id:
        return 'msg:%s' % message_id
    return ''


def _implicit_dedupe_key(signal_type: str, entity: str) -> str:
    if not entity:
        return ''
    return hashlib.sha256(('implicit|%s|%s' % (signal_type, entity)).encode('utf-8')).hexdigest()


def record_implicit(signal_type: str, user, *, run_id=None, message_id=None,
                    conversation_id=None, session_id=None, agent_item_id=None,
                    query_text: str = '', target_type: str = '', target_id: str = '',
                    payload: dict | None = None, context: dict | None = None,
                    channel: str = 'secretary', client_token: str = '',
                    release_batch_id=None, dedupe_minutes: int | None = None) -> dict:
    """记录一条隐式信号（source='implicit'），只存白名单字段、不存敏感正文。

    返回 {'ok': True, 'event_id': int, 'signal_type': ..., 'dedupe': '' | 'duplicate'}。
    """
    sig = str(signal_type or '').strip().lower()
    if sig not in IMPLICIT_SIGNAL_SET:
        raise FeedbackError(400, 'FEEDBACK_SIGNAL_NOT_ALLOWED',
                            '不支持的隐式信号：%s' % signal_type)
    ch = str(channel or 'secretary').strip()
    if ch not in CHANNELS:
        ch = 'secretary'
    uid, login = resolve_user(user)
    if not uid:
        raise FeedbackError(401, 'FEEDBACK_USER_REQUIRED', '需要登录身份')
    raw_query = str(query_text or '')
    qhash = query_hash_of(raw_query)
    clean_payload = sanitize_implicit_payload(payload or {})
    clean_snapshot = sanitize_implicit_snapshot(context or {})
    rid = _uuid_or_none(run_id)
    mid = _int_or_none(message_id)
    cid = _int_or_none(conversation_id)
    sid = _uuid_or_none(session_id)
    aid = _int_or_none(agent_item_id)
    release = _uuid_or_none(release_batch_id)
    model = ''
    route_code = ''
    intent_rule_id = None
    target_kind = str(target_type or DEFAULT_TARGET_TYPE.get(sig, 'answer'))
    target_key = str(target_id or '')

    with chat_engine.begin() as conn:
        token = str(client_token or '').strip()
        if token:
            existing = find_event_by_token(conn, token)
            if existing:
                return {'ok': True, 'event_id': int(existing['id']),
                        'signal_type': existing.get('signal_type') or sig,
                        'dedupe': 'duplicate'}
        if rid:
            run = _load_run(conn, run_id=rid)
            if run and int(run.get('user_id') or 0) == uid:
                sid = sid or _uuid_or_none(run.get('session_id'))
                cid = cid if cid is not None else _int_or_none(run.get('conversation_id'))
                if mid is None:
                    mid = _int_or_none(run.get('chat_message_id'))
                model = str(run.get('model') or '')
                route_code = str(run.get('intent_code') or '')
                intent_rule_id = _int_or_none(run.get('intent_rule_id'))
                release = release or _uuid_or_none(run.get('release_batch_id'))
                if not clean_snapshot.get('route') and route_code:
                    clean_snapshot['route'] = route_code
                if not clean_snapshot.get('model') and model:
                    clean_snapshot['model'] = model
                if run.get('context_version') is not None and not clean_snapshot.get('config_version'):
                    clean_snapshot['config_version'] = _sanitize_config_version(
                        run.get('context_version'))
                    clean_snapshot.setdefault('version_captured', 'run_start')
                target_key = target_key or str(rid)
            else:
                rid = None
        if not mid and not cid:
            pass
        elif mid and cid is None:
            row = conn.execute(text(
                'SELECT conversation_id FROM ad_chat.chat_message WHERE id = :m'),
                {'m': mid}).mappings().first()
            if row:
                cid = _int_or_none(row.get('conversation_id'))
        if not target_key:
            target_key = str(payload_target_id(clean_payload) or rid or mid or '')
        entity = _implicit_entity(clean_payload, qhash, rid, mid)
        dedupe = _implicit_dedupe_key(sig, entity)
        if not clean_snapshot.get('version_captured'):
            clean_snapshot['version_captured'] = 'event_time'
        if dedupe and dedupe_minutes:
            try:
                cut = datetime.now(timezone.utc) - timedelta(
                    minutes=max(1, int(dedupe_minutes)))
            except (TypeError, ValueError):
                cut = None
            if cut is not None:
                existed = conn.execute(text(
                    "SELECT id, signal_type FROM office.feedback_event "
                    "WHERE source = 'implicit' AND user_id = :u AND dedupe_key = :d "
                    "AND created_at >= :cut ORDER BY id DESC LIMIT 1"),
                    {'u': uid, 'd': dedupe, 'cut': cut}).mappings().first()
                if existed:
                    return {'ok': True, 'event_id': int(existed['id']),
                            'signal_type': existed.get('signal_type') or sig,
                            'dedupe': 'duplicate'}
        row = insert_event(
            conn, source='implicit', channel=ch, type=sig, content='', signal_type=sig,
            target_type=target_kind, target_id=target_key, run_id=rid, session_id=sid,
            conversation_id=cid, chat_message_id=mid, message_id=mid,
            agent_item_id=aid, user_id=uid, user_login=login,
            actor_ref=actor_ref_of(uid), role_code=role_code_of(user, login),
            query_text='', query_hash=qhash, answer_snapshot=clean_snapshot,
            payload=clean_payload, client_token=token, dedupe_key=dedupe,
            processed='aggregated', release_batch_id=release, route_code=route_code,
            intent_rule_id=intent_rule_id, metric_refs=[], model=model)
        return {'ok': True, 'event_id': int(row.get('id') or 0), 'signal_type': sig,
                'dedupe': ''}


def payload_target_id(payload: dict):
    for key in ('draft_id', 'task_id', 'target_id', 'item_id'):
        value = payload.get(key)
        if value not in (None, ''):
            return value
    return ''


def record_draft_edited(user, **kw):
    return record_implicit('draft_edited', user, **kw)


def record_reask(user, **kw):
    return record_implicit('reask', user, **kw)


def record_rephrase(user, **kw):
    return record_implicit('rephrase', user, **kw)


def record_cancel(user, **kw):
    return record_implicit('cancel', user, **kw)


def record_abandon(user, **kw):
    return record_implicit('abandon', user, **kw)


def record_adopt(user, **kw):
    return record_implicit('adopt', user, **kw)


def record_copy(user, **kw):
    return record_implicit('copy', user, **kw)


def record_tool_failed(user, **kw):
    return record_implicit('tool_failed', user, **kw)


def record_no_result(user, **kw):
    return record_implicit('no_result', user, **kw)


def record_repeat_question(user, **kw):
    return record_implicit('repeat_question', user, **kw)
