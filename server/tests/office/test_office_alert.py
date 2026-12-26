# -*- coding: utf-8 -*-
"""DATA-02 预警验收：扫描/dry-run/去重/只私聊不群发/解释/定时/权限。"""
from __future__ import annotations

import datetime as dt
import json

import pytest

import _data02 as H
from app.office import jobs as office_jobs


@pytest.fixture
def env(monkeypatch):
    e = H.setup(monkeypatch)
    try:
        yield e
    finally:
        H.teardown()


def test_alert_scan_dry_run_dedupe_private_dm_and_explain(env):
    doc_id = H.make_kb_doc()
    H.seed_rule(
        'T_DATA02_A_BUDGET',
        {'all': [{'ref': 'metric:T_DATA02_BUDGET', 'op': '>', 'value': 100,
                  'query': {'period': '2026'}}]},
        kind='alert', threshold={'value': 100}, severity='critical',
        message_template='T_DATA02_A_BUDGET 预算 {actual} 超阈值 {threshold}',
        suggestion='检查预算', basis_doc_id=doc_id, basis_clause='第5条',
        trigger={'mode': 'metric', 'owner_login': 'sz010',
                 'metric_params': {'period': '2026'}, 'object': '2026',
                 'schedule': 'manual'})
    holder = {'actor': H.actor_admin('data02_admin')}
    client = H.admin_client(holder)
    today = dt.datetime.now().astimezone().date().isoformat()
    expected_key = 'alert:T_DATA02_A_BUDGET:2026:%s' % today

    # dry-run 默认：只返回命中，不落待办/通知/私聊
    r = client.post('/api/office/admin/alerts/scan', json={})
    assert r.status_code == 200, r.text
    dry = r.json()
    assert dry['dry_run'] is True and dry['hits'] == 1 and dry['created'] == 0
    it = dry['items'][0]
    assert it['rule_code'] == 'T_DATA02_A_BUDGET' and it['rule_version'] == 1
    assert it['actual'] == 150 and it['threshold'] == 100
    assert it['severity'] == 'critical' and it['owner_login'] == 'sz010'
    assert it['object'] == '2026' and it['dedupe_key'] == expected_key
    assert it['basis']['doc_name'] == 'T-DATA02-制度.txt'
    assert int(H.q("SELECT count(*) FROM ad_chat.chat_task "
                   "WHERE dedupe_key LIKE 'alert:T_DATA02_%'")[0][0]) == 0
    assert int(H.q("SELECT count(*) FROM ad_chat.chat_task_notice n JOIN ad_chat.chat_task t "
                   "ON t.id = n.task_id WHERE t.dedupe_key LIKE 'alert:T_DATA02_%'")[0][0]) == 0
    assert int(H.q("SELECT count(*) FROM ad_chat.chat_message "
                   "WHERE body::text LIKE '%T_DATA02_%'")[0][0]) == 0

    # 同版本重复扫描结果一致
    dry2 = client.post('/api/office/admin/alerts/scan', json={'dry_run': True}).json()
    assert dry2['items'] == dry['items']
    # 不传 body 也默认 dry-run
    nob = client.post('/api/office/admin/alerts/scan')
    assert nob.status_code == 200 and nob.json()['dry_run'] is True

    # 非 dry-run：落个人待办 + 依据事件 + 私聊
    r = client.post('/api/office/admin/alerts/scan', json={'dry_run': False})
    assert r.status_code == 200, r.text
    real = r.json()
    assert real['dry_run'] is False and real['hits'] == 1 and real['created'] == 1
    task_id = real['items'][0]['task_id']
    assert task_id
    task = H.q("SELECT owner_login, dedupe_key, title, priority, status FROM ad_chat.chat_task "
               "WHERE id = :i", i=task_id)[0]
    assert task[0] == 'sz010' and task[1] == expected_key
    assert 'T_DATA02_A_BUDGET' in task[2] and task[3] == 'high' and task[4] == 'pending'
    ev = H.q("SELECT payload FROM ad_chat.chat_task_event WHERE task_id = :i "
             "AND action = 'note' AND payload->>'kind' = 'office_alert_explain' "
             "ORDER BY id DESC LIMIT 1", i=task_id)
    assert ev
    evp = ev[0][0]
    assert evp['rule_code'] == 'T_DATA02_A_BUDGET' and evp['rule_version'] == 1
    assert evp['actual'] == 150 and evp['threshold'] == 100
    assert evp['basis']['doc_name'] == 'T-DATA02-制度.txt'
    assert evp['severity'] == 'critical' and evp['suggestion'] == '检查预算'

    # 只私聊不群发
    msgs = H.q("SELECT c.kind FROM ad_chat.chat_message m "
               "JOIN ad_chat.chat_conversation c ON c.id = m.conversation_id "
               "WHERE m.body->>'text' LIKE '%T_DATA02_A_BUDGET%'")
    assert len(msgs) >= 1 and all(x[0] == 'dm' for x in msgs)
    assert int(H.q("SELECT count(*) FROM ad_chat.chat_message m "
                   "JOIN ad_chat.chat_conversation c ON c.id = m.conversation_id "
                   "WHERE c.kind = 'group' AND m.body::text LIKE '%T_DATA02_%'")[0][0]) == 0
    dm_before = len(msgs)

    # 同日同对象第二次扫描：不重复建待办、不重复私聊
    r = client.post('/api/office/admin/alerts/scan', json={'dry_run': False})
    again = r.json()
    assert again['hits'] == 1 and again['created'] == 0 and again['skipped'] == 1
    assert again['items'][0]['duplicate'] is True and again['items'][0]['task_id'] == task_id
    assert int(H.q("SELECT count(*) FROM ad_chat.chat_task "
                   "WHERE dedupe_key LIKE 'alert:T_DATA02_%'")[0][0]) == 1
    assert len(H.q("SELECT id FROM ad_chat.chat_message "
                   "WHERE body::text LIKE '%T_DATA02_%'")) == dm_before

    # 解释接口（负责人/管理员）；列表只看自己
    uholder = {'actor': H.actor_sz()}
    uclient = H.user_client(uholder)
    r = uclient.get('/api/office/alerts/%d/explain' % task_id)
    assert r.status_code == 200, r.text
    ex = r.json()
    assert ex['rule_code'] == 'T_DATA02_A_BUDGET' and ex['rule_version'] == 1
    assert ex['actual'] == 150 and ex['threshold'] == 100
    assert ex['severity'] == 'critical' and ex['suggestion'] == '检查预算'
    assert ex['basis']['doc_name'] == 'T-DATA02-制度.txt'
    assert ex['basis']['clause'] == '第5条'
    assert ex['missing_explanation'] is False
    uholder['actor'] = H.actor_county()
    assert uclient.get('/api/office/alerts/%d/explain' % task_id).status_code == 403
    uholder['actor'] = H.actor_admin('data02_admin')
    assert uclient.get('/api/office/alerts/%d/explain' % task_id).status_code == 200
    assert uclient.get('/api/office/alerts/999999/explain').status_code == 404

    uholder['actor'] = H.actor_sz()
    r = uclient.get('/api/office/alerts')
    assert r.status_code == 200, r.text
    lst = r.json()
    assert lst['total'] == 1 and len(lst['items']) == 1 and lst['alerts'] == lst['items']
    item = lst['items'][0]
    assert item['id'] == task_id and item['rule_code'] == 'T_DATA02_A_BUDGET'
    assert item['rule_version'] == 1 and item['actual'] == 150
    assert item['threshold'] == 100 and item['status'] == 'pending'
    assert item['severity'] == 'critical' and item['priority'] == 'high'
    uholder['actor'] = H.actor_county()
    assert uclient.get('/api/office/alerts').json()['total'] == 0


