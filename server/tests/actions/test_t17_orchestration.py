# -*- coding: utf-8 -*-
"""T17 验收：跨系统编排（预警 → 取数计算 → 草稿/预览 → 确认提交 → 回写）。

跑法： cd server && py -X utf8 -m pytest tests/actions -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

import json
from decimal import Decimal

import pytest
from sqlalchemy import text

COUNTY = 4
YEAR = '2026'
ALERT = {
    'alert_id': 'ALERT-T17-001', 'title': '高新区供电中心预算执行偏慢',
    'countyCompanyId': COUNTY, 'year': YEAR,
    'fromStationId': 1001, 'toStationId': 1002, 'amount': '1234.56',
    'reason': '预警 T17：预算执行均衡调剂',
}


def _ok(data=None, msg='操作成功'):
    return 200, json.dumps({'code': 0, 'ok': True, 'msg': msg, 'data': data},
                           ensure_ascii=False)


class FakeSuizhou:
    """mock 预算调剂接口（context / preview / submit / pageQuery / get）。"""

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
        self.submit_calls = 0
        self.fail_preview = ''

    def _items(self, form):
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
        return items, incoming

    def _receipt(self, form):
        req = form.get('requestId')
        if req in self.by_request:
            return self.by_request[req]
        rid = 88 + len(self.receipts)
        items, _ = self._items(form)
        receipt = {'id': rid, 'countyCompanyId': COUNTY, 'year': YEAR, 'requestId': req,
                   'reason': form.get('reason'), 'operatorId': 9903,
                   'operatorName': '编排经办人', 'operatorRole': 'xgscwb',
                   'createTime': '2026-12-14T21:00:00', 'revision': 4, 'items': items}
        self.receipts[rid] = receipt
        self.by_request[req] = receipt
        return receipt

    def __call__(self, method, url, *, params=None, token='', timeout=10.0):
        tail = url.split('/budgetAdjustment/')[-1]
        form = dict(params or {})
        self.calls.append((method, tail))
        if tail == 'context':
            return _ok(self.context)
        if tail == 'preview':
            if self.fail_preview:
                return 200, json.dumps({'code': 10001, 'ok': False,
                                        'msg': self.fail_preview}, ensure_ascii=False)
            items, incoming = self._items(form)
            return _ok({'context': self.context, 'reason': str(form.get('reason') or '').strip(),
                        'transferAmount': str(incoming), 'items': items})
        if tail == 'submit':
            self.submit_calls += 1
            return _ok(self._receipt(form))
        if tail == 'pageQuery':
            return _ok({'pageNum': 1, 'pageSize': 100, 'total': len(self.receipts),
                        'pages': 1, 'list': list(self.receipts.values())})
        if tail == 'get':
            return _ok(self.receipts[int(form.get('id') or 0)])
        raise AssertionError('unexpected suizhou call: %s %s' % (method, url))


@pytest.fixture()
def fake(monkeypatch):
    from app.actions import executor

    f = FakeSuizhou()
    monkeypatch.setattr(executor, '_http', f)
    return f


class AdminActor:
    type = 'user'

    def __init__(self):
        self.username = 't17_admin'
        self.display_name = '编排管理员'
        self.permissions = {'search:query', 'system:config'}
        self.is_admin = True
        self.user_id = 9903


@pytest.fixture()
def admin(api, acting):
    a = AdminActor()
    acting(a)
    return a


@pytest.fixture()
def token(admin):
    from app.chat import suizhou_token

    suizhou_token.save(admin.username, 't17-token')
    yield
    suizhou_token.invalidate(admin.username)


@pytest.fixture(autouse=True)
def _clean_t17(actions_env):
    from app.actions import orchestration
    from app.core.database import SessionLocal, SessionLocalChat

    orchestration.ensure_schema()

    def wipe():
        with SessionLocalChat.begin() as db:
            db.execute(text("DELETE FROM ad_chat.chat_orch_run WHERE actor_login LIKE 't17_%'"))
            db.execute(text("DELETE FROM ad_chat.chat_action_draft "
                            "WHERE actor_login LIKE 't17_%'"))
            db.execute(text("DELETE FROM ad_chat.chat_conversation "
                            "WHERE name LIKE 'T17%'"))
            db.execute(text("DELETE FROM ad_chat.chat_task WHERE owner_login LIKE 't17_%'"))
            db.execute(text("DELETE FROM ad_chat.action_run WHERE actor_login LIKE 't17_%'"))
        with SessionLocal.begin() as db:
            db.execute(text("DELETE FROM audit_log WHERE action LIKE 'action.orch.%' "
                            "OR (action LIKE 'action.budget.adjustment.%' "
                            "AND actor_name LIKE 't17_%')"))

    wipe()
    yield
    wipe()


def _group(login: str) -> int:
    from app.core.database import SessionLocalChat

    with SessionLocalChat.begin() as db:
        cid = db.execute(text(
            "INSERT INTO ad_chat.chat_conversation (kind, name, creator_login) "
            "VALUES ('group', 'T17编排群', :l) RETURNING id"), {'l': login}).scalar()
        db.execute(text(
            "INSERT INTO ad_chat.chat_member (conversation_id, login, name, role) "
            "VALUES (:c, :l, :n, 'owner')"), {'c': int(cid), 'l': login, 'n': '编排管理员'})
    return int(cid)


def _task(actor) -> int:
    from app.chat import task_store

    task = task_store.create_task({'login': actor.username, 'name': actor.display_name},
                                  title='T17 预警转预算调剂', owner_login=actor.username)
    return int(task['id'])


def _start(client, *, task_id=None, conversation_id=None, alert=None, auto_draft=True):
    body = {'kind': 'alert_budget_adjustment', 'alert': alert or ALERT,
            'auto_draft': auto_draft}
    if task_id:
        body['task_id'] = task_id
    if conversation_id:
        body['conversation_id'] = conversation_id
    return client.post('/api/actions/orchestrations', json=body)


def test_alert_to_draft_fetch_and_preview_amount_match(client, admin, token, fake):
    from app.core.database import SessionLocal

    task_id, conv_id = _task(admin), _group(admin.username)
    r = _start(client, task_id=task_id, conversation_id=conv_id)
    assert r.status_code == 201, r.text
    run = r.json()
    assert run['status'] == 'waiting_confirm' and run['current_step'] == 2
    assert [s['status'] for s in run['steps']] == ['done', 'done', 'pending']
    res = run['result']
    plan = res['plan']
    # 取数正确：wf 干跑得到可调出额 = budget - occupied
    assert plan['from']['budgetAmount'] == '600000.00'
    assert plan['from']['availableAmount'] == '600000.00' and plan['from']['occupiedAmount'] == '0.00'
    assert plan['to']['budgetAmount'] == '400000.00'
    assert plan['amount'] == '1234.56'
    assert plan['wf'] == {'rows': 2, 'computed': 2, 'dry': True}
    assert plan['items'] == [{'powerStationId': 1001, 'delta': '-1234.56'},
                            {'powerStationId': 1002, 'delta': '1234.56'}]
    # 金额与预览逐字一致
    preview = res['preview']
    assert preview['transferAmount'] == res['transfer_amount'] == res['card']['transfer_amount'] == '1234.56'
    by = {it['powerStationId']: it for it in preview['items']}
    assert by[1001]['beforeAmount'] == '600000.00' and by[1001]['afterAmount'] == '598765.44'
    assert by[1002]['beforeAmount'] == '400000.00' and by[1002]['afterAmount'] == '401234.56'
    assert fake.submit_calls == 0                    # 写业务前停下等待确认
    with SessionLocal() as db:
        actions = [r[0] for r in db.execute(text(
            "SELECT action FROM audit_log WHERE action LIKE 'action.orch.alert_budget.%' "
            "AND actor_name = 't17_admin' ORDER BY id")).all()]
    assert actions == ['action.orch.alert_budget.step1', 'action.orch.alert_budget.step2']


def test_stepwise_confirm_each_step(client, admin, token, fake):
    task_id, conv_id = _task(admin), _group(admin.username)
    run = _start(client, task_id=task_id, conversation_id=conv_id, auto_draft=False).json()
    assert run['status'] == 'pending' and run['current_step'] == 0
    assert fake.calls == []

    r1 = client.post('/api/actions/orchestrations/%d/confirm' % run['run_id']).json()
    assert r1['status'] == 'waiting_confirm' and r1['current_step'] == 1
    assert [s['status'] for s in r1['steps']] == ['done', 'pending', 'pending']
    assert not r1['result'].get('draft_id')
    r2 = client.post('/api/actions/orchestrations/%d/confirm' % run['run_id']).json()
    assert r2['current_step'] == 2 and r2['result'].get('draft_id')
    assert fake.submit_calls == 0
    r3 = client.post('/api/actions/orchestrations/%d/confirm' % run['run_id']).json()
    assert r3['status'] == 'completed' and r3['current_step'] == 3
    assert fake.submit_calls == 1


def test_cancel_midway_no_side_effect_audited(client, admin, token, fake):
    from app.core.database import SessionLocal, SessionLocalChat

    task_id, conv_id = _task(admin), _group(admin.username)
    run = _start(client, task_id=task_id, conversation_id=conv_id).json()
    draft_id = run['result']['draft_id']
    r = client.post('/api/actions/orchestrations/%d/cancel' % run['run_id'])
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['status'] == 'cancelled'
    assert out['steps'][2]['status'] == 'cancelled'
    assert fake.submit_calls == 0                    # 后续步骤 0 调用
    with SessionLocalChat() as db:
        dstatus = db.execute(text('SELECT status FROM ad_chat.chat_action_draft WHERE id = :i'),
                             {'i': draft_id}).scalar()
    assert dstatus == 'cancelled'
    again = client.post('/api/actions/orchestrations/%d/confirm' % run['run_id'])
    assert again.status_code == 409 and again.json()['detail']['code'] == 'ORCH_CANCELLED'
    assert fake.submit_calls == 0
    with SessionLocal() as db:
        rows = db.execute(text(
            "SELECT action, result FROM audit_log WHERE action LIKE 'action.orch.alert_budget.%' "
            "ORDER BY id")).mappings().all()
    actions = [x['action'] for x in rows]
    assert 'action.orch.alert_budget.step1' in actions
    assert 'action.orch.alert_budget.step2' in actions
    assert 'action.orch.alert_budget.cancel' in actions
    assert 'action.orch.alert_budget.step3' not in actions


def test_step2_failure_skips_step3_writes_completed_one_step_receipt(client, admin, token, fake):
    from app.core.database import SessionLocal, SessionLocalChat

    fake.fail_preview = '预算版本已变化，请刷新后重新预览和提交'
    task_id, conv_id = _task(admin), _group(admin.username)
    r = _start(client, task_id=task_id, conversation_id=conv_id)
    assert r.status_code == 201, r.text
    run = r.json()
    assert run['status'] == 'failed' and run['current_step'] == 1
    assert [s['status'] for s in run['steps']] == ['done', 'failed', 'skipped']
    assert '预算版本已变化' in run['error']
    assert fake.submit_calls == 0                    # 第 3 步 0 调用
    with SessionLocalChat() as db:
        receipts = db.execute(text(
            'SELECT text FROM ad_chat.chat_task_receipt WHERE task_id = :t'),
            {'t': task_id}).mappings().all()
        drafts_count = db.execute(text(
            "SELECT count(*) FROM ad_chat.chat_action_draft WHERE actor_login = 't17_admin'"
        )).scalar_one()
    assert len(receipts) == 1
    assert '已完成 1 步' in receipts[0]['text'], receipts[0]['text']
    assert '第 2 步' in receipts[0]['text']
    assert drafts_count == 0
    with SessionLocal() as db:
        rows = db.execute(text(
            "SELECT action, result FROM audit_log WHERE action LIKE 'action.orch.alert_budget.%' "
            "ORDER BY id")).mappings().all()
    assert [x['action'] for x in rows] == ['action.orch.alert_budget.step1',
                                          'action.orch.alert_budget.step2']
    assert rows[1]['result'] == 'failed'


def test_full_chain_success_receipt_and_group_message_without_amount(client, admin, token, fake):
    from app.core.database import SessionLocalChat

    task_id, conv_id = _task(admin), _group(admin.username)
    run = _start(client, task_id=task_id, conversation_id=conv_id).json()
    r = client.post('/api/actions/orchestrations/%d/confirm' % run['run_id'])
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['status'] == 'completed' and out['current_step'] == 3
    assert [s['status'] for s in out['steps']] == ['done', 'done', 'done']
    assert out['result']['receipt_id'] == '88'
    assert fake.submit_calls == 1
    with SessionLocalChat() as db:
        receipts = db.execute(text(
            'SELECT text FROM ad_chat.chat_task_receipt WHERE task_id = :t'),
            {'t': task_id}).mappings().all()
        task_status = db.execute(text('SELECT status FROM ad_chat.chat_task WHERE id = :t'),
                                 {'t': task_id}).scalar()
        msgs = db.execute(text(
            'SELECT body, sender_login, sender_kind FROM ad_chat.chat_message '
            'WHERE conversation_id = :c ORDER BY id'), {'c': conv_id}).mappings().all()
    assert len(receipts) == 1
    assert '88' in receipts[0]['text']
    assert task_status == 'closed'
    assert len(msgs) == 1
    body = msgs[0]['body']
    if isinstance(body, dict):
        body = body.get('text') or ''
    assert msgs[0]['sender_login'] == 'secretary' and msgs[0]['sender_kind'] == 'bot'
    assert '金额明细只在任务卡里' in body
    for bad in ('1234.56', '600000.00', '400000.00', '1000000.00', '598765.44', '401234.56'):
        assert bad not in body
    assert not any(ch.isdigit() for ch in body)


def test_repeat_same_alert_is_idempotent(client, admin, token, fake):
    task_id, conv_id = _task(admin), _group(admin.username)
    first = _start(client, task_id=task_id, conversation_id=conv_id).json()
    second = _start(client, task_id=task_id, conversation_id=conv_id)
    assert second.status_code == 200
    s = second.json()
    assert s['created'] is False and s['run_id'] == first['run_id']
    assert s['result']['draft_id'] == first['result']['draft_id']


def test_default_is_strict_stepwise_each_confirm_advances_one(client, admin, token, fake):
    """W153：默认（不传 auto_draft）严格逐步确认，创建后停在 step1，确认一次只推进一步。"""
    task_id, conv_id = _task(admin), _group(admin.username)
    r = client.post('/api/actions/orchestrations', json={
        'kind': 'alert_budget_adjustment', 'alert': ALERT,
        'task_id': task_id, 'conversation_id': conv_id})
    assert r.status_code == 201, r.text
    run = r.json()
    assert run['status'] == 'pending' and run['current_step'] == 0
    assert [s['status'] for s in run['steps']] == ['pending', 'pending', 'pending']
    assert fake.calls == []                          # 一步都没自动跑

    r1 = client.post('/api/actions/orchestrations/%d/confirm' % run['run_id']).json()
    assert r1['status'] == 'waiting_confirm' and r1['current_step'] == 1
    assert [s['status'] for s in r1['steps']] == ['done', 'pending', 'pending']
    r2 = client.post('/api/actions/orchestrations/%d/confirm' % run['run_id']).json()
    assert r2['current_step'] == 2 and [s['status'] for s in r2['steps']] == ['done', 'done', 'pending']
    assert fake.submit_calls == 0
    r3 = client.post('/api/actions/orchestrations/%d/confirm' % run['run_id']).json()
    assert r3['status'] == 'completed' and r3['current_step'] == 3
    assert fake.submit_calls == 1
