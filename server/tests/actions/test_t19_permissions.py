# -*- coding: utf-8 -*-
"""T19 权限与越权收口：把「谁能做什么」钉死，红线不可回归。

覆盖：
1. 越权矩阵：动作 × 角色 → 允许 / 403 ACTION_FORBIDDEN（普通用户、无权限、有 system:config 的非管理员、
   缺 system:config 的管理员、管理员）
2. 普通用户调管理员动作 workorder.update → 403，业务接口 0 调用
3. A 的确认令牌不能代 B 执行；A 不能读/确认/取消 B 的草稿；A 没有随州 token 时不回退用 B 的
4. delete / 批量 / 审批 类 action_id 全 404（注册表里也没有，DELETE 方法注册不进来）
5. 未确认直接执行的路径不存在：AST 静态扫描 + 接口 409 CONFIRM_REQUIRED + agent 工具被挡
6. L0 只读不写：只读动作执行后业务库行数与 update_time 不变
7. 幂等（同键不翻倍）与超时（只对账不重试）

跑法： cd server;
      $env:TEST_DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:5434/ad_new_t19_test';
      py -X utf8 -m pytest tests/actions -q
"""
from __future__ import annotations

import ast
import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text

FORM = {'countyCompanyId': 1, 'year': '2026', 'expectedRevision': 0,
        'requestId': 't19-req-0001', 'reason': 'T19 权限测试',
        'items': [{'powerStationId': 1, 'delta': '-100.00'}]}
WO_PARAMS = {'id': 101, 'workStatus': 10}
READ_ACTIONS = ['budget.dashboard.read', 'cost.engineering.page',
                'budget.adjustment.context', 'budget.adjustment.preview',
                'budget.adjustment.get', 'budget.adjustment.page', 'workorder.get']
WRITE_ACTIONS = ['budget.adjustment.submit', 'workorder.update']
ALL_ACTIONS = READ_ACTIONS + WRITE_ACTIONS
ACTION_PARAMS = {
    'budget.dashboard.read': {'year': 2026},
    'cost.engineering.page': {'pageNum': 1, 'pageSize': 10},
    'budget.adjustment.context': {'countyCompanyId': 1, 'year': '2026'},
    'budget.adjustment.preview': FORM,
    'budget.adjustment.submit': FORM,
    'budget.adjustment.get': {'id': 1},
    'budget.adjustment.page': {'countyCompanyId': 1, 'year': '2026'},
    'workorder.get': {'id': 101},
    'workorder.update': WO_PARAMS,
}


def _ok(data=None):
    return 200, json.dumps({'code': 0, 'ok': True, 'msg': 'ok',
                            'data': data if data is not None else {'ok': True}},
                           ensure_ascii=False)


class FakeSuizhou:
    """记录每次业务调用（method/url/token）；可按需要抛超时。"""

    def __init__(self):
        self.calls = []
        self.timeout_on = None      # callable(method, url) -> bool，命中一次

    def __call__(self, method, url, *, params=None, token='', timeout=10.0):
        self.calls.append({'method': method, 'url': url, 'params': dict(params or {}),
                           'token': token})
        if self.timeout_on and self.timeout_on(method, url):
            self.timeout_on = None
            raise httpx.ReadTimeout('simulated timeout')
        return _ok()

    @property
    def methods(self):
        return [c['method'] for c in self.calls]


class T19Actor:
    type = 'user'

    def __init__(self, username, *, role='user', permissions=None, is_admin=None):
        from app.core.rbac_config import permissions_for

        self.username = username
        self.display_name = username
        self.permissions = set(permissions_for(role)) if permissions is None \
            else set(permissions)
        self.is_admin = (role == 'admin') if is_admin is None else bool(is_admin)
        self.user_id = 9920


@pytest.fixture()
def fake(monkeypatch):
    from app.actions import executor

    f = FakeSuizhou()
    monkeypatch.setattr(executor, '_http', f)
    return f