def test_alert_dataset_mode_scope_and_trigger_filters(env):
    base_trigger = {
        'mode': 'dataset', 'dataset_code': 'T_DATA02_ORDERS', 'owners': ['sz010'],
        'object_field': 'id', 'fields': ['id', 'budget', 'status'], 'schedule': 'manual',
        'row_limit': 100,
    }
    H.seed_rule(
        'T_DATA02_A_DS',
        {'all': [{'field': 'budget', 'op': '>', 'value': 40},
                 {'field': 'status', 'op': '=', 'value': '7'}]},
        kind='alert', threshold={'budget': 40}, severity='warn',
        message_template='T_DATA02_A_DS 对象预算 {actual} 超阈值 {threshold}',
        trigger=base_trigger)
    H.seed_rule(
        'T_DATA02_A_SCOPE',
        {'all': [{'field': 'id', 'op': '>', 'value': 0}]},
        kind='alert', trigger={**base_trigger, 'owners': ['sz010']})
    H.seed_rule(
        'T_DATA02_A_SCOPE_CT',
        {'all': [{'field': 'id', 'op': '>', 'value': 0}]},
        kind='alert', trigger={**base_trigger, 'owners': ['xgsyjb003']})
    H.seed_rule(
        'T_DATA02_A_FILTER',
        {'all': [{'field': 'budget', 'op': '>', 'value': 40}]},
        kind='alert', threshold={'budget': 40},
        trigger={**base_trigger, 'filters': [{'field': 'status', 'op': '=', 'value': '3'}]})

    client = H.admin_client({'actor': H.actor_admin('data02_admin')})

    r = client.post('/api/office/admin/alerts/scan',
                    json={'dry_run': True, 'rule_code': 'T_DATA02_A_DS'})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['evaluated'] == 7 and out['hits'] == 2, out
    assert {x['object'] for x in out['items']} == {'13', '14'}
    for x in out['items']:
        assert x['actual'] == 100 and x['threshold'] == 40
        assert x['owner_login'] == 'sz010'

    # 数据范围：所账号 7 行、县账号 8 行（县 2 的行不会出现）
    sz = client.post('/api/office/admin/alerts/scan',
                     json={'dry_run': True, 'rule_code': 'T_DATA02_A_SCOPE'}).json()
    assert sz['evaluated'] == 7 and sz['hits'] == 7
    assert {x['object'] for x in sz['items']} == {'1', '2', '3', '4', '5', '13', '14'}
    ct = client.post('/api/office/admin/alerts/scan',
                     json={'dry_run': True, 'rule_code': 'T_DATA02_A_SCOPE_CT'}).json()
    assert ct['evaluated'] == 10 and ct['hits'] == 10
    assert {x['object'] for x in ct['items']} == {
        '1', '2', '3', '4', '5', '6', '7', '8', '13', '14'}

    # trigger.filters 生效：所内 status=3 的行只有 id 4/5，其中只有 id5 预算>40
    flt = client.post('/api/office/admin/alerts/scan',
                      json={'dry_run': True, 'rule_code': 'T_DATA02_A_FILTER'}).json()
    assert flt['evaluated'] == 2 and flt['hits'] == 1
    assert flt['items'][0]['object'] == '5' and flt['items'][0]['actual'] == 50

    # 非 dry-run 落两条待办；同日再扫不重复
    real = client.post('/api/office/admin/alerts/scan',
                       json={'dry_run': False, 'rule_code': 'T_DATA02_A_DS'}).json()
    assert real['created'] == 2 and real['skipped'] == 0
    again = client.post('/api/office/admin/alerts/scan',
                        json={'dry_run': False, 'rule_code': 'T_DATA02_A_DS'}).json()
    assert again['created'] == 0 and again['skipped'] == 2 and again['hits'] == 2
    assert int(H.q("SELECT count(*) FROM ad_chat.chat_task "
                   "WHERE dedupe_key LIKE 'alert:T_DATA02_A_DS:%'")[0][0]) == 2
    msgs = H.q("SELECT count(*) FROM ad_chat.chat_message "
               "WHERE body->>'text' LIKE '%T_DATA02_A_DS%'")[0][0]
    assert int(msgs) == 2


