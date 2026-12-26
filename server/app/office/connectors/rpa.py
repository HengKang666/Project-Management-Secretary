# -*- coding: utf-8 -*-
"""rpa 连接器（预留）：老系统兜底，需人工确认 + 审计，未实现返回 NOT_IMPLEMENTED。"""
from __future__ import annotations

from app.office.connectors.base import ConnectorError


def test_connection(source: dict, login: str | None = None) -> dict:
    return {'ok': False, 'message': 'RPA 连接器预留，尚未实现（NOT_IMPLEMENTED）',
            'elapsed_ms': 0, 'warning': ''}


def introspect(source: dict, login: str | None = None) -> dict:
    raise ConnectorError(501, 'NOT_IMPLEMENTED', 'RPA 连接器预留，尚未实现')


def sample_rows(source: dict, dataset: dict, fields: list[dict], limit: int = 20,
                login: str | None = None) -> dict:
    raise ConnectorError(501, 'NOT_IMPLEMENTED', 'RPA 连接器预留，尚未实现')