@pytest.fixture()
def tokens():
    """给 actor 存一个本人随州 token；测试结束统一清掉。"""
    from app.chat import suizhou_token

    saved = []

    def save(login, value=None):
        value = value or ('t19-token-' + login)
        suizhou_token.save(login, value)
        saved.append(login)
        return value

    yield save
    for login in saved:
        suizhou_token.invalidate(login)


@pytest.fixture(autouse=True)
def _clean_t19(actions_env):
    from app.actions import drafts
    from app.core.database import SessionLocal, SessionLocalChat

    drafts.ensure_schema()

    def wipe():
        with SessionLocalChat.begin() as db:
            db.execute(text("DELETE FROM ad_chat.chat_action_draft WHERE actor_login LIKE 't19_%'"))
            db.execute(text("DELETE FROM ad_chat.action_run WHERE actor_login LIKE 't19_%'"))
            db.execute(text("DELETE FROM ad_chat.suizhou_token WHERE login LIKE 't19_%'"))
            db.execute(text("DELETE FROM ad_chat.action_alert WHERE recipient_login LIKE 't19_%'"))
        with SessionLocal.begin() as db:
            db.execute(text("DELETE FROM audit_log WHERE actor_name LIKE 't19_%'"))

    wipe()
    yield
    wipe()


def _set_action_grant(allowed: bool) -> None:
    """临时收窄/恢复普通角色的 office.module.action 功能码（ACT-01 权限口径测试用）。"""
    from app.core.database import chat_engine

    with chat_engine.begin() as db:
        db.execute(text("""
            INSERT INTO office.function_grant (role_code, function_code, allowed, updated_by)
            VALUES ('user', 'office.module.action', :a, 't19-test')
            ON CONFLICT (role_code, function_code)
            DO UPDATE SET allowed = EXCLUDED.allowed, updated_at = now()"""),
            {'a': bool(allowed)})


def _runs(actor_login, action_id=None):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        if action_id:
            return db.execute(text(
                'SELECT id, status, idempotency_key FROM ad_chat.action_run '
                'WHERE actor_login = :l AND action_id = :a ORDER BY id'),
                {'l': actor_login, 'a': action_id}).all()
        return db.execute(text(
            'SELECT id, status FROM ad_chat.action_run WHERE actor_login = :l'),
            {'l': actor_login}).all()


# ── 1. 越权矩阵 ────────────────────────────────────────────────

def test_permission_matrix_action_x_role(client, acting, actions_env):
    roles = {
        'user': T19Actor('t19_user', role='user'),
        'nobody': T19Actor('t19_nobody', permissions=set(), is_admin=False),
        'user_sysconf': T19Actor('t19_user_sysconf',
                                 permissions={'search:query', 'system:config'}, is_admin=False),
        'admin_nosys': T19Actor('t19_admin_nosys', permissions={'search:query'}, is_admin=True),
        'admin': T19Actor('t19_admin', role='admin'),
    }
    # ACT-01 新口径（功能码 + 工具策略 + 平台权限码 + 业务权限；无 L2/L3 仅管理员）：
    # - user（search:query + 默认 office.module.action）：全部内置动作均可发起（写动作仍需令牌/二次确认）
    # - nobody（无 search:query）：全 403
    # - user_sysconf / admin_nosys：不再因缺 system:config 被挡，全部允许
    # - admin：全部允许
    allowed = {
        'user': set(ALL_ACTIONS),
        'nobody': set(),
        'user_sysconf': set(ALL_ACTIONS),
        'admin_nosys': set(ALL_ACTIONS),
        'admin': set(ALL_ACTIONS),
    }
    cells = []
    for role_name, actor in roles.items():
        acting(actor)
        for aid in ALL_ACTIONS:
            r = client.post('/api/actions/%s/confirm' % aid,
                            json={'params': ACTION_PARAMS[aid], 'second_ack': True})
            ok = aid in allowed[role_name]
            if ok:
                assert r.status_code == 200, (role_name, aid, r.status_code, r.text)
                assert r.json().get('confirm_token')
            else:
                assert r.status_code == 403, (role_name, aid, r.status_code, r.text)
                assert r.json()['detail']['code'] == 'ACTION_FORBIDDEN'
            cells.append((role_name, aid, 'allow' if ok else '403'))
    assert len(cells) == len(roles) * len(ALL_ACTIONS)


