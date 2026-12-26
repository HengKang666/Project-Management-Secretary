# -*- coding: utf-8 -*-
"""office 配置读取与发布/回滚（CORE-01 / B02）。

- 运行时只读 `office.cfg_active` 指向的 `office.cfg_release.snapshot`；进程内按
  release_id 缓存，**每次调用都先查 cfg_active 的版本**，版本变了立即换快照
  （多 worker 也成立）；发布/回滚后主动失效本进程缓存。
- 发布：一个事务里为每个域生成不可变 `cfg_release`（batch_id 共用、version_no 递增、
  内容由当前已发布/启用配置生成、空域也生成），并切 `cfg_active`；commit 后写审计
  `config.publish`。
- 回滚：把 `cfg_active` 指回旧批次里的 release（旧 release 不删），写审计
  `config.rollback`；不生成新 release。
- 服务函数（供 FB-01 的 config_change 发布/回滚直接调用）：
    publish_domains(domains, actor, note='') -> batch_id (uuid str)
    publish_domains_detail(domains, actor, note='', dry_run=False) -> dict
    rollback_release(batch_id, actor, note='') -> dict
    get_batch(batch_id) -> list[dict]
    current(domain) -> snapshot | None
    current_release(domain) -> {release_id, snapshot, ...} | None
  `actor` 可为 `CurrentActor`、登录名字符串或含 `login/username` 的 dict。
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import threading
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import text

from app.core.database import chat_engine

logger = logging.getLogger(__name__)

DOMAINS: tuple[str, ...] = (
    'data_access', 'metrics', 'rules', 'routes', 'tools', 'permissions',
)
_LOCK_KEY = 20261222          # pg_advisory_xact_lock：串行化发布/回滚的版本号分配
_CACHE: dict[str, tuple[int, dict]] = {}
_CACHE_LOCK = threading.RLock()
_SENSITIVE_KEY_RE = re.compile(
    r'(secret|password|passwd|token|api[_-]?key|private[_-]?key|authorization|dsn)', re.I)


class ConfigError(Exception):
    """配置发布/回滚业务错（API 层转 HTTPException）。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


# ── 通用小工具 ──────────────────────────────────────────────────────────

def _jsonable(value):
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode('utf-8', 'replace')
    return value


def _rows(conn, sql: str, params: dict | None = None) -> list[dict]:
    return [_jsonable(dict(r)) for r in conn.execute(
        text(sql), params or {}).mappings().all()]


def _canonical(snapshot) -> str:
    return json.dumps(snapshot, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), default=str)


def _checksum(snapshot) -> str:
    return hashlib.sha256(_canonical(snapshot).encode('utf-8')).hexdigest()


def _redact(value):
    """快照兜底脱敏：配置里若误写 secret/token/password/dsn 之类字段，值替换成 ***。"""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            out[k] = '***' if _SENSITIVE_KEY_RE.search(str(k)) else _redact(v)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact(v) for v in value]
    return value


def _login_of(actor) -> str:
    if isinstance(actor, str):
        return actor.strip()
    if isinstance(actor, dict):
        return str(actor.get('login') or actor.get('username') or '').strip()
    return str(getattr(actor, 'username', '') or '').strip()


def _as_actor(actor):
    if hasattr(actor, 'username'):
        return actor
    from app.core.deps import CurrentActor

    if isinstance(actor, dict):
        login = str(actor.get('login') or actor.get('username') or '')
        uid = actor.get('user_id')
        try:
            uid = int(uid) if uid is not None else None
        except (TypeError, ValueError):
            uid = None
        return CurrentActor(type='user', user_id=uid, username=login, display_name=login)
    login = str(actor or '')
    return CurrentActor(type='user', username=login, display_name=login)


def _normalize_domains(domains) -> list[str]:
    if isinstance(domains, str):
        domains = [domains]
    if not domains:
        raise ConfigError(400, 'BAD_DOMAINS', '至少指定一个域：%s' % ','.join(DOMAINS))
    out: list[str] = []
    for d in domains:
        name = str(d or '').strip()
        if name not in DOMAINS:
            raise ConfigError(400, 'BAD_DOMAINS',
                              '不支持的域：%s（可选：%s）' % (name, ','.join(DOMAINS)))
        if name not in out:
            out.append(name)
    return out


def _norm_batch(batch_id) -> str:
    try:
        return str(uuid.UUID(str(batch_id).strip()))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ConfigError(400, 'BAD_BATCH_ID', '不是合法的发布批次号：%s' % (batch_id,)) from exc


