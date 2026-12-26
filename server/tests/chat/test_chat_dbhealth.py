# -*- coding: utf-8 -*-
"""W161：库表体检后的索引 / 软删一致性验收。"""
from __future__ import annotations

import pytest

from app.agent import db as adb
from app.chat import task_store


@pytest.fixture()
def qa_clean(chat_db):
    def truncate():
        adb.execute('truncate qa.agent_item, qa.agent_session restart identity cascade')

    truncate()
    yield
    truncate()


def test_w161_indexes_present_and_old_indexes_replaced(chat_db):
    rows = {r['indexname']: r['indexdef'] for r in adb.query(
        "select indexname, indexdef from pg_indexes "
        "where schemaname in ('ad_chat','qa')")}
    # chat_task：错列旧索引删掉，新 (status,due_at) 部分索引匹配 pending/doing + deleted_flag=0
    assert 'idx_chat_task_due' not in rows
    assert 'idx_chat_task_due_at' in rows
    d = rows['idx_chat_task_due_at']
    assert 'due_at' in d and 'deleted_flag = 0' in d and 'pending' in d and 'doing' in d
    assert 'idx_chat_task_notice_task' in rows
    # qa 三个索引
    assert 'agent_session_user_updated_idx' in rows
    assert 'agent_run_session_created_idx' in rows
    assert 'eval_item_run_seq_idx' in rows
    # 10k 实测无效的搜索 GIN 已删除
    assert 'idx_chat_message_body_trgm' not in rows


def test_soft_deleted_task_hidden_from_detail_and_lists(chat_db):
    task = task_store.create_task(
        {'login': 'a', 'name': 'A'}, title='W161 软删任务', owner_login='b', owner_name='B')
    tid = int(task['id'])
    assert task_store.task_detail('b', tid)['id'] == tid
    assert any(x['id'] == tid for x in task_store.my_open('b'))
    assert any(x['id'] == tid for x in task_store.sent('a'))

    adb.execute('update ad_chat.chat_task set deleted_flag = 1, deleted_at = now() where id = %s',
                (tid,))
    with pytest.raises(task_store.TodoError) as exc:
        task_store.task_detail('b', tid)
    assert exc.value.code == 'TODO_NOT_FOUND'
    assert task_store.my_open('b') == []
    assert task_store.sent('a') == []


def test_soft_deleted_agent_session_items_not_readable(qa_clean):
    from app.agent import session as ag_session

    sid = ag_session.create(990001, 'W161 deleted session')
    ag_session.add(sid, [
        {'type': 'message', 'role': 'user',
         'content': [{'type': 'input_text', 'text': '这段原文不应在软删后读到'}]},
    ])
    assert len(ag_session.items(sid)) == 1
    assert len(ag_session.history_for_ui(sid)) == 1

    adb.execute('update qa.agent_session set deleted_flag = 1 where id = %s::uuid', (sid,))
    assert ag_session.items(sid) == []
    assert ag_session.history_for_ui(sid) == []
    assert ag_session.list_sessions(990001) == []
    # 行还在（软删不物理删），只是不可读
    assert adb.one('select count(*) as n from qa.agent_item where session_id = %s::uuid',
                   (sid,))['n'] == 1