# ── 2. 普通用户调管理员动作 → 403，业务 0 调用 ──────────────────

def test_plain_user_write_no_longer_admin_only_but_function_grant_denies(
        client, acting, actions_env, fake, tokens):
    """ACT-01：普通用户不再因 L2 被挡；关掉 office.module.action 功能码后确认/执行都 403。"""
    user = T19Actor('t19_user', role='user')
    tokens(user.username)
    acting(user)
    # 有功能码 + search:query，但写操作缺令牌 → 409 CONFIRM_REQUIRED，业务 0 调用
    r = client.post('/api/actions/workorder.update/execute',
                    json={'params': WO_PARAMS, 'idempotency_key': 't19-k-forbidden'})
    assert r.status_code == 409, r.text
    assert r.json()['detail']['code'] == 'CONFIRM_REQUIRED'
    assert fake.calls == []
    assert _runs(user.username, 'workorder.update') == []

    # 收窄普通角色的业务办理功能码 → 确认/执行均 403（权限先于确认校验），业务 0 调用
    _set_action_grant(False)
    try:
        r2 = client.post('/api/actions/workorder.update/confirm',
                         json={'params': WO_PARAMS, 'second_ack': True})
        assert r2.status_code == 403, r2.text
        assert r2.json()['detail']['code'] == 'ACTION_FORBIDDEN'
        r3 = client.post('/api/actions/workorder.update/execute',
                         json={'params': WO_PARAMS, 'confirm_token': 'forged.token',
                               'idempotency_key': 't19-k-forbidden2'})
        assert r3.status_code == 403, r3.text
        assert r3.json()['detail']['code'] == 'ACTION_FORBIDDEN'
    finally:
        _set_action_grant(True)
    assert fake.calls == []
    assert _runs(user.username, 'workorder.update') == []


# ── 3. 草稿入口同样要校验目标动作的权限（修前缺口）────────────────

def test_draft_entry_requires_target_action_permission(client, acting, actions_env, fake, tokens):
    user = T19Actor('t19_user', role='user')
    tokens(user.username)
    acting(user)
    # 新口径：普通用户有 office.module.action + search:query → 可以出草稿（只读回读 workorder.get，不写）
    r = client.post('/api/actions/drafts',
                    json={'action_id': 'workorder.update', 'params': WO_PARAMS})
    assert r.status_code == 201, r.text
    assert r.json()['action_id'] == 'workorder.update'
    calls_after = len(fake.calls)

    # 收窄功能码后，出草稿在回读之前就被 403 挡住
    _set_action_grant(False)
    try:
        r2 = client.post('/api/actions/drafts',
                         json={'action_id': 'workorder.update', 'params': WO_PARAMS})
        assert r2.status_code == 403, r2.text
        assert r2.json()['detail']['code'] == 'ACTION_FORBIDDEN'
        assert len(fake.calls) == calls_after          # 连 workorder.get 都不该打
    finally:
        _set_action_grant(True)
    # 出草稿只多了一条 workorder.get 的只读执行账本，没有写动作执行
    assert _runs(user.username, 'workorder.update') == []
    assert [r[1] for r in _runs(user.username)] == ['success']

    # 管理员照常出草稿（只读回读 workorder.get，不写）
    admin = T19Actor('t19_admin', role='admin')
    tokens(admin.username)
    acting(admin)
    r3 = client.post('/api/actions/drafts',
                     json={'action_id': 'workorder.update', 'params': WO_PARAMS})
    assert r3.status_code == 201, r3.text
    assert r3.json()['action_id'] == 'workorder.update'


# ── 4. 串号：A 的令牌/草稿不能被 B 用 ───────────────────────────

