# -*- coding: utf-8 -*-
"""QA-FIX-02 回归：KB 建库/改 qa_enabled/删库后默认检索范围缓存必须立即失效。"""
from __future__ import annotations

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

import _mod01 as H
from app.core.database import chat_engine


@pytest.fixture(autouse=True)
def env():
    H.clean()
    H.seed()
    with chat_engine.begin() as conn:
        conn.execute(text("DELETE FROM base.audit_log WHERE resource_name = 'QA-FIX-02缓存库'"))
    yield
    with chat_engine.begin() as conn:
        conn.execute(text("DELETE FROM base.audit_log WHERE resource_name = 'QA-FIX-02缓存库'"))
    H.clean()


def _client():
    from app.api.v1 import kb as kb_api
    from app.core.deps import get_current_actor

    actor = H.Actor('mod01_kbadmin', 8910, is_admin=True, role='admin')
    actor.permissions = {'kb:create', 'kb:update', 'kb:delete', 'search:query'}
    app = FastAPI()
    app.include_router(kb_api.router, prefix='/api/v1')
    app.dependency_overrides[get_current_actor] = lambda: actor
    return TestClient(app)


def _poison_cache():
    from app.secretary import kb_adapter

    kb_adapter._DEFAULT_CACHE['ids'] = [999999]
    kb_adapter._DEFAULT_CACHE['at'] = time.time()


def _cache_cleared():
    from app.secretary import kb_adapter

    return kb_adapter._DEFAULT_CACHE.get('ids') is None


def test_kb_create_update_delete_reset_qa_scope_cache():
    client = _client()
    _poison_cache()
    r = client.post('/api/v1/kb', json={'name': 'QA-FIX-02缓存库'})
    assert r.status_code == 200, r.text
    kb_id = int(r.json()['id'])
    assert _cache_cleared(), '建库后默认检索范围缓存未清（w104 新建临时库搜不到）'

    _poison_cache()
    r = client.patch('/api/v1/kb/%d' % kb_id, json={'qa_enabled': True})
    assert r.status_code == 200, r.text
    assert r.json().get('qa_enabled') is True
    assert _cache_cleared(), 'qa_enabled 变更后默认检索范围缓存未清（w104 标了库仍不检索）'

    _poison_cache()
    r = client.delete('/api/v1/kb/%d' % kb_id)
    assert r.status_code == 200, r.text
    assert _cache_cleared(), '删库后默认检索范围缓存未清（会继续查已删库）'
    with chat_engine.connect() as conn:
        assert conn.execute(text(
            "SELECT count(*) FROM kb.knowledge_base WHERE name = 'QA-FIX-02缓存库'"
        )).scalar_one() == 0
