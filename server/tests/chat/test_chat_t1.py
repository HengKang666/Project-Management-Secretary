# -*- coding: utf-8 -*-
"""T1 验收：会话与成员（ad_chat 两张表 + 6 个接口）。

跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

PEOPLE = ['a', 'b', 'c', 'd']


def _new_group(client, acting, members=('b', 'c')):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': '预算群', 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()


def test_tables_created_and_idempotent(chat_db):
    from app.chat.init import ensure
    from app.core.database import chat_engine

    ensure()
    ensure()
    with chat_engine.connect() as c:
        names = {r[0] for r in c.exec_driver_sql(
            "select table_name from information_schema.tables "
            "where table_schema = 'ad_chat'").all()}
    assert {'chat_conversation', 'chat_member'} <= names


def test_create_pull_three_and_non_member_403(client, acting, chat_db):
    conv = _new_group(client, acting, members=('b', 'c', 'd'))
    assert conv['members'] == 5        # 4 个人 + 秘书（W96：秘书也是群成员）
    for who in ('a', 'b', 'c'):
        acting(who)
        items = client.get('/api/chat/conversations').json()['items']
        assert [x['id'] for x in items] == [conv['id']]
        assert items[0]['unread'] == 0
    acting('a')
    r = client.get('/api/chat/conversations/%d' % conv['id'])
    assert r.status_code == 200
    assert {m['login'] for m in r.json()['members_detail']} == set(PEOPLE) | {'secretary'}


def test_outsider_gets_not_member(client, acting, chat_db):
    conv = _new_group(client, acting, members=('b',))
    acting('d')
    r = client.get('/api/chat/conversations/%d' % conv['id'])
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'NOT_MEMBER'


def test_leave_then_rejoin(client, acting, chat_db):
    conv = _new_group(client, acting, members=('b',))
    acting('b')
    assert client.delete('/api/chat/conversations/%d/members/b' % conv['id']).status_code == 200
    assert client.get('/api/chat/conversations').json()['items'] == []
    acting('a')
    r = client.post('/api/chat/conversations/%d/members' % conv['id'], json={'logins': ['b']})
    assert r.status_code == 200
    acting('b')
    assert [x['id'] for x in client.get('/api/chat/conversations').json()['items']] == [conv['id']]


def test_non_owner_cannot_pull(client, acting, chat_db):
    conv = _new_group(client, acting, members=('b',))
    acting('b')
    r = client.post('/api/chat/conversations/%d/members' % conv['id'], json={'logins': ['c']})
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'NOT_OWNER'


def test_unknown_login_400(client, acting, chat_db):
    conv = _new_group(client, acting, members=('b',))
    r = client.post('/api/chat/conversations/%d/members' % conv['id'], json={'logins': ['zzz']})
    assert r.status_code == 400
    assert r.json()['detail']['code'] == 'BAD_MEMBER'

def test_foreign_keys_backfilled_on_existing_tables(chat_db):
    from app.chat.init import ensure
    from app.core.database import chat_engine

    expected = {'fk_chat_member_conv', 'fk_chat_message_conv', 'fk_chat_draft_conv'}

    def fks():
        with chat_engine.connect() as c:
            return {r[0] for r in c.exec_driver_sql(
                "select conname from pg_constraint where contype = 'f' "
                "and connamespace = 'ad_chat'::regnamespace").all()}

    assert expected <= fks()
    with chat_engine.begin() as c:
        c.exec_driver_sql(
            'ALTER TABLE ad_chat.chat_member DROP CONSTRAINT IF EXISTS fk_chat_member_conv')
    assert 'fk_chat_member_conv' not in fks()
    ensure()
    assert 'fk_chat_member_conv' in fks()


def test_schema_sql_supports_incremental_fk():
    from pathlib import Path

    sql = (Path(__file__).resolve().parents[2] / 'db' / 'chat_schema.sql').read_text(
        encoding='utf-8')
    assert 'DO $$' in sql
    for name in ('fk_chat_member_conv', 'fk_chat_message_conv', 'fk_chat_draft_conv'):
        assert name in sql


def test_members_list_non_member_403(client, acting, chat_db):
    conv = _new_group(client, acting, members=('b',))
    acting('d')
    r = client.get('/api/chat/conversations/%d/members' % conv['id'])
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'NOT_MEMBER'


def test_delete_member_non_member_403(client, acting, chat_db):
    conv = _new_group(client, acting, members=('b',))
    acting('d')
    r = client.delete('/api/chat/conversations/%d/members/b' % conv['id'])
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'NOT_MEMBER'


def test_owner_kicks_member(client, acting, chat_db):
    conv = _new_group(client, acting, members=('b', 'c'))
    acting('a')
    assert client.delete('/api/chat/conversations/%d/members/c' % conv['id']).status_code == 200
    names = {m['login'] for m in client.get(
        '/api/chat/conversations/%d/members' % conv['id']).json()['items']}
    assert names == {'a', 'b', 'secretary'}      # 秘书是群成员，不随踢人走（W96）


def test_create_group_unknown_login_400(client, acting, chat_db):
    acting('a')
    r = client.post('/api/chat/conversations', json={'name': '坏群', 'members': ['zzz']})
    assert r.status_code == 400
    assert r.json()['detail']['code'] == 'BAD_MEMBER'


def test_unknown_conversation_404(client, acting, chat_db):
    acting('a')
    r = client.get('/api/chat/conversations/999999')
    assert r.status_code == 404
    assert r.json()['detail']['code'] == 'NOT_FOUND'


def test_owner_cannot_leave(client, acting, chat_db):
    conv = _new_group(client, acting, members=('b',))
    acting('a')
    r = client.delete('/api/chat/conversations/%d/members/a' % conv['id'])
    assert r.status_code == 400
    assert r.json()['detail']['code'] == 'OWNER_CANNOT_LEAVE'