# -*- coding: utf-8 -*-
"""管理后台-系统配置子路由（CORE-01 发布/回滚 + CORE-02 权限配置）。

前缀 `/api/office/admin`；全部需功能码 `office.admin.config`（CORE-01 起从旧的
`system:config` 切到 office 功能码）。
- 发布/回滚：`/releases`、`/releases/active`、`/releases/{batch_id}/rollback`
- 功能权限：`/function-grants`（列表 / 批量保存 / 单个改）
- 数据权限：`/data-policies`（列表 / 新建 / 改 / 启停）
- 文档权限：`/doc-policies`（列表 / 新建 / 改 / 启停）
写操作均写 `base.audit_log`（`grant.update` / `policy.update`）。
"""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core.database import chat_engine
from app.core.deps import CurrentActor
from app.office import config as office_config
from app.office import policy as office_policy
from app.office.constants import FUNCTION_CODES

logger = logging.getLogger(__name__)
router = APIRouter(prefix='/office/admin', tags=['办公平台-管理-系统'])

_ADMIN_FUNCTION = 'office.admin.config'


def _admin(actor: CurrentActor = Depends(
        office_policy.require_function(_ADMIN_FUNCTION))) -> CurrentActor:
    """管理守卫：功能码 office.admin.config（CORE-02 起从 system:config 切换）。"""
    return actor


def _err(status: int, code: str, message: str):
    raise HTTPException(status_code=status, detail={'code': code, 'message': message})


def _raise(exc: office_config.ConfigError):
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
                                 resource_id=resource_id, resource_name=(resource_name or '')[:250],
                                 detail=detail, result='success', commit=True)
        finally:
            db.close()
    except Exception as exc:                            # noqa: BLE001 - 审计失败不回滚配置
        logger.warning('office admin audit failed (%s): %s', action, exc)


def _jsonb(v) -> str:
    return json.dumps(v if v is not None else {}, ensure_ascii=False, default=str)


# ══════════════════════════════════════════════════════════════════════
#  CORE-01：配置发布 / 回滚 / 当前生效
# ══════════════════════════════════════════════════════════════════════

class ReleaseIn(BaseModel):
    domains: list[str] = Field(default_factory=list)
    note: str = ''
    dry_run: bool = False


class RollbackIn(BaseModel):
    note: str = ''


@router.get('/releases/active', summary='当前生效的配置发布（按域）')
def releases_active(actor: CurrentActor = Depends(_admin)):
    return {'items': office_config.list_active()}


@router.get('/releases', summary='配置发布记录（不可变快照列表）')
def releases_list(domain: str | None = None,
                  limit: int = Query(20, ge=1, le=100),
                  offset: int = Query(0, ge=0),
                  actor: CurrentActor = Depends(_admin)):
    try:
        return office_config.list_releases(domain=domain, limit=limit, offset=offset)
    except office_config.ConfigError as exc:
        _raise(exc)


@router.post('/releases', summary='发布配置（生成 cfg_release 快照并切 cfg_active）')
def releases_publish(body: ReleaseIn, actor: CurrentActor = Depends(_admin)):
    try:
        return office_config.publish_domains_detail(
            body.domains, actor, note=body.note, dry_run=body.dry_run)
    except office_config.ConfigError as exc:
        _raise(exc)


@router.post('/releases/{batch_id}/rollback', summary='回滚配置（把 cfg_active 指回该批次旧快照）')
def releases_rollback(batch_id: str, body: RollbackIn | None = None,
                      actor: CurrentActor = Depends(_admin)):
    try:
        return office_config.rollback_release(
            batch_id, actor, note=(body.note if body else ''))
    except office_config.ConfigError as exc:
        _raise(exc)


# ══════════════════════════════════════════════════════════════════════
#  CORE-02：功能权限（office.function_grant）
# ══════════════════════════════════════════════════════════════════════