# ── 快照生成（只取当前已发布/启用内容；空域也返回空结构）───────────────

def _snapshot_data_access(conn) -> dict:
    sources = _rows(conn, """
        SELECT id, code, name, kind, config, credential_ref, network_zone, owner_login,
               enabled, status, last_test_at, last_test_ok, last_test_msg, created_by,
               created_at, updated_at
        FROM office.ds_source
        WHERE status = 'active' AND enabled = 1
        ORDER BY id""")
    for s in sources:
        s['config'] = _redact(s.get('config') or {})
    datasets = _rows(conn, """
        SELECT d.id, d.source_id, d.code, d.name, d.kind, d.locator, d.payload_schema,
               d.default_scope, d.owner_login, d.enabled, d.status, d.created_at, d.updated_at
        FROM office.ds_dataset d
        WHERE d.status = 'active' AND d.enabled = 1
          AND d.source_id IN (SELECT id FROM office.ds_source
                              WHERE status = 'active' AND enabled = 1)
        ORDER BY d.id""")
    fields = _rows(conn, """
        SELECT f.id, f.dataset_id, f.source_name, f.display_name, f.dtype, f.semantic_role,
               f.unit, f.nullable, f.pk, f.watermark, f.mapped_object_type,
               f.mapped_object_field, f.sensitive_level, f.mask_rule, f.description,
               f.sort_no, f.created_at, f.updated_at
        FROM office.ds_field f
        WHERE f.dataset_id IN (
            SELECT d.id FROM office.ds_dataset d
            JOIN office.ds_source s ON s.id = d.source_id
            WHERE d.status = 'active' AND d.enabled = 1
              AND s.status = 'active' AND s.enabled = 1)
        ORDER BY f.dataset_id, f.sort_no, f.id""")
    object_maps = _rows(conn, """
        SELECT id, object_type, source_dataset_id, source_field, source_value,
               canonical_key, canonical_name, effective_from, effective_to,
               owner_login, note, created_at, updated_at
        FROM office.ds_object_map
        WHERE effective_to IS NULL
        ORDER BY id""")
    rels = _rows(conn, """
        SELECT id, left_dataset_id, right_dataset_id, join_type, on_expr,
               enabled, note, created_at, updated_at
        FROM office.ds_dataset_rel
        WHERE enabled = 1
        ORDER BY id""")
    return {
        'sources': sources,
        'datasets': datasets,
        'fields': fields,
        'object_maps': object_maps,
        'dataset_rels': rels,
    }


def _snapshot_metrics(conn) -> dict:
    defs = _rows(conn, """
        SELECT id, code, name, category, definition, owner_login, status,
               current_version_id, created_by, created_at, updated_at
        FROM office.metric_def
        WHERE status = 'active' AND current_version_id IS NOT NULL
        ORDER BY code, id""")
    versions = _rows(conn, """
        SELECT id, metric_id, version_no, status, formula, source_refs, dimensions,
               filters, time_field, org_field, unit, frequency, synonyms, owner_login,
               confirmed_by, confirmed_at, published_by, published_at, effective_from,
               change_note, created_at, updated_at
        FROM office.metric_version
        WHERE status = 'published'
        ORDER BY id""")
    by_id = {v['id']: v for v in versions}
    items = [{'def': d, 'version': by_id[d['current_version_id']]}
             for d in defs if d.get('current_version_id') in by_id]
    return {'metrics': items}


def _snapshot_rules(conn) -> dict:
    defs = _rows(conn, """
        SELECT id, code, name, kind, scope, owner_login, status,
               current_version_id, created_at, updated_at
        FROM office.rule_def
        WHERE status = 'active' AND current_version_id IS NOT NULL
        ORDER BY kind, code, id""")
    versions = _rows(conn, """
        SELECT id, rule_id, version_no, status, condition, threshold, severity,
               message_template, suggestion, basis_doc_id, basis_clause, trigger,
               measure_refs, owner_login, confirmed_by, confirmed_at, published_by,
               published_at, effective_from, change_note, created_at, updated_at
        FROM office.rule_version
        WHERE status = 'published'
        ORDER BY id""")
    by_id = {v['id']: v for v in versions}
    items = [{'def': d, 'version': by_id[d['current_version_id']]}
             for d in defs if d.get('current_version_id') in by_id]
    return {'rules': items}


def _snapshot_routes(conn) -> dict:
    rows = _rows(conn, """
        SELECT id, code, name, intent_code, module, examples, keywords, required_slots,
               slot_spec, capabilities, priority, enabled, config, version_no,
               updated_by, created_at, updated_at
        FROM office.intent_rule
        WHERE enabled = 1
        ORDER BY priority DESC, id""")
    return {'intent_rules': rows}


