# -*- coding: utf-8 -*-
"""连接器公共：错误、凭证引用、输出脱敏、草稿数据集落库。"""
from __future__ import annotations

import json
import os
import re

from sqlalchemy import text

SECRET_KEY_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
SENSITIVE_KEY_RE = re.compile(
    r'(secret|password|passwd|token|api[_-]?key|private[_-]?key|authorization|dsn)', re.I)
URL_USERINFO_RE = re.compile(r'([a-zA-Z][a-zA-Z0-9+.-]*://)([^/@\s]+)@')

SAFE_NAME_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')


class ConnectorError(Exception):
    def __init__(self, status: int, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = detail or {}


def redact_text(text, secrets=()) -> str:
    out = str(text or '')
    for s in secrets or ():
        if s and len(str(s)) >= 3:
            out = out.replace(str(s), '***')
    return URL_USERINFO_RE.sub(r'\1***@', out)


def redact_config(value):
    """返回配置副本：敏感键值打码，URL 中的 user:pass@ 打码。"""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            out[k] = '***' if SENSITIVE_KEY_RE.search(str(k)) else redact_config(v)
        return out
    if isinstance(value, list):
        return [redact_config(v) for v in value]
    if isinstance(value, str):
        return URL_USERINFO_RE.sub(r'\1***@', value)
    return value


def resolve_secret(ref: str) -> str:
    """按引用名取值：进程环境变量优先，其次项目 .env；值绝不回显。"""
    ref = str(ref or '').strip()
    if not ref:
        return ''
    if not SECRET_KEY_RE.match(ref):
        raise ConnectorError(400, 'BAD_CREDENTIAL_REF',
                             'credential_ref 只能是环境变量名/密钥引用名，不能填明文凭证')
    val = os.environ.get(ref)
    if val:
        return str(val)
    try:
        from app.secretary import config as secretary_config

        val = (secretary_config.ENV or {}).get(ref)
    except Exception:                                   # noqa: BLE001
        val = None
    if not val:
        try:
            from app.office import bizsys

            val = bizsys.get_credential(ref)
        except Exception:                               # noqa: BLE001
            val = None
    return str(val or '')


def readonly_fallback_warning() -> str:
    if os.environ.get('OFFICE_DB_READONLY_DSN'):
        return ''
    return ('当前未配置 OFFICE_DB_READONLY_DSN：db 数据源将回落现有业务连接'
            '（已强制只读事务、仅登记数据集与白名单字段、受控查询、行数上限与超时）；'
            '正式上线前请配置只读账号/视图。')


def _jsonb(value) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


def _dataset_code(conn, base: str, source_id: int):
    base = re.sub(r'[^a-z0-9_]', '_', str(base or '').lower()).strip('_') or 'ds'
    base = base[:60]
    row = conn.execute(
        text('SELECT id, source_id FROM office.ds_dataset WHERE code = :c'), {'c': base}).first()
    if row is None:
        return base, False
    if int(row[1]) == int(source_id):
        return base, True
    i = 2
    while True:
        cand = ('%s_%d' % (base, i))[:64]
        exists = conn.execute(
            text('SELECT 1 FROM office.ds_dataset WHERE code = :c'), {'c': cand}).first()
        if not exists:
            return cand, False
        i += 1


def save_draft_dataset(source: dict, code_base: str, name: str, kind: str, locator: dict,
                       payload_schema: dict | None, fields: list[dict],
                       owner_login: str = '') -> dict:
    """把读结构结果写成 ds_dataset + ds_field 草稿；同源同 code 幂等复用。"""
    from app.core.database import chat_engine

    with chat_engine.begin() as conn:
        code, reuse = _dataset_code(conn, code_base, int(source['id']))
        if reuse:
            ds = conn.execute(text(
                'SELECT id, code, name, kind, locator FROM office.ds_dataset WHERE code = :c'),
                {'c': code}).mappings().first()
            ds_id = int(ds['id'])
        else:
            ds_id = int(conn.execute(text("""
                INSERT INTO office.ds_dataset
                    (source_id, code, name, kind, locator, payload_schema, default_scope,
                     owner_login, enabled, status)
                VALUES (:sid, :code, :name, :kind, CAST(:loc AS jsonb), CAST(:ps AS jsonb),
                        '{}'::jsonb, :owner, 1, 'draft')
                RETURNING id"""), {
                'sid': int(source['id']), 'code': code, 'name': name or code, 'kind': kind,
                'loc': _jsonb(locator), 'ps': _jsonb(payload_schema or {}),
                'owner': owner_login or str(source.get('owner_login') or ''),
            }).scalar())
        for i, f in enumerate(fields or []):
            sname = str(f.get('source_name') or '').strip()
            if not sname:
                continue
            conn.execute(text("""
                INSERT INTO office.ds_field
                    (dataset_id, source_name, display_name, dtype, semantic_role, unit,
                     nullable, pk, watermark, sensitive_level, mask_rule, description, sort_no)
                VALUES (:did, :sn, :dn, :dt, :sr, :unit, :nullable, :pk, :wm, :sl, :mr, :des, :sn_no)
                ON CONFLICT (dataset_id, source_name) DO NOTHING"""), {
                'did': ds_id, 'sn': sname[:128], 'dn': str(f.get('display_name') or '')[:250],
                'dt': str(f.get('dtype') or '')[:16], 'sr': str(f.get('semantic_role') or 'text'),
                'unit': str(f.get('unit') or '')[:32], 'nullable': bool(f.get('nullable', True)),
                'pk': bool(f.get('pk', False)), 'wm': bool(f.get('watermark', False)),
                'sl': str(f.get('sensitive_level') or 'none'),
                'mr': str(f.get('mask_rule') or 'none'),
                'des': str(f.get('description') or ''), 'sn_no': int(f.get('sort_no', i)) if f.get('sort_no') is not None else i,
            })
        ds = conn.execute(text("""
            SELECT id, code, name, kind, locator, status FROM office.ds_dataset WHERE id = :i"""),
            {'i': ds_id}).mappings().first()
        fl = conn.execute(text("""
            SELECT id, dataset_id, source_name, display_name, dtype, semantic_role, unit,
                   nullable, pk, watermark, sensitive_level, mask_rule, description, sort_no
            FROM office.ds_field WHERE dataset_id = :i ORDER BY sort_no, id"""),
            {'i': ds_id}).mappings().all()
    return {
        'id': int(ds['id']), 'code': ds['code'], 'name': ds['name'], 'kind': ds['kind'],
        'locator': ds['locator'], 'status': ds['status'], 'created': not reuse,
        'fields': [dict(x) for x in fl],
    }


def guess_dtype(raw: str) -> str:
    s = str(raw or '').strip().lower()
    if any(k in s for k in ('int', 'serial')):
        return 'int'
    if any(k in s for k in ('decimal', 'numeric', 'number', 'float', 'double', 'real', 'money')):
        return 'number'
    if 'bool' in s or s in ('bit',):
        return 'bool'
    if any(k in s for k in ('timestamp', 'datetime')):
        return 'datetime'
    if s == 'date':
        return 'date'
    if any(k in s for k in ('time',)):
        return 'time'
    if 'json' in s:
        return 'json'
    if any(k in s for k in ('char', 'text', 'string', 'uuid', 'clob')):
        return 'text'
    return (s or 'text')[:16]


def guess_role(name: str, dtype: str, pk: bool) -> str:
    n = str(name or '').lower()
    if pk or n == 'id':
        return 'key'
    if dtype in ('datetime', 'date', 'time') or n in ('year', 'stat_year') \
            or n.endswith('_time') or n.endswith('_date') or n.endswith('_at'):
        return 'time'
    if any(k in n for k in ('remark', 'description', 'content', 'note', 'img', 'image', 'summary')):
        return 'text'
    if dtype in ('int', 'number'):
        if n.endswith('_id') or n.endswith('_code') or n.startswith('is_') or n.endswith('_flag'):
            return 'dimension'
        return 'measure'
    if n.endswith('_id') or n.endswith('_code') or n.endswith('_name') or n.endswith('_type'):
        return 'dimension'
    return 'dimension'


def guess_sensitive(name: str):
    """返回 (sensitive_level, mask_rule)；凭证类列直接返回 None 表示不登记。"""
    n = str(name or '').lower()
    if any(k in n for k in ('password', 'passwd', 'login_pwd', 'employee_uid', 'secret',
                            'token', 'credential')):
        return None
    if any(k in n for k in ('phone', 'mobile', 'id_card', 'identity_number', 'identity_no')):
        return ('sensitive', 'mask_middle')
    if 'id_card' in n or 'identity' in n:
        return ('sensitive', 'mask_middle')
    return ('none', 'none')