class GrantItem(BaseModel):
    role_code: str = Field(min_length=1, max_length=64)
    function_code: str = Field(min_length=1, max_length=64)
    allowed: bool = True


class GrantsIn(BaseModel):
    items: list[GrantItem] = Field(default_factory=list)
    note: str = ''


class GrantPatchIn(BaseModel):
    allowed: bool


_GRANT_COLS = 'id, role_code, function_code, allowed, updated_by, created_at, updated_at'


def _grant_row(row) -> dict:
    return dict(row) if row is not None else None


def _norm_grant_item(item: GrantItem) -> dict:
    role = str(item.role_code or '').strip()
    code = str(item.function_code or '').strip()
    if not role:
        _err(400, 'BAD_ROLE_CODE', 'role_code 不能为空')
    if code not in FUNCTION_CODES:
        _err(400, 'BAD_FUNCTION_CODE', '未知功能码：%s' % code)
    return {'role_code': role, 'function_code': code, 'allowed': bool(item.allowed)}


def _upsert_grant(conn, actor: CurrentActor, item: dict) -> dict:
    row = conn.execute(text("""
        INSERT INTO office.function_grant (role_code, function_code, allowed, updated_by)
        VALUES (:r, :c, :a, :by)
        ON CONFLICT (role_code, function_code) DO UPDATE
           SET allowed = EXCLUDED.allowed, updated_by = EXCLUDED.updated_by,
               updated_at = now()
        RETURNING """ + _GRANT_COLS), {
        'r': item['role_code'], 'c': item['function_code'],
        'a': bool(item['allowed']), 'by': actor.username,
    }).mappings().first()
    return _grant_row(row)


@router.get('/function-grants', summary='功能码授予列表（角色→功能码）')
def grants_list(role_code: str | None = None, function_code: str | None = None,
                actor: CurrentActor = Depends(_admin)):
    where, params = [], {}
    if role_code:
        where.append('role_code = :r')
        params['r'] = str(role_code).strip()
    if function_code:
        where.append('function_code = :c')
        params['c'] = str(function_code).strip()
    sql = 'SELECT ' + _GRANT_COLS + ' FROM office.function_grant'
    if where:
        sql += ' WHERE ' + ' AND '.join(where)
    sql += ' ORDER BY role_code, function_code'
    with chat_engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(text(sql), params).mappings().all()]
    return {'items': rows, 'total': len(rows), 'codes': list(FUNCTION_CODES)}


@router.put('/function-grants', summary='批量保存功能码授予（有则改、无则增）')
def grants_save(body: GrantsIn, actor: CurrentActor = Depends(_admin)):
    if not body.items:
        _err(400, 'BAD_GRANTS', 'items 不能为空')
    items = [_norm_grant_item(x) for x in body.items]
    saved = []
    with chat_engine.begin() as conn:
        for it in items:
            saved.append(_upsert_grant(conn, actor, it))
    _audit('grant.update', actor, resource_type='office_function_grant',
           resource_id=saved[0]['id'] if saved else None,
           resource_name='bulk:%d' % len(saved),
           detail={'action': 'bulk_upsert', 'items': items, 'note': (body.note or '')[:500]})
    return {'items': saved, 'updated': len(saved)}


