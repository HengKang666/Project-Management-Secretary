# -*- coding: utf-8 -*-
"""db 只读连接器：只读事务、受控 SELECT、连通测试、DDL/列结构读取、样例。"""
from __future__ import annotations

import os
import re
import time

import pymysql
from sqlalchemy.engine import URL, make_url

from app.office.connectors.base import (
    SAFE_NAME_RE,
    ConnectorError,
    guess_dtype,
    guess_role,
    guess_sensitive,
    readonly_fallback_warning,
    redact_text,
    resolve_secret,
    save_draft_dataset,
)

_FORBIDDEN_RE = re.compile(
    r'\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|call|exec|execute|'
    r'commit|rollback|begin|merge|replace|set|lock|vacuum|analyze|comment|refresh|reindex|'
    r'cluster|discard|listen|notify|load|outfile|dumpfile)\b', re.I)
_SELECT_RE = re.compile(r'^\s*select\b', re.I)
_IDENT_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')


def assert_select_only(sql) -> str:
    s = str(sql or '').strip()
    if not s or not _SELECT_RE.match(s):
        raise ConnectorError(400, 'CONTROLLED_QUERY_REJECTED', '只允许单条 SELECT 查询')
    if ';' in s or '--' in s or '/*' in s or '*/' in s:
        raise ConnectorError(400, 'CONTROLLED_QUERY_REJECTED', '查询不允许分号与注释')
    m = _FORBIDDEN_RE.search(s)
    if m:
        raise ConnectorError(400, 'CONTROLLED_QUERY_REJECTED',
                             '查询包含不允许的关键字：%s' % m.group(1))
    return s


def _dsn(source: dict):
    ref = str(source.get('credential_ref') or '').strip()
    if ref:
        dsn = resolve_secret(ref)
        if not dsn:
            raise ConnectorError(503, 'DATASOURCE_UNAVAILABLE',
                                 '凭证引用未配置：%s（请在环境变量或密钥中心配置）' % ref)
        return dsn, False
    env = (os.environ.get('OFFICE_DB_READONLY_DSN') or '').strip()
    if env:
        return env, False
    return '', True


def _connect(source: dict, timeout_ms: int):
    """返回 (backend, connection, database)。凭证只在本函数内使用，不进异常文案。"""
    dsn, fallback = _dsn(source)
    if fallback:
        from app.secretary import config as sec_config

        db = dict(sec_config.DB or {})
        if not db.get('host') or not db.get('db'):
            raise ConnectorError(503, 'DATASOURCE_UNAVAILABLE',
                                 '现有业务库连接未配置（MYSQL_HOST/DB_NAME）')
        try:
            conn = pymysql.connect(
                host=db['host'], port=int(db.get('port') or 3306),
                user=db.get('user') or '', password=db.get('password') or '',
                database=db['db'], charset='utf8mb4', connect_timeout=5,
                read_timeout=max(5, int(timeout_ms / 1000) + 5), autocommit=False,
                cursorclass=pymysql.cursors.DictCursor)
        except Exception as exc:                        # noqa: BLE001
            raise ConnectorError(503, 'DATASOURCE_UNAVAILABLE',
                                 '业务库连接失败：%s' % redact_text(
                                     exc, [db.get('password') or ''])[:300])
        return 'mysql', conn, str(db['db'])
    try:
        url = make_url(dsn)
    except Exception:                                   # noqa: BLE001
        raise ConnectorError(400, 'BAD_DATASOURCE_CONFIG',
                             '凭证值不是合法的数据库 DSN')
    backend = url.get_backend_name()
    if backend not in ('mysql', 'postgresql'):
        raise ConnectorError(400, 'BAD_DATASOURCE_CONFIG',
                             '仅支持 mysql / postgresql 只读连接')
    try:
        if backend == 'mysql':
            conn = pymysql.connect(
                host=url.host or '127.0.0.1', port=int(url.port or 3306),
                user=url.username or '', password=url.password or '',
                database=url.database or None, charset='utf8mb4', connect_timeout=5,
                read_timeout=max(5, int(timeout_ms / 1000) + 5), autocommit=False,
                cursorclass=pymysql.cursors.DictCursor)
            return 'mysql', conn, str(url.database or '')
        import psycopg

        kw = {
            'host': url.host or '127.0.0.1', 'port': int(url.port or 5432),
            'user': url.username or '', 'password': url.password or '',
            'dbname': url.database or '', 'connect_timeout': 5, 'autocommit': False,
        }
        for key in ('sslmode', 'options', 'application_name'):
            if url.query.get(key):
                kw[key] = url.query[key]
        conn = psycopg.connect(**kw)
        return 'postgresql', conn, str(url.database or '')
    except ConnectorError:
        raise
    except Exception as exc:                            # noqa: BLE001
        raise ConnectorError(503, 'DATASOURCE_UNAVAILABLE',
                             '数据库连接失败：%s' % redact_text(exc)[:300])


