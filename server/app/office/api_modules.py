# -*- coding: utf-8 -*-
"""我的秘书 / 运行回放子路由（RUN-01）：`/api/office`。

- `POST /api/office/secretary/turns`（SSE）     我的秘书对话（首页输入同一入口）
- `POST /api/office/secretary/stop`            停止本人正在跑的一轮
- `GET  /api/office/runs`                       我的运行列表
- `GET  /api/office/runs/{run_id}`              运行详情（run/spans/citations/module_runs/actions/版本）
- `GET  /api/office/runs/{run_id}/replay`       回放快照
"""
from __future__ import annotations

import json
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import text

from app.core.database import SessionLocal, chat_engine
from app.core.deps import CurrentActor, get_current_actor
from app.office import policy as office_policy
from app.office import runtime as office_runtime
from app.office.modules import base as module_base

router = APIRouter(prefix='/office', tags=['办公平台-我的秘书'])
_CHAT_FUNCTION = 'office.chat'
logger = logging.getLogger(__name__)


class TurnIn(BaseModel):
    text: str = ''
    file_ids: list[str] = []
    todo_ref: str | dict | None = None
    draft_id: int | None = None
    conversation_id: int | None = None
    client_msg_id: str = ''


class StopIn(BaseModel):
    run_id: str = ''


def _err(status: int, code: str, message: str):
    raise HTTPException(status_code=status, detail={'code': code, 'message': message})


def _jsonable(d):
    if isinstance(d, dict):
        return {k: _jsonable(v) for k, v in d.items()}
    if isinstance(d, (list, tuple)):
        return [_jsonable(x) for x in d]
    if hasattr(d, 'isoformat'):
        return d.isoformat()
    try:
        import uuid as _uuid
        if isinstance(d, _uuid.UUID):
            return str(d)
    except Exception:                                   # noqa: BLE001
        pass
    return d


def _load_run(run_id: str, actor) -> dict:
    try:
        import uuid as _uuid
        _uuid.UUID(str(run_id))
    except (ValueError, TypeError):
        _err(404, 'RUN_NOT_FOUND', '没有这条运行')
    with chat_engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM qa.agent_run WHERE id = CAST(:r AS uuid)'),
                           {'r': str(run_id)}).mappings().first()
    if row is None:
        _err(404, 'RUN_NOT_FOUND', '没有这条运行')
    run = _jsonable(dict(row))
    uid = int(getattr(actor, 'user_id', 0) or 0)
    is_admin = bool(getattr(actor, 'is_admin', False)) or office_policy.function_allowed(
        actor, 'office.admin.audit')
    if not is_admin and int(run.get('user_id') or 0) != uid:
        _err(403, 'NOT_RUN_OWNER', '只能查看自己的运行')
    return run


def _spans(run_id: str) -> list[dict]:
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            'SELECT id, run_id, seq, kind, name, parent_id, call_id, input, output, ms, '
            'level, created_at, tool_def_id, action_run_id FROM qa.agent_span '
            'WHERE run_id = CAST(:r AS uuid) ORDER BY id'), {'r': str(run_id)}).mappings().all()
    return [_jsonable(dict(r)) for r in rows]


def _citations(run_id: str) -> list[dict]:
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            'SELECT id, run_id, seq, citation_type, ref_id, doc_id, chunk_id, version_no, '
            'title, snippet, locator, release_id, created_at FROM office.run_citation '
            'WHERE run_id = CAST(:r AS uuid) ORDER BY seq'), {'r': str(run_id)}).mappings().all()
    return [_jsonable(dict(r)) for r in rows]


def _module_runs(run_id: str) -> list[dict]:
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            'SELECT id, run_id, module, input, output, status, error, elapsed_ms, created_at '
            'FROM office.module_run WHERE run_id = CAST(:r AS uuid) ORDER BY id'),
            {'r': str(run_id)}).mappings().all()
    return [_jsonable(dict(r)) for r in rows]


