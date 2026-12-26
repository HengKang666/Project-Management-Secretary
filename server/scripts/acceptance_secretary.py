# -*- coding: utf-8 -*-
"""T11 接口级验收：需求 §六 8 条，逐条打 HTTP + 查库，输出 PASS/FAIL 与证据。

设计：
- 只打 HTTP（默认目标 http://127.0.0.1:8202）+ 直接查库看落库结果，不用浏览器、不调内部函数。
- 每种检查独立 try/except：一条失败不影响后面的。
- 自己造数据：从业务库挑 3 名真实在职员工（且还没有 app_user 投影），给它们建临时
  app_user 投影并签发 JWT；所有会话/任务/记忆标题带 `T11-<runid>` 前缀，跑完按标记清理。
- 结果写到 `--out`（默认 workspace/reports/T11-api.md）。

用法（在 server 目录下跑）：
    py -X utf8 scripts/acceptance_secretary.py
    py -X utf8 scripts/acceptance_secretary.py --base http://127.0.0.1:8202 --keep
    py -X utf8 scripts/acceptance_secretary.py --skip-agent   # 跳过第 5、8 条（跑模型）
    py -X utf8 scripts/acceptance_secretary.py --wait-jobs 700 # 第 3/4 条等定时任务

环境：脚本会 site.boot() 读现场配置（SITE_CONFIG_FILE 或默认引导文件），据此连同一个库、
用同一个 JWT 密钥；不配现场时退化为 DATABASE_URL + 直接报错。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
DEFAULT_OUT = r'C:\Users\Fred\.dsh\bot\workspace\reports\T11-api.md'


# ── 基础工具 ─────────────────────────────────────────────────────

def now_cst() -> datetime:
    return datetime.now(CST)


def iso(dt: datetime) -> str:
    return dt.astimezone(CST).isoformat(timespec='seconds')


class Http:
    def __init__(self, base: str, internal_token: str = ''):
        self.base = base.rstrip('/')
        self.internal_token = internal_token

    def call(self, method: str, path: str, body=None, token: str = '',
             internal: bool = False, timeout: float = 60.0):
        url = self.base + path
        data = None
        headers = {'Accept': 'application/json'}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        if token:
            headers['Authorization'] = 'Bearer ' + token
        if internal and self.internal_token:
            headers['X-Internal-Token'] = self.internal_token
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode('utf-8', 'ignore')
                return {'status': r.status, 'body': _json(raw), 'ms': int((time.time() - t0) * 1000)}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode('utf-8', 'ignore')
            return {'status': exc.code, 'body': _json(raw), 'ms': int((time.time() - t0) * 1000)}
        except Exception as exc:                      # noqa: BLE001 - 网络错也当检查失败证据
            return {'status': 0, 'body': {'error': '%s: %s' % (type(exc).__name__, str(exc)[:200])},
                    'ms': int((time.time() - t0) * 1000)}

    def get(self, path, token='', **kw):
        return self.call('GET', path, token=token, **kw)

    def post(self, path, body=None, token='', **kw):
        return self.call('POST', path, body=body, token=token, **kw)

    def delete(self, path, token='', **kw):
        return self.call('DELETE', path, token=token, **kw)


def _json(raw: str):
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        return {'raw': raw[:800]}


def urlq(**kw) -> str:
    return '?' + urllib.parse.urlencode({k: v for k, v in kw.items() if v is not None})


class DB:
    """只读/清理用：直接连现场库。"""

    def __init__(self, dsn: str):
        import psycopg
        from psycopg.rows import dict_row

        self.conn = psycopg.connect(dsn, autocommit=True, row_factory=dict_row)

    def q(self, sql: str, params=None) -> list[dict]:
        if params is None:
            return self.conn.execute(sql).fetchall()
        return self.conn.execute(sql, params).fetchall()

    def one(self, sql: str, params=None):
        rows = self.q(sql, params)
        return rows[0] if rows else None

    def x(self, sql: str, params=None) -> int:
        if params is None:
            return self.conn.execute(sql).rowcount
        return self.conn.execute(sql, params).rowcount

    def close(self):
        try:
            self.conn.close()
        except Exception:                             # noqa: BLE001
            pass


class Actor:
    def __init__(self, login: str, name: str, user_id: int, token: str):
        self.login = login
        self.name = name
        self.user_id = user_id
        self.token = token


class Ctx:
    def __init__(self, http: Http, db: DB, actors: list[Actor], run_tag: str, args):
        self.http = http
        self.db = db
        self.actors = actors          # [发起人, 负责人B, 负责人C]
        self.a, self.b, self.c = actors[0], actors[1], actors[2]
        self.run_tag = run_tag
        self.args = args
        self.conv_ids: list[int] = []
        self.task_ids: list[int] = []
        self.agent_user_ids: list[int] = []

    def title(self, text: str) -> str:
        return '%s-%s' % (self.run_tag, text)


# ── 结果记录 ────────────────────────────────────────────────────

NOTES: list[str] = []          # 「不算本条判据、但要告诉人」的发现


class Result:
    def __init__(self, key: str, name: str):
        self.key = key
        self.name = name
        self.status = 'FAIL'
        self.reason = ''
        self.evidence: list[str] = []

    def ev(self, line: str):
        self.evidence.append(line)

    def done(self, ok: bool, reason: str = ''):
        self.status = 'PASS' if ok else 'FAIL'
        self.reason = reason
        return self


# ── 造数 / 清理 ─────────────────────────────────────────────────

def find_probe_uid(db: DB) -> int:
    row = db.one("select id from public.app_user where status='active' order by id limit 1")
    return int(row['id']) if row else 0


def pick_employees(http: Http, token: str, db: DB, n: int = 3) -> list[dict]:
    got = http.get('/api/chat/employees' + urlq(limit=40), token=token)
    items = (got['body'] or {}).get('items') or []
    taken = {str(r['username']) for r in db.q('select username from public.app_user')}
    out = []
    for it in items:
        login = str(it.get('login') or '').strip()
        if not login or login in taken or not it.get('employee_id'):
            continue
        out.append({'login': login, 'name': it.get('name') or login,
                    'employee_id': int(it['employee_id'])})
        if len(out) >= n:
            break
    return out


def create_app_users(db: DB, emps: list[dict]) -> list[Actor]:
    actors: list[Actor] = []
    for e in emps:
        row = db.one(
            "insert into public.app_user (username, external_id, display_name, status, "
            "role, password_hash) values (%s, %s, %s, 'active', 'user', '') returning id",
            (e['login'], str(e['employee_id']), e['name']))
        if row is None:
            raise RuntimeError('建 app_user 投影失败：%s' % e['login'])
        actors.append(Actor(e['login'], e['name'], int(row['id']), ''))
    return actors


def mint_tokens(actors: list[Actor]) -> None:
    from app.core.security import create_access_token

    for a in actors:
        a.token = create_access_token(a.user_id)


def cleanup(ctx: Ctx) -> dict:
    """按造数据的标记清干净；返回各表删除行数。"""
    db = ctx.db
    logins = [a.login for a in ctx.actors]
    uids = [a.user_id for a in ctx.actors]
    stats: dict[str, int] = {}
    # 任务（事件/回执/通知靠外键级联）
    stats['chat_task'] = db.x(
        'delete from ad_chat.chat_task where owner_login = any(%s::text[]) '
        'or creator_login = any(%s::text[])', (logins, logins))
    stats['chat_task_alert'] = db.x(
        "delete from ad_chat.chat_task where dedupe_key like 'alert:T11-%'")
    # 会话（消息/成员/草稿靠外键级联）
    stats['chat_conversation'] = db.x(
        'delete from ad_chat.chat_conversation where creator_login = any(%s::text[])',
        (logins,))
    # 智能体会话与记忆
    stats['agent_item'] = db.x(
        'delete from qa.agent_item where session_id in '
        '(select id from qa.agent_session where user_id = any(%s::bigint[]))', (uids,))
    stats['agent_session'] = db.x(
        'delete from qa.agent_session where user_id = any(%s::bigint[])', (uids,))
    stats['agent_memory'] = db.x(
        'delete from qa.agent_memory where user_id = any(%s::bigint[])', (uids,))
    # 临时 app_user 投影
    stats['app_user'] = db.x(
        'delete from public.app_user where id = any(%s::bigint[])', (uids,))
    return stats


# ── 检查项 ──────────────────────────────────────────────────────

def check_1(ctx: Ctx) -> Result:
    r = Result('1', '入口：我的秘书置顶、不可删、不进同事列表')
    h = ctx.http
    first = h.get('/api/chat/secretary', token=ctx.a.token)
    second = h.get('/api/chat/secretary', token=ctx.a.token)
    other = h.get('/api/chat/secretary', token=ctx.b.token)
    sid = (first['body'] or {}).get('id')
    r.ev('GET /api/chat/secretary ×2 → %s, id=%s / %s' % (
        first['status'], sid, (second['body'] or {}).get('id')))
    r.ev('另一个账号 GET → id=%s（应不同）' % (other['body'] or {}).get('id'))
    if sid:
        ctx.conv_ids.append(int(sid))

    convs = h.get('/api/chat/conversations', token=ctx.a.token)
    items = (convs['body'] or {}).get('items') or []
    top = items[0] if items else {}
    r.ev('GET /api/chat/conversations → %d 条，第一条 id=%s pinned=%s' % (
        len(items), top.get('id'), top.get('pinned')))

    dele = h.delete('/api/chat/conversations/%s' % sid, token=ctx.a.token)
    code = ((dele['body'] or {}).get('detail') or {}).get('code')
    r.ev('DELETE 秘书会话 → %s code=%s' % (dele['status'], code))

    emps = h.get('/api/chat/employees' + urlq(limit=100), token=ctx.a.token)
    logins = [x.get('login') for x in ((emps['body'] or {}).get('items') or [])]
    r.ev('GET /api/chat/employees → %d 人，含 secretary=%s' % (
        len(logins), 'secretary' in logins))

    ok = (first['status'] == 200 and second['status'] == 200
          and sid and (second['body'] or {}).get('id') == sid
          and (other['body'] or {}).get('id') != sid
          and len(items) > 0 and top.get('id') == sid and top.get('pinned') is True
          and dele['status'] == 400 and code == 'CANNOT_DELETE_SECRETARY'
          and 'secretary' not in logins)
    return r.done(ok, '' if ok else '入口链路检查未全过，看证据')


def _make_group(ctx: Ctx, name: str, members: list[Actor]) -> int:
    got = ctx.http.post('/api/chat/conversations',
                        {'name': ctx.title(name), 'members': [m.login for m in members]},
                        token=ctx.a.token)
    if got['status'] != 201:
        raise RuntimeError('建群失败 %s: %s' % (got['status'], got['body']))
    cid = int((got['body'] or {})['id'])
    ctx.conv_ids.append(cid)
    return cid


def _send(ctx: Ctx, conv_id: int, actor: Actor, text: str):
    return ctx.http.post('/api/chat/conversations/%d/messages' % conv_id,
                         {'kind': 'text', 'body': {'text': text}}, token=actor.token)


def _drafts(ctx: Ctx, conv_id: int) -> list[dict]:
    got = ctx.http.get('/api/chat/tasks/drafts' + urlq(
        conversation_id=conv_id, status='pending'), token=ctx.a.token)
    return (got['body'] or {}).get('items') or []


def _todo(ctx: Ctx, actor: Actor) -> list[dict]:
    got = ctx.http.get('/api/chat/todo/my', token=actor.token)
    return (got['body'] or {}).get('items') or []


def _dm_messages(ctx: Ctx, actor: Actor) -> tuple[int, list[dict]]:
    sec = ctx.http.get('/api/chat/secretary', token=actor.token)
    cid = int((sec['body'] or {}).get('id') or 0)
    if cid:
        ctx.conv_ids.append(cid)
    if not cid:
        return 0, []
    got = ctx.http.get('/api/chat/conversations/%d/messages' % cid + urlq(limit=100),
                       token=actor.token)
    return cid, (got['body'] or {}).get('items') or []


def _msg_text(m: dict) -> str:
    body = m.get('body')
    if isinstance(body, dict):
        return str(body.get('text') or '')
    return str(body or '')


def check_2(ctx: Ctx) -> Result:
    r = Result('2', '群内识别 + 确认后私聊通知')
    gid = _make_group(ctx, '群内识别群', [ctx.b])
    text = '@%s 明天中午前把 %s 预算材料发我' % (ctx.b.login, ctx.run_tag)
    sent = _send(ctx, gid, ctx.a, text)
    r.ev('POST 群消息 → %s：%s' % (sent['status'], text))
    drafts = _drafts(ctx, gid)
    r.ev('GET /tasks/drafts → %d 条%s' % (
        len(drafts), ('，payload.title=%s' % (drafts[0].get('payload') or {}).get('title'))
        if drafts else ''))
    if not drafts:
        return r.done(False, '群里发任务话没有出确认条（依赖 T2 规则/模型）')

    did = int(drafts[0]['id'])
    # 按需求「负责人确认」先试；实现若只允许发起人，记录实际返回再退回发起人
    by_owner = ctx.http.post('/api/chat/tasks/%d/confirm' % did, {}, token=ctx.b.token)
    owner_code = ((by_owner['body'] or {}).get('detail') or {}).get('code')
    r.ev('POST confirm as 负责人 → %s code=%s' % (by_owner['status'], owner_code))
    conf = by_owner if by_owner['status'] == 200 else \
        ctx.http.post('/api/chat/tasks/%d/confirm' % did, {}, token=ctx.a.token)
    task = (conf['body'] or {}).get('task') or {}
    if task.get('id'):
        ctx.task_ids.append(int(task['id']))
    r.ev('POST confirm as 发起人 → %s task=%s title=%s due=%s' % (
        conf['status'], task.get('id'), task.get('title'), task.get('due')))
    if conf['status'] != 200 or not task.get('id'):
        return r.done(False, '确认草稿失败')

    todo = _todo(ctx, ctx.b)
    mine = [t for t in todo if int(t.get('id') or 0) == int(task['id'])]
    r.ev('GET /api/chat/todo/my（负责人）→ %d 条，含本任务=%s' % (len(todo), bool(mine)))

    dm_id, msgs = _dm_messages(ctx, ctx.b)
    title = task.get('title') or ''
    hits = [m for m in msgs
            if 'secretary' in str(m.get('sender_login') or '')
            or str(m.get('sender_kind') or '') in ('bot', 'system')]
    hits = [m for m in hits if title and title in _msg_text(m)]
    today = now_cst().date()
    hits_today = []
    for m in hits:
        try:
            ts = datetime.fromisoformat(str(m.get('created_at')).replace('Z', '+00:00'))
            if ts.astimezone(CST).date() == today:
                hits_today.append(m)
        except ValueError:
            hits_today.append(m)
    r.ev('负责人秘书私聊 id=%s：含任务名的秘书消息 %d 条（今日 %d 条）' % (
        dm_id, len(hits), len(hits_today)))
    due_in_msg = any(('12月' in _msg_text(m) or ':' in _msg_text(m)) for m in hits_today)
    r.ev('私聊消息含截止时间=%s' % due_in_msg)

    # 对照探针：把 @ 放在句子中间再走一遍，用来区分「@开头解析缺陷」与「私聊通知缺失」
    d0 = drafts[0].get('payload') or {}
    d0_title = str(d0.get('title') or '')
    d0_due = d0.get('due')
    garble = bool(' '.join(d0_title.split()) != d0_title) or (not d0_due) \
        or d0_title.strip().startswith('@')
    probe = {'done': False}
    if garble:
        gid2 = _make_group(ctx, '群内识别对照群', [ctx.b])
        _send(ctx, gid2, ctx.a,
              '麻烦 @%s 明天中午前把 %s 对照材料发我' % (ctx.b.login, ctx.run_tag))
        d2 = _drafts(ctx, gid2)
        r.ev('对照（@放句中）→ 草稿 %d 条%s' % (
            len(d2), ('，title=%s due=%s' % ((d2[0].get('payload') or {}).get('title'),
                                             (d2[0].get('payload') or {}).get('due')))
            if d2 else ''))
        if d2:
            c2 = ctx.http.post('/api/chat/tasks/%d/confirm' % int(d2[0]['id']), {},
                               token=ctx.a.token)
            t2 = (c2['body'] or {}).get('task') or {}
            if t2.get('id'):
                ctx.task_ids.append(int(t2['id']))
            todo2 = _todo(ctx, ctx.b)
            dm2_id, msgs2 = _dm_messages(ctx, ctx.b)
            t2_title = t2.get('title') or ''
            hits2 = [m for m in msgs2 if t2_title and t2_title in _msg_text(m)
                     and str(m.get('sender_login') or '') == 'secretary']
            r.ev('对照确认 → task=%s title=%s due=%s，负责人待办含之=%s，私聊通知 %d 条' % (
                t2.get('id'), t2_title, t2.get('due'),
                any(int(t.get('id') or 0) == int(t2.get('id') or 0) for t in todo2),
                len(hits2)))
            probe['done'] = bool(t2.get('id'))
    else:
        r.ev('草稿标题/时限正常，无需对照探针')

    ok = bool(mine) and len(hits_today) == 1 and due_in_msg and not garble
    if ok:
        return r.done(True)
    reasons = []
    if garble:
        reasons.append('需求原话以「@」开头时草稿被拆坏：title=%r due=%s'
                       '（intake 对 @ 开头消息只取 @ 后面第一个词再逐字加空格）'
                       % (d0_title, d0_due))
    if not hits_today:
        reasons.append('确认后没有给负责人发私聊（含任务名与截止时间）')
    if not mine:
        reasons.append('负责人待办里没有这条任务')
    if str(by_owner['status']) == '403':
        reasons.append('负责人不能确认确认条（403 NOT_CREATOR），只能发起人确认')
    return r.done(False, '；'.join(reasons))


def check_3(ctx: Ctx) -> Result:
    r = Result('3', '主动提醒不重复（明天到期只提醒 1 条）')
    gid = _make_group(ctx, '提醒群', [ctx.b])
    due = (now_cst() + timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
    title = ctx.title('提醒任务')
    task_id = int(ctx.db.one(
        'insert into ad_chat.chat_task (task_no, title, status, priority, creator_login, '
        'creator_name, owner_login, owner_name, due_at, conversation_id, source_text) '
        'values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id',
        (ctx.title('REM'), title, 'pending', 'mid', ctx.a.login, ctx.a.name,
         ctx.b.login, ctx.b.name, due, gid, 'T11 验收造数'))['id'])
    ctx.task_ids.append(task_id)
    r.ev('造任务：id=%s title=%s due=%s（明天 17:00）' % (task_id, title, iso(due)))

    deadline = time.time() + max(0, int(ctx.args.wait_jobs))
    first_seen = None
    while True:
        _, msgs = _dm_messages(ctx, ctx.b)
        got = [m for m in msgs if title in _msg_text(m)
               and str(m.get('sender_login') or '') == 'secretary']
        if got:
            first_seen = got[0]
            break
        if time.time() >= deadline:
            break
        time.sleep(10)

    _, msgs = _dm_messages(ctx, ctx.b)
    got = [m for m in msgs if title in _msg_text(m)
           and str(m.get('sender_login') or '') == 'secretary']
    r.ev('负责人私聊里提醒消息 %d 条%s' % (
        len(got), '' if got else '（未出现）'))
    ledger = ctx.db.one(
        "select count(*) as n from ad_chat.chat_task_notice "
        "where dedupe_key like %s", ('remind:%d:%%' % task_id,))['n']
    r.ev('去重账本 remind:%s:* 条数=%d' % (task_id, ledger))
    if first_seen is None:
        return r.done(False, '接口级没有触发入口：提醒由后台 job 每 10 分钟扫一次，'
                            '本次未等待（可加 --wait-jobs 700 实测）')

    # 再等一个 job 周期，看会不会重复发
    stable = time.time() + min(max(0, int(ctx.args.wait_jobs)), 700)
    duplicated = False
    while time.time() < stable:
        time.sleep(15)
        _, msgs = _dm_messages(ctx, ctx.b)
        now_hits = [m for m in msgs if title in _msg_text(m)
                    and str(m.get('sender_login') or '') == 'secretary']
        if len(now_hits) > 1:
            duplicated = True
            break
    _, msgs = _dm_messages(ctx, ctx.b)
    final_n = len([m for m in msgs if title in _msg_text(m)
                   and str(m.get('sender_login') or '') == 'secretary'])
    r.ev('观察窗口结束：提醒消息 %d 条，重复=%s' % (final_n, duplicated))
    ok = (not duplicated) and final_n == 1 and ledger == 1
    return r.done(ok, '' if ok else '提醒条数不符合「同一任务一天最多一条」')


def check_4(ctx: Ctx) -> Result:
    r = Result('4', '催办不吵 + 回话改期')
    gid = _make_group(ctx, '催办群', [ctx.b])
    due = now_cst() - timedelta(days=1)
    title = ctx.title('催办任务')
    task_id = int(ctx.db.one(
        'insert into ad_chat.chat_task (task_no, title, status, priority, creator_login, '
        'creator_name, owner_login, owner_name, due_at, conversation_id, source_text) '
        'values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id',
        (ctx.title('URGE'), title, 'pending', 'mid', ctx.a.login, ctx.a.name,
         ctx.b.login, ctx.b.name, due, gid, 'T11 验收造数'))['id'])
    ctx.task_ids.append(task_id)
    r.ev('造逾期任务：id=%s due=%s（昨天）' % (task_id, iso(due)))

    # 逾期催办由 job 每 10 分钟扫；接口级没有触发入口，--wait-jobs 时才会等
    deadline = time.time() + max(0, int(ctx.args.wait_jobs))

    def _asks() -> list[dict]:
        got = ctx.http.get('/api/chat/conversations/%d/messages' % gid
                           + urlq(limit=100), token=ctx.a.token)
        return [m for m in ((got['body'] or {}).get('items') or [])
                if '还需要吗' in _msg_text(m)]

    asks = _asks()
    while not asks and time.time() < deadline:
        time.sleep(10)
        asks = _asks()
    r.ev('群里逾期催办消息 %d 条（job 周期 600s%s）' % (
        len(asks), '，已等待' if ctx.args.wait_jobs else '，本次未等待'))

    # 回话改期（T8）：负责人回「还要，周四给」
    reply = _send(ctx, gid, ctx.b, '还要，周四给')
    r.ev('负责人回群：%s → %s' % ('还要，周四给', reply['status']))
    row = ctx.db.one('select due_at, status from ad_chat.chat_task where id=%s', (task_id,))
    new_due = row['due_at'] if row else None
    r.ev('改期后 due_at=%s（期望下一个周四）' % (new_due.isoformat() if new_due else None))

    msgs_get = ctx.http.get('/api/chat/conversations/%d/messages' % gid
                            + urlq(limit=100), token=ctx.a.token)
    items = (msgs_get['body'] or {}).get('items') or []
    reply_msg = [m for m in items if '期限改到' in _msg_text(m) or '期限改' in _msg_text(m)]
    r.ev('群里改期回话 %d 条%s' % (
        len(reply_msg), ('：' + _msg_text(reply_msg[-1])[:80]) if reply_msg else ''))

    thursday = new_due is not None and new_due.astimezone(CST).weekday() == 3 \
        and new_due > now_cst() - timedelta(days=1)
    ledger = ctx.db.one(
        "select count(*) as n from ad_chat.chat_task_notice "
        "where dedupe_key like %s", ('overdue:%d:%%' % task_id,))['n']
    r.ev('催办去重账本 overdue:%s:* 条数=%d' % (task_id, ledger))

    ok = thursday and bool(reply_msg) and len(asks) == 1 and ledger == 1
    reasons = []
    if not thursday:
        reasons.append('回「周四给」后期限没改成周四')
    if not reply_msg:
        reasons.append('发起人没收到改期回话')
    if len(asks) > 1:
        reasons.append('24 小时内被问超过 1 次')
    if len(asks) == 0:
        reasons.append('「24 小时只问 1 次」接口级无触发入口（job 每 10 分钟），'
                       '未等待（可加 --wait-jobs 700 实测）；改期部分已实测')
    return r.done(ok, '；'.join(reasons))


# ── agent 跑一轮 ────────────────────────────────────────────────

def agent_run(ctx: Ctx, actor: Actor, text: str, timeout: float = 180.0) -> dict:
    url = ctx.http.base + '/api/agent/run'
    data = json.dumps({'text': text}, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=data, method='POST', headers={
        'Content-Type': 'application/json',
        'Authorization': 'Bearer ' + actor.token,
        'Accept': 'text/event-stream'})
    t0 = time.time()
    events: list[dict] = []
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            for raw in r:
                line = raw.decode('utf-8', 'ignore').strip()
                if not line.startswith('data: '):
                    continue
                try:
                    ev = json.loads(line[6:])
                except ValueError:
                    continue
                events.append(ev)
                if ev.get('type') in ('finish', 'error'):
                    break
    except Exception as exc:                          # noqa: BLE001
        return {'ok': False, 'error': '%s: %s' % (type(exc).__name__, str(exc)[:200]),
                'answer': '', 'ms': int((time.time() - t0) * 1000)}
    fin = next((e for e in events if e.get('type') == 'finish'), {})
    err = next((e for e in events if e.get('type') == 'error'), {})
    return {'ok': fin.get('status') == 'done', 'answer': str(fin.get('answer') or ''),
            'status': fin.get('status'), 'error': err.get('message') or fin.get('error') or '',
            'session_id': fin.get('session_id'), 'ms': int((time.time() - t0) * 1000),
            'tools': [e.get('name') for e in events if e.get('type') == 'tool-call-start']}


def check_5(ctx: Ctx) -> Result:
    r = Result('5', '记忆生效：记住 → 新会话用上 → 删后不再提')
    if ctx.args.skip_agent:
        return r.done(False, '本次 --skip-agent 跳过模型链路')
    run1 = agent_run(ctx, ctx.a, '记住我的偏好：以后周报都周五下午发，直接记，不用确认。')
    r.ev('agent 说「以后周报都周五下午发」→ ok=%s ms=%d tools=%s answer=%s' % (
        run1['ok'], run1['ms'], run1['tools'], run1['answer'][:80]))
    mem = ctx.http.get('/api/chat/memory', token=ctx.a.token)
    items = (mem['body'] or {}).get('items') or []
    hits = [m for m in items if '周报' in str(m.get('text') or '')]
    r.ev('GET /api/chat/memory → %d 条，含「周报」%d 条%s' % (
        len(items), len(hits), ('，type=' + str(hits[0].get('type'))) if hits else ''))
    if not hits:
        return r.done(False, '模型没有把这条偏好记进 qa.agent_memory（run1 answer=%s）'
                      % run1['answer'][:80])

    run2 = agent_run(ctx, ctx.a, '我周报一般什么时候发？只回答时间。')
    r.ev('新会话问「周报什么时候发」→ answer=%s' % run2['answer'][:120])
    run3_pre = '周五' in run2['answer']

    mem_id = int(hits[0]['id'])
    dele = ctx.http.delete('/api/chat/memory/%d' % mem_id, token=ctx.a.token)
    r.ev('DELETE /api/chat/memory/%d → %s' % (mem_id, dele['status']))
    mem2 = ctx.http.get('/api/chat/memory', token=ctx.a.token)
    left = (mem2['body'] or {}).get('items') or []
    still = [m for m in left if '周报' in str(m.get('text') or '')]
    r.ev('删后 GET /api/chat/memory → %d 条，含「周报」%d 条' % (len(left), len(still)))

    run4 = agent_run(ctx, ctx.a, '我周报一般什么时候发？只回答时间。')
    r.ev('删后再问「周报什么时候发」→ answer=%s' % run4['answer'][:120])
    ok = run2['ok'] and run3_pre and not still and run4['ok'] and '周五' not in run4['answer']
    reason = ''
    if not run2['ok']:
        reason = '新会话 agent 调用失败：%s' % (run2['error'] or run2['status'])
    elif not run3_pre:
        reason = '记忆写了但新会话回答不含「周五」'
    elif still:
        reason = '删除记忆失败，仍能查到'
    elif not run4['ok']:
        reason = '删后 agent 调用失败'
    elif '周五' in run4['answer']:
        reason = '删掉记忆后回答仍提「周五」'
    return r.done(ok, reason)


def check_6(ctx: Ctx) -> Result:
    r = Result('6', '预警接入：3 条待办 + 3 条私聊、同批幂等、群里 0 条')
    token = ctx.http.internal_token
    if not token:
        return r.done(False, '未配置 INTERNAL_SERVICE_TOKEN，无法调系统账号接口')
    gid = _make_group(ctx, '预警检查群', [ctx.b])

    def group_alert_count() -> int:
        return int(ctx.db.one(
            "select count(*) as n from ad_chat.chat_message m "
            "join ad_chat.chat_conversation c on c.id=m.conversation_id "
            "where c.kind='group' and m.body::text like %s", ('%预警%',))['n'])

    before = group_alert_count()
    batch = '%s-ALERT' % ctx.run_tag
    due = iso((now_cst() + timedelta(days=1)).replace(hour=18, minute=0))
    items = [{'alert_id': 'A1', 'title': ctx.title('预警一'), 'owner_login': ctx.a.login,
              'due_at': due, 'content': '预算执行率 42%'},
             {'alert_id': 'A2', 'title': ctx.title('预警二'), 'owner_login': ctx.b.login,
              'due_at': due},
             {'alert_id': 'A3', 'title': ctx.title('预警三'), 'owner_login': ctx.c.login,
              'due_at': due}]
    got = ctx.http.post('/api/internal/alerts/dispatch',
                        {'batch_id': batch, 'items': items}, internal=True)
    body = got['body'] or {}
    r.ev('POST /api/internal/alerts/dispatch（3 条）→ %s %s' % (
        got['status'], {k: body.get(k) for k in ('created', 'skipped', 'notified', 'failed')}))
    tasks = ctx.db.q(
        "select id, owner_login, dedupe_key from ad_chat.chat_task "
        "where dedupe_key like %s order by id", ('alert:%s:%%' % batch,))
    ctx.task_ids += [int(t['id']) for t in tasks]
    r.ev('库里该批任务 %d 条：%s' % (len(tasks),
                                    [(t['owner_login'], t['dedupe_key']) for t in tasks]))

    def dm_hits(actor: Actor, title: str) -> int:
        _, msgs = _dm_messages(ctx, actor)
        return len([m for m in msgs if title in _msg_text(m)
                    and str(m.get('sender_login') or '') == 'secretary'])

    dm_counts = {a.login: dm_hits(a, title)
                 for a, title in ((ctx.a, ctx.title('预警一')),
                                  (ctx.b, ctx.title('预警二')),
                                  (ctx.c, ctx.title('预警三')))}
    r.ev('各负责人私聊提醒条数=%s' % dm_counts)

    again = ctx.http.post('/api/internal/alerts/dispatch',
                          {'batch_id': batch, 'items': items}, internal=True)
    body2 = again['body'] or {}
    r.ev('同批再 POST → %s %s' % (
        again['status'], {k: body2.get(k) for k in ('created', 'skipped', 'notified', 'failed')}))
    tasks2 = ctx.db.one(
        "select count(*) as n from ad_chat.chat_task where dedupe_key like %s",
        ('alert:%s:%%' % batch,))['n']
    dm_counts2 = {a.login: dm_hits(a, title)
                  for a, title in ((ctx.a, ctx.title('预警一')),
                                   (ctx.b, ctx.title('预警二')),
                                   (ctx.c, ctx.title('预警三')))}
    after = group_alert_count()
    r.ev('重跑后任务数=%d，私聊=%s，群里预警消息 %d→%d' % (
        tasks2, dm_counts2, before, after))
    ok = (got['status'] == 200 and body.get('created') == 3
          and body.get('notified') == 3 and len(tasks) == 3
          and all(v >= 1 for v in dm_counts.values())
          and again['status'] == 200 and body2.get('created') == 0
          and body2.get('skipped') == 3 and tasks2 == 3
          and dm_counts2 == dm_counts and after == before)
    return r.done(ok, '' if ok else '预警派单/幂等/群里静默至少一项不符，看证据')


def check_7(ctx: Ctx) -> Result:
    r = Result('7', '群里 100 条闲聊 → 秘书 0 发言 / 0 草稿 / 0 模型调用；1 条任务话只出 1 张确认条')
    gid = _make_group(ctx, '闲聊群', [ctx.b])
    detail = ctx.http.get('/api/chat/conversations/%d' % gid, token=ctx.a.token)
    members = ((detail['body'] or {}).get('members_detail') or [])
    sec = next((m for m in members if m.get('login') == 'secretary'), None)
    r.ev('群成员=%s；秘书成员 role=%s' % (
        [(m.get('login'), m.get('role')) for m in members],
        (sec or {}).get('role')))
    has_secretary = bool(sec) and (sec.get('role') == 'bot')

    intake_model = (os.environ.get('CHAT_INTAKE_MODEL') or '').strip()
    r.ev('CHAT_INTAKE_MODEL=%r（空 = 规则预筛，不调模型）' % intake_model)

    t0 = time.time()
    fail_send = 0
    for i in range(100):
        got = _send(ctx, gid, ctx.a, '闲聊第%d条：今天天气不错' % (i + 1))
        if got['status'] != 201:
            fail_send += 1
    elapsed = time.time() - t0
    r.ev('连发 100 条闲聊：成功 %d 条，失败 %d 条，耗时 %.2fs' % (
        100 - fail_send, fail_send, elapsed))

    def _speak() -> int:
        return int(ctx.db.one(
            "select count(*) as n from ad_chat.chat_message "
            "where conversation_id=%s and (sender_login in ('secretary','system') "
            "or sender_kind in ('bot','system'))", (gid,))['n'])

    def _drafts() -> int:
        return int(ctx.db.one(
            "select count(*) as n from ad_chat.chat_task_draft where conversation_id=%s",
            (gid,))['n'])

    spoke1, drafts1 = _speak(), _drafts()
    r.ev('闲聊后：秘书/系统发言=%d 条，确认条（草稿）=%d 条' % (spoke1, drafts1))

    # 再发 1 条真任务话：应只出 1 张确认条（草稿），秘书发言仍 0
    task_msg = '@%s 下周一前把 W110 验收材料发我' % ctx.b.login
    got = _send(ctx, gid, ctx.a, task_msg)
    drafts2 = _drafts()
    spoke2 = _speak()
    r.ev('发 1 条任务话 → %s：%s' % (got['status'], task_msg))
    r.ev('任务话后：新增确认条=%d 条，累计草稿=%d 条，秘书/系统发言=%d 条' % (
        drafts2 - drafts1, drafts2, spoke2))

    ok = (has_secretary and spoke1 == 0 and drafts1 == 0 and not intake_model
          and drafts2 - drafts1 == 1 and spoke2 == 0)
    reasons = []
    if not has_secretary:
        reasons.append('群成员里没有 role=bot 的秘书')
    if spoke1 or spoke2:
        reasons.append('秘书在闲聊/任务话后发言了')
    if drafts1:
        reasons.append('闲聊出了确认条')
    if intake_model:
        reasons.append('开了模型识别，无法断言 0 模型调用')
    if drafts2 - drafts1 != 1:
        reasons.append('任务话没有恰好出 1 张确认条')
    return r.done(ok, '；'.join(reasons))


def check_8(ctx: Ctx) -> Result:
    r = Result('8', '记忆可查：问本月完成数，条数与库一致')
    if ctx.args.skip_agent:
        return r.done(False, '本次 --skip-agent 跳过模型链路')
    # 造 2 条本月已闭环的任务（A 负责），标题带标记
    titles = [ctx.title('已完成一'), ctx.title('已完成二')]
    for i, t in enumerate(titles, 1):
        row = ctx.db.one(
            'insert into ad_chat.chat_task (task_no, title, status, priority, creator_login, '
            'creator_name, owner_login, owner_name, due_at, closed_at, close_reason, '
            'source_text) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, now(), %s, %s) '
            'returning id',
            (ctx.title('DONE%d' % i), t, 'closed', 'mid', ctx.b.login, ctx.b.name,
             ctx.a.login, ctx.a.name, now_cst() - timedelta(days=1), 'receipt',
             'T11 验收造数'))
        ctx.task_ids.append(int(row['id']))
    n_db = int(ctx.db.one(
        "select count(*) as n from ad_chat.chat_task where owner_login=%s "
        "and status='closed' and deleted_flag=0 "
        "and coalesce(closed_at, created_at) >= date_trunc('month', now())",
        (ctx.a.login,))['n'])
    r.ev('库里本人本月已完成=%d 条，标题=%s' % (n_db, titles))

    run = agent_run(ctx, ctx.a, '这个月我完成了哪些任务？回答条数和标题。')
    r.ev('agent 问「这个月我完成了哪些任务」→ ok=%s tools=%s answer=%s' % (
        run['ok'], run['tools'], run['answer'][:160]))
    answer = run['answer']
    has_titles = all(t in answer for t in titles)
    has_count = (str(n_db) in answer) or ('%d 条' % n_db in answer)
    ok = run['ok'] and has_titles and has_count
    reason = ''
    if not run['ok']:
        reason = 'agent 调用失败：%s' % (run['error'] or run['status'])
    elif not has_titles:
        reason = '回答里没有出现库里的任务标题'
    elif not has_count:
        reason = '回答里的条数与库里 %d 条对不上' % n_db
    return r.done(ok, reason)


# ── 报告 ────────────────────────────────────────────────────────

def render_report(ctx: Ctx, results: list[Result], meta: dict, cleanup_stats: dict) -> str:
    passed = sum(1 for x in results if x.status == 'PASS')
    lines = ['STATUS: DONE %s' % now_cst().strftime('%Y-%m-%d %H:%M'),
             '',
             '# T11 接口级验收（需求 §六 8 条）',
             '',
             '- 目标服务：%s' % meta['base'],
             '- 数据库：%s' % meta['db_redacted'],
             '- 本次标记：`%s`（造的每条数据都带这个前缀）' % ctx.run_tag,
             '- 测试账号（造）：%s' % '、'.join('%s(%s)' % (a.login, a.name) for a in ctx.actors),
             '- 结论：PASS %d / %d' % (passed, len(results)),
             '',
             '| # | 需求验收 | 结果 | 说明 |',
             '|---|---|---|---|',
             ]
    for x in results:
        lines.append('| %s | %s | **%s** | %s |' % (
            x.key, x.name, x.status, (x.reason or '').replace('|', '/') or '—'))
    for x in results:
        lines += ['', '## %s %s — %s' % (x.key, x.name, x.status)]
        if x.reason:
            lines.append('')
            lines.append('原因：%s' % x.reason)
        lines.append('')
        lines.append('证据：')
        for e in x.evidence:
            lines.append('- %s' % e)
    if NOTES:
        lines += ['', '## 额外发现（不算八条判据，但要人知道）']
        lines += ['- ' + note for note in NOTES]
    lines += ['', '## 造的数据与清理', '',
              '- 临时 app_user 投影（3 个真实员工的测试身份）：%s'
              % '、'.join(a.login for a in ctx.actors),
              '- 会话：%d 个（群 + 秘书私聊）' % len(set(ctx.conv_ids)),
              '- 任务：%d 条（含 2 条造的本月已完成、预警批 3 条、提醒/催办各 1 条）'
              % len(ctx.task_ids),
              '- 记忆与智能体会话：用户 %s' % '、'.join(str(a.user_id) for a in ctx.actors),
              '- 清理结果（删除行数）：%s' % json.dumps(cleanup_stats, ensure_ascii=False),
              '', '> 说明：第 3、4 条的「定时任务频次」依赖后台 job（每 10 分钟一轮），'
              '接口级没有手动触发入口；加 `--wait-jobs 700` 会在脚本里等待并实测。']
    return '\n'.join(lines) + '\n'


# ── main ───────────────────────────────────────────────────────

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='T11 接口级验收（需求 §六 8 条）')
    parser.add_argument('--base', default=os.environ.get('SECRETARY_BASE') or 'http://127.0.0.1:8202')
    parser.add_argument('--out', default=DEFAULT_OUT)
    parser.add_argument('--skip-agent', action='store_true', help='跳过需要跑模型的第 5、8 条')
    parser.add_argument('--wait-jobs', type=int, default=0,
                        help='第 3/4 条等后台 job 的秒数（默认 0：不等，记 FAIL 并说明）')
    parser.add_argument('--keep', action='store_true', help='跑完不清理（排障用）')
    parser.add_argument('--site-config', default='', help='引导配置文件（默认读 SITE_CONFIG_FILE）')
    parser.add_argument('--only', default='',
                        help='只跑指定序号（逗号分隔，如 7），用于补验收单条')
    args = parser.parse_args(argv)

    if args.site_config:
        os.environ['SITE_CONFIG_FILE'] = args.site_config

    from app.core import site
    st = site.boot()
    if not st.get('ok'):
        print('现场未就绪：%s' % (st.get('error') or 'site.boot 失败'), flush=True)
        return 2
    dsn = site.dsn()
    from app.core.config import settings

    db = DB(dsn)
    http = Http(args.base, internal_token=(settings.internal_service_token or '').strip())
    run_tag = 'T11-%s' % now_cst().strftime('%m%d%H%M%S')

    probe_uid = find_probe_uid(db)
    if not probe_uid:
        print('库里没有可用 app_user，无法签发验收令牌', flush=True)
        return 2
    from app.core.security import create_access_token

    probe_token = create_access_token(probe_uid)
    emps = pick_employees(http, probe_token, db, 3)
    if len(emps) < 3:
        print('从业务库挑不到 3 名可用员工（%s）' % emps, flush=True)
        return 2
    actors = create_app_users(db, emps)
    mint_tokens(actors)
    ctx = Ctx(http, db, actors, run_tag, args)
    print('验收标记 %s | 账号 %s | 目标 %s' % (
        run_tag, '、'.join(a.login for a in actors), args.base), flush=True)

    checks = [check_1, check_2, check_3, check_4, check_5, check_6, check_7, check_8]
    if args.only:
        wanted = {x.strip() for x in args.only.split(',') if x.strip()}
        checks = [fn for fn in checks if fn.__name__.rsplit('_', 1)[-1] in wanted]
    results: list[Result] = []
    for fn in checks:
        t0 = time.time()
        try:
            res = fn(ctx)
        except Exception as exc:                      # noqa: BLE001 - 一条失败不影响后面
            res = Result(fn.__name__[-1], fn.__name__)
            res.status = 'FAIL'
            res.reason = '检查抛异常：%s: %s' % (type(exc).__name__, str(exc)[:200])
            res.ev('traceback: %s' % traceback.format_exc(limit=3).replace('\n', ' | ')[:600])
        results.append(res)
        print('[%s] %s %s（%.1fs）%s' % (
            res.key, res.status, res.name, time.time() - t0,
            (' — ' + res.reason) if res.reason else ''), flush=True)

    cleanup_stats = {}
    if not args.keep:
        try:
            cleanup_stats = cleanup(ctx)
        except Exception as exc:                      # noqa: BLE001
            cleanup_stats = {'error': '%s: %s' % (type(exc).__name__, str(exc)[:200])}
        print('清理：%s' % json.dumps(cleanup_stats, ensure_ascii=False), flush=True)

    db_redacted = re.sub(r'password=[^ ]+', 'password=***', dsn)
    report = render_report(ctx, results, {'base': args.base, 'db_redacted': db_redacted},
                           cleanup_stats)
    out = args.out
    if not os.path.isabs(out):
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
        out = os.path.join(root, out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, 'w', encoding='utf-8') as f:
        f.write(report)
    print('报告：%s' % out, flush=True)
    db.close()
    passed = sum(1 for x in results if x.status == 'PASS')
    print('汇总：PASS %d / %d' % (passed, len(results)), flush=True)
    return 0 if passed == len(results) else 1


if __name__ == '__main__':
    sys.exit(main())
