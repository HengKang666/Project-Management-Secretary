# -*- coding: utf-8 -*-
"""W99 验收：文件/图片消息、消息撤回、任务撤回。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import text

from app.chat.task_view import CST

FILE_BODY = {'url': 'http://127.0.0.1:11999/support/file/1.pdf', 'file_name': '三季度报表.pdf',
             'file_size': 12345, 'mime': 'application/pdf'}
IMG_BODY = {'url': 'http://127.0.0.1:11999/support/file/2.png', 'file_name': '截图.png',
            'file_size': 2048, 'mime': 'image/png'}


def _group(client, acting, members=('b',)):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': '附件群', 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _send(client, acting, cid, who, kind, body):
    acting(who)
    return client.post('/api/chat/conversations/%d/messages' % cid,
                       json={'kind': kind, 'body': body})


def _msgs(client, cid):
    return client.get('/api/chat/conversations/%d/messages' % cid).json()['items']


def test_file_and_image_message(client, acting, chat_db):
    cid = _group(client, acting)
    r = _send(client, acting, cid, 'a', 'file', FILE_BODY)
    assert r.status_code == 201, r.text
    out = r.json()
    assert out['kind'] == 'file'
    for k, v in FILE_BODY.items():
        assert out['body'][k] == v

    r2 = _send(client, acting, cid, 'a', 'image', IMG_BODY)
    assert r2.status_code == 201, r2.text
    assert r2.json()['kind'] == 'image'

    items = _msgs(client, cid)
    mine = [m for m in items if m['kind'] in ('file', 'image')]
    assert len(mine) == 2
    assert mine[0]['body']['file_name'] == '三季度报表.pdf'
    assert mine[1]['body']['mime'] == 'image/png'


def test_file_message_requires_url(client, acting, chat_db):
    cid = _group(client, acting)
    r = _send(client, acting, cid, 'a', 'file', {'file_name': 'x.pdf'})
    assert r.status_code == 400
    assert r.json()['detail']['code'] == 'BAD_FILE'


def test_recall_within_two_minutes(client, acting, chat_db):
    cid = _group(client, acting)
    msg = _send(client, acting, cid, 'a', 'text', {'text': '这句发错了'}).json()
    r = client.post('/api/chat/messages/%d/recall' % msg['id'])
    assert r.status_code == 200, r.text
    items = _msgs(client, cid)
    hit = [m for m in items if m['id'] == msg['id']][0]
    assert hit['recalled'] is True
    assert not hit['body']
    # 幂等：再撤一次仍 200
    assert client.post('/api/chat/messages/%d/recall' % msg['id']).status_code == 200


def test_recall_too_late_and_not_mine(client, acting, chat_db):
    from app.core.database import SessionLocalChat

    cid = _group(client, acting)
    old = _send(client, acting, cid, 'a', 'text', {'text': '两分钟前的话'}).json()
    with SessionLocalChat.begin() as db:                 # 把创建时间往前挪 3 分钟
        db.execute(text('UPDATE ad_chat.chat_message SET created_at = :t WHERE id = :i'),
                   {'t': datetime.now(CST) - timedelta(minutes=3), 'i': old['id']})
    r = client.post('/api/chat/messages/%d/recall' % old['id'])
    assert r.status_code == 400
    assert r.json()['detail']['code'] == 'RECALL_TOO_LATE'

    other = _send(client, acting, cid, 'a', 'text', {'text': '别人不能撤'}).json()
    acting('b')
    r = client.post('/api/chat/messages/%d/recall' % other['id'])
    assert r.status_code == 403
    assert r.json()['detail']['code'] == 'NOT_SENDER'


def test_recall_pushes_ws_event(client, acting, chat_db, monkeypatch):
    from app.chat import ws as chat_ws

    seen = []

    async def fake(logins, event):
        seen.append(event)

    monkeypatch.setattr(chat_ws, 'push_event', fake)
    cid = _group(client, acting)
    msg = _send(client, acting, cid, 'a', 'text', {'text': '撤回我'}).json()
    assert client.post('/api/chat/messages/%d/recall' % msg['id']).status_code == 200
    ev = [e for e in seen if e.get('type') == 'message_recall']
    assert len(ev) == 1
    assert ev[0]['conversation_id'] == cid and ev[0]['message_id'] == msg['id']


def test_creator_cancels_task(client, acting, chat_db):
    from app.chat import task_store
    from app.core.database import SessionLocalChat

    cid = _group(client, acting)
    task = task_store.create_task({'login': 'a', 'name': 'A'}, title='发错的任务',
                                  owner_login='b', conversation_id=cid,
                                  due_at=datetime.now(CST) + timedelta(days=1))
    r = client.post('/api/chat/tasks/%d/cancel' % task['id'], json={'reason': '发错了'})
    assert r.status_code == 200, r.text
    with SessionLocalChat() as db:
        status = db.execute(text('SELECT status FROM ad_chat.chat_task WHERE id = :i'),
                            {'i': task['id']}).scalar_one()
        evs = db.execute(text("SELECT count(*) FROM ad_chat.chat_task_event "
                              "WHERE task_id = :i AND action = 'cancel'"),
                         {'i': task['id']}).scalar_one()
    assert status == 'cancelled' and evs == 1
    texts = [str(m['body']) for m in _msgs(client, cid) if m['kind'] == 'system']
    assert sum(1 for t in texts if '撤回' in t) == 1


def test_cancel_after_owner_accepted(client, acting, chat_db):
    from app.chat import task_store
    from app.core.database import SessionLocalChat

    cid = _group(client, acting)
    task = task_store.create_task({'login': 'a', 'name': 'A'}, title='已被接单的任务',
                                  owner_login='b', conversation_id=cid)
    task_store.accept_by_owner({'login': 'b', 'name': 'B'}, task['id'])
    r = client.post('/api/chat/tasks/%d/cancel' % task['id'], json={})
    assert r.status_code == 200, r.text
    with SessionLocalChat() as db:
        assert db.execute(text('SELECT status FROM ad_chat.chat_task WHERE id = :i'),
                          {'i': task['id']}).scalar_one() == 'cancelled'
    texts = [str(m['body']) for m in _msgs(client, cid) if m['kind'] == 'system']
    assert any('已接单' in t for t in texts)


def test_cancel_by_non_creator_403(client, acting, chat_db):
    from app.chat import task_store

    cid = _group(client, acting)
    task = task_store.create_task({'login': 'a', 'name': 'A'}, title='不该被你撤',
                                  owner_login='b', conversation_id=cid)
    acting('b')
    r = client.post('/api/chat/tasks/%d/cancel' % task['id'], json={})
    assert r.status_code == 403


def test_upload_uses_stored_suizhou_token(client, acting, chat_db, monkeypatch):
    """W100：上传用服务端替他存的随州登录态，前端不用传；没存/失效都明确 401。"""
    from app.chat import files as chat_files
    from app.chat import suizhou_token
    from app.core.config import settings

    monkeypatch.setattr(settings, 'suizhou_base_url', 'http://127.0.0.1:11999')
    seen = {}

    def fake_upload(url, content, filename, mime, token):
        seen['token'] = token
        return (200, '{"code":0,"data":{"fileUrl":"http://x/f.pdf","fileName":"报表.pdf",'
                     '"fileSize":12,"fileType":"application/pdf","fileId":"F1"}}')

    monkeypatch.setattr(chat_files, '_post_upload', fake_upload)
    acting('a')
    suizhou_token.save('a', 'stored-token-1')

    r = client.post('/api/chat/files',
                    files={'file': ('报表.pdf', b'%PDF-1.4 test', 'application/pdf')})
    assert r.status_code == 201, r.text
    assert r.json()['url'] == 'http://x/f.pdf'
    assert seen['token'] == 'stored-token-1'        # 用的是服务端存的，不是前端头

    # 没有登录态 → 401，提示重新登录
    suizhou_token.invalidate('a')
    r = client.post('/api/chat/files', files={'file': ('a.png', b'\x89PNG ok', 'image/png')})
    assert r.status_code == 401, r.text
    assert r.json()['detail']['code'] == 'SUIZHOU_LOGIN_REQUIRED'

    # 随州说没登录 → 401，并且账本里的 token 被作废
    suizhou_token.save('a', 'dead-token')
    monkeypatch.setattr(chat_files, '_post_upload',
                        lambda *a, **kw: (200, '{"code":30007,"msg":"您还未登录或登录失效，请重新登录！"}'))
    r = client.post('/api/chat/files', files={'file': ('a.png', b'\x89PNG ok', 'image/png')})
    assert r.status_code == 401, r.text
    assert r.json()['detail']['code'] == 'SUIZHOU_LOGIN_REQUIRED'
    assert suizhou_token.get('a') == ''