def _snapshot_tools(conn) -> dict:
    tools = _rows(conn, """
        SELECT id, action_id, title, system, kind, risk, need_confirm, http,
               params_schema, response_schema, timeout_s, idempotency, permission_code,
               function_code, audit_code, reconcile, object_type, object_id_field,
               read_tool_code, read_params, undo_tool_code, reversible, second_confirm_rule,
               builtin, enabled, status, version_no, owner_login, created_by,
               created_at, updated_at
        FROM office.tool_def
        WHERE status = 'active' AND enabled = 1
        ORDER BY action_id, id""")
    policies = _rows(conn, """
        SELECT id, tool_id, subject_type, subject_value, allow, max_batch,
               require_second_confirm, rate_limit, effective_from, effective_to,
               enabled, updated_by, created_at, updated_at
        FROM office.tool_policy
        WHERE enabled = 1
          AND (effective_from IS NULL OR effective_from <= now())
          AND (effective_to IS NULL OR effective_to > now())
        ORDER BY tool_id, id""")
    by_tool: dict[int, list[dict]] = {}
    for p in policies:
        by_tool.setdefault(int(p['tool_id']), []).append(p)
    items = [{'def': t, 'policies': by_tool.get(int(t['id']), [])} for t in tools]
    return {'tools': items}


def _snapshot_permissions(conn) -> dict:
    grants = _rows(conn, """
        SELECT role_code, function_code, allowed, updated_by, created_at, updated_at
        FROM office.function_grant
        ORDER BY role_code, function_code""")
    data_policies = _rows(conn, """
        SELECT id, subject_type, subject_value, dataset_id, metric_code, scope_kind,
               scope_expr, field_masks, row_limit, enabled, updated_by,
               created_at, updated_at
        FROM office.data_policy
        WHERE enabled = 1
        ORDER BY id""")
    doc_policies = _rows(conn, """
        SELECT id, doc_id, kb_id, subject_type, subject_value, effect,
               sensitive_level, enabled, updated_by, created_at, updated_at
        FROM office.doc_policy
        WHERE enabled = 1
        ORDER BY id""")
    return {
        'function_grants': grants,
        'data_policies': data_policies,
        'doc_policies': doc_policies,
    }


_BUILDERS = {
    'data_access': _snapshot_data_access,
    'metrics': _snapshot_metrics,
    'rules': _snapshot_rules,
    'routes': _snapshot_routes,
    'tools': _snapshot_tools,
    'permissions': _snapshot_permissions,
}


def build_snapshot(conn, domain: str) -> dict:
    """按 domain 拼当前生效配置的快照（不写库）。"""
    builder = _BUILDERS.get(domain)
    if builder is None:
        raise ConfigError(400, 'BAD_DOMAINS', '不支持的域：%s' % domain)
    return builder(conn)


# ── 审计 ────────────────────────────────────────────────────────────────

def _audit(action: str, actor, *, resource_id: int | None = None,
           batch_id: str = '', detail: dict | None = None) -> None:
    """写 base.audit_log；审计失败不影响已提交的发布/回滚。"""
    try:
        from app.core.database import SessionLocal
        from app.services import audit as audit_svc

        db = SessionLocal()
        try:
            audit_svc.log_action(
                db, actor=_as_actor(actor), action=action,
                resource_type='office_cfg_release', resource_id=resource_id,
                resource_name=(batch_id or '')[:250], detail=detail or {},
                result='success', commit=True)
        finally:
            db.close()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office config audit failed (%s): %s', action, exc)


# ── 发布 ────────────────────────────────────────────────────────────────

