# -*- coding: utf-8 -*-
"""N-02 验收：通知直派任务 + 任务回执/催办/撤回接通知 + 启动 ensure + tick 提醒。"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.database import chat_engine
from app.office import notifications as N

ADMIN_UID, ADMIN_LOGIN = 998301, 'n02_admin'
ALICE_UID, ALICE_LOGIN = 998302, 'n02_alice'
BOB_UID, BOB_LOGIN = 998303, 'n02_bob'
OTHER_UID, OTHER_LOGIN = 998304, 'n02_other'
USERS = (
    (ADMIN_UID, ADMIN_LOGIN, 'admin', '管理员'),
    (ALICE_UID, ALICE_LOGIN, 'user', 'Alice'),
    (BOB_UID, BOB_LOGIN, 'user', 'Bob'),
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
        conn.execute(text(
            "DELETE FROM ad_chat.chat_task_notice WHERE recipient_login LIKE 'n02_%' "
            "OR task_id IN (SELECT id FROM ad_chat.chat_task WHERE creator_login LIKE 'n02_%' "
            "OR owner_login LIKE 'n02_%' OR title LIKE 'N02%')"))
        conn.execute(text(
            "DELETE FROM ad_chat.chat_task WHERE creator_login LIKE 'n02_%' "
            "OR owner_login LIKE 'n02_%' OR title LIKE 'N02%'"))
        conv_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_conversation WHERE creator_login LIKE 'n02_%' "
            "OR id IN (SELECT conversation_id FROM ad_chat.chat_member "
            "WHERE login LIKE 'n02_%')")).all()]
        if conv_ids:
            for tbl in ('chat_task_draft', 'chat_message', 'chat_member'):
                conn.execute(text(
                    'DELETE FROM ad_chat.%s WHERE conversation_id = ANY(:c)' % tbl),
                    {'c': conv_ids})
            conn.execute(text(
                'DELETE FROM ad_chat.chat_conversation WHERE id = ANY(:c)'), {'c': conv_ids})
        conn.execute(text(
            "DELETE FROM office.feedback_event WHERE user_login LIKE 'n02_%' "
            "OR user_id BETWEEN 998301 AND 998399"))
        conn.execute(text(
            "DELETE FROM office.feedback_case WHERE reporter_login LIKE 'n02_%'"))
        conn.execute(text(
            "DELETE FROM qa.agent_session WHERE user_id BETWEEN 998301 AND 998399"))
        conn.execute(text(
            "DELETE FROM base.audit_log WHERE actor_name LIKE 'n02_%' "
            "OR action LIKE 'notification.%'"))
        conn.execute(text(
            "DELETE FROM base.app_user WHERE id BETWEEN 998301 AND 998399 "
            "AND username LIKE 'n02_%'"))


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
    from app.chat import api as chat_api
    from app.core.deps import get_current_actor
    from app.office import api_notifications

    a = FastAPI()
    a.include_router(api_notifications.router, prefix='/api')
    a.include_router(chat_api.router, prefix='/api')
    holder = {'actor': ADMIN}
    a.dependency_overrides[get_current_actor] = lambda: holder['actor']
    a.state.holder = holder
    return a


@pytest.fixture()
def client(app):
    return TestClient(app)


def _act(app, actor):
    app.state.holder['actor'] = actor


def _dispatch(client, **kw):
    payload = {'title': 'N02 报送预算', 'requirement': '请明天17:00前报送三季度执行情况',
               'recipients': [ALICE_LOGIN, BOB_LOGIN]}
    payload.update(kw)
    return client.post('/api/office/notifications/tasks/dispatch', json=payload)


def _notif_row(title):
    return _q("SELECT * FROM office.notification WHERE title = :t ORDER BY id", t=title)


def _task_rows(title):
    return _q("SELECT * FROM ad_chat.chat_task WHERE title = :t ORDER BY id", t=title)


def test_direct_dispatch_creates_task_and_single_task_notification(client, app, monkeypatch):
    pushed = []

    async def fake_push(logins, msg):
        pushed.append({'logins': list(logins), 'card': (msg.get('card_json') or {}).get('type'),
                       'notification_id': (msg.get('card_json') or {}).get('notification_id')})

    monkeypatch.setattr('app.chat.ws.push_message', fake_push)

    due = (datetime.now().astimezone() + timedelta(days=2)).replace(
        hour=17, minute=0, second=0, microsecond=0)
    r = _dispatch(client, recipients=[ALICE_LOGIN, BOB_LOGIN, 'n02_ghost'],
                  due_at=due.isoformat(), priority='high', dedupe_key='n02:dispatch1')
    assert r.status_code == 200, r.text
    out = r.json()
    assert out['reused'] is False
    assert out['invalid'] == ['n02_ghost']
    assert out['batch']['type'] == 'task'
    assert out['batch']['target_kind'] == 'task'
    assert out['batch']['dedupe_key'] == 'n02:dispatch1'
    assert out['batch']['stats']['total'] == 2
    assert len(out['tasks']) == 2
    tasks = {x['owner_login']: x for x in out['tasks']}
    assert set(tasks) == {ALICE_LOGIN, BOB_LOGIN}
    for x in out['tasks']:
        assert x['id'] > 0 and x['task_no'].startswith('T')
        assert x['status'] == 'pending' and x['notification_id'] > 0
    assert out['chat']['sent'] == 2 and len(pushed) == 2
    assert all(x['card'] == 'notification' for x in pushed)

    # chat_task 真建了（发起人=admin、负责人=收件人、source_text、due）
    rows = _task_rows('N02 报送预算')
    assert len(rows) == 2
    assert {r['owner_login'] for r in rows} == {ALICE_LOGIN, BOB_LOGIN}
    assert all(r['creator_login'] == ADMIN_LOGIN for r in rows)
    assert all(r['source_text'] == '请明天17:00前报送三季度执行情况' for r in rows)
    assert all(r['due_at'] is not None for r in rows)
    by_owner = {r['owner_login']: r for r in rows}
    assert by_owner[ALICE_LOGIN]['id'] == tasks[ALICE_LOGIN]['id']
    assert by_owner[BOB_LOGIN]['id'] == tasks[BOB_LOGIN]['id']
    # 来源记录 = notification
    src = _q("SELECT payload->>'source' AS s FROM ad_chat.chat_task_event "
             "WHERE task_id = :t AND action = 'dispatch'", t=tasks[ALICE_LOGIN]['id'])
    assert src and src[0]['s'] == 'notification'
    # 旧 assign 通知被跳过（收件人只收到一条新任务通知）
    assert _q("SELECT count(*) AS n FROM ad_chat.chat_task_notice WHERE task_id = :t",
              t=tasks[ALICE_LOGIN]['id'])[0]['n'] == 0
    # 一条 type=task 通知，target 指任务
    notifs = _notif_row('N02 报送预算')
    assert len(notifs) == 2
    assert all(n['type'] == 'task' and n['target_kind'] == 'task' for n in notifs)
    assert all(n['require_ack'] is True for n in notifs)
    n_by_login = {n['recipient_login']: n for n in notifs}
    assert n_by_login[ALICE_LOGIN]['target_id'] == str(tasks[ALICE_LOGIN]['id'])
    assert n_by_login[BOB_LOGIN]['target_id'] == str(tasks[BOB_LOGIN]['id'])

    # alice 的秘书 DM 收到通知卡
    convs = _q("SELECT id FROM ad_chat.chat_conversation WHERE creator_login = :l",
               l=ALICE_LOGIN)
    assert convs
    msg = _q("SELECT kind, body, card_json FROM ad_chat.chat_message "
             "WHERE conversation_id = :c ORDER BY id DESC LIMIT 1", c=convs[0]['id'])[0]
    assert msg['kind'] == 'card' and msg['card_json']['type'] == 'notification'
    assert msg['card_json']['notification_id'] == n_by_login[ALICE_LOGIN]['id']
    assert 'N02 报送预算' in msg['body']['text']

    # alice 视角：收件箱 1 条、无旧 legacy 任务通知、待办/任务页可见
    _act(app, ALICE)
    ib = client.get('/api/office/notifications/inbox').json()
    assert ib['total'] == 1 and ib['unread'] == 1 and ib['unacked'] == 1
    assert ib['items'][0]['type'] == 'task'
    assert ib['items'][0]['target_id'] == str(tasks[ALICE_LOGIN]['id'])
    assert client.get('/api/office/notifications/legacy').json()['total'] == 0
    todo = client.get('/api/office/notifications/todo').json()
    assert todo['total'] == 1 and todo['items'][0]['id'] == ib['items'][0]['id']
    my = client.get('/api/chat/todo/my')
    assert my.status_code == 200, my.text
    assert any(int(x['id']) == int(tasks[ALICE_LOGIN]['id']) for x in my.json()['items'])
    detail = client.get('/api/chat/tasks/%d' % int(tasks[ALICE_LOGIN]['id']))
    assert detail.status_code == 200 and detail.json()['status'] == 'pending'

    # 发起人 /sent 可见批次；逐人状态
    _act(app, ADMIN)
    sent = client.get('/api/office/notifications/sent').json()
    assert sent['total'] == 1 and sent['items'][0]['batch_id'] == out['batch']['batch_id']
    assert sent['items'][0]['type'] == 'task'
    det = client.get('/api/office/notifications/sent/%s'
                     % out['batch']['batch_id']).json()
    assert len(det['recipients']) == 2
    assert {x['target_id'] for x in det['recipients']} == {
        str(tasks[ALICE_LOGIN]['id']), str(tasks[BOB_LOGIN]['id'])}

    # 同 dedupe_key 重放：同一批次、同一批任务，不重复建任务/通知/私聊
    before_pushed = len(pushed)
    r2 = _dispatch(client, recipients=[ALICE_LOGIN, BOB_LOGIN, 'n02_ghost'],
                   due_at=due.isoformat(), priority='high', dedupe_key='n02:dispatch1')
    assert r2.status_code == 200, r2.text
    out2 = r2.json()
    assert out2['reused'] is True
    assert out2['batch']['batch_id'] == out['batch']['batch_id']
    assert {x['id'] for x in out2['tasks']} == {x['id'] for x in out['tasks']}
    assert len(_task_rows('N02 报送预算')) == 2
    assert len(_notif_row('N02 报送预算')) == 2
    assert len(pushed) == before_pushed


def test_dispatch_permissions_owner_login_and_audience_options(client, app, monkeypatch):
    _act(app, ALICE)
    denied = _dispatch(client, recipients=[BOB_LOGIN])
    assert denied.status_code == 403
    assert denied.json()['detail']['code'] == 'NOTIFICATION_SEND_DENIED'
    assert client.get('/api/office/notifications/audience-options').status_code == 403

    _act(app, ADMIN)
    bad = _dispatch(client, recipients=['n02_ghost'])
    assert bad.status_code == 400
    assert bad.json()['detail']['code'] == 'NOTIFICATION_NO_RECIPIENTS'

    # owner_login 单人派任务（require_ack 默认 true）
    r = client.post('/api/office/notifications/tasks/dispatch',
                    json={'title': 'N02 单派', 'body': '请处理', 'owner_login': BOB_LOGIN,
                          'dedupe_key': 'n02:single'})
    assert r.status_code == 200, r.text
    out = r.json()
    assert len(out['tasks']) == 1 and out['tasks'][0]['owner_login'] == BOB_LOGIN
    n = _notif_row('N02 单派')[0]
    assert n['require_ack'] is True and n['recipient_login'] == BOB_LOGIN

    # 收件对象选项（角色/部门/人数）
    fake = {
        'roles': [{'code': 'sz', 'name': '所长', 'count': 52},
                  {'code': 'cto', 'name': '县公司运检部', 'count': 4}],
        'departments': [{'id': 1, 'name': '随州市供电所', 'parent_id': 0, 'count': 1},
                        {'id': 39, 'name': '关庙供电所', 'parent_id': 10, 'count': 2}],
        'total_employees': 128,
    }
    monkeypatch.setattr(N, '_audience_options_raw', lambda: fake)
    opt = client.get('/api/office/notifications/audience-options')
    assert opt.status_code == 200, opt.text
    j = opt.json()
    assert j['source'] == 'business_db'
    assert j['total_employees'] == 128
    assert j['roles'][0] == {'code': 'sz', 'name': '所长', 'count': 52}
    assert j['departments'][1] == {'id': 39, 'name': '关庙供电所', 'parent_id': 10,
                                   'count': 2}


def test_task_receipt_sends_result_notification_only_once(client, app):
    _act(app, ADMIN)
    r = _dispatch(client, recipients=[ALICE_LOGIN], dedupe_key='n02:receipt')
    assert r.status_code == 200, r.text
    task = r.json()['tasks'][0]

    _act(app, ALICE)
    rr = client.post('/api/chat/tasks/%d/receipt' % int(task['id']),
                     json={'text': '已按要求报送'})
    assert rr.status_code == 200, rr.text
    assert rr.json()['task']['status'] == 'closed'

    # 旧 receipt 通知不再写（新任务只走新通知）
    assert _q("SELECT count(*) AS n FROM ad_chat.chat_task_notice WHERE task_id = :t",
              t=task['id'])[0]['n'] == 0
    # 发起人收到 1 条 type=result，target=task
    _act(app, ADMIN)
    ib = client.get('/api/office/notifications/inbox').json()
    assert ib['total'] == 1, ib
    res = ib['items'][0]
    assert res['type'] == 'result' and res['target_kind'] == 'task'
    assert res['target_id'] == str(task['id'])
    assert '已按要求报送' in res['body']
    assert '回执' in res['title']
    assert client.get('/api/office/notifications/legacy').json()['total'] == 0
    # 重复回执不会成功、也不会再发
    _act(app, ALICE)
    again = client.post('/api/chat/tasks/%d/receipt' % int(task['id']),
                        json={'text': '重复'})
    assert again.status_code == 409
    _act(app, ADMIN)
    results = [x for x in client.get('/api/office/notifications/inbox').json()['items']
               if x['type'] == 'result']
    assert len(results) == 1


def test_task_urge_cancel_new_notification_and_rate_limit(client, app):
    _act(app, ADMIN)
    r = _dispatch(client, recipients=[ALICE_LOGIN], dedupe_key='n02:urge')
    assert r.status_code == 200, r.text
    task = r.json()['tasks'][0]

    _act(app, ADMIN)
    u1 = client.post('/api/chat/tasks/%d/urge' % int(task['id']), json={'text': '请尽快'})
    assert u1.status_code == 200, u1.text
    assert u1.json()['notice_id'] > 0
    # 新通知 type=urge；旧 ledger 为隐藏行（recipient='')，不产生第二条可见通知
    urges = [x for x in _notif_row('催办：N02 报送预算') if x['recipient_login'] == ALICE_LOGIN]
    assert len(urges) == 1 and urges[0]['type'] == 'urge'
    assert _q("SELECT count(*) AS n FROM ad_chat.chat_task_notice WHERE task_id = :t "
              "AND notice_type = 'urge'", t=task['id'])[0]['n'] == 1
    _act(app, ALICE)
    ib = client.get('/api/office/notifications/inbox').json()
    assert ib['total'] == 2
    assert {x['type'] for x in ib['items']} == {'task', 'urge'}
    assert client.get('/api/office/notifications/legacy').json()['total'] == 0
    # 同日再催 → 409，不再发
    _act(app, ADMIN)
    u2 = client.post('/api/chat/tasks/%d/urge' % int(task['id']), json={})
    assert u2.status_code == 409 and u2.json()['detail']['code'] == 'URGE_TOO_SOON'
    assert len([x for x in _notif_row('催办：N02 报送预算')
                if x['recipient_login'] == ALICE_LOGIN]) == 1

    # 撤回 → 负责人收到 1 条 result（target=task），旧 notice 不写
    c = client.post('/api/chat/tasks/%d/cancel' % int(task['id']),
                    json={'reason': '发错了'})
    assert c.status_code == 200, c.text
    assert c.json()['task']['status'] == 'cancelled'
    _act(app, ALICE)
    ib2 = client.get('/api/office/notifications/inbox').json()
    assert ib2['total'] == 3
    res = [x for x in ib2['items'] if x['type'] == 'result']
    assert len(res) == 1 and res[0]['target_id'] == str(task['id'])
    assert '发错了' in res[0]['body']
    assert client.get('/api/office/notifications/legacy').json()['total'] == 0


def test_old_chat_task_path_unchanged_and_no_duplicate(client, app):
    from app.chat import task_store

    me = {'login': ALICE_LOGIN, 'name': 'Alice'}
    t = task_store.create_task(me, title='N02 旧聊天任务', owner_login=BOB_LOGIN,
                               source='chat', source_text='聊天原话')
    assert _q("SELECT count(*) AS n FROM ad_chat.chat_task_notice WHERE task_id = :t "
              "AND recipient_login = :r AND notice_type = 'assign'",
              t=t['id'], r=BOB_LOGIN)[0]['n'] == 1
    assert _q("SELECT count(*) AS n FROM office.notification WHERE target_kind = 'task' "
              "AND target_id = :t", t=str(t['id']))[0]['n'] == 0

    task_store.urge(me, t['id'], text='尽快')
    assert _q("SELECT count(*) AS n FROM ad_chat.chat_task_notice WHERE task_id = :t "
              "AND recipient_login = :r AND notice_type = 'urge'",
              t=t['id'], r=BOB_LOGIN)[0]['n'] == 1
    assert _q("SELECT count(*) AS n FROM office.notification WHERE target_kind = 'task' "
              "AND target_id = :t", t=str(t['id']))[0]['n'] == 0

    task_store.close_by_receipt({'login': BOB_LOGIN, 'name': 'Bob'}, t['id'], text='完成')
    assert _q("SELECT count(*) AS n FROM ad_chat.chat_task_notice WHERE task_id = :t "
              "AND recipient_login = :r AND notice_type = 'receipt'",
              t=t['id'], r=ALICE_LOGIN)[0]['n'] == 1
    assert _q("SELECT count(*) AS n FROM office.notification WHERE target_kind = 'task' "
              "AND target_id = :t", t=str(t['id']))[0]['n'] == 0


def test_notifications_ensure_idempotent_and_tick_sweep(client, app):
    N.ensure(force=True)
    N.ensure(force=True)
    tabs = {r['table_name'] for r in _q(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'office'")}
    assert {'notification', 'notification_batch'} <= tabs

    _act(app, ADMIN)
    due = (datetime.now().astimezone() + timedelta(days=1)).replace(
        hour=17, minute=0, second=0, microsecond=0)
    r = client.post('/api/office/notifications/send', json={
        'title': 'N02 到期提醒', 'body': '请按时报送', 'recipients': [ALICE_LOGIN],
        'require_ack': True, 'due_at': due.isoformat(), 'dedupe_key': 'n02:tickdue'})
    assert r.status_code == 200, r.text

    from app.chat import jobs

    jobs.tick()
    _act(app, ALICE)
    ib = client.get('/api/office/notifications/inbox').json()
    assert ib['total'] == 2
    reminds = [x for x in ib['items'] if x['type'] == 'remind']
    assert len(reminds) == 1
    assert reminds[0]['title'].startswith('提醒：N02 到期提醒')
    # 幂等：再 tick 不会重复提醒
    jobs.tick()
    ib2 = client.get('/api/office/notifications/inbox').json()
    assert ib2['total'] == 2
    assert len([x for x in ib2['items'] if x['type'] == 'remind']) == 1
    assert _q("SELECT count(*) AS n FROM office.notification WHERE type = 'remind'")[0]['n'] == 1