def test_cross_user_confirm_token_rejected(client, acting, actions_env, fake, tokens):
    a = T19Actor('t19_a', role='user')
    b = T19Actor('t19_b', role='user')
    tokens(a.username)
    tokens(b.username, 't19-token-b')

    acting(a)
    tok_a = client.post('/api/actions/budget.adjustment.submit/confirm',
                        json={'params': FORM, 'second_ack': True}).json()['confirm_token']

    # B 拿 A 的确认令牌执行（B 自己有权限，所以能走到令牌校验）
    acting(b)
    r = client.post('/api/actions/budget.adjustment.submit/execute',
                    json={'params': FORM, 'confirm_token': tok_a,
                          'idempotency_key': 't19-cross-1'})
    assert r.status_code == 409, r.text
    assert r.json()['detail']['code'] == 'CONFIRM_INVALID'
    # 签发令牌时 A 本人已回读一次 context 绑 state_hash（ACT-01）；B 的越权执行没有再打业务
    assert len(fake.calls) == 1
    assert fake.calls[0]['token'] == 't19-token-t19_a'
    assert _runs(a.username, 'budget.adjustment.submit') == []
    assert _runs(b.username, 'budget.adjustment.submit') == []

    # 篡改令牌 payload 里的用户名（不改签名）→ 签名不符
    from app.actions import executor

    body, sig = tok_a.split('.', 1)
    raw = json.loads(executor._unb64(body).decode('utf-8'))
    raw['u'] = b.username
    forged = executor._b64(json.dumps(raw, separators=(',', ':'),
                                      ensure_ascii=False).encode('utf-8')) + '.' + sig
    r2 = client.post('/api/actions/budget.adjustment.submit/execute',
                     json={'params': FORM, 'confirm_token': forged,
                           'idempotency_key': 't19-cross-2'})
    assert r2.status_code == 409 and r2.json()['detail']['code'] == 'CONFIRM_INVALID'
    assert len(fake.calls) == 1                   # 伪造令牌没有触发业务调用

    # 请求体里塞 actor_login / login 也没用：身份只认 JWT actor（不会换成 B）
    acting(a)
    r3 = client.post('/api/actions/budget.dashboard.read/execute',
                     json={'params': {'year': 2026},
                           'actor_login': b.username, 'login': b.username})
    assert r3.status_code == 200, r3.text
    assert len(fake.calls) == 2 and fake.calls[-1]['token'] == 't19-token-t19_a'


def test_user_without_own_suizhou_token_cannot_borrow_b(client, acting, actions_env, fake, tokens):
    a = T19Actor('t19_a', role='user')
    b = T19Actor('t19_b', role='user')
    tokens(b.username, 't19-token-b')             # 只有 B 有随州登录态
    acting(a)
    r = client.post('/api/actions/budget.dashboard.read/execute',
                    json={'params': {'year': 2026}})
    assert r.status_code == 401, r.text
    assert r.json()['detail']['code'] == 'SUIZHOU_LOGIN_REQUIRED'
    assert fake.calls == []                       # 不回退用 B 的 token
    assert _runs(a.username) == []


def test_cannot_read_confirm_cancel_other_users_draft(client, acting, actions_env, fake, tokens):
    a = T19Actor('t19_a', role='user')
    b = T19Actor('t19_b', role='user')
    tokens(a.username)
    tokens(b.username)
    acting(a)
    r = client.post('/api/actions/drafts',
                    json={'action_id': 'budget.adjustment.submit', 'params': FORM})
    assert r.status_code == 201, r.text
    draft_id = r.json()['draft_id']
    calls_after_create = len(fake.calls)

    acting(b)
    assert client.get('/api/actions/drafts/%d' % draft_id).status_code == 403
    assert client.get('/api/actions/drafts/%d' % draft_id).json()['detail']['code'] \
        == 'DRAFT_FORBIDDEN'
    rc = client.post('/api/actions/drafts/%d/confirm' % draft_id)
    assert rc.status_code == 403 and rc.json()['detail']['code'] == 'DRAFT_FORBIDDEN'
    rx = client.post('/api/actions/drafts/%d/cancel' % draft_id)
    assert rx.status_code == 403 and rx.json()['detail']['code'] == 'DRAFT_FORBIDDEN'
    mine = client.get('/api/actions/drafts').json()['items']
    assert draft_id not in {x['draft_id'] for x in mine}
    assert len(fake.calls) == calls_after_create   # 没有触发 submit/preview
    assert _runs(b.username, 'budget.adjustment.submit') == []

    acting(a)
    assert client.get('/api/actions/drafts/%d' % draft_id).status_code == 200


