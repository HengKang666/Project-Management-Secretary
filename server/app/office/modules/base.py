# -*- coding: utf-8 -*-
"""B08 模块适配统一基座：`ModuleResult`、模块记账（module_run）、引用落库、
运行（qa.agent_run）收尾、模块功能码门禁。

`ModuleResult` 就是运行时证据字典（status/summary/facts/citations/cards/missing/
unsure/tools/skip_llm/skip_module_run/silent），既有 runtime 与模块共用同一形状。
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import text

from app.core.database import chat_engine

logger = logging.getLogger(__name__)

MODULE_FUNCTION = {
    'data': 'office.module.data_query',
    'analysis': 'office.module.analysis',
    'prescreen': 'office.module.prescreen',
    'alert': 'office.module.alert',
    'writing': 'office.module.writing',
    'action': 'office.module.action',
    'task': 'office.module.task',
    'kb': 'office.module.kb',
}

ALLOWED_CARD_TYPES = ('answer', 'data_table', 'data_chart', 'doc', 'task', 'confirm', 'error',
                      'case')


def jsonable(value):
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(x) for x in value]
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


class ModuleResult(dict):
    """统一模块结果（同时是运行时证据字典）。"""

    def mark_recorded(self) -> 'ModuleResult':
        self['skip_module_run'] = True
        return self


def new_result(route=None) -> ModuleResult:
    route = route or {}
    return ModuleResult({
        'intent_code': route.get('intent_code') or '',
        'module': route.get('module') or '',
        'status': 'done', 'summary': '', 'facts': {}, 'citations': [], 'cards': [],
        'missing': list(route.get('missing_slots') or []), 'unsure': False,
        'tools': [], 'skip_llm': False, 'skip_module_run': False, 'silent': False,
    })


def metric_citation(metric: dict) -> dict:
    return {'citation_type': 'metric', 'ref_id': metric.get('version_id'),
            'title': metric.get('name') or metric.get('code') or '',
            'version_no': str(metric.get('version_no') or ''),
            'snippet': str(metric.get('definition') or '')[:1000],
            'locator': {'metric_code': metric.get('code') or '',
                        'unit': metric.get('unit') or '',
                        'system_code': metric.get('system_code') or '',
                        'system_name': metric.get('system_name') or ''}}


def module_function(module: str) -> str:
    return MODULE_FUNCTION.get(str(module or ''), '')


def denied_function(actor, module: str) -> str:
    """返回被拒的功能码；允许或无功能码约束时返回空串。"""
    fn = module_function(module)
    if not fn:
        return ''
    try:
        from app.office import policy as office_policy

        return '' if office_policy.function_allowed(actor, fn) else fn
    except Exception as exc:                            # noqa: BLE001 - 判定异常按拒绝
        logger.warning('office module function check failed %s: %s', module, exc)
        return fn


def record_module_run(run_id: str, module: str, inp: dict, output: dict, status: str,
                      error: str = '', elapsed_ms: int = 0) -> None:
    allowed = ('data', 'analysis', 'prescreen', 'alert', 'writing', 'action', 'task', 'kb',
               'memory', 'case')
    if module not in allowed or not run_id:
        return
    st = status if status in ('running', 'done', 'failed', 'ask') else 'done'
    try:
        with chat_engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO office.module_run
                    (run_id, module, input, output, status, error, elapsed_ms)
                VALUES (CAST(:r AS uuid), :m, CAST(:i AS jsonb), CAST(:o AS jsonb),
                        :s, :e, :ms)"""), {
                'r': str(run_id), 'm': module,
                'i': json.dumps(inp or {}, ensure_ascii=False, default=str)[:20000],
                'o': json.dumps(output or {}, ensure_ascii=False, default=str)[:60000],
                's': st, 'e': str(error or '')[:2000], 'ms': int(elapsed_ms or 0),
            })
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office module_run insert failed %s/%s: %s', run_id, module, exc)


