# -*- coding: utf-8 -*-
"""W135 验收：消息搜索（GET /api/chat/search）。

锁四件事：中文命中与摘要高亮、sender/时间过滤、会话范围（别人的私聊/退群后搜不到）、
撤回与已删除会话不返回。
跑法： cd server && py -X utf8 -m pytest tests/chat -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

import pytest

NAMES = {'a': '甲', 'b': '乙', 'c': '丙'}


@pytest.fixture()
def people(monkeypatch):
    from app.chat import api as chat_api

    monkeypatch.setattr(chat_api, '_active_employee',
                        lambda login: {'login': login, 'name': NAMES.get(login, '')}
                        if login in NAMES else None)


def _group(client, acting, members=('b', 'c')):
    acting('a', '甲')
    r = client.post('/api/chat/conversations', json={'name': '搜索群', 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _send(client, acting, cid, who, body):
    acting(who)
    r = client.post('/api/chat/conversations/%d/messages' % cid,
                    json={'kind': 'text', 'body': {'text': body}})
    assert r.status_code == 201, r.text
    return r.json()


def _search(client, **params):
    r = client.get('/api/chat/search', params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_search_hits_chinese_and_highlights(client, acting, chat_db):
    cid = _group(client, acting)
    _send(client, acting, cid, 'a', '九棵松5#台区的工单清单')
    _send(client, acting, cid, 'b', '请核一下台区预算执行率')
    _send(client, acting, cid, 'c', '今天天气不错')

    data = _search(client, q='台区')
    assert data['total'] == 2
    assert [x['seq'] for x in data['items']] == [2, 1]        # 新→旧
    first = data['items'][0]
    for key in ('conversation_id', 'conversation_name', 'message_id', 'seq',
                'sender_login', 'sender_name', 'body', 'created_at'):
        assert key in first, (key, first)
    assert first['conversation_id'] == cid
    assert first['conversation_name'] == '搜索群'
    assert first['sender_login'] == 'b'
    assert first['sender_name'] == 'B'          # conftest 的 _person 把姓名固定成登录名大写
    assert '<em>台区</em>' in first['body'], first['body']
    assert '台区' in first['body']

    # 摘要只留命中词前后各 40 字
    _send(client, acting, cid, 'b', '甲' * 100 + '台区' + '乙' * 100)
    long_hit = _search(client, q='台区')['items'][0]['body']
    assert long_hit.startswith('…') and long_hit.endswith('…'), long_hit
    assert len(long_hit.replace('<em>', '').replace('</em>', '')) == 84   # … + 40 + 2 + 40 + …


def test_search_sender_and_time_filters(client, acting, chat_db):
    from datetime import date, timedelta

    cid = _group(client, acting)
    _send(client, acting, cid, 'a', '台区预算 张三')
    _send(client, acting, cid, 'b', '台区预算 李四')
    _send(client, acting, cid, 'b', '台区预算 王五')

    data = _search(client, q='台区', sender='b')
    assert data['total'] == 2
    assert {x['sender_login'] for x in data['items']} == {'b'}

    today = date.today().isoformat()
    assert _search(client, q='台区', **{'from': today, 'to': today})['total'] == 3
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    assert _search(client, q='台区', **{'from': tomorrow})['total'] == 0
    assert _search(client, q='台区', **{'to': today})['total'] == 3

    bad = client.get('/api/chat/search', params={'q': '台区', 'from': '昨天'})
    assert bad.status_code == 400
    assert bad.json()['detail']['code'] == 'BAD_TIME'


def test_search_scope_private_and_after_leaving(client, acting, chat_db, people):
    cid = _group(client, acting, members=('b',))          # c 不在群里
    _send(client, acting, cid, 'a', '台区清单在共享盘')

    acting('a', '甲')
    dm = client.post('/api/chat/conversations/direct', json={'login': 'b'})
    assert dm.status_code == 200, dm.text
    dm_id = dm.json()['id']
    _send(client, acting, dm_id, 'a', '预算私聊只有两人可见')

    # 不在群/私聊里的 c 搜不到任何东西，也不报错
    acting('c', '丙')
    assert _search(client, q='台区')['total'] == 0
    assert _search(client, q='预算')['total'] == 0
    assert _search(client, q='台区', conversation_id=cid)['total'] == 0

    # b 在群里能搜到；退群后同一句话搜不到，但自己的私聊仍可见
    acting('b', '乙')
    assert _search(client, q='台区')['total'] == 1
    assert client.delete('/api/chat/conversations/%d/members/b' % cid).status_code == 200
    assert _search(client, q='台区')['total'] == 0
    assert _search(client, q='预算')['total'] == 1
    assert _search(client, q='预算')['items'][0]['conversation_id'] == dm_id
    assert _search(client, q='预算')['items'][0]['conversation_name'] == '甲'


def test_search_skips_recalled_and_deleted(client, acting, chat_db, people):
    cid = _group(client, acting)
    old = _send(client, acting, cid, 'a', '台区旧口径')
    _send(client, acting, cid, 'a', '台区新口径')

    assert client.post('/api/chat/messages/%d/recall' % old['id']).status_code == 200
    data = _search(client, q='台区')
    assert data['total'] == 1
    assert '旧口径' not in data['items'][0]['body']

    acting('a', '甲')
    dm_id = client.post('/api/chat/conversations/direct', json={'login': 'b'}).json()['id']
    _send(client, acting, dm_id, 'a', '台区私聊事项')
    assert _search(client, q='台区')['total'] == 2
    assert client.delete('/api/chat/conversations/%d' % dm_id).status_code == 200
    assert _search(client, q='台区')['total'] == 1


def test_search_matches_legacy_string_body(client, acting, chat_db):
    """W138：历史消息 body 是纯字符串标量（jsonb string），新消息是 {"text": ...}，两种都要能搜到。"""
    from sqlalchemy import text

    from app.core.database import chat_engine

    cid = _group(client, acting)
    bodies = ['{"text": "台区老格式验证"}', '"台区纯字符串格式"',
              '{"url": "https://x/file/台区.png", "file_name": "doc.png"}']
    with chat_engine.begin() as c:
        for seq, body in enumerate(bodies, 1):
            c.execute(text(
                "INSERT INTO ad_chat.chat_message (conversation_id, seq, sender_login, "
                "sender_kind, kind, body) VALUES (:c, :s, 'a', 'human', 'text', "
                "CAST(:b AS jsonb))"), {'c': cid, 's': seq, 'b': body})
        c.execute(text('UPDATE ad_chat.chat_conversation SET last_seq = :s WHERE id = :i'),
                  {'s': len(bodies), 'i': cid})

    data = _search(client, q='台区')
    assert data['total'] == 2, data
    got = {x['seq']: x['body'] for x in data['items']}
    assert got[1] == '<em>台区</em>老格式验证'
    assert got[2] == '<em>台区</em>纯字符串格式'

    # 对象型 body（文件消息）不把整段 JSON 当正文：搜键名不该命中
    assert _search(client, q='file_name')['total'] == 0


def test_search_validation_and_paging(client, acting, chat_db):
    cid = _group(client, acting)
    for i in range(3):
        _send(client, acting, cid, 'a', '台区第%d条' % (i + 1))

    r = client.get('/api/chat/search', params={'q': '  '})
    assert r.status_code == 400
    assert r.json()['detail']['code'] == 'BAD_QUERY'

    page1 = _search(client, q='台区', limit=2)
    assert page1['total'] == 3 and len(page1['items']) == 2
    page2 = _search(client, q='台区', limit=2, offset=2)
    assert page2['total'] == 3 and len(page2['items']) == 1
    assert {x['message_id'] for x in page1['items']} & {x['message_id'] for x in page2['items']} == set()

    far = _search(client, q='台区', offset=10)          # 偏移越界仍返回总数
    assert far['total'] == 3 and far['items'] == []

    assert _search(client, q='不存在的词')['total'] == 0