def publish_domains_detail(domains, actor, note: str = '', dry_run: bool = False) -> dict:
    """生成各域不可变 cfg_release 并切 cfg_active；返回 batch_id/releases/active。"""
    wanted = _normalize_domains(domains)
    actor_login = _login_of(actor)
    batch_id = str(uuid.uuid4())
    releases: list[dict] = []
    with chat_engine.begin() as conn:
        conn.execute(text('SELECT pg_advisory_xact_lock(:k)'), {'k': _LOCK_KEY})
        for domain in wanted:
            snapshot = build_snapshot(conn, domain)
            checksum = _checksum(snapshot)
            next_no = int(conn.execute(text(
                'SELECT COALESCE(MAX(version_no), 0) + 1 FROM office.cfg_release '
                'WHERE domain = :d'), {'d': domain}).scalar() or 1)
            if dry_run:
                releases.append({'domain': domain, 'release_id': None,
                                 'version_no': next_no, 'checksum': checksum})
                continue
            release_id = int(conn.execute(text("""
                INSERT INTO office.cfg_release
                    (batch_id, domain, version_no, snapshot, checksum, note,
                     created_by, published_by, published_at)
                VALUES (CAST(:b AS uuid), :d, :v, CAST(:s AS jsonb), :c, :note,
                        :by, :by2, now())
                RETURNING id"""), {
                'b': batch_id, 'd': domain, 'v': next_no, 's': _canonical(snapshot),
                'c': checksum, 'note': (note or '')[:2000],
                'by': actor_login, 'by2': actor_login,
            }).scalar())
            conn.execute(text("""
                INSERT INTO office.cfg_active (domain, release_id, updated_by, updated_at)
                VALUES (:d, :r, :by, now())
                ON CONFLICT (domain) DO UPDATE
                   SET release_id = EXCLUDED.release_id,
                       updated_by = EXCLUDED.updated_by,
                       updated_at = now()"""), {'d': domain, 'r': release_id, 'by': actor_login})
            releases.append({'domain': domain, 'release_id': release_id,
                             'version_no': next_no, 'checksum': checksum})
    if dry_run:
        return {'batch_id': None, 'dry_run': True, 'releases': releases,
                'active': [a for a in list_active() if a['domain'] in set(wanted)]}
    invalidate(wanted)
    _audit('config.publish', actor,
           resource_id=releases[0]['release_id'] if releases else None,
           batch_id=batch_id,
           detail={'batch_id': batch_id, 'domains': wanted, 'releases': releases,
                   'note': (note or '')[:500]})
    return {'batch_id': batch_id, 'dry_run': False, 'releases': releases,
            'active': [a for a in list_active() if a['domain'] in set(wanted)]}


def publish_domains(domains, actor, note: str = '') -> str:
    """发布配置（FB-01 直接调用）：返回 batch_id（uuid 字符串）。"""
    out = publish_domains_detail(domains, actor, note=note, dry_run=False)
    return str(out.get('batch_id') or '')


# ── 回滚 ────────────────────────────────────────────────────────────────

def rollback_release(batch_id, actor, note: str = '') -> dict:
    """把 cfg_active 指回该批次里的旧 release（不删旧 release）；返回变更与生效情况。"""
    bid = _norm_batch(batch_id)
    actor_login = _login_of(actor)
    changed: list[dict] = []
    same: list[dict] = []
    with chat_engine.begin() as conn:
        conn.execute(text('SELECT pg_advisory_xact_lock(:k)'), {'k': _LOCK_KEY})
        rows = conn.execute(text("""
            SELECT id, domain, version_no, checksum
            FROM office.cfg_release
            WHERE batch_id = CAST(:b AS uuid)
            ORDER BY domain, id"""), {'b': bid}).mappings().all()
        if not rows:
            raise ConfigError(404, 'RELEASE_NOT_FOUND', '没有这个发布批次：%s' % bid)
        for r in rows:
            domain = str(r['domain'])
            target_id = int(r['id'])
            current_id = conn.execute(text(
                'SELECT release_id FROM office.cfg_active WHERE domain = :d'),
                {'d': domain}).scalar()
            current_id = int(current_id) if current_id is not None else None
            if current_id == target_id:
                same.append({'domain': domain, 'release_id': target_id,
                             'version_no': int(r['version_no'])})
                continue
            conn.execute(text("""
                INSERT INTO office.cfg_active (domain, release_id, updated_by, updated_at)
                VALUES (:d, :r, :by, now())
                ON CONFLICT (domain) DO UPDATE
                   SET release_id = EXCLUDED.release_id,
                       updated_by = EXCLUDED.updated_by,
                       updated_at = now()"""), {'d': domain, 'r': target_id, 'by': actor_login})
            changed.append({'domain': domain, 'from_release_id': current_id,
                            'to_release_id': target_id,
                            'version_no': int(r['version_no']),
                            'checksum': r['checksum']})
    if changed:
        invalidate([c['domain'] for c in changed])
        _audit('config.rollback', actor, resource_id=changed[0]['to_release_id'],
               batch_id=bid,
               detail={'batch_id': bid, 'changed': changed, 'already_active': same,
                       'note': (note or '')[:500]})
    domains = {str(r['domain']) for r in rows}
    return {'batch_id': bid, 'changed': changed, 'already_active': same,
            'active': [a for a in list_active() if a['domain'] in domains]}


