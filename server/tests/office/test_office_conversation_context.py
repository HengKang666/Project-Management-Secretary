# -*- coding: utf-8 -*-
"""CTX-01 验收：一人一条长会话 + 滚动摘要 + 任务台账 + 旧消息检索 + 指代对齐/反问。"""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.core.database import SessionLocalChat, chat_engine
from app.office import conversation_context as CC

ALICE_UID, ALICE_LOGIN = 999011, 'ctx_alice'
BOB_UID, BOB_LOGIN = 999012, 'ctx_bob'


class Actor:
    type = 'user'

    def __init__(self, username, user_id):
        self.username = username
        self.user_id = user_id
        self.display_name = username
        self.role_codes = ['user']
        self.permissions = {'search:query'}
        self.role_ids = []
        self.is_admin = False


ALICE = Actor(ALICE_LOGIN, ALICE_UID)
BOB = Actor(BOB_LOGIN, BOB_UID)


def _q(sql, **p):
    with chat_engine.connect() as conn:
        return conn.execute(text(sql), p).mappings().all()


def _exec(sql, **p):
    with chat_engine.begin() as conn:
        res = conn.execute(text(sql), p)
        return res.scalar() if res.returns_rows else None


def _clean():
    from app.office import intent as office_intent

    CC.ensure()
    with chat_engine.begin() as conn:
        conn.execute(text('TRUNCATE office.conversation_summary RESTART IDENTITY CASCADE'))
        run_ids = [str(r[0]) for r in conn.execute(text(
            "SELECT id FROM qa.agent_run WHERE user_id BETWEEN 999011 AND 999099")).all()]
        if run_ids:
            for tbl in ('office.run_citation', 'office.module_run', 'qa.agent_span'):
                conn.execute(text(
                    'DELETE FROM %s WHERE run_id = ANY(CAST(:r AS uuid[]))' % tbl),
                    {'r': run_ids})
            conn.execute(text(
                'DELETE FROM qa.agent_run WHERE id = ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
        conn.execute(text(
            "DELETE FROM office.intent_rule WHERE (code = ANY(:codes) "
            "AND updated_by = 'seed') OR code LIKE 'T-CTX-%'"),
            {'codes': list(office_intent.DEFAULT_CODES)})
        conn.execute(text(
            "DELETE FROM ad_chat.chat_task_notice WHERE recipient_login LIKE 'ctx_%' "
            "OR task_id IN (SELECT id FROM ad_chat.chat_task WHERE creator_login LIKE 'ctx_%' "
            "OR owner_login LIKE 'ctx_%')"))
        conn.execute(text(
            "DELETE FROM ad_chat.chat_task WHERE creator_login LIKE 'ctx_%' "
            "OR owner_login LIKE 'ctx_%'"))
        conn.execute(text("DELETE FROM office.case_run WHERE actor_login LIKE 'ctx_%'"))
        conn.execute(text("DELETE FROM office.case_def WHERE code LIKE 'ctx.test%'"))
        conv_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_conversation WHERE creator_login LIKE 'ctx_%' "
            "OR id IN (SELECT conversation_id FROM ad_chat.chat_member "
            "WHERE login LIKE 'ctx_%')")).all()]
        if conv_ids:
            for tbl in ('chat_task_draft', 'chat_message', 'chat_member'):
                conn.execute(text(
                    'DELETE FROM ad_chat.%s WHERE conversation_id = ANY(:c)' % tbl),
                    {'c': conv_ids})
            conn.execute(text(
                'DELETE FROM ad_chat.chat_conversation WHERE id = ANY(:c)'), {'c': conv_ids})
        conn.execute(text(
            "DELETE FROM office.feedback_event WHERE user_login LIKE 'ctx_%' "
            "OR user_id BETWEEN 999011 AND 999099"))
        conn.execute(text(
            "DELETE FROM qa.agent_memory WHERE user_id BETWEEN 999011 AND 999099"))
        conn.execute(text(
            "DELETE FROM qa.agent_session WHERE user_id BETWEEN 999011 AND 999099"))
        conn.execute(text(
            "DELETE FROM base.audit_log WHERE actor_name LIKE 'ctx_%'"))
        conn.execute(text(
            "DELETE FROM base.app_user WHERE id BETWEEN 999011 AND 999099 "
            "AND username LIKE 'ctx_%'"))


def _seed_users():
    for uid, login in ((ALICE_UID, ALICE_LOGIN), (BOB_UID, BOB_LOGIN)):
        _exec(
            "INSERT INTO base.app_user (id, username, display_name, password_hash, status, "
            "role) VALUES (:id, :u, :u, '', 'active', 'user') ON CONFLICT DO NOTHING",
            id=uid, u=login)


