# -*- coding: utf-8 -*-
"""智能预审模块（DATA-02）：按 active rules 快照求值并写 office.module_run。"""
from __future__ import annotations

import json
import time
import uuid

from sqlalchemy import text

from app.core.database import chat_engine
from app.office import rules as office_rules
from app.office import semantic as office_semantic


def _jsonb(value) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


def _record_run(run_id: str, module_input: dict, output: dict, status: str,
                elapsed_ms: int, error: str = '') -> None:
    try:
        with chat_engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO office.module_run
                    (run_id, module, input, output, status, error, elapsed_ms)
                VALUES (CAST(:run AS uuid), 'prescreen', CAST(:inp AS jsonb),
                        CAST(:out AS jsonb), :status, :err, :ms)"""), {
                'run': run_id, 'inp': _jsonb(module_input), 'out': _jsonb(output),
                'status': status, 'err': (error or '')[:2000], 'ms': int(elapsed_ms),
            })
    except Exception:                                   # noqa: BLE001 - 记账失败不影响预审返回
        pass


def _login(actor) -> str:
    return str(getattr(actor, 'username', '') or '')


def _is_admin(actor) -> bool:
    return bool(office_semantic._is_admin_actor(actor))


def run(actor, object_type: str, object_id=None, payload=None, rule_kind: str = 'prescreen',
        run_id: str | None = None) -> dict:
    """执行预审。payload 优先；缺省时按 object_type/object_id 从登记数据集取对象。"""
    started = time.perf_counter()
    run_id = str(run_id or uuid.uuid4())
    kind = str(rule_kind or 'prescreen').strip() or 'prescreen'
    obj_type = str(object_type or '').strip()
    input_obj = {
        'actor_login': _login(actor), 'object_type': obj_type,
        'object_id': None if object_id is None else str(object_id),
        'rule_kind': kind,
        'payload': office_rules.jsonable(payload) if payload is not None else None,
    }
    if payload is not None and not isinstance(payload, dict):
        raise office_rules.RuleEvalError(400, 'BAD_REQUEST', 'payload 必须是对象')
    if payload is None and object_id is None:
        raise office_rules.RuleEvalError(400, 'BAD_REQUEST', '缺少 payload 或 object_id')
    if not obj_type:
        raise office_rules.RuleEvalError(400, 'BAD_REQUEST', '缺少 object_type')

    items = office_rules.load_active_rules(kind)
    if not items:
        output = {
            'status': 'not_configured', 'message': '未配置规则，不审', 'pass': True,
            'blocked': False, 'findings': [], 'checked_rules': [], 'errors': [],
            'object_type': obj_type,
            'object_id': None if object_id is None else str(object_id),
            'rule_kind': kind, 'run_id': run_id,
        }
        _record_run(run_id, input_obj, output, 'done',
                    int((time.perf_counter() - started) * 1000))
        return output

    facts = dict(payload) if isinstance(payload, dict) else None
    if facts is None:
        facts = office_rules.load_object_facts(actor, obj_type, object_id)
        input_obj['payload'] = office_rules.jsonable(facts)

    result = office_rules.evaluate_rules(kind, actor, facts=facts)
    findings = result.get('findings') or []
    output = {
        'status': 'ok',
        'pass': len(findings) == 0,
        'blocked': len(findings) > 0,
        'findings': findings,
        'checked_rules': result.get('checked_rules') or [],
        'errors': result.get('errors') or [],
        'object_type': obj_type,
        'object_id': None if object_id is None else str(object_id),
        'rule_kind': kind,
        'run_id': run_id,
        'message': ('命中 %d 条规则' % len(findings)) if findings else '未命中任何规则',
    }
    _record_run(run_id, input_obj, output, 'done',
                int((time.perf_counter() - started) * 1000))
    return output


def get_run(actor, run_id: str) -> dict:
    try:
        uuid.UUID(str(run_id))
    except (ValueError, TypeError):
        raise office_rules.RuleEvalError(404, 'RUN_NOT_FOUND', '预审记录不存在')
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            "SELECT id, input, output, status, error, elapsed_ms, created_at "
            "FROM office.module_run WHERE run_id = CAST(:r AS uuid) "
            "AND module = 'prescreen' ORDER BY id DESC LIMIT 1"), {'r': str(run_id)}
        ).mappings().first()
    if not row:
        raise office_rules.RuleEvalError(404, 'RUN_NOT_FOUND', '预审记录不存在')
    inp = row.get('input') or {}
    owner = str(inp.get('actor_login') or '')
    if owner != _login(actor) and not _is_admin(actor):
        raise office_rules.RuleEvalError(403, 'NOT_RUN_OWNER', '只能查看自己的预审记录')
    output = dict(row.get('output') or {})
    output['run_id'] = str(run_id)
    output['status_db'] = row.get('status')
    output['elapsed_ms'] = row.get('elapsed_ms')
    created = row.get('created_at')
    output['created_at'] = created.isoformat() if hasattr(created, 'isoformat') else None
    return output
