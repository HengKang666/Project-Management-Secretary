# -*- coding: utf-8 -*-
"""智能分析模块（MOD-AN-01）：包装 analysis_engine 并写 office.module_run。

对外模块签名（供 RUN-01/B08 直接调用）：
  run(actor, params, run_id=None) -> dict
  get_run(actor, run_id) -> dict
params 与 POST /api/office/analysis 的 JSON 一致：
  {question?, metrics?, dims?, period?, compare?, filters?, analysis_type?, limit?}
"""
from __future__ import annotations

import json
import time
import uuid

from sqlalchemy import text

from app.core.database import chat_engine
from app.office import semantic as office_semantic
from app.office.modules import analysis_engine
from app.office.semantic import SemanticError


def _jsonb(value) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


def _login(actor) -> str:
    return str(getattr(actor, 'username', '') or '')


def _record_run(run_id: str, module_input: dict, output: dict, status: str,
                elapsed_ms: int, error: str = '') -> None:
    try:
        with chat_engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO office.module_run
                    (run_id, module, input, output, status, error, elapsed_ms)
                VALUES (CAST(:run AS uuid), 'analysis', CAST(:inp AS jsonb),
                        CAST(:out AS jsonb), :status, :err, :ms)"""), {
                'run': run_id, 'inp': _jsonb(module_input), 'out': _jsonb(output),
                'status': status, 'err': (error or '')[:2000], 'ms': int(elapsed_ms),
            })
    except Exception:                                   # noqa: BLE001 - 记账失败不影响分析返回
        pass


def run(actor, params: dict, run_id: str | None = None) -> dict:
    """执行智能分析；失败抛 SemanticError（越权/口径错误）或 AnalysisError（参数）。"""
    started = time.perf_counter()
    run_id = str(run_id or uuid.uuid4())
    raw_params = dict(params or {})
    result = analysis_engine.analyze(actor, raw_params)
    out = dict(result)
    out['run_id'] = run_id
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    status_col = 'done' if out.get('status') == 'ok' else 'ask'
    _record_run(run_id, {'actor_login': _login(actor),
                         'params': out.get('params') or raw_params,
                         'raw_params': raw_params}, out, status_col, elapsed_ms)
    return out


def get_run(actor, run_id: str) -> dict:
    try:
        uuid.UUID(str(run_id))
    except (ValueError, TypeError):
        raise analysis_engine.AnalysisError(404, 'RUN_NOT_FOUND', '分析记录不存在')
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            "SELECT id, input, output, status, error, elapsed_ms, created_at "
            "FROM office.module_run WHERE run_id = CAST(:r AS uuid) "
            "AND module = 'analysis' ORDER BY id DESC LIMIT 1"), {'r': str(run_id)}
        ).mappings().first()
    if not row:
        raise analysis_engine.AnalysisError(404, 'RUN_NOT_FOUND', '分析记录不存在')
    inp = row.get('input') or {}
    owner = str(inp.get('actor_login') or '')
    if owner != _login(actor) and not office_semantic._is_admin_actor(actor):
        raise analysis_engine.AnalysisError(403, 'NOT_RUN_OWNER', '只能查看自己的分析记录')
    output = dict(row.get('output') or {})
    output['run_id'] = str(run_id)
    output['elapsed_ms'] = row.get('elapsed_ms')
    created = row.get('created_at')
    output['created_at'] = created.isoformat() if hasattr(created, 'isoformat') else None
    return output
