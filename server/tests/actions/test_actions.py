# -*- coding: utf-8 -*-
"""T13 验收：业务动作注册表 + 执行器骨架。

覆盖：未注册 404、权限 403、need_confirm 409、同幂等键不翻倍、超时 unknown+对账不重试、
审计 action.* 含参数与返回摘要、列表不出内部字段、重复注册拒绝。
跑法： cd server && py -X utf8 -m pytest tests/actions -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import text


def _reply(data=None, code=0, ok=True, msg='操作成功'):
    return 200, json.dumps({'code': code, 'ok': ok, 'msg': msg, 'data': data},
                           ensure_ascii=False)


def _token(actor):
    from app.chat import suizhou_token

    suizhou_token.save(actor.username, 't13-test-token')


def test_unregistered_action_404(client, actions_env, actor):
    r = client.post('/api/actions/not.registered/execute', json={'params': {}})
    assert r.status_code == 404, r.text
    assert r.json()['detail']['code'] == 'ACTION_NOT_FOUND'


def test_permission_forbidden_403_and_no_business_call(client, actions_env, actor, test_actions,
                                                        monkeypatch):
    from app.actions import executor

    calls = []
    monkeypatch.setattr(executor, '_http', lambda *a, **k: calls.append((a, k)) or _reply({}))
    r = client.post('/api/actions/test.admin/execute', json={'params': {}})
    assert r.status_code == 403, r.text
    assert r.json()['detail']['code'] == 'ACTION_FORBIDDEN'
    assert calls == []


def test_need_confirm_requires_token(client, actions_env, actor, test_actions, monkeypatch):
    from app.actions import executor

    _token(actor)
    calls = []
    monkeypatch.setattr(executor, '_http', lambda *a, **k: calls.append(a[0]) or _reply({'ok': 1}))

    r = client.post('/api/actions/test.write/execute',
                    json={'params': {'id': 5, 'status': 7}, 'idempotency_key': 'k-confirm'})
    assert r.status_code == 409, r.text
    assert r.json()['detail']['code'] == 'CONFIRM_REQUIRED'

    c = client.post('/api/actions/test.write/confirm', json={'params': {'id': 5, 'status': 7}})
    assert c.status_code == 200, c.text
    tok = c.json()['confirm_token']

    bad = client.post('/api/actions/test.write/execute',
                      json={'params': {'id': 6, 'status': 7}, 'confirm_token': tok,
                            'idempotency_key': 'k-bad'})
    assert bad.status_code == 409
    assert bad.json()['detail']['code'] == 'CONFIRM_INVALID'

    ok = client.post('/api/actions/test.write/execute',
                     json={'params': {'id': 5, 'status': 7}, 'confirm_token': tok,
                           'idempotency_key': 'k-confirm'})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body['status'] == 'success' and body['deduped'] is False
    assert calls == ['POST']


def test_idempotent_replay_returns_first_result(client, actions_env, actor, test_actions,
                                                 monkeypatch):
    from app.actions import executor
    from app.core.database import SessionLocalChat

    _token(actor)
    calls = []

    def fake(method, url, *, params=None, token='', timeout=10.0):
        calls.append((method, url, dict(params or {})))
        return _reply({'year': 2026, 'summary': {'budgetAmount': '27500000.00'}})

    monkeypatch.setattr(executor, '_http', fake)
    first = client.post('/api/actions/test.read/execute',
                        json={'params': {'year': 2026}, 'idempotency_key': 'idem-1'}).json()
    second = client.post('/api/actions/test.read/execute',
                         json={'params': {'year': 2026}, 'idempotency_key': 'idem-1'}).json()
    assert first['status'] == 'success' and first['deduped'] is False
    assert second['status'] == 'success' and second['deduped'] is True
    assert second['run_id'] == first['run_id']
    assert second['data'] == first['data']
    assert len(calls) == 1                              # 真实调用不翻倍
    with SessionLocalChat() as db:
        n = db.execute(text(
            "SELECT count(*) FROM ad_chat.action_run WHERE action_id = 'test.read' "
            "AND idempotency_key = 'idem-1'")).scalar_one()
    assert n == 1


def test_timeout_marks_unknown_and_reconciles_without_retry(client, actions_env, actor,
                                                            test_actions, monkeypatch):
    from app.actions import executor, store

    _token(actor)
    calls = []

    def fake(method, url, *, params=None, token='', timeout=10.0):
        calls.append((method, url, dict(params or {})))
        if method == 'POST':
            raise httpx.ReadTimeout('simulated timeout')
        return _reply({'id': 5, 'status': 10})

    monkeypatch.setattr(executor, '_http', fake)
    tok = client.post('/api/actions/test.write/confirm',
                      json={'params': {'id': 5}}).json()['confirm_token']
    body = {'params': {'id': 5}, 'confirm_token': tok, 'idempotency_key': 'k-timeout'}
    r = client.post('/api/actions/test.write/execute', json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['status'] == 'unknown'
    assert out['deduped'] is False
    assert out['reconcile']['performed'] is True and out['reconcile']['ok'] is True
    assert [c[0] for c in calls] == ['POST', 'GET']     # 只重查，不重试原写请求
    assert sum(1 for c in calls if c[0] == 'POST') == 1
    row = store.find_by_key(actor.username, 'test.write', 'k-timeout')
    assert row['status'] == 'unknown' and row['reconcile']['ok'] is True

    again = client.post('/api/actions/test.write/execute', json=body).json()
    assert again['status'] == 'unknown' and again['deduped'] is True
    assert len(calls) == 2                              # 幂等重放也不重新调


def test_audit_row_written_with_params_and_summary(client, actions_env, actor, test_actions,
                                                   monkeypatch):
    from app.actions import executor
    from app.core.database import SessionLocal

    _token(actor)
    monkeypatch.setattr(executor, '_http',
                        lambda *a, **k: _reply({'year': 2026, 'summary': {'budgetAmount': '123'}}))

    def count():
        with SessionLocal() as db:
            return int(db.execute(text(
                "SELECT count(*) FROM audit_log WHERE action = 'action.test.read'")).scalar_one())

    before = count()
    r = client.post('/api/actions/test.read/execute', json={'params': {'year': 2026}})
    assert r.status_code == 200 and r.json()['status'] == 'success'
    assert count() == before + 1
    with SessionLocal() as db:
        row = db.execute(text(
            "SELECT action, actor_name, resource_type, detail, result FROM audit_log "
            "WHERE action = 'action.test.read' ORDER BY id DESC LIMIT 1")).mappings().first()
    assert row['actor_name'] == actor.username and row['resource_type'] == 'action'
    detail = row['detail']
    assert detail['params'] == {'year': 2026}
    assert 'budgetAmount' in detail['result_summary']
    assert row['result'] == 'success'


def test_list_actions_hides_internal_fields(client, actions_env, test_actions):
    r = client.get('/api/actions')
    assert r.status_code == 200, r.text
    items = {x['action_id']: x for x in r.json()['items']}
    assert 'budget.dashboard.read' in items
    assert 'test.read' in items
    for x in items.values():
        for hidden in ('http', 'reconcile', 'timeout_s'):
            assert hidden not in x, (hidden, x)
        assert isinstance(x['need_confirm'], bool)
        assert x['audit_code'].startswith('action.')


def test_duplicate_registration_rejected(actions_env, test_actions):
    from app.actions import registry

    with pytest.raises(registry.RegistryError):
        registry.register(registry.ActionDef(
            action_id='test.read', title='重复', system='suizhou',
            http={'method': 'GET', 'path': '/x'}, params_schema={'type': 'object'},
            risk='L0', need_confirm=False, idempotency='k', permission='search:query',
            audit_code='action.test.dup'))
