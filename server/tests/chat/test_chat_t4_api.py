# -*- coding: utf-8 -*-
"""T4 复核补（W73 删除老结构后）：老 `/api/todo/*` 已不存在（404）。

老待办包与 public 下五张 todo 表已删除；这里只锁「接口已下线」。
跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

ME = {'login': 'a', 'is_admin': False}


def test_today_returns_404(client, acting):
    acting('a')
    r = client.get('/api/todo/today')
    assert r.status_code == 404


def test_all_legacy_routes_are_gone(client, acting):
    acting('a')
    routes = [
        ('GET', '/api/todo/today'),
        ('GET', '/api/todo/inbox/1'),
        ('GET', '/api/todo/tasks/1'),
        ('POST', '/api/todo/tasks'),
        ('POST', '/api/todo/tasks/1/receipt'),
        ('POST', '/api/todo/inbox/1/resolve'),
        ('GET', '/api/todo/people'),
        ('GET', '/api/todo/notices'),
        ('POST', '/api/todo/notices/1/read'),
    ]
    for method, path in routes:
        r = client.request(method, path, json={} if method == 'POST' else None)
        assert r.status_code == 404, (method, path, r.status_code)


def test_chat_todo_still_works(client, acting, chat_db):
    acting('a')
    r = client.get('/api/chat/todo/my')
    assert r.status_code == 200
    assert 'items' in r.json()
