# -*- coding: utf-8 -*-
"""纠错候选 office.correction_candidate（FB-02）。

生命周期：draft → submitted → approved / rejected；approved 后经 config_change 发布 → published；
目标版本变了 → 409 CORRECTION_STALE；审核默认四眼（FB_REQUIRE_FOUR_EYES=1，审核人≠提交人）。
- 可从 case 手动创建，也会在收到 correct_metric/correct_rule/correct_mapping/missing_doc
  反馈时自动生成 draft（由 feedback_cases 调 auto_create_for_event）。
- 各 target_type 的 before/base_version 自动从当前生效配置抓取（metric/rule/intent_rule/tool/
  prompt/doc/mapping），供发布前过期检测与回滚。
- 审核/发布写审计 `feedback.correction`。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os

from sqlalchemy import text

from app.core.database import chat_engine
from app.office import feedback_events as FE
from app.office.feedback_events import FeedbackError

logger = logging.getLogger(__name__)

TARGET_TYPES = ('metric', 'rule', 'mapping', 'synonym', 'intent_rule', 'prompt',
                'retrieval', 'tool', 'doc', 'role_template', 'config')
KINDS = ('', 'alias', 'synonym', 'formula', 'threshold', 'mapping', 'route', 'doc', 'prompt')
STATUSES = ('draft', 'submitted', 'reviewing', 'approved', 'rejected', 'published',
            'merged', 'superseded')
ADMIN_FUNCTION = 'office.admin.feedback'

_SIGNAL_TARGET = {
    'correct_metric': 'metric',
    'correct_rule': 'rule',
    'correct_mapping': 'mapping',
    'missing_doc': 'doc',
}
_DEFAULT_KIND = {
    'metric': 'formula', 'rule': 'threshold', 'mapping': 'mapping',
    'synonym': 'synonym', 'intent_rule': 'route', 'prompt': 'prompt', 'doc': 'doc',
}


def _dumps(value) -> str:
    return json.dumps(FE.jsonable(value if value is not None else {}),
                      ensure_ascii=False, default=str)


def _iso(v):
    return FE.iso(v)


def _four_eyes() -> bool:
    return str(os.getenv('FB_REQUIRE_FOUR_EYES', '1')).strip().lower() not in (
        '0', 'false', 'no', 'off')


def _is_admin(user) -> bool:
    try:
        from app.office import policy
        return bool(policy.function_allowed(user, ADMIN_FUNCTION))
    except Exception as exc:                                # noqa: BLE001
        logger.warning('correction function check failed: %s', exc)
        return False


def _require_admin(user):
    if not _is_admin(user):
        raise FeedbackError(403, 'FUNCTION_FORBIDDEN',
                            '缺少功能权限：%s' % ADMIN_FUNCTION)


def _login(user) -> str:
    return FE._login_of(user)


def _load_case(conn, case_id: int):
    return conn.execute(text('SELECT * FROM office.feedback_case WHERE id = :i'),
                        {'i': int(case_id)}).mappings().first()


def _check_case_access(case_row, user):
    mgr = _is_admin(user)
    if not mgr and _login(user) != str(case_row.get('owner_login') or ''):
        raise FeedbackError(403, 'CASE_FORBIDDEN', '只能处理自己名下的处理单')
    return mgr


def _load_correction(conn, correction_id: int, *, for_update: bool = False):
    sql = 'SELECT * FROM office.correction_candidate WHERE id = :i'
    if for_update:
        sql += ' FOR UPDATE'
    return conn.execute(text(sql), {'i': int(correction_id)}).mappings().first()


def _fmt(row) -> dict:
    if not row:
        return {}
    out = dict(row)
    for key in ('created_at', 'updated_at', 'reviewed_at'):
        out[key] = _iso(out.get(key))
    return out


# ── 当前值抓取（before/base_version） ───────────────────────────────────

def _metric_current(conn, target_id=None, target_code=''):
    if target_id:
        d = conn.execute(text('SELECT * FROM office.metric_def WHERE id = :i'),
                         {'i': int(target_id)}).mappings().first()
    elif target_code:
        d = conn.execute(text('SELECT * FROM office.metric_def WHERE code = :c'),
                         {'c': str(target_code)}).mappings().first()
    else:
        return None, None
    if not d:
        return None, None
    v = None
    if d.get('current_version_id'):
        v = conn.execute(text('SELECT * FROM office.metric_version WHERE id = :i'),
                         {'i': int(d['current_version_id'])}).mappings().first()
    if not v:
        v = conn.execute(text(
            'SELECT * FROM office.metric_version WHERE metric_id = :m '
            "ORDER BY (status = 'published') DESC, version_no DESC LIMIT 1"),
            {'m': int(d['id'])}).mappings().first()
    return d, v


def _rule_current(conn, target_id=None, target_code=''):
    if target_id:
        d = conn.execute(text('SELECT * FROM office.rule_def WHERE id = :i'),
                         {'i': int(target_id)}).mappings().first()
    elif target_code:
        d = conn.execute(text('SELECT * FROM office.rule_def WHERE code = :c'),
                         {'c': str(target_code)}).mappings().first()
    else:
        return None, None
    if not d:
        return None, None
    v = None
    if d.get('current_version_id'):
        v = conn.execute(text('SELECT * FROM office.rule_version WHERE id = :i'),
                         {'i': int(d['current_version_id'])}).mappings().first()
    if not v:
        v = conn.execute(text(
            'SELECT * FROM office.rule_version WHERE rule_id = :r '
            "ORDER BY (status = 'published') DESC, version_no DESC LIMIT 1"),
            {'r': int(d['id'])}).mappings().first()
    return d, v


def capture_target(conn, target_type: str, target_code: str = '', target_id=None,
                   after: dict | None = None) -> dict:
    """抓当前生效目标（before/base_version/target_code/id）；抓不到返回空 before。"""
    after = after if isinstance(after, dict) else {}
    tt = str(target_type or '').strip()
    code = str(target_code or '').strip()
    tid = None
    try:
        tid = int(target_id) if target_id not in (None, '') else None
    except (TypeError, ValueError):
        tid = None
    out = {'before': {}, 'base_version': '', 'target_id': tid, 'target_code': code}
    if tid is None:
        for key in ('target_id', 'document_id', 'doc_id', 'tool_id', 'rule_id',
                    'metric_id', 'prompt_key'):
            if after.get(key) not in (None, ''):
                try:
                    tid = int(after[key])
                except (TypeError, ValueError):
                    tid = None
                if tid:
                    break
    if not code:
        for key in ('code', 'action_id', 'key', 'metric_code', 'rule_code'):
            if after.get(key) not in (None, ''):
                code = str(after[key]).strip()
                break
    if tt in ('metric', 'rule'):
        d, v = (_metric_current(conn, tid, code) if tt == 'metric'
                else _rule_current(conn, tid, code))
        if d and v:
            out['before'] = {'def': dict(d), 'version': dict(v)}
            out['base_version'] = str(v.get('version_no') or '')
            out['target_id'] = int(d['id'])
            out['target_code'] = str(d.get('code') or code)
    elif tt in ('mapping', 'synonym'):
        if tid:
            rows = conn.execute(text('SELECT * FROM office.ds_object_map WHERE id = :i'),
                                {'i': tid}).mappings().all()
        elif code:
            rows = conn.execute(text(
                'SELECT * FROM office.ds_object_map WHERE effective_to IS NULL '
                'AND (source_value = :v OR canonical_key = :v) ORDER BY id'),
                {'v': code}).mappings().all()
        else:
            rows = []
        if rows:
            out['before'] = {'maps': [dict(r) for r in rows]}
            out['target_id'] = int(rows[0]['id'])
            if not code:
                out['target_code'] = str(rows[0].get('source_value') or '')
    elif tt == 'intent_rule':
        row = (conn.execute(text('SELECT * FROM office.intent_rule WHERE id = :i'),
                            {'i': tid}).mappings().first() if tid else None)
        if not row and code:
            row = conn.execute(text('SELECT * FROM office.intent_rule WHERE code = :c'),
                               {'c': code}).mappings().first()
        if row:
            out['before'] = dict(row)
            out['base_version'] = str(row.get('version_no') or '')
            out['target_id'] = int(row['id'])
            out['target_code'] = str(row.get('code') or code)
    elif tt == 'tool':
        row = (conn.execute(text('SELECT * FROM office.tool_def WHERE id = :i'),
                            {'i': tid}).mappings().first() if tid else None)
        if not row and code:
            row = conn.execute(text('SELECT * FROM office.tool_def WHERE action_id = :a'),
                               {'a': code}).mappings().first()
        if row:
            out['before'] = dict(row)
            out['base_version'] = str(row.get('version_no') or '')
            out['target_id'] = int(row['id'])
            out['target_code'] = str(row.get('action_id') or code)
    elif tt == 'prompt':
        key = code or str(after.get('key') or after.get('prompt_key') or '').strip()
        row = conn.execute(text('SELECT * FROM cfg.prompt_text WHERE k = :k'),
                           {'k': key}).mappings().first() if key else None
        out['before'] = dict(row) if row else {'k': key, 'body': '', 'version_no': 0}
        out['base_version'] = str((row or {}).get('version_no') or 0)
        out['target_code'] = key
    elif tt == 'doc':
        row = (conn.execute(text('SELECT * FROM kb.document WHERE id = :i'),
                            {'i': tid}).mappings().first() if tid else None)
        if not row and code.isdigit():
            row = conn.execute(text('SELECT * FROM kb.document WHERE id = :i'),
                               {'i': int(code)}).mappings().first()
        if row:
            out['before'] = dict(row)
            out['base_version'] = str(row.get('version_no') or '')
            out['target_id'] = int(row['id'])
            out['target_code'] = str(row['id'])
    return out


def current_version_of(conn, target_type: str, target_code: str = '',
                       target_id=None) -> str:
    """当前生效版本号（用于发布前 stale 校验）；无版本概念的返回 ''。"""
    cap = capture_target(conn, target_type, target_code, target_id, {})
    return str(cap.get('base_version') or '')


# ── 候选读写 ────────────────────────────────────────────────────────────

def _insert_candidate(conn, *, case_id: int, event_id=None, target_type: str,
                      target_code: str, target_id=None, kind: str,
                      base_version: str, before: dict, after: dict,
                      current_value: dict, proposed_value: dict,
                      evidence: dict, proposed_by: str) -> dict:
    diff_hash = hashlib.sha256(
        _dumps({'before': before, 'after': after}).encode('utf-8')).hexdigest()
    return conn.execute(text(
        'INSERT INTO office.correction_candidate '
        '(case_id, event_id, kind, target_type, target_id, target_code, base_version, '
        ' current_value, proposed_value, before_snapshot, after_snapshot, diff_hash, '
        ' evidence, status, proposed_by, created_at, updated_at) '
        "VALUES (:c, :e, :k, :tt, :tid, :tc, :bv, CAST(:cur AS jsonb), "
        " CAST(:prop AS jsonb), CAST(:bef AS jsonb), CAST(:aft AS jsonb), :dh, "
        " CAST(:ev AS jsonb), 'draft', :by, now(), now()) RETURNING *"),
        {'c': int(case_id), 'e': event_id, 'k': kind or '', 'tt': target_type,
         'tid': target_id, 'tc': str(target_code or '')[:128], 'bv': base_version or '',
         'cur': _dumps(current_value), 'prop': _dumps(proposed_value),
         'bef': _dumps(before), 'aft': _dumps(after), 'dh': diff_hash,
         'ev': _dumps(evidence), 'by': proposed_by or ''}).mappings().first()


def create_correction(user, case_id: int, body: dict) -> dict:
    """从 feedback_case 手动建一条纠错候选（draft）。"""
    body = body if isinstance(body, dict) else {}
    login = _login(user)
    mgr = _is_admin(user)
    with chat_engine.begin() as conn:
        case = _load_case(conn, case_id)
        if not case:
            raise FeedbackError(404, 'CASE_NOT_FOUND', '没有这个处理单：%s' % case_id)
        if not mgr and login != str(case.get('owner_login') or ''):
            raise FeedbackError(403, 'CASE_FORBIDDEN', '只能处理自己名下的处理单')
        target_type = str(body.get('target_type') or '').strip()
        if target_type not in TARGET_TYPES:
            raise FeedbackError(400, 'CORRECTION_BAD_TARGET',
                                '不支持的 target_type：%s' % body.get('target_type'))
        after = body.get('after_snapshot')
        if after is None:
            after = body.get('proposed_value')
        if after is None:
            after = {}
        if not isinstance(after, dict):
            raise FeedbackError(400, 'CORRECTION_BAD_AFTER', 'after_snapshot/proposed_value 必须是对象')
        cap = capture_target(conn, target_type, body.get('target_code') or '',
                             body.get('target_id'), after)
        kind = str(body.get('kind') or _DEFAULT_KIND.get(target_type, '')).strip()
        if kind not in KINDS:
            raise FeedbackError(400, 'CORRECTION_BAD_KIND', '不支持的 kind：%s' % kind)
        base_version = str(body.get('base_version') if body.get('base_version') is not None
                           else cap.get('base_version') or '')
        before = body.get('before_snapshot')
        if not isinstance(before, dict) or not before:
            before = cap.get('before') or {}
        current_value = body.get('current_value')
        if not isinstance(current_value, dict) or not current_value:
            current_value = before
        proposed_value = body.get('proposed_value')
        if not isinstance(proposed_value, dict) or not proposed_value:
            proposed_value = after
        evidence = body.get('evidence')
        if not isinstance(evidence, dict) or not evidence:
            evidence = {'case_id': int(case_id), 'event_id': case.get('event_id'),
                        'event_ids': list(case.get('source_event_ids') or [])}
        target_code = str(body.get('target_code') or cap.get('target_code') or '')
        target_id = body.get('target_id') if body.get('target_id') is not None else cap.get('target_id')
        row = _insert_candidate(
            conn, case_id=int(case_id), event_id=case.get('event_id'),
            target_type=target_type, target_code=target_code, target_id=target_id,
            kind=kind, base_version=base_version, before=before, after=after,
            current_value=current_value, proposed_value=proposed_value,
            evidence=evidence, proposed_by=login)
        _upsert_eval(conn, case_id, int(row['id']), login)
    _audit(user, 'feedback.correction', int(row['id']), 'create',
           {'case_id': int(case_id), 'target_type': target_type,
            'target_code': row.get('target_code'), 'base_version': base_version,
            'diff_hash': row.get('diff_hash'), 'status': 'draft', 'proposed_by': login})
    return _fmt(row)


def auto_create_for_event(conn, case_row, event_row, signal_type: str, payload: dict,
                          actor_login: str) -> int:
    """由纠错类反馈自动生成 draft 候选（在 feedback_cases 的事务里调用）；返回候选 id 或 0。"""
    target_type = _SIGNAL_TARGET.get(str(signal_type or ''))
    if not target_type:
        return 0
    payload = payload if isinstance(payload, dict) else {}
    target = payload.get('target') if isinstance(payload.get('target'), dict) else {}
    if target_type == 'metric':
        code = str(target.get('metric_code') or payload.get('metric_code') or '').strip()
    elif target_type == 'rule':
        code = str(target.get('rule_code') or payload.get('rule_code') or '').strip()
    elif target_type == 'mapping':
        code = str(target.get('term') or target.get('source_value') or
                   payload.get('term') or '').strip()
    else:  # doc
        code = str(target.get('doc_id') or target.get('doc_name') or
                   payload.get('doc_id') or '').strip()
    after = {}
    if payload.get('expected'):
        after['expected_answer'] = payload.get('expected')
    if payload.get('corrected_answer'):
        after['corrected_answer'] = payload.get('corrected_answer')
    if payload.get('note'):
        after['change_note'] = str(payload.get('note'))[:500]
    if target:
        after['target'] = target
    cap = capture_target(conn, target_type, code, target.get('id') if isinstance(target, dict) else None,
                         after)
    kind = _DEFAULT_KIND.get(target_type, '')
    evidence = {'case_id': int(case_row['id']), 'event_id': int(event_row['id']),
                'event_ids': [int(event_row['id'])], 'signal_type': signal_type}
    row = _insert_candidate(
        conn, case_id=int(case_row['id']), event_id=int(event_row['id']),
        target_type=target_type, target_code=cap.get('target_code') or code,
        target_id=cap.get('target_id'), kind=kind,
        base_version=str(cap.get('base_version') or ''), before=cap.get('before') or {},
        after=after, current_value=cap.get('before') or {}, proposed_value=after,
        evidence=evidence, proposed_by=actor_login or 'system')
    cid = int(row['id'])
    _upsert_eval(conn, int(case_row['id']), cid, actor_login or 'system')
    return cid


def _upsert_eval(conn, case_id: int, correction_id: int, actor: str) -> None:
    try:
        from app.office import eval_cases
        eval_cases.upsert_for_case(conn, case_id, correction_id=correction_id,
                                   actor=actor)
    except Exception as exc:                                # noqa: BLE001
        logger.warning('correction eval_case upsert failed case=%s: %s', case_id, exc)


def list_corrections_for_case(user, case_id: int) -> dict:
    mgr = _is_admin(user)
    with chat_engine.connect() as conn:
        case = _load_case(conn, case_id)
        if not case:
            raise FeedbackError(404, 'CASE_NOT_FOUND', '没有这个处理单：%s' % case_id)
        if not mgr and _login(user) != str(case.get('owner_login') or ''):
            raise FeedbackError(403, 'CASE_FORBIDDEN', '只能处理自己名下的处理单')
        rows = conn.execute(text(
            'SELECT * FROM office.correction_candidate WHERE case_id = :c ORDER BY id'),
            {'c': int(case_id)}).mappings().all()
    return {'items': [_fmt(r) for r in rows], 'total': len(rows)}


def get_correction(user, correction_id: int) -> dict:
    mgr = _is_admin(user)
    with chat_engine.connect() as conn:
        row = _load_correction(conn, correction_id)
        if not row:
            raise FeedbackError(404, 'CORRECTION_NOT_FOUND',
                                '没有这条纠错候选：%s' % correction_id)
        case = _load_case(conn, int(row['case_id']))
        if not mgr and _login(user) != str((case or {}).get('owner_login') or ''):
            raise FeedbackError(403, 'CASE_FORBIDDEN', '只能处理自己名下的处理单')
    return _fmt(row)


def patch_correction(user, correction_id: int, body: dict) -> dict:
    body = body if isinstance(body, dict) else {}
    login = _login(user)
    mgr = _is_admin(user)
    with chat_engine.begin() as conn:
        row = _load_correction(conn, correction_id, for_update=True)
        if not row:
            raise FeedbackError(404, 'CORRECTION_NOT_FOUND',
                                '没有这条纠错候选：%s' % correction_id)
        case = _load_case(conn, int(row['case_id']))
        is_owner = login == str((case or {}).get('owner_login') or '')
        if not (mgr or is_owner or login == str(row.get('proposed_by') or '')):
            raise FeedbackError(403, 'CASE_FORBIDDEN', '只能处理自己名下的处理单')
        if str(row.get('status') or '') not in ('draft', 'submitted'):
            raise FeedbackError(409, 'CORRECTION_STATE',
                                '当前状态不能修改：%s' % row.get('status'))
        after = body.get('after_snapshot')
        if after is None and body.get('proposed_value') is not None:
            after = body.get('proposed_value')
        if after is not None and not isinstance(after, dict):
            raise FeedbackError(400, 'CORRECTION_BAD_AFTER', 'after_snapshot 必须是对象')
        kind = body.get('kind')
        if kind is not None and str(kind) not in KINDS:
            raise FeedbackError(400, 'CORRECTION_BAD_KIND', '不支持的 kind：%s' % kind)
        new_after = after if isinstance(after, dict) else dict(row.get('after_snapshot') or {})
        new_before = body.get('before_snapshot')
        if not isinstance(new_before, dict) or not new_before:
            new_before = dict(row.get('before_snapshot') or {})
        new_prop = (body.get('proposed_value') if isinstance(body.get('proposed_value'), dict)
                    else new_after)
        base_version = str(body.get('base_version') if body.get('base_version') is not None
                           else row.get('base_version') or '')
        target_code = str(body.get('target_code') if body.get('target_code') is not None
                          else row.get('target_code') or '')
        target_id = body.get('target_id') if body.get('target_id') is not None else row.get('target_id')
        evidence = body.get('evidence') if isinstance(body.get('evidence'), dict) else dict(
            row.get('evidence') or {})
        diff_hash = hashlib.sha256(
            _dumps({'before': new_before, 'after': new_after}).encode('utf-8')).hexdigest()
        updated = conn.execute(text(
            'UPDATE office.correction_candidate SET kind = :k, target_code = :tc, '
            'target_id = :tid, base_version = :bv, before_snapshot = CAST(:bef AS jsonb), '
            'after_snapshot = CAST(:aft AS jsonb), current_value = CAST(:cur AS jsonb), '
            'proposed_value = CAST(:prop AS jsonb), evidence = CAST(:ev AS jsonb), '
            'diff_hash = :dh, updated_at = now() WHERE id = :i RETURNING *'),
            {'k': str(kind) if kind is not None else (row.get('kind') or ''),
             'tc': target_code[:128], 'tid': target_id, 'bv': base_version,
             'bef': _dumps(new_before), 'aft': _dumps(new_after),
             'cur': _dumps(new_before), 'prop': _dumps(new_prop), 'ev': _dumps(evidence),
             'dh': diff_hash, 'i': int(correction_id)}).mappings().first()
        _upsert_eval(conn, int(row['case_id']), int(correction_id), login)
    _audit(user, 'feedback.correction', correction_id, 'update',
           {'case_id': int(row['case_id']), 'target_type': row.get('target_type'),
            'target_code': target_code, 'base_version': base_version,
            'diff_hash': diff_hash, 'status': row.get('status')})
    return _fmt(updated)


def submit_correction(user, correction_id: int) -> dict:
    login = _login(user)
    mgr = _is_admin(user)
    with chat_engine.begin() as conn:
        row = _load_correction(conn, correction_id, for_update=True)
        if not row:
            raise FeedbackError(404, 'CORRECTION_NOT_FOUND',
                                '没有这条纠错候选：%s' % correction_id)
        case = _load_case(conn, int(row['case_id']))
        if not (mgr or login == str(row.get('proposed_by') or '')
                or login == str((case or {}).get('owner_login') or '')):
            raise FeedbackError(403, 'CASE_FORBIDDEN', '只能提交自己的候选')
        if str(row.get('status') or '') != 'draft':
            raise FeedbackError(409, 'CORRECTION_STATE',
                                '只有 draft 可以提交（当前：%s）' % row.get('status'))
        if not str(row.get('target_type') or ''):
            raise FeedbackError(400, 'CORRECTION_BAD_TARGET', '缺少 target_type')
        updated = conn.execute(text(
            "UPDATE office.correction_candidate SET status = 'submitted', "
            'updated_at = now() WHERE id = :i RETURNING *'),
            {'i': int(correction_id)}).mappings().first()
    _audit(user, 'feedback.correction', correction_id, 'submit',
           {'case_id': int(row['case_id']), 'target_type': row.get('target_type'),
            'target_code': row.get('target_code'), 'base_version': row.get('base_version'),
            'diff_hash': row.get('diff_hash'), 'status': 'submitted'})
    return _fmt(updated)


def review_correction(user, correction_id: int, decision: str = '',
                      note: str = '', merged_into=None) -> dict:
    _require_admin(user)
    login = _login(user)
    dec = str(decision or '').strip().lower()
    if dec in ('approve', 'approved', 'pass', 'ok'):
        dec = 'approve'
    elif dec in ('reject', 'rejected'):
        dec = 'reject'
    else:
        raise FeedbackError(400, 'CORRECTION_BAD_DECISION',
                            'decision 只能是 approve/reject')
    with chat_engine.begin() as conn:
        row = _load_correction(conn, correction_id, for_update=True)
        if not row:
            raise FeedbackError(404, 'CORRECTION_NOT_FOUND',
                                '没有这条纠错候选：%s' % correction_id)
        if str(row.get('status') or '') not in ('submitted', 'reviewing'):
            raise FeedbackError(409, 'CORRECTION_STATE',
                                '只有 submitted 可以审核（当前：%s）' % row.get('status'))
        if _four_eyes() and login and login == str(row.get('proposed_by') or ''):
            raise FeedbackError(403, 'CORRECTION_FOUR_EYES',
                                '提交人不能审核自己的候选（四眼要求）')
        new_status = 'approved' if dec == 'approve' else 'rejected'
        updated = conn.execute(text(
            'UPDATE office.correction_candidate SET status = :s, reviewed_by = :by, '
            'reviewed_at = now(), review_note = :note, updated_at = now() '
            'WHERE id = :i RETURNING *'),
            {'s': new_status, 'by': login, 'note': str(note or '')[:1000],
             'i': int(correction_id)}).mappings().first()
    _audit(user, 'feedback.correction', correction_id, 'review',
           {'case_id': int(row['case_id']), 'target_type': row.get('target_type'),
            'target_code': row.get('target_code'), 'base_version': row.get('base_version'),
            'diff_hash': row.get('diff_hash'), 'reviewed_by': login,
            'decision': dec, 'note': str(note or '')[:500], 'status': new_status})
    if new_status == 'rejected':
        try:
            from app.office import feedback_notify
            feedback_notify.notify_case(
                int(row['case_id']),
                '你反馈的问题（处理单 #%s）的修改未通过审核：%s。'
                % (row['case_id'], str(note or '未采纳')[:200]))
        except Exception as exc:                            # noqa: BLE001
            logger.warning('correction reject notify failed case=%s: %s', row['case_id'], exc)
    return _fmt(updated)


def publish_correction(user, correction_id: int, body: dict | None = None) -> dict:
    """一键：approved 候选 → config_change（draft→evaluated→approved→published）。"""
    _require_admin(user)
    body = body if isinstance(body, dict) else {}
    with chat_engine.connect() as conn:
        row = _load_correction(conn, correction_id)
        if not row:
            raise FeedbackError(404, 'CORRECTION_NOT_FOUND',
                                '没有这条纠错候选：%s' % correction_id)
    if str(row.get('status') or '') != 'approved':
        raise FeedbackError(409, 'CORRECTION_STATE',
                            '只有 approved 候选可以发布（当前：%s）' % row.get('status'))
    from app.office import config_change as cc
    change_id = cc.create_change(user, {
        'correction_id': int(correction_id), 'case_id': row.get('case_id'),
        'summary': body.get('summary') or ('发布纠错候选 #%d' % correction_id),
        'reason': body.get('reason') or str(row.get('review_note') or ''),
        'effective': body.get('effective') or 'next_request',
    })
    eval_body = {}
    for key in ('eval_run_id', 'eval_result', 'passed'):
        if body.get(key) is not None:
            eval_body[key] = body[key]
    cc.evaluate_change(user, change_id, eval_body)
    cc.approve_change(user, change_id, {})
    result = cc.publish_change(user, change_id, {})
    return {'ok': True, 'correction_id': int(correction_id), 'config_change_id': change_id,
            **result}


# ── 审计 ────────────────────────────────────────────────────────────────

def _audit(user, action: str, correction_id: int, op: str, detail: dict) -> None:
    try:
        from app.core.database import SessionLocal
        from app.services import audit as audit_svc

        db = SessionLocal()
        try:
            d = {'correction_id': int(correction_id), 'action': op,
                 'actor': _login(user)}
            d.update(detail or {})
            audit_svc.log_action(
                db, actor=FE.as_actor(user), action=action,
                resource_type='office_correction_candidate',
                resource_id=int(correction_id),
                resource_name=str((detail or {}).get('target_code') or '')[:250],
                detail=d, result='success', commit=True)
        finally:
            db.close()
    except Exception as exc:                                # noqa: BLE001
        logger.warning('correction audit failed (%s): %s', action, exc)
