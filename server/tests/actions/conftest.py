# -*- coding: utf-8 -*-
"""T13 动作注册表/执行器测试基建：硬钉独立测试库，起一个只挂 actions 路由的小 app。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402

TEST_DATABASE_URL = (os.environ.get('TEST_DATABASE_URL') or '').strip()
if not TEST_DATABASE_URL:
    pytest.skip('需要独立测试库：请设置 TEST_DATABASE_URL（库名以 _test 结尾）',
                allow_module_level=True)

from sqlalchemy.engine import make_url  # noqa: E402

_DB_NAME = str(make_url(TEST_DATABASE_URL).database or '')
if not _DB_NAME.endswith('_test'):
    raise RuntimeError('拒绝跑测试：TEST_DATABASE_URL 的库名必须是 *_test，当前 %r。' % _DB_NAME)

os.environ['DATABASE_URL'] = TEST_DATABASE_URL
os.environ['CHAT_DATABASE_URL'] = TEST_DATABASE_URL
os.environ.pop('TODO_DATABASE_URL', None)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402


class FakeActor:
    type = 'user'

    def __init__(self, username: str = 't13_user', permissions=('search:query',),
                 is_admin: bool = False, user_id: int = 9901):
        self.username = username
        self.display_name = username
        self.permissions = set(permissions)
        self.is_admin = is_admin
        self.user_id = user_id


@pytest.fixture()
def actions_env():
    """建 action_run 表，清掉上一轮测试的行。"""
    from app.actions import store
    from app.chat.init import ensure as chat_ensure
    from app.core.database import SessionLocal, SessionLocalChat

    chat_ensure()
    store.ensure_schema()
    with SessionLocalChat.begin() as db:
        db.execute(text("DELETE FROM ad_chat.action_run WHERE action_id LIKE 'test.%'"))
        db.execute(text("DELETE FROM ad_chat.suizhou_token WHERE login LIKE 't13_%'"))
    with SessionLocal.begin() as db:
        db.execute(text("DELETE FROM audit_log WHERE action LIKE 'action.test.%'"))
    yield
    with SessionLocalChat.begin() as db:
        db.execute(text("DELETE FROM ad_chat.action_run WHERE action_id LIKE 'test.%'"))
        db.execute(text("DELETE FROM ad_chat.suizhou_token WHERE login LIKE 't13_%'"))


@pytest.fixture()
def actor():
    return FakeActor()


@pytest.fixture()
def api(actions_env, actor, monkeypatch):
    from app.actions import api as actions_api
    from app.core.config import settings
    from app.core.deps import get_current_actor

    monkeypatch.setattr(settings, 'suizhou_base_url', 'http://suizhou.test')
    a = FastAPI()
    a.include_router(actions_api.router, prefix='/api')
    a.dependency_overrides[get_current_actor] = lambda: actor
    return a


@pytest.fixture()
def client(api):
    return TestClient(api)


@pytest.fixture()
def acting(api):
    def set_actor(new_actor):
        from app.core.deps import get_current_actor

        api.dependency_overrides[get_current_actor] = lambda: new_actor
        return new_actor

    return set_actor


@pytest.fixture()
def test_actions():
    """注册 3 个测试动作：读、管理员只读、需确认的写（带对账查询）。"""
    from app.actions import registry

    defs = [
        registry.ActionDef(
            action_id='test.read', title='测试只读', system='suizhou',
            http={'method': 'GET', 'path': '/api/power/budgetExecution/dashboard'},
            params_schema={'type': 'object', 'properties': {
                'year': {'type': 'integer', 'min': 1900, 'max': 9998}}},
            risk='L0', need_confirm=False, idempotency='idempotency_key',
            permission='search:query', audit_code='action.test.read', timeout_s=0.2),
        registry.ActionDef(
            action_id='test.admin', title='管理员只读', system='suizhou',
            http={'method': 'GET', 'path': '/api/power/budgetExecution/dashboard'},
            params_schema={'type': 'object', 'properties': {}},
            risk='L0', need_confirm=False, idempotency='idempotency_key',
            permission='system:config', audit_code='action.test.admin', timeout_s=0.2),
        registry.ActionDef(
            action_id='test.write', title='测试写操作', system='suizhou',
            http={'method': 'POST', 'path': '/api/power/workOrder/update'},
            params_schema={'type': 'object', 'properties': {
                'id': {'type': 'integer', 'required': True},
                'status': {'type': 'integer', 'enum': [7, 10]}}},
            risk='L1', need_confirm=True, idempotency='task_id+action_id',
            permission='search:query', audit_code='action.test.write', timeout_s=0.2,
            reconcile={'method': 'GET', 'path': '/api/power/workOrder/get'}),
    ]
    for d in defs:
        registry.unregister(d.action_id)
        registry.register(d)
    yield [d.action_id for d in defs]
    for d in defs:
        registry.unregister(d.action_id)
