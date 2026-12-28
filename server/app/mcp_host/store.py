# -*- coding: utf-8 -*-
"""MCP Host 存储：`office.mcp_service`、`office.mcp_tool`（服务/工具配置）与 `office.mcp_call`。

只保存服务地址、工具/资源缓存与调用记录；**绝不保存 token**（user_delegated 时 token 只在
本进程内存里从 `ad_chat.suizhou_token` 取出；auth_mode=none 时不发 Authorization 头）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid

from sqlalchemy import text

from app.core.database import chat_engine

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = 'http://127.0.0.1:8310/mcp'

# 旧代码里写死的只读白名单/回读规则只用于 mcp_tool 首次建表时把“已在用的工具”迁成配置行；
# 运行时不再读这两个常量（运行时只看 office.mcp_tool 的 kind/enabled/readback_*）。
_LEGACY_READ_ONLY_TOOLS = {
    ('suizhou', 'workorder_get'),
    ('suizhou', 'budget_execution_dashboard'),
    ('suizhou', 'query_metric'),
}
_LEGACY_READBACK = {
    ('suizhou', 'workorder_update_status'): {
        'tool': 'workorder_get', 'field': 'workStatus,work_status',
        'args': {'id': 'id'}, 'expect_arg': 'workStatus',
    },
}


def default_endpoint() -> str:
    return (os.getenv('MCP_SUIZHOU_URL') or os.getenv('SUIZHOU_MCP_URL')
            or DEFAULT_ENDPOINT).strip()


def confirm_ttl() -> int:
    try:
        n = int(os.getenv('MCP_CONFIRM_TTL') or 300)
    except (TypeError, ValueError):
        n = 300
    return max(30, min(n, 3600))


def call_timeout() -> float:
    try:
        n = float(os.getenv('MCP_HOST_TIMEOUT') or 60.0)
    except (TypeError, ValueError):
        n = 60.0
    return max(1.0, min(n, 600.0))


_DDL = [
    ('mcp schema', 'CREATE SCHEMA IF NOT EXISTS office'),
    ('office.mcp_service', """
        CREATE TABLE IF NOT EXISTS office.mcp_service (
            id                 bigserial PRIMARY KEY,
            code               varchar(64) NOT NULL UNIQUE,
            name               text NOT NULL DEFAULT '',
            description        text NOT NULL DEFAULT '',
            owner              text NOT NULL DEFAULT '',
            endpoint           text NOT NULL DEFAULT '',
            auth_mode          varchar(32) NOT NULL DEFAULT 'user_delegated',
            enabled            smallint NOT NULL DEFAULT 1,
            tools              jsonb NOT NULL DEFAULT '[]'::jsonb,
            resources          jsonb NOT NULL DEFAULT '[]'::jsonb,
            last_discovery_at  timestamptz,
            last_error         text NOT NULL DEFAULT '',
            created_at         timestamptz NOT NULL DEFAULT now(),
            updated_at         timestamptz NOT NULL DEFAULT now()
        )"""),
    ('mcp_service.description',
     "ALTER TABLE office.mcp_service ADD COLUMN IF NOT EXISTS description text NOT NULL DEFAULT ''"),
    ('mcp_service.owner',
     "ALTER TABLE office.mcp_service ADD COLUMN IF NOT EXISTS owner text NOT NULL DEFAULT ''"),
    ('mcp_service.auth_mode',
     "ALTER TABLE office.mcp_service ADD COLUMN IF NOT EXISTS auth_mode varchar(32) "
     "NOT NULL DEFAULT 'user_delegated'"),
    ('office.mcp_tool', """
        CREATE TABLE IF NOT EXISTS office.mcp_tool (
            id                  bigserial PRIMARY KEY,
            service_code        varchar(64) NOT NULL,
            tool_name           text NOT NULL,
            business_name       text NOT NULL DEFAULT '',
            description         text NOT NULL DEFAULT '',
            kind                varchar(8) NOT NULL DEFAULT 'write'
                                CHECK (kind IN ('read', 'write')),
            enabled             boolean NOT NULL DEFAULT false,
            confirm             boolean GENERATED ALWAYS AS (kind = 'write') STORED,
            readback_tool       text NOT NULL DEFAULT '',
            readback_field      text NOT NULL DEFAULT '',
            readback_args       jsonb NOT NULL DEFAULT '{}'::jsonb,
            readback_expect_arg text NOT NULL DEFAULT '',
            last_called_at      timestamptz,
            created_at          timestamptz NOT NULL DEFAULT now(),
            updated_at          timestamptz NOT NULL DEFAULT now(),
            UNIQUE (service_code, tool_name)
        )"""),
    ('office.mcp_call', """
        CREATE TABLE IF NOT EXISTS office.mcp_call (
            id                 bigserial PRIMARY KEY,
            service_code       varchar(64) NOT NULL,
            tool_name          text NOT NULL,
            actor_login        text NOT NULL DEFAULT '',
            arguments          jsonb NOT NULL DEFAULT '{}'::jsonb,
            args_hash          varchar(64) NOT NULL DEFAULT '',
            readonly           boolean NOT NULL DEFAULT false,
            status             varchar(24) NOT NULL DEFAULT 'running',
            confirm_id         varchar(64),
            confirm_expires_at timestamptz,
            confirmed_at       timestamptz,
            result             jsonb,
            readback           jsonb,
            readback_ok        boolean,
            error              text NOT NULL DEFAULT '',
            created_at         timestamptz NOT NULL DEFAULT now(),
            updated_at         timestamptz NOT NULL DEFAULT now()
        )"""),
    ('idx_mcp_service_enabled',
     'CREATE INDEX IF NOT EXISTS idx_mcp_service_enabled ON office.mcp_service (enabled)'),
    ('uk_mcp_tool_name',
     'CREATE UNIQUE INDEX IF NOT EXISTS uk_mcp_tool_name ON office.mcp_tool (service_code, tool_name)'),
    ('idx_mcp_tool_service_enabled',
     'CREATE INDEX IF NOT EXISTS idx_mcp_tool_service_enabled ON office.mcp_tool (service_code, enabled)'),
    ('idx_mcp_call_service',
     'CREATE INDEX IF NOT EXISTS idx_mcp_call_service ON office.mcp_call (service_code, created_at DESC)'),
    ('idx_mcp_call_actor',
     'CREATE INDEX IF NOT EXISTS idx_mcp_call_actor ON office.mcp_call (actor_login, created_at DESC)'),
    ('uk_mcp_call_confirm',
     "CREATE UNIQUE INDEX IF NOT EXISTS uk_mcp_call_confirm ON office.mcp_call (confirm_id) "
     'WHERE confirm_id IS NOT NULL'),
]

_SERVICE_COLS = ('id, code, name, description, owner, endpoint, auth_mode, enabled, tools, resources, '
                 'last_discovery_at, last_error, created_at, updated_at')
_TOOL_COLS = ('id, service_code, tool_name, business_name, description, kind, enabled, confirm, '
              'readback_tool, readback_field, readback_args, readback_expect_arg, '
              'last_called_at, created_at, updated_at')
_CALL_COLS = ('id, service_code, tool_name, actor_login, arguments, args_hash, readonly, status, '
              'confirm_id, confirm_expires_at, confirmed_at, result, readback, readback_ok, '
              'error, created_at, updated_at')


def _json(v, default):
    if v is None:
        return default
    if isinstance(v, (dict, list)):
        return v
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return default
    return default


def _iso(v):
    return v.isoformat() if hasattr(v, 'isoformat') else v


def _service_out(row) -> dict:
    d = dict(row)
    d['id'] = int(d['id'])
    d['enabled'] = bool(d.get('enabled'))
    d['description'] = d.get('description') or ''
    d['owner'] = d.get('owner') or ''
    d['auth_mode'] = d.get('auth_mode') or 'user_delegated'
    d['tools'] = _json(d.get('tools'), [])
    d['resources'] = _json(d.get('resources'), [])
    for k in ('last_discovery_at', 'created_at', 'updated_at'):
        d[k] = _iso(d.get(k))
    d['tool_count'] = len(d['tools'])
    d['resource_count'] = len(d['resources'])
    return d


def _tool_out(row) -> dict:
    d = dict(row)
    d['id'] = int(d['id'])
    d['enabled'] = bool(d.get('enabled'))
    d['confirm'] = bool(d.get('confirm'))
    d['kind'] = d.get('kind') or 'write'
    d['business_name'] = d.get('business_name') or ''
    d['description'] = d.get('description') or ''
    d['readback_tool'] = d.get('readback_tool') or ''
    d['readback_field'] = d.get('readback_field') or ''
    d['readback_args'] = _json(d.get('readback_args'), {})
    d['readback_expect_arg'] = d.get('readback_expect_arg') or ''
    for k in ('last_called_at', 'created_at', 'updated_at'):
        d[k] = _iso(d.get(k))
    return d


def _call_out(row) -> dict:
    if row is None:
        return None
    d = dict(row)
    d['id'] = int(d['id'])
    d['arguments'] = _json(d.get('arguments'), {})
    d['readonly'] = bool(d.get('readonly'))
    d['readback_ok'] = d.get('readback_ok')
    for k in ('confirm_expires_at', 'confirmed_at', 'created_at', 'updated_at'):
        d[k] = _iso(d.get(k))
    return d


def _seed_existing_tools(conn) -> None:
    """mcp_tool 首次创建时，把发现缓存里已在用的工具迁成配置行（保留原来的可用状态）。

    运行时不再读这些旧白名单；这里只是一次性迁移。之后新发现的工具一律 enabled=false。
    """
    rows = conn.execute(text('SELECT code, tools FROM office.mcp_service')).mappings().all()
    for row in rows:
        code = str(row['code'] or '')
        for tool in _json(row.get('tools'), []):
            if not isinstance(tool, dict):
                continue
            name = str(tool.get('name') or '').strip()
            if not name:
                continue
            legacy = _LEGACY_READBACK.get((code, name)) or {}
            conn.execute(text("""
                INSERT INTO office.mcp_tool
                    (service_code, tool_name, business_name, description, kind, enabled,
                     readback_tool, readback_field, readback_args, readback_expect_arg)
                VALUES (:s, :t, :bn, :d, :k, true, :rbt, :rbf, CAST(:rba AS jsonb), :rbe)
                ON CONFLICT (service_code, tool_name) DO NOTHING"""), {
                's': code, 't': name,
                'bn': str(tool.get('title') or tool.get('name') or ''),
                'd': str(tool.get('description') or ''),
                'k': 'read' if (code, name) in _LEGACY_READ_ONLY_TOOLS else 'write',
                'rbt': str(legacy.get('tool') or ''),
                'rbf': str(legacy.get('field') or ''),
                'rba': json.dumps(legacy.get('args') or {}, ensure_ascii=False),
                'rbe': str(legacy.get('expect_arg') or ''),
            })


def ensure() -> None:
    """幂等建表 + 首次建服务表时 seed 随州 MCP（默认 endpoint 可由 env 覆盖）。"""
    with chat_engine.begin() as conn:
        had_service_table = conn.execute(
            text("SELECT to_regclass('office.mcp_service') IS NOT NULL")).scalar()
        had_tool_table = conn.execute(
            text("SELECT to_regclass('office.mcp_tool') IS NOT NULL")).scalar()
        for label, sql in _DDL:
            try:
                conn.execute(text(sql))
            except Exception as exc:                    # noqa: BLE001 - 单条失败不挡其它
                logger.warning('mcp_host ddl %s failed: %s', label, exc)
        ep = default_endpoint()
        if not had_service_table:
            conn.execute(text(
                "INSERT INTO office.mcp_service (code, name, endpoint, enabled) "
                "VALUES ('suizhou', '随州供电业务系统', :ep, 1) "
                'ON CONFLICT (code) DO NOTHING'), {'ep': DEFAULT_ENDPOINT})
        # env 显式覆盖时，把仍是内置默认值的登记地址更新为 env 值（不覆盖手工改过的）
        if ep != DEFAULT_ENDPOINT:
            conn.execute(text(
                "UPDATE office.mcp_service SET endpoint = :ep, updated_at = now() "
                "WHERE code = 'suizhou' AND endpoint = :def"), {'ep': ep, 'def': DEFAULT_ENDPOINT})
        if not had_tool_table:
            _seed_existing_tools(conn)


def list_services() -> list[dict]:
    ensure()
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            'SELECT ' + _SERVICE_COLS + ' FROM office.mcp_service ORDER BY id')).mappings().all()
    return [_service_out(r) for r in rows]


def get_service(code: str) -> dict | None:
    ensure()
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            'SELECT ' + _SERVICE_COLS + ' FROM office.mcp_service WHERE code = :c'),
            {'c': str(code or '').strip()}).mappings().first()
    return _service_out(row) if row else None


def _upsert_discovered_tools(conn, code: str, tools: list) -> None:
    """发现到的工具没有配置行时补一行：默认 write、enabled=false，等管理员启用。"""
    for tool in (tools or []):
        if not isinstance(tool, dict):
            continue
        name = str(tool.get('name') or '').strip()
        if not name:
            continue
        conn.execute(text("""
            INSERT INTO office.mcp_tool
                (service_code, tool_name, business_name, description, kind, enabled)
            VALUES (:s, :t, :bn, :d, 'write', false)
            ON CONFLICT (service_code, tool_name) DO NOTHING"""), {
            's': str(code), 't': name,
            'bn': str(tool.get('title') or tool.get('name') or ''),
            'd': str(tool.get('description') or ''),
        })


def save_discovery(code: str, tools: list, resources: list, *, error: str = '') -> dict:
    """成功刷新：更新工具/资源缓存与 last_discovery_at；失败：只记 last_error，保留旧缓存。"""
    with chat_engine.begin() as conn:
        if error:
            conn.execute(text(
                'UPDATE office.mcp_service SET last_error = :e, updated_at = now() '
                'WHERE code = :c'), {'e': str(error)[:1000], 'c': str(code)})
        else:
            conn.execute(text(
                'UPDATE office.mcp_service SET tools = CAST(:t AS jsonb), '
                'resources = CAST(:r AS jsonb), last_error = \'\', '
                'last_discovery_at = now(), updated_at = now() WHERE code = :c'), {
                't': json.dumps(tools or [], ensure_ascii=False, default=str),
                'r': json.dumps(resources or [], ensure_ascii=False, default=str),
                'c': str(code)})
            _upsert_discovered_tools(conn, str(code), tools or [])
    return get_service(code)


def args_hash(arguments: dict) -> str:
    raw = json.dumps(arguments or {}, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                     default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def create_call(*, service_code: str, tool_name: str, actor_login: str, arguments: dict,
                readonly: bool, status: str = 'running', confirm_id: str | None = None,
                confirm_expires_at=None) -> int:
    with chat_engine.begin() as conn:
        row_id = conn.execute(text("""
            INSERT INTO office.mcp_call
                (service_code, tool_name, actor_login, arguments, args_hash, readonly, status,
                 confirm_id, confirm_expires_at)
            VALUES (:s, :t, :a, CAST(:args AS jsonb), :h, :ro, :st, :cid, :exp)
            RETURNING id"""), {
            's': service_code, 't': tool_name, 'a': actor_login or '',
            'args': json.dumps(arguments or {}, ensure_ascii=False, default=str),
            'h': args_hash(arguments), 'ro': bool(readonly), 'st': status,
            'cid': confirm_id, 'exp': confirm_expires_at}).scalar()
    return int(row_id)


def create_confirmation(*, service_code: str, tool_name: str, actor_login: str,
                        arguments: dict, ttl: int) -> dict:
    cid = uuid.uuid4().hex
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            INSERT INTO office.mcp_call
                (service_code, tool_name, actor_login, arguments, args_hash, readonly, status,
                 confirm_id, confirm_expires_at)
            VALUES (:s, :t, :a, CAST(:args AS jsonb), :h, false, 'confirmation_required',
                    :cid, now() + make_interval(secs => :ttl))
            RETURNING id, confirm_id, confirm_expires_at"""), {
            's': service_code, 't': tool_name, 'a': actor_login or '',
            'args': json.dumps(arguments or {}, ensure_ascii=False, default=str),
            'h': args_hash(arguments), 'cid': cid, 'ttl': int(ttl)}).mappings().first()
    return {'id': int(row['id']), 'confirm_id': str(row['confirm_id']),
            'expires_at': _iso(row['confirm_expires_at'])}


