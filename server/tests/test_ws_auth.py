# -*- coding: utf-8 -*-
"""SEC-01：WebSocket 一次性票据（POST /api/chat/ws-ticket）+ 旧 token 过渡 + 访问日志脱敏。

跑法：
  cd server
  $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_data02_test'
  py -X utf8 -m pytest tests/test_ws_auth.py -q
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time

import pytest

TEST_URL = (os.environ.get('TEST_DATABASE_URL') or '').strip()
if not TEST_URL:
    pytest.skip('需要独立测试库：请设置 TEST_DATABASE_URL（库名以 _test 结尾）',
                allow_module_level=True)

from sqlalchemy.engine import make_url  # noqa: E402

_db = str(make_url(TEST_URL).database or '')
if not _db.endswith('_test'):
    raise RuntimeError('拒绝跑测试：TEST_DATABASE_URL 的库名必须是 *_test，当前 %r' % _db)
os.environ['DATABASE_URL'] = TEST_URL
os.environ['CHAT_DATABASE_URL'] = TEST_URL

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from app.chat import ws as chat_ws  # noqa: E402
from app.core.deps import get_current_actor  # noqa: E402
from app.core.security import create_access_token  # noqa: E402


class FakeActor:
    def __init__(self, login: str = 'b'):
        self.username = login
        self.name = login
        self.is_admin = False


@pytest.fixture(autouse=True)
def _clear_tickets():
    chat_ws._TICKETS.clear()
    chat_ws._USED.clear()
    yield
    chat_ws._TICKETS.clear()
    chat_ws._USED.clear()


@pytest.fixture
def env(monkeypatch):
    app = FastAPI()
    app.include_router(chat_ws.router)
    holder = {'actor': FakeActor('b')}
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    monkeypatch.setattr(chat_ws, '_backlog', lambda login, after_seq: [])
    return app, holder


def _expect_ws_close(client, url: str, code: int = 4401, reason_contains: str | None = None):
    try:
        with client.websocket_connect(url) as ws:
            ws.receive_json()
    except WebSocketDisconnect as exc:
        assert exc.code == code
        if reason_contains is not None:
            assert reason_contains in (exc.reason or '')
    else:
        pytest.fail('连接没有被关闭')


def test_ticket_endpoint_requires_existing_jwt_auth():
    app = FastAPI()
    app.include_router(chat_ws.router)
    client = TestClient(app)
    r = client.post('/api/chat/ws-ticket')
    assert r.status_code == 401
    r = client.post('/api/chat/ws-ticket', headers={'Authorization': 'Bearer not-a-jwt'})
    assert r.status_code == 401


def test_ticket_issue_once_and_bound_to_user(env):
    app, holder = env
    client = TestClient(app)

    r = client.post('/api/chat/ws-ticket')
    assert r.status_code == 200, r.text
    body = r.json()
    ticket = body['ticket']
    assert isinstance(ticket, str) and len(ticket) >= 32
    assert body['expires_in'] == 60
    # 只存哈希，不存明文
    assert ticket not in chat_ws._TICKETS
    assert chat_ws._ticket_digest(ticket) in chat_ws._TICKETS
    assert chat_ws.consume_ticket(ticket) == ('ok', 'b')
    assert chat_ws.consume_ticket(ticket) == ('reused', None)
    assert chat_ws.consume_ticket('not-a-ticket') == ('invalid', None)

    holder['actor'] = FakeActor('c')
    r = client.post('/api/chat/ws-ticket')
    assert r.status_code == 200, r.text
    assert chat_ws.consume_ticket(r.json()['ticket']) == ('ok', 'c')


def test_ticket_expiry():
    ticket, _ = chat_ws.issue_ticket('b', ttl_seconds=0.05)
    time.sleep(0.08)
    assert chat_ws.consume_ticket(ticket) == ('expired', None)


def test_ws_ticket_connect_once_and_rejections(env):
    app, _ = env
    client = TestClient(app)
    ticket = client.post('/api/chat/ws-ticket').json()['ticket']

    with client.websocket_connect('/ws/chat?ticket=' + ticket):
        pass
    # 一次性：同一票据第二次连接被拒
    _expect_ws_close(client, '/ws/chat?ticket=' + ticket, 4401, 'ticket already used')
    _expect_ws_close(client, '/ws/chat?ticket=invalid-ticket', 4401, 'invalid ticket')

    expired, _ = chat_ws.issue_ticket('b', ttl_seconds=0.05)
    time.sleep(0.08)
    _expect_ws_close(client, '/ws/chat?ticket=' + expired, 4401, 'ticket expired')

    _expect_ws_close(client, '/ws/chat', 4401, 'missing credentials')
    _expect_ws_close(client, '/ws/chat?token=not-a-jwt', 4401, 'invalid or expired token')


def test_legacy_token_still_works_and_can_be_disabled(env, monkeypatch):
    app, _ = env
    client = TestClient(app)
    token = create_access_token(1, extra={'username': 'b'})

    with client.websocket_connect('/ws/chat?token=' + token):
        pass

    monkeypatch.setenv('WS_ALLOW_LEGACY_TOKEN', '0')
    _expect_ws_close(client, '/ws/chat?token=' + token, 4401, 'legacy token disabled')


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def _start_uvicorn(app, log_path):
    import uvicorn
    from uvicorn.logging import AccessFormatter

    access_logger = logging.getLogger('uvicorn.access')
    error_logger = logging.getLogger('uvicorn.error')
    saved = {
        'access': (list(access_logger.handlers), access_logger.level, access_logger.propagate),
        'error': (list(error_logger.handlers), error_logger.level, error_logger.propagate),
    }
    fh_access = logging.FileHandler(log_path, encoding='utf-8')
    fh_access.setFormatter(AccessFormatter(
        '%(levelname)s: %(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False))
    fh_error = logging.FileHandler(log_path, encoding='utf-8')
    fh_error.setFormatter(logging.Formatter('%(levelname)s: %(message)s'))
    access_logger.handlers = [fh_access]
    access_logger.setLevel(logging.INFO)
    access_logger.propagate = False
    error_logger.handlers = [fh_error]
    error_logger.setLevel(logging.INFO)
    error_logger.propagate = False

    port = _free_port()
    config = uvicorn.Config(app, host='127.0.0.1', port=port, log_config=None, lifespan='off')
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        thread.join(10)
        raise AssertionError('临时 uvicorn 未启动')
    return server, thread, port, (saved, fh_access, fh_error)


def _stop_uvicorn(server, thread, restore):
    saved, fh_access, fh_error = restore
    server.should_exit = True
    thread.join(15)
    for name, logger_name in (('access', 'uvicorn.access'), ('error', 'uvicorn.error')):
        handlers, level, propagate = saved[name]
        target = logging.getLogger(logger_name)
        target.handlers = handlers
        target.setLevel(level)
        target.propagate = propagate
    fh_access.close()
    fh_error.close()


def test_uvicorn_access_log_redacts_token_and_ticket(tmp_path, env):
    import httpx

    app, _ = env
    log_path = tmp_path / 'uvicorn-sec01.log'
    server, thread, port, restore = _start_uvicorn(app, log_path)
    jwt_token = create_access_token(1, extra={'username': 'b'})
    secret_ticket = 'SEC01_TICKET_SHOULD_NOT_LEAK_123456'
    try:
        from websockets.sync.client import connect as ws_connect

        for url in ('ws://127.0.0.1:%d/ws/chat?ticket=%s' % (port, secret_ticket),
                    'ws://127.0.0.1:%d/ws/chat?token=%s' % (port, jwt_token)):
            try:
                with ws_connect(url, open_timeout=5) as sock:
                    time.sleep(0.05)
                    try:
                        sock.recv(timeout=0.1)
                    except Exception:  # noqa: BLE001 - 只为触发/结束连接
                        pass
            except Exception:  # noqa: BLE001 - 连接被拒/被关都算已产生握手日志
                pass
        with httpx.Client(timeout=10, trust_env=False) as client:
            # 用 GET（405）触发一条带 token query 的 HTTP 访问日志，验证 uvicorn.access 过滤
            r = client.get('http://127.0.0.1:%d/api/chat/ws-ticket?token=%s' % (port, jwt_token))
            assert r.status_code == 405
        time.sleep(0.4)
    finally:
        _stop_uvicorn(server, thread, restore)

    log = log_path.read_text(encoding='utf-8')
    assert jwt_token not in log, 'JWT 出现在访问日志'
    assert secret_ticket not in log, 'ticket 出现在访问日志'
    assert 'token=***' in log
    assert 'ticket=***' in log
