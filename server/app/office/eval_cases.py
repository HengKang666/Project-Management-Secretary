# -*- coding: utf-8 -*-
"""评测题沉淀（FB-02）：真实纠错/差评 → office.eval_case（供 EVAL-01 入 suite 跑回归）。

- 每题带 question（取反馈事件里的用户原话）、expect（判据）、context（route/model/工具/版本）、
  来源 case/event/correction。
- 不编期望答案：纠错有 after_snapshot 就抽取已知判据字段；没有就标 judge='human'，留给人工补。
- 同一 case 的差评题只有一条；后续生成纠错候选时把 correction_id/expect 补到同一题上。
"""
from __future__ import annotations

import json
import logging

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.database import chat_engine
from app.office.feedback_events import FeedbackError

logger = logging.getLogger(__name__)

STATUSES = ('new', 'approved', 'in_suite', 'retired', 'rejected')
_CLS_CATEGORY = {
    'metric_correction': 'data_query',
    'mapping_correction': 'data_query',
    'config_gap': 'data_query',
    'rule_correction': 'prescreen',
    'missing_doc': 'kb',
    'answer_quality': 'data_query',
    'tool_issue': 'action',
    'experience_standard': 'safety',
    'intent_rule_correction': 'route',
}


def _dumps(value) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


def _context_from_snapshot(snap) -> dict:
    snap = snap if isinstance(snap, dict) else {}
    out = {}
    for key in ('route', 'route_code', 'module', 'model', 'tool_names',
                'tool_failures', 'config_version', 'version_captured'):
        if snap.get(key) not in (None, '', []):
            out[key] = snap.get(key)
    return out


def _expect_for_correction(correction) -> dict:
    after = correction.get('after_snapshot') or correction.get('proposed_value') or {}
    if isinstance(after, str):
        try:
            after = json.loads(after)
        except (ValueError, TypeError):
            after = {'expected_answer': after}
    if not isinstance(after, dict):
        after = {}
    exp = {}
    for key in ('must_contain', 'must_not', 'expected_answer', 'expect_metric',
                'expect_citation', 'judge'):
        if after.get(key) not in (None, '', []):
            exp[key] = after[key]
    if not exp:
        exp = {'judge': 'human',
               'note': '纠错候选未写可机判期望，需人工补期望答案'}
    if 'judge' not in exp:
        if exp.get('must_contain') or exp.get('must_not') or exp.get('expect_metric'):
            exp['judge'] = 'substring' if exp.get('must_contain') else 'metric'
        else:
            exp['judge'] = 'human'
    return exp


