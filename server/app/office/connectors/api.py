# -*- coding: utf-8 -*-
"""api 只读连接器：GET 接口、连通测试、OpenAPI 读结构、样例。"""
from __future__ import annotations

import time
from urllib.parse import urlsplit

import httpx

from app.office.connectors.base import (
    ConnectorError,
    redact_text,
    resolve_secret,
    save_draft_dataset,
)


def _config(source: dict) -> dict:
    return dict(source.get('config') or {})


def _base_url(source: dict) -> str:
    base = str(_config(source).get('base_url') or '').strip().rstrip('/')
    if not base:
        raise ConnectorError(400, 'BAD_DATASOURCE_CONFIG', 'api 数据源需配置 config.base_url')
    parts = urlsplit(base)
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        raise ConnectorError(400, 'BAD_DATASOURCE_CONFIG', 'api base_url 必须是 http(s) 地址')
    return base


def _path_url(source: dict, path: str) -> str:
    p = str(path or '/').strip() or '/'
    if not p.startswith('/') or p.startswith('//') or '..' in p or '\\' in p or '://' in p:
        raise ConnectorError(400, 'BAD_DATASET_LOCATOR',
                             '接口路径必须是以 / 开头的相对路径（不含 .. 与协议）')
    return _base_url(source) + p


def _headers(source: dict, login: str | None = None) -> dict:
    token = ''
    if login:
        try:
            from app.chat import suizhou_token

            token = suizhou_token.get(login) or ''
        except Exception:                               # noqa: BLE001
            token = ''
    if token:
        return {'Authorization': 'Bearer ' + token}
    ref = str(source.get('credential_ref') or '').strip()
    if not ref:
        return {}
    secret = resolve_secret(ref)
    if not secret:
        raise ConnectorError(503, 'DATASOURCE_UNAVAILABLE',
                             '凭证引用未配置：%s（请在环境变量或密钥中心配置）' % ref)
    cfg = _config(source)
    header = str(cfg.get('auth_header') or 'Authorization')
    scheme = cfg.get('auth_scheme', 'Bearer')
    value = ('%s %s' % (scheme, secret)).strip() if scheme else secret
    return {header: value}


def _request(source: dict, path: str, login: str | None = None, *,
             params: dict | None = None, timeout: float = 10.0) -> httpx.Response:
    url = _path_url(source, path)
    try:
        headers = _headers(source, login)
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            return client.get(url, headers=headers, params=params)
    except ConnectorError:
        raise
    except httpx.HTTPError as exc:
        raise ConnectorError(503, 'DATASOURCE_UNAVAILABLE',
                             '接口不可达：%s' % redact_text(exc)[:300])


def test_connection(source: dict, login: str | None = None) -> dict:
    started = time.perf_counter()
    cfg = _config(source)
    path = cfg.get('test_path') or cfg.get('health_path') or cfg.get('openapi_path') or '/'
    try:
        resp = _request(source, path, login, timeout=float(cfg.get('timeout_s') or 10))
        if resp.status_code >= 400:
            ok, message = False, '接口返回 HTTP %d' % resp.status_code
        else:
            ok, message = True, '接口连通成功（HTTP %d）' % resp.status_code
    except ConnectorError as exc:
        ok, message = False, exc.message
    except Exception as exc:                            # noqa: BLE001
        ok, message = False, redact_text(exc)[:300]
    return {
        'ok': ok, 'message': message,
        'elapsed_ms': int((time.perf_counter() - started) * 1000), 'warning': '',
    }


def _deref(doc: dict, node, depth: int = 0):
    while isinstance(node, dict) and node.get('$ref') and depth < 8:
        ref = str(node.get('$ref') or '')
        if not ref.startswith('#/'):
            break
        cur = doc
        for part in ref[2:].split('/'):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                cur = None
                break
        node = cur
        depth += 1
    return node


def _json_dtype(prop: dict) -> str:
    t = prop.get('type') or ''
    if t == 'integer':
        return 'int'
    if t == 'number':
        return 'number'
    if t == 'boolean':
        return 'bool'
    if t == 'string' and 'date' in str(prop.get('format') or ''):
        return 'datetime'
    if t in ('object', 'array'):
        return 'json'
    return 'text'


def _response_schema(doc: dict, op: dict):
    responses = op.get('responses') or {}
    chosen = None
    for code in ('200', '201', '202', 200, 201, 202):
        if code in responses:
            chosen = responses[code]
            break
    if chosen is None:
        for key, val in responses.items():
            if str(key).startswith('2'):
                chosen = val
                break
    if not isinstance(chosen, dict):
        return {}
    content = chosen.get('content') or {}
    media = content.get('application/json') or {}
    if not media:
        for val in content.values():
            if isinstance(val, dict) and val.get('schema'):
                media = val
                break
    schema = _deref(doc, media.get('schema') or {}) if isinstance(media, dict) else {}
    schema = _deref(doc, schema)
    if isinstance(schema, dict) and schema.get('type') == 'array':
        schema = _deref(doc, schema.get('items') or {})
    return schema if isinstance(schema, dict) else {}