def _append_msg(conv_id, login, text_value, *, bot=False, kind='text', card_json=None):
    from app.chat import api as chat_api
    from app.chat.models import Conversation

    with SessionLocalChat.begin() as db:
        conv = db.execute(select(Conversation).where(Conversation.id == int(conv_id))
                          .with_for_update()).scalar_one()
        return chat_api._append(db, conv, login=login, kind=kind,
                                body={'text': text_value},
                                sender_kind='bot' if bot else 'human',
                                card_json=card_json)


def _conv(actor):
    conv, _me = CC.ensure_conversation(actor)
    return int(conv.id)


def _case_def():
    _exec("INSERT INTO office.case_def (code, name) VALUES ('ctx.test.case', '测试事项') "
          "ON CONFLICT DO NOTHING")
    return int(_exec("SELECT id FROM office.case_def WHERE code = 'ctx.test.case'"))


def _add_case(login, uid, conv_id, *, status='collecting', slots=None, code='ctx.test.case'):
    did = _case_def()
    cid = _exec(
        "INSERT INTO office.case_run (case_def_id, case_code, conversation_id, "
        "run_id, user_id, actor_login, status, slots, missing) "
        "VALUES (:d, :code, :conv, gen_random_uuid(), :u, :l, :st, CAST(:s AS jsonb), "
        " '[]'::jsonb) RETURNING id",
        d=did, code=code, conv=conv_id, u=uid, l=login, st=status,
        s=json.dumps(slots or {}, ensure_ascii=False))
    return int(cid)


@pytest.fixture(scope='session', autouse=True)
def _schema():
    from app.office import init as office_init

    office_init.ensure()
    CC.ensure()
    yield


@pytest.fixture(autouse=True)
def clean_data():
    _clean()
    _seed_users()
    yield
    _clean()


@pytest.fixture()
def app():
    from app.core.deps import get_current_actor
    from app.office import conversation_api

    a = FastAPI()
    a.include_router(conversation_api.router, prefix='/api')
    holder = {'actor': ALICE}
    a.dependency_overrides[get_current_actor] = lambda: holder['actor']
    a.state.holder = holder
    return a


@pytest.fixture()
def client(app):
    return TestClient(app)


@pytest.fixture()
def rt_app():
    from app.actions import api as actions_api
    from app.chat import api as chat_api
    from app.core.deps import get_current_actor
    from app.office import api as office_api

    a = FastAPI()
    a.include_router(office_api.router, prefix='/api')
    a.include_router(actions_api.router, prefix='/api')
    a.include_router(chat_api.router, prefix='/api')
    holder = {'actor': ALICE}
    a.dependency_overrides[get_current_actor] = lambda: holder['actor']
    a.state.holder = holder
    return a


@pytest.fixture()
def rt_client(rt_app):
    return TestClient(rt_app)


def _run_events(client, payload):
    evs = []
    with client.stream('POST', '/api/office/secretary/turns', json=payload) as r:
        assert r.status_code == 200, r.read()
        for line in r.iter_lines():
            if line.startswith('data: '):
                evs.append(json.loads(line[6:]))
    return evs


def _ev(evs, typ):
    return next((e for e in evs if e.get('type') == typ), None)


def _act(app, actor):
    app.state.holder['actor'] = actor


def test_one_long_secretary_conversation_and_history_pagination(app, client):
    # 重复取会话/重复建：同一条 DM（一人一条，不按任务新开）
    c1 = _conv(ALICE)
    c2 = _conv(ALICE)
    assert c1 == c2
    # 用旧 API 也落到同一条（/api/chat/secretary 的实现同一 ensure）
    from app.chat import secretary as sec

    with SessionLocalChat() as db:
        conv, _me = sec.ensure(db, ALICE)
        assert int(conv.id) == c1
    for i in range(1, 11):
        _append_msg(c1, ALICE_LOGIN, '第%d条消息' % i, bot=(i % 2 == 0))

    r = client.get('/api/office/conversation/history', params={'limit': 3})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j['conversation_id'] == c1
    assert j['conversation']['is_secretary_dm'] is True
    assert [m['seq'] for m in j['items']] == [8, 9, 10]
    assert j['has_more'] is True
    seqs = [m['seq'] for m in j['items']]
    r2 = client.get('/api/office/conversation/history',
                    params={'limit': 10, 'before_seq': seqs[0]})
    j2 = r2.json()
    assert [m['seq'] for m in j2['items']] == list(range(1, 8))
    assert j2['has_more'] is False
    # 按需加载：after_seq 往后
    ra = client.get('/api/office/conversation/history',
                    params={'limit': 2, 'after_seq': 5}).json()
    assert [m['seq'] for m in ra['items']] == [6, 7]
    assert ra['has_more'] is True

    # 跨用户：BOB 不能读 ALICE 的会话（即使拿到 id）
    _act(app, BOB)
    assert client.get('/api/office/conversation/history',
                      params={'conversation_id': c1}).status_code == 404
    # BOB 默认拿到的是自己的会话
    jb = client.get('/api/office/conversation/current').json()
    assert jb['conversation']['id'] != c1
    _act(app, ALICE)
    cur = client.get('/api/office/conversation/current', params={'limit': 5})
    assert cur.status_code == 200
    cj = cur.json()
    assert cj['conversation']['id'] == c1
    assert len(cj['history']['items']) == 5
    assert 'ledger' in cj and 'summary' in cj


