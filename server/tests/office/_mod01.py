# -*- coding: utf-8 -*-
"""MOD-01 测试共用工具：测试身份、清理、SSE 事件解析。只动 mod01_* 数据。"""
from __future__ import annotations

import json
import shutil

from sqlalchemy import text

from app.core.database import chat_engine
from app.office import init as office_init
from app.office import intent as office_intent


class Actor:
    type = 'user'

    def __init__(self, username='mod01_user', user_id=8901, is_admin=False, role='user',
                 display_name=''):
        self.username = username
        self.display_name = display_name or username
        self.user_id = user_id
        self.is_admin = bool(is_admin)
        self.role_codes = [role]
        self.permissions = {'search:query'}


def seed() -> None:
    office_init.ensure()
    office_intent.ensure_default_rules()


def clean() -> None:
    office_init.ensure()
    with chat_engine.begin() as conn:
        run_ids = [str(r[0]) for r in conn.execute(text(
            'SELECT id FROM qa.agent_run WHERE user_id BETWEEN 8901 AND 8999')).all()]
        conv_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_conversation WHERE creator_login LIKE 'mod01_%'"
        )).all()]
        if run_ids:
            conn.execute(text('DELETE FROM office.run_citation '
                              'WHERE run_id = ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
            conn.execute(text('DELETE FROM office.module_run '
                              'WHERE run_id = ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
            conn.execute(text('DELETE FROM qa.agent_span '
                              'WHERE run_id = ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
            conn.execute(text('DELETE FROM office.feedback_event '
                              'WHERE run_id = ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
            conn.execute(text('DELETE FROM qa.agent_run '
                              'WHERE id = ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
        conn.execute(text(
            'DELETE FROM office.feedback_event WHERE user_id BETWEEN 8901 AND 8999'))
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
            "DELETE FROM ad_chat.chat_task_draft WHERE created_by LIKE 'mod01_%'"))
        task_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.chat_task WHERE creator_login LIKE 'mod01_%' "
            "OR owner_login LIKE 'mod01_%'")).all()]
        if task_ids:
            for tbl in ('chat_task_notice', 'chat_task_receipt', 'chat_task_event'):
                conn.execute(text('DELETE FROM ad_chat.%s WHERE task_id = ANY(:t)' % tbl),
                             {'t': task_ids})
            conn.execute(text('DELETE FROM ad_chat.chat_task WHERE id = ANY(:t)'),
                         {'t': task_ids})
        conn.execute(text(
            "DELETE FROM ad_chat.chat_action_draft WHERE actor_login LIKE 'mod01_%'"))
        conn.execute(text("DELETE FROM ad_chat.action_run WHERE actor_login LIKE 'mod01_%'"))
        conn.execute(text("DELETE FROM ad_chat.suizhou_token WHERE login LIKE 'mod01_%'"))
        conn.execute(text('DELETE FROM qa.agent_session WHERE user_id BETWEEN 8901 AND 8999'))
        conn.execute(text("DELETE FROM audit_log WHERE actor_name LIKE 'mod01_%'"))
        doc_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM kb.document WHERE filename LIKE 'MOD01-%'")).all()]
        if doc_ids:
            conn.execute(text('DELETE FROM kb.document_chunk WHERE doc_id = ANY(:d)'),
                         {'d': doc_ids})
            conn.execute(text('DELETE FROM office.doc_policy WHERE doc_id = ANY(:d)'),
                         {'d': doc_ids})
            conn.execute(text('DELETE FROM kb.document WHERE id = ANY(:d)'), {'d': doc_ids})
        conn.execute(text("DELETE FROM kb.knowledge_base WHERE name = 'MOD01-KB'"))
        conn.execute(text("DELETE FROM office.doc_policy WHERE updated_by = 'mod01_test'"))
        conn.execute(text("DELETE FROM office.function_grant WHERE updated_by = 'mod01_test'"))
    try:
        from app.secretary import doc_files

        for uid in range(8901, 9000):
            shutil.rmtree(doc_files.ROOT / ('u%d' % uid), ignore_errors=True)
    except Exception:                                   # noqa: BLE001
        pass


def make_client(holder, *, actions=False):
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
