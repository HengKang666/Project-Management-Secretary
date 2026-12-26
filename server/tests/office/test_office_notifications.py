# -*- coding: utf-8 -*-
"""N-01 验收：通知与主动服务（下发→收件→已读/回执→统计→催办→提醒→回执回话）。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import notifications as N

ADMIN_UID, ADMIN_LOGIN = 998201, 'n01_admin'
ALICE_UID, ALICE_LOGIN = 998202, 'n01_alice'
BOB_UID, BOB_LOGIN = 998203, 'n01_bob'
LEAD_UID, LEAD_LOGIN = 998204, 'n01_lead'
OTHER_UID, OTHER_LOGIN = 998205, 'n01_other'
USERS = (
    (ADMIN_UID, ADMIN_LOGIN, 'admin', '管理员'),
    (ALICE_UID, ALICE_LOGIN, 'user', 'Alice'),
    (BOB_UID, BOB_LOGIN, 'user', 'Bob'),
    (LEAD_UID, LEAD_LOGIN, 'user', '领导'),
    (OTHER_UID, OTHER_LOGIN, 'user', '路人'),
)


class Actor:
    type = 'user'

    def __init__(self, username, user_id, is_admin=False):
        self.username = username
        self.user_id = user_id
        self.display_name = username
        self.role_codes = ['admin' if is_admin else 'user']
        self.permissions = {'search:query'}
        self.role_ids = []
        self.is_admin = is_admin


ADMIN = Actor(ADMIN_LOGIN, ADMIN_UID, True)
ALICE = Actor(ALICE_LOGIN, ALICE_UID)
BOB = Actor(BOB_LOGIN, BOB_UID)
LEAD = Actor(LEAD_LOGIN, LEAD_UID)
OTHER = Actor(OTHER_LOGIN, OTHER_UID)


def _q(sql, **p):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), p).mappings().all()


def _exec(sql, **p):
    with chat_engine.begin() as conn:
        res = conn.execute(text(sql), p)
        return res.scalar() if res.returns_rows else None


def _clean():
    N.ensure()
    with chat_engine.begin() as conn:
        conn.execute(text(
            'TRUNCATE office.notification, office.notification_batch '
            'RESTART IDENTITY CASCADE'))
        conv_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_conversation WHERE creator_login LIKE 'n01_%' "
            "OR id IN (SELECT conversation_id FROM ad_chat.chat_member "
            "WHERE login LIKE 'n01_%')")).all()]
        if conv_ids:
            for tbl in ('chat_task_draft', 'chat_message', 'chat_member'):
                conn.execute(text(
                    'DELETE FROM ad_chat.%s WHERE conversation_id = ANY(:c)' % tbl),
                    {'c': conv_ids})
            conn.execute(text(
                'DELETE FROM ad_chat.chat_conversation WHERE id = ANY(:c)'), {'c': conv_ids})
        conn.execute(text(
            "DELETE FROM ad_chat.chat_task_notice WHERE recipient_login LIKE 'n01_%'"))
        conn.execute(text(
            "DELETE FROM ad_chat.chat_task WHERE creator_login LIKE 'n01_%' "
            "OR owner_login LIKE 'n01_%' OR task_no LIKE 'N01%'"))
        conn.execute(text(
            "DELETE FROM qa.agent_session WHERE user_id BETWEEN 998201 AND 998299"))
        conn.execute(text(
            "DELETE FROM base.app_user WHERE id BETWEEN 998201 AND 998299 "
            "AND username LIKE 'n01_%'"))
        conn.execute(text(
            "DELETE FROM base.audit_log WHERE actor_name LIKE 'n01_%' "
            "OR action LIKE 'notification.%'"))


def _seed_users():
    for uid, login, role, name in USERS:
        _exec(
            "INSERT INTO base.app_user (id, username, display_name, password_hash, status, "
            "role) VALUES (:id, :u, :n, '', 'active', :r) ON CONFLICT DO NOTHING",
            id=uid, u=login, n=name, r=role)


@pytest.fixture(scope='session', autouse=True)
def _office_schema():
    from app.office import init as office_init
    office_init.ensure()
    N.ensure()
    yield


@pytest.fixture(autouse=True)
def clean_data():
    _clean()
    _seed_users()
    yield
    _clean()


@pytest.fixture()
def app():
    from app.core.deps import get_current_actor
    from app.office import api_notifications

    a = FastAPI()
    a.include_router(api_notifications.router, prefix='/api')
    holder = {'actor': ADMIN}
    a.dependency_overrides[get_current_actor] = lambda: holder['actor']
    a.state.holder = holder
    return a


@pytest.fixture()
def client(app):
    return TestClient(app)


def _act(app, actor):
    app.state.holder['actor'] = actor


def _send(client, **kw):
    return client.post('/api/office/notifications/send', json=kw)


def _inbox(client, **params):
    return client.get('/api/office/notifications/inbox', params=params)


def test_send_preview_inbox_read_ack_and_sender_stats(client, app, monkeypatch):
    pushed = []

    async def fake_push(logins, msg):
        pushed.append({'logins': list(logins), 'id': msg.get('id'),
                       'conversation_id': msg.get('conversation_id'),
                       'card_type': (msg.get('card_json') or {}).get('type')})

    monkeypatch.setattr('app.chat.ws.push_message', fake_push)

    pv = client.post('/api/office/notifications/preview',
                     json={'audience': {'kind': 'users',
                                        'logins': [ALICE_LOGIN, BOB_LOGIN, 'n01_ghost']}})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p['total'] == 2 and p['invalid'] == ['n01_ghost']
    assert {x['login'] for x in p['recipients']} == {ALICE_LOGIN, BOB_LOGIN}

    r = _send(client, type='notice', title='N01 通知', body='请按时报送三季度执行情况',
              audience={'kind': 'users', 'logins': [ALICE_LOGIN, BOB_LOGIN]},
              require_ack=True, due_at='2026-12-25T17:00:00+08:00',
              dedupe_key='n01:notice1')
    assert r.status_code == 200, r.text
    out = r.json()
    batch_id = out['batch']['batch_id']
    assert out['reused'] is False
    assert out['batch']['type'] == 'notice'
    assert out['batch']['stats']['total'] == 2
    assert out['batch']['require_ack'] is True
    assert out['chat']['sent'] == 2 and out['chat']['failed'] == 0
    assert len(pushed) == 2
    assert {x['logins'][0] for x in pushed} == {ALICE_LOGIN, BOB_LOGIN}
    assert all(x['card_type'] == 'notification' for x in pushed)

    # 收件人的「我的秘书」私聊里多了一条通知卡
    convs = _q("SELECT id, kind FROM ad_chat.chat_conversation "
               "WHERE creator_login = :l", l=ALICE_LOGIN)
    assert convs and convs[0]['kind'] == 'dm'
    msg = _q("SELECT kind, body, card_json FROM ad_chat.chat_message "
             "WHERE conversation_id = :c ORDER BY id DESC LIMIT 1", c=convs[0]['id'])[0]
    assert msg['kind'] == 'card'
    assert msg['card_json']['type'] == 'notification'
    assert msg['card_json']['title'] == 'N01 通知'
    assert '请按时报送' in msg['body']['text']

    # 收件箱/未读数/详情/已读
    _act(app, ALICE)
    ib = _inbox(client).json()
    assert ib['total'] == 1 and ib['unread'] == 1 and ib['unacked'] == 1
    item = ib['items'][0]
    nid = item['id']
    assert item['type'] == 'notice' and item['require_ack'] is True
    assert item['due_at'] and item['due_at'].startswith('2026-12-25')
    assert client.get('/api/office/notifications/unread-count').json()[
        'unread'] == 1
    assert client.get(f'/api/office/notifications/{nid}').status_code == 200
    rd = client.post(f'/api/office/notifications/{nid}/read')
    assert rd.status_code == 200 and rd.json()['notification']['is_read'] is True
    assert rd.json()['unread'] == 0
    # 已读筛选
    assert _inbox(client, status='unread').json()['total'] == 0
    assert _inbox(client, status='read').json()['total'] == 1

    # 确认收到 → 发起人收到回执结果通知
    ack = client.post(f'/api/office/notifications/{nid}/ack', json={'note': '已收到'})
    assert ack.status_code == 200, ack.text
    aj = ack.json()
    assert aj['notification']['is_acked'] is True and aj['deduped'] is False
    assert aj['notification']['ack_note'] == '已收到'
    assert aj['result_notification'] and aj['result_notification']['notification_id']
    # 已确认后不再是待办
    assert client.get('/api/office/notifications/todo').json()['total'] == 0

    # bob 独立一份，互不可见
    _act(app, BOB)
    assert _inbox(client).json()['total'] == 1
    bob_nid = _inbox(client).json()['items'][0]['id']
    _act(app, ALICE)
    assert client.get(f'/api/office/notifications/{bob_nid}').status_code == 404
    assert client.post(f'/api/office/notifications/{bob_nid}/ack', json={}).status_code == 404

    # 发起人统计
    _act(app, ADMIN)
    st = client.get('/api/office/notifications/sent').json()
    assert st['total'] == 1
    row = st['items'][0]
    assert row['batch_id'] == batch_id
    assert row['stats']['total'] == 2 and row['stats']['read'] == 1
    assert row['stats']['acked'] == 1 and row['stats']['unacked'] == 1
    det = client.get(f'/api/office/notifications/sent/{batch_id}').json()
    assert len(det['recipients']) == 2
    by_login = {x['recipient_login']: x for x in det['recipients']}
    assert by_login[ALICE_LOGIN]['is_acked'] is True
    assert by_login[BOB_LOGIN]['is_acked'] is False
    assert by_login[BOB_LOGIN]['need_ack'] is True
    # admin 的回执结果通知
    admin_ib = _inbox(client).json()
    assert admin_ib['total'] == 1
    res = admin_ib['items'][0]
    assert res['type'] == 'result' and 'Alice' in res['body']
    assert res['target_kind'] == 'notice' and res['target_id'] == batch_id
    # 我发出的列表不包含自动回执结果（是子批次）
    assert client.get('/api/office/notifications/sent').json()['total'] == 1

    # bob 的待办里有这条需回执通知
    _act(app, BOB)
    todo = client.get('/api/office/notifications/todo').json()
    assert todo['total'] == 1 and todo['items'][0]['id'] == bob_nid
    assert todo['items'][0]['overdue'] is False
    # 全部已读
    assert client.post('/api/office/notifications/read-all').json()['unread'] == 0


def test_ack_requires_ack_and_is_idempotent(client, app):
    _act(app, ADMIN)
    r = _send(client, title='N01 仅通知', body='看看就好', recipients=[ALICE_LOGIN],
              dedupe_key='n01:noack')
    assert r.status_code == 200, r.text
    _act(app, ALICE)
    nid = next(x['id'] for x in _inbox(client).json()['items'] if x['title'] == 'N01 仅通知')
    bad = client.post(f'/api/office/notifications/{nid}/ack', json={})
    assert bad.status_code == 400
    assert bad.json()['detail']['code'] == 'NOTIFICATION_ACK_NOT_REQUIRED'

    _act(app, ADMIN)
    r2 = _send(client, title='N01 需回执', body='请确认', recipients=[ALICE_LOGIN],
               require_ack=True, dedupe_key='n01:ackneed')
    assert r2.status_code == 200
    _act(app, ALICE)
    nid2 = next(x['id'] for x in _inbox(client).json()['items'] if x['title'] == 'N01 需回执')
    a1 = client.post(f'/api/office/notifications/{nid2}/ack', json={'note': '第一次'})
    a2 = client.post(f'/api/office/notifications/{nid2}/ack', json={'note': '第二次'})
    assert a1.status_code == 200 and a2.status_code == 200
    assert a1.json()['notification']['ack_at'] == a2.json()['notification']['ack_at']
    assert a2.json()['deduped'] is True and a2.json()['result_notification'] is None
    _act(app, ADMIN)
    results = [x for x in _inbox(client).json()['items'] if x['type'] == 'result']
    assert len(results) == 1


def test_permissions_and_visibility(client, app, monkeypatch):
    _act(app, ADMIN)
    r = _send(client, title='N01 权限测试', body='x', recipients=[ALICE_LOGIN],
              require_ack=True, dedupe_key='n01:perm')
    assert r.status_code == 200
    batch_id = r.json()['batch']['batch_id']

    # 普通收件人：不能下发/预览/催办/看发送批次
    _act(app, ALICE)
    denied = _send(client, title='N01 越权', body='x', recipients=[BOB_LOGIN])
    assert denied.status_code == 403
    assert denied.json()['detail']['code'] == 'NOTIFICATION_SEND_DENIED'
    assert client.post('/api/office/notifications/preview',
                       json={'audience': {'kind': 'users', 'logins': [BOB_LOGIN]}}).status_code == 403
    assert client.post(f'/api/office/notifications/sent/{batch_id}/urge',
                       json={}).status_code == 404
    assert client.get(f'/api/office/notifications/sent/{batch_id}').status_code == 404
    assert client.post('/api/office/notifications/remind/sweep').status_code == 403

    # 别人的收件箱/详情不可见
    _act(app, OTHER)
    assert _inbox(client).json()['total'] == 0
    nid = _q("SELECT id FROM office.notification WHERE batch_id = CAST(:b AS uuid)",
             b=batch_id)[0]['id']
    assert client.get(f'/api/office/notifications/{nid}').status_code == 404
    assert client.post(f'/api/office/notifications/{nid}/read').status_code == 404

    # 领导岗（身份 level>=0）可发
    from app.services import identity
    monkeypatch.setattr(identity, 'who', lambda login: {
        'login': login, 'name': '领导', 'level': 2, 'dept_id': 1,
        'dept_chain': [1], 'roles': ['sgscwb']})
    _act(app, LEAD)
    ok = _send(client, title='N01 领导下发', body='x', recipients=[BOB_LOGIN],
               dedupe_key='n01:lead')
    assert ok.status_code == 200, ok.text

    # 功能码（office.notification.send）也可发
    from app.office import policy
    monkeypatch.setattr(policy, 'function_allowed',
                        lambda actor, code: code == N.SEND_FUNCTION)
    _act(app, ALICE)
    ok2 = _send(client, title='N01 功能码下发', body='x', recipients=[BOB_LOGIN],
                dedupe_key='n01:func')
    assert ok2.status_code == 200, ok2.text

    # 未登录 401
    from app.core.deps import get_current_actor
    saved = app.dependency_overrides.pop(get_current_actor)
    raw = TestClient(app)
    try:
        assert raw.get('/api/office/notifications/inbox').status_code == 401
        assert raw.post('/api/office/notifications/send',
                        json={'title': 'x', 'body': 'x',
                              'recipients': [BOB_LOGIN]}).status_code == 401
    finally:
        app.dependency_overrides[get_current_actor] = saved

    # 空对象/全是无效收件人
    _act(app, ADMIN)
    assert _send(client, title='N01 空对象', body='x').status_code == 400
    assert _send(client, title='N01 无效人', body='x',
                 recipients=['n01_ghost']).status_code == 400


def test_audience_role_dept_and_lookup(client, app, monkeypatch):
    calls = []

    def fake_lookup(kind, **kw):
        calls.append((kind, kw))
        if kind == 'role':
            return [{'login': BOB_LOGIN, 'name': 'Bob'}]
        if kind == 'dept':
            return [{'login': ALICE_LOGIN, 'name': 'Alice'},
                    {'login': BOB_LOGIN, 'name': 'Bob'}]
        if kind == 'all':
            return [{'login': ALICE_LOGIN, 'name': 'Alice'}]
        return []

    monkeypatch.setattr(N, '_business_lookup', fake_lookup)
    from app.services import identity
    monkeypatch.setattr(identity, 'dept_subtree', lambda d: [10, 11])

    _act(app, ADMIN)
    role = client.post('/api/office/notifications/preview',
                       json={'audience': {'kind': 'role', 'roles': ['sgscwb']}})
    assert role.status_code == 200, role.text
    assert role.json()['total'] == 1 and role.json()['recipients'][0]['login'] == BOB_LOGIN
    assert calls[-1] == ('role', {'roles': ['sgscwb']})

    dept = client.post('/api/office/notifications/preview',
                       json={'audience': {'kind': 'dept', 'dept_id': 10,
                                          'include_subtree': True}})
    assert dept.status_code == 200, dept.text
    assert dept.json()['total'] == 2 and dept.json()['invalid'] == []
    assert calls[-1][0] == 'dept' and calls[-1][1]['dept_ids'] == [10, 11]

    allp = client.post('/api/office/notifications/preview',
                       json={'audience': {'kind': 'all'}})
    assert allp.status_code == 200 and allp.json()['total'] == 1

    # 按部门真实下发 → 两人各一条
    r = _send(client, title='N01 部门通知', body='请各所报送',
              audience={'kind': 'dept', 'dept_id': 10, 'include_subtree': True},
              dedupe_key='n01:dept')
    assert r.status_code == 200, r.text
    assert r.json()['batch']['stats']['total'] == 2
    assert r.json()['batch']['audience']['kind'] == 'dept'
    assert r.json()['batch']['audience']['dept_subtree'] == [10, 11]


def test_dedupe_and_urge_rate_limit(client, app):
    _act(app, ADMIN)
    payload = {'title': 'N01 催办测试', 'body': '请报送', 'recipients': [ALICE_LOGIN, BOB_LOGIN],
               'require_ack': True, 'dedupe_key': 'n01:dedupe'}
    r1 = _send(client, **payload)
    r2 = _send(client, **payload)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()['reused'] is False and r2.json()['reused'] is True
    assert r1.json()['batch']['batch_id'] == r2.json()['batch']['batch_id']
    batch_id = r1.json()['batch']['batch_id']
    rows = _q("SELECT count(*) AS n FROM office.notification_batch")
    assert rows[0]['n'] == 1

    # 不传 dedupe_key 也在窗口内自动防重复
    auto = {'title': 'N01 自动去重', 'body': '防刷屏', 'recipients': [ALICE_LOGIN]}
    a = _send(client, **auto).json()
    b = _send(client, **auto).json()
    assert a['batch']['batch_id'] == b['batch']['batch_id'] and b['reused'] is True

    # alice 确认后，催办只找未回执的 bob
    _act(app, ALICE)
    nid = next(x['id'] for x in _inbox(client).json()['items']
               if x['title'] == 'N01 催办测试')
    assert client.post(f'/api/office/notifications/{nid}/ack', json={}).status_code == 200
    _act(app, ADMIN)
    u1 = client.post(f'/api/office/notifications/sent/{batch_id}/urge',
                     json={'scope': 'unacked'})
    assert u1.status_code == 200, u1.text
    u1j = u1.json()
    assert u1j['sent'] == 1 and u1j['skipped'] == 0
    assert u1j['urge_batch_id']
    # 同日再催 → 限频
    u2 = client.post(f'/api/office/notifications/sent/{batch_id}/urge', json={})
    assert u2.status_code == 200
    u2j = u2.json()
    assert u2j['sent'] == 0 and u2j['skipped'] == 1
    assert u2j['skipped_recipients'][0]['reason'] == 'rate_limited'
    assert u2j['urge_batch_id'] is None

    _act(app, BOB)
    urges = [x for x in _inbox(client).json()['items'] if x['type'] == 'urge']
    assert len(urges) == 1 and urges[0]['title'].startswith('催办：')
    assert urges[0]['target_kind'] == 'notice'

    _act(app, ADMIN)
    det = client.get(f'/api/office/notifications/sent/{batch_id}').json()
    assert det['batch']['urge_count'] == 1
    assert det['batch']['last_urged_at']
    assert det['stats']['acked'] == 1 and det['stats']['unacked'] == 1


def test_due_and_overdue_reminders(client, app):
    tz = timezone(timedelta(hours=8))
    _act(app, ADMIN)
    r = _send(client, title='N01 到期提醒测试', body='请报送', recipients=[ALICE_LOGIN, BOB_LOGIN],
              require_ack=True, due_at='2026-12-25T17:00:00+08:00',
              dedupe_key='n01:due')
    assert r.status_code == 200, r.text
    batch_id = r.json()['batch']['batch_id']

    # alice 提前确认，提醒只找 bob
    _act(app, ALICE)
    nid = next(x['id'] for x in _inbox(client).json()['items']
               if x['title'] == 'N01 到期提醒测试')
    assert client.post(f'/api/office/notifications/{nid}/ack', json={}).status_code == 200

    now1 = datetime(2026, 12, 24, 8, 0, tzinfo=tz)          # 到期前一天
    s1 = N.sweep_due(now=now1)
    assert s1['sent'] == 1, s1
    s2 = N.sweep_due(now=now1)                              # 同日再扫 → 限频
    assert s2['sent'] == 0 and s2['skipped'] >= 1
    s3 = N.sweep_due(now=datetime(2026, 12, 25, 9, 30, tzinfo=tz))  # 当天 9:00 后
    assert s3['sent'] == 1, s3
    s4 = N.sweep_due(now=datetime(2026, 12, 26, 8, 0, tzinfo=tz))   # 逾期
    assert s4['sent'] == 1, s4

    _act(app, BOB)
    items = _inbox(client).json()['items']
    reminds = [x for x in items if x['type'] == 'remind']
    assert len(reminds) == 3
    assert all(x['target_kind'] == 'notice' and x['target_id'] == batch_id for x in reminds)
    assert any('逾期' in x['body'] for x in reminds)
    # 提醒不算待回执，待办仍是原通知
    todo = client.get('/api/office/notifications/todo').json()
    assert todo['total'] == 1 and todo['items'][0]['id'] == _q(
        "SELECT id FROM office.notification WHERE recipient_login = :l "
        "AND batch_id = CAST(:b AS uuid)", l=BOB_LOGIN, b=batch_id)[0]['id']

    _act(app, ADMIN)
    det = client.get(f'/api/office/notifications/sent/{batch_id}').json()
    assert det['batch']['remind_count'] == 3


def test_legacy_inbox_and_task_event_hooks(client, app):
    tid = _exec(
        "INSERT INTO ad_chat.chat_task (task_no, title, status, creator_login, creator_name, "
        "owner_login, owner_name, due_at) VALUES ('N01-T1', 'N01 任务', 'pending', "
        "'n01_admin', '管理员', 'n01_alice', 'Alice', now() + interval '1 day') RETURNING id")
    for typ, title, content in (('assign', '任务下发', '请处理'),
                                ('urge', '催办', '请尽快')):
        _exec("INSERT INTO ad_chat.chat_task_notice (recipient_login, notice_type, task_id, "
              "title, content) VALUES (:r, :t, :id, :ti, :c)",
              r=ALICE_LOGIN, t=typ, id=int(tid), ti=title, c=content)
    # 旧通知（receipt 是发给发起人的）
    _exec("INSERT INTO ad_chat.chat_task_notice (recipient_login, notice_type, task_id, "
          "title, content) VALUES (:r, 'receipt', :id, '已回执', 'Alice 已回执')",
          r=ADMIN_LOGIN, id=int(tid))

    _act(app, ALICE)
    leg = client.get('/api/office/notifications/legacy').json()
    assert leg['total'] == 2 and all(x['legacy'] for x in leg['items'])
    by_type = {x['type']: x for x in leg['items']}
    assert by_type['task']['target_kind'] == 'task'
    assert by_type['task']['target_id'] == str(int(tid))
    assert by_type['urge']['title'] == '催办'
    lid = by_type['task']['legacy_id']
    assert client.post(f'/api/office/notifications/legacy/{lid}/read').status_code == 200
    assert next(x for x in client.get('/api/office/notifications/legacy').json()['items']
                if x['legacy_id'] == lid)['is_read'] is True

    # 给现有 task 调用的钩子：assign/urge → 负责人；receipt → 发起人
    r1 = N.notify_task_event(int(tid), 'assign')
    assert r1 and r1['row']['type'] == 'task'
    assert r1['row']['recipient_login'] == ALICE_LOGIN
    assert r1['row']['target_kind'] == 'task' and r1['row']['target_id'] == str(int(tid))
    r2 = N.notify_task_event(int(tid), 'urge', actor_login=ADMIN_LOGIN)
    assert r2 and r2['row']['type'] == 'urge'
    assert r2['row']['recipient_login'] == ALICE_LOGIN
    r3 = N.notify_task_event(int(tid), 'receipt', actor_login=ALICE_LOGIN)
    assert r3 and r3['row']['type'] == 'result'
    assert r3['row']['recipient_login'] == ADMIN_LOGIN
    # 同一事件重放：dedupe 幂等
    r1b = N.notify_task_event(int(tid), 'assign')
    assert r1b and r1b['reused'] is True and r1b['notification_id'] == r1['notification_id']
    # 未知事件
    with pytest.raises(N.NotificationError) as ei:
        N.notify_task_event(int(tid), 'weird')
    assert ei.value.code == 'NOTIFICATION_BAD_EVENT'


def test_notify_result_supervisor_and_helpers(client, app, monkeypatch):
    monkeypatch.setattr(N, 'resolve_supervisor',
                        lambda login: [{'login': ADMIN_LOGIN, 'name': '管理员'}]
                        if login == ALICE_LOGIN else [])
    out = N.notify_supervisor(ALICE_LOGIN, '审批提醒', '请审批', dedupe_key='n01:sup')
    assert len(out) == 1
    row = out[0]['row']
    assert row['type'] == 'approval' and row['recipient_login'] == ADMIN_LOGIN
    assert row['sender_login'] == ALICE_LOGIN
    # 结果回话 + target + 幂等
    r1 = N.notify_result(BOB_LOGIN, '结果回话', '事项已完成', dedupe_key='n01:res',
                         target_kind='case', target_id='CASE-1')
    assert r1['row']['type'] == 'result'
    assert r1['row']['target_kind'] == 'case' and r1['row']['target_id'] == 'CASE-1'
    r2 = N.notify_result(BOB_LOGIN, '结果回话', '事项已完成', dedupe_key='n01:res',
                         target_kind='case', target_id='CASE-1')
    assert r2['reused'] is True and r2['notification_id'] == r1['notification_id']
    # 反馈/预警/事项包装
    f = N.notify_feedback_result(ALICE_LOGIN, '反馈已处理', '已修复', dedupe_key='n01:fb')
    assert f['row']['type'] == 'feedback'
    al = N.notify_alert(ALICE_LOGIN, '预警', '工单超期', dedupe_key='n01:al')
    assert al['row']['type'] == 'alert'
    cs = N.notify_case_update(ALICE_LOGIN, 'CASE-9', '事项结果', '已提交',
                              dedupe_key='n01:cs')
    assert cs['row']['type'] == 'case' and cs['row']['target_id'] == 'CASE-9'

    # CASE 调用：notify_user 指定收件人 + 幂等
    u1 = N.notify_user(ALICE_LOGIN, '事项缺信息', '还差：工单号', type='case',
                       target_kind='case', target_id='CASE-9', dedupe_key='n01:u1')
    u2 = N.notify_user(ALICE_LOGIN, '事项缺信息', '还差：工单号', type='case',
                       target_kind='case', target_id='CASE-9', dedupe_key='n01:u1')
    assert u1['reused'] is False and u2['reused'] is True
    assert u2['notification_id'] == u1['notification_id']
    # 收件人在 inbox 能看到这些
    _act(app, ALICE)
    types = {x['type'] for x in _inbox(client).json()['items']}
    assert {'feedback', 'alert', 'case'} <= types
