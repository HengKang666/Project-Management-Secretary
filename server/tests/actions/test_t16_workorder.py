# -*- coding: utf-8 -*-
"""T16 验收：L2 写操作（工单改状态）——必须确认、不可撤销、幂等、超时回读对账、可读错误。

跑法： cd server && py -X utf8 -m pytest tests/actions -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import text

WO_ID = 101


def _ok(data=None, msg='操作成功'):
    return 200, json.dumps({'code': 0, 'ok': True, 'msg': msg, 'data': data},
                           ensure_ascii=False)


class FakeWorkOrder:
    """mock 工单接口：POST /power/workOrder/get 与 /updateStatus（参数在 query string）。"""

    def __init__(self):
        self.calls = []
        self.orders = {WO_ID: {'id': WO_ID, 'projectName': '三河村1台区改造', 'workStatus': 7}}
        self.update_count = 0
        self.timeout_mode = None          # None | saved | lost
        self.fail_msg = ''

    @staticmethod
    def _q(url, params):
        if params:
            return dict(params)
        out = {}
        for k, v in parse_qs(urlparse(url).query).items():
            out[k] = v[0]
        return out

    def __call__(self, method, url, *, params=None, token='', timeout=10.0):
        tail = url.split('/power/workOrder/')[-1].split('?')[0]
        q = self._q(url, params)
        self.calls.append((method, tail, q))
        if tail == 'get':
            order = self.orders.get(int(q.get('id') or 0))
            if not order:
                return 200, json.dumps({'code': 30002, 'ok': False, 'msg': '工单不存在'},
                                       ensure_ascii=False)
            return _ok(order)
        if tail == 'updateStatus':
            self.update_count += 1
            target = int(q.get('workStatus'))
            if self.fail_msg:
                return 200, json.dumps({'code': 10001, 'ok': False, 'msg': self.fail_msg},
                                       ensure_ascii=False)
            if self.timeout_mode in ('saved', 'lost'):
                if self.timeout_mode == 'saved':
                    self.orders[WO_ID]['workStatus'] = target
                raise httpx.ReadTimeout('simulated timeout')
            self.orders[WO_ID]['workStatus'] = target
            return _ok(None)
        raise AssertionError('unexpected call: %s %s' % (method, url))


@pytest.fixture()
def fake(monkeypatch):
    from app.actions import executor

    f = FakeWorkOrder()
    monkeypatch.setattr(executor, '_http', f)
    return f


class AdminActor:
    type = 'user'

    def __init__(self):
        self.username = 't16_admin'
        self.display_name = '管理员'
        self.permissions = {'search:query', 'system:config'}
        self.is_admin = True
        self.user_id = 9902


@pytest.fixture()
def admin(api, acting):
    a = AdminActor()
    acting(a)
    return a


@pytest.fixture()
def token(admin):
    from app.chat import suizhou_token

    suizhou_token.save(admin.username, 't16-token')
    yield
    suizhou_token.invalidate(admin.username)


@pytest.fixture(autouse=True)
def _clean_t16(actions_env):
    from app.actions import drafts
    from app.core.database import SessionLocal, SessionLocalChat

    drafts.ensure_schema()

    def wipe():
        with SessionLocalChat.begin() as db:
            db.execute(text("DELETE FROM ad_chat.chat_action_draft "
                            "WHERE actor_login LIKE 't16_%'"))
            db.execute(text("DELETE FROM ad_chat.action_run "
                            "WHERE actor_login LIKE 't16_%'"))
        with SessionLocal.begin() as db:
            db.execute(text("DELETE FROM audit_log WHERE action LIKE 'action.workOrder.%'"))

    wipe()
    yield
    wipe()


PARAMS = {'id': WO_ID, 'workStatus': 10}


def _draft(client, params=None):
    return client.post('/api/actions/drafts', json={
        'action_id': 'workorder.update', 'params': params or PARAMS})


def test_workorder_actions_registered():
    from app.actions import registry

    defs = {d.action_id: d for d in registry.all_defs()}
    upd = defs['workorder.update']
    assert upd.http == {'method': 'POST', 'path': '/api/power/workOrder/updateStatus',
                        'params_in': 'query'}
    assert upd.risk == 'L2' and upd.need_confirm is True
    assert upd.permission == 'search:query'          # ACT-01：去掉 L2 仅管理员，功能码+工具策略+业务权限
    assert upd.audit_code == 'action.workOrder.update'
    assert upd.params_schema['properties']['workStatus']['enum'] == [3, 6, 7, 10]
    get = defs['workorder.get']
    assert get.risk == 'L0' and get.http['params_in'] == 'query'


def test_unconfirmed_direct_execute_409_no_business_call(client, admin, token, fake):
    r = client.post('/api/actions/workorder.update/execute', json={'params': PARAMS})
    assert r.status_code == 409, r.text
    assert r.json()['detail']['code'] == 'CONFIRM_REQUIRED'
    assert fake.update_count == 0 and fake.calls == []


def test_draft_card_irreversible_and_before_after(client, admin, token, fake):
    r = _draft(client)
    assert r.status_code == 201, r.text
    d = r.json()
    card = d['card']
    assert card['action_id'] == 'workorder.update'
    assert card['work_order_id'] == WO_ID
    assert card['before_status'] == 7 and '待验收' in card['before_status_text']
    assert card['after_status'] == 10 and card['after_status_text'] == '验收完成'
    assert card['reversible'] is False
    assert '不可撤销' in card['reversible_text']
    assert fake.update_count == 0                      # 出草稿只读回读，不写
    assert [c[1] for c in fake.calls] == ['get']


def test_confirm_calls_update_once_audits_one(client, admin, token, fake):
    from app.core.database import SessionLocal

    d = _draft(client).json()
    r = client.post('/api/actions/drafts/%d/confirm' % d['draft_id'],
                    json={'second_ack': True})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['status'] == 'submitted'
    assert fake.update_count == 1
    assert fake.orders[WO_ID]['workStatus'] == 10
    with SessionLocal() as db:
        rows = db.execute(text(
            "SELECT action, actor_name, detail, result FROM audit_log "
            "WHERE action = 'action.workOrder.update' AND actor_name = 't16_admin' "
            "ORDER BY id")).mappings().all()
    assert len(rows) == 1, rows
    detail = rows[0]['detail']
    assert detail['params'] == PARAMS
    assert detail['result_summary']
    assert detail['idempotency_key'] == d['request_id']
    assert rows[0]['result'] == 'success' and rows[0]['actor_name'] == 't16_admin'


def test_replay_same_idempotency_key_does_not_call_again(client, admin, token, fake):
    from app.actions import executor
    from app.core.database import SessionLocal

    d = _draft(client).json()
    first = client.post('/api/actions/drafts/%d/confirm' % d['draft_id'],
                        json={'second_ack': True}).json()
    assert fake.update_count == 1
    tok = client.post('/api/actions/workorder.update/confirm',
                      json={'params': PARAMS, 'second_ack': True}).json()['confirm_token']
    body = {'params': PARAMS, 'confirm_token': tok, 'idempotency_key': d['request_id']}
    r1 = client.post('/api/actions/workorder.update/execute', json=body).json()
    r2 = client.post('/api/actions/workorder.update/execute', json=body).json()
    assert r1['status'] == 'success' and r1['deduped'] is True
    assert r2['run_id'] == r1['run_id']
    assert fake.update_count == 1                      # 幂等键重放不再调业务写
    # 草稿再确认也不重复调
    again = client.post('/api/actions/drafts/%d/confirm' % d['draft_id'],
                        json={'second_ack': True}).json()
    assert again.get('already_submitted') is True
    assert fake.update_count == 1
    assert first['status'] == 'submitted'


def test_timeout_unknown_then_readback_reconciles(client, admin, token, fake):
    from app.core.database import SessionLocalChat

    fake.timeout_mode = 'saved'                        # 业务已生效，响应超时
    d = _draft(client).json()
    out = client.post('/api/actions/drafts/%d/confirm' % d['draft_id'],
                      json={'second_ack': True}).json()
    assert out['status'] == 'submitted'                # 回读对账成功后回填
    rec = out['reconcile']
    assert rec['performed'] is True and rec['found'] is True and rec['ok'] is True
    assert rec['checked'] == 'workorder.get' and rec['current_status'] == 10
    assert fake.update_count == 1                      # 写只发生 1 次，没有重试
    # ACT-01 构成变化：出草稿回读 1 次 + 确认前状态关 1 次 + 执行前状态关 1 次 + 写 1 次 + 对账回读 1 次
    assert [c[1] for c in fake.calls] == ['get', 'get', 'get', 'updateStatus', 'get']
    with SessionLocalChat() as db:
        st = db.execute(text(
            "SELECT status FROM ad_chat.action_run WHERE action_id = 'workorder.update' "
            "AND actor_login = 't16_admin' ORDER BY id DESC LIMIT 1")).scalar()
    assert st == 'unknown'                             # 执行账本落 unknown


def test_timeout_without_effect_stays_unknown(client, admin, token, fake):
    fake.timeout_mode = 'lost'
    d = _draft(client).json()
    out = client.post('/api/actions/drafts/%d/confirm' % d['draft_id'],
                      json={'second_ack': True}).json()
    assert out['status'] == 'unknown'
    assert out['reconcile']['ok'] is False
    assert fake.update_count == 1


def test_business_failure_is_readable_not_exception(client, admin, token, fake):
    fake.fail_msg = '工单不存在'
    d = _draft(client).json()
    r = client.post('/api/actions/drafts/%d/confirm' % d['draft_id'],
                    json={'second_ack': True})
    assert r.status_code == 422, r.text
    detail = r.json()['detail']
    assert detail['code'] == 'ACTION_FAILED'
    assert '工单不存在' in detail['message']
    for bad in ('Traceback', 'Exception', 'java.', 'org.'):
        assert bad not in json.dumps(detail, ensure_ascii=False)
    got = client.get('/api/actions/drafts/%d' % d['draft_id']).json()
    assert got['status'] == 'failed' and '工单不存在' in got['error']


def test_unconfirmed_write_call_sites_empty_and_tool_blocked(client, admin, token, fake):
    roots = [Path(r'D:\秘书智能体\server\app\actions'),
             Path(r'D:\秘书智能体\server\app\agent'),
             Path(r'D:\秘书智能体\server\app\chat')]
    for root in roots:
        for path in root.glob('*.py'):
            src = path.read_text(encoding='utf-8')
            if path.name != 'registry.py':
                assert 'workOrder/updateStatus' not in src, path
            for node in ast.walk(ast.parse(src)):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                        and node.func.attr == 'execute' and len(node.args) >= 3 \
                        and isinstance(node.args[2], ast.Constant) \
                        and node.args[2].value == 'workorder.update':
                    raise AssertionError('literal workOrder.update execute call in %s' % path)

    from agents.tool import ToolContext

    import asyncio

    from app.agent import tools
    from app.agent.tools import Ctx

    c = Ctx(user_id=1, session_id='t16', out_dir='t16', actor=admin)
    tctx = ToolContext(context=c, tool_name='call_action', tool_call_id='t16-call',
                       tool_arguments='{}')
    raw = asyncio.run(tools.call_action.on_invoke_tool(tctx, json.dumps(
        {'action_id': 'workorder.update', 'params': PARAMS})))
    out = json.loads(raw)
    assert out['ok'] is False and out['error'] == 'CONFIRM_REQUIRED'
    assert fake.update_count == 0


def test_workorder_update_timeout_180_and_slow_note():
    """W158：N+1 修复前给 L2 写 180 秒超时；对外返回带“可能需 1-2 分钟”提示，但不暴露 timeout_s。"""
    from app.actions import registry

    d = registry.get('workorder.update')
    assert d.timeout_s == 180.0
    pub = registry.public(d)
    assert 'timeout_s' not in pub
    assert '1-2 分钟' in pub['title']
    assert '1-2 分钟' in pub.get('note', '')