def insert_citations(run_id: str, citations: list[dict]) -> list[dict]:
    """引用写 office.run_citation（seq 由调用方给或从 1 递增）；返回带 id 的列表。"""
    out: list[dict] = []
    if not citations or not run_id:
        return out
    try:
        with chat_engine.begin() as conn:
            for i, c in enumerate(citations, 1):
                seq = c.get('seq') if isinstance(c.get('seq'), int) else i
                ctype = str(c.get('citation_type') or 'chunk')
                if ctype not in ('doc', 'chunk', 'metric', 'dataset', 'tool', 'api', 'rule'):
                    ctype = 'chunk'
                row = conn.execute(text("""
                    INSERT INTO office.run_citation
                        (run_id, seq, citation_type, ref_id, doc_id, chunk_id, version_no,
                         title, snippet, locator, release_id)
                    VALUES (CAST(:r AS uuid), :seq, :ct, :rid, :did, :cid, :vn,
                            :title, :snip, CAST(:loc AS jsonb), :rel)
                    ON CONFLICT (run_id, seq) DO NOTHING
                    RETURNING id"""), {
                    'r': str(run_id), 'seq': seq, 'ct': ctype,
                    'rid': c.get('ref_id'), 'did': c.get('doc_id'),
                    'cid': c.get('chunk_id'), 'vn': str(c.get('version_no') or ''),
                    'title': str(c.get('title') or '')[:500],
                    'snip': str(c.get('snippet') or '')[:4000],
                    'loc': json.dumps(c.get('locator') or {}, ensure_ascii=False, default=str),
                    'rel': c.get('release_id'),
                }).mappings().first()
                if row is None:
                    row = conn.execute(text(
                        'SELECT id FROM office.run_citation WHERE run_id = CAST(:r AS uuid) '
                        'AND seq = :seq'), {'r': str(run_id), 'seq': seq}).mappings().first()
                norm = dict(c)
                norm['seq'] = seq
                norm['citation_type'] = ctype
                norm['id'] = int(row['id']) if row else None
                norm['run_id'] = str(run_id)
                out.append(norm)
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office run citations insert failed %s: %s', run_id, exc)
        out = []
    return out


def model_name() -> str:
    try:
        from app.agent import config as agent_config

        return str(agent_config.llm()[2] or '')
    except Exception:                                   # noqa: BLE001
        return ''


def start_run(actor, model: str = '') -> str:
    """为 HTTP 模块调用建一条 qa.agent_run（无会话），返回 run_id。"""
    run_id = str(uuid.uuid4())
    try:
        with chat_engine.begin() as conn:
            conn.execute(text(
                'INSERT INTO qa.agent_run (id, session_id, user_id, model, status) '
                "VALUES (CAST(:i AS uuid), NULL, :u, :m, 'running')"),
                {'i': run_id, 'u': int(getattr(actor, 'user_id', 0) or 0),
                 'm': model or ''})
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office start_run failed: %s', exc)
    return run_id


def finish_run(run_id: str, *, actor, module: str, answer: str, citations: list[dict],
               model: str = '', guard_status: str = 'skipped', status: str = 'done',
               intent_code: str = '', release_batch_id=None, context_version=None,
               error: str = '', ms: int = 0) -> None:
    """收尾 HTTP 模块 run：route_trace/answer_snapshot/answer 快照（供回放与反馈）。"""
    if not run_id:
        return
    route = {'route_code': intent_code or module, 'intent_code': intent_code or module,
             'intent_rule_code': '', 'confidence': 0.0, 'matched_by': 'module_api',
             'missing_slots': [], 'module': module}
    snapshot = {
        'answer_text': (answer or '')[:2000],
        'citations': [{'seq': c.get('seq'), 'citation_type': c.get('citation_type'),
                       'ref_id': c.get('ref_id'), 'doc_id': c.get('doc_id'),
                       'chunk_id': c.get('chunk_id'), 'title': c.get('title') or '',
                       'version_no': c.get('version_no') or '',
                       'snippet': (c.get('snippet') or '')[:450]} for c in citations],
        'route': route, 'module': module, 'model': model or '',
        'config_version': context_version or {}, 'version_captured': 'run_start',
        'guard': guard_status, 'status': status,
    }
    try:
        from psycopg.types.json import Jsonb

        from app.agent import db as agent_db

        agent_db.execute(
            'update qa.agent_run set status=%s, error=%s, tokens=%s, ms=%s, '
            'intent_code=%s, confidence=%s, route_trace=%s, release_batch_id=%s, '
            'answer_snapshot=%s, context_version=%s, finished_at=now() where id=%s',
            (status, (error or '')[:2000], 0, int(ms or 0), intent_code or module, 0,
             Jsonb({**route, 'guard': {'model': guard_status}}),
             str(release_batch_id) if release_batch_id else None,
             Jsonb(jsonable(snapshot)), Jsonb(jsonable(context_version or {})),
             str(run_id)))
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office finish_run failed %s: %s', run_id, exc)