def test_jobs_tick_schedule_manual_skip_and_dedupe(env):
    H.seed_rule(
        'T_DATA02_A_TICK_HOURLY',
        {'all': [{'ref': 'metric:T_DATA02_BUDGET', 'op': '>', 'value': 100,
                  'query': {'period': '2026'}}]},
        kind='alert', threshold={'value': 100}, severity='warn',
        message_template='T_DATA02_A_TICK_HOURLY 预算 {actual} 超阈值 {threshold}',
        trigger={'mode': 'metric', 'owner_login': 'sz010', 'object': '2026',
                 'metric_params': {'period': '2026'}, 'schedule': 'hourly'})
    H.seed_rule(
        'T_DATA02_A_TICK_MANUAL',
        {'all': [{'ref': 'metric:T_DATA02_BUDGET', 'op': '>', 'value': 100,
                  'query': {'period': '2026'}}]},
        kind='alert', threshold={'value': 100},
        trigger={'mode': 'metric', 'owner_login': 'sz010', 'object': '2026',
                 'metric_params': {'period': '2026'}, 'schedule': 'manual'})
    H.reset_schedule_state()
    t0 = dt.datetime(2026, 12, 22, 10, 0, tzinfo=dt.timezone(dt.timedelta(hours=8)))

    res = office_jobs.tick(now=t0)
    assert res['scanned_rules'] == 1 and res['hits'] == 1 and res['created'] == 1, res
    assert res['skipped_rules'] == ['T_DATA02_A_TICK_MANUAL']
    assert int(H.q("SELECT count(*) FROM ad_chat.chat_task "
                   "WHERE dedupe_key = 'alert:T_DATA02_A_TICK_HOURLY:2026:2026-12-22'"
                   )[0][0]) == 1
    assert int(H.q("SELECT count(*) FROM ad_chat.chat_task "
                   "WHERE dedupe_key LIKE 'alert:T_DATA02_A_TICK_MANUAL%'")[0][0]) == 0

    # 未到调度周期（10 分钟后）不重复扫描
    res2 = office_jobs.tick(now=t0 + dt.timedelta(minutes=10))
    assert res2['scanned_rules'] == 0 and res2['hits'] == 0 and res2['created'] == 0

    # 到周期再扫：命中但同日同对象去重，不再建待办/私聊
    msgs_before = int(H.q("SELECT count(*) FROM ad_chat.chat_message "
                          "WHERE body->>'text' LIKE '%T_DATA02_A_TICK_HOURLY%'")[0][0])
    res3 = office_jobs.tick(now=t0 + dt.timedelta(hours=2))
    assert res3['scanned_rules'] == 1 and res3['hits'] == 1 and res3['created'] == 0
    assert res3['items'][0]['duplicate'] is True
    assert int(H.q("SELECT count(*) FROM ad_chat.chat_task "
                   "WHERE dedupe_key LIKE 'alert:T_DATA02_A_TICK_HOURLY%'")[0][0]) == 1
    msgs_after = int(H.q("SELECT count(*) FROM ad_chat.chat_message "
                         "WHERE body->>'text' LIKE '%T_DATA02_A_TICK_HOURLY%'")[0][0])
    assert msgs_after == msgs_before

    # schedule=manual 的规则不会被 tick 扫；管理端手动扫描仍可跑
    client = H.admin_client({'actor': H.actor_admin('data02_admin')})
    manual = client.post('/api/office/admin/alerts/scan',
                         json={'dry_run': True, 'rule_code': 'T_DATA02_A_TICK_MANUAL'}).json()
    assert manual['hits'] == 1 and manual['created'] == 0