def test_rolling_summary_facts_recent_original_rebuild_and_verify():
    cid = _conv(ALICE)
    early = [
        '我们下周要报三季度预算执行情况，截止时间是12月26日。',
        '好的，我记下了：截止12月26日，工单 888091 也要一起报。',
        '预算执行率是 87%，口径按已验收预算除以分配预算。',
        '明白，预算执行率 87%，任务号 T20261223-0001 也一并跟进。',
    ]
    for i, msg in enumerate(early, 1):
        _append_msg(cid, ALICE_LOGIN, msg, bot=(i % 2 == 0))
    for i in range(5, 15):
        _append_msg(cid, ALICE_LOGIN, '最近第%d条普通对话' % i, bot=(i % 2 == 0))

    s = CC.maybe_update_summary(cid)
    assert s is not None
    # 14 条，保留最近 6 条原文 → 摘要覆盖到第 8 条
    assert s['to_seq'] == 8 and s['message_count'] == 8
    txt = s['summary']
    assert '预算执行率是 87%' in txt
    assert '工单 888091' in txt
    assert 'T20261223-0001' in txt
    assert '12月26日' in txt
    assert '最近第9条' not in txt and '最近第14条' not in txt
    assert 'key' not in txt.lower()
    assert CC.verify_summary(cid)['ok'] is True

    # 再长 4 条：滚动覆盖到第 12 条，旧事实仍在
    for i in range(15, 19):
        _append_msg(cid, ALICE_LOGIN, '最近第%d条普通对话' % i, bot=(i % 2 == 0))
    s2 = CC.maybe_update_summary(cid)
    assert s2['to_seq'] == 12 and s2['message_count'] == 12
    assert '预算执行率是 87%' in s2['summary']
    assert '最近第13条' not in s2['summary']
    assert CC.verify_summary(cid)['ok'] is True

    # 最近 6 条保留原文（历史分页直接读到）
    hist = CC.history(ALICE, conversation_id=cid, limit=6)
    assert [m['seq'] for m in hist['items']] == [13, 14, 15, 16, 17, 18]
    assert '最近第18条' in hist['items'][-1]['body']['text']

    # 重建一致；篡改摘要后 verify 失败；重建恢复
    rb = CC.rebuild_summary(cid)
    assert rb['to_seq'] == 12 and rb['source_hash'] == s2['source_hash']
    assert rb['digest'] == s2['digest']
    _exec("UPDATE office.conversation_summary SET summary = '被改坏的摘要' "
          "WHERE conversation_id = :c", c=cid)
    bad = CC.verify_summary(cid)
    assert bad['ok'] is False and bad['reason'] == 'text_mismatch'
    CC.rebuild_summary(cid)
    assert CC.verify_summary(cid)['ok'] is True


