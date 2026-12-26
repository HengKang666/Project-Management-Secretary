# -*- coding: utf-8 -*-
"""T4 / W83 验收：记忆看得见、删得掉，且只碰本人。

覆盖：
1. 造 3 条记忆 → GET /api/chat/memory 返回 3 条且带类型
2. DELETE 一条 → 只剩 2 条；另一个账号查不到这 3 条
3. 删别人的 id → 404，别人的记忆不减少
4. POST forget-all → 本人 0 条；另一账号的记忆不受影响
5. 无凭证 → 401
6. 底层的 list_mine / forget / forget_all（登录名签名）与模型工具注册

跑法： cd server; $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_test';
      py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

UID_A = 990001
UID_B = 990002
LOGIN_A = 'mema'
LOGIN_B = 'memb'

MEM_A = [('preference', '以后周报都周五下午发'),
         ('fact', '我在营销部，负责资金盘子'),
         ('artifact', '十月报表.xlsx 已经交过')]


@pytest.fixture()
def app_mem():
    from app.chat import memory_api

    a = FastAPI()
    a.include_router(memory_api.router, prefix='/api')
    return a


@pytest.fixture()
def mem_client(app_mem):
    return TestClient(app_mem)


@pytest.fixture()
def mem_acting(app_mem):
    from app.core.deps import get_current_actor

    def set_actor(login: str, user_id: int):
        actor = SimpleNamespace(username=login, user_id=user_id, is_admin=False)
        app_mem.dependency_overrides[get_current_actor] = lambda: actor
        return actor

    yield set_actor


def _clean(chat_db) -> None:
    from app.core.database import SessionLocalChat

    with SessionLocalChat.begin() as db:
        db.execute(text('DELETE FROM qa.agent_memory WHERE user_id IN (:a, :b)'),
                   {'a': UID_A, 'b': UID_B})
        db.execute(text('DELETE FROM public.app_user WHERE id IN (:a, :b)'),
                   {'a': UID_A, 'b': UID_B})


@pytest.fixture(autouse=True)
def clean_memory(chat_db):
    _clean(chat_db)
    yield
    _clean(chat_db)


def _seed(uid: int, rows, db=None) -> None:
    from app.core.database import SessionLocalChat

    with SessionLocalChat.begin() as db:
        for kind, body in rows:
            db.execute(text('INSERT INTO qa.agent_memory (user_id, kind, text) '
                            'VALUES (:u, :k, :t)'),
                       {'u': uid, 'k': kind, 't': body})


def _seed_account(uid: int, login: str) -> None:
    from app.core.database import SessionLocalChat

    with SessionLocalChat.begin() as db:
        db.execute(text("INSERT INTO public.app_user "
                        '(id, username, display_name, status, role, password_hash) '
                        "VALUES (:i, :u, :n, 'active', 'user', '') "
                        'ON CONFLICT (id) DO NOTHING'),
                   {'i': uid, 'u': login, 'n': login.upper()})


def _list(client) -> dict:
    r = client.get('/api/chat/memory')
    assert r.status_code == 200, r.text
    return r.json()


def test_list_mine_returns_three_with_types(mem_client, mem_acting):
    _seed(UID_A, MEM_A)
    mem_acting(LOGIN_A, UID_A)
    body = _list(mem_client)
    assert body['total'] == 3
    assert sorted(x['type'] for x in body['items']) == ['artifact', 'fact', 'preference']
    assert all(x['id'] > 0 and x['text'] for x in body['items'])
    assert all(x['created_at'] for x in body['items'])


def test_delete_one_leaves_two_and_other_account_sees_none(mem_client, mem_acting):
    _seed(UID_A, MEM_A)
    _seed(UID_B, [('fact', 'B 自己的事')])
    mem_acting(LOGIN_A, UID_A)
    items = _list(mem_client)['items']
    victim = items[0]['id']
    r = mem_client.delete('/api/chat/memory/%d' % victim)
    assert r.status_code == 200, r.text
    left = _list(mem_client)['items']
    assert len(left) == 2
    assert victim not in [x['id'] for x in left]

    # 另一账号：查不到 A 这 3 条中的任何一条，只看到自己的
    mem_acting(LOGIN_B, UID_B)
    other = _list(mem_client)['items']
    assert [x['text'] for x in other] == ['B 自己的事']
    assert not ({x['text'] for x in other} & {body for _, body in MEM_A})


def test_cannot_delete_other_users_memory(mem_client, mem_acting):
    _seed(UID_A, MEM_A)
    mem_acting(LOGIN_A, UID_A)
    victim = _list(mem_client)['items'][0]['id']

    mem_acting(LOGIN_B, UID_B)
    r = mem_client.delete('/api/chat/memory/%d' % victim)
    assert r.status_code == 404
    assert r.json()['detail']['code'] == 'MEMORY_NOT_FOUND'

    mem_acting(LOGIN_A, UID_A)
    assert _list(mem_client)['total'] == 3


def test_forget_all_clears_only_mine(mem_client, mem_acting):
    _seed(UID_A, MEM_A)
    _seed(UID_B, [('fact', 'B 自己的事'), ('preference', 'B 喜欢短句')])
    mem_acting(LOGIN_A, UID_A)
    r = mem_client.post('/api/chat/memory/forget-all')
    assert r.status_code == 200 and r.json()['deleted'] == 3
    assert _list(mem_client)['total'] == 0

    mem_acting(LOGIN_B, UID_B)
    assert _list(mem_client)['total'] == 2


def test_requires_auth(app_mem):
    _seed(UID_A, MEM_A)
    assert TestClient(app_mem).get('/api/chat/memory').status_code == 401


def test_store_login_signatures(mem_client, mem_acting):
    from app.chat import memory_store

    _seed_account(UID_A, LOGIN_A)
    _seed(UID_A, MEM_A)
    assert memory_store.resolve_user_id(LOGIN_A) == UID_A
    assert len(memory_store.list_mine(LOGIN_A)) == 3
    one = memory_store.list_mine(LOGIN_A)[0]['id']
    assert memory_store.forget(LOGIN_A, one) is True
    assert memory_store.forget(LOGIN_A, one) is False
    assert memory_store.forget_all(LOGIN_A) == 2
    assert memory_store.list_mine(LOGIN_A) == []


def test_memory_tools_registered():
    from app.agent import tools as agent_tools

    names = [getattr(t, 'name', '') for t in agent_tools.TOOLS]
    assert 'remember' in names and 'recall' in names
    assert 'forget_memory' in names