def get_batch(batch_id) -> list[dict]:
    """某批次下的全部 release 行（不含 snapshot）。"""
    bid = _norm_batch(batch_id)
    with chat_engine.connect() as conn:
        rows = _rows(conn, """
            SELECT id, batch_id, domain, version_no, checksum, note, created_by,
                   published_by, published_at, created_at
            FROM office.cfg_release
            WHERE batch_id = CAST(:b AS uuid)
            ORDER BY domain, id""", {'b': bid})
    return rows


# ── 生效配置读取（每请求校验 active 版本）──────────────────────────────

def current_release(domain: str) -> dict | None:
    """当前域生效的 release 元信息 + 快照；没有发布过返回 None。"""
    d = str(domain or '').strip()
    if d not in DOMAINS:
        raise ConfigError(400, 'BAD_DOMAINS', '不支持的域：%s' % d)
    with chat_engine.connect() as conn:
        active_id = conn.execute(text(
            'SELECT release_id FROM office.cfg_active WHERE domain = :d'),
            {'d': d}).scalar()
        if active_id is None:
            return None
        active_id = int(active_id)
        with _CACHE_LOCK:
            hit = _CACHE.get(d)
        if hit is not None and hit[0] == active_id:
            out = copy.deepcopy(hit[1])
            out['cached'] = True
            return out
        row = conn.execute(text("""
            SELECT id, batch_id, domain, version_no, checksum, snapshot, note,
                   created_by, published_by, published_at, created_at
            FROM office.cfg_release
            WHERE id = :i AND domain = :d"""),
            {'i': active_id, 'd': d}).mappings().first()
    if row is None:
        return None
    out = _jsonable(dict(row))
    out['release_id'] = int(row['id'])
    out['snapshot'] = out.get('snapshot') or {}
    out['cached'] = False
    with _CACHE_LOCK:
        _CACHE[d] = (active_id, copy.deepcopy(out))
    return out


def current(domain: str) -> dict | None:
    """当前域生效快照（只读，返回副本）；无生效版本返回 None。"""
    rel = current_release(domain)
    return rel['snapshot'] if rel else None


def invalidate(domains=None) -> None:
    """清进程内缓存（发布/回滚后调用；不传 domains 清全部）。"""
    with _CACHE_LOCK:
        if domains is None:
            _CACHE.clear()
        else:
            for d in domains:
                _CACHE.pop(str(d), None)


def cache_state() -> dict[str, int]:
    """当前进程缓存了哪些域、对应哪个 release_id（测试/诊断用）。"""
    with _CACHE_LOCK:
        return {d: int(rid) for d, (rid, _snap) in _CACHE.items()}


# ── 列表／生效映射 ──────────────────────────────────────────────────────

def list_active() -> list[dict]:
    with chat_engine.connect() as conn:
        rows = _rows(conn, """
            SELECT a.domain, a.release_id, a.updated_by, a.updated_at,
                   r.batch_id, r.version_no, r.checksum, r.note,
                   r.created_by, r.published_by, r.published_at
            FROM office.cfg_active a
            JOIN office.cfg_release r ON r.id = a.release_id
            ORDER BY a.domain""")
    return rows


def active_map() -> dict[str, dict]:
    return {a['domain']: a for a in list_active()}


def list_releases(domain: str | None = None, limit: int = 20, offset: int = 0) -> dict:
    limit = max(1, min(int(limit or 20), 100))
    offset = max(0, int(offset or 0))
    where = ''
    params: dict = {'lim': limit, 'off': offset}
    if domain:
        if domain not in DOMAINS:
            raise ConfigError(400, 'BAD_DOMAINS',
                              '不支持的域：%s（可选：%s）' % (domain, ','.join(DOMAINS)))
        where = 'WHERE r.domain = :d'
        params['d'] = domain
    with chat_engine.connect() as conn:
        total = int(conn.execute(text(
            'SELECT count(*) FROM office.cfg_release r ' + where), params).scalar() or 0)
        rows = _rows(conn, """
            SELECT r.id, r.batch_id, r.domain, r.version_no, r.checksum, r.note,
                   r.created_by, r.published_by, r.published_at, r.created_at,
                   (a.release_id = r.id) AS is_active
            FROM office.cfg_release r
            LEFT JOIN office.cfg_active a ON a.domain = r.domain
            """ + where + ' ORDER BY r.id DESC LIMIT :lim OFFSET :off', params)
    return {'items': rows, 'total': total, 'limit': limit, 'offset': offset}
