# -*- coding: utf-8 -*-
"""管理后台-审计 / 运行 / 配置缺口 / 汇总健康 / 异常告警（ADM-01 / B11）。

前缀 `/api/office/admin`：
- GET   /audit            联合 `ad_chat.action_run`（含 `office.action_gate` 七关）与
                          `base.audit_log`，按人/动作/对象/时间/状态筛、分页
- GET   /runs             运行列表（管理员；按人/路由/模块/状态/时间/q 筛）
- GET   /config-gaps      配置缺口列表（status/kind/q/分页）
- PATCH /config-gaps/{id} 认领 / resolved / ignored / reopen（写审计）
- GET   /summary          管理汇总（各配置实算计数、最近发布、未对账/告警/运行计数、表就绪）
- GET   /anomalies        异常告警只读查询/计数（越权、批量、频繁失败、令牌重放/无效、
                          未对账、action_alert；复用现有 audit_log/action_run/action_alert）

权限：审计/运行/异常用 `office.admin.audit`；缺口/汇总/意图路由用 `office.admin.config`。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import text

from app.core.database import chat_engine
from app.core.deps import CurrentActor, get_current_actor
from app.office import policy as office_policy

logger = logging.getLogger(__name__)
router = APIRouter(prefix='/office/admin', tags=['办公平台-管理-审计/汇总'])

_CST = timezone(timedelta(hours=8))
_AUDIT_FUNCTION = 'office.admin.audit'
_CONFIG_FUNCTION = 'office.admin.config'
_SENSITIVE_KEYS = frozenset((
    'password', 'passwd', 'secret', 'token', 'access_token', 'refresh_token',
    'authorization', 'cookie', 'credential', 'credentials', 'api_key', 'apikey'))
_GAP_STATUSES = ('open', 'resolved', 'ignored')
_GAP_KINDS = ('metric', 'route', 'dataset', 'rule', 'doc', 'tool', 'object')
_SOURCE_CHOICES = ('all', 'action_run', 'audit_log')
_PERM_TEXT = ("(coalesce(detail->>'result_summary','') ILIKE '%无权限%' "
              "OR coalesce(detail->>'result_summary','') ILIKE '%FORBIDDEN%' "
              "OR coalesce(detail->>'result_summary','') ILIKE '%越权%' "
              "OR detail::text ILIKE '%ACTION_FORBIDDEN%')")


def _admin_audit(actor: CurrentActor = Depends(
        office_policy.require_function(_AUDIT_FUNCTION))) -> CurrentActor:
    return actor


def _admin_config(actor: CurrentActor = Depends(
        office_policy.require_function(_CONFIG_FUNCTION))) -> CurrentActor:
    return actor


def _err(status: int, code: str, message: str):
    raise HTTPException(status_code=status, detail={'code': code, 'message': message})


def _login(actor) -> str:
    return str(getattr(actor, 'username', '') or '')


def _iso(v):
    if v is None:
        return None
    if isinstance(v, datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=timezone.utc)
        return v.astimezone(_CST).isoformat()
    return str(v)


def _jsonable(v):
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, datetime):
        return _iso(v)
    if isinstance(v, Decimal):
        return float(v)
    try:
        import uuid as _u

        if isinstance(v, _u.UUID):
            return str(v)
    except Exception:                                   # noqa: BLE001
        pass
    return v


def _clip_value(v, depth: int = 0):
    if isinstance(v, dict):
        out = {}
        for k, x in list(v.items())[:40]:
            if str(k).lower() in _SENSITIVE_KEYS:
                out[k] = '***'
            else:
                out[k] = _clip_value(x, depth + 1)
        return out
    if isinstance(v, (list, tuple)):
        return [_clip_value(x, depth + 1) for x in list(v)[:20]]
    if isinstance(v, str):
        return v[:500]
    if isinstance(v, (datetime, Decimal)):
        return _jsonable(v)
    try:
        import uuid as _u

        if isinstance(v, _u.UUID):
            return str(v)
    except Exception:                                   # noqa: BLE001
        pass
    return v


def _parse_time(value: str | None, *, end: bool = False) -> datetime | None:
    s = (value or '').strip()
    if not s:
        return None
    try:
        if len(s) == 10 and s[4] == '-' and s[7] == '-':
            d = datetime.strptime(s, '%Y-%m-%d').replace(tzinfo=_CST)
            return d + timedelta(days=1) - timedelta(microseconds=1) if end else d
        d = datetime.fromisoformat(s.replace('Z', '+00:00'))
        return d if d.tzinfo else d.replace(tzinfo=_CST)
    except ValueError:
        _err(400, 'BAD_TIME', '时间格式不对（要 ISO 时间或 YYYY-MM-DD）：%s' % s)


def _time_range(from_: str | None, to: str | None, column: str):
    t_from = _parse_time(from_)
    t_to = _parse_time(to, end=True)
    if t_from and t_to and t_from > t_to:
        _err(400, 'BAD_TIME_RANGE', 'from 不能晚于 to')
    where, params = [], {}
    if t_from:
        where.append(column + ' >= :t_from')
        params['t_from'] = t_from
    if t_to:
        where.append(column + ' <= :t_to')
        params['t_to'] = t_to
    return where, params


def _audit_log(action: str, actor, *, resource_type: str, resource_id: int | None,
               resource_name: str, detail: dict) -> None:
    try:
        from app.core.database import SessionLocal
        from app.services import audit as audit_svc

        db = SessionLocal()
        try:
            audit_svc.log_action(db, actor=actor, action=action,
                                 resource_type=resource_type, resource_id=resource_id,
                                 resource_name=(resource_name or '')[:250],
                                 detail=detail, result='success', commit=True)
        finally:
            db.close()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office admin audit failed (%s): %s', action, exc)


def _ensure_action_schema() -> None:
    try:
        from app.actions import audit_api as action_audit

        action_audit.ensure_schema()
    except Exception as exc:                            # noqa: BLE001 - 查询时再如实报错
        logger.warning('action schema ensure failed: %s', exc)


def _scalar(sql: str, params: dict | None = None):
    try:
        with chat_engine.connect() as conn:
            v = conn.execute(text(sql), params or {}).scalar()
        return int(v) if v is not None else 0
    except Exception as exc:                            # noqa: BLE001 - 表缺失/查询失败不编数
        logger.debug('office admin count failed: %s', exc)
        return None


# ══════════════════════════════════════════════════════════════════════
#  1) 审计：action_run + action_gate + audit_log 联合列表
# ══════════════════════════════════════════════════════════════════════

def _gates_for(action_run_ids: list[int]) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    if not action_run_ids:
        return out
    try:
        with chat_engine.connect() as conn:
            rows = conn.execute(text(
                'SELECT action_run_id, gate_no, gate_code, status, detail, created_at '
                'FROM office.action_gate WHERE action_run_id = ANY(:ids) '
                'ORDER BY action_run_id, gate_no'), {'ids': action_run_ids}).mappings().all()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office admin gates query failed: %s', exc)
        return out
    for r in rows:
        out.setdefault(int(r['action_run_id']), []).append({
            'gate_no': int(r['gate_no']), 'gate_code': r['gate_code'],
            'status': r['status'], 'detail': _clip_value(r.get('detail') or {}),
            'created_at': _iso(r.get('created_at')),
        })
    return out


@router.get('/audit', summary='管理审计（action_run+action_gate / audit_log 联合，筛选+分页）')
def admin_audit(login: str | None = None, action: str | None = None,
                object: str | None = None, object_type: str | None = None,
                object_id: str | None = None, status: str | None = None,
                from_: str | None = Query(None, alias='from'), to: str | None = None,
                source: str = 'all', limit: int = Query(50, ge=1, le=200),
                offset: int = Query(0, ge=0, le=100000),
                actor: CurrentActor = Depends(_admin_audit)):
    _ensure_action_schema()
    src = (source or 'all').strip()
    if src not in _SOURCE_CHOICES:
        _err(400, 'BAD_SOURCE', 'source 只能是 all/action_run/audit_log')
    need = min(offset + limit, 100000 + 200)
    items: list[dict] = []
    counts = {'action_run': 0, 'audit_log': 0}

    # ── action_run（含 action_gate 七关）──
    if src in ('all', 'action_run'):
        where, params = [], {'lim': need}
        if login and login.strip():
            where.append('ar.actor_login ILIKE :login')
            params['login'] = login.strip()
        if action and action.strip():
            where.append("ar.action_id ILIKE :action")
            params['action'] = '%' + action.strip() + '%'
        if object and object.strip():
            where.append("(coalesce(ar.object_type,'') ILIKE :obj "
                         "OR coalesce(ar.object_id,'') ILIKE :obj "
                         "OR ar.action_id ILIKE :obj)")
            params['obj'] = '%' + object.strip() + '%'
        if object_type and object_type.strip():
            where.append("coalesce(ar.object_type,'') = :ot")
            params['ot'] = object_type.strip()
        if object_id and str(object_id).strip():
            where.append("coalesce(ar.object_id,'') = :oi")
            params['oi'] = str(object_id).strip()
        if status and status.strip():
            where.append('ar.status = :status')
            params['status'] = status.strip()
        tw, tp = _time_range(from_, to, 'ar.created_at')
        where += tw
        params.update(tp)
        cond = (' WHERE ' + ' AND '.join(where)) if where else ''
        from app.actions import audit_api as action_audit

        with chat_engine.connect() as conn:
            counts['action_run'] = int(conn.execute(text(
                'SELECT count(*) FROM ad_chat.action_run ar' + cond), params).scalar() or 0)
            rows = conn.execute(text(
                'SELECT ar.id, ar.action_id, ar.actor_login, ar.idempotency_key, ar.status, '
                'ar.http_status, ar.params, ar.result, ar.error, ar.elapsed_ms, ar.reconcile, '
                'ar.reconciled_at, ar.created_at, ar.updated_at, ar.draft_id, ar.run_id, '
                'ar.token_id, ar.object_type, ar.object_id, ar.batch_id, ar.before_snapshot, '
                'ar.after_snapshot FROM ad_chat.action_run ar' + cond +
                ' ORDER BY ar.created_at DESC, ar.id DESC LIMIT :lim'), params).mappings().all()
        ids = [int(r['id']) for r in rows]
        gates = _gates_for(ids)
        for r in rows:
            items.append({
                'source': 'action_run', 'id': int(r['id']),
                'at': _iso(r.get('created_at')), 'actor': r.get('actor_login') or '',
                'action': r.get('action_id') or '', 'object_type': r.get('object_type') or '',
                'object_id': r.get('object_id') or '', 'object_name': '',
                'status': r.get('status') or '', 'run_id': (
                    str(r['run_id']) if r.get('run_id') else None),
                'draft_id': r.get('draft_id'), 'token_id': r.get('token_id'),
                'batch_id': str(r['batch_id']) if r.get('batch_id') else None,
                'idempotency_key': r.get('idempotency_key') or '',
                'http_status': r.get('http_status'),
                'elapsed_ms': int(r.get('elapsed_ms') or 0),
                'params_summary': action_audit.params_summary(r.get('params')),
                'result_summary': action_audit.result_summary(r),
                'error': str(r.get('error') or '')[:300],
                'before_snapshot': _clip_value(r.get('before_snapshot')),
                'after_snapshot': _clip_value(r.get('after_snapshot')),
                'reconcile': _clip_value(r.get('reconcile')),
                'reconciled_at': _iso(r.get('reconciled_at')),
                'gates': gates.get(int(r['id']), []),
            })

    # ── base.audit_log（配置/权限/工具/评测等管理动作）──
    if src in ('all', 'audit_log'):
        where, params = [], {'lim': need}
        if login and login.strip():
            where.append('al.actor_name ILIKE :login')
            params['login'] = login.strip()
        if action and action.strip():
            where.append("al.action ILIKE :action")
            params['action'] = '%' + action.strip() + '%'
        if object and object.strip():
            where.append("(coalesce(al.resource_type,'') ILIKE :obj "
                         "OR coalesce(al.resource_name,'') ILIKE :obj "
                         "OR coalesce(al.resource_id::text,'') ILIKE :obj "
                         "OR al.action ILIKE :obj)")
            params['obj'] = '%' + object.strip() + '%'
        if object_type and object_type.strip():
            where.append("coalesce(al.resource_type,'') = :ot")
            params['ot'] = object_type.strip()
        if object_id and str(object_id).strip():
            where.append("coalesce(al.resource_id::text,'') = :oi")
            params['oi'] = str(object_id).strip()
        if status and status.strip():
            where.append('al.result = :status')
            params['status'] = status.strip()
        tw, tp = _time_range(from_, to, 'al.created_at')
        where += tw
        params.update(tp)
        cond = (' WHERE ' + ' AND '.join(where)) if where else ''
        with chat_engine.connect() as conn:
            counts['audit_log'] = int(conn.execute(text(
                'SELECT count(*) FROM base.audit_log al' + cond), params).scalar() or 0)
            rows = conn.execute(text(
                'SELECT al.id, al.actor_name, al.action, al.resource_type, al.resource_id, '
                'al.resource_name, al.detail, al.result, al.created_at '
                'FROM base.audit_log al' + cond +
                ' ORDER BY al.created_at DESC, al.id DESC LIMIT :lim'), params).mappings().all()
        for r in rows:
            detail = r.get('detail') if isinstance(r.get('detail'), dict) else {}
            items.append({
                'source': 'audit_log', 'id': int(r['id']),
                'at': _iso(r.get('created_at')), 'actor': r.get('actor_name') or '',
                'action': r.get('action') or '',
                'object_type': r.get('resource_type') or '',
                'object_id': '' if r.get('resource_id') is None else str(r.get('resource_id')),
                'object_name': r.get('resource_name') or '',
                'status': r.get('result') or '',
                'run_id': (str(detail.get('run_id'))
                           if detail.get('run_id') not in (None, '') else None),
                'detail': _clip_value(detail),
            })

    items.sort(key=lambda x: ((x.get('at') or ''), 1 if x.get('source') == 'action_run' else 0,
                              int(x.get('id') or 0)), reverse=True)
    page = items[offset:offset + limit]
    return {'items': page, 'total': int(counts['action_run'] + counts['audit_log']),
            'counts': counts, 'limit': limit, 'offset': offset,
            'source': src}


# ══════════════════════════════════════════════════════════════════════
#  2) 管理运行列表（管理员）
# ══════════════════════════════════════════════════════════════════════

@router.get('/runs', summary='运行列表（管理员；按人/路由/模块/状态/时间/q 筛）')
def admin_runs(login: str | None = None, user_id: int | None = None,
               intent_code: str | None = None, module: str | None = None,
               status: str | None = None,
               from_: str | None = Query(None, alias='from'), to: str | None = None,
               q: str | None = None, limit: int = Query(50, ge=1, le=200),
               offset: int = Query(0, ge=0),
               actor: CurrentActor = Depends(_admin_audit)):
    where, params = [], {'lim': limit, 'off': offset}
    if login and login.strip():
        where.append('u.username ILIKE :login')
        params['login'] = login.strip()
    if user_id is not None:
        where.append('r.user_id = :uid')
        params['uid'] = int(user_id)
    if intent_code and intent_code.strip():
        where.append('r.intent_code = :ic')
        params['ic'] = intent_code.strip()
    if module and module.strip():
        where.append("coalesce(r.route_trace->>'module','') = :module")
        params['module'] = module.strip()
    if status and status.strip():
        where.append('r.status = :status')
        params['status'] = status.strip()
    if q and q.strip():
        where.append("(CAST(r.id AS text) ILIKE :q OR coalesce(r.intent_code,'') ILIKE :q "
                     "OR coalesce(r.route_trace->>'intent_rule_code','') ILIKE :q "
                     "OR coalesce(r.answer_snapshot->>'answer_text','') ILIKE :q)")
        params['q'] = '%' + q.strip() + '%'
    tw, tp = _time_range(from_, to, 'r.created_at')
    where += tw
    params.update(tp)
    cond = (' WHERE ' + ' AND '.join(where)) if where else ''
    base = ' FROM qa.agent_run r LEFT JOIN base.app_user u ON u.id = r.user_id'
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*)' + base + cond), params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT r.id, r.session_id, r.user_id, u.username AS user_login, r.model, '
            'r.status, r.error, r.tokens, r.ms, r.created_at, r.finished_at, '
            'r.conversation_id, r.chat_message_id, r.intent_code, r.intent_rule_id, '
            'r.confidence, r.route_trace, r.release_batch_id, r.answer_snapshot, '
            'r.context_version' + base + cond +
            ' ORDER BY r.created_at DESC, r.id DESC LIMIT :lim OFFSET :off'),
            params).mappings().all()
    items = []
    for r in rows:
        rt = r.get('route_trace') or {}
        if isinstance(rt, str):
            try:
                rt = json.loads(rt)
            except ValueError:
                rt = {}
        snap = r.get('answer_snapshot') or {}
        if isinstance(snap, str):
            try:
                snap = json.loads(snap)
            except ValueError:
                snap = {}
        d = _jsonable(dict(r))
        d.pop('route_trace', None)
        d.pop('answer_snapshot', None)
        d['route'] = {
            'route_code': rt.get('route_code') or r.get('intent_code') or '',
            'intent_code': rt.get('intent_code') or r.get('intent_code') or '',
            'intent_rule_code': rt.get('intent_rule_code') or '',
            'intent_rule_id': r.get('intent_rule_id'),
            'confidence': float(r.get('confidence') or 0),
            'matched_by': rt.get('matched_by') or '',
            'module': rt.get('module') or '',
            'status': rt.get('status') or '',
            'missing_slots': rt.get('missing_slots') or [],
        }
        d['answer_text'] = str(snap.get('answer_text') or '')[:500]
        d['citations_count'] = len(snap.get('citations') or [])
        d['guard'] = snap.get('guard') or ''
        d['unsure'] = bool(snap.get('unsure'))
        items.append(d)
    return {'items': items, 'total': total, 'limit': limit, 'offset': offset}


# ══════════════════════════════════════════════════════════════════════
#  3) 配置缺口
# ══════════════════════════════════════════════════════════════════════

def _gap_out(row) -> dict:
    d = _jsonable(dict(row))
    d['detail'] = _clip_value(d.get('detail') or {})
    if d.get('status') == 'open' and d.get('resolved_by'):
        d['claimed_by'] = d.get('resolved_by') or ''
    return d


@router.get('/config-gaps', summary='配置缺口列表（status/kind/q/分页）')
def config_gaps_list(status: str | None = None, kind: str | None = None,
                     q: str | None = None, limit: int = Query(50, ge=1, le=200),
                     offset: int = Query(0, ge=0),
                     actor: CurrentActor = Depends(_admin_config)):
    status = (status or '').strip()
    kind = (kind or '').strip()
    if status and status not in _GAP_STATUSES:
        _err(400, 'BAD_STATUS', 'status 只能是 %s' % '/'.join(_GAP_STATUSES))
    if kind and kind not in _GAP_KINDS:
        _err(400, 'BAD_KIND', 'missing_kind 只能是 %s' % '/'.join(_GAP_KINDS))
    where, params = [], {'lim': limit, 'off': offset}
    if status:
        where.append('status = :status')
        params['status'] = status
    if kind:
        where.append('missing_kind = :kind')
        params['kind'] = kind
    if q and q.strip():
        where.append("(question ILIKE :q OR missing_ref ILIKE :q OR user_login ILIKE :q "
                     "OR detail::text ILIKE :q)")
        params['q'] = '%' + q.strip() + '%'
    cond = (' WHERE ' + ' AND '.join(where)) if where else ''
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*) FROM office.config_gap' + cond),
                                 params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT id, run_id, user_id, user_login, question, missing_kind, missing_ref, '
            'detail, status, resolved_by, resolved_at, created_at, updated_at '
            'FROM office.config_gap' + cond +
            ' ORDER BY created_at DESC, id DESC LIMIT :lim OFFSET :off'),
            params).mappings().all()
        by_status = {r[0]: int(r[1]) for r in conn.execute(text(
            'SELECT status, count(*) FROM office.config_gap GROUP BY status')).all()}
        open_by_kind = {r[0]: int(r[1]) for r in conn.execute(text(
            "SELECT missing_kind, count(*) FROM office.config_gap WHERE status = 'open' "
            "GROUP BY missing_kind")).all()}
    items = [_gap_out(r) for r in rows]
    return {'items': items, 'total': total, 'limit': limit, 'offset': offset,
            'counts': {'open': by_status.get('open', 0),
                       'resolved': by_status.get('resolved', 0),
                       'ignored': by_status.get('ignored', 0),
                       'by_kind': open_by_kind}}


class GapPatchIn(BaseModel):
    status: str | None = None
    claim: bool = False


@router.patch('/config-gaps/{gap_id}', summary='配置缺口：认领 / resolved / ignored / reopen')
def config_gap_patch(gap_id: int, body: GapPatchIn,
                     actor: CurrentActor = Depends(_admin_config)):
    req = (body.status or '').strip()
    if not req and not body.claim:
        _err(400, 'BAD_REQUEST', '需要 status（open/resolved/ignored/claimed）或 claim=true')
    if req == 'claimed':
        req = 'open'
    if req and req not in _GAP_STATUSES:
        _err(400, 'BAD_STATUS', 'status 只能是 open/resolved/ignored/claimed')
    login = _login(actor)
    with chat_engine.begin() as conn:
        cur = conn.execute(text(
            'SELECT id, status, resolved_by, resolved_at FROM office.config_gap '
            'WHERE id = :i FOR UPDATE'), {'i': int(gap_id)}).mappings().first()
        if cur is None:
            _err(404, 'CONFIG_GAP_NOT_FOUND', '配置缺口不存在：%s' % gap_id)
        new_status = req or cur['status']
        if body.claim and not req:
            new_status = 'open'
        if new_status == 'open':
            resolved_by = login if body.claim else ''
            resolved_at = None
        else:
            resolved_by = login
            resolved_at = datetime.now(timezone.utc)
        row = conn.execute(text("""
            UPDATE office.config_gap
               SET status = :status, resolved_by = :by, resolved_at = :at,
                   updated_at = now()
             WHERE id = :i
             RETURNING id, run_id, user_id, user_login, question, missing_kind, missing_ref,
                       detail, status, resolved_by, resolved_at, created_at, updated_at"""),
            {'status': new_status, 'by': resolved_by, 'at': resolved_at,
             'i': int(gap_id)}).mappings().one()
    out = _gap_out(row)
    _audit_log('config_gap.update', actor, resource_type='office_config_gap',
               resource_id=int(gap_id), resource_name=str(out.get('missing_ref') or ''),
               detail={'from_status': cur['status'], 'to_status': new_status,
                       'claim': bool(body.claim), 'resolved_by': resolved_by,
                       'run_id': out.get('run_id')})
    return out


# ══════════════════════════════════════════════════════════════════════
#  4) 汇总 / 健康
# ══════════════════════════════════════════════════════════════════════

_COUNTS = {
    'sources': {
        'total': 'SELECT count(*) FROM office.ds_source',
        'enabled': 'SELECT count(*) FROM office.ds_source WHERE enabled = 1',
        'active': "SELECT count(*) FROM office.ds_source WHERE status = 'active'"},
    'datasets': {
        'total': 'SELECT count(*) FROM office.ds_dataset',
        'enabled': 'SELECT count(*) FROM office.ds_dataset WHERE enabled = 1',
        'active': "SELECT count(*) FROM office.ds_dataset WHERE status = 'active'"},
    'fields': {'total': 'SELECT count(*) FROM office.ds_field'},
    'object_maps': {'total': 'SELECT count(*) FROM office.ds_object_map'},
    'dataset_rels': {'total': 'SELECT count(*) FROM office.ds_dataset_rel'},
    'metrics': {
        'total': 'SELECT count(*) FROM office.metric_def',
        'versions': 'SELECT count(*) FROM office.metric_version',
        'published': "SELECT count(*) FROM office.metric_version WHERE status = 'published'"},
    'rules': {
        'total': 'SELECT count(*) FROM office.rule_def',
        'versions': 'SELECT count(*) FROM office.rule_version',
        'published': "SELECT count(*) FROM office.rule_version WHERE status = 'published'"},
    'intent_rules': {
        'total': 'SELECT count(*) FROM office.intent_rule',
        'enabled': 'SELECT count(*) FROM office.intent_rule WHERE enabled = 1'},
    'tools': {
        'total': 'SELECT count(*) FROM office.tool_def',
        'active': "SELECT count(*) FROM office.tool_def WHERE status = 'active' "
                  "AND enabled = 1"},
    'tool_policies': {
        'total': 'SELECT count(*) FROM office.tool_policy',
        'enabled': 'SELECT count(*) FROM office.tool_policy WHERE enabled = 1'},
    'function_grants': {
        'total': 'SELECT count(*) FROM office.function_grant',
        'allowed': 'SELECT count(*) FROM office.function_grant WHERE allowed'},
    'data_policies': {
        'total': 'SELECT count(*) FROM office.data_policy',
        'enabled': 'SELECT count(*) FROM office.data_policy WHERE enabled = 1'},
    'doc_policies': {
        'total': 'SELECT count(*) FROM office.doc_policy',
        'enabled': 'SELECT count(*) FROM office.doc_policy WHERE enabled = 1'},
    'releases': {
        'total': 'SELECT count(*) FROM office.cfg_release',
        'active_domains': 'SELECT count(*) FROM office.cfg_active'},
    'acceptance_questions': {
        'total': 'SELECT count(*) FROM office.acceptance_question',
        'enabled': 'SELECT count(*) FROM office.acceptance_question WHERE enabled = 1'},
    'config_gaps': {
        'total': 'SELECT count(*) FROM office.config_gap',
        'open': "SELECT count(*) FROM office.config_gap WHERE status = 'open'",
        'resolved': "SELECT count(*) FROM office.config_gap WHERE status = 'resolved'",
        'ignored': "SELECT count(*) FROM office.config_gap WHERE status = 'ignored'"},
    'eval_cases': {
        'total': 'SELECT count(*) FROM office.eval_case',
        # BUG-01：office.eval_case.enabled 是 boolean（其余表是 smallint），必须类型安全比较
        'enabled': 'SELECT count(*) FROM office.eval_case WHERE enabled IS TRUE'},
    'org_memory': {
        'total': 'SELECT count(*) FROM office.org_memory',
        'published': "SELECT count(*) FROM office.org_memory WHERE status = 'published'"},
    'feedback': {
        'events': 'SELECT count(*) FROM office.feedback_event',
        'cases': 'SELECT count(*) FROM office.feedback_case'},
    'config_changes': {'total': 'SELECT count(*) FROM office.config_change'},
}


def _anomaly_counts(hours: int, fail_threshold: int) -> dict:
    since = datetime.now(timezone.utc) - timedelta(hours=int(hours))
    p = {'since': since, 'th': int(fail_threshold)}
    return {
        'token_replay': _scalar(
            "SELECT count(*) FROM base.audit_log WHERE action = 'token.replay' "
            'AND created_at >= :since', p),
        'token_invalid': _scalar(
            "SELECT count(*) FROM base.audit_log WHERE action = 'token.invalid' "
            'AND created_at >= :since', p),
        'batch': _scalar(
            "SELECT count(*) FROM base.audit_log WHERE action = 'action.batch' "
            'AND created_at >= :since', p),
        'forbidden': _scalar(
            "SELECT count(*) FROM base.audit_log WHERE created_at >= :since AND "
            "action NOT IN ('token.replay','token.invalid','action.batch','auth.login_failed') "
            "AND (result = 'denied' OR (action LIKE 'action.%' AND result = 'failed' AND "
            + _PERM_TEXT + '))', p),
        'action_failed': _scalar(
            "SELECT count(*) FROM ad_chat.action_run WHERE status = 'failed' "
            'AND created_at >= :since', p),
        'frequent_failed_groups': _scalar(
            'SELECT count(*) FROM (SELECT 1 FROM ad_chat.action_run '
            "WHERE status = 'failed' AND created_at >= :since "
            'GROUP BY actor_login, action_id HAVING count(*) >= :th) g', p),
        'unreconciled': _scalar(
            "SELECT count(*) FROM ad_chat.action_run WHERE status = 'unknown' AND NOT "
            "(reconcile IS NOT NULL AND (coalesce(reconcile->>'ok','') = 'true' "
            "OR coalesce(reconcile->>'found','') = 'true'))"),
        'action_alerts': _scalar('SELECT count(*) FROM ad_chat.action_alert'),
        'action_alerts_unread': _scalar(
            'SELECT count(*) FROM ad_chat.action_alert WHERE read_at IS NULL'),
    }


@router.get('/summary', summary='管理汇总（配置计数/最近发布/未对账与告警/运行/表就绪，实算）')
def admin_summary(actor: CurrentActor = Depends(_admin_config)):
    from app.office import config as office_config
    from app.office import init as office_init

    counts = {}
    for group, queries in _COUNTS.items():
        counts[group] = {k: _scalar(sql) for k, sql in queries.items()}
    try:
        active = office_config.list_active()
    except Exception as exc:                            # noqa: BLE001
        active = []
        logger.warning('office admin summary active releases failed: %s', exc)
    recent = []
    try:
        with chat_engine.connect() as conn:
            rows = conn.execute(text(
                'SELECT id, batch_id, domain, version_no, checksum, note, created_by, '
                'published_by, published_at FROM office.cfg_release '
                'ORDER BY published_at DESC NULLS LAST, id DESC LIMIT 10')).mappings().all()
        recent = [_jsonable(dict(r)) for r in rows]
        for r in recent:
            r['published_at'] = _iso(r.get('published_at'))
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office admin summary recent releases failed: %s', exc)
    gaps_by_kind = {}
    try:
        with chat_engine.connect() as conn:
            gaps_by_kind = {r[0]: int(r[1]) for r in conn.execute(text(
                "SELECT missing_kind, count(*) FROM office.config_gap WHERE status = 'open' "
                'GROUP BY missing_kind')).all()}
    except Exception:                                   # noqa: BLE001
        gaps_by_kind = {}
    anomalies = _anomaly_counts(24, 3)
    runs = {
        'total': _scalar('SELECT count(*) FROM qa.agent_run'),
        'last_24h': _scalar("SELECT count(*) FROM qa.agent_run "
                            "WHERE created_at >= now() - interval '24 hours'"),
        'failed_last_24h': _scalar(
            "SELECT count(*) FROM qa.agent_run WHERE status = 'failed' "
            "AND created_at >= now() - interval '24 hours'"),
    }
    return {
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'health': office_init.health(),
        'counts': counts,
        'releases': {'active': _jsonable(active), 'recent': recent},
        'gaps': {'open': counts.get('config_gaps', {}).get('open'),
                 'by_kind': gaps_by_kind},
        'unreconciled': {'count': anomalies.get('unreconciled')},
        'alerts': {'total': anomalies.get('action_alerts'),
                   'unread': anomalies.get('action_alerts_unread')},
        'anomalies': {'window_hours': 24, 'fail_threshold': 3, 'counts': anomalies},
        'runs': runs,
    }


# ══════════════════════════════════════════════════════════════════════
#  5) 异常告警只读查询/计数
# ══════════════════════════════════════════════════════════════════════

@router.get('/anomalies', summary='异常告警查询/计数（越权/批量/频繁失败/令牌重放/未对账/告警）')
def admin_anomalies(hours: int = Query(24, ge=1, le=720),
                    fail_threshold: int = Query(3, ge=1, le=100),
                    category: str | None = None,
                    limit: int = Query(50, ge=1, le=200),
                    actor: CurrentActor = Depends(_admin_audit)):
    _ensure_action_schema()
    since = datetime.now(timezone.utc) - timedelta(hours=int(hours))
    p = {'since': since, 'th': int(fail_threshold)}
    counts = _anomaly_counts(hours, fail_threshold)
    # 频繁失败分组（action_run）
    groups = []
    try:
        with chat_engine.connect() as conn:
            groups = [{
                'actor_login': r['actor_login'], 'action_id': r['action_id'],
                'count': int(r['n']), 'last_at': _iso(r['last_at']),
            } for r in conn.execute(text(
                "SELECT actor_login, action_id, count(*) AS n, max(created_at) AS last_at "
                "FROM ad_chat.action_run WHERE status = 'failed' AND created_at >= :since "
                'GROUP BY actor_login, action_id HAVING count(*) >= :th '
                'ORDER BY n DESC, last_at DESC LIMIT 50'), p).mappings().all()]
    except Exception as exc:                            # noqa: BLE001
        logger.warning('anomaly frequent groups failed: %s', exc)
    # 审计类异常明细（audit_log）
    rows = []
    try:
        with chat_engine.connect() as conn:
            rows = conn.execute(text(
                'SELECT id, actor_name, action, resource_type, resource_id, resource_name, '
                'detail, result, created_at FROM base.audit_log WHERE created_at >= :since AND ('
                "action IN ('token.replay','token.invalid','action.batch') OR ("
                "result = 'denied' AND action NOT IN ('token.replay','token.invalid',"
                "'action.batch','auth.login_failed')) OR (action LIKE 'action.%' "
                "AND result = 'failed' AND " + _PERM_TEXT + ')) '
                'ORDER BY created_at DESC, id DESC LIMIT 500'), {'since': since}
            ).mappings().all()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('anomaly audit query failed: %s', exc)
    its = []
    for r in rows:
        detail = r.get('detail') if isinstance(r.get('detail'), dict) else {}
        act = str(r.get('action') or '')
        result = str(r.get('result') or '')
        if act == 'token.replay':
            cat = 'token_replay'
        elif act == 'token.invalid':
            cat = 'token_invalid'
        elif act == 'action.batch':
            cat = 'batch'
        elif result == 'denied' or (
                act.startswith('action.') and result == 'failed'
                and any(x in json.dumps(detail, ensure_ascii=False)
                        for x in ('无权限', 'FORBIDDEN', '越权'))):
            cat = 'forbidden'
        else:
            cat = 'other'
        its.append({
            'category': cat, 'source': 'audit_log', 'id': int(r['id']),
            'at': _iso(r.get('created_at')), 'actor': r.get('actor_name') or '',
            'action': act, 'status': result,
            'object_type': r.get('resource_type') or '',
            'object_id': '' if r.get('resource_id') is None else str(r.get('resource_id')),
            'object_name': r.get('resource_name') or '',
            'detail': _clip_value(detail),
        })
    if category:
        its = [x for x in its if x['category'] == category]
    alerts = []
    try:
        with chat_engine.connect() as conn:
            alerts = [{
                'id': int(r['id']), 'run_id': int(r['run_id']),
                'recipient_login': r['recipient_login'], 'title': r['title'],
                'content': r['content'], 'read_at': _iso(r.get('read_at')),
                'created_at': _iso(r.get('created_at')),
            } for r in conn.execute(text(
                'SELECT id, run_id, recipient_login, title, content, read_at, created_at '
                'FROM ad_chat.action_alert ORDER BY created_at DESC, id DESC LIMIT 20'
            )).mappings().all()]
    except Exception as exc:                            # noqa: BLE001
        logger.warning('anomaly alerts query failed: %s', exc)
    return {
        'window_hours': int(hours), 'since': _iso(since),
        'fail_threshold': int(fail_threshold), 'counts': counts,
        'items': its[:limit], 'items_total': len(its),
        'frequent_failed': groups,
        'alerts': {'total': counts.get('action_alerts'),
                   'unread': counts.get('action_alerts_unread'), 'items': alerts},
    }
