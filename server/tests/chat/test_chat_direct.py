# -*- coding: utf-8 -*-
"""T9 验收：私聊会话（POST /api/chat/conversations/direct）。

锁三件事：幂等（同一对人永远同一个 id）、边界（自己/查不到的人 400）、
视角（会话 name 显示对端姓名，不是固定值）。
跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

import pytest

NAMES = {'a': '甲', 'b': '乙', 'c': '丙'}


@pytest.fixture()
def people(monkeypatch):
    from app.chat import api as chat_api

    def fake(login):
        return {'login': login, 'name': NAMES[login]} if login in NAMES else None

    monkeypatch.setattr(chat_api, '_active_employee', fake)


def _direct(client, login):
    return client.post('/api/chat/conversations/direct', json={'login': login})


def _direct_count():
    from sqlalchemy import select

    from app.chat.models import Conversation
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return len(db.execute(select(Conversation)
                              .where(Conversation.kind == 'direct')).scalars().all())


def test_direct_create_and_idempotent(client, acting, chat_db, people):
    acting('a', '甲')
    first = _direct(client, 'b')
    assert first.status_code == 200, first.text
    body = first.json()
    assert body['kind'] == 'direct'
    assert body['name'] == '乙'
    assert body['creator_login'] == 'a'
    assert body['members'] == 2
    assert body['last_seq'] == 0
    assert body['id'] > 0

    second = _direct(client, 'b')
    assert second.status_code == 200
    assert second.json()['id'] == body['id']
    assert _direct_count() == 1

    # 对方反过来点，也复用同一会话
    acting('b', '乙')
    third = _direct(client, 'a')
    assert third.status_code == 200
    assert third.json()['id'] == body['id']
    assert third.json()['name'] == '甲'


def test_direct_self_rejected(client, acting, chat_db, people):
    acting('a', '甲')
    r = _direct(client, 'a')
    assert r.status_code == 400
    assert r.json()['detail']['code'] == 'BAD_TARGET'
    assert '自己' in r.json()['detail']['message']


def test_direct_unknown_login_rejected(client, acting, chat_db, people):
    acting('a', '甲')
    r = _direct(client, 'nobody')
    assert r.status_code == 400
    assert r.json()['detail']['code'] == 'BAD_MEMBER'
    assert '找不到员工 nobody' in r.json()['detail']['message']


def test_direct_name_is_peer_for_each_viewer(client, acting, chat_db, people):
    acting('a', '甲')
    cid = _direct(client, 'b').json()['id']

    acting('b', '乙')
    mine = client.get('/api/chat/conversations').json()['items']
    assert [x for x in mine if x['id'] == cid][0]['name'] == '甲'
    assert client.get('/api/chat/conversations/%d' % cid).json()['name'] == '甲'
    assert client.get('/api/chat/conversations').json()['items'][0]['kind'] == 'direct'

    acting('a', '甲')
    mine = client.get('/api/chat/conversations').json()['items']
    assert [x for x in mine if x['id'] == cid][0]['name'] == '乙'


def test_direct_pairs_do_not_cross(client, acting, chat_db, people):
    acting('a', '甲')
    ab = _direct(client, 'b').json()['id']
    ac = _direct(client, 'c').json()['id']
    assert ab != ac
    assert _direct_count() == 2

    acting('b', '乙')
    ids = [x['id'] for x in client.get('/api/chat/conversations').json()['items']]
    assert ids == [ab]
