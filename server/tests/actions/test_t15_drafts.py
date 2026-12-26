# -*- coding: utf-8 -*-
"""T15 验收：L1 预算调剂草稿（preview → 人确认才 submit、24h 过期、超时 /get 对账、确认卡金额逐字一致）。

跑法： cd server && py -X utf8 -m pytest tests/actions -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

import ast
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text

COUNTY = 4
YEAR = '2026'


def _ok(data, code=0, msg='操作成功'):
    return 200, json.dumps({'code': code, 'ok': True, 'msg': msg, 'data': data},
                           ensure_ascii=False)


class FakeSuizhou:
    """mock 预算调剂业务接口：context / preview / submit / get / pageQuery。"""

    def __init__(self):
        self.calls = []
        self.stations = [
            {'resultId': 101, 'powerStationId': 1001, 'powerStationName': '甲供电所',
             'budgetAmount': '600000.00', 'occupiedAmount': '0.00', 'availableAmount': '600000.00'},
            {'resultId': 102, 'powerStationId': 1002, 'powerStationName': '乙供电所',
             'budgetAmount': '400000.00', 'occupiedAmount': '0.00', 'availableAmount': '400000.00'},
        ]
        self.context = {'allocationId': 11, 'countyCompanyId': COUNTY, 'year': YEAR,
                        'revision': 3, 'totalBudget': '1000000.00', 'stations': self.stations}
        self.receipts = {}
        self.by_request = {}
        self.submit_mode = 'ok'          # ok | timeout_saved | timeout_lost
        self.submit_calls = 0

    def _receipt(self, form: dict, rid: int) -> dict:
        items = []
        for ch in form.get('items') or []:
            st = next(s for s in self.stations if s['powerStationId'] == ch['powerStationId'])
            before = Decimal(st['budgetAmount'])
            delta = Decimal(str(ch['delta']))
            items.append({'powerStationId': ch['powerStationId'],
                          'powerStationName': st['powerStationName'],
                          'beforeAmount': str(before), 'delta': str(ch['delta']),
                          'afterAmount': str(before + delta),
                          'occupiedAmount': st['occupiedAmount']})
        return {'id': rid, 'countyCompanyId': COUNTY, 'year': YEAR,
                'requestId': form.get('requestId'), 'reason': form.get('reason'),
                'operatorId': 9901, 'operatorName': '测试用户', 'operatorRole': 'xgscwb',
                'createTime': '2026-12-14T20:00:00', 'revision': 4, 'items': items}

    def _save(self, form: dict) -> dict:
        req = form.get('requestId')
        if req in self.by_request:
            return self.by_request[req]
        rid = 88 + len(self.receipts)
        receipt = self._receipt(form, rid)
        self.receipts[rid] = receipt
        self.by_request[req] = receipt
        return receipt

    def _preview(self, form: dict) -> dict:
        items, incoming = [], Decimal('0')
        for ch in form.get('items') or []:
            st = next(s for s in self.stations if s['powerStationId'] == ch['powerStationId'])
            before = Decimal(st['budgetAmount'])
            delta = Decimal(str(ch['delta']))
            if delta > 0:
                incoming += delta
            items.append({'powerStationId': ch['powerStationId'],
                          'powerStationName': st['powerStationName'],
                          'beforeAmount': str(before), 'delta': str(ch['delta']),
                          'afterAmount': str(before + delta),
                          'occupiedAmount': st['occupiedAmount']})
        return {'context': self.context, 'reason': str(form.get('reason') or '').strip(),
                'transferAmount': str(incoming), 'items': items}

    def __call__(self, method, url, *, params=None, token='', timeout=10.0):
        tail = url.split('/budgetAdjustment/')[-1]
        form = dict(params or {})
        self.calls.append((method, tail, form))
        if tail == 'context':
            return _ok(self.context)
        if tail == 'preview':
            return _ok(self._preview(form))
        if tail == 'submit':
            self.submit_calls += 1
            if self.submit_mode == 'timeout_saved':
                self._save(form)              # 服务端其实落库了，只是响应超时
                raise httpx.ReadTimeout('simulated submit timeout')
            if self.submit_mode == 'timeout_lost':
                raise httpx.ReadTimeout('simulated submit timeout')
            return _ok(self._save(form))
        if tail == 'pageQuery':
            return _ok({'pageNum': 1, 'pageSize': 100, 'total': len(self.receipts),
                        'pages': 1, 'list': list(self.receipts.values())})
        if tail == 'get':
            rid = int(form.get('id') or 0)
            if rid not in self.receipts:
                return 200, json.dumps({'code': 30002, 'ok': False,
                                        'msg': '左翻右翻，数据竟然找不到了~'}, ensure_ascii=False)
            return _ok(self.receipts[rid])
        raise AssertionError('unexpected suizhou call: %s %s' % (method, url))


def _form(reason='三季度预算调剂'):
    return {'countyCompanyId': COUNTY, 'year': YEAR, 'reason': reason,
            'items': [{'powerStationId': 1001, 'delta': '-1234.56'},
                      {'powerStationId': 1002, 'delta': '1234.56'}]}


@pytest.fixture()
def suizhou(monkeypatch):
    from app.actions import executor

    fake = FakeSuizhou()
    monkeypatch.setattr(executor, '_http', fake)
    return fake


@pytest.fixture()
def token(actor):
    from app.chat import suizhou_token

    suizhou_token.save(actor.username, 't15-test-token')
    yield
    suizhou_token.invalidate(actor.username)


@pytest.fixture(autouse=True)
def _clean_t15(actions_env):
    from app.actions import drafts
    from app.core.database import SessionLocal, SessionLocalChat

    drafts.ensure_schema()

    def wipe():
        with SessionLocalChat.begin() as db:
            db.execute(text("DELETE FROM ad_chat.chat_action_draft "
                            "WHERE actor_login LIKE 't13_%'"))
            db.execute(text("DELETE FROM ad_chat.chat_task WHERE owner_login LIKE 't13_%'"))
            db.execute(text("DELETE FROM ad_chat.action_run "
                            "WHERE actor_login LIKE 't13_%' AND action_id LIKE 'budget.adjustment.%'"))
        with SessionLocal.begin() as db:
            db.execute(text("DELETE FROM audit_log WHERE action LIKE 'action.budget.adjustment.%'"))

    wipe()
    yield
    wipe()


def _create_draft(client, task_id=None, params=None):
    body = {'action_id': 'budget.adjustment.submit', 'params': params or _form()}
    if task_id:
        body['task_id'] = int(task_id)
    return client.post('/api/actions/drafts', json=body)


def test_budget_adjustment_actions_registered():
    from app.actions import registry

    defs = {d.action_id: d for d in registry.all_defs()}
    for aid in ('budget.adjustment.context', 'budget.adjustment.preview',
                'budget.adjustment.submit', 'budget.adjustment.get', 'budget.adjustment.page'):
        assert aid in defs, aid
    sub = defs['budget.adjustment.submit']
    assert sub.http == {'method': 'POST', 'path': '/api/powerCompany/budgetAdjustment/submit'}
    assert sub.risk == 'L1' and sub.need_confirm is True
    assert sub.audit_code == 'action.budget.adjustment.submit'
    props = sub.params_schema['properties']
    assert props['items']['type'] == 'array'
    assert props['items']['items']['properties']['delta']['type'] == 'string'
    assert 'requestId' in props and 'expectedRevision' in props


def test_create_draft_previews_without_submit(client, api, actor, suizhou, token):
    r = _create_draft(client)
    assert r.status_code == 201, r.text
    d = r.json()
    assert d['created'] is True and d['status'] == 'pending'
    assert d['action_id'] == 'budget.adjustment.submit'
    assert suizhou.submit_calls == 0                      # 只预览，没提交
    tails = [c[1] for c in suizhou.calls]
    assert tails == ['context', 'preview']
    card = d['card']
    assert card['county_company_id'] == COUNTY and card['year'] == YEAR
    assert card['county_name']
    assert card['transfer_amount'] == d['preview']['transferAmount'] == '1234.56'
    assert [x['powerStationName'] for x in card['out']] == ['甲供电所']
    assert [x['powerStationName'] for x in card['in']] == ['乙供电所']
    assert card['reversible'] is False and '不可撤销' in card['reversible_text']
    assert d['payload']['requestId'] and len(d['payload']['requestId']) >= 16
    assert d['expires_in_hours'] == 24


def test_card_transfer_amount_matches_preview_verbatim(client, api, suizhou, token):
    params = _form()
    params['items'] = [{'powerStationId': 1001, 'delta': '-9876.54'},
                       {'powerStationId': 1002, 'delta': '9876.54'}]
    d = _create_draft(client, params=params).json()
    assert d['card']['transfer_amount'] == d['preview']['transferAmount'] == '9876.54'
    assert [it['delta'] for it in d['card']['items']] == ['-9876.54', '9876.54']
    assert [it['beforeAmount'] for it in d['card']['items']] == ['600000.00', '400000.00']
    assert [it['afterAmount'] for it in d['card']['items']] == ['590123.46', '409876.54']


def test_confirm_calls_submit_once_and_writes_task_receipt(client, api, actor, suizhou, token):
    from app.chat import task_store
    from app.core.database import SessionLocalChat

    me = {'login': actor.username, 'name': actor.username}
    task = task_store.create_task(me, title='预算调剂测试单', owner_login=actor.username)
    d = _create_draft(client, task_id=task['id']).json()
    assert suizhou.submit_calls == 0
    r = client.post('/api/actions/drafts/%d/confirm' % d['draft_id'],
                    json={'second_ack': True})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['status'] == 'submitted'
    assert out['receipt_id'] == '88'
    assert out['result']['id'] == 88
    assert suizhou.submit_calls == 1
    assert out['task_receipt']['ok'] is True

    with SessionLocalChat() as db:
        row = db.execute(text(
            'SELECT text, files FROM ad_chat.chat_task_receipt WHERE task_id = :t '
            'ORDER BY id DESC LIMIT 1'), {'t': task['id']}).mappings().first()
        status = db.execute(text('SELECT status FROM ad_chat.chat_task WHERE id = :t'),
                            {'t': task['id']}).scalar()
    assert row is not None and '88' in row['text'], row
    assert status == 'closed'

    again = client.post('/api/actions/drafts/%d/confirm' % d['draft_id'],
                        json={'second_ack': True})
    assert again.status_code == 200
    assert again.json().get('already_submitted') is True
    assert suizhou.submit_calls == 1                      # 幂等：不再调 submit


def test_high_risk_confirm_requires_second_ack(client, api, actor, suizhou, token):
    d = _create_draft(client).json()
    r = client.post('/api/actions/drafts/%d/confirm' % d['draft_id'])
    assert r.status_code == 409, r.text
    assert r.json()['detail']['code'] == 'SECOND_CONFIRM_REQUIRED'
    assert suizhou.submit_calls == 0                      # 不签发/不消费令牌，也不调 submit
    got = client.get('/api/actions/drafts/%d' % d['draft_id']).json()
    assert got['status'] == 'pending'


def test_draft_expires_after_24h_and_cannot_confirm(client, api, suizhou, token):
    from app.core.database import SessionLocalChat

    d = _create_draft(client).json()
    with SessionLocalChat.begin() as db:
        db.execute(text("UPDATE ad_chat.chat_action_draft SET expires_at = "
                        "now() - interval '1 hour' WHERE id = :i"), {'i': d['draft_id']})
    r = client.post('/api/actions/drafts/%d/confirm' % d['draft_id'])
    assert r.status_code == 410, r.text
    assert r.json()['detail']['code'] == 'DRAFT_EXPIRED'
    assert suizhou.submit_calls == 0
    got = client.get('/api/actions/drafts/%d' % d['draft_id']).json()
    assert got['status'] == 'expired'


def test_submit_timeout_reconciles_via_get_without_resubmit(client, api, actor, suizhou, token):
    from app.actions import store
    from app.core.database import SessionLocalChat

    suizhou.submit_mode = 'timeout_saved'                 # 服务端已落库、响应超时
    d = _create_draft(client).json()
    r = client.post('/api/actions/drafts/%d/confirm' % d['draft_id'],
                    json={'second_ack': True})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['status'] == 'submitted'                   # 对账查到了单据 → 回填为已提交
    assert out['receipt_id'] == '88'
    assert out['reconcile']['found'] is True and out['reconcile']['ok'] is True
    assert out['reconcile']['checked'] == 'budget.adjustment.get'
    tails = [c[1] for c in suizhou.calls]
    assert tails.count('submit') == 1                     # 同幂等键只发 1 次 POST
    assert tails.count('pageQuery') == 1 and tails.count('get') == 1
    with SessionLocalChat() as db:
        row = db.execute(text(
            "SELECT status FROM ad_chat.action_run WHERE action_id = "
            "'budget.adjustment.submit' AND actor_login = :l ORDER BY id DESC LIMIT 1"),
            {'l': actor.username}).mappings().first()
    assert row is not None and row['status'] == 'unknown'  # 执行账本落 unknown


def test_submit_timeout_without_record_stays_unknown(client, api, suizhou, token):
    suizhou.submit_mode = 'timeout_lost'
    d = _create_draft(client).json()
    out = client.post('/api/actions/drafts/%d/confirm' % d['draft_id'],
                      json={'second_ack': True}).json()
    assert out['status'] == 'unknown'
    assert out['reconcile']['found'] is False
    assert sum(1 for c in suizhou.calls if c[1] == 'submit') == 1


def test_agent_tool_creates_draft_with_preview_without_submit(client, api, actor, suizhou, token):
    """聊天侧：模型只能出草稿（action_draft_create），拿不到确认令牌、不会提交。"""
    import asyncio

    from agents.tool import ToolContext

    from app.agent import tools
    from app.agent.tools import Ctx

    c = Ctx(user_id=1, session_id='t15', out_dir='t15', actor=actor)
    tctx = ToolContext(context=c, tool_name='action_draft_create', tool_call_id='t15-tool',
                       tool_arguments='{}')
    raw = asyncio.run(tools.action_draft_create.on_invoke_tool(tctx, json.dumps(
        {'action_id': 'budget.adjustment.submit', 'params': _form()})))
    out = json.loads(raw)
    assert out['ok'] is True and out['draft_id'] > 0
    assert out['card']['transfer_amount'] == out['preview']['transferAmount'] == '1234.56'
    assert out['card']['reversible'] is False
    assert suizhou.submit_calls == 0


def test_unconfirmed_submit_paths_are_empty(client, api, actor, suizhou, token):
    """代码断言：executor 调 'budget.adjustment.submit' 的调用点只在 drafts.py；工具直调缺令牌被拒。"""
    from app.agent import tools
    from agents.tool import ToolContext
    from app.agent.tools import Ctx
    import asyncio

    roots = [Path(r'D:\秘书智能体\server\app\actions'),
             Path(r'D:\秘书智能体\server\app\agent'),
             Path(r'D:\秘书智能体\server\app\chat')]
    literal_submit_calls = []
    for root in roots:
        for path in root.glob('*.py'):
            src = path.read_text(encoding='utf-8')
            if path.name != 'registry.py':
                assert 'budgetAdjustment/submit' not in src, path
            for node in ast.walk(ast.parse(src)):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                        and node.func.attr == 'execute' and len(node.args) >= 3 \
                        and isinstance(node.args[2], ast.Constant) \
                        and node.args[2].value == 'budget.adjustment.submit':
                    literal_submit_calls.append(path.name)
    assert literal_submit_calls == [], literal_submit_calls

    # drafts.py 里 executor.execute(..., row['action_id'], ...) 只出现在 confirm_draft 里
    drafts_src = Path(r'D:\秘书智能体\server\app\actions\drafts.py').read_text(encoding='utf-8')
    tree = ast.parse(drafts_src)
    owners = []

    def walk_fn(node, fn_name=None):
        for child in ast.iter_child_nodes(node):
            name = fn_name
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = child.name
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute) \
                    and child.func.attr == 'execute' and len(child.args) >= 3 \
                    and isinstance(child.args[2], ast.Subscript) \
                    and isinstance(child.args[2].slice, ast.Constant) \
                    and child.args[2].slice.value == 'action_id':
                owners.append(name)
            walk_fn(child, name)

    walk_fn(tree)
    assert owners == ['confirm_draft'], owners

    c = Ctx(user_id=1, session_id='t15', out_dir='t15', actor=actor)
    tctx = ToolContext(context=c, tool_name='call_action', tool_call_id='t15-call',
                       tool_arguments='{}')
    params = dict(_form())
    params.update({'expectedRevision': 3, 'requestId': 'chat-' + 'a' * 32})
    raw = asyncio.run(tools.call_action.on_invoke_tool(tctx, json.dumps(
        {'action_id': 'budget.adjustment.submit', 'params': params})))
    out = json.loads(raw)
    assert out['ok'] is False and out['error'] == 'CONFIRM_REQUIRED'
    assert suizhou.submit_calls == 0