@router.patch('/function-grants/{grant_id}', summary='启用/停用一条功能码授予')
def grants_patch(grant_id: int, body: GrantPatchIn,
                 actor: CurrentActor = Depends(_admin)):
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE office.function_grant
               SET allowed = :a, updated_by = :by, updated_at = now()
             WHERE id = :i
            RETURNING """ + _GRANT_COLS), {
            'a': bool(body.allowed), 'by': actor.username, 'i': int(grant_id),
        }).mappings().first()
    if row is None:
        _err(404, 'GRANT_NOT_FOUND', '没有这条功能码授予：%s' % grant_id)
    out = _grant_row(row)
    _audit('grant.update', actor, resource_type='office_function_grant',
           resource_id=out['id'],
           resource_name='%s:%s' % (out['role_code'], out['function_code']),
           detail={'action': 'set_allowed', 'role_code': out['role_code'],
                   'function_code': out['function_code'], 'allowed': out['allowed']})
    return out


# ══════════════════════════════════════════════════════════════════════
#  CORE-02：数据权限策略（office.data_policy）
# ══════════════════════════════════════════════════════════════════════

class DataPolicyIn(BaseModel):
    subject_type: str = 'all'
    subject_value: str = ''
    dataset_id: int | None = None
    metric_code: str | None = None
    scope_kind: str = 'all'
    scope_expr: list[dict] | None = None
    field_masks: dict[str, str] = Field(default_factory=dict)
    row_limit: int = 2000
    enabled: bool = True


class DataPolicyPatchIn(BaseModel):
    subject_type: str | None = None
    subject_value: str | None = None
    dataset_id: int | None = None
    metric_code: str | None = None
    scope_kind: str | None = None
    scope_expr: list[dict] | None = None
    field_masks: dict[str, str] | None = None
    row_limit: int | None = None
    enabled: bool | None = None


class EnabledIn(BaseModel):
    enabled: bool


_DP_COLS = ('id, subject_type, subject_value, dataset_id, metric_code, scope_kind, '
            'scope_expr, field_masks, row_limit, enabled, updated_by, created_at, updated_at')


def _norm_data_policy(data: dict) -> dict:
    subject_type = str(data.get('subject_type') or '').strip()
    if subject_type not in office_policy.SUBJECT_TYPES:
        _err(400, 'BAD_SUBJECT_TYPE',
             'subject_type 只能是 %s' % '/'.join(office_policy.SUBJECT_TYPES))
    subject_value = str(data.get('subject_value') or '').strip()
    if subject_type == 'all':
        subject_value = ''
    elif not subject_value:
        _err(400, 'BAD_SUBJECT_VALUE', 'subject_type=%s 时必须填 subject_value' % subject_type)
    scope_kind = str(data.get('scope_kind') or 'all').strip()
    if scope_kind not in office_policy.SCOPE_KINDS:
        _err(400, 'BAD_SCOPE_KIND', 'scope_kind 只能是 %s' % '/'.join(office_policy.SCOPE_KINDS))
    if scope_kind == 'self':
        _err(400, 'BAD_SCOPE_KIND',
             '业务表不支持按本人（self）范围过滤（RES-01），请改配 org/unit/dept_tree')
    dataset_id = data.get('dataset_id')
    if dataset_id is not None:
        try:
            dataset_id = int(dataset_id)
        except (TypeError, ValueError):
            _err(400, 'BAD_DATASET', 'dataset_id 必须是整数')
        with chat_engine.connect() as conn:
            exists = conn.execute(text('SELECT 1 FROM office.ds_dataset WHERE id = :i'),
                                  {'i': dataset_id}).scalar()
        if not exists:
            _err(400, 'BAD_DATASET', '没有这个数据集：%s' % dataset_id)
    metric_code = data.get('metric_code')
    metric_code = str(metric_code).strip() if metric_code else None
    if scope_kind == 'custom':
        try:
            expr = office_policy.validate_scope_expr(data.get('scope_expr'))
        except office_policy.PolicyError as exc:
            raise HTTPException(status_code=exc.status,
                                detail={'code': exc.code, 'message': exc.message})
        if not expr:
            _err(400, 'BAD_SCOPE_EXPR', 'custom 范围必须配置非空的 scope_expr')
    else:
        expr = []
    masks = data.get('field_masks') or {}
    if not isinstance(masks, dict):
        _err(400, 'BAD_FIELD_MASKS', 'field_masks 必须是 {字段: 规则}')
    masks_out = {}
    allowed_rules = set(office_policy.MASK_RULES) | set(office_policy.MASK_RULE_ALIASES)
    for k, v in masks.items():
        rule = str(v or '').strip().lower()
        if not str(k).strip() or rule not in allowed_rules:
            _err(400, 'BAD_FIELD_MASKS',
                 'field_masks 规则只能是 %s（字段 %s）' % ('/'.join(sorted(allowed_rules)), k))
        masks_out[str(k).strip()] = rule
    try:
        row_limit = int(data.get('row_limit') if data.get('row_limit') is not None else 2000)
    except (TypeError, ValueError):
        _err(400, 'BAD_ROW_LIMIT', 'row_limit 必须是整数')
    if row_limit < 1 or row_limit > 5000:
        _err(400, 'BAD_ROW_LIMIT', 'row_limit 必须在 1~5000 之间')
    return {
        'subject_type': subject_type, 'subject_value': subject_value,
        'dataset_id': dataset_id, 'metric_code': metric_code,
        'scope_kind': scope_kind, 'scope_expr': expr, 'field_masks': masks_out,
        'row_limit': row_limit, 'enabled': bool(data.get('enabled', True)),
    }


def _dp_out(row) -> dict:
    return dict(row) if row is not None else None


@router.get('/data-policies', summary='数据权限策略列表')
def data_policies_list(subject_type: str | None = None,
                       subject_value: str | None = None,
                       dataset_id: int | None = None,
                       metric_code: str | None = None,
                       scope_kind: str | None = None,
                       enabled: bool | None = None,
                       actor: CurrentActor = Depends(_admin)):
    where, params = [], {}
    if subject_type:
        where.append('subject_type = :st')
        params['st'] = subject_type
    if subject_value is not None and subject_value != '':
        where.append('subject_value = :sv')
        params['sv'] = subject_value
    if dataset_id is not None:
        where.append('dataset_id = :di')
        params['di'] = int(dataset_id)
    if metric_code:
        where.append('metric_code = :mc')
        params['mc'] = metric_code
    if scope_kind:
        where.append('scope_kind = :sk')
        params['sk'] = scope_kind
    if enabled is not None:
        where.append('enabled = :en')
        params['en'] = 1 if enabled else 0
    sql = 'SELECT ' + _DP_COLS + ' FROM office.data_policy'
    if where:
        sql += ' WHERE ' + ' AND '.join(where)
    sql += ' ORDER BY id'
    with chat_engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(text(sql), params).mappings().all()]
    return {'items': rows, 'total': len(rows)}


@router.post('/data-policies', summary='新建数据权限策略')
def data_policies_create(body: DataPolicyIn, actor: CurrentActor = Depends(_admin)):
    data = _norm_data_policy(body.model_dump())
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            INSERT INTO office.data_policy
                (subject_type, subject_value, dataset_id, metric_code, scope_kind,
                 scope_expr, field_masks, row_limit, enabled, updated_by)
            VALUES (:st, :sv, :di, :mc, :sk, CAST(:expr AS jsonb), CAST(:masks AS jsonb),
                    :rl, :en, :by)
            RETURNING """ + _DP_COLS), {
            'st': data['subject_type'], 'sv': data['subject_value'],
            'di': data['dataset_id'], 'mc': data['metric_code'],
            'sk': data['scope_kind'], 'expr': _jsonb(data['scope_expr']),
            'masks': _jsonb(data['field_masks']), 'rl': data['row_limit'],
            'en': 1 if data['enabled'] else 0, 'by': actor.username,
        }).mappings().first()
    out = _dp_out(row)
    _audit('policy.update', actor, resource_type='office_data_policy', resource_id=out['id'],
           resource_name='data_policy:%s' % out['id'],
           detail={'kind': 'data_policy', 'action': 'create', 'after': data})
    return out