def _actions(run_id: str) -> list[dict]:
    try:
        with chat_engine.connect() as conn:
            drafts = conn.execute(text(
                'SELECT * FROM ad_chat.chat_action_draft WHERE run_id = CAST(:r AS uuid) '
                'ORDER BY id'), {'r': str(run_id)}).mappings().all()
            runs = conn.execute(text(
                'SELECT * FROM ad_chat.action_run WHERE run_id = CAST(:r AS uuid) '
                'ORDER BY id'), {'r': str(run_id)}).mappings().all()
            draft_ids = [int(d['id']) for d in drafts]
            by_draft = []
            if draft_ids:
                by_draft = conn.execute(text(
                    'SELECT * FROM ad_chat.action_run WHERE draft_id = ANY(:ids) '
                    'ORDER BY id'), {'ids': draft_ids}).mappings().all()
    except Exception:                                   # noqa: BLE001
        return []
    by_draft_ids: dict[int, list[dict]] = {}
    for r in by_draft:
        by_draft_ids.setdefault(int(r.get('draft_id') or 0), []).append(dict(r))
    out: list[dict] = []
    for d in drafts:
        item = dict(d)
        item['kind'] = 'action_draft'
        item['action_runs'] = by_draft_ids.get(int(d['id']), [])
        out.append(item)
    for r in runs:
        item = dict(r)
        item['kind'] = 'action_run'
        out.append(item)
    return _jsonable(out)


def _release(run: dict) -> dict:
    batch = run.get('release_batch_id')
    out = {'release_batch_id': str(batch) if batch else None, 'domains': [],
           'context_version': run.get('context_version') or {}}
    if not batch:
        return out
    try:
        with chat_engine.connect() as conn:
            rows = conn.execute(text(
                'SELECT id, batch_id, domain, version_no, checksum, note, published_by, '
                'published_at FROM office.cfg_release WHERE batch_id = CAST(:b AS uuid) '
                'ORDER BY domain'), {'b': str(batch)}).mappings().all()
        out['domains'] = [_jsonable(dict(r)) for r in rows]
    except Exception:                                   # noqa: BLE001
        pass
    return out


def _detail(run_id: str, actor) -> dict:
    run = _load_run(run_id, actor)
    return {
        'run': run,
        'route_trace': run.get('route_trace') or {},
        'spans': _spans(run_id),
        'citations': _citations(run_id),
        'module_runs': _module_runs(run_id),
        'actions': _actions(run_id),
        'release': _release(run),
        'answer_snapshot': run.get('answer_snapshot') or {},
    }


class _ChatOnly:
    pass


async def _sse(gen):
    async for ev in gen:
        yield 'data: ' + json.dumps(ev, ensure_ascii=False, default=str) + '\n\n'


@router.post('/secretary/turns', summary='我的秘书对话（SSE：run/route/text-delta/tool-call/citation/card/finish）')
async def secretary_turns(body: TurnIn,
                          actor: CurrentActor = Depends(
                              office_policy.require_function(_CHAT_FUNCTION))):
    text = (body.text or '').strip()
    if not text and not body.file_ids:
        _err(400, 'EMPTY', '输入内容不能为空')
    if not text and body.file_ids:
        text = '请阅读本轮文件并回答。'
    gen = office_runtime.turns_stream(
        actor, text=text, file_ids=body.file_ids, todo_ref=body.todo_ref,
        draft_id=body.draft_id, conversation_id=body.conversation_id,
        client_msg_id=body.client_msg_id or '')
    return StreamingResponse(_sse(gen), media_type='text/event-stream',
                             headers={'Cache-Control': 'no-cache',
                                      'X-Accel-Buffering': 'no'})


@router.post('/secretary/stop', summary='停止本人正在跑的一轮')
def secretary_stop(body: StopIn, actor: CurrentActor = Depends(get_current_actor)):
    run_id = str(body.run_id or '').strip()
    if not run_id:
        _err(400, 'BAD_REQUEST', '缺少 run_id')
    try:
        import uuid as _uuid
        _uuid.UUID(run_id)
    except (ValueError, TypeError):
        _err(404, 'RUN_NOT_FOUND', '没有这条运行')
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            'SELECT user_id, status FROM qa.agent_run WHERE id = CAST(:r AS uuid)'),
            {'r': run_id}).mappings().first()
    if row is None:
        _err(404, 'RUN_NOT_FOUND', '没有这条运行')
    if int(row.get('user_id') or 0) != int(getattr(actor, 'user_id', 0) or 0):
        _err(403, 'NOT_RUN_OWNER', '只能停止自己的运行')
    office_runtime.stop(run_id)
    if str(row.get('status') or '') == 'running':
        try:
            from app.office import feedback_events as FE

            FE.record_cancel(
                actor, run_id=run_id, payload={'source_kind': 'stop'},
                context={'route': 'secretary'}, channel='secretary', dedupe_minutes=10)
        except Exception as exc:                        # noqa: BLE001 - 埋点失败不挡停止
            logger.warning('secretary_stop_feedback_failed run=%s: %s', run_id, exc)
    return {'ok': True}


