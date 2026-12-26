# -*- coding: utf-8 -*-
"""管理后台-规则配置子路由（DATA-02）。

前缀 `/api/office/admin`；全部需功能码 `office.admin.config`。
- 规则：`/rules` CRUD、`/rules/{id}/versions`、confirm、publish（写 `cfg_release rules` 快照）
- 预警扫描：`POST /alerts/scan`（默认 dry-run 只返回命中；非 dry-run 才落待办/私聊）
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core.database import chat_engine
from app.core.deps import CurrentActor
from app.office import config as office_config
from app.office import policy as office_policy
from app.office import rules as office_rules

logger = logging.getLogger(__name__)
router = APIRouter(prefix='/office/admin', tags=['办公平台-管理-规则'])

_RULE_CODE_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_RULE_KINDS = ('prescreen', 'alert', 'quality')
_RULE_STATUS = ('draft', 'active', 'retired')
_SEVERITIES = ('info', 'warn', 'critical')


def _admin(actor: CurrentActor = Depends(
        office_policy.require_function('office.admin.config'))) -> CurrentActor:
    return actor


def _err(status: int, code: str, message: str):
    raise HTTPException(status_code=status, detail={'code': code, 'message': message})


def _raise_rule(exc: office_rules.RuleEvalError):
    raise HTTPException(status_code=exc.status,
                        detail={'code': exc.code, 'message': exc.message})


def _audit(action: str, actor: CurrentActor, *, resource_type: str, resource_id: int | None,
           resource_name: str, detail: dict) -> None:
    try:
        from app.core.database import SessionLocal
        from app.services import audit as audit_svc

        db = SessionLocal()
        try:
            audit_svc.log_action(db, actor=actor, action=action, resource_type=resource_type,
                                 resource_id=resource_id,
                                 resource_name=(resource_name or '')[:250],
                                 detail=detail, result='success', commit=True)
        finally:
            db.close()
    except Exception as exc:                            # noqa: BLE001 - 审计失败不回滚配置
        logger.warning('office rule admin audit failed (%s): %s', action, exc)


def _jsonb(value) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


def _row(row) -> dict:
    return dict(row) if row is not None else {}


# ── 规则定义 ────────────────────────────────────────────────────────────

class RuleIn(BaseModel):
    code: str
    name: str = ''
    kind: str = 'prescreen'
    scope: dict = Field(default_factory=dict)
    owner_login: str = ''
    status: str = 'draft'


class RulePatchIn(BaseModel):
    name: str | None = None
    kind: str | None = None
    scope: dict | None = None
    owner_login: str | None = None
    status: str | None = None


class RuleConfirmIn(BaseModel):
    note: str = ''


class RulePublishIn(BaseModel):
    version_id: int | None = None
    note: str = ''


class RuleVersionIn(BaseModel):
    condition: dict
    threshold: Any = Field(default_factory=dict)
    severity: str = 'warn'
    message_template: str = ''
    suggestion: str = ''
    basis_doc_id: int | None = None
    basis_clause: str = ''
    trigger: dict = Field(default_factory=dict)
    measure_refs: list = Field(default_factory=list)
    owner_login: str = ''
    effective_from: dt.datetime | None = None
    change_note: str = ''


def _rule_row(rule_id: int) -> dict:
    with chat_engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM office.rule_def WHERE id = :i'),
                           {'i': int(rule_id)}).mappings().first()
    if not row:
        _err(404, 'RULE_NOT_FOUND', '规则不存在：%s' % rule_id)
    return dict(row)


def _get_version(rule_id: int, version_id: int) -> dict:
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            'SELECT * FROM office.rule_version WHERE id = :v AND rule_id = :r'),
            {'v': int(version_id), 'r': int(rule_id)}).mappings().first()
    if not row:
        _err(404, 'RULE_VERSION_NOT_FOUND', '规则版本不存在：%s' % version_id)
    return dict(row)


def _validate_version(data: dict) -> dict:
    try:
        condition = office_rules.validate_condition(data.get('condition'))
    except office_rules.RuleValidationError as exc:
        _err(400, 'BAD_RULE_CONDITION', '规则条件不合法：%s' % exc.message)
    try:
        trigger = office_rules.validate_trigger(data.get('trigger'))
    except office_rules.RuleValidationError as exc:
        _err(400, 'BAD_TRIGGER', '规则触发配置不合法：%s' % exc.message)
    severity = str(data.get('severity') or 'warn').strip()
    if severity not in _SEVERITIES:
        _err(400, 'BAD_SEVERITY', 'severity 只能是 %s' % '/'.join(_SEVERITIES))
    threshold = data.get('threshold')
    if threshold is None:
        threshold = {}
    measure_refs = data.get('measure_refs') or []
    if not isinstance(measure_refs, list):
        _err(400, 'BAD_MEASURE_REFS', 'measure_refs 必须是数组')
    basis_doc_id = data.get('basis_doc_id')
    if basis_doc_id is not None:
        try:
            basis_doc_id = int(basis_doc_id)
        except (TypeError, ValueError):
            _err(400, 'BAD_BASIS_DOC', 'basis_doc_id 必须是整数')
    synonyms = {
        'condition': condition, 'threshold': threshold, 'severity': severity,
        'message_template': str(data.get('message_template') or ''),
        'suggestion': str(data.get('suggestion') or ''),
        'basis_doc_id': basis_doc_id,
        'basis_clause': str(data.get('basis_clause') or '')[:120],
        'trigger': trigger, 'measure_refs': measure_refs,
        'owner_login': str(data.get('owner_login') or ''),
        'change_note': str(data.get('change_note') or ''),
    }
    return synonyms


def _validate_rule(data: dict):
    if 'code' in data:
        code = str(data.get('code') or '').strip()
        if not _RULE_CODE_RE.match(code):
            _err(400, 'BAD_RULE_CODE', '规则编码只能是字母/数字/下划线/短横线（1~64 位，不能含冒号）')
        data['code'] = code
    if 'kind' in data:
        kind = str(data.get('kind') or '').strip()
        if kind not in _RULE_KINDS:
            _err(400, 'BAD_RULE_KIND', '规则类型只能是 %s' % '/'.join(_RULE_KINDS))
        data['kind'] = kind
    if 'status' in data:
        status = str(data.get('status') or '').strip()
        if status not in _RULE_STATUS:
            _err(400, 'BAD_RULE_STATUS', '规则状态只能是 %s' % '/'.join(_RULE_STATUS))
        data['status'] = status
    if 'scope' in data and data.get('scope') is not None and not isinstance(data.get('scope'), dict):
        _err(400, 'BAD_RULE_SCOPE', 'scope 必须是对象')
    return data


@router.get('/rules', summary='规则列表')
def rules_list(kind: str | None = None, status: str | None = None, q: str | None = None,
               limit: int = 50, offset: int = 0,
               actor: CurrentActor = Depends(_admin)):
    limit = max(1, min(int(limit or 50), 100))
    offset = max(0, int(offset or 0))
    where, params = [], {}
    if kind:
        where.append('r.kind = :kind')
        params['kind'] = kind
    if status:
        where.append('r.status = :status')
        params['status'] = status
    if q:
        where.append('(r.code ILIKE :q OR r.name ILIKE :q)')
        params['q'] = '%%%s%%' % q
    wsql = (' WHERE ' + ' AND '.join(where)) if where else ''
    base = ' FROM office.rule_def r LEFT JOIN office.rule_version v ON v.id = r.current_version_id'
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*) FROM office.rule_def r' + wsql),
                                 params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT r.*, v.version_no AS current_version_no, v.severity AS current_severity '
            + base + wsql + ' ORDER BY r.id DESC LIMIT :lim OFFSET :off'),
            {**params, 'lim': limit, 'off': offset}).mappings().all()
    return {'items': [_row(r) for r in rows], 'total': total, 'limit': limit, 'offset': offset}


@router.post('/rules', summary='新增规则')
def rule_create(body: RuleIn, actor: CurrentActor = Depends(_admin)):
    data = _validate_rule(body.model_dump())
    with chat_engine.begin() as conn:
        exists = conn.execute(text('SELECT 1 FROM office.rule_def WHERE code = :c'),
                              {'c': data['code']}).first()
        if exists:
            _err(409, 'RULE_CODE_EXISTS', '规则编码已存在：%s' % data['code'])
        row = conn.execute(text("""
            INSERT INTO office.rule_def (code, name, kind, scope, owner_login, status)
            VALUES (:code, :name, :kind, CAST(:scope AS jsonb), :owner, :status)
            RETURNING *"""), {
            'code': data['code'], 'name': data.get('name') or '', 'kind': data['kind'],
            'scope': _jsonb(data.get('scope') or {}),
            'owner': data.get('owner_login') or actor.username,
            'status': data.get('status') or 'draft',
        }).mappings().first()
    out = _row(row)
    _audit('rule.create', actor, resource_type='office_rule_def', resource_id=out['id'],
           resource_name=out['code'], detail={'kind': out['kind']})
    return out


@router.get('/rules/{rule_id}', summary='规则详情（含版本）')
def rule_get(rule_id: int, actor: CurrentActor = Depends(_admin)):
    rule = _rule_row(rule_id)
    with chat_engine.connect() as conn:
        versions = conn.execute(text(
            'SELECT * FROM office.rule_version WHERE rule_id = :r '
            'ORDER BY version_no DESC, id DESC'), {'r': int(rule_id)}).mappings().all()
    return {**rule, 'versions': [_row(v) for v in versions]}


@router.patch('/rules/{rule_id}', summary='修改规则基础信息')
def rule_patch(rule_id: int, body: RulePatchIn, actor: CurrentActor = Depends(_admin)):
    rule = _rule_row(rule_id)
    data = body.model_dump(exclude_unset=True)
    if not data:
        return rule
    _validate_rule(data)
    sets, params = [], {}
    for key in ('name', 'kind', 'owner_login', 'status'):
        if key in data:
            sets.append('%s = :%s' % (key, key))
            params[key] = data[key]
    if 'scope' in data:
        sets.append('scope = CAST(:scope AS jsonb)')
        params['scope'] = _jsonb(data.get('scope') or {})
    params['id'] = int(rule_id)
    with chat_engine.begin() as conn:
        row = conn.execute(text(
            'UPDATE office.rule_def SET ' + ', '.join(sets) +
            ', updated_at = now() WHERE id = :id RETURNING *'), params).mappings().first()
    out = _row(row)
    if out.get('current_version_id'):
        try:
            office_config.publish_domains(['rules'], actor, note='rule update %s' % out['code'])
        except office_config.ConfigError as exc:
            raise HTTPException(status_code=exc.status,
                                detail={'code': exc.code, 'message': exc.message})
    _audit('rule.update', actor, resource_type='office_rule_def', resource_id=int(rule_id),
           resource_name=str(out.get('code') or ''), detail={'fields': sorted(data.keys())})
    return out


@router.delete('/rules/{rule_id}', summary='删除规则')
def rule_delete(rule_id: int, actor: CurrentActor = Depends(_admin)):
    rule = _rule_row(rule_id)
    with chat_engine.begin() as conn:
        conn.execute(text('DELETE FROM office.rule_def WHERE id = :i'), {'i': int(rule_id)})
    try:
        office_config.publish_domains(['rules'], actor, note='rule delete %s' % rule.get('code'))
    except office_config.ConfigError:
        pass
    _audit('rule.delete', actor, resource_type='office_rule_def', resource_id=int(rule_id),
           resource_name=str(rule.get('code') or ''), detail={'kind': rule.get('kind')})
    return {'ok': True, 'id': int(rule_id)}


@router.get('/rules/{rule_id}/versions', summary='规则版本列表')
def rule_versions_list(rule_id: int, actor: CurrentActor = Depends(_admin)):
    _rule_row(rule_id)
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            'SELECT * FROM office.rule_version WHERE rule_id = :r '
            'ORDER BY version_no DESC, id DESC'), {'r': int(rule_id)}).mappings().all()
    return {'items': [_row(r) for r in rows], 'total': len(rows)}


@router.post('/rules/{rule_id}/versions', summary='新增规则版本（草稿）')
def rule_version_create(rule_id: int, body: RuleVersionIn,
                        actor: CurrentActor = Depends(_admin)):
    rule = _rule_row(rule_id)
    data = _validate_version(body.model_dump())
    if not data.get('owner_login'):
        data['owner_login'] = rule.get('owner_login') or actor.username
    with chat_engine.begin() as conn:
        next_no = int(conn.execute(text(
            'SELECT COALESCE(MAX(version_no), 0) + 1 FROM office.rule_version '
            'WHERE rule_id = :r'), {'r': int(rule_id)}).scalar() or 1)
        row = conn.execute(text("""
            INSERT INTO office.rule_version
                (rule_id, version_no, status, condition, threshold, severity,
                 message_template, suggestion, basis_doc_id, basis_clause, trigger,
                 measure_refs, owner_login, effective_from, change_note)
            VALUES (:r, :no, 'draft', CAST(:cond AS jsonb), CAST(:thr AS jsonb), :sev,
                    :msg, :sug, :bdi, :bcl, CAST(:trig AS jsonb), CAST(:mref AS jsonb),
                    :owner, :eff, :note)
            RETURNING *"""), {
            'r': int(rule_id), 'no': next_no, 'cond': _jsonb(data['condition']),
            'thr': _jsonb(data['threshold']), 'sev': data['severity'],
            'msg': data['message_template'], 'sug': data['suggestion'],
            'bdi': data['basis_doc_id'], 'bcl': data['basis_clause'],
            'trig': _jsonb(data['trigger']), 'mref': _jsonb(data['measure_refs']),
            'owner': data['owner_login'], 'eff': body.effective_from,
            'note': data['change_note'],
        }).mappings().first()
    out = _row(row)
    _audit('rule.update', actor, resource_type='office_rule_version', resource_id=out['id'],
           resource_name=str(rule.get('code') or ''), detail={'version_no': next_no})
    return out


@router.post('/rules/{rule_id}/versions/{version_id}/confirm', summary='责任人确认规则版本')
def rule_version_confirm(rule_id: int, version_id: int,
                         body: RuleConfirmIn | None = None,
                         actor: CurrentActor = Depends(_admin)):
    rule = _rule_row(rule_id)
    version = _get_version(rule_id, version_id)
    owner = str(version.get('owner_login') or rule.get('owner_login') or '').strip()
    if owner and owner != str(actor.username):
        _err(403, 'NOT_RULE_OWNER', '只有规则责任人（%s）可以确认该规则' % owner)
    if str(version.get('status') or '') != 'draft':
        _err(409, 'RULE_STATE', '只有 draft 版本可以确认（当前：%s）' % version.get('status'))
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE office.rule_version
               SET status = 'confirmed', confirmed_by = :by, confirmed_at = now(),
                   updated_at = now()
             WHERE id = :v RETURNING *"""), {'v': int(version_id), 'by': actor.username}
        ).mappings().first()
    out = _row(row)
    _audit('rule.confirm', actor, resource_type='office_rule_version',
           resource_id=int(version_id), resource_name=str(rule.get('code') or ''),
           detail={'version_no': version.get('version_no')})
    return out