def test_task_ledger_includes_tasks_cases_entities_and_isolates_users():
    from app.chat import task_store

    cid = _conv(ALICE)
    t1 = task_store.create_task({'login': ALICE_LOGIN, 'name': 'Alice'},
                                title='任务甲 报预算材料', owner_login=ALICE_LOGIN,
                                source='chat')
    t2 = task_store.create_task({'login': BOB_LOGIN, 'name': 'Bob'},
                                title='任务乙 由Bob派给Alice', owner_login=ALICE_LOGIN,
                                source='notification', skip_notice=True)
    t3 = task_store.create_task({'login': ALICE_LOGIN, 'name': 'Alice'},
                                title='任务丙 派给Bob', owner_login=BOB_LOGIN,
                                source='notification', skip_notice=True)
    t4 = task_store.create_task({'login': ALICE_LOGIN, 'name': 'Alice'},
                                title='任务丁 已完成', owner_login=ALICE_LOGIN)
    task_store.close_by_receipt({'login': ALICE_LOGIN, 'name': 'Alice'}, t4['id'],
                                text='done')

    alice_case = _add_case(ALICE_LOGIN, ALICE_UID, cid,
                           slots={'work_order_id': 888091})
    _add_case(BOB_LOGIN, BOB_UID, None, slots={'work_order_id': 999999})
    _append_msg(cid, ALICE_LOGIN, '还要处理工单 777777 的验收材料')

    led = CC.ledger(ALICE, cid)
    tids = {t['id'] for t in led['tasks']}
    assert t1['id'] in tids and t2['id'] in tids and t3['id'] in tids
    assert t4['id'] not in tids
    roles = {t['id']: t['role'] for t in led['tasks']}
    assert roles[t1['id']] == 'owner' and roles[t3['id']] == 'creator'
    assert any(c['id'] == alice_case for c in led['cases'])
    assert all(c['id'] != None for c in led['cases'])
    assert all('888091' in [str(v) for v in (c['slots'] or {}).values()]
               for c in led['cases'] if c['id'] == alice_case)
    assert '888091' in led['entities']['work_orders']
    assert '777777' in led['entities']['work_orders']
    assert t1['task_no'] in led['entities']['task_nos']
    txt = CC.ledger_text(led)
    assert '任务甲 报预算材料' in txt
    assert '任务乙 由Bob派给Alice' in txt
    assert '工单 888091' in txt
    assert '任务丁 已完成' not in txt

    # BOB：能看自己负责/发起的，不看 ALICE 专有的
    bled = CC.ledger(BOB, None)
    btids = {t['id'] for t in bled['tasks']}
    assert t2['id'] in btids and t3['id'] in btids and t1['id'] not in btids
    assert all(c['case_name'] != '测试事项' or c['id'] != alice_case for c in bled['cases'])
    assert '888091' not in bled['entities']['work_orders']
    assert '999999' in bled['entities']['work_orders']


def test_old_message_search_hits_misses_time_and_isolation():
    cid = _conv(ALICE)
    _append_msg(cid, ALICE_LOGIN, '预算执行率是 87%，需要报送')
    _append_msg(cid, ALICE_LOGIN, '上周的工单 888091 已更新为施工中')
    _append_msg(cid, ALICE_LOGIN, '普通闲聊')
    from datetime import datetime, timedelta

    old = datetime.now().astimezone() - timedelta(days=10)
    _exec("UPDATE ad_chat.chat_message SET created_at = :t WHERE conversation_id = :c "
          "AND body->>'text' LIKE '%888091%'", t=old, c=cid)
    bob_cid = _conv(BOB)
    _append_msg(bob_cid, BOB_LOGIN, '预算执行率是 99%，Bob 的')

    hit = CC.search_messages(ALICE, '预算执行率')
    assert hit['items'], hit
    assert all(it['conversation_id'] == cid for it in hit['items'])
    assert any('87%' in it['text'] for it in hit['items'])
    assert all('99%' not in it['text'] for it in hit['items'])
    assert hit['terms'] == ['预算执行率']

    miss = CC.search_messages(ALICE, '不存在的关键词xyz')
    assert miss['items'] == [] and miss['has_more'] is False

    # 时间范围（10 天前那条）
    now = datetime.now().astimezone()
    t1 = CC.search_messages(ALICE, '工单', since=(now - timedelta(days=12)).isoformat(),
                            until=(now - timedelta(days=8)).isoformat())
    assert any('888091' in it['text'] for it in t1['items'])
    t2 = CC.search_messages(ALICE, '工单',
                            since=(now - timedelta(days=2)).isoformat())
    assert not any('888091' in it['text'] for it in t2['items'])

    # 跨用户：BOB 搜不到 ALICE 会话；显式传 ALICE 会话 id 被拒
    bhit = CC.search_messages(BOB, '预算执行率')
    assert all(it['conversation_id'] == bob_cid for it in bhit['items'])
    with pytest.raises(CC.ConversationError) as ei:
        CC.search_messages(BOB, '预算执行率', conversation_id=cid)
    assert ei.value.status == 404


