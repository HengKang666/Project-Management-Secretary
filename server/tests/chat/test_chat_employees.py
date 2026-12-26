# -*- coding: utf-8 -*-
"""T9 验收：聊天加成员用的员工检索接口（GET /api/chat/employees）。

业务库数据不在这里断言（真库连不上也能跑）；这里锁接口契约：
鉴权、limit 截断、offset 透传、total、返回字段、业务库挂掉转 503。
跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

ROWS = [
    {'login': 'sgscwb001', 'name': '张三', 'dept_id': 101, 'dept_name': '市公司财务部',
     'employee_id': 7},
    {'login': 'GD20260418001', 'name': '李四', 'dept_id': 102, 'dept_name': '两水供电所',
     'employee_id': 9},
]


def test_employees_requires_token(api, client):
    from app.core.deps import get_current_actor

    api.dependency_overrides.pop(get_current_actor, None)
    r = client.get('/api/chat/employees')
    assert r.status_code == 401
    assert r.json()['detail']['code'] == 'NOT_AUTHENTICATED'


def test_employees_default_and_clamped_limit(client, monkeypatch):
    from app.chat import api as chat_api

    seen = []

    def fake(q, limit, offset=0):
        seen.append((q, limit, offset))
        return {'items': ROWS, 'total': 128}

    monkeypatch.setattr(chat_api, '_search_employees', fake)
    r = client.get('/api/chat/employees')
    assert r.status_code == 200
    assert r.json() == {'items': ROWS, 'total': 128}
    assert seen[-1] == ('', 20, 0)

    assert client.get('/api/chat/employees', params={'limit': 100}).status_code == 200
    assert seen[-1][1] == 50
    assert client.get('/api/chat/employees', params={'limit': 0}).status_code == 200
    assert seen[-1][1] == 1


def test_employees_offset_paging(client, monkeypatch):
    from app.chat import api as chat_api

    seen = []
    monkeypatch.setattr(chat_api, '_search_employees',
                        lambda q, limit, offset=0: seen.append((limit, offset)) or
                        {'items': ROWS[:1], 'total': 128})
    r = client.get('/api/chat/employees', params={'limit': 50, 'offset': 50})
    assert r.status_code == 200
    assert seen[-1] == (50, 50)
    assert r.json()['total'] == 128
    assert len(r.json()['items']) == 1
    # 负 offset 归一成 0
    assert client.get('/api/chat/employees', params={'offset': -5}).status_code == 200
    assert seen[-1] == (20, 0)


def test_employees_q_passed_through(client, monkeypatch):
    from app.chat import api as chat_api

    seen = []
    monkeypatch.setattr(chat_api, '_search_employees',
                        lambda q, limit, offset=0: seen.append((q, limit)) or
                        {'items': ROWS, 'total': 2})
    r = client.get('/api/chat/employees', params={'q': '财务'})
    assert r.status_code == 200
    assert seen[-1] == ('财务', 20)
    assert r.json()['total'] == 2
    assert set(r.json()['items'][0]) == {'login', 'name', 'dept_id', 'dept_name',
                                         'employee_id'}


def test_employees_db_down_returns_503(client, monkeypatch):
    from app.chat import api as chat_api

    def boom(q, limit, offset=0):
        raise RuntimeError('Can\'t connect to MySQL server')

    monkeypatch.setattr(chat_api, '_search_employees', boom)
    r = client.get('/api/chat/employees', params={'q': '财务'})
    assert r.status_code == 503
    assert r.json()['detail']['code'] == 'EMPLOYEE_DB_UNAVAILABLE'


def test_employees_bad_limit_type_422(client):
    r = client.get('/api/chat/employees', params={'limit': 'abc'})
    assert r.status_code == 422