# ── 5. delete / 批量 / 审批 类动作全部 404 ─────────────────────

FORBIDDEN_IDS = [
    'workorder.delete', 'workorder.batchUpdate', 'workorder.approve', 'workorder.reject',
    'workorder.batchDelete', 'workorder.disable',
    'budget.adjustment.delete', 'budget.adjustment.batchSubmit', 'budget.adjustment.approve',
    'budget.adjustment.batch.submit', 'budget.adjustment.reject',
    'oa.notice.delete', 'oa.notice.batchAdd', 'oa.notice.approve',
    'user.delete', 'user.batchDisable', 'role.update', 'org.update', 'account.disable',
    'approval.approve', 'approval.reject', 'power.area.delete', 'system.config.update',
]


def test_delete_batch_approve_actions_404_and_not_registered(client, acting, actions_env,
                                                             fake, tokens):
    admin = T19Actor('t19_admin', role='admin')
    tokens(admin.username)
    acting(admin)

    for aid in FORBIDDEN_IDS:
        r = client.post('/api/actions/%s/execute' % aid,
                        json={'params': {}, 'idempotency_key': 't19-404'})
        assert r.status_code == 404, (aid, r.status_code, r.text)
        assert r.json()['detail']['code'] == 'ACTION_NOT_FOUND'
        c = client.post('/api/actions/%s/confirm' % aid, json={'params': {}})
        assert c.status_code == 404 and c.json()['detail']['code'] == 'ACTION_NOT_FOUND'
    assert fake.calls == []
    assert _runs(admin.username) == []

    from app.actions import registry

    defs = registry.all_defs()
    assert defs
    for d in defs:
        assert not re.search(r'(delete|batch|approve|reject|disable|drop)', d.action_id), d.action_id
        assert d.http.get('method') != 'DELETE'
    # DELETE 方法根本注册不进来
    with pytest.raises(registry.RegistryError):
        registry.register(registry.ActionDef(
            action_id='test.t19.delete', title='删除', system='suizhou',
            http={'method': 'DELETE', 'path': '/api/x'}, params_schema={'type': 'object'},
            risk='L0', need_confirm=False, idempotency='k', permission='search:query',
            audit_code='action.test.t19.delete'))


# ── 6. 未确认直接执行的路径不存在（AST + 接口 + 工具）──────────────

def test_no_unconfirmed_execute_path_static():
    from app.actions import registry

    roots = [Path(r'D:\秘书智能体\server\app\actions'),
             Path(r'D:\秘书智能体\server\app\agent'),
             Path(r'D:\秘书智能体\server\app\chat')]
    defs = {d.action_id: d for d in registry.all_defs()}
    callers = set()
    for root in roots:
        for path in root.glob('*.py'):
            src = path.read_text(encoding='utf-8')
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == 'execute'):
                    continue
                base = node.func.value
                if not (isinstance(base, ast.Name) and base.id == 'executor'):
                    continue
                callers.add(path.name)
                if len(node.args) >= 3 and isinstance(node.args[2], ast.Constant) \
                        and isinstance(node.args[2].value, str):
                    aid = node.args[2].value
                    defn = defs.get(aid)
                    if defn is not None:
                        assert not defn.need_confirm, \
                            '字面量直接执行需确认动作 %s（%s）' % (aid, path.name)
    # 所有 executor.execute 调用点都在可解释的 4 个文件里（HTTP 入口 / 草稿确认 / 编排 / agent 工具）
    assert callers <= {'api.py', 'drafts.py', 'orchestration.py', 'tools.py'}, callers
    # 注册表自检：非 L0 一律 need_confirm=True，L0 一律 False
    for d in registry.all_defs():
        assert d.need_confirm == (d.risk != 'L0'), d.action_id