def upsert_for_case(conn, case_id: int, *, correction_id: int | None = None,
                    actor: str = 'system', question: str | None = None,
                    expect: dict | None = None, category: str | None = None,
                    context: dict | None = None) -> int:
    """在给定连接/事务里为反馈处理单生成或补全一条 eval_case；返回 id（0=跳过）。"""
    case = conn.execute(text('SELECT * FROM office.feedback_case WHERE id = :i'),
                        {'i': int(case_id)}).mappings().first()
    if not case:
        return 0
    event = None
    if case.get('event_id'):
        event = conn.execute(text('SELECT * FROM office.feedback_event WHERE id = :i'),
                             {'i': int(case['event_id'])}).mappings().first()
    if not event:
        event = conn.execute(text(
            'SELECT * FROM office.feedback_event WHERE case_id = :c '
            'ORDER BY id ASC LIMIT 1'), {'c': int(case_id)}).mappings().first()
    snap = (event.get('answer_snapshot') if event else None) or {}
    q = (question or (event.get('query_text') if event else '') or
         (snap.get('query_text') if isinstance(snap, dict) else '') or '').strip()
    if not q:
        return 0
    correction = None
    if correction_id:
        correction = conn.execute(text(
            'SELECT * FROM office.correction_candidate WHERE id = :i'),
            {'i': int(correction_id)}).mappings().first()
    exp = expect if isinstance(expect, dict) and expect else (
        _expect_for_correction(correction) if correction
        else {'judge': 'human', 'note': (case.get('detail') or '')[:500]})
    if 'judge' not in exp:
        exp = {**exp, 'judge': 'human'}
    ctx = dict(_context_from_snapshot(snap))
    if context:
        ctx.update(context)
    ctx.update({
        'feedback_case_id': int(case_id),
        'signal_type': (event.get('signal_type') if event else '') or '',
        'query_hash': (event.get('query_hash') if event else '') or '',
        'source_route': ctx.get('route') or '',
    })
    cat = category or _CLS_CATEGORY.get(str(case.get('category') or ''), 'data_query')
    cat = str(cat)[:16]
    owner = str(case.get('owner_login') or '')

    existing = None
    if correction_id:
        existing = conn.execute(text(
            'SELECT * FROM office.eval_case WHERE case_id = :c AND correction_id = :r '
            'ORDER BY id LIMIT 1'), {'c': int(case_id), 'r': int(correction_id)}).mappings().first()
        if not existing:
            existing = conn.execute(text(
                'SELECT * FROM office.eval_case WHERE case_id = :c AND correction_id IS NULL '
                'ORDER BY id LIMIT 1'), {'c': int(case_id)}).mappings().first()
    else:
        existing = conn.execute(text(
            'SELECT * FROM office.eval_case WHERE case_id = :c AND correction_id IS NULL '
            'ORDER BY id LIMIT 1'), {'c': int(case_id)}).mappings().first()
    if existing:
        row = conn.execute(text(
            'UPDATE office.eval_case SET correction_id = COALESCE(:r, correction_id), '
            'event_id = COALESCE(:e, event_id), category = :cat, question = :q, '
            'expect = CAST(:exp AS jsonb), expected = CAST(:exp AS jsonb), '
            'context = CAST(:ctx AS jsonb), owner_login = :o, updated_at = now() '
            'WHERE id = :i RETURNING id'),
            {'r': correction_id, 'e': case.get('event_id'), 'cat': cat, 'q': q[:2000],
             'exp': _dumps(exp), 'ctx': _dumps(ctx), 'o': owner,
             'i': int(existing['id'])}).mappings().first()
        return int(row['id']) if row else int(existing['id'])
    try:
        row = conn.execute(text(
            'INSERT INTO office.eval_case '
            '(source_feedback_case_id, case_id, event_id, correction_id, category, cls, '
            ' question, expected, expect, context, rubric, difficulty, enabled, status, '
            ' owner_login, note, created_by, created_at, updated_at) '
            "VALUES (:c, :c, :e, :r, :cat, '反馈', :q, CAST(:exp AS jsonb), "
            " CAST(:exp AS jsonb), CAST(:ctx AS jsonb), '', '', true, 'new', :o, '', "
            ' :by, now(), now()) RETURNING id'),
            {'c': int(case_id), 'e': case.get('event_id'), 'r': correction_id,
             'cat': cat, 'q': q[:2000], 'exp': _dumps(exp), 'ctx': _dumps(ctx),
             'o': owner, 'by': str(actor or 'system')[:64]}).mappings().first()
        return int(row['id']) if row else 0
    except IntegrityError as exc:
        logger.warning('eval_case insert conflict case=%s: %s', case_id, exc)
        row = conn.execute(text(
            'SELECT id FROM office.eval_case WHERE case_id = :c ORDER BY id LIMIT 1'),
            {'c': int(case_id)}).first()
        return int(row[0]) if row else 0


def _fmt(row) -> dict:
    if not row:
        return {}
    out = dict(row)
    for key in ('created_at', 'updated_at'):
        v = out.get(key)
        out[key] = v.isoformat() if hasattr(v, 'isoformat') else v
    return out


ADMIN_EVAL = 'office.admin.eval'
ADMIN_FEEDBACK = 'office.admin.feedback'


def _allowed(user, code: str) -> bool:
    try:
        from app.office import policy
        return bool(policy.function_allowed(user, code))
    except Exception:                                       # noqa: BLE001
        return False


def _require_eval(user) -> None:
    if not _allowed(user, ADMIN_EVAL):
        raise FeedbackError(403, 'FUNCTION_FORBIDDEN',
                            '缺少功能权限：%s' % ADMIN_EVAL)


def create_manual(user, case_id: int, body: dict | None = None) -> dict:
    """owner/管理员从处理单手工建（或补全）评测题。"""
    body = body if isinstance(body, dict) else {}
    login = str(getattr(user, 'username', '') or '')
    mgr = _allowed(user, ADMIN_EVAL) or _allowed(user, ADMIN_FEEDBACK)
    with chat_engine.begin() as conn:
        case = conn.execute(text('SELECT * FROM office.feedback_case WHERE id = :i'),
                            {'i': int(case_id)}).mappings().first()
        if not case:
            raise FeedbackError(404, 'CASE_NOT_FOUND', '没有这个处理单：%s' % case_id)
        if not mgr and login != str(case.get('owner_login') or ''):
            raise FeedbackError(403, 'CASE_FORBIDDEN', '只能处理自己名下的处理单')
        correction_id = body.get('correction_id')
        try:
            correction_id = int(correction_id) if correction_id not in (None, '') else None
        except (TypeError, ValueError):
            correction_id = None
        expect = body.get('expect') if isinstance(body.get('expect'), dict) else None
        context = body.get('context') if isinstance(body.get('context'), dict) else None
        eid = upsert_for_case(conn, int(case_id), correction_id=correction_id,
                              actor=login or 'system',
                              question=body.get('question'),
                              expect=expect, category=body.get('category'),
                              context=context)
        if not eid:
            raise FeedbackError(400, 'EVAL_CASE_QUESTION_REQUIRED',
                                '处理单没有用户原话，需要 body.question')
        row = conn.execute(text('SELECT * FROM office.eval_case WHERE id = :i'),
                           {'i': int(eid)}).mappings().first()
    _audit_eval(user, 'eval_case.create', int(eid), row, login, '')
    return _fmt(row)


