# -*- coding: utf-8 -*-
"""T2 验收：消息与已读（chat_message + 4 个接口）。

跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations


def _group(client, acting):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': '预算群', 'members': ['b', 'c']})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _send(client, acting, cid, who, text):
    acting(who)
    r = client.post('/api/chat/conversations/%d/messages' % cid,
                    json={'kind': 'text', 'body': {'text': text}})
    assert r.status_code == 201, r.text
    return r.json()


def test_page_20_without_gap(client, acting, chat_db):
    cid = _group(client, acting)
    for i in range(1, 21):
        _send(client, acting, cid, 'a', '第 %d 条' % i)
    acting('a')
    r = client.get('/api/chat/conversations/%d/messages' % cid,
                   params={'before_seq': 21, 'limit': 30})
    assert r.status_code == 200, r.text
    data = r.json()
    seqs = [m['seq'] for m in data['items']]
    assert seqs == list(range(1, 21))
    assert data['has_more'] is False


def test_before_seq_paging(client, acting, chat_db):
    cid = _group(client, acting)
    for i in range(1, 6):
        _send(client, acting, cid, 'a', 'm%d' % i)
    acting('a')
    page1 = client.get('/api/chat/conversations/%d/messages' % cid,
                       params={'limit': 2}).json()
    assert [m['seq'] for m in page1['items']] == [4, 5]
    assert page1['has_more'] is True
    page2 = client.get('/api/chat/conversations/%d/messages' % cid,
                       params={'before_seq': 4, 'limit': 2}).json()
    assert [m['seq'] for m in page2['items']] == [2, 3]


def test_non_member_cannot_post(client, acting, chat_db):
    cid = _group(client, acting)
    acting('d')
    r = client.post('/api/chat/conversations/%d/messages' % cid,
                    json={'kind': 'text', 'body': {'text': '混进来'}})
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'NOT_MEMBER'


def test_read_cursor_and_unread(client, acting, chat_db):
    cid = _group(client, acting)
    for i in range(1, 11):
        _send(client, acting, cid, 'a', 'm%d' % i)
    acting('b')
    r = client.post('/api/chat/conversations/%d/read' % cid, json={'seq': 10})
    assert r.status_code == 200
    assert r.json()['unread'] == 0
    assert client.get('/api/chat/conversations').json()['items'][0]['unread'] == 0
    acting('c')
    assert client.get('/api/chat/conversations').json()['items'][0]['unread'] == 10


def test_file_message_meta_only(client, acting, chat_db):
    cid = _group(client, acting)
    acting('a')
    ok = client.post('/api/chat/conversations/%d/messages' % cid, json={
        'kind': 'file', 'body': {'name': '附件.xlsx', 'url': '/api/chat/files/1', 'size': 12}})
    assert ok.status_code == 201
    # W99：附件元数据统一成 {url, file_name, file_size, mime, file_id}，name/size 作别名收进来
    assert ok.json()['body'] == {'url': '/api/chat/files/1', 'file_name': '附件.xlsx',
                                 'file_size': 12, 'mime': '', 'file_id': ''}
    bad = client.post('/api/chat/conversations/%d/messages' % cid,
                      json={'kind': 'file', 'body': {'name': '无地址.xlsx'}})
    assert bad.status_code == 400
    assert bad.json()['detail']['code'] == 'BAD_FILE'