@router.post('/rules/{rule_id}/publish', summary='发布规则版本并写 rules 快照')
def rule_version_publish(rule_id: int, body: RulePublishIn | None = None,
                         actor: CurrentActor = Depends(_admin)):
    rule = _rule_row(rule_id)
    body = body or RulePublishIn()
    version_id = body.version_id
    if version_id is None:
        version_id = rule.get('current_version_id')
    if version_id is None:
        with chat_engine.connect() as conn:
            version_id = conn.execute(text(
                "SELECT id FROM office.rule_version WHERE rule_id = :r "
                "AND status = 'confirmed' ORDER BY version_no DESC LIMIT 1"),
                {'r': int(rule_id)}).scalar()
    if version_id is None:
        _err(409, 'RULE_NOT_CONFIRMED', '没有可发布的已确认规则版本')
    version = _get_version(rule_id, int(version_id))
    status = str(version.get('status') or '')
    if status == 'draft':
        _err(409, 'RULE_NOT_CONFIRMED', '规则版本未确认（需先 confirm）')
    if status == 'retired':
        _err(409, 'RULE_STATE', '已退役版本不能再发布')
    if status not in ('confirmed', 'published'):
        _err(409, 'RULE_STATE', '规则版本状态不可发布：%s' % status)
    with chat_engine.begin() as conn:
        cur = conn.execute(text(
            'SELECT current_version_id FROM office.rule_def WHERE id = :i FOR UPDATE'),
            {'i': int(rule_id)}).mappings().first()
        prev_id = cur.get('current_version_id') if cur else None
        if status == 'confirmed':
            conn.execute(text(
                "UPDATE office.rule_version SET status = 'retired', updated_at = now() "
                "WHERE rule_id = :r AND id <> :v AND status = 'published'"),
                {'r': int(rule_id), 'v': int(version_id)})
            conn.execute(text("""
                UPDATE office.rule_version
                   SET status = 'published', published_by = :by, published_at = now(),
                       updated_at = now()
                 WHERE id = :v"""), {'v': int(version_id), 'by': actor.username})
        conn.execute(text(
            "UPDATE office.rule_def SET current_version_id = :v, status = 'active', "
            'updated_at = now() WHERE id = :r'), {'v': int(version_id), 'r': int(rule_id)})
    try:
        detail = office_config.publish_domains_detail(
            ['rules'], actor,
            note=body.note or ('publish rule %s v%s' % (rule.get('code'),
                                                        version.get('version_no'))))
    except office_config.ConfigError as exc:
        raise HTTPException(status_code=exc.status,
                            detail={'code': exc.code, 'message': exc.message})
    except Exception as exc:                            # noqa: BLE001
        _err(500, 'CONFIG_PUBLISH_FAILED', '规则发布失败：%s' % str(exc)[:300])
    updated_rule = _rule_row(rule_id)
    updated_version = _get_version(rule_id, int(version_id))
    _audit('rule.publish', actor, resource_type='office_rule_def', resource_id=int(rule_id),
           resource_name=str(rule.get('code') or ''),
           detail={'version_id': int(version_id), 'version_no': version.get('version_no'),
                   'batch_id': detail.get('batch_id'), 'previous_version_id': prev_id})
    return {
        'rule': updated_rule, 'version': updated_version,
        'batch_id': detail.get('batch_id'), 'releases': detail.get('releases') or [],
        'active': detail.get('active') or [],
        'release': {'batch_id': detail.get('batch_id'),
                    'releases': detail.get('releases') or [],
                    'active': detail.get('active') or []},
    }