@router.get('/runs', summary='我的运行列表')
def list_runs(session_id: str | None = None,
              limit: int = Query(20, ge=1, le=100),
              offset: int = Query(0, ge=0),
              actor: CurrentActor = Depends(get_current_actor)):
    uid = int(getattr(actor, 'user_id', 0) or 0)
    where = ['user_id = :u']
    params = {'u': uid, 'lim': int(limit), 'off': int(offset)}
    if session_id:
        try:
            import uuid as _uuid
            _uuid.UUID(session_id)
        except (ValueError, TypeError):
            return {'items': [], 'total': 0, 'limit': int(limit), 'offset': int(offset)}
        where.append('session_id = CAST(:s AS uuid)')
        params['s'] = session_id
    with chat_engine.connect() as conn:
        pts = ' AND '.join(where)
        total = int(conn.execute(text('SELECT count(*) FROM qa.agent_run WHERE ' + pts),
                                 params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT id, session_id, user_id, model, status, error, tokens, ms, created_at, '
            'conversation_id, intent_code, intent_rule_id, confidence, route_trace, '
            'release_batch_id, finished_at FROM qa.agent_run WHERE ' + pts +
            ' ORDER BY created_at DESC OFFSET :off LIMIT :lim'), params).mappings().all()
    items = []
    for r in rows:
        d = _jsonable(dict(r))
        rt = d.get('route_trace') or {}
        if isinstance(rt, str):
            try:
                rt = json.loads(rt)
            except ValueError:
                rt = {}
        d['route_code'] = (rt or {}).get('route_code') or d.get('intent_code') or ''
        d['intent_rule_code'] = (rt or {}).get('intent_rule_code') or ''
        items.append(d)
    return {'items': items, 'total': total, 'limit': int(limit), 'offset': int(offset)}


@router.get('/runs/{run_id}', summary='运行详情（本人或管理员；可回放）')
def get_run(run_id: str, actor: CurrentActor = Depends(get_current_actor)):
    return _detail(run_id, actor)


@router.get('/runs/{run_id}/replay', summary='运行回放快照（路由/引用/模块/动作/版本）')
def replay_run(run_id: str, actor: CurrentActor = Depends(get_current_actor)):
    d = _detail(run_id, actor)
    d['replay'] = True
    d['route'] = d.get('route_trace') or {}
    return d


# ── B08 智能写作 / 知识问答 / 引用原文 ─────────────────────────────────

class WritingIn(BaseModel):
    template_code: str = ''
    doc_type: str = ''
    topic: str = ''
    period: str | None = None
    title: str = ''
    data_refs: list | None = None
    sources: list | None = None
    format: str = 'docx'
    use_model: bool = True


class RenderIn(BaseModel):
    format: str = 'docx'


class KbAskIn(BaseModel):
    question: str = ''
    top_k: int = 6
    kb_ids: list[int] | None = None


def _module_guard(res: dict) -> str:
    st = str((res.get('facts') or {}).get('model_status') or '')
    if st == 'ok':
        return 'ok'
    if st == 'model_unavailable':
        return 'model_unavailable'
    if st == 'model_output_invalid':
        return 'model_output_invalid'
    return 'skipped'


@router.post('/writing/draft', summary='智能写作：按模板生成草稿（docx/md，带数据与引用，不改已有文档）')
def writing_draft(body: WritingIn, actor: CurrentActor = Depends(
        office_policy.require_function('office.module.writing'))):
    from app.office.modules import writing as office_writing

    params = body.model_dump()
    run_id = module_base.start_run(actor, module_base.model_name())
    res = office_writing.run(actor, params, run_id=run_id)
    facts = res.get('facts') or {}
    cites = module_base.insert_citations(run_id, res.get('citations') or [])
    module_base.finish_run(
        run_id, actor=actor, module='writing',
        intent_code='writing',
        answer=str(res.get('summary') or ''), citations=cites,
        model=module_base.model_name(), guard_status=_module_guard(res),
        status='failed' if res.get('status') == 'error' else 'done',
        error='' if res.get('status') != 'error' else str(res.get('summary') or ''))
    return {
        'run_id': run_id, 'status': res.get('status'),
        'template_code': facts.get('template_code') or '',
        'title': facts.get('title') or '',
        'draft': facts.get('draft'),
        'outline': facts.get('outline') or [],
        'citations': cites,
        'data': facts.get('data') or [],
        'kb': facts.get('kb') or {},
        'model_status': facts.get('model_status') or '',
        'message': str(res.get('summary') or ''),
    }


@router.get('/writing/{run_id}', summary='写作草稿与来源（本人或管理员）')
def writing_get(run_id: str, actor: CurrentActor = Depends(get_current_actor)):
    from app.office.modules import writing as office_writing

    try:
        return office_writing.get_run(actor, run_id)
    except LookupError:
        _err(404, 'RUN_NOT_FOUND', '写作记录不存在')
    except PermissionError:
        _err(403, 'NOT_RUN_OWNER', '只能查看自己的写作记录')


