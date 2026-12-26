# -*- coding: utf-8 -*-
"""QA-FIX-05 测试共用：测试身份、清理、SSE 事件解析。只动 qafix05_* 数据。"""
from __future__ import annotations

import json

from sqlalchemy import text

from app.core.database import chat_engine
from app.office import init as office_init
from app.office import intent as office_intent

UID_MIN, UID_MAX = 9301, 9399


class Actor:
    type = 'user'

    def __init__(self, username='qafix05_user', user_id=9301, is_admin=False, role='user',
                 display_name=''):
        self.username = username
        self.display_name = display_name or username
        self.user_id = user_id
        self.is_admin = bool(is_admin)
        self.role_codes = [role]
        self.permissions = {'search:query'}


def seed() -> None:
    office_init.ensure()
    with chat_engine.begin() as conn:
        conn.execute(text('CREATE SCHEMA IF NOT EXISTS qa'))
    try:
        from app.agent import db as adb

        adb.ensure()
    except Exception:                                   # noqa: BLE001
        pass
    office_intent.ensure_default_rules()


def clean() -> None:
    office_init.ensure()
    with chat_engine.begin() as conn:
        run_ids = [str(r[0]) for r in conn.execute(text(
            'SELECT id FROM qa.agent_run WHERE user_id BETWEEN :a AND :b'),
            {'a': UID_MIN, 'b': UID_MAX}).all()]
        conv_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_conversation WHERE creator_login LIKE 'qafix05_%'"
        )).all()]
        if run_ids:
            conn.execute(text('DELETE FROM office.run_citation '
                              'WHERE run_id = ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
            conn.execute(text('DELETE FROM office.module_run '
                              'WHERE run_id = ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
            conn.execute(text('DELETE FROM qa.agent_span '
                              'WHERE run_id = ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
            conn.execute(text('DELETE FROM qa.agent_run '
                              'WHERE id = ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
        conn.execute(text('DELETE FROM office.feedback_event '
                          'WHERE user_id BETWEEN :a AND :b'), {'a': UID_MIN, 'b': UID_MAX})
        conn.execute(text("DELETE FROM office.feedback_event WHERE user_login LIKE 'qafix05_%'"))
        conn.execute(text('DELETE FROM qa.agent_memory WHERE user_id BETWEEN :a AND :b'),
                     {'a': UID_MIN, 'b': UID_MAX})
        conn.execute(text('DELETE FROM qa.agent_item WHERE session_id IN '
                          '(SELECT id FROM qa.agent_session WHERE user_id BETWEEN :a AND :b)'),
                     {'a': UID_MIN, 'b': UID_MAX})
        conn.execute(text('DELETE FROM qa.agent_session WHERE user_id BETWEEN :a AND :b'),
                     {'a': UID_MIN, 'b': UID_MAX})
        if conv_ids:
            conn.execute(text('DELETE FROM ad_chat.chat_task_draft '
                              'WHERE conversation_id = ANY(:c)'), {'c': conv_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_message '
                              'WHERE conversation_id = ANY(:c)'), {'c': conv_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_member '
                              'WHERE conversation_id = ANY(:c)'), {'c': conv_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_conversation '
                              'WHERE id = ANY(:c)'), {'c': conv_ids})
        conn.execute(text(
            "DELETE FROM ad_chat.chat_task_draft WHERE created_by LIKE 'qafix05_%'"))
        task_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_task WHERE creator_login LIKE 'qafix05_%' "
            "OR owner_login LIKE 'qafix05_%'")).all()]
        if task_ids:
            for tbl in ('chat_task_notice', 'chat_task_receipt', 'chat_task_event'):
                conn.execute(text('DELETE FROM ad_chat.%s WHERE task_id = ANY(:t)' % tbl),
                             {'t': task_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_task WHERE id = ANY(:t)'),
                         {'t': task_ids})
        conn.execute(text(
            "DELETE FROM ad_chat.chat_action_draft WHERE actor_login LIKE 'qafix05_%'"))
        conn.execute(text(
            "DELETE FROM ad_chat.action_run WHERE actor_login LIKE 'qafix05_%'"))


def make_client(holder, *, actions=False, agent=False):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.chat import api as chat_api
    from app.core.deps import get_current_actor
    from app.office import api as office_api

    app = FastAPI()
    app.include_router(office_api.router, prefix='/api')
    app.include_router(chat_api.router, prefix='/api')
    if actions:
        from app.actions import api as actions_api

        app.include_router(actions_api.router, prefix='/api')
    if agent:
        from app.agent import api as agent_api

        app.include_router(agent_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)


def events(client, payload):
    with client.stream('POST', '/api/office/secretary/turns', json=payload) as r:
        assert r.status_code == 200, r.read()
        raw = ''.join(r.iter_text())
    out = []
    for block in raw.split('\n\n'):
        for line in block.splitlines():
            if line.startswith('data: '):
                out.append(json.loads(line[len('data: '):]))
    return out


def ev_of(events_list, typ):
    return next(e for e in events_list if e.get('type') == typ)


def ok_llm(messages, model=None, max_tokens=None, extra_body=None):
    return json.dumps({'answer': '已按本轮证据回答。', 'citations': [], 'unsure': False},
                      ensure_ascii=False)