def create_standalone(user, body: dict | None = None) -> dict:
    """直接新建一道评测题（office.admin.eval）。"""
    _require_eval(user)
    body = body if isinstance(body, dict) else {}
    login = str(getattr(user, 'username', '') or '')
    q = str(body.get('question') or '').strip()
    if not q:
        raise FeedbackError(400, 'EVAL_CASE_QUESTION_REQUIRED', 'question 不能为空')
    exp = body.get('expect') if isinstance(body.get('expect'), dict) else {}
    expected = body.get('expected') if isinstance(body.get('expected'), dict) else exp
    context = body.get('context') if isinstance(body.get('context'), dict) else {}
    category = str(body.get('category') or 'data_query')[:16]
    cls = str(body.get('cls') or '反馈')[:20]
    enabled = body.get('enabled')
    enabled = True if enabled is None else bool(enabled)
    with chat_engine.begin() as conn:
        row = conn.execute(text(
            'INSERT INTO office.eval_case (source_feedback_case_id, case_id, event_id, '
            'correction_id, category, cls, question, expected, expect, context, rubric, '
            'difficulty, enabled, status, owner_login, note, created_by, created_at, '
            "updated_at) VALUES (NULL, NULL, NULL, NULL, :cat, :cls, :q, CAST(:exp AS jsonb), "
            " CAST(:exp AS jsonb), CAST(:ctx AS jsonb), :rubric, :diff, :en, 'new', :owner, "
            ' :note, :by, now(), now()) RETURNING *'),
            {'cat': category, 'cls': cls, 'q': q[:2000], 'exp': _dumps(expected),
             'ctx': _dumps(context or {'target': 'secretary_runtime'}),
             'rubric': str(body.get('rubric') or '')[:2000],
             'diff': str(body.get('difficulty') or '')[:8], 'en': enabled,
             'owner': str(body.get('owner_login') or ''),
             'note': str(body.get('note') or '')[:1000], 'by': login or 'system'}
        ).mappings().first()
    _audit_eval(user, 'eval_case.create', int(row['id']), row, login, '')
    return _fmt(row)


def get_eval_case(user, eval_case_id: int) -> dict:
    _require_eval(user)
    with chat_engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM office.eval_case WHERE id = :i'),
                           {'i': int(eval_case_id)}).mappings().first()
    if not row:
        raise FeedbackError(404, 'EVAL_CASE_NOT_FOUND',
                            '没有这道评测题：%s' % eval_case_id)
    return _fmt(row)


def patch_eval_case(user, eval_case_id: int, body: dict | None = None) -> dict:
    _require_eval(user)
    body = body if isinstance(body, dict) else {}
    login = str(getattr(user, 'username', '') or '')
    with chat_engine.begin() as conn:
        row = conn.execute(text('SELECT * FROM office.eval_case WHERE id = :i FOR UPDATE'),
                           {'i': int(eval_case_id)}).mappings().first()
        if not row:
            raise FeedbackError(404, 'EVAL_CASE_NOT_FOUND',
                                '没有这道评测题：%s' % eval_case_id)
        question = str(body.get('question') if body.get('question') is not None
                       else row.get('question') or '').strip()
        if not question:
            raise FeedbackError(400, 'EVAL_CASE_QUESTION_REQUIRED', 'question 不能为空')
        expect = body.get('expect') if isinstance(body.get('expect'), dict) else None
        if expect is None:
            expect = body.get('expected') if isinstance(body.get('expected'), dict) else None
        if expect is None:
            expect = row.get('expect') or row.get('expected') or {}
        context = body.get('context') if isinstance(body.get('context'), dict) else None
        if context is None:
            context = row.get('context') or {}
        category = str(body.get('category') if body.get('category') is not None
                       else row.get('category') or '')[:16]
        cls = str(body.get('cls') if body.get('cls') is not None
                  else row.get('cls') or '反馈')[:20]
        enabled = row.get('enabled')
        if body.get('enabled') is not None:
            enabled = bool(body.get('enabled'))
        updated = conn.execute(text(
            'UPDATE office.eval_case SET question = :q, expect = CAST(:exp AS jsonb), '
            'expected = CAST(:exp AS jsonb), context = CAST(:ctx AS jsonb), '
            'category = :cat, cls = :cls, rubric = :rubric, difficulty = :diff, '
            'enabled = :en, owner_login = :owner, note = :note, updated_at = now() '
            'WHERE id = :i RETURNING *'),
            {'q': question[:2000], 'exp': _dumps(expect), 'ctx': _dumps(context),
             'cat': category, 'cls': cls,
             'rubric': str(body.get('rubric') if body.get('rubric') is not None
                           else row.get('rubric') or '')[:2000],
             'diff': str(body.get('difficulty') if body.get('difficulty') is not None
                         else row.get('difficulty') or '')[:8],
             'en': enabled,
             'owner': str(body.get('owner_login') if body.get('owner_login') is not None
                          else row.get('owner_login') or ''),
             'note': str(body.get('note') if body.get('note') is not None
                         else row.get('note') or '')[:1000],
             'i': int(eval_case_id)}).mappings().first()
    _audit_eval(user, 'eval_case.update', eval_case_id, updated, login, '')
    return _fmt(updated)