def test_reference_resolution_unique_ambiguous_explicit_entity_and_isolation():
    from app.chat import task_store

    cid = _conv(ALICE)
    # 唯一任务 → 直接命中
    t1 = task_store.create_task({'login': ALICE_LOGIN, 'name': 'Alice'},
                                title='报预算材料', owner_login=ALICE_LOGIN)
    ref = CC.resolve_reference(ALICE, '刚才那个', cid)
    assert ref['cue'] is True and ref['kind'] == 'task'
    assert ref['chosen']['id'] == t1['id'] and ref['via'] == 'recent_task'

    # 多个任务、无提及 → 反问；明确任务号优先
    t2 = task_store.create_task({'login': ALICE_LOGIN, 'name': 'Alice'},
                                title='改工单状态', owner_login=ALICE_LOGIN)
    amb = CC.resolve_reference(ALICE, '刚才那个', cid)
    assert amb['kind'] == 'ambiguous'
    assert '你是指' in amb['clarify']
    assert '报预算材料' in amb['clarify'] and '改工单状态' in amb['clarify']
    ex = CC.resolve_reference(ALICE, '把 %s 那个继续一下' % t2['task_no'], cid)
    assert ex['kind'] == 'task' and ex['explicit'] is True
    assert ex['chosen']['id'] == t2['id']

    # 最近消息提到哪个任务 → 对齐那个
    _append_msg(cid, ALICE_LOGIN, '先办「报预算材料」吧')
    _append_msg(cid, ALICE_LOGIN, '好的', bot=True)
    ref2 = CC.resolve_reference(ALICE, '刚才那个', cid)
    assert ref2['kind'] == 'task' and ref2['chosen']['id'] == t1['id']

    # 当前未完成事项优先于任务
    case_id = _add_case(ALICE_LOGIN, ALICE_UID, cid,
                        slots={'work_order_id': 888091})
    ref3 = CC.resolve_reference(ALICE, '刚才那个', cid)
    assert ref3['kind'] == 'case' and ref3['chosen']['id'] == case_id
    # 第二个事项 → 歧义反问
    case2 = _add_case(ALICE_LOGIN, ALICE_UID, cid, slots={'work_order_id': 888092})
    ref4 = CC.resolve_reference(ALICE, '刚才那个', cid)
    assert ref4['kind'] == 'ambiguous' and '你是指' in ref4['clarify']
    # 明确工单号 → 以编号为准
    ref5 = CC.resolve_reference(ALICE, '工单 888092 那个', cid)
    assert ref5['kind'] == 'case' and ref5['chosen']['id'] == case2
    # 明确不属于自己的任务号 → 不猜
    _exec("DELETE FROM office.case_run WHERE actor_login = :l", l=ALICE_LOGIN)
    _exec("UPDATE ad_chat.chat_task SET status='cancelled' WHERE creator_login = :l "
          "OR owner_login = :l", l=ALICE_LOGIN)
    bob_task = task_store.create_task({'login': BOB_LOGIN, 'name': 'Bob'},
                                      title='Bob 的任务', owner_login=BOB_LOGIN)
    miss = CC.resolve_reference(ALICE, '%s 那个' % bob_task['task_no'], cid)
    assert miss['kind'] == 'none' and miss['explicit'] is True
    bob_ref = CC.resolve_reference(BOB, '刚才那个', _conv(BOB))
    assert bob_ref['kind'] == 'task' and bob_ref['chosen']['id'] == bob_task['id']
    # BOB 不能看到 ALICE 的任务
    alice_only = CC.resolve_reference(BOB, '刚才那个', cid)
    assert alice_only.get('chosen', {}).get('id') not in (t1['id'], t2['id'])


def test_reference_entity_latest_and_ambiguous():
    cid = _conv(ALICE)
    _append_msg(cid, ALICE_LOGIN, '工单 888091 的验收材料要哪些？')
    _append_msg(cid, ALICE_LOGIN, '要施工记录和验收单。', bot=True)
    ref = CC.resolve_reference(ALICE, '刚才那个工单呢', cid)
    assert ref['kind'] == 'entity' and ref['chosen']['id'] == '888091'
    # 同一句话里两个工单 → 歧义
    _append_msg(cid, ALICE_LOGIN, '工单 888091 和 888092 都要报')
    ref2 = CC.resolve_reference(ALICE, '那两件呢', cid)
    assert ref2['kind'] == 'ambiguous' and '你是指' in ref2['clarify']
    assert '888091' in ref2['clarify'] and '888092' in ref2['clarify']