def _map_error(exc, backend: str, timeout_ms: int, secrets=()):
    msg = redact_text(exc, secrets)
    low = msg.lower()
    if backend == 'mysql':
        try:
            code = int(exc.args[0])
        except Exception:                               # noqa: BLE001
            code = None
        if code == 3024 or 'maximum statement execution time' in low:
            return ConnectorError(408, 'QUERY_TIMEOUT', '查询超时（%d ms）' % int(timeout_ms))
        if code == 1792 or 'read-only' in low or 'read only' in low:
            return ConnectorError(400, 'CONTROLLED_QUERY_REJECTED', '只读事务拒绝写操作')
        if code in (2003, 2006, 2013, 2055, 1045, 1044, 1049):
            return ConnectorError(503, 'DATASOURCE_UNAVAILABLE',
                                  '业务库连接失败：%s' % msg[:300])
        return ConnectorError(400, 'CONTROLLED_QUERY_REJECTED',
                              '查询执行失败：%s' % msg[:300])
    sqlstate = str(getattr(exc, 'sqlstate', '') or '')
    if sqlstate == '57014' or 'statement timeout' in low or 'canceling statement' in low:
        return ConnectorError(408, 'QUERY_TIMEOUT', '查询超时（%d ms）' % int(timeout_ms))
    if sqlstate == '25006' or 'read-only transaction' in low:
        return ConnectorError(400, 'CONTROLLED_QUERY_REJECTED', '只读事务拒绝写操作')
    if sqlstate[:2] in ('08', '28') or sqlstate.startswith('3D') or sqlstate.startswith('57P'):
        return ConnectorError(503, 'DATASOURCE_UNAVAILABLE',
                              '业务库连接失败：%s' % msg[:300])
    return ConnectorError(400, 'CONTROLLED_QUERY_REJECTED',
                          '查询执行失败：%s' % msg[:300])


def _run_on(conn, backend: str, sql: str, params, timeout_ms: int, max_rows: int):
    cur = conn.cursor()
    try:
        if backend == 'mysql':
            try:
                cur.execute('SET SESSION MAX_EXECUTION_TIME=%d' % int(timeout_ms))
            except Exception:                           # noqa: BLE001
                pass
            cur.execute('START TRANSACTION READ ONLY')
            cur.execute(sql, tuple(params) if params else None)
            cols = [d[0] for d in cur.description] if cur.description else []
            raw = cur.fetchmany(int(max_rows)) if cur.description else []
            conn.rollback()
            return cols, [dict(r) for r in raw]
        cur.execute('SET TRANSACTION READ ONLY')
        cur.execute('SET LOCAL statement_timeout = %d' % int(timeout_ms))
        cur.execute(sql, tuple(params) if params else None)
        cols = [d.name for d in cur.description] if cur.description else []
        raw = cur.fetchmany(int(max_rows)) if cur.description else []
        conn.rollback()
        return cols, [dict(zip(cols, row)) for row in raw]
    except Exception:
        try:
            conn.rollback()
        except Exception:                               # noqa: BLE001
            pass
        raise
    finally:
        try:
            cur.close()
        except Exception:                               # noqa: BLE001
            pass