def _schema_fields(doc: dict, schema: dict, op: dict) -> list[dict]:
    fields: list[dict] = []
    seen: set[str] = set()
    wrappers = {'data', 'items', 'rows', 'records', 'list', 'content', 'result'}

    def add(name: str, dtype: str, display: str = '', desc: str = ''):
        key = str(name or '').strip()
        if not key or key in seen:
            return
        seen.add(key)
        fields.append({
            'source_name': key[:128], 'display_name': (display or key)[:250],
            'dtype': dtype, 'semantic_role': 'dimension' if dtype != 'number' else 'measure',
            'nullable': True, 'description': desc or '', 'sort_no': len(fields),
        })

    def walk(node, depth: int = 0):
        if depth > 8:
            return
        node = _deref(doc, node) or {}
        if not isinstance(node, dict):
            return
        if node.get('type') == 'array' or 'items' in node:
            walk(node.get('items'), depth + 1)
            return
        props = node.get('properties')
        if not isinstance(props, dict) or not props:
            return
        if len(props) == 1 and next(iter(props)) in wrappers:
            walk(next(iter(props.values())), depth + 1)
            return
        for name, raw in props.items():
            prop = _deref(doc, raw) or {}
            if not isinstance(prop, dict):
                prop = {}
            add(name, _json_dtype(prop), prop.get('title') or '',
                prop.get('description') or '')

    walk(schema)
    if not fields:
        for p in (op.get('parameters') or []):
            p = _deref(doc, p) or {}
            if not isinstance(p, dict) or p.get('in') not in ('query',):
                continue
            ps = _deref(doc, p.get('schema') or {}) or {}
            add(p.get('name'), _json_dtype(ps if isinstance(ps, dict) else {}),
                p.get('description') or '', p.get('description') or '')
    return fields


def introspect(source: dict, login: str | None = None) -> dict:
    cfg = _config(source)
    if isinstance(cfg.get('openapi'), dict):
        doc = cfg['openapi']
    else:
        path = str(cfg.get('openapi_path') or '/v3/api-docs')
        resp = _request(source, path, login, timeout=float(cfg.get('timeout_s') or 10))
        if resp.status_code >= 400:
            raise ConnectorError(503, 'DATASOURCE_UNAVAILABLE',
                                 '读取 OpenAPI 失败：HTTP %d' % resp.status_code)
        try:
            doc = resp.json()
        except Exception:                               # noqa: BLE001
            raise ConnectorError(400, 'BAD_API_RESPONSE', 'OpenAPI 文档不是 JSON')
    if not isinstance(doc, dict) or not isinstance(doc.get('paths'), dict):
        raise ConnectorError(400, 'BAD_API_RESPONSE', 'OpenAPI 文档缺少 paths')
    allow = cfg.get('paths')
    allow_set = set(allow) if isinstance(allow, list) else None
    bundles = []
    for path, item in sorted(doc.get('paths').items()):
        if not isinstance(item, dict) or not isinstance(item.get('get'), dict):
            continue
        if allow_set is not None and path not in allow_set:
            continue
        op = dict(item['get'])
        schema = _response_schema(doc, op)
        fields = _schema_fields(doc, schema, op)
        code_base = '%s_%s' % (source.get('code') or 'ds', path)
        locator = {'method': 'GET', 'path': path}
        ds = save_draft_dataset(
            source, code_base, str(op.get('summary') or path), 'api', locator,
            {'response': schema}, fields,
            owner_login=str(source.get('owner_login') or ''))
        bundles.append(ds)
    return {
        'datasets': bundles,
        'created': sum(1 for b in bundles if b.get('created')),
        'existing': sum(1 for b in bundles if not b.get('created')),
        'warning': '',
    }


def _extract_rows(data, limit: int) -> list[dict]:
    rows = None
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        for key in ('data', 'items', 'records', 'rows', 'list', 'content'):
            val = data.get(key)
            if isinstance(val, list):
                rows = val
                break
            if isinstance(val, dict):
                for v2 in val.values():
                    if isinstance(v2, list):
                        rows = v2
                        break
            if rows is not None:
                break
        if rows is None:
            rows = [data]
    if not isinstance(rows, list):
        rows = []
    out = [dict(r) for r in rows if isinstance(r, dict)][:limit]
    return out


def sample_rows(source: dict, dataset: dict, fields: list[dict], limit: int = 20,
                login: str | None = None) -> dict:
    locator = dict(dataset.get('locator') or {})
    path = str(locator.get('path') or '')
    params = locator.get('params') if isinstance(locator.get('params'), dict) else None
    resp = _request(source, path, login, params=params, timeout=float(_config(source).get('timeout_s') or 10))
    if resp.status_code >= 400:
        raise ConnectorError(503, 'DATASOURCE_UNAVAILABLE', '接口返回 HTTP %d' % resp.status_code)
    try:
        data = resp.json()
    except Exception:                                   # noqa: BLE001
        raise ConnectorError(400, 'BAD_API_RESPONSE', '接口返回不是 JSON')
    limit = max(1, min(int(limit or 20), 100))
    rows = _extract_rows(data, limit)
    allow = {str(f.get('source_name')) for f in (fields or [])}
    columns = []
    for f in (fields or []):
        name = str(f.get('source_name') or '')
        if name and (not allow or name in allow):
            columns.append(name)
    if not columns:
        for r in rows:
            for k in r.keys():
                if k not in columns:
                    columns.append(str(k))
    rows = [{k: r.get(k) for k in columns} for r in rows[:limit]]
    return {'columns': columns, 'rows': rows, 'row_count': len(rows)}
