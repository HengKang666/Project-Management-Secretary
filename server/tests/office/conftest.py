# -*- coding: utf-8 -*-
"""office 测试基建（FND-01）：只认 `TEST_DATABASE_URL`，库名必须 `*_test`，主机端口必须是本机 5434。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402

TEST_DATABASE_URL = (os.environ.get('TEST_DATABASE_URL') or '').strip()
if not TEST_DATABASE_URL:
    pytest.skip(
        '需要独立测试库：请设置 TEST_DATABASE_URL '
        '（例 postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_office_test）。'
        '未设置时不会回退到开发库 ad_new。',
        allow_module_level=True,
    )

from sqlalchemy.engine import make_url  # noqa: E402

_DB_NAME = str(make_url(TEST_DATABASE_URL).database or '')
if not _DB_NAME.endswith('_test'):
    raise RuntimeError(
        '拒绝跑测试：TEST_DATABASE_URL 的库名必须是 *_test，当前 %r。'
        '不会回退到开发库 ad_new。' % _DB_NAME)

os.environ['DATABASE_URL'] = TEST_DATABASE_URL
os.environ['CHAT_DATABASE_URL'] = TEST_DATABASE_URL
os.environ.pop('TODO_DATABASE_URL', None)


@pytest.fixture(scope='session', autouse=True)
def _guard_and_schema():
    """硬闸（库名/主机/端口）+ 确保 chat/agent 旧表存在（office 扩列依赖它们）。"""
    from sqlalchemy import text

    from app.core.database import chat_engine

    url = chat_engine.url
    assert str(url.host or '') == '127.0.0.1', '测试库主机必须是 127.0.0.1，当前 %s' % url.host
    assert int(url.port or 0) == 5434, '测试库端口必须是 5434，当前 %s' % url.port
    with chat_engine.connect() as conn:
        name = str(conn.execute(text('select current_database()')).scalar_one())
    assert name.endswith('_test'), '拒绝在非测试库上跑：%s' % name
    from app.chat.init import ensure as chat_ensure
    chat_ensure()
    yield


@pytest.fixture(autouse=True)
def _offline_identity(monkeypatch):
    """office 测试不连 MySQL 业务库：who 的取数入口 _from_business_db 默认返回空身份。"""
    from app.services import identity

    monkeypatch.setattr(identity, 'CACHE', {})
    monkeypatch.setattr(identity, '_from_business_db', lambda login: {})