@router.post('/rules/{rule_id}/versions/{version_id}/publish',
             summary='按版本号发布规则版本（与 /rules/{id}/publish 等价）')
def rule_version_publish_at(rule_id: int, version_id: int,
                            body: RuleConfirmIn | None = None,
                            actor: CurrentActor = Depends(_admin)):
    return rule_version_publish(
        rule_id, RulePublishIn(version_id=int(version_id),
                               note=(body.note if body else '')), actor)


# ── 预警扫描 ────────────────────────────────────────────────────────────

class ScanIn(BaseModel):
    dry_run: bool = True
    rule_code: str | None = None
    force: bool = True
    now: str | None = None


@router.post('/alerts/scan', summary='立即扫描预警规则（默认 dry-run）')
def alerts_scan(body: ScanIn | None = None, actor: CurrentActor = Depends(_admin)):
    from app.office.modules import alert as alert_module

    body = body or ScanIn()
    try:
        out = alert_module.scan(dry_run=body.dry_run, actor=actor, rule_code=body.rule_code,
                                now=body.now, trigger='manual', force=body.force)
    except office_rules.RuleEvalError as exc:
        _raise_rule(exc)
    _audit('alert.scan', actor, resource_type='office_rule_def', resource_id=None,
           resource_name=body.rule_code or 'all',
           detail={'dry_run': bool(body.dry_run), 'hits': out.get('hits'),
                   'created': out.get('created'), 'evaluated': out.get('evaluated')})
    return out