def claim_confirmation(confirm_id: str, *, service_code: str, tool_name: str,
                       actor_login: str, arguments: dict) -> dict | None:
    """原子消费确认：必须同一人、同服务、同工具、同参数、未过期、仍待确认。"""
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE office.mcp_call
               SET status = 'confirmed', confirmed_at = now(), updated_at = now()
             WHERE confirm_id = :cid AND actor_login = :a AND service_code = :s
               AND tool_name = :t AND args_hash = :h
               AND status = 'confirmation_required'
               AND confirm_expires_at > now()
            RETURNING id"""), {
            'cid': str(confirm_id or '').strip(), 'a': actor_login or '',
            's': service_code, 't': tool_name, 'h': args_hash(arguments)}).scalar()
    return {'id': int(row)} if row is not None else None


def finish_call(call_id: int, *, status: str, result=None, readback=None,
                readback_ok=None, error: str = '') -> None:
    with chat_engine.begin() as conn:
        conn.execute(text("""
            UPDATE office.mcp_call
               SET status = :st, result = CAST(:r AS jsonb), readback = CAST(:rb AS jsonb),
                   readback_ok = :ok, error = :e, updated_at = now()
             WHERE id = :i"""), {
            'st': status,
            'r': json.dumps(result, ensure_ascii=False, default=str) if result is not None else None,
            'rb': json.dumps(readback, ensure_ascii=False, default=str) if readback is not None else None,
            'ok': readback_ok,
            'e': str(error or '')[:2000],
            'i': int(call_id)})


def fail_call(call_id: int, *, error: str, status: str = 'failed') -> None:
    with chat_engine.begin() as conn:
        conn.execute(text(
            'UPDATE office.mcp_call SET status = :st, error = :e, updated_at = now() '
            'WHERE id = :i'), {'st': status, 'e': str(error or '')[:2000], 'i': int(call_id)})


def get_call(call_id: int) -> dict | None:
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            'SELECT ' + _CALL_COLS + ' FROM office.mcp_call WHERE id = :i'),
            {'i': int(call_id)}).mappings().first()
    return _call_out(row) if row else None


def list_calls(*, limit: int = 50, service_code: str | None = None) -> list[dict]:
    ensure()
    sql = 'SELECT ' + _CALL_COLS + ' FROM office.mcp_call'
    params = {'n': max(1, min(int(limit or 50), 200))}
    if service_code:
        sql += ' WHERE service_code = :s'
        params['s'] = str(service_code)
    sql += ' ORDER BY id DESC LIMIT :n'
    with chat_engine.connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()
    return [_call_out(r) for r in rows]


# ── 服务登记（新增/编辑/停用/删除）与工具配置 ──────────────────────────────
_SERVICE_WRITABLE = ('name', 'description', 'owner', 'endpoint', 'auth_mode', 'enabled')
_TOOL_WRITABLE = ('business_name', 'description', 'kind', 'enabled',
                  'readback_tool', 'readback_field', 'readback_args', 'readback_expect_arg')


def create_service(data: dict) -> dict:
    ensure()
    payload = {
        'code': str(data.get('code') or '').strip(),
        'name': str(data.get('name') or ''),
        'description': str(data.get('description') or ''),
        'owner': str(data.get('owner') or ''),
        'endpoint': str(data.get('endpoint') or ''),
        'auth_mode': str(data.get('auth_mode') or 'user_delegated'),
        'enabled': 1 if data.get('enabled', True) else 0,
    }
    with chat_engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO office.mcp_service
                (code, name, description, owner, endpoint, auth_mode, enabled)
            VALUES (:code, :name, :description, :owner, :endpoint, :auth_mode, :enabled)"""), payload)
    return get_service(str(payload['code']).strip())