@router.patch('/data-policies/{policy_id}', summary='修改数据权限策略')
def data_policies_patch(policy_id: int, body: DataPolicyPatchIn,
                        actor: CurrentActor = Depends(_admin)):
    patch = body.model_dump(exclude_unset=True)
    with chat_engine.begin() as conn:
        cur = conn.execute(text('SELECT ' + _DP_COLS + ' FROM office.data_policy WHERE id = :i'),
                           {'i': int(policy_id)}).mappings().first()
        if cur is None:
            _err(404, 'POLICY_NOT_FOUND', '没有这条数据权限策略：%s' % policy_id)
        before = dict(cur)
        merged = {k: before.get(k) for k in (
            'subject_type', 'subject_value', 'dataset_id', 'metric_code', 'scope_kind',
            'scope_expr', 'field_masks', 'row_limit', 'enabled')}
        merged.update(patch)
        data = _norm_data_policy(merged)
        row = conn.execute(text("""
            UPDATE office.data_policy
               SET subject_type = :st, subject_value = :sv, dataset_id = :di,
                   metric_code = :mc, scope_kind = :sk, scope_expr = CAST(:expr AS jsonb),
                   field_masks = CAST(:masks AS jsonb), row_limit = :rl, enabled = :en,
                   updated_by = :by, updated_at = now()
             WHERE id = :i
            RETURNING """ + _DP_COLS), {
            'st': data['subject_type'], 'sv': data['subject_value'],
            'di': data['dataset_id'], 'mc': data['metric_code'],
            'sk': data['scope_kind'], 'expr': _jsonb(data['scope_expr']),
            'masks': _jsonb(data['field_masks']), 'rl': data['row_limit'],
            'en': 1 if data['enabled'] else 0, 'by': actor.username,
            'i': int(policy_id),
        }).mappings().first()
    out = _dp_out(row)
    _audit('policy.update', actor, resource_type='office_data_policy', resource_id=out['id'],
           resource_name='data_policy:%s' % out['id'],
           detail={'kind': 'data_policy', 'action': 'update', 'patch': patch})
    return out


