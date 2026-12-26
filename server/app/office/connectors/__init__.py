# -*- coding: utf-8 -*-
"""数据接入连接器工厂：kind → connector。"""
from __future__ import annotations

from app.office.connectors import api, db, file, mq, rpa
from app.office.connectors.base import (
    ConnectorError,
    readonly_fallback_warning,
    redact_config,
    redact_text,
    resolve_secret,
)

_CONNECTORS = {
    'api': api,
    'db': db,
    'file': file,
    'mq': mq,
    'rpa': rpa,
}
KINDS = tuple(_CONNECTORS)


def get(kind: str):
    mod = _CONNECTORS.get(str(kind or '').strip())
    if mod is None:
        raise ConnectorError(400, 'BAD_SOURCE_KIND',
                             '数据源类型只能是 %s' % '/'.join(KINDS))
    return mod


def test_source(source: dict, login: str | None = None) -> dict:
    return get(source.get('kind')).test_connection(source, login)


def introspect(source: dict, login: str | None = None) -> dict:
    return get(source.get('kind')).introspect(source, login)


def sample_rows(source: dict, dataset: dict, fields: list[dict], limit: int = 20,
                login: str | None = None) -> dict:
    return get(source.get('kind')).sample_rows(source, dataset, fields, limit, login)


__all__ = [
    'ConnectorError', 'KINDS', 'get', 'test_source', 'introspect', 'sample_rows',
    'readonly_fallback_warning', 'redact_config', 'redact_text', 'resolve_secret',
]
