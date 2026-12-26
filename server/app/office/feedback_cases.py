# -*- coding: utf-8 -*-
"""反馈处理单闭环核心（FB-01 / B09）：显式提交 → 分类/去重/建单 → 状态机 → 管理查询。

- 显式提交（`submit_explicit`）：run/message 目标校验 → 快照必填 → 写 `office.feedback_event`
  → 规则分类（不调模型，未识别落 unclassified）→ owner/SLA/due → 14 天未结单内按
  `dedupe_key` 并单；已发布旧单再出现 → 新单记 `repeat_of`。
- 状态机：new→triaged→assigned→fixing→verified→published，任意未结束→rejected，
  published→fixing（reopen_count+1）；非法迁移 409 CASE_STATE。每次迁移/字段变更写
  `base.audit_log`（action='feedback.case'），详情时间线直接读它。
- 权限：功能码 `office.admin.feedback` 可管全部；数据责任人（登录名==owner_login）可处理
  自己名下的单（不可改负责人）；其余 403。`/api/office/feedback/mine` 只返回本人显式反馈
  与本人上报的处理单。
- 本票不生成 correction_candidate / config_change / eval_case / 通知（FB-02 做）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.core.database import chat_engine
from app.office import feedback_events as FE
from app.office.feedback_events import FeedbackError

logger = logging.getLogger(__name__)

CASE_STATUSES = ('new', 'triaged', 'assigned', 'fixing', 'verified', 'published', 'rejected')
CASE_CATEGORIES = (
    'unclassified', 'personal_preference', 'experience_standard', 'fact_correction',
    'metric_correction', 'rule_correction', 'mapping_correction', 'intent_rule_correction',
    'missing_doc', 'answer_quality', 'tool_issue', 'config_gap',
)
CASE_TARGETS = ('', 'personal_memory', 'config', 'doc', 'eval_ticket')
CASE_PRIORITIES = ('high', 'mid', 'normal', 'low')

TRANSITIONS = {
    'new': ('triaged', 'rejected'),
    'triaged': ('assigned', 'rejected'),
    'assigned': ('fixing', 'rejected'),
    'fixing': ('verified', 'rejected'),
    'verified': ('published', 'rejected'),
    'published': ('fixing',),
    'rejected': (),
}

_CORRECTION_MAP = {
    'correct_answer': ('answer_quality', 'eval_ticket'),
    'correct_metric': ('metric_correction', 'config'),
    'correct_rule': ('rule_correction', 'config'),
    'correct_mapping': ('mapping_correction', 'config'),
    'missing_doc': ('missing_doc', 'doc'),
}


# ── 基础工具 ────────────────────────────────────────────────────────────

def _now():
    return datetime.now(timezone.utc)


def _iso(value):
    return FE.iso(value)


def _dumps(value) -> str:
    return json.dumps(FE.jsonable(value if value is not None else {}),
                      ensure_ascii=False, default=str)


def _sla_hours(priority: str) -> int:
    default = {'high': 8, 'mid': 24, 'normal': 24, 'low': 72}.get(priority, 24)
    env = os.getenv('FB_SLA_%s_HOURS' % str(priority or 'normal').upper())
    try:
        return max(1, int(env)) if env else default
    except (TypeError, ValueError):
        return default


def _platform_admin(conn) -> str:
    env = str(os.getenv('FEEDBACK_PLATFORM_ADMIN') or '').strip()
    if env:
        return env
    try:
        login = conn.execute(text(
            "SELECT username FROM base.app_user WHERE role = 'admin' "
            "AND status = 'active' ORDER BY id LIMIT 1")).scalar()
        return str(login or '')
    except Exception as exc:                                    # noqa: BLE001
        logger.warning('feedback platform admin lookup failed: %s', exc)
        return ''


def _is_manager(user) -> bool:
    try:
        from app.office import policy
        return bool(policy.function_allowed(user, 'office.admin.feedback'))
    except Exception as exc:                                    # noqa: BLE001
        logger.warning('feedback function check failed: %s', exc)
        return False


def _login(user) -> str:
    return FE._login_of(user)


def _audit(action: str, user, *, resource_type: str, resource_id, resource_name: str,
           detail: dict) -> None:
    try:
        from app.core.database import SessionLocal
        from app.services import audit as audit_svc

        db = SessionLocal()
        try:
            audit_svc.log_action(
                db, actor=FE.as_actor(user), action=action, resource_type=resource_type,
                resource_id=resource_id, resource_name=(resource_name or '')[:250],
                detail=detail, result='success', commit=True)
        finally:
            db.close()
    except Exception as exc:                                    # noqa: BLE001
        logger.warning('feedback audit failed (%s): %s', action, exc)


def _parse_ts(value, field: str):
    if value is None or value == '':
        return None
    raw = str(value).strip()
    if raw.endswith('Z'):
        raw = raw[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise FeedbackError(400, 'BAD_DATE', '%s 不是合法时间：%s' % (field, value)) from exc
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ── 分类 / owner / SLA ──────────────────────────────────────────────────

def classify_signal(signal_type: str, payload: dict, content: str) -> tuple[str, str]:
    """规则分类（信号类型优先）；返回 (category, target)。"""
    sig = str(signal_type or '').strip().lower()
    payload = payload if isinstance(payload, dict) else {}
    tags = [str(x) for x in (payload.get('reason_tags') or [])]
    body = str(content or '')
    target = payload.get('target') if isinstance(payload.get('target'), dict) else {}
    if sig == 'useful':
        return '', ''
    if sig in _CORRECTION_MAP:
        return _CORRECTION_MAP[sig]
    if sig == 'useless':
        if ('wrong_number' in tags
                or any(k in body for k in ('数字', '算错', '口径', '金额', '不对'))):
            return 'metric_correction', 'config'
        return 'answer_quality', 'eval_ticket'
    if sig == 'not_found':
        if (target.get('metric_code') or target.get('rule_code')
                or any(k in body for k in ('指标', '口径', '配置'))):
            return 'config_gap', 'config'
        if any(k in body for k in ('文档', '制度', '文件', '资料', '规定', '模板', '手册')):
            return 'missing_doc', 'doc'
        return 'answer_quality', 'eval_ticket'
    return 'unclassified', ''


def priority_for(signal_type: str, payload: dict, content: str, category: str) -> str:
    payload = payload if isinstance(payload, dict) else {}
    tags = [str(x) for x in (payload.get('reason_tags') or [])]
    body = str(content or '')
    if (str(signal_type) in ('correct_metric', 'correct_rule', 'correct_mapping')
            or 'wrong_number' in tags
            or category in ('metric_correction', 'rule_correction', 'mapping_correction')
            or any(k in body for k in ('越权', '金额', '写错数字'))):
        return 'high'
    return 'normal'


def resolve_owner(conn, category: str, payload: dict) -> tuple[str, str]:
    """按 category/目标实体解析负责人；解析不到落平台管理员。"""
    payload = payload if isinstance(payload, dict) else {}
    target = payload.get('target') if isinstance(payload.get('target'), dict) else {}
    if category == 'metric_correction':
        code = str(target.get('metric_code') or payload.get('metric_code') or '').strip()
        if code:
            owner = conn.execute(text(
                'SELECT owner_login FROM office.metric_def WHERE code = :c'),
                {'c': code}).scalar()
            if owner:
                return str(owner), 'metric_owner'
    if category == 'rule_correction':
        code = str(target.get('rule_code') or payload.get('rule_code') or '').strip()
        if code:
            owner = conn.execute(text(
                'SELECT owner_login FROM office.rule_def WHERE code = :c'),
                {'c': code}).scalar()
            if owner:
                return str(owner), 'rule_owner'
    return _platform_admin(conn), 'platform_admin'


def _entity_key(payload: dict, query_hash: str) -> str:
    target = payload.get('target') if isinstance(payload.get('target'), dict) else {}
    for key in ('metric_code', 'rule_code', 'term', 'doc_name', 'doc_id', 'code'):
        value = target.get(key)
        if value not in (None, ''):
            return '%s:%s' % (key, value)
    for key in ('metric_code', 'rule_code', 'term', 'doc_name'):
        value = payload.get(key)
        if value not in (None, ''):
            return '%s:%s' % (key, value)
    if query_hash:
        return 'q:' + query_hash
    return ''


def _dedupe_key(category: str, target: str, entity: str) -> str:
    if not entity:
        return ''
    return hashlib.sha256(('%s|%s|%s' % (category, target, entity)).encode('utf-8')).hexdigest()


def _case_title(signal_type: str, content: str, payload: dict, category: str) -> str:
    body = str(content or '').strip().replace('\n', ' ')
    target = payload.get('target') if isinstance(payload.get('target'), dict) else {}
    label = ''
    for key in ('metric_code', 'rule_code', 'doc_name', 'term', 'code'):
        if target.get(key) not in (None, ''):
            label = str(target.get(key))
            break
    if body:
        return (body[:120] + ('｜' + label if label else ''))[:240]
    if label:
        return ('%s：%s' % (signal_type, label))[:240]
    return ('%s 反馈' % (category or signal_type))[:240]


# ── 显式提交 ────────────────────────────────────────────────────────────

def _normalize_explicit_type(raw_type: str, body: dict) -> tuple[str, str]:
    """返回 (signal_type, event.type)；只接受回答类显式反馈。"""
    raw = str(raw_type or '').strip().lower()
    if raw == 'correction':
        flavor = str(body.get('flavor') or body.get('signal_type') or '').strip().lower()
        signal_type = flavor if flavor in FE.CORRECTION_FLAVORS else 'correct_answer'
        return signal_type, 'correction'
    if raw in FE.EXPLICIT_SIGNALS:
        return raw, raw
    raise FeedbackError(400, 'FEEDBACK_TYPE_INVALID',
                        '不支持的反馈类型：%s（可用：useful/useless/correction/not_found）' % raw_type)


def _existing_result(conn, ev) -> dict:
    case = None
    if ev.get('case_id'):
        case = conn.execute(text('SELECT * FROM office.feedback_case WHERE id = :i'),
                            {'i': int(ev['case_id'])}).mappings().first()
    return {
        'ok': True,
        'event_id': int(ev['id']),
        'case_id': int(case['id']) if case else None,
        'case_status': case['status'] if case else None,
        'category': case['category'] if case else '',
        'target': case['target'] if case else '',
        'owner_login': case['owner_login'] if case else '',
        'due_at': _iso(case['due_at']) if case else None,
        'dedupe': 'duplicate',
    }


def submit_explicit(user, body: dict, target_kind: str, target_key) -> dict:
    """显式反馈提交（run/message 目标）。返回事件/处理单摘要。"""
    body = body if isinstance(body, dict) else {}
    raw_type = str(body.get('type') or body.get('signal_type') or '').strip().lower()
    signal_type, type_value = _normalize_explicit_type(raw_type, body)
    content = str(body.get('content') or body.get('note') or '').strip()[:4000]
    query = str(body.get('query') or '').strip()
    client_token = str(body.get('client_token') or '').strip()[:200]
    channel = str(body.get('channel') or '').strip()
    if not channel:
        channel = 'im' if target_kind == 'message' else 'secretary'
    if channel not in FE.CHANNELS:
        raise FeedbackError(400, 'FEEDBACK_BAD_CHANNEL', '不支持的来源渠道：%s' % channel)
    payload: dict = {}
    if isinstance(body.get('payload'), dict):
        payload.update(body['payload'])
    for key in ('reason_tags', 'note', 'flavor', 'target', 'expected',
                'corrected_answer', 'page'):
        value = body.get(key)
        if value not in (None, '', []):
            payload[key] = value
    if signal_type in FE.CORRECTION_FLAVORS:
        payload.setdefault('flavor', signal_type)

    uid, login = FE.resolve_user(user)
    if not uid:
        raise FeedbackError(401, 'FEEDBACK_USER_REQUIRED', '需要登录身份')

    result: dict = {}
    audit_case = None
    with chat_engine.begin() as conn:
        if client_token:
            existing = FE.find_event_by_token(conn, client_token)
            if existing:
                return _existing_result(conn, existing)
        if target_kind == 'run':
            target = FE.resolve_run_target(conn, target_key, user, require_snapshot=True)
        else:
            target = FE.resolve_message_target(conn, target_key, user, require_snapshot=True)
        snap = target.get('snapshot') or {}
        query_text = (query or target.get('query_text')
                      or str(snap.get('query_text') or '')).strip()[:2000]
        query_hash = str(snap.get('query_hash') or '') or FE.query_hash_of(query_text)
        if not query_hash and query_text:
            query_hash = FE.query_hash_of(query_text)

        category, case_target = classify_signal(signal_type, payload, content)
        priority = priority_for(signal_type, payload, content, category)
        event_payload = dict(payload)
        event_payload.setdefault('signal_type', signal_type)
        if content and 'note' not in event_payload:
            event_payload['note'] = content
        target_type = str(body.get('target_type') or 'answer')
        target_id = str(body.get('target_id') or target.get('run_id')
                        or target.get('message_id') or '')
        event_kw = dict(
            source='explicit', channel=channel, type=type_value, content=content,
            signal_type=signal_type, target_type=target_type, target_id=target_id,
            run_id=target.get('run_id'), session_id=target.get('session_id'),
            conversation_id=target.get('conversation_id'),
            chat_message_id=target.get('chat_message_id'),
            message_id=target.get('message_id'),
            agent_item_id=body.get('agent_item_id') or target.get('agent_item_id'),
            user_id=uid, user_login=login, actor_ref=FE.actor_ref_of(uid),
            role_code=target.get('role_code') or FE.role_code_of(user, login),
            query_text=query_text, query_hash=query_hash, answer_snapshot=snap,
            payload=event_payload, client_token=client_token, dedupe_key='',
            processed='pending', release_batch_id=target.get('release_batch_id'),
            route_code=target.get('route_code') or str(snap.get('route') or ''),
            intent_rule_id=target.get('intent_rule_id'),
            metric_refs=body.get('metric_refs') or [],
            model=target.get('model') or str(snap.get('model') or ''),
        )
        try:
            with conn.begin_nested():
                event = FE.insert_event(conn, **event_kw)
        except Exception as exc:                                # noqa: BLE001
            if client_token:
                existing = FE.find_event_by_token(conn, client_token)
                if existing:
                    return _existing_result(conn, existing)
            raise exc
        event_id = int(event.get('id') or 0)
        if signal_type == 'useful':
            conn.execute(text(
                "UPDATE office.feedback_event SET processed = 'aggregated', "
                'processed_at = now() WHERE id = :i'), {'i': event_id})
            result = {
                'ok': True, 'event_id': event_id, 'case_id': None, 'case_status': None,
                'category': '', 'target': '', 'owner_login': '', 'due_at': None,
                'dedupe': '',
            }
        else:
            entity = _entity_key(payload, query_hash)
            dedupe_key = _dedupe_key(category, case_target, entity)
            dedupe_out = 'created'
            case = None
            if dedupe_key:
                case = conn.execute(text(
                    'SELECT * FROM office.feedback_case WHERE dedupe_key = :k '
                    "AND status NOT IN ('published', 'rejected') "
                    'ORDER BY id DESC LIMIT 1'), {'k': dedupe_key}).mappings().first()
            if case:
                case = conn.execute(text(
                    'UPDATE office.feedback_case SET source_event_ids = '
                    'array_append(source_event_ids, :e), duplicate_count = duplicate_count + 1, '
                    'updated_at = now() WHERE id = :i RETURNING *'),
                    {'e': event_id, 'i': int(case['id'])}).mappings().first()
                conn.execute(text(
                    "UPDATE office.feedback_event SET case_id = :c, processed = 'linked', "
                    'processed_at = now(), dedupe_key = :k WHERE id = :e'),
                    {'c': int(case['id']), 'e': event_id, 'k': dedupe_key})
                dedupe_out = 'merged'
                audit_case = {'action': 'linked', 'from': '', 'to': case['status'],
                              'note': 'dedupe', 'title': case['title'],
                              'category': case['category'], 'target': case['target'],
                              'owner_login': case['owner_login'],
                              'priority': case['priority'], 'event_id': event_id}
            else:
                owner_login, owner_kind = resolve_owner(conn, category, payload)
                sla = _sla_hours(priority)
                due_at = _now() + timedelta(hours=sla)
                repeat_of = None
                if dedupe_key:
                    repeat_of = conn.execute(text(
                        "SELECT id FROM office.feedback_case WHERE dedupe_key = :k "
                        "AND status = 'published' ORDER BY id DESC LIMIT 1"),
                        {'k': dedupe_key}).scalar()
                title = _case_title(signal_type, content, payload, category)
                target_ref = payload.get('target') if isinstance(payload.get('target'),
                                                                  dict) else {}
                case = conn.execute(text(
                    'INSERT INTO office.feedback_case '
                    '(event_id, type, category, title, detail, target, target_ref, priority, '
                    ' status, owner_login, owner_kind, reporter_user_id, reporter_login, '
                    ' source_event_ids, duplicate_count, repeat_of, dedupe_key, sla_hours, '
                    ' due_at, resolution, resolution_note, created_by, created_at, updated_at) '
                    'VALUES (:event_id, :type, :category, :title, :detail, :target, '
                    ' CAST(:target_ref AS jsonb), :priority, \'new\', :owner_login, '
                    ' :owner_kind, :reporter_uid, :reporter_login, ARRAY[:event_id]::bigint[], '
                    ' 0, :repeat_of, :dedupe_key, :sla_hours, :due_at, \'{}\'::jsonb, \'\', '
                    ' :created_by, now(), now()) RETURNING *'),
                    {'event_id': event_id, 'type': type_value, 'category': category,
                     'title': title, 'detail': content, 'target': case_target,
                     'target_ref': _dumps(target_ref), 'priority': priority,
                     'owner_login': owner_login, 'owner_kind': owner_kind,
                     'reporter_uid': uid, 'reporter_login': login,
                     'repeat_of': repeat_of, 'dedupe_key': dedupe_key,
                     'sla_hours': sla, 'due_at': due_at,
                     'created_by': login or 'system'}).mappings().first()
                conn.execute(text(
                    "UPDATE office.feedback_event SET case_id = :c, processed = 'case', "
                    'processed_at = now(), dedupe_key = :k WHERE id = :e'),
                    {'c': int(case['id']), 'e': event_id, 'k': dedupe_key})
                # FB-02：差评/纠错沉淀评测题；纠错类反馈自动生成纠错候选草稿
                try:
                    from app.office import eval_cases
                    eval_cases.upsert_for_case(conn, int(case['id']), correction_id=None,
                                               actor=login)
                except Exception as exc:                    # noqa: BLE001
                    logger.warning('feedback eval_case hook failed case=%s: %s',
                                   case['id'], exc)
                try:
                    from app.office import corrections
                    corrections.auto_create_for_event(conn, case, event, signal_type,
                                                      payload, login)
                except Exception as exc:                    # noqa: BLE001
                    logger.warning('feedback auto correction hook failed case=%s: %s',
                                   case['id'], exc)
                audit_case = {'action': 'create', 'from': '', 'to': 'new',
                              'note': '', 'title': title, 'category': category,
                              'target': case_target, 'owner_login': owner_login,
                              'priority': priority, 'event_id': event_id}
            result = {
                'ok': True, 'event_id': event_id, 'case_id': int(case['id']),
                'case_status': case['status'], 'category': case['category'],
                'target': case['target'], 'owner_login': case['owner_login'],
                'due_at': _iso(case['due_at']), 'dedupe': dedupe_out,
            }

    # 事务已提交，再写审计（失败只记日志）
    _audit('feedback.event', user, resource_type='feedback_event',
           resource_id=result['event_id'], resource_name=signal_type,
           detail={'source': 'explicit', 'signal_type': signal_type,
                   'type': type_value, 'case_id': result.get('case_id'),
                   'dedupe': result.get('dedupe')})
    if audit_case:
        _audit('feedback.case', user, resource_type='feedback_case',
               resource_id=result['case_id'], resource_name=audit_case.get('title') or '',
               detail={**audit_case, 'actor': login, 'signal_type': signal_type})
    return result


# ── 输出格式 ────────────────────────────────────────────────────────────

def fmt_case(row) -> dict:
    if not row:
        return {}
    row = dict(row)
    due = row.get('due_at')
    status = str(row.get('status') or '')
    overdue = bool(due and due < _now() and status not in ('published', 'rejected'))
    out = {
        'id': int(row['id']),
        'created_at': _iso(row.get('created_at')),
        'updated_at': _iso(row.get('updated_at')),
        'event_id': row.get('event_id'),
        'type': row.get('type') or '',
        'category': row.get('category') or '',
        'title': row.get('title') or '',
        'detail': row.get('detail') or '',
        'target': row.get('target') or '',
        'target_ref': row.get('target_ref') or {},
        'priority': row.get('priority') or '',
        'status': status,
        'owner_login': row.get('owner_login') or '',
        'owner_kind': row.get('owner_kind') or '',
        'reporter_user_id': row.get('reporter_user_id'),
        'reporter_login': row.get('reporter_login') or '',
        'source_event_ids': [int(x) for x in (row.get('source_event_ids') or [])],
        'duplicate_count': int(row.get('duplicate_count') or 0),
        'merged_into': row.get('merged_into'),
        'repeat_of': row.get('repeat_of'),
        'dedupe_key': row.get('dedupe_key') or '',
        'sla_hours': int(row.get('sla_hours') or 0),
        'due_at': _iso(due),
        'overdue': overdue,
        'reopen_count': int(row.get('reopen_count') or 0),
        'reject_reason': row.get('reject_reason') or '',
        'resolution': row.get('resolution') or {},
        'resolution_note': row.get('resolution_note') or '',
        'published_release_id': row.get('published_release_id'),
        'notified_at': _iso(row.get('notified_at')),
        'created_by': row.get('created_by') or '',
        'verified_by': row.get('verified_by') or '',
        'published_by': row.get('published_by') or '',
        'first_triaged_at': _iso(row.get('first_triaged_at')),
        'assigned_at': _iso(row.get('assigned_at')),
        'fixing_at': _iso(row.get('fixing_at')),
        'verified_at': _iso(row.get('verified_at')),
        'published_at': _iso(row.get('published_at')),
        'rejected_at': _iso(row.get('rejected_at')),
    }
    for key in ('case_status', 'case_title', 'case_owner_login', 'case_category',
                'case_published_at', 'case_due_at'):
        if key in row:
            out[key] = row.get(key)
    return out


def fmt_event(row, *, redact_implicit: bool = False) -> dict:
    if not row:
        return {}
    row = dict(row)
    source = str(row.get('source') or 'explicit')
    out = {
        'id': int(row['id']),
        'created_at': _iso(row.get('created_at')),
        'source': source,
        'channel': row.get('channel') or '',
        'type': row.get('type') or '',
        'signal_type': row.get('signal_type') or '',
        'content': row.get('content') or '',
        'target_type': row.get('target_type') or '',
        'target_id': row.get('target_id') or '',
        'run_id': _iso(row.get('run_id')),
        'session_id': _iso(row.get('session_id')),
        'conversation_id': row.get('conversation_id'),
        'chat_message_id': row.get('chat_message_id'),
        'message_id': row.get('message_id'),
        'agent_item_id': row.get('agent_item_id'),
        'user_id': row.get('user_id'),
        'user_login': row.get('user_login') or '',
        'actor_ref': row.get('actor_ref') or '',
        'role_code': row.get('role_code') or '',
        'query_text': row.get('query_text') or '',
        'query_hash': row.get('query_hash') or '',
        'answer_snapshot': row.get('answer_snapshot') or {},
        'payload': row.get('payload') or {},
        'dedupe_key': row.get('dedupe_key') or '',
        'case_id': row.get('case_id'),
        'processed': row.get('processed') or '',
        'processed_at': _iso(row.get('processed_at')),
        'release_batch_id': _iso(row.get('release_batch_id')),
        'route_code': row.get('route_code') or '',
        'intent_rule_id': row.get('intent_rule_id'),
        'metric_refs': row.get('metric_refs') or [],
        'model': row.get('model') or '',
    }
    for key in ('case_status', 'case_title', 'case_owner_login', 'case_category',
                'case_published_at', 'case_due_at'):
        if key in row:
            out[key] = _iso(row.get(key)) if key.endswith('_at') else row.get(key)
    if redact_implicit and source == 'implicit':
        # 隐式事件对外只露去标识引用与粗粒度特征
        out['user_id'] = None
        out['user_login'] = ''
    return out


# ── 本人反馈 / 管理查询 ─────────────────────────────────────────────────

def list_mine(user, limit: int = 50, offset: int = 0) -> dict:
    uid, _login_name = FE.resolve_user(user)
    if not uid:
        raise FeedbackError(401, 'FEEDBACK_USER_REQUIRED', '需要登录身份')
    n = max(1, min(int(limit or 50), 200))
    off = max(0, int(offset or 0))
    with chat_engine.connect() as conn:
        events = conn.execute(text(
            'SELECT e.*, c.status AS case_status, c.title AS case_title, '
            'c.owner_login AS case_owner_login, c.category AS case_category, '
            'c.published_at AS case_published_at, c.due_at AS case_due_at '
            'FROM office.feedback_event e '
            'LEFT JOIN office.feedback_case c ON c.id = e.case_id '
            "WHERE e.user_id = :u AND e.source = 'explicit' "
            'ORDER BY e.id DESC LIMIT :n OFFSET :o'),
            {'u': uid, 'n': n, 'o': off}).mappings().all()
        cases = conn.execute(text(
            'SELECT * FROM office.feedback_case WHERE reporter_user_id = :u '
            'ORDER BY id DESC LIMIT :n OFFSET :o'),
            {'u': uid, 'n': n, 'o': off}).mappings().all()
        total_events = int(conn.execute(text(
            "SELECT count(*) FROM office.feedback_event WHERE user_id = :u "
            "AND source = 'explicit'"), {'u': uid}).scalar() or 0)
        total_cases = int(conn.execute(text(
            'SELECT count(*) FROM office.feedback_case WHERE reporter_user_id = :u'),
            {'u': uid}).scalar() or 0)
    return {
        'events': [fmt_event(r) for r in events],
        'cases': [fmt_case(r) for r in cases],
        'total': total_events,
        'cases_total': total_cases,
    }


def _owner_has_cases(conn, login: str) -> bool:
    if not login:
        return False
    return bool(conn.execute(text(
        'SELECT 1 FROM office.feedback_case WHERE owner_login = :l LIMIT 1'),
        {'l': login}).scalar())


def list_cases(user, *, status=None, owner_login=None, category=None, target=None,
               type_=None, overdue=None, q=None, date_from=None, date_to=None,
               limit: int = 50, offset: int = 0) -> dict:
    login = _login(user)
    mgr = _is_manager(user)
    where = ['1 = 1']
    params: dict = {}
    if status:
        where.append('status = :status')
        params['status'] = str(status).strip()
    if owner_login:
        where.append('owner_login = :owner')
        params['owner'] = str(owner_login).strip()
    if category:
        where.append('category = :category')
        params['category'] = str(category).strip()
    if target:
        where.append('target = :target')
        params['target'] = str(target).strip()
    if type_:
        where.append('type = :type')
        params['type'] = str(type_).strip()
    if overdue in (True, '1', 1, 'true', 'yes'):
        where.append("due_at < now() AND status NOT IN ('published', 'rejected')")
    if q:
        where.append('(title ILIKE :q OR detail ILIKE :q OR owner_login ILIKE :q '
                     'OR reporter_login ILIKE :q)')
        params['q'] = '%' + str(q).strip() + '%'
    dt_from = _parse_ts(date_from, 'from')
    dt_to = _parse_ts(date_to, 'to')
    if dt_from:
        where.append('created_at >= :dt_from')
        params['dt_from'] = dt_from
    if dt_to:
        where.append('created_at <= :dt_to')
        params['dt_to'] = dt_to
    n = max(1, min(int(limit or 50), 200))
    off = max(0, int(offset or 0))
    with chat_engine.connect() as conn:
        if not mgr:
            if not _owner_has_cases(conn, login):
                raise FeedbackError(403, 'CASE_FORBIDDEN',
                                    '没有权限查看反馈处理单（非管理员且名下无处理单）')
            where.append('owner_login = :force_owner')
            params['force_owner'] = login
        clause = ' AND '.join(where)
        total = int(conn.execute(text(
            'SELECT count(*) FROM office.feedback_case WHERE ' + clause),
            params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT * FROM office.feedback_case WHERE ' + clause +
            ' ORDER BY (status IN (\'published\', \'rejected\')) ASC, '
            'due_at ASC NULLS LAST, id DESC LIMIT :n OFFSET :o'),
            {**params, 'n': n, 'o': off}).mappings().all()
    return {'items': [fmt_case(r) for r in rows], 'total': total,
            'limit': n, 'offset': off}


def _load_case(conn, case_id: int):
    row = conn.execute(text('SELECT * FROM office.feedback_case WHERE id = :i'),
                       {'i': int(case_id)}).mappings().first()
    if not row:
        raise FeedbackError(404, 'CASE_NOT_FOUND', '没有这个处理单：%s' % case_id)
    return row


def _check_case_access(row, user, mgr: bool, login: str) -> None:
    if mgr:
        return
    if str(row.get('owner_login') or '') != login:
        raise FeedbackError(403, 'CASE_FORBIDDEN', '只能处理自己名下的处理单')


def _timeline(conn, case_id: int) -> list[dict]:
    rows = conn.execute(text(
        'SELECT id, actor_type, actor_name, action, detail, result, created_at '
        "FROM base.audit_log WHERE resource_type = 'feedback_case' "
        'AND resource_id = :i ORDER BY created_at ASC, id ASC'),
        {'i': int(case_id)}).mappings().all()
    return [{'id': int(r['id']), 'actor_name': r.get('actor_name') or '',
             'actor_type': r.get('actor_type') or '', 'action': r.get('action') or '',
             'detail': r.get('detail') or {}, 'result': r.get('result') or '',
             'created_at': _iso(r.get('created_at'))} for r in rows]


def get_case_detail(user, case_id: int) -> dict:
    login = _login(user)
    mgr = _is_manager(user)
    with chat_engine.connect() as conn:
        row = _load_case(conn, case_id)
        _check_case_access(row, user, mgr, login)
        events = conn.execute(text(
            'SELECT * FROM office.feedback_event WHERE case_id = :c ORDER BY id ASC'),
            {'c': int(case_id)}).mappings().all()
        timeline = _timeline(conn, case_id)
    return {
        'case': fmt_case(row),
        'events': [fmt_event(e, redact_implicit=True) for e in events],
        'timeline': timeline,
    }


# ── PATCH / 状态机 ──────────────────────────────────────────────────────

def _validate_case_fields(fields: dict) -> None:
    if 'category' in fields and fields['category'] is not None:
        if str(fields['category']) not in CASE_CATEGORIES:
            raise FeedbackError(400, 'CASE_BAD_CATEGORY',
                                '不支持的分类：%s' % fields['category'])
    if 'target' in fields and fields['target'] is not None:
        if str(fields['target']) not in CASE_TARGETS:
            raise FeedbackError(400, 'CASE_BAD_TARGET',
                                '不支持的去向：%s' % fields['target'])
    if 'priority' in fields and fields['priority'] is not None:
        if str(fields['priority']) not in CASE_PRIORITIES:
            raise FeedbackError(400, 'CASE_BAD_PRIORITY',
                                '不支持的优先级：%s' % fields['priority'])
    if 'status' in fields and fields['status'] is not None:
        if str(fields['status']) not in CASE_STATUSES:
            raise FeedbackError(400, 'CASE_BAD_STATUS',
                                '不支持的状态：%s' % fields['status'])
    if 'resolution' in fields and fields['resolution'] is not None:
        if not isinstance(fields['resolution'], (dict, str)):
            raise FeedbackError(400, 'CASE_BAD_RESOLUTION',
                                'resolution 必须是对象或文本')


def transition_case(user, case_id: int, to_status: str, note: str = '',
                    reject_reason: str = '', extra: dict | None = None) -> dict:
    fields = dict(extra or {})
    fields['status'] = to_status
    if note:
        fields['note'] = note
    if reject_reason:
        fields['reject_reason'] = reject_reason
    return patch_case(user, case_id, fields)


def patch_case(user, case_id: int, fields: dict) -> dict:
    """更新处理单；带 status 时按状态机校验迁移；写审计时间线。"""
    fields = fields if isinstance(fields, dict) else {}
    login = _login(user)
    mgr = _is_manager(user)
    _validate_case_fields(fields)
    updated = None
    status_from = ''
    status_to = ''
    changed: list[str] = []
    note = str(fields.get('note') or '')
    with chat_engine.begin() as conn:
        row = _load_case(conn, case_id)
        if not mgr and str(row.get('owner_login') or '') != login:
            raise FeedbackError(403, 'CASE_FORBIDDEN', '只能处理自己名下的处理单')
        status_from = str(row.get('status') or '')
        effective = {k: row.get(k) for k in (
            'category', 'target', 'priority', 'status', 'owner_login', 'owner_kind',
            'resolution', 'resolution_note', 'reject_reason', 'verified_by',
            'verified_at', 'published_by', 'published_at', 'first_triaged_at',
            'assigned_at', 'fixing_at', 'rejected_at', 'reopen_count')}
        # 字段更新
        if 'owner_login' in fields and fields['owner_login'] is not None:
            new_owner = str(fields['owner_login']).strip()
            if not mgr and new_owner != str(row.get('owner_login') or ''):
                raise FeedbackError(403, 'CASE_FORBIDDEN', '数据责任人不能改负责人')
            if new_owner != str(row.get('owner_login') or ''):
                effective['owner_login'] = new_owner
                changed.append('owner_login')
        if 'category' in fields and fields['category'] is not None:
            value = str(fields['category'])
            if value != str(row.get('category') or ''):
                effective['category'] = value
                changed.append('category')
        if 'target' in fields and fields['target'] is not None:
            value = str(fields['target'])
            if value != str(row.get('target') or ''):
                effective['target'] = value
                changed.append('target')
        if 'priority' in fields and fields['priority'] is not None:
            value = str(fields['priority'])
            if value != str(row.get('priority') or ''):
                effective['priority'] = value
                changed.append('priority')
        if 'resolution' in fields and fields['resolution'] is not None:
            value = fields['resolution']
            if isinstance(value, str):
                value = {'text': value}
            if value != (row.get('resolution') or {}):
                effective['resolution'] = value
                changed.append('resolution')
        if 'resolution_note' in fields and fields['resolution_note'] is not None:
            value = str(fields['resolution_note'])
            if value != str(row.get('resolution_note') or ''):
                effective['resolution_note'] = value
                changed.append('resolution_note')
        if 'reject_reason' in fields and fields['reject_reason'] is not None:
            value = str(fields['reject_reason'])
            if value != str(row.get('reject_reason') or ''):
                effective['reject_reason'] = value
                changed.append('reject_reason')

        status_to = str(fields.get('status') or '').strip() or status_from
        transition = status_to != status_from
        now = _now()
        if transition:
            if status_to not in TRANSITIONS.get(status_from, ()):
                raise FeedbackError(409, 'CASE_STATE',
                                    '不允许从 %s 迁到 %s' % (status_from, status_to))
            effective['status'] = status_to
            if status_to == 'triaged':
                if not str(effective.get('owner_login') or '').strip():
                    raise FeedbackError(400, 'CASE_OWNER_REQUIRED',
                                        '转 triaged 前需要 owner_login')
                if (not str(effective.get('category') or '')
                        or not str(effective.get('target') or '')):
                    raise FeedbackError(400, 'CASE_CLASSIFY_REQUIRED',
                                        '转 triaged 前需要 category 和 target')
                effective['first_triaged_at'] = now
            elif status_to == 'assigned':
                if not str(effective.get('owner_login') or '').strip():
                    raise FeedbackError(400, 'CASE_OWNER_REQUIRED',
                                        '转 assigned 前需要 owner_login')
                effective['assigned_at'] = now
            elif status_to == 'fixing':
                effective['fixing_at'] = now
                if status_from == 'published':
                    effective['reopen_count'] = int(row.get('reopen_count') or 0) + 1
            elif status_to == 'verified':
                effective['verified_by'] = login
                effective['verified_at'] = now
            elif status_to == 'published':
                effective['published_by'] = login
                effective['published_at'] = now
            elif status_to == 'rejected':
                reason = str(effective.get('reject_reason') or '').strip()
                if not reason:
                    raise FeedbackError(400, 'CASE_REJECT_REASON_REQUIRED',
                                        '驳回必须写 reject_reason')
                effective['rejected_at'] = now
            changed.append('status')
        elif 'status' in fields and fields.get('status') is not None:
            if str(fields['status']) != status_from:
                changed.append('status')
        if not changed and not note:
            return fmt_case(row)
        resolution = effective.get('resolution')
        if not isinstance(resolution, (dict, list)):
            resolution = {'text': str(resolution or '')}
        updated = conn.execute(text(
            'UPDATE office.feedback_case SET category = :category, target = :target, '
            'priority = :priority, status = :status, owner_login = :owner_login, '
            'resolution = CAST(:resolution AS jsonb), resolution_note = :resolution_note, '
            'reject_reason = :reject_reason, verified_by = :verified_by, '
            'verified_at = :verified_at, published_by = :published_by, '
            'published_at = :published_at, first_triaged_at = :first_triaged_at, '
            'assigned_at = :assigned_at, fixing_at = :fixing_at, rejected_at = :rejected_at, '
            'reopen_count = :reopen_count, updated_at = now() WHERE id = :i RETURNING *'),
            {'category': effective.get('category') or 'unclassified',
             'target': effective.get('target') or '',
             'priority': effective.get('priority') or 'normal',
             'status': effective.get('status') or status_from,
             'owner_login': effective.get('owner_login') or '',
             'resolution': _dumps(resolution),
             'resolution_note': effective.get('resolution_note') or '',
             'reject_reason': effective.get('reject_reason') or '',
             'verified_by': effective.get('verified_by') or '',
             'verified_at': effective.get('verified_at'),
             'published_by': effective.get('published_by') or '',
             'published_at': effective.get('published_at'),
             'first_triaged_at': effective.get('first_triaged_at'),
             'assigned_at': effective.get('assigned_at'),
             'fixing_at': effective.get('fixing_at'),
             'rejected_at': effective.get('rejected_at'),
             'reopen_count': int(effective.get('reopen_count') or 0),
             'i': int(case_id)}).mappings().first()

    if updated:
        detail = {
            'action': 'transition' if status_to != status_from else 'update',
            'from': status_from,
            'to': status_to or status_from,
            'note': note[:500],
            'actor': login,
            'changed': changed,
            'priority': updated.get('priority') or '',
            'category': updated.get('category') or '',
            'target': updated.get('target') or '',
            'owner_login': updated.get('owner_login') or '',
        }
        _audit('feedback.case', user, resource_type='feedback_case',
               resource_id=int(case_id), resource_name=updated.get('title') or '',
               detail=detail)
        if status_to != status_from and status_to in ('rejected', 'published'):
            try:
                from app.office import feedback_notify
                if status_to == 'rejected':
                    text_out = ('你反馈的问题（处理单 #%s）未采纳：%s。'
                                % (case_id, str(updated.get('reject_reason') or '')
                                   or '经审核不采纳'))
                else:
                    text_out = ('你反馈的问题（处理单 #%s）已发布：%s。'
                                % (case_id, updated.get('title') or '已修复'))
                feedback_notify.notify_case(int(case_id), text_out)
            except Exception as exc:                        # noqa: BLE001
                logger.warning('feedback case notify failed case=%s: %s', case_id, exc)
        return fmt_case(updated)
    return fmt_case(_load_case_from_db(case_id))


def _load_case_from_db(case_id: int):
    with chat_engine.connect() as conn:
        return _load_case(conn, case_id)