def execute_readonly(source: dict, sql: str, params=None, *, timeout_ms: int = 3000,
                     max_rows: int = 2000, guard: bool = True) -> dict:
    """在只读事务里执行一条 SQL；guard=True 时先做单条 SELECT 校验。"""
    sql_text = assert_select_only(sql) if guard else str(sql or '').strip()
    limit_rows = max(1, int(max_rows))
    started = time.perf_counter()
    backend = None
    secrets = ()
    try:
        ref = str(source.get('credential_ref') or '').strip()
        if ref:
            secrets = (resolve_secret(ref),)
        backend, conn, _db = _connect(source, int(timeout_ms))
        try:
            cols, rows = _run_on(conn, backend, sql_text, params, int(timeout_ms), limit_rows)
        finally:
            try:
                conn.close()
            except Exception:                           # noqa: BLE001
                pass
    except ConnectorError:
        raise
    except Exception as exc:                            # noqa: BLE001
        raise _map_error(exc, backend or 'mysql', int(timeout_ms), secrets)
    return {
        'columns': cols, 'rows': rows,
        'elapsed_ms': int((time.perf_counter() - started) * 1000),
    }


def test_connection(source: dict, login: str | None = None) -> dict:
    started = time.perf_counter()
    warning = readonly_fallback_warning() if not str(source.get('credential_ref') or '').strip() else ''
    try:
        execute_readonly(source, 'SELECT 1 AS ok', timeout_ms=5000, max_rows=1)
        ok, message = True, '数据库只读连接成功'
    except ConnectorError as exc:
        ok, message = False, exc.message
    except Exception as exc:                            # noqa: BLE001
        ok, message = False, redact_text(exc)[:300]
    return {
        'ok': ok, 'message': message,
        'elapsed_ms': int((time.perf_counter() - started) * 1000),
        'warning': warning,
    }


def _split_object(entry, default_schema: str):
    raw = str(entry or '').strip()
    if '.' in raw:
        schema, _, table = raw.partition('.')
    else:
        schema, table = default_schema, raw
    schema, table = schema.strip(), table.strip()
    if not _IDENT_RE.match(schema) or not _IDENT_RE.match(table):
        raise ConnectorError(400, 'BAD_INTROSPECT_CONFIG',
                             '对象名不合法：%s（只允许 schema.table，字母数字下划线）' % raw)
    return schema, table