def test_context_build_injects_summary_ledger_memory_and_reference(monkeypatch):
    from app.chat import memory_store, task_store
    from app.office import context as office_context

    cid = _conv(ALICE)
    for i in range(1, 15):
        if i == 2:
            _append_msg(cid, ALICE_LOGIN, '记住：预算执行率 87%，任务号 T20261223-9999',
                        bot=False)
        else:
            _append_msg(cid, ALICE_LOGIN, '长会话第%d条' % i, bot=(i % 2 == 0))
    task = task_store.create_task({'login': ALICE_LOGIN, 'name': 'Alice'},
                                  title='必办任务：报预算', owner_login=ALICE_LOGIN)
    memory_store.add_for_user(ALICE_UID, 'preference', '以后周报都周五下午发',
                              source='user')
    # 用 session_id（agent_session）自动定位会话，不传 conversation_id
    conv, _me = CC.ensure_conversation(ALICE)
    sid = str(conv.agent_session_id) if conv.agent_session_id else ''
    assert sid
    route = {'intent_code': 'writing', 'intent_rule_code': 'RT-WRITING',
             'confidence': 0.9, 'missing_slots': [], 'module': 'writing'}
    text_ctx = office_context.build_context(ALICE, route, '写本周周报', session_id=sid)['text']
    assert '周五' in text_ctx                       # 长期记忆（qa.agent_memory）仍在
    assert '较早对话摘要' in text_ctx               # 滚动摘要
    assert '预算执行率 87%' in text_ctx             # 摘要保留关键事实
    assert '任务台账' in text_ctx and '必办任务：报预算' in text_ctx
    assert task['task_no'] in text_ctx
    assert '【记忆】' in text_ctx

    # 指代：唯一任务 → 指代对齐；再加一个任务 → 指代待确认
    one = CC.context_for_prompt(ALICE, cid, '刚才那个')
    assert '【指代对齐】' in one['text'] and '必办任务：报预算' in one['text']
    task_store.create_task({'login': ALICE_LOGIN, 'name': 'Alice'},
                           title='另一件任务', owner_login=ALICE_LOGIN)
    two = CC.context_for_prompt(ALICE, cid, '刚才那个')
    assert '【指代待确认】' in two['text'] and '你是指' in two['text']
    # 旧消息检索未命中要明说
    miss = CC.context_for_prompt(ALICE, cid, '之前说的不存在关键词xyz')
    assert '【旧消息检索' in miss['text'] and '未查到' in miss['text']


def test_conversation_api_contract_and_auth(app, client):
    from app.chat import task_store

    cid = _conv(ALICE)
    for i in range(1, 9):
        _append_msg(cid, ALICE_LOGIN, '接口消息第%d条 预算执行率' % i, bot=(i % 2 == 0))
    task = task_store.create_task({'login': ALICE_LOGIN, 'name': 'Alice'},
                                  title='接口任务甲', owner_login=ALICE_LOGIN)
    cur = client.get('/api/office/conversation/current', params={'limit': 3})
    assert cur.status_code == 200, cur.text
    j = cur.json()
    assert j['conversation']['id'] == cid and j['conversation']['is_secretary_dm'] is True
    assert len(j['history']['items']) == 3 and j['history']['has_more'] is True
    assert any(t['id'] == task['id'] for t in j['ledger']['tasks'])
    assert set(['history', 'search', 'summary', 'summary_rebuild', 'summary_verify',
                'ledger', 'reference_resolve', 'legacy_secretary']) <= set(j['endpoints'])

    hist = client.get('/api/office/conversation/history',
                      params={'limit': 2, 'before_seq': 5}).json()
    assert [m['seq'] for m in hist['items']] == [3, 4]

    sr = client.get('/api/office/conversation/messages/search',
                    params={'q': '预算执行率', 'limit': 3})
    assert sr.status_code == 200 and sr.json()['items']
    assert all(it['conversation_id'] == cid for it in sr.json()['items'])

    rb = client.post('/api/office/conversation/summary/rebuild',
                     json={'keep_recent': 3, 'tail_exclude': 0})
    assert rb.status_code == 200, rb.text
    assert rb.json()['verify']['ok'] is True
    vf = client.get('/api/office/conversation/summary/verify').json()
    assert vf['ok'] is True
    sm = client.get('/api/office/conversation/summary',
                    params={'keep_recent': 3}).json()
    assert sm['summary'] and sm['summary']['text']
    lg = client.get('/api/office/conversation/ledger').json()
    assert any(t['id'] == task['id'] for t in lg['tasks'])

    rr = client.get('/api/office/conversation/reference/resolve',
                    params={'text': '刚才那个'}).json()
    assert rr['kind'] == 'task' and rr['chosen']['id'] == task['id']

    # 越权/未登录
    _act(app, BOB)
    assert client.get('/api/office/conversation/history',
                      params={'conversation_id': cid}).status_code == 404
    from app.core.deps import get_current_actor

    saved = app.dependency_overrides.pop(get_current_actor)
    raw = TestClient(app)
    try:
        assert raw.get('/api/office/conversation/current').status_code == 401
        assert raw.get('/api/office/conversation/summary/verify').status_code == 401
    finally:
        app.dependency_overrides[get_current_actor] = saved
    _act(app, ALICE)
    assert client.get('/api/office/conversation/history',
                      params={'conversation_id': 99999999}).status_code == 404


