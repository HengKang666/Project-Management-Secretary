# -*- coding: utf-8 -*-
"""W106 验收：回执凭证（可选附件、只有发起人/负责人能看、不进群消息）。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import text

from app.chat.task_view import CST

VOUCHER = {'url': 'https://xibuyj.com/file/pep-boot/public/common/abc_1.png',
           'file_name': '现场照片.png', 'file_size': 67, 'mime': 'image/png', 'file_id': '8290'}


def _group(client, acting, members=('b', 'c')):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': '凭证群', 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _task(cid, owner='b', title='材料报送'):
    from app.chat import task_store

    return task_store.create_task({'login': 'a', 'name': 'A'}, title=title,
                                  owner_login=owner, conversation_id=cid,
                                  due_at=datetime.now(CST) + timedelta(days=1))


def _receipt_rows(tid):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return db.execute(text(
            'SELECT files, text FROM ad_chat.chat_task_receipt WHERE task_id = :i '
            'ORDER BY id DESC'), {'i': tid}).mappings().all()


def _msgs(client, cid, who='a'):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return [str(b) for b in db.execute(text(
            'SELECT body FROM ad_chat.chat_message WHERE conversation_id = :c ORDER BY id'),
            {'c': cid}).scalars().all()]


def test_receipt_with_one_voucher(client, acting, chat_db):
    cid = _group(client, acting)
    task = _task(cid)
    acting('b', 'B')
    r = client.post('/api/chat/tasks/%d/receipt' % task['id'],
                    json={'text': '已发群里', 'files': [VOUCHER]})
    assert r.status_code == 200, r.text
    rows = _receipt_rows(task['id'])
    assert len(rows) == 1
    files = rows[0]['files']
    assert isinstance(files, list) and len(files) == 1
    assert files[0]['url'] == VOUCHER['url']
    assert files[0]['file_name'] == '现场照片.png'
    assert files[0]['file_size'] == 67

    detail = client.get('/api/chat/tasks/%d' % task['id'])
    assert detail.status_code == 200, detail.text
    assert detail.json()['voucher_count'] == 1
    assert detail.json()['receipt_files'][0]['url'] == VOUCHER['url']


def test_receipt_without_voucher(client, acting, chat_db):
    cid = _group(client, acting)
    task = _task(cid)
    acting('b', 'B')
    r = client.post('/api/chat/tasks/%d/receipt' % task['id'], json={'text': '没凭证'})
    assert r.status_code == 200, r.text
    rows = _receipt_rows(task['id'])
    assert rows[0]['files'] == []
    detail = client.get('/api/chat/tasks/%d' % task['id']).json()
    assert detail['status'] == 'closed'
    assert detail['voucher_count'] == 0


def test_sent_shows_voucher_count_and_links(client, acting, chat_db):
    cid = _group(client, acting)
    task = _task(cid)
    acting('b', 'B')
    assert client.post('/api/chat/tasks/%d/receipt' % task['id'],
                       json={'files': [VOUCHER]}).status_code == 200
    acting('a', 'A')
    items = client.get('/api/chat/todo/sent').json()['items']
    mine = [t for t in items if t['id'] == task['id']][0]
    assert mine['voucher_count'] == 1
    assert mine['receipt_files'][0]['url'] == VOUCHER['url']


def test_only_creator_and_owner_can_read_vouchers(client, acting, chat_db):
    cid = _group(client, acting)
    task = _task(cid)
    acting('b', 'B')
    assert client.post('/api/chat/tasks/%d/receipt' % task['id'],
                       json={'files': [VOUCHER]}).status_code == 200

    acting('a', 'A')                                  # 发起人
    assert client.get('/api/chat/tasks/%d' % task['id']).status_code == 200
    acting('b', 'B')                                  # 负责人
    assert client.get('/api/chat/tasks/%d' % task['id']).status_code == 200
    acting('c', 'C')                                  # 群里第三人
    r = client.get('/api/chat/tasks/%d' % task['id'])
    assert r.status_code == 403, r.text
    assert r.json()['detail']['code'] == 'TODO_FORBIDDEN'


def test_bad_voucher_rejected(client, acting, chat_db):
    cid = _group(client, acting)
    task = _task(cid)
    acting('b', 'B')
    r = client.post('/api/chat/tasks/%d/receipt' % task['id'],
                    json={'files': [{'file_name': '缺地址.png'}]})
    assert r.status_code == 400, r.text
    assert r.json()['detail']['code'] == 'BAD_FILES'
    assert _receipt_rows(task['id']) == []


def test_voucher_not_in_group_message(client, acting, chat_db):
    cid = _group(client, acting)
    task = _task(cid)
    before = len(_msgs(client, cid))
    acting('b', 'B')
    assert client.post('/api/chat/tasks/%d/receipt' % task['id'],
                       json={'text': '附件在任务里', 'files': [VOUCHER]}).status_code == 200
    texts = _msgs(client, cid)
    assert len(texts) == before + 1                    # 只多一条「已回执并关闭」
    assert all(VOUCHER['url'] not in t for t in texts)
    assert all('现场照片' not in t for t in texts)
