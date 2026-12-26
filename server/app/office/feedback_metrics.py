# -*- coding: utf-8 -*-
"""反馈度量（FB-02）：GET /api/office/feedback/metrics。

只从现有表实时聚合，不编数；分母为 0 的比率返回 null。指标定义见记忆与反馈设计 §12。
"""
from __future__ import annotations

import logging
import math
import statistics
from datetime import datetime, timezone

from sqlalchemy import text

from app.core.database import chat_engine
from app.office import feedback_events as FE
from app.office.feedback_events import FeedbackError

logger = logging.getLogger(__name__)
ADMIN_FUNCTION = 'office.admin.feedback'


def _parse_ts(value, field: str):
    if value is None or str(value).strip() == '':
        return None
    raw = str(value).strip()
    if raw.endswith('Z'):
        raw = raw[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise FeedbackError(400, 'BAD_DATE', '%s 不是合法时间：%s' % (field, value)) from exc
    if len(raw) <= 10:
        dt = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _rate(num, den):
    return round(num / float(den), 4) if den else None


def _hours(later, earlier):
    if not later or not earlier:
        return None
    return max(0.0, (later - earlier).total_seconds() / 3600.0)


def _median_p90(values: list[float]) -> dict:
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return {'median_hours': None, 'p90_hours': None, 'n': 0}
    idx = max(0, min(len(vals) - 1, int(math.ceil(0.9 * len(vals))) - 1))
    return {'median_hours': round(statistics.median(vals), 2),
            'p90_hours': round(vals[idx], 2), 'n': len(vals)}


def compute_metrics(user, *, date_from=None, date_to=None, group_by=None,
                    category=None) -> dict:
    try:
        from app.office import policy
        if not policy.function_allowed(user, ADMIN_FUNCTION):
            raise FeedbackError(403, 'FUNCTION_FORBIDDEN',
                                '缺少功能权限：%s' % ADMIN_FUNCTION)
    except FeedbackError:
        raise
    except Exception as exc:                                # noqa: BLE001
        logger.warning('metrics function check failed: %s', exc)
        raise FeedbackError(403, 'FUNCTION_FORBIDDEN',
                            '缺少功能权限：%s' % ADMIN_FUNCTION)
    dt_from = _parse_ts(date_from, 'from')
    dt_to = _parse_ts(date_to, 'to')
    now = datetime.now(timezone.utc)
    ev_where = ['1 = 1']
    ev_params: dict = {}
    case_where = ['1 = 1']
    case_params: dict = {}
    if dt_from:
        ev_where.append('created_at >= :f')
        ev_params['f'] = dt_from
        case_where.append('created_at >= :f')
        case_params['f'] = dt_from
    if dt_to:
        ev_where.append('created_at <= :t')
        ev_params['t'] = dt_to
        case_where.append('created_at <= :t')
        case_params['t'] = dt_to
    if category:
        case_where.append('category = :cat')
        case_params['cat'] = str(category).strip()
    ev_clause = ' AND '.join(ev_where)
    case_clause = ' AND '.join(case_where)
    with chat_engine.connect() as conn:
        explicit = conn.execute(text(
            "SELECT count(*) AS total, "
            "count(*) FILTER (WHERE signal_type='useful') AS useful, "
            "count(*) FILTER (WHERE signal_type='useless') AS useless "
            "FROM office.feedback_event WHERE source='explicit' AND " + ev_clause),
            ev_params).mappings().first() or {}
        implicit_rows = conn.execute(text(
            'SELECT signal_type, count(*) AS n FROM office.feedback_event '
            "WHERE source='implicit' AND " + ev_clause + ' GROUP BY signal_type'),
            ev_params).mappings().all()
        cases = conn.execute(text(
            'SELECT id, status, priority, created_at, first_triaged_at, fixing_at, '
            'verified_at, published_at, rejected_at, due_at, repeat_of, category, target '
            'FROM office.feedback_case WHERE ' + case_clause), case_params).mappings().all()
        corr = conn.execute(text(
            'SELECT count(*) AS total, '
            "count(*) FILTER (WHERE status <> 'draft') AS submitted, "
            "count(*) FILTER (WHERE status='published') AS published "
            'FROM office.correction_candidate WHERE ' +
            ('created_at >= :f AND ' if dt_from else '') +
            ('created_at <= :t' if dt_to else '1 = 1')),
            {k: v for k, v in {'f': dt_from, 't': dt_to}.items() if v}).mappings().first() or {}
        changes = conn.execute(text(
            'SELECT status, rollback_of, eval_result, change_kind FROM office.config_change '
            'WHERE ' + ('created_at >= :f AND ' if dt_from else '') +
            ('created_at <= :t' if dt_to else '1 = 1')),
            {k: v for k, v in {'f': dt_from, 't': dt_to}.items() if v}).mappings().all()
        events_total = conn.execute(text(
            'SELECT count(*) AS n FROM office.feedback_event WHERE ' + ev_clause),
            ev_params).scalar() or 0
        cases_total = conn.execute(text(
            'SELECT count(*) AS n FROM office.feedback_case WHERE ' + case_clause),
            case_params).scalar() or 0

    useful = int(explicit.get('useful') or 0)
    useless = int(explicit.get('useless') or 0)
    implicit = {str(r['signal_type'] or ''): int(r['n'] or 0) for r in implicit_rows}
    implicit_total = sum(implicit.values())

    open_cases = [c for c in cases if str(c.get('status') or '') not in ('published', 'rejected')]
    overdue = [c for c in open_cases if c.get('due_at') and c['due_at'] < now]
    published_cases = [c for c in cases if str(c.get('status') or '') == 'published']
    repeated = [c for c in cases if c.get('repeat_of')]
    mttr_vals = [_hours(c.get('published_at'), c.get('created_at'))
                 for c in published_cases if c.get('published_at') and c.get('created_at')]
    triage_vals = [_hours(c.get('first_triaged_at'), c.get('created_at'))
                   for c in cases if c.get('first_triaged_at') and c.get('created_at')]
    mttr_by_priority: dict = {}
    for pri in ('high', 'mid', 'normal', 'low'):
        vals = [_hours(c.get('published_at'), c.get('created_at'))
                for c in published_cases if str(c.get('priority') or '') == pri
                and c.get('published_at') and c.get('created_at')]
        if vals:
            mttr_by_priority[pri] = _median_p90(vals)

    base_changes = [c for c in changes if not c.get('rollback_of')]
    published_changes = [c for c in base_changes
                         if str(c.get('status') or '') in ('published', 'rolled_back')]
    rolled_back = [c for c in base_changes if str(c.get('status') or '') == 'rolled_back']
    eval_pass = eval_fail = eval_not_run = 0
    for c in changes:
        er = c.get('eval_result') or {}
        if not isinstance(er, dict) or not er:
            continue
        if er.get('passed') is True:
            eval_pass += 1
        elif er.get('passed') is False or er.get('gate') == 'failed':
            eval_fail += 1
        elif er.get('gate') == 'not_run':
            eval_not_run += 1

    cards = {
        'adoption_rate': {'value': _rate(useful, useful + useless),
                          'useful': useful, 'useless': useless},
        'repeat_error_rate': {'value': _rate(len(repeated), len(published_cases)),
                              'repeated_cases': len(repeated),
                              'published_cases': len(published_cases)},
        'case_mttr': {**_median_p90(mttr_vals), 'by_priority': mttr_by_priority},
        'time_to_triage': _median_p90(triage_vals),
        'sla_overdue_rate': {'value': _rate(len(overdue), len(open_cases)),
                             'overdue': len(overdue), 'open_cases': len(open_cases)},
        'correction_publish_rate': {
            'value': _rate(int(corr.get('published') or 0),
                           int(corr.get('submitted') or 0)),
            'published': int(corr.get('published') or 0),
            'submitted_or_later': int(corr.get('submitted') or 0),
            'total': int(corr.get('total') or 0)},
        'rollback_rate': {'value': _rate(len(rolled_back), len(published_changes)),
                          'rolled_back': len(rolled_back),
                          'published_base_changes': len(published_changes)},
        'eval_gate': {'passed': eval_pass, 'failed': eval_fail,
                      'not_run': eval_not_run},
        'implicit_quality': {
            'implicit_total': implicit_total,
            'by_signal': implicit,
            'tool_failure_rate': _rate(implicit.get('tool_failed', 0), implicit_total),
            'no_result_rate': _rate(implicit.get('no_result', 0), implicit_total),
            'reask_rate': _rate(implicit.get('reask', 0), implicit_total),
            'rephrase_rate': _rate(implicit.get('rephrase', 0), implicit_total),
            'draft_edit_rate': _rate(implicit.get('draft_edited', 0), implicit_total),
            'repeat_question_rate': _rate(implicit.get('repeat_question', 0),
                                          implicit_total),
            'copy_rate': _rate(implicit.get('copy', 0), implicit_total),
            'adopt_rate': _rate(implicit.get('adopt', 0), implicit_total),
        },
        'counts': {'feedback_events': int(events_total),
                   'feedback_cases': int(cases_total),
                   'explicit_events': int(explicit.get('total') or 0)},
    }
    series = _series(group_by, ev_clause, ev_params, case_clause, case_params,
                     dt_from, dt_to)
    return {
        'range': {'from': FE.iso(dt_from), 'to': FE.iso(dt_to)},
        'group_by': group_by or '',
        'category': category or '',
        'cards': cards,
        'series': series,
    }


def _series(group_by, ev_clause, ev_params, case_clause, case_params,
            dt_from, dt_to) -> list[dict]:
    if not group_by:
        return []
    gb = str(group_by).strip().lower()
    with chat_engine.connect() as conn:
        if gb == 'day':
            ev = conn.execute(text(
                "SELECT to_char(date_trunc('day', created_at), 'YYYY-MM-DD') AS bucket, "
                "count(*) AS events, count(*) FILTER (WHERE signal_type='useful') AS useful, "
                "count(*) FILTER (WHERE signal_type='useless') AS useless, "
                "count(*) FILTER (WHERE source='implicit') AS implicit "
                'FROM office.feedback_event WHERE ' + ev_clause +
                " GROUP BY 1 ORDER BY 1"), ev_params).mappings().all()
            cs = conn.execute(text(
                "SELECT to_char(date_trunc('day', created_at), 'YYYY-MM-DD') AS bucket, "
                "count(*) AS cases, count(*) FILTER (WHERE status='published') AS published "
                'FROM office.feedback_case WHERE ' + case_clause +
                ' GROUP BY 1 ORDER BY 1'), case_params).mappings().all()
            buckets: dict = {}
            for r in ev:
                buckets.setdefault(str(r['bucket']), {}).update(
                    {'events': int(r['events'] or 0), 'useful': int(r['useful'] or 0),
                     'useless': int(r['useless'] or 0),
                     'implicit': int(r['implicit'] or 0)})
            for r in cs:
                buckets.setdefault(str(r['bucket']), {}).update(
                    {'cases': int(r['cases'] or 0),
                     'cases_published': int(r['published'] or 0)})
            return [{'bucket': k, 'values': buckets[k]} for k in sorted(buckets)]
        if gb == 'channel':
            rows = conn.execute(text(
                "SELECT channel AS bucket, count(*) AS events, "
                "count(*) FILTER (WHERE signal_type='useful') AS useful, "
                "count(*) FILTER (WHERE signal_type='useless') AS useless, "
                "count(*) FILTER (WHERE source='implicit') AS implicit "
                'FROM office.feedback_event WHERE ' + ev_clause +
                ' GROUP BY channel ORDER BY channel'), ev_params).mappings().all()
            return [{'bucket': str(r['bucket'] or ''),
                     'values': {'events': int(r['events'] or 0),
                                'useful': int(r['useful'] or 0),
                                'useless': int(r['useless'] or 0),
                                'implicit': int(r['implicit'] or 0)}} for r in rows]
        if gb in ('category', 'target'):
            col = 'category' if gb == 'category' else 'target'
            rows = conn.execute(text(
                'SELECT ' + col + ' AS bucket, count(*) AS cases, '
                "count(*) FILTER (WHERE status='published') AS published, "
                "count(*) FILTER (WHERE status='rejected') AS rejected, "
                'count(*) FILTER (WHERE repeat_of IS NOT NULL) AS repeated '
                'FROM office.feedback_case WHERE ' + case_clause +
                ' GROUP BY ' + col + ' ORDER BY ' + col), case_params).mappings().all()
            return [{'bucket': str(r['bucket'] or ''),
                     'values': {'cases': int(r['cases'] or 0),
                                'published': int(r['published'] or 0),
                                'rejected': int(r['rejected'] or 0),
                                'repeated': int(r['repeated'] or 0)}} for r in rows]
    return []