def _data_policy_toggle(policy_id: int, enabled: bool, actor: CurrentActor) -> dict:
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE office.data_policy
               SET enabled = :en, updated_by = :by, updated_at = now()
             WHERE id = :i
            RETURNING """ + _DP_COLS), {
            'en': 1 if enabled else 0, 'by': actor.username, 'i': int(policy_id),
        }).mappings().first()
    if row is None:
        _err(404, 'POLICY_NOT_FOUND', '没有这条数据权限策略：%s' % policy_id)
    out = _dp_out(row)
    _audit('policy.update', actor, resource_type='office_data_policy', resource_id=out['id'],
           resource_name='data_policy:%s' % out['id'],
           detail={'kind': 'data_policy', 'action': 'enable' if enabled else 'disable'})
    return out


@router.post('/data-policies/{policy_id}/enable', summary='启用数据权限策略')
def data_policies_enable(policy_id: int, actor: CurrentActor = Depends(_admin)):
    return _data_policy_toggle(policy_id, True, actor)


@router.post('/data-policies/{policy_id}/disable', summary='停用数据权限策略')
def data_policies_disable(policy_id: int, actor: CurrentActor = Depends(_admin)):
    return _data_policy_toggle(policy_id, False, actor)


# ══════════════════════════════════════════════════════════════════════
#  CORE-02：文档权限（office.doc_policy）
# ══════════════════════════════════════════════════════════════════════

class DocPolicyIn(BaseModel):
    doc_id: int | None = None
    kb_id: int | None = None
    subject_type: str = 'role'
    subject_value: str = ''
    effect: str = 'allow'
    sensitive_level: str = 'none'
    enabled: bool = True


class DocPolicyPatchIn(BaseModel):
    doc_id: int | None = None
    kb_id: int | None = None
    subject_type: str | None = None
    subject_value: str | None = None
    effect: str | None = None
    sensitive_level: str | None = None
    enabled: bool | None = None


_DPOL_COLS = ('id, doc_id, kb_id, subject_type, subject_value, effect, sensitive_level, '
              'enabled, updated_by, created_at, updated_at')
_DOC_SUBJECTS = ('role', 'user', 'org')
_DOC_LEVELS = ('none', 'internal', 'sensitive', 'secret')


def _norm_doc_policy(data: dict) -> dict:
    doc_id = data.get('doc_id')
    kb_id = data.get('kb_id')
    if doc_id is not None:
        try:
            doc_id = int(doc_id)
        except (TypeError, ValueError):
            _err(400, 'BAD_DOC_ID', 'doc_id 必须是整数')
    if kb_id is not None:
        try:
            kb_id = int(kb_id)
        except (TypeError, ValueError):
            _err(400, 'BAD_KB_ID', 'kb_id 必须是整数')
    if doc_id is None and kb_id is None:
        _err(400, 'BAD_DOC_POLICY_TARGET', 'doc_id 与 kb_id 至少填一个')
    if doc_id is None:
        doc_id = None
    if kb_id is None:
        kb_id = None
    subject_type = str(data.get('subject_type') or '').strip()
    if subject_type not in _DOC_SUBJECTS:
        _err(400, 'BAD_SUBJECT_TYPE', 'subject_type 只能是 role/user/org')
    subject_value = str(data.get('subject_value') or '').strip()
    if not subject_value:
        _err(400, 'BAD_SUBJECT_VALUE', 'subject_value 不能为空')
    effect = str(data.get('effect') or 'allow').strip().lower()
    if effect not in office_policy.DOC_EFFECTS:
        _err(400, 'BAD_EFFECT', 'effect 只能是 allow/deny')
    level = str(data.get('sensitive_level') or 'none').strip().lower()
    if level not in _DOC_LEVELS:
        _err(400, 'BAD_SENSITIVE_LEVEL', 'sensitive_level 只能是 %s' % '/'.join(_DOC_LEVELS))
    return {
        'doc_id': doc_id, 'kb_id': kb_id, 'subject_type': subject_type,
        'subject_value': subject_value, 'effect': effect, 'sensitive_level': level,
        'enabled': bool(data.get('enabled', True)),
    }


def _dp_out_doc(row) -> dict:
    return dict(row) if row is not None else None


@router.get('/doc-policies', summary='文档权限规则列表')
def doc_policies_list(doc_id: int | None = None, kb_id: int | None = None,
                      subject_type: str | None = None, subject_value: str | None = None,
                      effect: str | None = None, enabled: bool | None = None,
                      actor: CurrentActor = Depends(_admin)):
    where, params = [], {}
    if doc_id is not None:
        where.append('doc_id = :di')
        params['di'] = int(doc_id)
    if kb_id is not None:
        where.append('kb_id = :ki')
        params['ki'] = int(kb_id)
    if subject_type:
        where.append('subject_type = :st')
        params['st'] = subject_type
    if subject_value is not None and subject_value != '':
        where.append('subject_value = :sv')
        params['sv'] = subject_value
    if effect:
        where.append('effect = :ef')
        params['ef'] = effect
    if enabled is not None:
        where.append('enabled = :en')
        params['en'] = 1 if enabled else 0
    sql = 'SELECT ' + _DPOL_COLS + ' FROM office.doc_policy'
    if where:
        sql += ' WHERE ' + ' AND '.join(where)
    sql += ' ORDER BY id'
    with chat_engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(text(sql), params).mappings().all()]
    return {'items': rows, 'total': len(rows)}


@router.post('/doc-policies', summary='新建文档权限规则')
def doc_policies_create(body: DocPolicyIn, actor: CurrentActor = Depends(_admin)):
    data = _norm_doc_policy(body.model_dump())
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            INSERT INTO office.doc_policy
                (doc_id, kb_id, subject_type, subject_value, effect, sensitive_level,
                 enabled, updated_by)
            VALUES (:di, :ki, :st, :sv, :ef, :lv, :en, :by)
            RETURNING """ + _DPOL_COLS), {
            'di': data['doc_id'], 'ki': data['kb_id'], 'st': data['subject_type'],
            'sv': data['subject_value'], 'ef': data['effect'], 'lv': data['sensitive_level'],
            'en': 1 if data['enabled'] else 0, 'by': actor.username,
        }).mappings().first()
    out = _dp_out_doc(row)
    _audit('policy.update', actor, resource_type='office_doc_policy', resource_id=out['id'],
           resource_name='doc_policy:%s' % out['id'],
           detail={'kind': 'doc_policy', 'action': 'create', 'after': data})
    return out