def update_service(code: str, fields: dict) -> dict | None:
    ensure()
    sets, params = [], {'c': str(code or '').strip()}
    for k in _SERVICE_WRITABLE:
        if k not in fields or fields[k] is None:
            continue
        sets.append(k + ' = :' + k)
        params[k] = (1 if fields[k] else 0) if k == 'enabled' else fields[k]
    if not sets:
        return get_service(str(code or '').strip())
    sets.append('updated_at = now()')
    with chat_engine.begin() as conn:
        got = conn.execute(text(
            'UPDATE office.mcp_service SET ' + ', '.join(sets) + ' WHERE code = :c RETURNING id'),
            params).scalar()
    return get_service(str(code or '').strip()) if got else None


def delete_service(code: str) -> dict | None:
    ensure()
    code = str(code or '').strip()
    with chat_engine.begin() as conn:
        got = conn.execute(text('SELECT 1 FROM office.mcp_service WHERE code = :c'),
                           {'c': code}).scalar()
        if not got:
            return None
        n = conn.execute(text('DELETE FROM office.mcp_tool WHERE service_code = :c'),
                         {'c': code}).rowcount
        conn.execute(text('DELETE FROM office.mcp_service WHERE code = :c'), {'c': code})
    return {'code': code, 'tools_deleted': int(n or 0)}


