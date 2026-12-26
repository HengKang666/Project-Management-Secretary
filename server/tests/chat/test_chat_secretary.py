# -*- coding: utf-8 -*-
"""T1 验收：我的秘书（置顶私聊、幂等、不可删、摘要、同事列表排除）。

跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

from sqlalchemy import text

from app.chat.secretary import SECRETARY_LOGIN


def test_secretary_conversation_is_idempotent(client, acting, chat_db):
    from app.core.database import SessionLocalChat

    acting('a', 'A')
    first = client.get('/api/chat/secretary')
    second = client.get('/api/chat/secretary')
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json()['id'] == second.json()['id']
    assert first.json()['kind'] == 'dm'
    assert first.json()['name'] == '秘书'
    assert first.json()['pinned'] is True

    with SessionLocalChat() as db:
        n = db.execute(text(
            "select count(distinct c.id) from ad_chat.chat_conversation c "
            "join ad_chat.chat_member m on m.conversation_id = c.id "
            "where c.kind = 'dm' and m.login = :sec"),
            {'sec': SECRETARY_LOGIN}).scalar_one()
    assert n == 1


def test_secretary_pinned_first_and_cannot_delete(client, acting, chat_db, monkeypatch):
    from app.chat import api as chat_api

    monkeypatch.setattr(chat_api, '_active_employee',
                        lambda login: {'login': login, 'name': '乙'})
    acting('a', 'A')
    sec = client.get('/api/chat/secretary').json()
    direct = client.post('/api/chat/conversations/direct', json={'login': 'b'}).json()
    assert direct.get('kind') == 'direct', direct

    items = client.get('/api/chat/conversations').json()['items']
    assert items[0]['id'] == sec['id']
    assert items[0]['pinned'] is True
    assert items[1]['id'] == direct['id']
    assert items[1]['pinned'] is False

    r = client.delete('/api/chat/conversations/%d' % sec['id'])
    assert r.status_code == 400
    assert r.json()['detail']['code'] == 'CANNOT_DELETE_SECRETARY'

    # 现有的「退群」删除路径同样拦住
    r2 = client.delete('/api/chat/conversations/%d/members/a' % sec['id'])
    assert r2.status_code == 400
    assert r2.json()['detail']['code'] == 'CANNOT_DELETE_SECRETARY'

    # 普通私聊可以删
    ok = client.delete('/api/chat/conversations/%d' % direct['id'])
    assert ok.status_code == 200 and ok.json()['ok'] is True


def test_secretary_per_user_and_not_in_employees(client, acting, chat_db, monkeypatch):
    from app.chat import api as chat_api

    acting('a', 'A')
    mine = client.get('/api/chat/secretary').json()['id']
    acting('b', 'B')
    other = client.get('/api/chat/secretary').json()['id']
    assert mine != other
    items = client.get('/api/chat/conversations').json()['items']
    assert items[0]['id'] == other and items[0]['pinned'] is True

    def fake_search(q, limit, offset=0):
        return {'items': [
            {'login': SECRETARY_LOGIN, 'name': '秘书', 'dept_id': 0,
             'dept_name': '', 'employee_id': 0},
            {'login': 'GD20260418001', 'name': '张三', 'dept_id': 1,
             'dept_name': '两水供电所', 'employee_id': 9}], 'total': 2}

    monkeypatch.setattr(chat_api, '_search_employees', fake_search)
    r = client.get('/api/chat/employees')
    assert r.status_code == 200
    assert [x['login'] for x in r.json()['items']] == ['GD20260418001']
    assert r.json()['total'] == 1


def test_secretary_binds_agent_session_uuid(chat_db):
    from sqlalchemy import text

    from app.chat import secretary
    from app.core.database import SessionLocalChat

    class Actor:
        username = 'zz'
        display_name = 'ZZ'
        user_id = 7

    with SessionLocalChat() as db:
        conv, _me = secretary.ensure(db, Actor())
    assert conv.agent_session_id is not None
    sid = str(conv.agent_session_id)

    with SessionLocalChat() as db:
        row = db.execute(text(
            'select user_id, title from qa.agent_session where id = CAST(:i AS uuid)'),
            {'i': sid}).one()
        aliases = db.execute(text(
            "select count(*) from qa.agent_alias where old_id like 'chat_secretary:%'")
        ).scalar_one()
        bound = db.execute(text(
            'select agent_session_id from ad_chat.chat_conversation where id = :i'),
            {'i': conv.id}).scalar_one()
    assert int(row[0]) == 7
    assert row[1] == '我的秘书'
    assert str(bound) == sid
    assert aliases == 0, '不应再写 qa.agent_alias 映射'


def test_secretary_brief_matches_my_todo(client, acting, chat_db):
    from app.chat import task_store

    acting('a', 'A')
    me = {'login': 'a', 'name': 'A'}
    task_store.create_task(me, title='逾期两天', owner_login='a', due_days=-2)
    task_store.create_task(me, title='逾期一天', owner_login='a', due_days=-1)
    task_store.create_task(me, title='明天到期', owner_login='a', due_days=1)

    brief = client.get('/api/chat/secretary/brief')
    assert brief.status_code == 200, brief.text
    body = brief.json()
    assert body == {'today': 3, 'overdue': 2, 'next_due_title': '明天到期'}

    my = client.get('/api/chat/todo/my').json()['items']
    assert len(my) == body['today']
    assert sum(1 for x in my if x.get('overdue')) == body['overdue']