@router.patch('/doc-policies/{policy_id}', summary='修改文档权限规则')
def doc_policies_patch(policy_id: int, body: DocPolicyPatchIn,
                       actor: CurrentActor = Depends(_admin)):
    patch = body.model_dump(exclude_unset=True)
    with chat_engine.begin() as conn:
        cur = conn.execute(text('SELECT ' + _DPOL_COLS + ' FROM office.doc_policy WHERE id = :i'),
                           {'i': int(policy_id)}).mappings().first()
        if cur is None:
            _err(404, 'POLICY_NOT_FOUND', '没有这条文档权限规则：%s' % policy_id)
        before = dict(cur)
        merged = {k: before.get(k) for k in (
            'doc_id', 'kb_id', 'subject_type', 'subject_value', 'effect',
            'sensitive_level', 'enabled')}
        merged.update(patch)
        data = _norm_doc_policy(merged)
        row = conn.execute(text("""
            UPDATE office.doc_policy
               SET doc_id = :di, kb_id = :ki, subject_type = :st, subject_value = :sv,
                   effect = :ef, sensitive_level = :lv, enabled = :en,
                   updated_by = :by, updated_at = now()
             WHERE id = :i
            RETURNING """ + _DPOL_COLS), {
            'di': data['doc_id'], 'ki': data['kb_id'], 'st': data['subject_type'],
            'sv': data['subject_value'], 'ef': data['effect'], 'lv': data['sensitive_level'],
            'en': 1 if data['enabled'] else 0, 'by': actor.username, 'i': int(policy_id),
        }).mappings().first()
    out = _dp_out_doc(row)
    _audit('policy.update', actor, resource_type='office_doc_policy', resource_id=out['id'],
           resource_name='doc_policy:%s' % out['id'],
           detail={'kind': 'doc_policy', 'action': 'update', 'patch': patch})
    return out


