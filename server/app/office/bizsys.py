# -*- coding: utf-8 -*-
"""二轮接入包模型（AP-01）：biz_system / access_package / biz_system_item / access_credential。

新表由本模块幂等 ensure；不改 office/init.py 的 29 表清单。
凭证只以密文落 office.access_credential，键为 credential_ref，值不返回/不记日志。
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os

from sqlalchemy import text

from app.core.database import chat_engine

logger = logging.getLogger(__name__)

_SCHEMA_READY = False

_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS office.biz_system (
        id                  bigserial PRIMARY KEY,
        code                varchar(64) NOT NULL UNIQUE,
        name                text NOT NULL DEFAULT '',
        owner_login         text NOT NULL DEFAULT '',
        description         text NOT NULL DEFAULT '',
        env                 text NOT NULL DEFAULT '',
        status              varchar(12) NOT NULL DEFAULT 'draft',
        enabled             smallint NOT NULL DEFAULT 1,
        current_package_id  bigint,
        created_by          text NOT NULL DEFAULT '',
        created_at          timestamptz NOT NULL DEFAULT now(),
        updated_at          timestamptz NOT NULL DEFAULT now()
    )""",
    """
    CREATE TABLE IF NOT EXISTS office.access_package (
        id                  bigserial PRIMARY KEY,
        system_id           bigint NOT NULL
                            REFERENCES office.biz_system(id) ON DELETE CASCADE,
        version_no          int NOT NULL,
        spec_version        varchar(16) NOT NULL DEFAULT '1',
        filename            text NOT NULL DEFAULT '',
        raw_content         text NOT NULL DEFAULT '',
        raw_format          varchar(8) NOT NULL DEFAULT 'yaml',
        sha256              varchar(64) NOT NULL DEFAULT '',
        parsed              jsonb NOT NULL DEFAULT '{}'::jsonb,
        parse_status        varchar(12) NOT NULL DEFAULT 'ok',
        parse_errors        jsonb NOT NULL DEFAULT '[]'::jsonb,
        attachments         jsonb NOT NULL DEFAULT '[]'::jsonb,
        note                text NOT NULL DEFAULT '',
        scan_status         varchar(12) NOT NULL DEFAULT 'pending',
        scan_result         jsonb NOT NULL DEFAULT '{}'::jsonb,
        scanned_at          timestamptz,
        import_status       varchar(12) NOT NULL DEFAULT 'pending',
        import_result       jsonb NOT NULL DEFAULT '{}'::jsonb,
        imported_at         timestamptz,
        created_by          text NOT NULL DEFAULT '',
        created_at          timestamptz NOT NULL DEFAULT now(),
        updated_at          timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT uk_access_package_version UNIQUE (system_id, version_no)
    )""",
    """
    CREATE INDEX IF NOT EXISTS idx_access_package_system
        ON office.access_package (system_id, version_no DESC)""",
    """
    CREATE TABLE IF NOT EXISTS office.biz_system_item (
        id                  bigserial PRIMARY KEY,
        system_id           bigint NOT NULL
                            REFERENCES office.biz_system(id) ON DELETE CASCADE,
        item_type           varchar(16) NOT NULL,
        item_id             bigint,
        item_key            varchar(160) NOT NULL DEFAULT '',
        item_name           text NOT NULL DEFAULT '',
        created_at          timestamptz NOT NULL DEFAULT now(),
        updated_at          timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT uk_biz_system_item UNIQUE (system_id, item_type, item_key)
    )""",
    """
    CREATE INDEX IF NOT EXISTS idx_biz_system_item_type
        ON office.biz_system_item (item_type, item_id)""",
    """
    CREATE TABLE IF NOT EXISTS office.access_credential (
        ref                 varchar(120) PRIMARY KEY,
        value_enc           text NOT NULL,
        updated_by          text NOT NULL DEFAULT '',
        updated_at          timestamptz NOT NULL DEFAULT now()
    )""",
)


def ensure_schema(force: bool = False) -> None:
    global _SCHEMA_READY
    if _SCHEMA_READY and not force:
        return
    with chat_engine.begin() as conn:
        for sql in _STATEMENTS:
            conn.execute(text(sql))
    _SCHEMA_READY = True


def reset_schema_cache() -> None:
    global _SCHEMA_READY
    _SCHEMA_READY = False


def _fernet():
    from cryptography.fernet import Fernet

    from app.core.config import settings

    seed = (os.environ.get('OFFICE_ACCESS_PACK_KEY') or '').strip() \
        or str(getattr(settings, 'jwt_secret', '') or '')
    key = base64.urlsafe_b64encode(
        hashlib.sha256(('office.access_pack:' + seed).encode('utf-8')).digest())
    return Fernet(key)


def encrypt_value(value: str) -> str:
    return _fernet().encrypt(str(value or '').encode('utf-8')).decode('ascii')


def decrypt_value(token: str) -> str:
    return _fernet().decrypt(str(token or '').encode('ascii')).decode('utf-8')


def put_credential(ref: str, value: str, actor: str = '') -> None:
    """加密保存一个凭证引用值；ref 由调用方校验。"""
    ensure_schema()
    enc = encrypt_value(value)
    with chat_engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO office.access_credential (ref, value_enc, updated_by, updated_at)
            VALUES (:r, :v, :by, now())
            ON CONFLICT (ref) DO UPDATE SET
                value_enc = EXCLUDED.value_enc,
                updated_by = EXCLUDED.updated_by,
                updated_at = now()"""), {'r': str(ref), 'v': enc, 'by': str(actor or '')})


def get_credential(ref: str) -> str:
    """按引用名取明文（仅进程内使用）；表不存在/无值/密钥不匹配均返回空串。"""
    ref = str(ref or '').strip()
    if not ref:
        return ''
    try:
        with chat_engine.connect() as conn:
            row = conn.execute(text(
                'SELECT value_enc FROM office.access_credential WHERE ref = :r'),
                {'r': ref}).first()
        if not row:
            return ''
        return decrypt_value(row[0])
    except Exception:                                   # noqa: BLE001 - 未初始化/解密失败按无值
        return ''


def configured_refs(refs) -> list[str]:
    names = [str(r or '').strip() for r in (refs or []) if str(r or '').strip()]
    if not names:
        return []
    try:
        with chat_engine.connect() as conn:
            rows = conn.execute(text(
                'SELECT ref FROM office.access_credential WHERE ref = ANY(:refs)'),
                {'refs': names}).fetchall()
        found = {str(r[0]) for r in rows}
    except Exception:                                   # noqa: BLE001
        found = set()
    return [r for r in names if r in found]
