# -*- coding: utf-8 -*-
"""本机联调转发桥：让 `D:\后台前端` 的秘书接口打到本机 8200（仅开发用，不进部署）。

为什么需要它
------------
后台前端的秘书前缀是 `${VITE_APP_API_URL}/ai/secretary`。开发模式下这个前缀指线上 Java，
线上那套 Python 没有本次代码；本机又没有 Java 网关（:1024 空着）。
所以在本机起一个小桥，放在 Java 的位置（1024）：

- `/ai/secretary/api/**` → 去掉前缀转给本机 `http://127.0.0.1:8200`，并把鉴权换成
  本平台的 JWT（用 SSO 免密换，身份取 `--login`，默认 `sz002` 何凯所长）
- 其余路径（登录、菜单、用户信息）→ 原样转发到线上 Java，保证能正常登录
- 带 CORS 头，允许 `http://localhost:8081` 直连

跑法
----
    set PY=%USERPROFILE%\\.workbuddy\\binaries\\python\\envs\\default\\Scripts\\python.exe
    %PY% tools\\todo_dev_bridge.py --login sz002

然后前端用 **localhost 模式** 起（它会把 `VITE_APP_API_URL` 指到 127.0.0.1:1024）：

    cd D:\\后台前端 && pnpm run localhost

打开 http://localhost:8081/#/login 正常登录；首页右上角「今日待办」里的数据来自本机 8200。
"""
from __future__ import annotations

import argparse
import http.client
import json
import sys
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

JAVA = 'https://xibuyj.com/szhy/szht/api'
LOCAL = 'http://127.0.0.1:8200'
PREFIX = '/ai/secretary'
HOP = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
       'te', 'trailers', 'transfer-encoding', 'upgrade', 'content-length'}

STATE = {'login': 'sz002', 'token': ''}


def _token() -> str:
    """本平台 JWT（按当前演示身份换一次，缓存）。"""
    if STATE['token']:
        return STATE['token']
    body = json.dumps({'username': STATE['login']}).encode('utf-8')
    req = urllib.request.Request(LOCAL + '/api/v1/auth/sso/login', data=body,
                                 headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=30) as r:
        STATE['token'] = json.loads(r.read().decode('utf-8'))['access_token']
    return STATE['token']


def _upstream(url: str):
    u = urllib.parse.urlsplit(url)
    port = u.port or (443 if u.scheme == 'https' else 80)
    conn = (http.client.HTTPSConnection if u.scheme == 'https' else http.client.HTTPConnection)(
        u.hostname, port, timeout=600)
    return conn, (u.path or '/') + (('?' + u.query) if u.query else '')


class Bridge(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):                   # noqa: A003 - 静默，避免刷屏
        pass

    def _cors(self) -> None:
        self.send_header('Access-Control-Allow-Origin', self.headers.get('Origin') or '*')
        self.send_header('Access-Control-Allow-Credentials', 'true')
        self.send_header('Access-Control-Allow-Headers', 'Authorization, Content-Type, X-SSO-Key, X-Internal-Token')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS')

    def do_OPTIONS(self):                                # noqa: N802
        self.send_response(204)
        self._cors()
        self.send_header('Content-Length', '0')
        self.end_headers()

    def _relay(self) -> None:
        path = self.path
        length = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(length) if length else None

        if path.startswith(PREFIX + '/api/'):
            target = LOCAL + path[len(PREFIX):]
            auth = 'Bearer ' + _token()
        else:
            target = JAVA + path
            auth = self.headers.get('Authorization') or ''

        headers = {}
        for key, value in self.headers.items():
            lk = key.lower()
            if lk in HOP or lk in ('host', 'origin', 'referer', 'authorization', 'accept-encoding'):
                continue
            headers[key] = value
        if auth:
            headers['Authorization'] = auth

        conn, up_path = _upstream(target)
        try:
            conn.request(self.command, up_path, body=body, headers=headers)
            resp = conn.getresponse()
        except Exception as exc:                          # noqa: BLE001
            msg = ('上游连不上：%s' % exc).encode('utf-8')
            self.send_response(502)
            self._cors()
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Content-Length', str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)
            return

        self.send_response(resp.status)
        self._cors()
        for key, value in resp.getheaders():
            if key.lower() in HOP:
                continue
            self.send_header(key, value)
        self.send_header('Transfer-Encoding', 'chunked')
        self.end_headers()
        while True:                                       # noqa: PLR1702 - 边收边发，SSE 不能攒
            chunk = resp.read(8192)
            if not chunk:
                break
            self.wfile.write(b'%x\r\n' % len(chunk) + chunk + b'\r\n')
            self.wfile.flush()
        self.wfile.write(b'0\r\n\r\n')
        self.wfile.flush()
        conn.close()

    do_GET = _relay
    do_POST = _relay
    do_PUT = _relay
    do_DELETE = _relay
    do_PATCH = _relay


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=1024)
    ap.add_argument('--login', default='sz002', help='本机演示用身份（待办数据属于他）')
    args = ap.parse_args()
    STATE['login'] = args.login
    srv = ThreadingHTTPServer(('127.0.0.1', args.port), Bridge)
    print('转发桥就绪 http://127.0.0.1:%d' % args.port, flush=True)
    print('  /ai/secretary/api/**  → %s（身份 %s）' % (LOCAL, args.login), flush=True)
    print('  其余                    → %s' % JAVA, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