def list_eval_cases(user, *, status=None, case_id=None, correction_id=None,
                    category=None, q=None, enabled=None, limit: int = 50,
                    offset: int = 0) -> dict:
    _require_eval(user)
    where = ['1 = 1']
    params: dict = {}
    if status:
        where.append('status = :s')
        params['s'] = str(status).strip()
    if case_id:
        where.append('case_id = :c')
        params['c'] = int(case_id)
    if correction_id:
        where.append('correction_id = :r')
        params['r'] = int(correction_id)
    if category:
        where.append('category = :cat')
        params['cat'] = str(category).strip()
    if q:
        where.append('question ILIKE :q')
        params['q'] = '%' + str(q).strip() + '%'
    if enabled is not None:
        where.append('enabled = :en')
        params['en'] = bool(enabled)
    n = max(1, min(int(limit or 50), 200))
    off = max(0, int(offset or 0))
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*) FROM office.eval_case WHERE ' +
                                      ' AND '.join(where)), params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT * FROM office.eval_case WHERE ' + ' AND '.join(where) +
            ' ORDER BY id DESC LIMIT :n OFFSET :o'),
            {**params, 'n': n, 'o': off}).mappings().all()
    return {'items': [_fmt(r) for r in rows], 'total': total, 'limit': n, 'offset': off}


def review_eval_case(user, eval_case_id: int, decision: str = '',
                     note: str = '') -> dict:
    """审核评测题：approve / reject / retire。"""
    _require_eval(user)
    login = str(getattr(user, 'username', '') or '')
    dec = str(decision or '').strip().lower()
    mapping = {'approve': 'approved', 'approved': 'approved', 'pass': 'approved',
               'reject': 'rejected', 'rejected': 'rejected',
               'retire': 'retired', 'retired': 'retired'}
    target_status = mapping.get(dec)
    if not target_status:
        raise FeedbackError(400, 'EVAL_CASE_BAD_DECISION',
                            'decision 只能是 approve/reject/retire')
    with chat_engine.begin() as conn:
        row = conn.execute(text('SELECT * FROM office.eval_case WHERE id = :i FOR UPDATE'),
                           {'i': int(eval_case_id)}).mappings().first()
        if not row:
            raise FeedbackError(404, 'EVAL_CASE_NOT_FOUND',
                                '没有这道评测题：%s' % eval_case_id)
        current = str(row.get('status') or '')
        allowed = {
            'approved': ('new', 'approved'),
            'rejected': ('new', 'approved', 'rejected'),
            'retired': ('approved', 'in_suite', 'retired'),
        }.get(target_status, ())
        if current not in allowed:
            raise FeedbackError(409, 'EVAL_CASE_STATE',
                                '当前状态不能%s：%s' % (dec, current))
        updated = conn.execute(text(
            'UPDATE office.eval_case SET status = :s, '
            "note = CASE WHEN :note <> '' THEN :note ELSE note END, updated_at = now() "
            'WHERE id = :i RETURNING *'),
            {'s': target_status, 'note': str(note or '')[:1000],
             'i': int(eval_case_id)}).mappings().first()
    _audit_eval(user, 'eval_case.%s' % dec, eval_case_id, updated, login, note)
    return _fmt(updated)


