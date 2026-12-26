# -*- coding: utf-8 -*-
"""T3 验收：WebSocket 订阅、补拉、鉴权、心跳。

跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

import time

import jwt
import pytest
from starlette.websockets import WebSocketDisconnect

from app.core import site
from app.core.security import create_access_token


def _token(login: str) -> str:
    return create_access_token(1, extra={'username': login})


def _expired(login: str) -> str:
    payload = {'sub': '1', 'username': login, 'sid': site.site_id(), 'exp': 1, 'typ': 'access'}
    return jwt.encode(payload, site.jwt_key(), algorithm='HS256')


def _group(client, acting):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': '实时群', 'members': ['b', 'c']})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _send(client, acting, cid, who, text):
    acting(who)
    r = client.post('/api/chat/conversations/%d/messages' % cid,
                    json={'kind': 'text', 'body': {'text': text}})
    assert r.status_code == 201, r.text
    return r.json()


def _expect_close(client, url: str, code: int) -> None:
    try:
        with client.websocket_connect(url) as ws:
            ws.receive_json()
    except WebSocketDisconnect as exc:
        assert exc.code == code
    else:
        pytest.fail('连接没有被关闭')


def test_push_new_message(client, acting, chat_db):
    cid = _group(client, acting)
    with client.websocket_connect('/ws/chat?token=' + _token('b')) as wb, \
            client.websocket_connect('/ws/chat?token=' + _token('c')) as wc:
        msg = _send(client, acting, cid, 'a', '大家好')
        for ws in (wb, wc):
            event = ws.receive_json()
            assert event['type'] == 'message'
            assert event['conversation_id'] == cid
            assert event['seq'] == msg['seq'] == 1
            assert event['message']['body']['text'] == '大家好'


def test_reconnect_with_after_seq(client, acting, chat_db):
    cid = _group(client, acting)
    with client.websocket_connect('/ws/chat?token=' + _token('b')):
        pass
    for text in ('一', '二', '三'):
        _send(client, acting, cid, 'a', text)
    with client.websocket_connect('/ws/chat?token=' + _token('b') + '&after_seq=0') as wb:
        got = [wb.receive_json()['seq'] for _ in range(3)]
    assert got == [1, 2, 3]
    with client.websocket_connect('/ws/chat?token=' + _token('b') + '&after_seq=2') as wb:
        assert wb.receive_json()['seq'] == 3


def test_rejects_missing_and_expired_token(client, acting, chat_db):
    _group(client, acting)
    _expect_close(client, '/ws/chat', 4401)
    _expect_close(client, '/ws/chat?token=' + _expired('b'), 4401)


def test_heartbeat_drops_silent_connection(client, acting, chat_db, monkeypatch):
    from app.chat import ws as ws_mod

    monkeypatch.setattr(ws_mod, 'HEARTBEAT_SECONDS', 0.05)
    monkeypatch.setattr(ws_mod, 'PONG_TIMEOUT', 0.05)
    _group(client, acting)
    try:
        with client.websocket_connect('/ws/chat?token=' + _token('b')) as ws:
            deadline = time.time() + 5
            while time.time() < deadline:
                ws.receive_json()
    except WebSocketDisconnect as exc:
        assert exc.code == 4408
    else:
        pytest.fail('静默连接没有被心跳清掉')
    assert ws_mod.count() == 0
