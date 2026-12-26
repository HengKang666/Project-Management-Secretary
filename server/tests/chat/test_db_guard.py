# -*- coding: utf-8 -*-
"""测试库守卫验收：只允许独立测试库（*_test），绝不碰 ad_new。

不写死具体测试库名（不同 Bot/不同任务可以各用一个 *_test 库，避免并发互清）。
跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

import os

import pytest


def test_env_pinned_to_test_db():
    from app.core.config import settings
    from sqlalchemy.engine import make_url

    assert make_url(settings.database_url).database.endswith('_test'), settings.database_url
    assert '127.0.0.1:5434' in settings.database_url
    assert make_url(os.environ['CHAT_DATABASE_URL']).database.endswith('_test')


def test_guard_rejects_non_test_names():
    from _dbguard import check_name

    for bad in ('ad_new', 'ad_todo', 'dlj_data', 'kb_system', 'ad_chat', ''):
        with pytest.raises(AssertionError):
            check_name(bad)
    assert check_name('ad_new_test') == 'ad_new_test'
    assert check_name('ad_new_w78_test') == 'ad_new_w78_test'
    assert check_name('foo_test') == 'foo_test'


def test_engines_really_on_test_db():
    from app.core.database import chat_engine
    from _dbguard import check_engine, require_test_db

    assert check_engine(chat_engine).endswith('_test')
    assert require_test_db(chat_engine).endswith('_test')