def approve_eval_case(user, eval_case_id: int, note: str = '') -> dict:
    """兼容旧调用：等价 review approve。"""
    return review_eval_case(user, eval_case_id, 'approve', note=note)


def to_suite(user, eval_case_id: int, *, suite_id=None, suite_name: str | None = None,
             target: str | None = None) -> dict:
    """把已审核（approved）的评测题追加进 qa.eval_suite.questions；幂等。"""
    _require_eval(user)
    login = str(getattr(user, 'username', '') or '')
    with chat_engine.begin() as conn:
        row = conn.execute(text('SELECT * FROM office.eval_case WHERE id = :i FOR UPDATE'),
                           {'i': int(eval_case_id)}).mappings().first()
        if not row:
            raise FeedbackError(404, 'EVAL_CASE_NOT_FOUND',
                                '没有这道评测题：%s' % eval_case_id)
        if str(row.get('status') or '') not in ('approved', 'in_suite'):
            raise FeedbackError(409, 'EVAL_CASE_STATE',
                                '只有 approved 的评测题可以入 suite（当前：%s）'
                                % row.get('status'))
        suite = None
        name = ''
        if suite_id not in (None, ''):
            srow = conn.execute(text('SELECT * FROM qa.eval_suite WHERE id = :i'),
                                {'i': int(suite_id)}).mappings().first()
            if not srow:
                raise FeedbackError(404, 'EVAL_SUITE_NOT_FOUND',
                                    '没有这个题集：%s' % suite_id)
            suite = dict(srow)
            suite_id = int(srow['id'])
            name = str(srow.get('name') or '')
        else:
            name = str(suite_name or '反馈回归集').strip()[:80] or '反馈回归集'
            srow = conn.execute(text(
                'SELECT * FROM qa.eval_suite WHERE name = :n ORDER BY id LIMIT 1'),
                {'n': name}).mappings().first()
            if srow:
                suite = dict(srow)
                suite_id = int(srow['id'])
            else:
                created = conn.execute(text(
                    "INSERT INTO qa.eval_suite (name, note, questions) VALUES "
                    "(:n, '来自 office.eval_case 的反馈回归题', '[]'::jsonb) RETURNING *"),
                    {'n': name}).mappings().first()
                suite = dict(created)
                suite_id = int(created['id'])
        questions = suite.get('questions')
        if not isinstance(questions, list):
            questions = []
        item = None
        for q in questions:
            if isinstance(q, dict) and q.get('eval_case_id') == int(eval_case_id):
                item = q
                break
        appended = False
        if item is None:
            context = row.get('context') if isinstance(row.get('context'), dict) else {}
            exp = row.get('expect') if isinstance(row.get('expect'), dict) and row.get('expect') \
                else (row.get('expected') if isinstance(row.get('expected'), dict) else {})
            tgt = str(target or context.get('target') or 'secretary_runtime')
            item = {
                'q': row.get('question') or '',
                'cls': row.get('cls') or row.get('category') or '反馈',
                'target': tgt,
                'expect': exp,
                'eval_case_id': int(eval_case_id),
                'case_id': row.get('case_id'),
                'category': row.get('category') or '',
            }
            questions.append(item)
            conn.execute(text(
                'UPDATE qa.eval_suite SET questions = CAST(:q AS jsonb) WHERE id = :i'),
                {'q': _dumps(questions), 'i': suite_id})
            appended = True
        updated = conn.execute(text(
            "UPDATE office.eval_case SET status = 'in_suite', suite_id = :s, "
            'updated_at = now() WHERE id = :i RETURNING *'),
            {'s': suite_id, 'i': int(eval_case_id)}).mappings().first()
    _audit_eval(user, 'eval_case.to_suite', eval_case_id, updated, login,
                'suite_id=%s appended=%s' % (suite_id, appended))
    return {'eval_case': _fmt(updated), 'suite_id': suite_id, 'suite_name': name,
            'appended': appended, 'item': item}


def _audit_eval(user, action, eval_case_id, row, login, note=''):
    try:
        from app.core.database import SessionLocal
        from app.office import feedback_events as FE
        from app.services import audit as audit_svc

        db = SessionLocal()
        try:
            audit_svc.log_action(
                db, actor=FE.as_actor(user), action=action,
                resource_type='office_eval_case', resource_id=int(eval_case_id),
                resource_name=str((row or {}).get('question') or '')[:250],
                detail={'eval_case_id': int(eval_case_id), 'by': login,
                        'note': str(note or '')[:300], 'status': (row or {}).get('status')},
                result='success', commit=True)
        finally:
            db.close()
    except Exception as exc:                                # noqa: BLE001
        logger.warning('eval_case audit failed (%s): %s', action, exc)