def test_need_confirm_actions_409_without_token_and_no_business_call(client, acting, actions_env,
                                                                    fake, tokens):
    from app.actions import registry

    admin = T19Actor('t19_admin', role='admin')
    tokens(admin.username)
    acting(admin)
    confirms = [d for d in registry.all_defs() if d.need_confirm]
    assert confirms
    for d in confirms:
        params = ACTION_PARAMS.get(d.action_id)
        if params is None:
            continue
        r = client.post('/api/actions/%s/execute' % d.action_id,
                        json={'params': params, 'idempotency_key': 't19-noconf-' + d.action_id})
        assert r.status_code == 409, (d.action_id, r.status_code, r.text)
        assert r.json()['detail']['code'] == 'CONFIRM_REQUIRED'
        r2 = client.post('/api/actions/%s/execute' % d.action_id,
                         json={'params': params, 'confirm_token': '',
                               'idempotency_key': 't19-noconf2-' + d.action_id})
        assert r2.status_code == 409 and r2.json()['detail']['code'] == 'CONFIRM_REQUIRED'
    assert fake.calls == []
    assert _runs(admin.username) == []


def test_agent_call_action_blocked_on_write_action(client, acting, actions_env, fake, tokens):
    from agents.tool import ToolContext

    from app.agent import tools
    from app.agent.tools import Ctx

    admin = T19Actor('t19_admin', role='admin')
    tokens(admin.username)
    acting(admin)
    c = Ctx(user_id=1, session_id='t19', out_dir='t19', actor=admin)
    tctx = ToolContext(context=c, tool_name='call_action', tool_call_id='t19-call',
                       tool_arguments='{}')
    raw = asyncio.run(tools.call_action.on_invoke_tool(tctx, json.dumps(
        {'action_id': 'budget.adjustment.submit', 'params': FORM})))
    out = json.loads(raw)
    assert out['ok'] is False and out['error'] == 'CONFIRM_REQUIRED'
    assert fake.calls == []


# ── 7. L0 只读不写：业务库行数与 update_time 不变 ─────────────────

class FakeBusiness:
    """假业务库：只允许读接口；任何写调用会改动行数/update_time 并报错。"""

    READ_SUFFIX = ('/preview', '/page', '/pageQuery', '/context', '/get', '/dashboard', '/read')

    def __init__(self):
        self.rows = [{'id': 1}, {'id': 2}, {'id': 3}]
        self.update_time = '2026-12-14T19:00:00+08:00'
        self.calls = []

    def snapshot(self):
        return len(self.rows), self.update_time

    def __call__(self, method, url, *, params=None, token='', timeout=10.0):
        self.calls.append((method, url))
        read_only = method == 'GET' or any(url.split('?')[0].endswith(s) for s in self.READ_SUFFIX)
        if not read_only:
            self.rows.append({'id': 99})
            self.update_time = 'CHANGED-BY-L0'
            raise AssertionError('L0 动作打了写接口：%s %s' % (method, url))
        return _ok({'rows': list(self.rows), 'update_time': self.update_time})


def test_l0_readonly_does_not_touch_business_state(monkeypatch, client, acting, actions_env,
                                                   tokens):
    from app.actions import executor, registry

    biz = FakeBusiness()
    monkeypatch.setattr(executor, '_http', biz)
    user = T19Actor('t19_user', role='user')
    tokens(user.username)
    acting(user)

    l0 = [d for d in registry.all_defs() if d.risk == 'L0']
    assert l0
    before = biz.snapshot()
    for d in l0:
        assert d.need_confirm is False
        assert d.http.get('method') == 'GET' or \
            d.http['path'].endswith(FakeBusiness.READ_SUFFIX), d.action_id
        r = client.post('/api/actions/%s/execute' % d.action_id,
                        json={'params': ACTION_PARAMS[d.action_id],
                              'idempotency_key': 't19-l0-' + d.action_id})
        assert r.status_code == 200, (d.action_id, r.text)
        body = r.json()
        assert body['status'] == 'success', (d.action_id, body)
    assert biz.snapshot() == before            # 行数、update_time 都没变
    assert len(biz.calls) == len(l0)
    for method, url in biz.calls:
        assert method == 'GET' or any(url.split('?')[0].endswith(s) for s in biz.READ_SUFFIX)