@router.post('/writing/{run_id}/render', summary='重新生成 docx/md 草稿文件')
def writing_render(run_id: str, body: RenderIn, actor: CurrentActor = Depends(get_current_actor)):
    from app.office.modules import writing as office_writing

    try:
        return office_writing.render(actor, run_id, body.format or 'docx')
    except LookupError:
        _err(404, 'RUN_NOT_FOUND', '写作记录不存在')
    except PermissionError:
        _err(403, 'NOT_RUN_OWNER', '只能重新生成自己的写作记录')
    except Exception as exc:                            # noqa: BLE001
        _err(400, 'RENDER_FAILED', '重新生成草稿失败：%s' % str(exc)[:200])


@router.post('/knowledge/ask', summary='知识问答（复用检索/引用 + doc_policy，未命中明说）')
def knowledge_ask(body: KbAskIn, actor: CurrentActor = Depends(
        office_policy.require_function('office.module.kb'))):
    from app.office.modules import kb as office_kb

    run_id = module_base.start_run(actor, module_base.model_name())
    started = time.perf_counter()
    res = office_kb.run(actor, {'question': body.question, 'top_k': body.top_k,
                               'kb_ids': body.kb_ids}, run_id=run_id)
    facts = res.get('facts') or {}
    kb = facts.get('kb') or {}
    module_base.record_module_run(
        run_id, 'kb', {'actor_login': str(getattr(actor, 'username', '') or ''),
                       'question': body.question, 'top_k': body.top_k,
                       'kb_ids': body.kb_ids},
        {'status': res.get('status'), 'summary': res.get('summary'), 'facts': facts},
        'done' if res.get('status') not in ('error',) else 'failed',
        error='' if res.get('status') != 'error' else str(res.get('summary') or ''),
        elapsed_ms=int((time.perf_counter() - started) * 1000))
    cites = module_base.insert_citations(run_id, res.get('citations') or [])
    module_base.finish_run(
        run_id, actor=actor, module='kb', intent_code='kb.ask',
        answer=str(res.get('summary') or ''), citations=cites,
        model='', guard_status='skipped',
        status='failed' if res.get('status') == 'error' else 'done',
        error='' if res.get('status') != 'error' else str(res.get('summary') or ''))
    return {
        'run_id': run_id, 'status': 'ok' if res.get('status') == 'done' else res.get('status'),
        'hit': bool(kb.get('hit')),
        'answer': str(res.get('summary') or ''),
        'citations': cites,
        'total': kb.get('total') or 0,
        'note': kb.get('note') or '',
    }


@router.get('/citations/{citation_id}', summary='引用原文片段（先过运行归属与文档可见性）')
def get_citation(citation_id: int, actor: CurrentActor = Depends(get_current_actor)):
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            'SELECT * FROM office.run_citation WHERE id = :i'), {'i': int(citation_id)}
        ).mappings().first()
        if row is None:
            _err(404, 'CITATION_NOT_FOUND', '引用不存在')
        c = _jsonable(dict(row))
        run = conn.execute(text(
            'SELECT user_id FROM qa.agent_run WHERE id = CAST(:r AS uuid)'),
            {'r': str(c.get('run_id') or '')}).mappings().first()
    uid = int(getattr(actor, 'user_id', 0) or 0)
    is_admin = bool(getattr(actor, 'is_admin', False)) or office_policy.function_allowed(
        actor, 'office.admin.audit')
    if run is None or (not is_admin and int(run.get('user_id') or 0) != uid):
        _err(404, 'CITATION_NOT_FOUND', '引用不存在')
    out = {k: c.get(k) for k in (
        'id', 'run_id', 'seq', 'citation_type', 'ref_id', 'doc_id', 'chunk_id',
        'version_no', 'title', 'snippet', 'locator', 'release_id')}
    content = None
    if c.get('citation_type') in ('chunk', 'doc') and c.get('doc_id'):
        from sqlalchemy import select

        from app.models import DocumentChunk
        from app.services.permission import SCOPE_SEARCH, is_document_visible

        with SessionLocal() as db:
            if not is_document_visible(db, actor, int(c['doc_id']), SCOPE_SEARCH):
                _err(404, 'CITATION_NOT_FOUND', '引用不存在')
            if c.get('chunk_id'):
                content = db.execute(select(DocumentChunk.content).where(
                    DocumentChunk.id == int(c['chunk_id']))).scalar_one_or_none()
    out['content'] = content if content is not None else (c.get('snippet') or '')
    return out
