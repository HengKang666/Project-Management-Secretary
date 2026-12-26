# -*- coding: utf-8 -*-
"""W127 验收：负责人兜底、截止防逾期、附件白名单+魔数（借鉴 talkchatai）。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta

from app.chat.task_view import CST


def _group(client, acting, members=('b',)):
    acting('a', 'A')
    r = client.post('/api/chat/conversations', json={'name': '兜底群', 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _send(client, acting, cid, who, body):
    acting(who)
    return client.post('/api/chat/conversations/%d/messages' % cid,
                       json={'kind': 'text', 'body': {'text': body}})


def _pending(client, cid):
    r = client.get('/api/chat/tasks/drafts',
                   params={'conversation_id': cid, 'status': 'pending'})
    return r.json()['items']


# ── 一、负责人兜底 ─────────────────────────────────────────────

def test_second_person_goes_to_the_other_person(client, acting, chat_db):
    cid = _group(client, acting, members=('b',))
    _send(client, acting, cid, 'a', '你周五前把预算分析给我')
    payload = _pending(client, cid)[-1]['payload']
    assert payload['owner']['id'] == 'b'
    assert payload['owner_guess'] == 'peer'


def test_named_person_goes_to_that_person(client, acting, chat_db, monkeypatch):
    from app.chat import intake

    monkeypatch.setattr(intake, '_employees', lambda: [
        {'login': 'GD20260418001', 'name': '两水供电所张三'},
        {'login': 'gdzczy', 'name': '刘阳'}])
    cid = _group(client, acting, members=('b',))
    _send(client, acting, cid, 'a', '张三 周五前把材料发我')
    payload = _pending(client, cid)[-1]['payload']
    assert payload['owner']['id'] == 'GD20260418001'
    assert payload['owner_guess'] == 'name'


def test_self_statement_keeps_sender_and_marks_self(client, acting, chat_db):
    from app.chat import intake

    payload = intake.extract('我周五前把周报写了', {'login': 'a', 'name': 'A'})
    assert payload['owner']['id'] == 'a'
    assert payload['owner_guess'] == 'self'


def test_group_without_target_stays_self(client, acting, chat_db):
    cid = _group(client, acting, members=('b', 'c'))     # 群里多人、没 @、没第二人称
    _send(client, acting, cid, 'a', '周五前把材料发我')
    payload = _pending(client, cid)[-1]['payload']
    assert payload['owner']['id'] == 'a'
    assert payload['owner_guess'] == 'self'


# ── 二、截止防「一生成就逾期」 ─────────────────────────────────

def test_past_due_is_shifted_to_tomorrow():
    from app.chat import intake

    now = datetime(2026, 12, 14, 19, 0, tzinfo=CST)
    today_18 = now.replace(hour=18, minute=0).isoformat(timespec='seconds')
    fixed, why = intake._guard_due(today_18, now=now)
    assert why == 'shifted'
    assert datetime.fromisoformat(fixed).date() == (now + timedelta(days=1)).date()
    assert datetime.fromisoformat(fixed).hour == 18


def test_older_due_is_dropped_and_flagged():
    from app.chat import intake

    now = datetime(2026, 12, 14, 10, 0, tzinfo=CST)
    fixed, why = intake._guard_due('2026-12-01T18:00:00+08:00', now=now)
    assert fixed == '' and why == 'ambiguous'


def test_payload_marks_shifted_due(client, acting, chat_db, monkeypatch):
    """11 点发「今天 9 点前」：9 点已过 → 顺延到明天 9 点，并标 due_shifted。"""
    from app.chat import intake

    fixed_now = datetime.now(CST).replace(hour=11, minute=0, second=0, microsecond=0)
    real_guard = intake._guard_due
    monkeypatch.setattr(
        intake, '_guard_due', lambda iso, now=None: real_guard(iso, now=fixed_now))
    cid = _group(client, acting, members=('b',))
    _send(client, acting, cid, 'a', '今天 9点前把材料发我')
    payload = _pending(client, cid)[-1]['payload']
    due = datetime.fromisoformat(payload['due'])
    assert due > datetime.now(CST)
    assert payload.get('due_shifted') is True


# ── 三、附件白名单 + 魔数 ──────────────────────────────────────

def test_fake_png_is_rejected():
    from app.chat import files as chat_files

    with __import__('pytest').raises(chat_files.ChatFileError) as exc:
        chat_files.check_file('假图片.png', b'this is plain text, not a png')
    assert exc.value.status == 400
    assert exc.value.code == 'BAD_FILE_TYPE'


def test_extension_whitelist():
    from app.chat import files as chat_files

    ok_png = b'\x89PNG\r\n\x1a\n' + b'\x00' * 40
    chat_files.check_file('a.png', ok_png)                       # 正常 png 通过
    chat_files.check_file('a.csv', 'a,b\n1,2\n'.encode())        # csv 允许（随州白名单有）
    import pytest

    with pytest.raises(chat_files.ChatFileError) as exc:
        chat_files.check_file('a.exe', b'MZ\x90\x00')
    assert exc.value.code == 'BAD_FILE_EXT'


def test_upload_rejects_fake_png_before_suizhou(client, acting, chat_db, monkeypatch):
    from app.chat import files as chat_files
    from app.chat import suizhou_token
    from app.core.config import settings

    monkeypatch.setattr(settings, 'suizhou_base_url', 'http://127.0.0.1:11999')
    suizhou_token.save('a', 'tok')
    called = {'n': 0}

    def boom(*a, **kw):
        called['n'] += 1
        raise AssertionError('不该走到随州')

    monkeypatch.setattr(chat_files, '_post_upload', boom)
    acting('a')
    r = client.post('/api/chat/files',
                    files={'file': ('伪装.png', b'not a real png', 'image/png')})
    assert r.status_code == 400, r.text
    assert r.json()['detail']['code'] == 'BAD_FILE_TYPE'
    assert called['n'] == 0

    ok = b'\x89PNG\r\n\x1a\n' + b'\x00' * 40
    monkeypatch.setattr(chat_files, '_post_upload',
                        lambda *a, **kw: (200, '{"code":0,"data":{"fileUrl":"http://x/ok.png",'
                                               '"fileName":"ok.png","fileSize":48}}'))
    r2 = client.post('/api/chat/files', files={'file': ('ok.png', ok, 'image/png')})
    assert r2.status_code == 201, r2.text
