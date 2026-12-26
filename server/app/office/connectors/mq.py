# -*- coding: utf-8 -*-
"""mq 连接器（预留）：接口形状先固定，未实现如实返回 NOT_IMPLEMENTED。"""
from __future__ import annotations

from app.office.connectors.base import ConnectorError


def test_connection(source: dict, login: str | None = None) -> dict:
    return {'ok': False, 'message': '中台消息连接器预留，尚未实现（NOT_IMPLEMENTED）',
            'elapsed_ms': 0, 'warning': ''}


def introspect(source: dict, login: str | None = None) -> dict:
    raise ConnectorError(501, 'NOT_IMPLEMENTED', '中台消息连接器预留，尚未实现')


def sample_rows(source: dict, dataset: dict, fields: list[dict], limit: int = 20,
                login: str | None = None) -> dict:
    raise ConnectorError(501, 'NOT_IMPLEMENTED', '中台消息连接器预留，尚未实现')