def test_jobs_tick_no_rules_not_configured(env):
    res = office_jobs.tick(now=dt.datetime.now().astimezone())
    assert res['status'] == 'not_configured' and res['hits'] == 0
    assert int(H.q("SELECT count(*) FROM ad_chat.chat_task "
                   "WHERE dedupe_key LIKE 'alert:T_DATA02_%'")[0][0]) == 0


def test_alert_permissions(env):
    H.seed_rule(
        'T_DATA02_A_PERM',
        {'all': [{'ref': 'metric:T_DATA02_BUDGET', 'op': '>', 'value': 100,
                  'query': {'period': '2026'}}]},
        kind='alert', trigger={'mode': 'metric', 'owner_login': 'sz010', 'object': '2026',
                               'metric_params': {'period': '2026'}, 'schedule': 'manual'})

    # 管理扫描需 office.admin.config
    sz_admin = H.admin_client({'actor': H.actor_sz()})
    r = sz_admin.post('/api/office/admin/alerts/scan', json={'dry_run': True})
    assert r.status_code == 403 and r.json()['detail']['code'] == 'FUNCTION_FORBIDDEN'
    r = sz_admin.get('/api/office/admin/rules')
    assert r.status_code == 403

    # 用户侧预警列表需 office.module.alert（显式 false 即拒）
    H.exec_sql("INSERT INTO office.function_grant (role_code, function_code, allowed, updated_by) "
               "VALUES ('no_alert', 'office.module.alert', false, 'data02_test') "
               "ON CONFLICT (role_code, function_code) DO UPDATE SET allowed = false, "
               "updated_by = 'data02_test'")
    holder = {'actor': H.FakeActor('xgsyjb003', role_codes=('user', 'no_alert'),
                                   is_admin=False, user_id=102)}
    uclient = H.user_client(holder)
    r = uclient.get('/api/office/alerts')
    assert r.status_code == 403 and r.json()['detail']['code'] == 'FUNCTION_FORBIDDEN'
    # 解释接口按负责人/管理员，不要求 module.alert；他人 403、本人 404（没有该预警）
    assert uclient.get('/api/office/alerts/999999/explain').status_code == 404