def list_tools(service_code: str | None = None) -> list[dict]:
    ensure()
    sql = 'SELECT ' + _TOOL_COLS + ' FROM office.mcp_tool'
    params = {}
    if service_code:
        sql += ' WHERE service_code = :s'
        params['s'] = str(service_code).strip()
    sql += ' ORDER BY service_code, id'
    with chat_engine.connect() as conn:
        rows = conn.execute(text(sql), params).mappings().all()
    return [_tool_out(r) for r in rows]


def get_tool(service_code: str, tool_name: str) -> dict | None:
    ensure()
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            'SELECT ' + _TOOL_COLS + ' FROM office.mcp_tool '
            'WHERE service_code = :s AND tool_name = :t'),
            {'s': str(service_code or '').strip(), 't': str(tool_name or '')}).mappings().first()
    return _tool_out(row) if row else None


def ensure_tool_row(service_code: str, tool_name: str, *, business_name: str = '',
                    description: str = '') -> dict:
    ensure()
    with chat_engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO office.mcp_tool
                (service_code, tool_name, business_name, description, kind, enabled)
            VALUES (:s, :t, :bn, :d, 'write', false)
            ON CONFLICT (service_code, tool_name) DO NOTHING"""), {
            's': str(service_code or '').strip(), 't': str(tool_name or '').strip(),
            'bn': str(business_name or ''), 'd': str(description or '')})
    return get_tool(service_code, tool_name)


def update_tool(service_code: str, tool_name: str, fields: dict) -> dict | None:
    ensure()
    sets, params = [], {'s': str(service_code or '').strip(), 't': str(tool_name or '').strip()}
    for k in _TOOL_WRITABLE:
        if k not in fields or fields[k] is None:
            continue
        if k == 'readback_args':
            sets.append('readback_args = CAST(:readback_args AS jsonb)')
            params[k] = json.dumps(fields[k] or {}, ensure_ascii=False, default=str)
        else:
            sets.append(k + ' = :' + k)
            params[k] = fields[k]
    if not sets:
        return get_tool(service_code, tool_name)
    sets.append('updated_at = now()')
    with chat_engine.begin() as conn:
        conn.execute(text(
            'UPDATE office.mcp_tool SET ' + ', '.join(sets) +
            ' WHERE service_code = :s AND tool_name = :t'), params)
    return get_tool(service_code, tool_name)


def touch_tool_called(service_code: str, tool_name: str) -> None:
    with chat_engine.begin() as conn:
        conn.execute(text("""
            UPDATE office.mcp_tool
               SET last_called_at = now(), updated_at = now()
             WHERE service_code = :s AND tool_name = :t"""), {
            's': str(service_code or ''), 't': str(tool_name or '')})
