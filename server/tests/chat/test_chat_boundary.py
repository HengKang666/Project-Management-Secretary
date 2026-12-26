# -*- coding: utf-8 -*-
"""T10 验收：群内只做三件事（任务/回执/催办），其余沉默；私聊不受限。
外加 T11 发现的 3 个问题：@ 标题、确认后负责人私聊、确认权限。

跑法： cd server && py -X utf8 -m pytest tests/chat -q（TEST_DATABASE_URL 指向独占 *_test 库）
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import text

from app.chat.task_view import CST

CHITCHAT = [
    '今天天气不错', '中午吃啥', '哈哈哈', '收到', '好的', '我看看', '在吗', '在不在',
    '辛苦了', '谢谢大家', '这个图好看', '明天开会吗', '嗯嗯', '知道了', '早点下班',
    '外面下雨了', '有人一起吃饭吗', '这个周末去哪玩', '刚看到消息', '我这边没问题',
    '@b 今天吃啥', '@c 你看了吗', '表情[微笑]', '???', '哈哈哈哈哈哈', '好的收到',
    '我先忙了', '晚点说', '刚开完会', '这个方案不错', '再想想', '我看看再说',
    '好的，没问题', '收到收到', '谢谢', '在的', '好嘞', '马上到', '等我一下', '刚回来',
] * 3           # 40 × 3 ＝ 120 条，取前 100 条


def _group(client, acting, members=('b', 'c')):
    acting('a', '甲')
    r = client.post('/api/chat/conversations', json={'name': '边界群', 'members': list(members)})
    assert r.status_code == 201, r.text
    return r.json()['id']


def _send(client, acting, cid, who, body):
    acting(who)
    return client.post('/api/chat/conversations/%d/messages' % cid,
                       json={'kind': 'text', 'body': {'text': body}})


def _drafts(client, cid):
    r = client.get('/api/chat/tasks/drafts',
                   params={'conversation_id': cid, 'status': 'pending'})
    assert r.status_code == 200, r.text
    return r.json()['items']


def _bot_msgs(cid):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        return db.execute(text(
            "SELECT body FROM ad_chat.chat_message WHERE conversation_id = :c "
            "AND (sender_kind IN ('bot','system') OR sender_login = 'secretary') "
            "ORDER BY id"), {'c': cid}).scalars().all()


# ── T10 ───────────────────────────────────────────────────────

def test_group_100_chitchat_is_silent(client, acting, chat_db, monkeypatch):
    calls = {'n': 0}

    def _count(*a, **kw):
        calls['n'] += 1
        raise RuntimeError('不该调模型')

    from app.agent import llm

    monkeypatch.setattr(llm, 'chat_text', _count)
    monkeypatch.setenv('CHAT_INTAKE_MODEL', 'fake-model')
    cid = _group(client, acting)
    for line in CHITCHAT[:100]:
        r = _send(client, acting, cid, 'b', line)
        assert r.status_code == 201, r.text

    assert _bot_msgs(cid) == []
    assert _drafts(client, cid) == []
    assert calls['n'] == 0


def test_group_real_task_only_one_card(client, acting, chat_db):
    cid = _group(client, acting)
    r = _send(client, acting, cid, 'b', '@c 周五前把预算分析发我')
    assert r.status_code == 201
    assert len(_drafts(client, cid)) == 1
    assert _bot_msgs(cid) == []                    # 只有确认条，没有多余回复


def test_group_self_doing_is_not_a_task(client, acting, chat_db):
    cid = _group(client, acting)
    for line in ('我明天做周报', '我今晚写材料', '我这周整理一下台账', '我明天下午去开会'):
        _send(client, acting, cid, 'b', line)
    assert _drafts(client, cid) == []
    assert _bot_msgs(cid) == []


def test_group_receipt_posts_exactly_one_message(client, acting, chat_db):
    from app.chat import task_store

    cid = _group(client, acting)
    task_store.create_task({'login': 'a', 'name': '甲'}, title='预算分析', owner_login='b',
                           conversation_id=cid, due_at=datetime.now(CST) + timedelta(days=1))
    _send(client, acting, cid, 'b', '好了')
    _send(client, acting, cid, 'b', '好了')
    msgs = _bot_msgs(cid)
    assert len(msgs) == 1, msgs
    assert '已回执并关闭' in str(msgs[0])


def test_dm_is_not_limited(client, acting, chat_db):
    """私聊照旧识别任务（群里的硬边界没误伤私聊）。"""
    acting('b', '乙')
    dm = client.get('/api/chat/secretary').json()['id']
    _send(client, acting, dm, 'b', '明天前把材料整理好发我')
    assert len(_drafts(client, dm)) == 1


# ── T11-1：@ 不进标题 ─────────────────────────────────────────

def test_title_strips_mentions():
    from app.chat import intake

    cases = {
        '@王建国 周五前把预算分析发我': '周五前把预算分析发我',
        '@xgsyjb 周五前把预算分析发我': '周五前把预算分析发我',
        '@王建国 @李强 周五前把预算分析发我': '周五前把预算分析发我',
        '麻烦 @王建国 周五前把预算分析发我': '周五前把预算分析发我',
        '@王建国周五前把预算分析发我': '周五前把预算分析发我',
    }
    for raw, want in cases.items():
        got = intake.extract(raw)['title']
        assert got == want, (raw, got)


# ── T11-2：确认后负责人私聊收到一条 ───────────────────────────

def _dm_texts(login):
    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        conv = db.execute(text(
            "SELECT c.id FROM ad_chat.chat_conversation c "
            "JOIN ad_chat.chat_member m ON m.conversation_id = c.id AND m.login = :l "
            "JOIN ad_chat.chat_member s ON s.conversation_id = c.id AND s.login = 'secretary' "
            "WHERE c.kind = 'dm' AND c.deleted_flag = 0"), {'l': login}).scalar()
        if conv is None:
            return []
        return [str(x) for x in db.execute(text(
            'SELECT body FROM ad_chat.chat_message WHERE conversation_id = :c ORDER BY id'),
            {'c': conv}).scalars().all()]


def test_confirm_sends_owner_dm_once(client, acting, chat_db):
    cid = _group(client, acting)
    _send(client, acting, cid, 'a', '下周一前把预算分析发我')
    draft = _drafts(client, cid)[-1]
    r1 = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert r1.status_code == 200, r1.text
    task = r1.json()['task']
    r2 = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert r2.status_code == 200

    # 草稿负责人是发起人自己（a），私聊就发给 a
    msgs = _dm_texts('a')
    assert len(msgs) == 1, msgs
    assert task['title'][:6] in msgs[0]
    assert '截止' in msgs[0] or '到期' in msgs[0]


# ── T11-3：发起人和负责人都能确认 ─────────────────────────────

def test_owner_can_confirm_and_others_403(client, acting, chat_db):
    from app.chat import task_store
    from app.core.database import SessionLocalChat

    cid = _group(client, acting)
    _send(client, acting, cid, 'a', '@b 周五前把预算分析发我')
    draft = _drafts(client, cid)[-1]
    acting('b', '乙')
    by_owner = client.post('/api/chat/tasks/%d/confirm' % draft['id'], json={})
    assert by_owner.status_code == 200, by_owner.text
    tid = by_owner.json()['task']['id']
    with SessionLocalChat() as db:
        status = db.execute(text('SELECT status FROM ad_chat.chat_task WHERE id = :i'),
                            {'i': tid}).scalar_one()
        accept = db.execute(text(
            "SELECT count(*) FROM ad_chat.chat_task_event "
            "WHERE task_id = :i AND action = 'note' AND payload->>'action' = 'accept'"),
            {'i': tid}).scalar_one()
    assert status == 'doing'
    assert accept == 1
    assert any('接单' in str(x) for x in _bot_msgs(cid))
    assert task_store is not None

    # 其他群成员：403
    _send(client, acting, cid, 'a', '@b 请把安全工器具台账核对一遍')
    draft2 = _drafts(client, cid)[-1]
    acting('c')
    r = client.post('/api/chat/tasks/%d/confirm' % draft2['id'], json={})
    assert r.status_code == 403, r.text
    assert '发起人' in r.text or '负责人' in r.text
