# -*- coding: utf-8 -*-
"""W69 验收：智能体 6 只待办工具切到 `ad_chat.chat_task`（工具名/入参/出参不变）。

跑法： cd server && py -X utf8 -m pytest tests/chat -q
"""
from __future__ import annotations

import pytest
from sqlalchemy import text

ME_A = {'login': 'a', 'name': 'A', 'dept_id': 0, 'roles': [], 'level': 2, 'is_admin': False}
ME_B = {'login': 'b', 'name': 'B', 'dept_id': 0, 'roles': [], 'level': 2, 'is_admin': False}
PEOPLE = {'a': {'login': 'a', 'name': 'A', 'employee_id': 1},
          'b': {'login': 'b', 'name': 'B', 'employee_id': 2}}


@pytest.fixture(autouse=True)
def fake_identity(monkeypatch):
    from app.chat import task_tools

    monkeypatch.setattr(task_tools, '_who', lambda login: PEOPLE.get(login, {}))
    monkeypatch.setattr(task_tools, '_people_candidates', lambda **kw: [])


def test_tool_create_list_act_and_get(chat_db):
    from app.chat import task_tools as T
    from app.core.database import SessionLocalChat

    draft = T.todo_task_draft(ME_A, title='写周报', owner_login='b')
    assert draft['ok'], draft['problems']
    created = T.todo_task_create(ME_A, draft['draft_id'])
    assert created['owner_name'] == 'B'
    assert created['status'] == 'pending'

    with SessionLocalChat() as db:
        row = db.execute(text('select owner_login, status, source_text '
                              'from ad_chat.chat_task where id = :i'),
                         {'i': created['id']}).one()
    assert row[0] == 'b' and row[1] == 'pending'

    lst = T.todo_list(ME_B, kind='task')
    assert lst['tasks']['total'] == 1
    item = lst['tasks']['items'][0]
    assert item['id'] == created['id'] and item['status'] == 'pending'
    assert item['title'] == '写周报'

    detail = T.todo_get(ME_A, 'task', created['id'])
    assert detail['id'] == created['id']
    assert detail['title'] == '写周报'
    assert detail['assignees'][0]['login_name'] == 'b'

    acted = T.todo_act(ME_B, 'task', created['id'], 'accept')
    assert acted['status'] == 'doing'

    with SessionLocalChat() as db:
        row = db.execute(text('select status from ad_chat.chat_task where id = :i'),
                         {'i': created['id']}).one()
        ev = db.execute(text("select action, payload->>'action' from ad_chat.chat_task_event "
                             "where task_id = :i and action = 'note'"),
                        {'i': created['id']}).one()
    assert row[0] == 'doing'
    assert ev[0] == 'note' and ev[1] == 'accept'


def test_tool_draft_rejects_missing_owner(chat_db):
    from app.chat import task_tools as T

    draft = T.todo_task_draft(ME_A, title='写周报', owner_login='nobody')
    assert draft['ok'] is False
    assert any('找不到在职员工' in p for p in draft['problems'])


def test_tool_alert_kind_is_gone(chat_db):
    from app.chat import task_tools as T
    from app.chat.task_store import TodoError

    with pytest.raises(TodoError) as ei:
        T.todo_get(ME_A, 'alert', 1)
    assert (ei.value.status, ei.value.code) == (404, 'TODO_NOT_FOUND')