def test_runtime_ambiguous_reference_clarifies_without_model(rt_client, rt_app, monkeypatch):
    from app.chat import task_store
    from app.office import intent as office_intent

    office_intent.ensure_default_rules()
    calls = []

    def fake_llm(messages, model=None, max_tokens=None, extra_body=None):
        calls.append(1)
        return json.dumps({'answer': '模型回答', 'citations': [], 'unsure': False},
                          ensure_ascii=False)

    monkeypatch.setattr('app.agent.llm.chat_text', fake_llm)
    _act(rt_app, ALICE)
    for title in ('任务甲 报预算', '任务乙 改工单'):
        task_store.create_task({'login': ALICE_LOGIN, 'name': 'Alice'}, title=title,
                               owner_login=ALICE_LOGIN)
    evs = _run_events(rt_client, {'text': '刚才那个'})
    route = _ev(evs, 'route')
    assert route is not None and route['intent_code'] == 'conversation.clarify'
    assert route['module'] == 'chat' and route['status'] == 'clarify'
    fin = _ev(evs, 'finish')
    assert fin is not None
    assert '你是指' in fin['answer']
    assert '任务甲 报预算' in fin['answer'] and '任务乙 改工单' in fin['answer']
    assert calls == []                                   # 反问不调模型、不猜


def test_runtime_unique_task_reference_routes_to_task(rt_client, rt_app, monkeypatch):
    from app.chat import task_store
    from app.office import intent as office_intent

    office_intent.ensure_default_rules()

    def fake_llm(messages, model=None, max_tokens=None, extra_body=None):
        return json.dumps({'answer': '已按本轮证据回答。', 'citations': [], 'unsure': False},
                          ensure_ascii=False)

    monkeypatch.setattr('app.agent.llm.chat_text', fake_llm)
    _act(rt_app, ALICE)
    task = task_store.create_task({'login': ALICE_LOGIN, 'name': 'Alice'},
                                  title='报预算材料', owner_login=ALICE_LOGIN)
    evs = _run_events(rt_client, {'text': '刚才那个'})
    route = _ev(evs, 'route')
    assert route is not None, evs
    assert route['intent_code'] == 'task.dispatch' and route['module'] == 'task'
    assert (route.get('slots') or {}).get('todo_ref') == str(task['id'])
    assert _ev(evs, 'finish') is not None


def test_runtime_recall_old_messages_hit_and_miss(rt_client, rt_app, monkeypatch):
    from app.office import intent as office_intent

    office_intent.ensure_default_rules()
    calls = []

    def fake_llm(messages, model=None, max_tokens=None, extra_body=None):
        calls.append(1)
        return json.dumps({'answer': '模型回答', 'citations': [], 'unsure': False},
                          ensure_ascii=False)

    monkeypatch.setattr('app.agent.llm.chat_text', fake_llm)
    _act(rt_app, ALICE)
    cid = _conv(ALICE)
    _append_msg(cid, ALICE_LOGIN, '预算执行率是 87%，口径按已验收预算除以分配预算')

    evs = _run_events(rt_client, {'text': '之前说的预算执行率是什么'})
    route = _ev(evs, 'route')
    assert route is not None and route['intent_code'] == 'conversation.recall'
    fin = _ev(evs, 'finish')
    assert fin is not None
    assert '87%' in fin['answer'] and '预算执行率' in fin['answer']
    assert any(e.get('type') == 'tool-call-start' and e.get('name') == 'search_messages'
               for e in evs)
    assert calls == []                                   # 确定性检索，不让模型编旧消息

    evs2 = _run_events(rt_client, {'text': '之前说的不存在关键词xyz'})
    fin2 = _ev(evs2, 'finish')
    assert fin2 is not None and '没查到' in fin2['answer']
    assert calls == []

# ── S16-FIX：指代在 runtime 真正生效（工单状态只读回读 / 已关闭任务 / 缺目标状态反问）──