def _doc_policy_toggle(policy_id: int, enabled: bool, actor: CurrentActor) -> dict:
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE office.doc_policy
               SET enabled = :en, updated_by = :by, updated_at = now()
             WHERE id = :i
            RETURNING """ + _DPOL_COLS), {
            'en': 1 if enabled else 0, 'by': actor.username, 'i': int(policy_id),
        }).mappings().first()
    if row is None:
        _err(404, 'POLICY_NOT_FOUND', '没有这条文档权限规则：%s' % policy_id)
    out = _dp_out_doc(row)
    _audit('policy.update', actor, resource_type='office_doc_policy', resource_id=out['id'],
           resource_name='doc_policy:%s' % out['id'],
           detail={'kind': 'doc_policy', 'action': 'enable' if enabled else 'disable'})
    return out


@router.post('/doc-policies/{policy_id}/enable', summary='启用文档权限规则')
def doc_policies_enable(policy_id: int, actor: CurrentActor = Depends(_admin)):
    return _doc_policy_toggle(policy_id, True, actor)


@router.post('/doc-policies/{policy_id}/disable', summary='停用文档权限规则')
def doc_policies_disable(policy_id: int, actor: CurrentActor = Depends(_admin)):
    return _doc_policy_toggle(policy_id, False, actor)
