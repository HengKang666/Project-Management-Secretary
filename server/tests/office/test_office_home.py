# -*- coding: utf-8 -*-
"""RUN-01 验收（三）：首页聚合——A 业务动作草稿 + B /api/chat/todo/my + C 待确认任务草稿；
counts 与 /api/chat/todo/my、/api/chat/secretary/brief、动作草稿/任务草稿接口一致。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.database import SessionLocalChat, chat_engine
from app.office import init as office_init

USERNAME = 'run01_home_user'
UID = 8821
CST = timezone(timedelta(hours=8))


class Actor:
    type = 'user'

    def __init__(self, username=USERNAME, user_id=UID, is_admin=False):
        self.username = username
        self.display_name = username
        self.user_id = user_id
        self.is_admin = is_admin
        self.role_codes = ['user']
        self.permissions = {'search:query'}


def _clean():
    office_init.ensure()
    with chat_engine.begin() as conn:
        conv_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_conversation WHERE creator_login LIKE 'run01_home_%'"
        )).all()]
        if conv_ids:
            conn.execute(text('DELETE FROM ad_chat.chat_task_draft WHERE conversation_id = ANY(:c)'),
                         {'c': conv_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_message WHERE conversation_id = ANY(:c)'),
                         {'c': conv_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_member WHERE conversation_id = ANY(:c)'),
                         {'c': conv_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_conversation WHERE id = ANY(:c)'),
                         {'c': conv_ids})
        task_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_task WHERE creator_login = :u OR owner_login = :u"),
            {'u': USERNAME}).all()]
        if task_ids:
            for tbl in ('chat_task_notice', 'chat_task_receipt', 'chat_task_event'):
                conn.execute(text('DELETE FROM ad_chat.%s WHERE task_id = ANY(:t)' % tbl),
                             {'t': task_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_task WHERE id = ANY(:t)'),
                         {'t': task_ids})
        conn.execute(text('DELETE FROM ad_chat.chat_action_draft WHERE actor_login = :u'),
                     {'u': USERNAME})
        conn.execute(text('DELETE FROM ad_chat.suizhou_token WHERE login = :u'),
                     {'u': USERNAME})
        conn.execute(text('DELETE FROM qa.agent_session WHERE user_id = :u'), {'u': UID})


@pytest.fixture(autouse=True)
def home_env():
    from app.chat.init import ensure as chat_ensure
    from app.actions import drafts

    chat_ensure()
    drafts.ensure_schema()
    _clean()
    yield
    _clean()


@pytest.fixture()
def holder():
    return {'actor': Actor()}


@pytest.fixture()
def client(holder):
    from app.actions import api as actions_api
    from app.chat import api as chat_api
    from app.core.deps import get_current_actor
    from app.office import api as office_api

    app = FastAPI()
    app.include_router(office_api.router, prefix='/api')
    app.include_router(actions_api.router, prefix='/api')
    app.include_router(chat_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)


def _seed():
    """造：1 条今日到期任务 + 1 条逾期任务 + 1 条动作草稿 + 1 条任务草稿 + 1 条 @我未读。"""
    from app.chat import secretary, task_store
    from app.chat.models import Conversation, Draft, Member, Message

    actor = Actor()
    me = {'login': actor.username, 'name': actor.username}
    now = datetime.now(CST)
    today_task = task_store.create_task(
        me, title='RUN01今日任务', owner_login=actor.username, owner_name=actor.username,
        due_at=now + timedelta(hours=2), dedupe_key='run01-home-today')
    overdue_task = task_store.create_task(
        me, title='RUN01逾期任务', owner_login=actor.username, owner_name=actor.username,
        due_at=now - timedelta(days=1), dedupe_key='run01-home-overdue')
    with chatsession() as db:
        conv, _m = secretary.ensure(db, actor)
        conv_id = int(conv.id)
        # 动作草稿（pending，24h 过期）
        db.execute(text("""
            INSERT INTO ad_chat.chat_action_draft
                (action_id, actor_login, request_id, payload, preview, card, status,
                 expires_at, object_type, object_id, state_hash, risk_level)
            VALUES ('workorder.update', :l, 'run01-home-action', CAST(:p AS jsonb),
                    '{}'::jsonb, CAST(:c AS jsonb), 'pending', now() + interval '1 day',
                    'work_order', '101', 'h', 'L2')"""), {
            'l': actor.username, 'p': json.dumps({'id': 101, 'workStatus': 10}),
            'c': json.dumps({'title': '修改工单状态（提交前确认）'}, ensure_ascii=False)})
        # 待确认任务草稿（跨会话仅本人；message_id 有外键，先插原消息）
        seq0 = int(conv.last_seq)
        src_msg = Message(conversation_id=conv_id, seq=seq0 + 1,
                          sender_login=actor.username, sender_kind='human', kind='text',
                          body={'text': 'RUN01待确认任务'})
        db.add(src_msg)
        db.flush()
        db.add(Draft(message_id=src_msg.id, conversation_id=conv_id, status='pending',
                     created_by=actor.username,
                     payload={'title': 'RUN01待确认任务',
                              'owner': {'login': actor.username, 'name': actor.username},
                              'due': (now + timedelta(hours=3)).isoformat()}))
        # @我未读（同会话另一成员发的 mention）
        db.add(Message(conversation_id=conv_id, seq=seq0 + 2,
                       sender_login='run01_home_other', sender_kind='human', kind='text',
                       body={'text': '@run01_home_user 看一下',
                             'mentions': [actor.username]}))
        conv.last_seq = seq0 + 2
        db.flush()
        db.commit()
    return actor, conv_id, today_task['id'], overdue_task['id']


def chatsession():
    return SessionLocalChat()


def test_home_aggregates_and_counts_match_interfaces(client, holder):
    actor, conv_id, today_id, overdue_id = _seed()

    home = client.get('/api/office/home')
    assert home.status_code == 200, home.text
    h = home.json()
    assert h['greeting']
    assert h['counts']['pending_confirm'] == 2       # 1 动作草稿 + 1 任务草稿
    assert h['counts']['todo_today'] == 2            # /api/chat/todo/my 的 open 任务数
    assert h['counts']['overdue'] == 1
    assert h['counts']['unread'] >= 1               # @我未读
    kinds = {x['kind'] for x in h['todo']}
    assert {'task', 'action_draft', 'draft'} <= kinds
    titles = {x['title'] for x in h['todo']}
    assert 'RUN01今日任务' in titles and 'RUN01逾期任务' in titles
    assert 'RUN01待确认任务' in titles and '修改工单状态（提交前确认）' in titles
    for x in h['todo']:
        assert {'kind', 'id', 'title', 'source', 'status', 'overdue', 'href'} <= set(x)

    # 与 /api/chat/todo/my 一致
    todo = client.get('/api/chat/todo/my').json()['items']
    assert h['counts']['todo_today'] == len(todo) == 2
    assert h['counts']['overdue'] == sum(1 for x in todo if x.get('overdue')) == 1
    assert {x['id'] for x in todo} == {today_id, overdue_id}

    # 与 /api/chat/secretary/brief 一致
    brief = client.get('/api/chat/secretary/brief').json()
    hb = client.get('/api/office/home/brief')
    assert hb.status_code == 200, hb.text
    b = hb.json()
    assert b['today'] == brief['today'] == 2
    assert b['overdue'] == brief['overdue'] == 1
    assert b['next_due_title'] == brief['next_due_title']
    assert b['draft_count'] == 2 and b['overdue_count'] == 1

    # 动作草稿数 = /api/actions/drafts 中 pending 数
    ad = client.get('/api/actions/drafts').json()['items']
    pending_actions = [x for x in ad if x.get('status') == 'pending']
    assert len(pending_actions) == 1
    # 任务草稿数 = /api/chat/tasks/drafts 中 pending 数
    td = client.get('/api/chat/tasks/drafts', params={'conversation_id': conv_id}).json()['items']
    pending_td = [x for x in td if x.get('status') == 'pending']
    assert len(pending_td) == 1
    assert h['counts']['pending_confirm'] == len(pending_actions) + len(pending_td)

    # /home/today 分组
    t = client.get('/api/office/home/today').json()
    assert t['counts'] == h['counts']
    assert len(t['groups']['pending_confirm']) == 2
    assert len(t['groups']['overdue']) == 1
    assert len(t['groups']['todo']) == 1
    assert t['groups']['overdue'][0]['title'] == 'RUN01逾期任务'
    assert t['groups']['todo'][0]['title'] == 'RUN01今日任务'


def test_home_isolated_between_users(client, holder):
    _seed()
    holder['actor'] = Actor('run01_home_other', 8822)
    h = client.get('/api/office/home').json()
    # 另一个用户看不到我的草稿/任务/@我未读
    assert h['counts']['pending_confirm'] == 0
    assert h['counts']['todo_today'] == 0
    assert h['counts']['overdue'] == 0
    assert not [x for x in h['todo'] if x['kind'] in ('action_draft', 'draft')]