def test_runtime_workorder_status_read_task_closed_and_missing_target(rt_client, rt_app, monkeypatch):
    from app.actions import executor
    from app.chat import task_store
    from app.office import intent as office_intent

    office_intent.ensure_default_rules()
    llm_calls = []

    def fake_llm(messages, model=None, max_tokens=None, extra_body=None):
        llm_calls.append(1)
        return json.dumps({'answer': '模型回答', 'citations': [], 'unsure': False},
                          ensure_ascii=False)

    monkeypatch.setattr('app.agent.llm.chat_text', fake_llm)

    # 工单 833 只读回读用桩，绝不真调 11999；只允许 workorder.get
    executed = []

    def fake_execute(db, actor, action_id, params=None, **kw):
        executed.append((action_id, dict(params or {})))
        assert action_id == 'workorder.get', action_id
        return {'status': 'success',
                'data': {'workStatus': 6, 'workName': '测试台区改造'}}

    monkeypatch.setattr(executor, 'execute', fake_execute)
    _act(rt_app, ALICE)
    cid = _conv(ALICE)
    _append_msg(cid, ALICE_LOGIN, '工单 833 的验收材料要哪些？')
    _append_msg(cid, ALICE_LOGIN, '要施工记录和验收单。', bot=True)
    task = task_store.create_task({'login': ALICE_LOGIN, 'name': 'Alice'},
                                  title='整理验收材料', owner_login=ALICE_LOGIN)
    _append_msg(cid, ALICE_LOGIN, '', bot=True, kind='card',
                card_json={'type': 'notification', 'title': '整理验收材料',
                           'answer': '请办理：整理验收材料',
                           'target_kind': 'task', 'target_id': str(task['id'])})
    # 任务还开着时「改到周五」：不支持改期限 → 明确指向该任务 + 说明
    evs_open = _run_events(rt_client, {'text': '刚才那个任务改到周五'})
    fin_open = _ev(evs_open, 'finish')
    assert fin_open is not None
    assert ('你指的是任务 #%s' % task['id']) in fin_open['answer']
    assert '还不支持改任务期限' in fin_open['answer']
    assert '我的待办' not in fin_open['answer']
    assert executed == []
    # 任务已关闭（S16 实测场景）
    _exec("UPDATE ad_chat.chat_task SET status='closed', closed_at=now() WHERE id = :i", i=int(task['id']))

    # 1) 「刚才那个工单现在什么状态」→ 只读 workorder.get，不交给问数要指标
    evs = _run_events(rt_client, {'text': '刚才那个工单现在什么状态'})
    route = _ev(evs, 'route')
    assert route is not None and route['intent_code'] == 'conversation.reference'
    assert route['module'] == 'chat' and route['status'] == 'done'
    fin = _ev(evs, 'finish')
    assert fin is not None
    assert '你指的是工单 833' in fin['answer']
    assert '测试台区改造' in fin['answer'] and '施工中(6)' in fin['answer']
    assert '指标' not in fin['answer']
    assert executed == [('workorder.get', {'id': 833})]
    assert any(e.get('type') == 'tool-call-start' and e.get('name') == 'workorder.get'
               for e in evs)
    assert llm_calls == []

    # 2) 「刚才那个任务改到周五」→ 任务已关闭：明确指向该任务，不回「我的待办」
    evs2 = _run_events(rt_client, {'text': '刚才那个任务改到周五'})
    route2 = _ev(evs2, 'route')
    assert route2 is not None and route2['intent_code'] == 'conversation.reference'
    fin2 = _ev(evs2, 'finish')
    assert fin2 is not None
    assert ('你指的是任务 #%s' % task['id']) in fin2['answer']
    assert '整理验收材料' in fin2['answer']
    assert '已关闭' in fin2['answer'] and '不能再改期限' in fin2['answer']
    assert '我的待办' not in fin2['answer'] and '请补充' not in fin2['answer']
    assert executed == [('workorder.get', {'id': 833})]      # 没有新增写/读调用
    assert llm_calls == []

    # 3) 「刚才那个改一下」→ 唯一命中工单、缺目标状态：反问要改成什么状态，不落「请补充：指标」
    evs3 = _run_events(rt_client, {'text': '刚才那个改一下'})
    route3 = _ev(evs3, 'route')
    assert route3 is not None and route3['intent_code'] == 'conversation.reference'
    assert route3['status'] == 'clarify'
    fin3 = _ev(evs3, 'finish')
    assert fin3 is not None
    assert '你指的是工单 833' in fin3['answer']
    assert '改成什么状态' in fin3['answer']
    assert '请补充' not in fin3['answer'] and '指标' not in fin3['answer']
    assert executed == [('workorder.get', {'id': 833})]
    assert llm_calls == []

    # 4) 无随州登录态/无权限：走原错误提示，不编状态
    def fail_execute(db, actor, action_id, params=None, **kw):
        raise executor.ActionError(401, 'SUIZHOU_LOGIN_REQUIRED',
                                   '需要重新登录并授权随州账号（当前账号没有随州登录态）')

    monkeypatch.setattr(executor, 'execute', fail_execute)
    evs4 = _run_events(rt_client, {'text': '工单 833 现在什么状态'})
    fin4 = _ev(evs4, 'finish')
    assert fin4 is not None
    assert '随州账号' in fin4['answer'] and '没有做任何修改' in fin4['answer']
    assert '施工中(6)' not in fin4['answer']
    assert llm_calls == []
