# -*- coding: utf-8 -*-
"""MCP-02 本地命令行（运维/联调用，不经过 HTTP 登录）：ensure / list / refresh / invoke。

用法（在 `server/` 下，数据库连接沿用环境变量）：
  py -X utf8 -m app.mcp_host.cli ensure
  py -X utf8 -m app.mcp_host.cli list
  py -X utf8 -m app.mcp_host.cli refresh suizhou --login admin
  py -X utf8 -m app.mcp_host.cli invoke suizhou workorder_get --login admin --args '{"id":833}'
  py -X utf8 -m app.mcp_host.cli resource suizhou suizhou://package --login admin

只从 `ad_chat.suizhou_token` 取该登录人的随州 token；不打印 token。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from types import SimpleNamespace

from app.mcp_host import service, store
from app.mcp_host.client import McpHostError


def _actor(login: str):
    login = (login or '').strip()
    if not login:
        raise SystemExit('需要 --login <登录名>（取该用户已保存的随州登录态）')
    return SimpleNamespace(username=login, user_id=0, display_name=login, type='user',
                           role_codes=['admin'], permissions=set(), is_admin=True)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='app.mcp_host.cli')
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('ensure')
    sub.add_parser('list')
    r = sub.add_parser('refresh')
    r.add_argument('code')
    r.add_argument('--login', default='admin')
    g = sub.add_parser('resource')
    g.add_argument('code')
    g.add_argument('uri')
    g.add_argument('--login', default='admin')
    i = sub.add_parser('invoke')
    i.add_argument('code')
    i.add_argument('tool')
    i.add_argument('--login', default='admin')
    i.add_argument('--args', default='{}')
    i.add_argument('--confirm-id', default='')
    i.add_argument('--confirm', action='store_true')
    a = p.parse_args(argv)

    if a.cmd == 'ensure':
        store.ensure()
        print(json.dumps({'ok': True, 'services': [
            {k: s.get(k) for k in ('id', 'code', 'name', 'endpoint', 'enabled')}
            for s in store.list_services()]}, ensure_ascii=False))
        return 0
    if a.cmd == 'list':
        print(json.dumps({'items': service.list_services()}, ensure_ascii=False, indent=1))
        return 0
    if a.cmd == 'refresh':
        try:
            out = asyncio.run(service.refresh_discovery(_actor(a.login), a.code))
        except McpHostError as exc:
            print(json.dumps({'error': {'status': exc.status, 'code': exc.code,
                                        'message': exc.message}}, ensure_ascii=False))
            return 1
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    if a.cmd == 'resource':
        try:
            out = asyncio.run(service.read_resource(_actor(a.login), a.code, a.uri))
        except McpHostError as exc:
            print(json.dumps({'error': {'status': exc.status, 'code': exc.code,
                                        'message': exc.message}}, ensure_ascii=False))
            return 1
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    if a.cmd == 'invoke':
        try:
            args = json.loads(a.args or '{}')
        except ValueError as exc:
            raise SystemExit('--args 不是合法 JSON：%s' % exc)
        try:
            out = asyncio.run(service.invoke(
                _actor(a.login), a.code, a.tool, args,
                confirm_id=a.confirm_id, confirm=bool(a.confirm)))
        except McpHostError as exc:
            print(json.dumps({'error': {'status': exc.status, 'code': exc.code,
                                        'message': exc.message}}, ensure_ascii=False))
            return 1
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    return 1


if __name__ == '__main__':
    sys.exit(main())