def read_structure(source: dict, *, schema: str | None = None, objects=None) -> dict:
    """只读读取库结构，不写 ds_dataset/ds_field；返回 tables[{schema,table,kind,locator,fields}]。"""
    config = dict(source.get('config') or {})
    if objects is None:
        objects = config.get('objects')
    if objects is None:
        objects = config.get('tables')
    if objects is not None and (not isinstance(objects, list) or not objects):
        raise ConnectorError(400, 'BAD_INTROSPECT_CONFIG',
                             'config.objects 必须是非空数组（表/视图名，可含 schema.）')
    timeout_ms = 8000
    backend, conn, default_db = _connect(source, timeout_ms)
    try:
        def _val(row, key, default=None):
            if not isinstance(row, dict):
                return default
            if key in row:
                return row[key]
            for k, v in row.items():
                if str(k).lower() == key:
                    return v
            return default

        default_schema = str(schema or config.get('schema')
                             or (default_db if backend == 'mysql' else 'public'))
        if objects is None:
            max_objects = int(config.get('max_objects') or 200)
            _, rows = _run_on(
                conn, backend,
                'SELECT table_name FROM information_schema.tables '
                "WHERE table_schema = %s AND table_type IN ('BASE TABLE','VIEW') "
                'ORDER BY table_name',
                [default_schema], timeout_ms, max_objects + 1)
            if len(rows) > max_objects:
                raise ConnectorError(
                    400, 'BAD_INTROSPECT_CONFIG',
                    'schema %s 下对象超过 %d 个，请在 config.objects 指定要接入的表/视图'
                    % (default_schema, max_objects))
            objects = [str(_val(r, 'table_name')) for r in rows]
        bundles = []
        for entry in objects:
            obj_schema, table = _split_object(entry, default_schema)
            _, tbl = _run_on(
                conn, backend,
                'SELECT table_type FROM information_schema.tables '
                'WHERE table_schema = %s AND table_name = %s',
                [obj_schema, table], timeout_ms, 1)
            if not tbl:
                raise ConnectorError(400, 'BAD_INTROSPECT_CONFIG',
                                     '表/视图不存在：%s.%s' % (obj_schema, table))
            table_type = str(_val(tbl[0], 'table_type') or '')
            _, cols = _run_on(
                conn, backend,
                'SELECT column_name, data_type, is_nullable FROM information_schema.columns '
                'WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position',
                [obj_schema, table], timeout_ms, 2000)
            _, pks = _run_on(
                conn, backend,
                'SELECT kcu.column_name AS column_name FROM information_schema.table_constraints tc '
                'JOIN information_schema.key_column_usage kcu '
                '  ON tc.constraint_name = kcu.constraint_name '
                ' AND tc.table_schema = kcu.table_schema '
                ' AND tc.table_name = kcu.table_name '
                "WHERE tc.constraint_type = 'PRIMARY KEY' "
                '  AND tc.table_schema = %s AND tc.table_name = %s',
                [obj_schema, table], timeout_ms, 200)
            pk_set = {str(_val(r, 'column_name')) for r in pks}
            fields = []
            sort_no = 0
            for c in cols:
                name = str(_val(c, 'column_name') or '')
                if not _IDENT_RE.match(name):
                    continue
                sens = guess_sensitive(name)
                if sens is None:
                    continue
                dtype = guess_dtype(_val(c, 'data_type') or '')
                fields.append({
                    'source_name': name, 'display_name': name, 'dtype': dtype,
                    'semantic_role': guess_role(name, dtype, name in pk_set),
                    'nullable': str(_val(c, 'is_nullable') or 'YES').upper() in ('YES', 'T', 'TRUE'),
                    'pk': name in pk_set, 'sensitive_level': sens[0], 'mask_rule': sens[1],
                    'sort_no': sort_no,
                })
                sort_no += 1
            kind = 'db_view' if 'VIEW' in table_type.upper() else 'db_table'
            bundles.append({
                'schema': obj_schema, 'table': table, 'kind': kind,
                'locator': {'schema': obj_schema, 'view_or_table': table},
                'fields': fields,
            })
        return {
            'tables': bundles,
            'warning': readonly_fallback_warning() if not str(source.get('credential_ref') or '').strip() else '',
        }
    finally:
        try:
            conn.close()
        except Exception:                               # noqa: BLE001
            pass


def introspect(source: dict, login: str | None = None) -> dict:
    out = read_structure(source)
    bundles = []
    for item in out.get('tables') or []:
        ds = save_draft_dataset(
            source, '%s_%s' % (source.get('code') or 'ds', item['table']), item['table'],
            item['kind'], item['locator'], {}, item['fields'],
            owner_login=str(source.get('owner_login') or ''))
        bundles.append(ds)
    return {
        'datasets': bundles,
        'created': sum(1 for b in bundles if b.get('created')),
        'existing': sum(1 for b in bundles if not b.get('created')),
        'warning': out.get('warning') or '',
    }


def table_ref(dataset: dict) -> str:
    locator = dict(dataset.get('locator') or {})
    schema = str(locator.get('schema') or '').strip()
    table = str(locator.get('view_or_table') or locator.get('table') or locator.get('view') or '').strip()
    if not _IDENT_RE.match(schema) or not _IDENT_RE.match(table):
        raise ConnectorError(400, 'CONTROLLED_QUERY_REJECTED', '数据集定位不合法（需登记 schema.view_or_table）')
    return '%s.%s' % (schema, table)


def sample_rows(source: dict, dataset: dict, fields: list[dict], limit: int = 20,
                login: str | None = None) -> dict:
    names = []
    for f in fields or []:
        name = str(f.get('source_name') or '')
        if _IDENT_RE.match(name):
            names.append(name)
    if not names:
        raise ConnectorError(400, 'CONTROLLED_QUERY_REJECTED', '数据集没有可查询的白名单字段')
    limit = max(1, min(int(limit or 20), 100))
    sql = 'SELECT %s FROM %s LIMIT %%s' % (', '.join(names), table_ref(dataset))
    out = execute_readonly(source, sql, [limit], timeout_ms=3000, max_rows=limit)
    return {'columns': out['columns'], 'rows': out['rows'], 'row_count': len(out['rows'])}
