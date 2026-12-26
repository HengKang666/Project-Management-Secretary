# -*- coding: utf-8 -*-
"""ADM-01 测试共用工具：测试身份/清理/造数，只动 adm01_* 与 T-ADM01-* 数据。"""
from __future__ import annotations

import json

from sqlalchemy import text

from app.core.database import chat_engine
from app.office import init as office_init
from app.office import intent as office_intent


class Actor:
    type = 'user'

    def __init__(self, username='adm01_admin', user_id=8951, is_admin=False, role='user',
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
    from app.actions import audit_api as action_audit

    action_audit.ensure_schema()


def clean() -> None:
    office_init.ensure()
    with chat_engine.begin() as conn:
        run_ids = [str(r[0]) for r in conn.execute(text(
            "SELECT id FROM qa.agent_run WHERE user_id BETWEEN 8951 AND 8999 "
            "OR route_trace->>'test_marker' = 'T-ADM01' "
            "OR answer_snapshot->>'test_marker' = 'T-ADM01'")).all()]
        if run_ids:
            conn.execute(text('DELETE FROM office.run_citation '
                              'WHERE run_id = ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
            conn.execute(text('DELETE FROM office.module_run '
                              'WHERE run_id = ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
            conn.execute(text('DELETE FROM qa.agent_span '
                              'WHERE run_id = ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
            conn.execute(text('DELETE FROM qa.agent_run '
                              'WHERE id = ANY(CAST(:r AS uuid[]))'), {'r': run_ids})
        # 动作账本/告警/审计（只删本套数据）
        a_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM ad_chat.action_run WHERE actor_login LIKE 'adm01_%' "
            "OR action_id LIKE 'T-ADM01-%'")).all()]
        if a_ids:
            conn.execute(text('DELETE FROM ad_chat.action_alert WHERE run_id = ANY(:i)'),
                         {'i': a_ids})
            conn.execute(text('DELETE FROM office.action_gate WHERE action_run_id = ANY(:i)'),
                         {'i': a_ids})
            conn.execute(text('DELETE FROM ad_chat.action_run WHERE id = ANY(:i)'), {'i': a_ids})
        conn.execute(text("DELETE FROM ad_chat.action_alert "
                          "WHERE recipient_login LIKE 'adm01_%'"))
        conn.execute(text("DELETE FROM base.app_user WHERE username LIKE 'adm01_%'"))
        conn.execute(text(
            "DELETE FROM base.audit_log WHERE actor_name LIKE 'adm01_%' "
            "OR resource_name LIKE 'T-ADM01-%' OR detail::text LIKE '%T-ADM01-%'"))
        conn.execute(text(
            "DELETE FROM office.config_gap WHERE user_login LIKE 'adm01_%' "
            "OR missing_ref LIKE 'T-ADM01-%' OR question LIKE 'T-ADM01-%'"))
        # 意图路由测试规则与自动发布出来的 routes 快照（默认种子也清，避免污染后续用例）
        conn.execute(text(
            "DELETE FROM office.intent_rule WHERE "
            "(code = ANY(:codes) AND updated_by = 'seed') OR code LIKE 'T-ADM01-%'"),
            {'codes': list(office_intent.DEFAULT_CODES)})
        rel_ids = [int(r[0]) for r in conn.execute(text(
            "SELECT id FROM office.cfg_release WHERE domain = 'routes' "
            "AND note LIKE 'intent_rule.%T-ADM01-%'")).all()]
        if rel_ids:
            cur = conn.execute(text(
                "SELECT release_id FROM office.cfg_active WHERE domain = 'routes'"
            )).scalar()
            if cur is not None and int(cur) in rel_ids:
                prev = conn.execute(text(
                    "SELECT id FROM office.cfg_release WHERE domain = 'routes' "
                    "AND id <> ALL(:ids) ORDER BY id DESC LIMIT 1"), {'ids': rel_ids}).scalar()
                if prev is None:
                    conn.execute(text(
                        "DELETE FROM office.cfg_active WHERE domain = 'routes'"))
                else:
                    conn.execute(text(
                        "UPDATE office.cfg_active SET release_id = :r, updated_at = now() "
                        "WHERE domain = 'routes'"), {'r': int(prev)})
            conn.execute(text(
                'DELETE FROM office.cfg_release WHERE id = ANY(:ids)'), {'ids': rel_ids})


def make_client(holder):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.core.deps import get_current_actor
    from app.office import admin_api, api as office_api

    app = FastAPI()
    app.include_router(admin_api.router, prefix='/api')
    app.include_router(office_api.router, prefix='/api')
    app.dependency_overrides[get_current_actor] = lambda: holder['actor']
    return TestClient(app)


def insert_user(user_id: int = 8991, username: str = 'adm01_login',
                role: str = 'user') -> int:
    with chat_engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO base.app_user (id, username, display_name, password_hash, status, role)
            VALUES (:i, :u, :u, 'x', 'active', :r)
            ON CONFLICT (id) DO UPDATE SET username = EXCLUDED.username,
                role = EXCLUDED.role, status = 'active'"""),
            {'i': int(user_id), 'u': username, 'r': role})
    return int(user_id)


def insert_action_run(*, actor_login='adm01_actor', action_id='T-ADM01-ACT',
                      status='failed', error='', params=None, created_at=None,
                      draft_id=None, run_id=None, object_type='work_order',
                      object_id='101', reconcile=None) -> int:
    with chat_engine.begin() as conn:
        return int(conn.execute(text("""
            INSERT INTO ad_chat.action_run
                (action_id, actor_login, idempotency_key, params, params_hash, status, error,
                 created_at, updated_at, draft_id, run_id, object_type, object_id, reconcile)
            VALUES (:a, :l, '', CAST(:p AS jsonb), '', :s, :e,
                    COALESCE(CAST(:at AS timestamptz), now()),
                    COALESCE(CAST(:at AS timestamptz), now()), :d, CAST(:r AS uuid),
                    :ot, :oi, CAST(:rec AS jsonb))
            RETURNING id"""), {
            'a': action_id, 'l': actor_login, 'p': json.dumps(params or {}, ensure_ascii=False),
            's': status, 'e': error, 'at': created_at, 'd': draft_id, 'r': run_id,
            'ot': object_type, 'oi': object_id,
            'rec': None if reconcile is None else json.dumps(reconcile, ensure_ascii=False),
        }).scalar())


def insert_gate(action_run_id: int, gate_no: int = 6, gate_code: str = 'result',
                status: str = 'failed', detail: dict | None = None) -> None:
    with chat_engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO office.action_gate (action_run_id, gate_no, gate_code, status, detail)
            VALUES (:r, :n, :c, :s, CAST(:d AS jsonb))
            ON CONFLICT (action_run_id, gate_no) DO UPDATE
               SET gate_code = EXCLUDED.gate_code, status = EXCLUDED.status,
                   detail = EXCLUDED.detail"""),
            {'r': int(action_run_id), 'n': int(gate_no), 'c': gate_code, 's': status,
             'd': json.dumps(detail or {}, ensure_ascii=False)})


def insert_audit(*, actor='adm01_actor', action='config.publish', result='success',
                 resource_type='office_cfg_release', resource_id=None,
                 resource_name='T-ADM01-AUDIT', detail=None, created_at=None) -> int:
    with chat_engine.begin() as conn:
        return int(conn.execute(text("""
            INSERT INTO base.audit_log
                (actor_type, actor_id, actor_name, action, resource_type, resource_id,
                 resource_name, detail, result, created_at)
            VALUES ('user', NULL, :actor, :action, :rt, :rid, :rn, CAST(:d AS jsonb), :res,
                    COALESCE(CAST(:at AS timestamptz), now()))
            RETURNING id"""), {
            'actor': actor, 'action': action, 'rt': resource_type, 'rid': resource_id,
            'rn': resource_name, 'd': json.dumps(detail or {}, ensure_ascii=False),
            'res': result, 'at': created_at}).scalar())


def insert_gap(*, user_login='adm01_user', kind='metric', ref='T-ADM01-METRIC',
               question='T-ADM01 问一个没配置的指标', run_id=None) -> int:
    with chat_engine.begin() as conn:
        return int(conn.execute(text("""
            INSERT INTO office.config_gap
                (user_id, user_login, question, missing_kind, missing_ref, detail, status, run_id)
            VALUES (8951, :l, :q, :k, :r, '{}'::jsonb, 'open', CAST(:rid AS uuid))
            RETURNING id"""), {'l': user_login, 'q': question, 'k': kind, 'r': ref,
                               'rid': run_id}).scalar())


def insert_alert(run_id: int, *, recipient='adm01_admin', title='T-ADM01 告警',
                 content='T-ADM01 未对账', read: bool = False) -> int:
    with chat_engine.begin() as conn:
        return int(conn.execute(text("""
            INSERT INTO ad_chat.action_alert (run_id, recipient_login, title, content, read_at)
            VALUES (:r, :rec, :t, :c, CASE WHEN :rd THEN now() ELSE NULL END)
            RETURNING id"""), {'r': int(run_id), 'rec': recipient, 't': title, 'c': content,
                               'rd': bool(read)}).scalar())


def insert_run(*, user_id=8951, status='done', intent_code='data.query',
               route_trace=None, answer_snapshot=None, created_at=None) -> str:
    import uuid

    rid = str(uuid.uuid4())
    rt = dict(route_trace or {})
    rt['test_marker'] = 'T-ADM01'
    with chat_engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO qa.agent_run
                (id, session_id, user_id, model, status, error, tokens, ms, created_at,
                 intent_code, route_trace, answer_snapshot)
            VALUES (CAST(:i AS uuid), NULL, :u, 'test-model', :s, '', 0, 0,
                    COALESCE(CAST(:at AS timestamptz), now()), :ic,
                    CAST(:rt AS jsonb), CAST(:snap AS jsonb))"""), {
            'i': rid, 'u': int(user_id), 's': status, 'at': created_at,
            'ic': intent_code,
            'rt': json.dumps(rt, ensure_ascii=False),
            'snap': json.dumps(answer_snapshot or {}, ensure_ascii=False)})
    return rid
