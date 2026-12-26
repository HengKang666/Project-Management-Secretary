# -*- coding: utf-8 -*-
"""聊天接口测试基建：硬钉**独立测试库**、连库前守卫、起 app、造测试 actor。

W74 起：只认 `TEST_DATABASE_URL`，库名必须以 `_test` 结尾，**绝不回退到 ad_new**；
没设测试库时整组用例跳过，清库前再校验一次库名（不对就报错退出）。
"""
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
        '（例 postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_test）。'
        '未设置时不会回退到开发库 ad_new。',
        allow_module_level=True,
    )

from sqlalchemy.engine import make_url  # noqa: E402

_TEST_DB_NAME = str(make_url(TEST_DATABASE_URL).database or '')
if not _TEST_DB_NAME.endswith('_test'):
    raise RuntimeError(
        '拒绝跑测试：TEST_DATABASE_URL 的库名必须是 *_test，当前 %r。'
        '不会回退到开发库 ad_new。' % _TEST_DB_NAME)

os.environ['DATABASE_URL'] = TEST_DATABASE_URL
os.environ['CHAT_DATABASE_URL'] = TEST_DATABASE_URL
os.environ.pop('TODO_DATABASE_URL', None)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from _dbguard import check_engine, require_test_db  # noqa: E402


class FakeActor:
    def __init__(self, login: str = "a", name: str = "", is_admin: bool = False):
        self.username = login
        self.name = name
        self.is_admin = is_admin


@pytest.fixture(autouse=True)
def fake_people(monkeypatch):
    """成员校验只查测试员工 a/b/c/d；待办身份不连业务库。"""
    from app.chat import api as chat_api

    monkeypatch.setattr(chat_api, '_person', lambda login: {
        'login': login, 'name': login.upper(),
        'employee_id': 1 if login in ('a', 'b', 'c', 'd') else 0})
    monkeypatch.setattr(chat_api, '_todo_me', lambda actor: {
        'login': actor.username, 'name': actor.name, 'dept_id': 0, 'roles': [],
        'level': 2, 'is_admin': False})
    # 单测不连真模型：advice 默认走模板；需要测模型路径的用例自己再 patch
    from app.chat import advice as chat_advice

    def _no_model(*a, **kw):
        raise RuntimeError('no model in tests')

    monkeypatch.setattr(chat_advice, '_model_advice', _no_model)
    monkeypatch.setattr(chat_advice, '_BREAKER', {'until': 0.0})
    # 默认不跑后台建议回填：避免上一条用例的后台线程把 WS 事件带进下一条用例；
    # test_chat_advice 自己恢复真实 schedule。
    from app.chat import draft_advice as chat_draft_advice

    monkeypatch.setattr(chat_draft_advice, 'schedule', lambda *a, **k: None)


@pytest.fixture()
def api():
    from app.chat import api as chat_api
    from app.chat import ws as chat_ws
    from app.core.deps import get_current_actor

    a = FastAPI()
    a.include_router(chat_api.router, prefix="/api")
    a.include_router(chat_ws.router)
    a.dependency_overrides[get_current_actor] = lambda: FakeActor("a", "甲")
    return a


@pytest.fixture()
def acting(api):
    """`acting("b")` 切换当前请求身份。"""
    from app.core.deps import get_current_actor

    def set_actor(login: str, name: str = "", is_admin: bool = False):
        actor = FakeActor(login, name, is_admin)
        api.dependency_overrides[get_current_actor] = lambda: actor
        return actor

    return set_actor


@pytest.fixture()
def client(api):
    return TestClient(api)


@pytest.fixture()
def chat_db():
    """每个用例前清空**测试库**里的 ad_chat 表；库名不是 *_test 直接报错，不清。"""
    from app.chat.init import ensure
    from app.core.database import chat_engine

    check_engine(chat_engine)
    require_test_db(chat_engine)       # 清库前硬闸
    ensure()
    require_test_db(chat_engine)
    with chat_engine.begin() as c:
        c.exec_driver_sql(
            "TRUNCATE ad_chat.suizhou_token, ad_chat.chat_task_draft, "
            "ad_chat.chat_task_event, "
            "ad_chat.chat_task_receipt, ad_chat.chat_task_notice, ad_chat.chat_task, "
            "ad_chat.chat_task_rule, ad_chat.chat_task_remind_pending, "
            "ad_chat.chat_message, ad_chat.chat_member, ad_chat.chat_conversation "
            "RESTART IDENTITY CASCADE")
    yield