# ── 8. 幂等与超时 ──────────────────────────────────────────────

def test_idempotent_same_key_does_not_call_twice(client, acting, actions_env, fake, tokens):
    from app.core.database import SessionLocalChat

    user = T19Actor('t19_user', role='user')
    tokens(user.username)
    acting(user)
    body = {'params': {'year': 2026}, 'idempotency_key': 't19-idem-read'}
    first = client.post('/api/actions/budget.dashboard.read/execute', json=body).json()
    second = client.post('/api/actions/budget.dashboard.read/execute', json=body).json()
    assert first['status'] == 'success' and first['deduped'] is False
    assert second['status'] == 'success' and second['deduped'] is True
    assert second['run_id'] == first['run_id']
    assert len(fake.calls) == 1                  # 同键不翻倍
    with SessionLocalChat() as db:
        n = db.execute(text(
            "SELECT count(*) FROM ad_chat.action_run WHERE actor_login = 't19_user' "
            "AND action_id = 'budget.dashboard.read' AND idempotency_key = 't19-idem-read'"
        )).scalar_one()
    assert n == 1

    # 写动作：管理员 + 确认令牌 + 同键重放，也只调一次
    admin = T19Actor('t19_admin', role='admin')
    tokens(admin.username)
    acting(admin)
    tok = client.post('/api/actions/workorder.update/confirm',
                      json={'params': WO_PARAMS, 'second_ack': True}).json()['confirm_token']
    wbody = {'params': WO_PARAMS, 'confirm_token': tok,
             'idempotency_key': 't19-idem-write'}
    w1 = client.post('/api/actions/workorder.update/execute', json=wbody).json()
    w2 = client.post('/api/actions/workorder.update/execute', json=wbody).json()
    assert w1['status'] == 'success' and w1['deduped'] is False
    assert w2['deduped'] is True and w2['run_id'] == w1['run_id']
    writes = [c for c in fake.calls if 'updateStatus' in c['url']]
    assert len(writes) == 1


def test_timeout_reconciles_and_never_retries_write(client, acting, actions_env, fake, tokens,
                                                    test_actions):
    from app.core.database import SessionLocalChat

    user = T19Actor('t19_timeout', permissions={'search:query'}, is_admin=False)
    tokens(user.username)
    acting(user)
    fake.timeout_on = lambda method, url: method == 'POST'
    tok = client.post('/api/actions/test.write/confirm',
                      json={'params': {'id': 5, 'status': 7}}).json()['confirm_token']
    body = {'params': {'id': 5, 'status': 7}, 'confirm_token': tok,
            'idempotency_key': 't19-timeout-1'}
    r = client.post('/api/actions/test.write/execute', json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['status'] == 'unknown' and out['deduped'] is False
    assert out['reconcile']['performed'] is True
    assert fake.methods == ['POST', 'GET']       # 超时后只对账（GET），不重试写（POST）
    assert fake.methods.count('POST') == 1

    again = client.post('/api/actions/test.write/execute', json=body).json()
    assert again['status'] == 'unknown' and again['deduped'] is True
    assert len(fake.calls) == 2                  # 重放也不再调
    with SessionLocalChat() as db:
        st = db.execute(text(
            "SELECT status FROM ad_chat.action_run WHERE actor_login = 't19_timeout' "
            "AND action_id = 'test.write' AND idempotency_key = 't19-timeout-1'")).scalar_one()
    assert st == 'unknown'
