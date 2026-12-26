# -*- coding: utf-8 -*-
"""W96 验收：秘书是群成员（role='bot'）、不可被移出、群里发言人是秘书。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

from sqlalchemy import text

SECRETARY = 'secretary'


def _group(client, acting, name='秘书群', members=('b',)):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': name, 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _secretary_row(cid):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return db.execute(text(
            "SELECT login, name, role, deleted_flag FROM ad_chat.chat_member "
            "WHERE conversation_id = :c AND login = :s"),
            {'c': cid, 's': SECRETARY}).mappings().first()


def test_new_group_has_secretary_member(client, acting, chat_db):
    cid = _group(client, acting)
    row = _secretary_row(cid)
    assert row is not None
    assert (row['name'], row['role'], row['deleted_flag']) == ('秘书', 'bot', 0)

    items = client.get('/api/chat/conversations/%d/members' % cid).json()['items']
    logins = [m['login'] for m in items]
    assert SECRETARY in logins
    sec = [m for m in items if m['login'] == SECRETARY][0]
    assert sec['role'] == 'bot' and sec['name'] == '秘书'


def test_old_group_backfilled(client, acting, chat_db):
    from app.chat import secretary
    from app.core.database import SessionLocalChat

    cid = _group(client, acting)
    with SessionLocalChat.begin() as db:                       # 模拟旧群：把秘书删掉
        db.execute(text('DELETE FROM ad_chat.chat_member '
                        'WHERE conversation_id = :c AND login = :s'),
                   {'c': cid, 's': SECRETARY})
    assert _secretary_row(cid) is None

    assert secretary.ensure_group_members() >= 1
    row = _secretary_row(cid)
    assert row is not None and row['role'] == 'bot' and row['deleted_flag'] == 0
    items = client.get('/api/chat/conversations/%d/members' % cid).json()['items']
    assert SECRETARY in [m['login'] for m in items]
    # 幂等：再补一次不多加
    assert secretary.ensure_group_members() == 0


def test_secretary_cannot_be_removed(client, acting, chat_db):
    cid = _group(client, acting)
    r = client.delete('/api/chat/conversations/%d/members/%s' % (cid, SECRETARY))
    assert r.status_code == 400, r.text
    assert r.json()['detail']['code'] == 'CANNOT_REMOVE_SECRETARY'
    assert '不能被移出' in r.json()['detail']['message']
    assert _secretary_row(cid)['deleted_flag'] == 0


def test_group_secretary_message_sender_is_secretary(client, acting, chat_db):
    cid = _group(client, acting)
    acting('a')
    r = client.post('/api/chat/conversations/%d/messages' % cid,
                    json={'kind': 'text', 'body': {'text': '下周一前把预算分析发我'}})
    assert r.status_code == 201
    draft = client.get('/api/chat/tasks/drafts',
                       params={'conversation_id': cid, 'status': 'pending'}).json()['items'][-1]
    r = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert r.status_code == 200, r.text

    msgs = client.get('/api/chat/conversations/%d/messages' % cid).json()['items']
    sys_msgs = [m for m in msgs if m['kind'] == 'system']
    assert sys_msgs, msgs
    m = sys_msgs[-1]
    assert m['sender_login'] == 'secretary'
    assert m['sender_kind'] == 'bot'
    assert m['sender_name'] == '秘书'
    assert '任务已确认' in str(m['body'])


def test_employees_still_excludes_secretary(client, acting, chat_db, monkeypatch):
    from app.chat import api as chat_api

    def fake_search(q, limit, offset=0):
        return {'items': [
            {'login': SECRETARY, 'name': '秘书', 'dept_id': 0,
             'dept_name': '', 'employee_id': 0},
            {'login': 'GD20260418001', 'name': '张三', 'dept_id': 1,
             'dept_name': '两水供电所', 'employee_id': 9}], 'total': 2}

    monkeypatch.setattr(chat_api, '_search_employees', fake_search)
    acting('a')
    r = client.get('/api/chat/employees')
    assert r.status_code == 200
    assert [x['login'] for x in r.json()['items']] == ['GD20260418001']
    assert r.json()['total'] == 1
