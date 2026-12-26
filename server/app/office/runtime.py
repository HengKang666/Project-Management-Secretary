# -*- coding: utf-8 -*-
"""我的秘书运行时（RUN-01 / 后端设计 §2/§4.2/§4.3）。

- 统一入口：`POST /api/office/secretary/turns`（SSE）；与「我的秘书」私聊共用
  `chat_conversation(kind='dm') + qa.agent_session`；首页输入也走这里。
- 路由：`office.intent.route()`（intent_rule 配置驱动）；模块：data/kb/alert/task/action/
  prescreen；analysis/writing 留可插拔占位（B08 未接入，明说）。
- 写操作只出确认卡（ACT-01 草稿 draft_id），**不执行**；执行只能由本人再调
  `POST /api/actions/drafts/{id}/confirm`。
- 模型：`app.agent.llm.chat_text` 生成严格 JSON（answer/citations/unsure），`office.guard`
  校验结构/引用/数字；模型不可用/不合法时只读降级为规则模板并明示，写操作最多停在待确认草稿。
- 落库：用户/助手消息写 `ad_chat.chat_message`（助手 bot + card_json + run_id），WS 推送；
  `qa.agent_run` 写 route_trace/intent_* /answer_snapshot/release_batch_id/context_version；
  引用写 `office.run_citation`，模块执行写 `office.module_run`。
- 群 @秘书：`group_reply(...)` 一条回复按源消息幂等；闲聊/兜底沉默；写操作只回确认卡。
"""
from __future__ import annotations

import concurrent.futures as _futures
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime

from sqlalchemy import text
from sqlalchemy import text as sa_text

from app.core.database import SessionLocalChat, chat_engine
from app.office import context as office_context
from app.office import guard as office_guard
from app.office import intent as office_intent
from app.office.modules import (
    ModuleResult,
    denied_function,
    insert_citations,
    new_result,
    record_module_run,
)

logger = logging.getLogger(__name__)

STOP: set[str] = set()
MODEL_TIMEOUT = float(os.getenv('OFFICE_SECRETARY_MODEL_TIMEOUT') or 15.0)
_ALLOWED_CARD_TYPES = ('answer', 'data_table', 'data_chart', 'doc', 'task', 'confirm', 'error',
                       'case')


def stop(run_id: str) -> None:
    STOP.add(str(run_id))


def _stopped(run_id: str) -> bool:
    return str(run_id) in STOP


def _login(actor) -> str:
    return str(getattr(actor, 'username', '') or '').strip()


def _uid(actor) -> int:
    try:
        return int(getattr(actor, 'user_id', 0) or 0)
    except (TypeError, ValueError):
        return 0


def _model_name() -> str:
    try:
        from app.agent import config as agent_config

        return str(agent_config.llm()[2] or '')
    except Exception:                                   # noqa: BLE001
        return ''


def _ensure() -> None:
    try:
        from app.chat.init import ensure as chat_ensure

        chat_ensure()
    except Exception as exc:                            # noqa: BLE001
        logger.debug('office runtime ensure chat failed: %s', exc)
    try:
        from app.actions import drafts

        drafts.ensure_schema()
    except Exception:                                   # noqa: BLE001
        pass


# ── run / DB helpers ───────────────────────────────────────────────────

def _start_run(session_id, actor, model: str) -> str:
    from app.agent import trace

    return trace.start(session_id, _uid(actor), model or '')


def _update_run(run_id: str, **fields) -> None:
    if not run_id or not fields:
        return
    try:
        from psycopg.types.json import Jsonb

        from app.agent import db as agent_db

        sets, params = [], []
        for k, v in fields.items():
            if k in ('route_trace', 'answer_snapshot', 'context_version'):
                sets.append('%s = %%s' % k)
                params.append(Jsonb(v if v is not None else {}))
            elif k == 'release_batch_id':
                sets.append('%s = CAST(%%s AS uuid)' % k)
                params.append(str(v) if v else None)
            else:
                sets.append('%s = %%s' % k)
                params.append(v)
        params.append(run_id)
        agent_db.execute('update qa.agent_run set ' + ', '.join(sets) +
                         ' where id = %s', tuple(params))
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office run update failed %s: %s', run_id, exc)


def _end_run(run_id: str, status: str, *, error: str = '', ms: int = 0) -> None:
    try:
        from app.agent import trace

        trace.end(run_id, status, error=error, tokens=0, ms=ms)
        from app.agent import db as agent_db

        agent_db.execute('update qa.agent_run set finished_at = now() where id = %s',
                         (run_id,))
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office run end failed %s: %s', run_id, exc)


def _insert_citations(run_id: str, citations: list[dict]) -> list[dict]:
    return insert_citations(run_id, citations)


def _record_module_run(run_id: str, module: str, inp: dict, output: dict, status: str,
                       error: str = '', elapsed_ms: int = 0) -> None:
    record_module_run(run_id, module, inp, output, status, error, elapsed_ms)


def _citations_for_run(run_id: str) -> list[dict]:
    try:
        with chat_engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT id, run_id, seq, citation_type, ref_id, doc_id, chunk_id,
                       version_no, title, snippet, locator, release_id, created_at
                FROM office.run_citation WHERE run_id = CAST(:r AS uuid) ORDER BY seq"""),
                {'r': run_id}).mappings().all()
    except Exception:                                   # noqa: BLE001
        return []
    out = []
    for r in rows:
        d = dict(r)
        d['run_id'] = str(d.get('run_id') or '')
        if hasattr(d.get('created_at'), 'isoformat'):
            d['created_at'] = d['created_at'].isoformat()
        out.append(d)
    return out


# ── conversation / message helpers ─────────────────────────────────────

def _conv_and_logins(actor, conversation_id=None) -> dict:
    """取我的秘书私聊（默认）或指定会话（须是成员）；返回 conv_id/session_id/logins/kind。"""
    _ensure()
    from sqlalchemy import select

    from app.chat import secretary
    from app.chat.api import _member_logins
    from app.chat.models import Conversation, Member

    with SessionLocalChat() as db:
        conv, _me = secretary.ensure(db, actor)
        if conversation_id is not None and int(conversation_id) != int(conv.id):
            other = db.execute(select(Conversation).where(
                Conversation.id == int(conversation_id),
                Conversation.deleted_flag == 0)).scalars().first()
            if other is None:
                raise ValueError('conversation_not_found')
            mem = db.get(Member, {'conversation_id': other.id, 'login': _login(actor)})
            if mem is None or mem.deleted_flag:
                raise ValueError('not_member')
            conv = other
        if conv.agent_session_id is None and conv.kind != 'group' and _uid(actor):
            conv.agent_session_id = secretary._new_agent_session(db, _uid(actor))
            db.commit()
        logins = _member_logins(db, conv.id)
        return {'conversation_id': int(conv.id),
                'session_id': str(conv.agent_session_id) if conv.agent_session_id else None,
                'logins': logins, 'kind': conv.kind}


def _append_message(conv_id: int, *, login: str, kind: str, body: dict,
                    sender_kind: str = 'human', card_json: dict | None = None,
                    reply_to_id: int | None = None) -> tuple[dict, list[str]]:
    from sqlalchemy import select

    from app.chat.api import _append, _member_logins
    from app.chat.models import Conversation

    with SessionLocalChat.begin() as db:
        conv = db.execute(select(Conversation).where(Conversation.id == int(conv_id))
                          .with_for_update()).scalar_one()
        msg = _append(db, conv, login=login, kind=kind, body=body, sender_kind=sender_kind,
                      card_json=card_json, reply_to_id=reply_to_id)
        logins = _member_logins(db, conv.id)
    return msg, logins


def _recent_dialogue(conv_id: int, exclude_message_id: int | None = None,
                     limit: int = 6) -> list[dict]:
    try:
        with SessionLocalChat() as db:
            rows = db.execute(text("""
                SELECT sender_login, sender_kind, body, card_json, reply_to_id, id
                FROM ad_chat.chat_message
                WHERE conversation_id = :c AND deleted_flag = 0 AND recall_flag = 0
                  AND id <> :x
                ORDER BY seq DESC LIMIT :n"""),
                {'c': int(conv_id), 'x': int(exclude_message_id or 0),
                 'n': int(limit)}).mappings().all()
    except Exception:                                   # noqa: BLE001
        return []
    out = []
    for r in reversed(rows):
        b = r.get('body') or {}
        if isinstance(b, str):
            try:
                b = json.loads(b)
            except ValueError:
                b = {'text': b}
        txt = str((b or {}).get('text') or '') if isinstance(b, dict) else str(b)
        if not txt and r.get('card_json'):
            c = r.get('card_json') or {}
            if isinstance(c, str):
                try:
                    c = json.loads(c)
                except ValueError:
                    c = {}
            txt = str((c or {}).get('answer') or '') if isinstance(c, dict) else ''
        if txt:
            out.append({'role': 'user' if r.get('sender_kind') == 'human' else 'assistant',
                        'text': txt[:500]})
    return out


# ── model ───────────────────────────────────────────────────────────────

class ModelUnavailable(Exception):
    pass


def _call_model(messages: list[dict], *, timeout: float | None = None) -> str:
    """调用现有 agent.llm.chat_text（线程 + 硬超时）；异常/超时统一 ModelUnavailable。"""
    from app.agent import llm

    tout = float(timeout or MODEL_TIMEOUT)

    def _run():
        return llm.chat_text(messages, max_tokens=600)

    try:
        with _futures.ThreadPoolExecutor(max_workers=1) as ex:
            fut = ex.submit(_run)
            raw = fut.result(timeout=tout)
    except Exception as exc:                            # noqa: BLE001
        raise ModelUnavailable('%s' % type(exc).__name__) from exc
    if not str(raw or '').strip():
        raise ModelUnavailable('empty')
    return str(raw)


def _evidence_text(context_text: str, user_text: str, evidence: dict,
                   citations: list[dict], dialogue: list[dict]) -> str:
    parts = [context_text, '【用户原话】' + (user_text or '')]
    if dialogue:
        parts.append('【近期对话】' + json.dumps(dialogue, ensure_ascii=False, default=str))
    parts.append('【规则模板答案】' + str(evidence.get('summary') or ''))
    parts.append('【模块事实】' + json.dumps(evidence.get('facts') or {}, ensure_ascii=False,
                                            default=str)[:12000])
    parts.append('【工具返回】' + json.dumps(evidence.get('tools') or [], ensure_ascii=False,
                                            default=str)[:12000])
    parts.append('【引用片段】' + '\n'.join(
        '[%s] %s' % (c.get('seq'), c.get('snippet') or '') for c in citations))
    return '\n'.join(parts)


def _generate_answer(context_text: str, user_text: str, evidence: dict,
                     citations: list[dict], route: dict, dialogue: list[dict]) -> dict:
    """调用模型并按护栏校验；失败返回 model_unavailable / model_output_invalid。"""
    ev_text = _evidence_text(context_text, user_text, evidence, citations, dialogue)
    allowed = [int(c.get('seq')) for c in citations if c.get('seq')]
    system = (context_text + '\n\n【输出格式】只返回严格 JSON：'
              '{"answer":"给用户的最终回答","citations":[引用编号整数],"unsure":false,'
              '"missing":[],"data":null,"cards":[]}。'
              '只能引用本轮提供的引用编号 ' + str(allowed) + '；'
              '正文引用写成 [n]；每个数字必须在本轮证据里逐字找到，禁止换算/四舍五入/编造。')
    user = ('用户问题：%s\n\n本轮证据：\n%s' % ((user_text or '')[:1000], ev_text))[:20000]
    messages = [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]
    issues: list[str] = []
    for attempt in range(2):
        try:
            raw = _call_model(messages)
        except ModelUnavailable as exc:
            return {'answer': None, 'status': 'model_unavailable', 'issues': [str(exc)],
                    'parsed': None}
        payload = office_guard.parse_model_json(raw)
        if payload is None:
            issues = [office_guard.MODEL_OUTPUT_INVALID]
        else:
            ok, data, issues = office_guard.validate_model_payload(
                payload, citations=citations, evidence_text=ev_text)
            if ok:
                return {'answer': data['answer'], 'status': 'ok', 'issues': [],
                        'parsed': data}
        if attempt == 0:
            messages.append({'role': 'assistant', 'content': raw[:2000]})
            messages.append({'role': 'user', 'content':
                             '上次输出未通过校验（%s）。请只返回符合格式的 JSON，'
                             '数字必须逐字来自证据，引用只能用 %s。' % (
                                 ','.join(issues), allowed)})
    return {'answer': None, 'status': 'model_output_invalid', 'issues': issues,
            'parsed': None}


# ── module handlers ─────────────────────────────────────────────────────

def _tool(name: str, args: dict, result, *, is_error: bool = False) -> dict:
    return {'call_id': 'tc-' + uuid.uuid4().hex[:12], 'name': name,
            'args': args or {}, 'result': result, 'is_error': bool(is_error)}


def _base_evidence(route: dict) -> ModuleResult:
    return new_result(route)


def _handle_writing(route, actor, text, *, run_id: str):
    from app.office.modules import writing as office_writing

    slots = route.get('slots') or {}
    params = {'topic': text,
              'template_code': slots.get('template_code') or slots.get('doc_type') or ''}
    if slots.get('time'):
        params['period'] = slots['time']
    if slots.get('metric_code'):
        params['data_refs'] = [slots['metric_code']]
    return office_writing.run(actor, params, run_id=run_id, route=route)


def _handle_alert(route, actor, text):
    from app.office.modules import alert as office_alert

    ev = _base_evidence(route)
    try:
        res = office_alert.list_alerts(actor, status='open', limit=20)
    except Exception as exc:                            # noqa: BLE001
        ev['tools'].append(_tool('list_alerts', {}, {'error': str(exc)[:200]}, is_error=True))
        ev.update({'status': 'error', 'unsure': True, 'skip_llm': True,
                   'summary': '查询预警失败（%s）。' % (
                       getattr(exc, 'message', None) or str(exc)[:200])})
        return ev
    items = res.get('items') or []
    ev['tools'].append(_tool('list_alerts', {'status': 'open'}, {'total': res.get('total')}))
    ev['facts'] = {'alerts': items}
    if not items:
        ev['summary'] = '你目前没有未处理的预警。'
    else:
        ev['summary'] = '你目前有 %d 条未处理预警：' % len(items) + '；'.join(
            '%s（%s）' % (x.get('title') or '', x.get('severity') or x.get('priority') or '')
            for x in items[:10])
    ev['cards'].append({'type': 'answer', 'summary': ev['summary'], 'items': items})
    return ev


def _handle_prescreen(route, actor, text, *, run_id: str):
    from app.office.modules import prescreen as office_prescreen

    ev = _base_evidence(route)
    slots = route.get('slots') or {}
    otype = str(slots.get('object_type') or '').strip()
    if not otype:
        ev.update({'status': 'ask', 'missing': ['object_type'], 'unsure': True,
                   'skip_llm': True, 'summary': '要预审哪类对象？请补充（工单/预算/申报/项目）。'})
        return ev
    oid = slots.get('object_id')
    ev['tools'].append(_tool('run_prescreen', {'object_type': otype, 'object_id': oid}, None))
    try:
        res = office_prescreen.run(actor, otype, object_id=oid, rule_kind='prescreen',
                                   run_id=run_id)
    except Exception as exc:                            # noqa: BLE001
        ev['tools'][-1].update({'is_error': True, 'result': {'error': str(exc)[:200]}})
        ev.update({'status': 'error', 'unsure': True, 'skip_llm': True,
                   'summary': '预审失败（%s）。' % (
                       getattr(exc, 'message', None) or str(exc)[:200])})
        return ev
    ev['tools'][-1]['result'] = {'status': res.get('status'), 'pass': res.get('pass'),
                                 'findings': len(res.get('findings') or [])}
    ev['facts'] = {'prescreen': res}
    ev['skip_module_run'] = True                   # prescreen.run 自己已写 module_run
    if res.get('status') == 'not_configured':
        ev.update({'status': 'not_configured', 'skip_llm': True,
                   'summary': '未配置预审规则，不审（%s）。' % (res.get('message') or '')})
    elif res.get('pass'):
        ev['summary'] = '预审通过：未命中规则（对象 %s %s）。' % (otype, oid or '')
    else:
        fs = res.get('findings') or []
        ev['summary'] = '预审发现 %d 条问题：' % len(fs) + '；'.join(
            str(f.get('message') or '') for f in fs[:5])
        ev['unsure'] = False
    ev['cards'].append({'type': 'answer', 'summary': ev['summary'],
                        'findings': res.get('findings') or [], 'pass': res.get('pass')})
    return ev


def _handle_analysis(route, actor, text, *, run_id: str):
    """智能分析（B08 已交付时接 `office.modules.analysis`；未交付/失败则明说未接入）。"""
    ev = _base_evidence(route)
    slots = route.get('slots') or {}
    params = {'question': text}
    if slots.get('metric_code'):
        params['metrics'] = [slots['metric_code']]
    if slots.get('time'):
        params['period'] = slots['time']
    try:
        from app.office.modules import analysis
    except Exception:                                   # noqa: BLE001
        return _handle_placeholder(route, actor, text, kind='analysis')
    ev['tools'].append(_tool('run_analysis', params, None))
    try:
        res = analysis.run(actor, params, run_id=run_id)
    except Exception as exc:                            # noqa: BLE001
        msg = getattr(exc, 'message', None) or str(exc)[:200]
        ev['tools'][-1].update({'is_error': True, 'result': {'error': msg}})
        ev.update({'status': 'error', 'unsure': True, 'skip_llm': True,
                   'summary': '分析失败：%s' % msg, 'skip_module_run': True})
        return ev
    ev['tools'][-1]['result'] = {'status': res.get('status')}
    ev['skip_module_run'] = True                # analysis.run 自己已写 module_run
    ev['facts'] = res
    st = res.get('status')
    if st == 'ok':
        ev.update({'status': 'done', 'unsure': False, 'skip_llm': True,
                   'summary': str(res.get('answer') or '分析完成。')})
    else:
        ev.update({'status': st or 'no_data', 'unsure': True, 'skip_llm': True,
                   'summary': str(res.get('message') or res.get('answer') or '分析未得到结论。')})
    ev['cards'].append({'type': 'answer', 'summary': ev['summary'],
                        'findings': res.get('findings') or []})
    return ev


def _handle_placeholder(route, actor, text, *, kind: str):
    ev = _base_evidence(route)
    names = {'analysis': '智能分析', 'writing': '智能写作'}
    ev.update({'status': 'not_implemented', 'unsure': True, 'skip_llm': True,
               'summary': '%s模块（B08）尚未接入，本轮没有生成结果；'
                          '已保留路由，待模块接入后可直接使用。'
                          % names.get(kind, kind)})
    return ev


def _run_module(route: dict, actor, text: str, *, run_id: str,
                conversation_id: int | None = None, user_message_id: int | None = None,
                channel: str = 'secretary') -> dict:
    status = route.get('status')
    if status == 'not_configured':
        ev = _base_evidence(route)
        ev.update({'status': 'not_configured', 'unsure': True, 'skip_llm': True,
                   'summary': '未配置路由规则（office.intent_rule 没有启用的规则），无法判断'
                              '这句话要做什么。请联系管理员配置指令路由。'})
        return ev
    if status == 'unmatched':
        ev = _base_evidence(route)
        ev.update({'status': 'unmatched', 'unsure': True, 'skip_llm': True,
                   'summary': '没有匹配到可用的指令路由，请换一种说法，或请管理员配置路由规则。'})
        return ev
    if status == 'fallback':
        ev = _base_evidence(route)
        ev.update({'status': 'fallback', 'unsure': True, 'skip_llm': True,
                   'summary': '没有匹配到明确路由，请补充指标名称/对象或换一种说法；'
                              '需要查数、查制度、看预警、查待办或办理业务可以直接说明。'})
        return ev
    if status == 'ask':
        ev = _base_evidence(route)
        missing = route.get('missing_slots') or []
        if 'context' in missing:
            ev['summary'] = '没有上一轮可追问的上下文，请把问题说完整（例如查什么指标、哪个时间）。'
        else:
            labels = {'metric': '指标', 'object_type': '对象类型', 'action': '要办理的动作',
                      'time': '时间', 'object': '对象'}
            ev['summary'] = '请补充：' + '、'.join(labels.get(x, x) for x in missing) + '。'
        ev.update({'unsure': True, 'skip_llm': True})
        return ev
    ic = route.get('intent_code') or ''
    module = route.get('module') or ''
    if ic == 'chat.smalltalk' or module == 'chat':
        ev = _base_evidence(route)
        ev.update({'summary': '我在。你可以让我查数、查制度、看预警、查待办，'
                              '或发起业务办理（会先出确认卡，不会直接写）。'})
        return ev
    denied = denied_function(actor, module)
    if denied:
        ev = _base_evidence(route)
        names = {'data': '智能问数', 'analysis': '智能分析', 'prescreen': '智能预审',
                 'alert': '智能预警', 'writing': '智能写作', 'action': '业务办理',
                 'task': '任务督办', 'kb': '知识问答', 'memory': '个人记忆'}
        ev.update({'status': 'forbidden', 'unsure': True, 'skip_llm': True,
                   'summary': '当前账号没有使用「%s」模块的功能权限（%s），本轮没有生成结果。'
                              % (names.get(module, module), denied)})
        return ev
    if module == 'data':
        from app.office.modules import data as office_data

        slots = route.get('slots') or {}
        params = {'metric_code': str(slots.get('metric_code') or '')}
        if slots.get('time'):
            params['period'] = slots['time']
        return office_data.run(actor, params, run_id=run_id, route=route, question=text)
    if module == 'kb':
        from app.office.modules import kb as office_kb

        return office_kb.run(actor, {'question': text}, run_id=run_id, route=route)
    if module == 'action':
        from app.office.modules import action as office_action

        return office_action.run(actor, {'text': text, 'slots': route.get('slots') or {},
                                         'channel': channel}, run_id=run_id, route=route)
    if module == 'task':
        from app.office.modules import task as office_task

        return office_task.run(actor, {
            'text': text, 'slots': route.get('slots') or {},
            'conversation_id': conversation_id, 'user_message_id': user_message_id,
            'channel': channel}, run_id=run_id, route=route)
    if module == 'alert':
        return _handle_alert(route, actor, text)
    if module == 'prescreen':
        return _handle_prescreen(route, actor, text, run_id=run_id)
    if module == 'analysis':
        return _handle_analysis(route, actor, text, run_id=run_id)
    if module == 'writing':
        return _handle_writing(route, actor, text, run_id=run_id)
    if module == 'memory':
        from app.office.modules import memory as office_memory

        return office_memory.run(actor, {'text': text, 'intent_code': ic, 'channel': channel},
                                 run_id=run_id, route=route, channel=channel)
    ev = _base_evidence(route)
    ev.update({'status': 'unmatched', 'unsure': True, 'skip_llm': True,
               'summary': '这个请求暂时没有可用的处理模块，未生成任何结果。'})
    return ev


# ── answer / message / run finalize ─────────────────────────────────────

def _final_card(evidence: dict, answer: str, citations: list[dict], route: dict,
                run_id: str) -> dict:
    if evidence.get('cards'):
        card = dict(evidence['cards'][0])
    else:
        card = {'type': 'error' if evidence.get('status') == 'error' else 'answer'}
    if card.get('type') not in _ALLOWED_CARD_TYPES:
        card['type'] = 'answer'
    card.setdefault('type', 'answer')
    card['answer'] = answer
    card['run_id'] = run_id
    card['route'] = {
        'route_code': route.get('route_code') or route.get('intent_code') or '',
        'intent_code': route.get('intent_code') or '',
        'intent_rule_code': route.get('intent_rule_code') or '',
        'confidence': route.get('confidence') or 0,
        'matched_by': route.get('matched_by') or '',
        'missing_slots': route.get('missing_slots') or [],
        'module': route.get('module') or '',
    }
    card['citations'] = [{'seq': c.get('seq'), 'citation_type': c.get('citation_type'),
                          'title': c.get('title') or '',
                          'version_no': c.get('version_no') or '',
                          'snippet': (c.get('snippet') or '')[:450]} for c in citations]
    return card


def _answer_snapshot(answer: str, citations: list[dict], route: dict, evidence: dict,
                     model: str, context_version: dict, *, guard_status: str) -> dict:
    return {
        'answer_text': (answer or '')[:2000],
        'citations': [{'seq': c.get('seq'), 'citation_type': c.get('citation_type'),
                       'ref_id': c.get('ref_id'), 'doc_id': c.get('doc_id'),
                       'chunk_id': c.get('chunk_id'), 'title': c.get('title') or '',
                       'version_no': c.get('version_no') or '',
                       'snippet': (c.get('snippet') or '')[:450]} for c in citations],
        'route': {
            'route_code': route.get('route_code') or route.get('intent_code') or '',
            'intent_code': route.get('intent_code') or '',
            'intent_rule_code': route.get('intent_rule_code') or '',
            'confidence': route.get('confidence') or 0,
            'matched_by': route.get('matched_by') or '',
            'missing_slots': route.get('missing_slots') or [],
            'module': route.get('module') or '',
        },
        'module': route.get('module') or '',
        'tool_names': [t.get('name') for t in (evidence.get('tools') or [])],
        'tool_failures': [t.get('name') for t in (evidence.get('tools') or [])
                          if t.get('is_error')],
        'model': model or '',
        'config_version': context_version,
        'version_captured': 'run_start',
        'guard': guard_status,
        'unsure': bool(evidence.get('unsure')),
        'status': evidence.get('status') or '',
    }


def _feedback_hooks(actor, *, run_id: str, conversation_id: int | None,
                    user_message_id: int | None, session_id: str | None,
                    route: dict, evidence: dict) -> None:
    """FB-01 隐式事件（若就绪）：工具失败 / 无结果；失败只 warning 不影响回答。"""
    try:
        from app.office import feedback_events as FE

        ctx = {'route': route.get('route_code') or route.get('intent_code') or '',
               'route_code': route.get('route_code') or '', 'module': route.get('module') or '',
               'tool_names': [t.get('name') for t in (evidence.get('tools') or [])],
               'tool_failures': [t.get('name') for t in (evidence.get('tools') or [])
                                 if t.get('is_error')]}
        fails = [t for t in (evidence.get('tools') or []) if t.get('is_error')]
        if fails:
            FE.record_tool_failed(
                actor, run_id=run_id, conversation_id=conversation_id,
                message_id=user_message_id, session_id=session_id,
                payload={'tool_name': fails[-1].get('name') or '',
                         'error_code': 'TOOL_FAILED', 'status': 'failed'},
                context=ctx)
        if evidence.get('status') in ('not_found', 'not_configured'):
            FE.record_no_result(
                actor, run_id=run_id, conversation_id=conversation_id,
                message_id=user_message_id, session_id=session_id,
                payload={'reason': evidence.get('status') or '',
                         'target_type': route.get('module') or ''}, context=ctx)
    except Exception as exc:                            # noqa: BLE001
        logger.debug('office feedback hook failed: %s', exc)


def _msg_text(body) -> str:
    if isinstance(body, dict):
        t = body.get('text')
        return t if isinstance(t, str) else ''
    if isinstance(body, str):
        try:
            d = json.loads(body)
        except ValueError:
            return body
        return d.get('text') if isinstance(d, dict) and isinstance(d.get('text'), str) else ''
    return ''


def _maybe_reask_rephrase(actor, *, conv_id: int, login: str, text: str, run_id: str,
                          message_id: int | None, route: dict) -> None:
    """同会话/同一人、10 分钟内重复或换说法 → reask / rephrase 隐式事件（去标识）。"""
    try:
        from app.core.database import SessionLocalChat
        from app.office import feedback_events as FE
        from app.office import intent as _intent

        with SessionLocalChat() as db:
            prev = db.execute(sa_text(
                "SELECT id, body, extract(epoch from (now() - created_at)) AS seconds_ago "
                "FROM ad_chat.chat_message WHERE conversation_id = :c "
                "AND sender_kind = 'human' AND kind = 'text' AND sender_login = :l "
                "AND deleted_flag = 0 AND id < :m ORDER BY id DESC LIMIT 1"),
                {'c': int(conv_id), 'l': login, 'm': int(message_id or 0)}).mappings().first()
            if prev is None:
                return
            prev_text = _msg_text(prev.get('body'))
            if not prev_text:
                return
            seconds_ago = float(prev.get('seconds_ago') or 0)
            if seconds_ago < 0 or seconds_ago > 600:
                return
            pnorm = _intent._norm(prev_text)
            cnorm = _intent._norm(text)
            if not pnorm or not cnorm:
                return
            if pnorm == cnorm:
                sig, sim = 'reask', 1.0
            else:
                sim = float(_intent._overlap(prev_text, text))
                if sim >= 0.9:
                    sig = 'reask'
                elif sim >= 0.6:
                    sig = 'rephrase'
                else:
                    return
            prev_run = db.execute(sa_text(
                "SELECT card_json->>'run_id' FROM ad_chat.chat_message "
                "WHERE conversation_id = :c AND reply_to_id = :p AND sender_kind = 'bot' "
                "AND deleted_flag = 0 ORDER BY id DESC LIMIT 1"),
                {'c': int(conv_id), 'p': int(prev['id'])}).scalar()
        kw = dict(run_id=prev_run or run_id, conversation_id=int(conv_id),
                  message_id=int(message_id or 0) or None, query_text=text,
                  payload={'previous_run_id': str(prev_run or ''), 'run_id': str(run_id or ''),
                           'interval_seconds': int(seconds_ago), 'similarity': round(sim, 3)},
                  context={'route': route.get('route_code') or route.get('intent_code') or '',
                           'route_code': route.get('route_code') or '',
                           'module': route.get('module') or ''},
                  channel='secretary', dedupe_minutes=10)
        if sig == 'reask':
            FE.record_reask(actor, **kw)
        else:
            FE.record_rephrase(actor, **kw)
    except Exception as exc:                            # noqa: BLE001 - 埋点失败不影响回答
        logger.debug('office reask/rephrase hook failed: %s', exc)


def _prepare_answer(actor, route: dict, text: str, evidence: dict, citations: list[dict],
                    context: dict, dialogue: list[dict]) -> dict:
    """模块结果 → 模型润色 / 规则模板降级；返回 {answer, status, issues, degraded}。"""
    summary = str(evidence.get('summary') or '')
    if evidence.get('skip_llm') or evidence.get('status') in (
            'ask', 'error', 'not_configured', 'not_found', 'unmatched', 'fallback',
            'not_implemented', 'unmatched'):
        return {'answer': summary, 'status': 'skipped', 'issues': [], 'degraded': False}
    gen = _generate_answer(context.get('text') or '', text, evidence, citations, route, dialogue)
    if gen.get('status') == 'ok':
        ans = gen['answer']
        # 写操作必须让回答指向确认卡（模型改写也不能省略 draft_id / 待确认）
        if evidence.get('module') == 'action' and evidence.get('cards'):
            card = evidence['cards'][0]
            did = card.get('draft_id')
            if '确认' not in ans or '草稿' not in ans:
                ans = ans.rstrip() + (
                    '\n已生成待确认草稿 #%s：请在确认卡上核对改前改后信息后由本人确认，'
                    '本轮未执行任何写操作。' % did)
        return {'answer': ans, 'status': 'ok', 'issues': [], 'degraded': False}
    status = gen.get('status')
    issues = gen.get('issues') or []
    if status == 'model_unavailable':
        if evidence.get('module') == 'action' and evidence.get('cards'):
            prefix = '模型暂时不可用：仅生成待确认草稿，未执行任何写操作。\n'
        else:
            prefix = '模型暂时不可用：以下为规则模板结果。\n'
        return {'answer': prefix + summary, 'status': 'model_unavailable',
                'issues': issues, 'degraded': True}
    if evidence.get('module') == 'action' and evidence.get('cards'):
        prefix = '模型输出未通过校验：仅保留待确认草稿，未执行任何写操作。\n'
    else:
        prefix = '模型输出未通过校验：以下为规则模板结果。\n'
    return {'answer': prefix + summary, 'status': 'model_output_invalid',
            'issues': issues, 'degraded': True}


# ── S16-FIX：指代对齐后的最小处理（只读回读 / 缺参数反问 / 已结束任务说明）─────
_REF_STATUS_Q_RE = re.compile(
    r'(什么状态|啥状态|状态(?:怎么样|如何|呢|是啥|是什么|怎样)|'
    r'现在(?:是)?(?:什么|啥|哪个)状态|怎么样|咋样|如何了|进度|情况|'
    r'到哪(?:一步|儿|了)?|什么阶段|哪一步|结果如何|完成了吗|处理到哪)')
_REF_MODIFY_RE = re.compile(
    r'(改一下|改下|改一改|改改|改成|改为|改到|修改|调整|变更|更新|换个?状态|处理一下)')
_REF_TARGET_STATUS_RE = re.compile(
    r'(已处理|处理中|处理完成|施工中|施工完成|待施工|审核通过|待验收|验收完成|'
    r'已完工|完工|待处理|未处理|未施工|待审核|审核中)'
    r'|(?:改成|改为|改到|调整为|变更为|换成|变成)\s*\d{1,2}(?:\D|$)')
_REF_DUE_CHANGE_RE = re.compile(
    r'(改到|改期|延期|推迟|延到|推到|延迟|提前|延后|换(?:个)?截止|改(?:一下)?截止|'
    r'截止(?:时间|日期)?(?:改|调|换|推迟|提前))')
_TASK_STATUS_CN = {'pending': '待办中', 'doing': '办理中', 'closed': '已关闭',
                   'cancelled': '已取消'}
_TASK_ENDED = ('closed', 'cancelled')


def _ref_work_order_read(actor, wo_id: str) -> tuple[str, str, dict, bool]:
    """只读 workorder.get 回读状态；任何异常都转成人话，不写业务库。"""
    from app.actions import executor
    from app.actions.drafts import WORK_STATUS_LABELS

    args = {'id': int(wo_id)}
    try:
        with SessionLocalChat() as db:
            out = executor.execute(db, actor, 'workorder.get', params=args)
    except Exception as exc:                            # noqa: BLE001
        detail = str(getattr(exc, 'message', '') or '').strip()
        if not detail:
            detail = ('业务系统暂时不可用' if type(exc).__name__ in (
                'HTTPError', 'TimeoutException') else '查询失败')
        detail = detail[:200]
        code = str(getattr(exc, 'code', '') or '')
        if code == 'SUIZHOU_LOGIN_REQUIRED':
            answer = ('读取工单 %s 的状态前，需要先登录并授权随州账号：%s。'
                      '本次只读查询没有成功，也没有做任何修改。' % (wo_id, detail))
        elif code == 'ACTION_FORBIDDEN':
            answer = '你没有权限查看工单 %s 的状态：%s。本次没有做任何修改。' % (wo_id, detail)
        else:
            answer = '读取工单 %s 的状态失败：%s。本次没有做任何修改。' % (wo_id, detail)
        return answer, 'error', {'error': detail, 'code': code}, False
    if out.get('status') != 'success':
        detail = str(out.get('error') or out.get('message') or '业务系统未返回成功')[:200]
        answer = ('读取工单 %s 的状态失败：%s。本次只读查询没有成功，也没有做任何修改。'
                  % (wo_id, detail))
        return answer, 'error', {'status': out.get('status'), 'error': detail}, False
    data = out.get('data')
    data = data if isinstance(data, dict) else {}
    code = data.get('workStatus')
    name = str(data.get('workName') or data.get('projectName') or data.get('name') or '').strip()
    label_name = ('「%s」' % name) if name else ''
    if code is None:
        answer = ('你指的是工单 %s%s，但业务系统返回里没有状态字段，无法确认当前状态。'
                  % (wo_id, label_name))
    else:
        try:
            ci = int(code)
            label = WORK_STATUS_LABELS.get(ci, str(ci))
        except (TypeError, ValueError):
            ci = code
            label = str(code)
        answer = ('你指的是工单 %s%s，当前状态 %s(%s)。本次只读查询，没有做任何修改。'
                  % (wo_id, label_name, label, ci))
    return answer, 'done', {'status': 'success', 'workStatus': code, 'workName': name}, True


def _reference_reply(actor, text: str, ref: dict | None) -> dict | None:
    """S16-FIX：指代唯一命中后的最小处理；返回 None 表示交回原路由/事项流程。"""
    if not ref or not ref.get('chosen'):
        return None
    kind = ref.get('kind')
    chosen = ref.get('chosen') or {}
    if kind == 'entity' and chosen.get('entity_kind') == 'work_order':
        wo = str(chosen.get('id') or '').strip()
        if not wo.isdigit():
            return None
        modify = bool(_REF_MODIFY_RE.search(text))
        has_target = bool(_REF_TARGET_STATUS_RE.search(text))
        if modify and has_target:
            return None                  # 带目标状态的修改交给事项流程（安全确认不动）
        if modify:
            answer = ('你指的是工单 %s。要把它改成什么状态？支持：3 审核通过待施工、6 施工中、'
                      '7 施工完成待验收、10 验收完成。本次没有做任何修改。' % wo)
            return {'status': 'clarify', 'answer': answer, 'unsure': True, 'tool': None,
                    'facts': {'reference': {'kind': 'entity', 'entity_kind': 'work_order',
                                            'id': wo}}}
        if _REF_STATUS_Q_RE.search(text):
            answer, status, result, ok = _ref_work_order_read(actor, wo)
            tool = {'name': 'workorder.get', 'args': {'id': int(wo)}, 'result': result,
                    'is_error': not ok}
            return {'status': status, 'answer': answer, 'unsure': not ok, 'tool': tool,
                    'facts': {'reference': {'kind': 'entity', 'entity_kind': 'work_order',
                                            'id': wo},
                              'work_order': result if ok else None}}
        return None
    if kind == 'task':
        tid = chosen.get('id')
        status = str(chosen.get('status') or '')
        label = _TASK_STATUS_CN.get(status, status or '未知')
        name = str(chosen.get('title') or '')
        no = str(chosen.get('task_no') or '')
        due = str(chosen.get('due_at') or '')
        due_txt = due[:16].replace('T', ' ') if due else '未定'
        head = ('你指的是任务 #%s「%s」（任务号 %s，当前状态 %s，截止 %s）。'
                % (tid, name or '无标题', no or '—', label, due_txt))
        if status in _TASK_ENDED:
            answer = head + '这条任务已经结束，不能再改期限，也没有可继续办理的步骤；本次没有修改任何任务。'
            return {'status': 'done', 'answer': answer, 'unsure': False, 'tool': None,
                    'facts': {'reference': {'kind': 'task', 'id': tid, 'task_no': no,
                                            'status': status}}}
        if _REF_DUE_CHANGE_RE.search(text):
            answer = head + ('目前对话里还不支持改任务期限（例如改到周五），本次没有修改任何任务；'
                             '请到任务页查看这条任务，或另建一条任务。')
            return {'status': 'done', 'answer': answer, 'unsure': True, 'tool': None,
                    'facts': {'reference': {'kind': 'task', 'id': tid, 'task_no': no,
                                            'status': status}}}
    return None


async def turns_stream(actor, *, text: str, file_ids: list[str] | None = None,
                       todo_ref=None, draft_id=None, conversation_id=None,
                       client_msg_id: str = ''):
    """POST /api/office/secretary/turns 的 SSE 事件生成器（yield 字典）。"""
    _ensure()
    text = str(text or '').strip()
    started = time.time()
    model = _model_name()
    # 1) 会话 + 用户消息
    try:
        info = _conv_and_logins(actor, conversation_id)
    except ValueError as exc:
        yield {'type': 'error', 'code': 'BAD_REQUEST',
               'message': '会话不存在或你不是成员' if str(exc) == 'not_member'
               else '会话不存在'}
        return
    conv_id = info['conversation_id']
    session_id = info['session_id']
    user_msg, logins = _append_message(
        conv_id, login=_login(actor), kind='text',
        body={'text': text, **({'client_msg_id': client_msg_id} if client_msg_id else {})},
        sender_kind='human')
    from app.chat import ws as chat_ws

    try:
        await chat_ws.push_message(logins, user_msg)
    except Exception:                                   # noqa: BLE001
        pass
    # 2) run
    run_id = _start_run(session_id, actor, model)
    started_run = time.time()
    yield {'type': 'run', 'run_id': run_id, 'session_id': session_id,
           'conversation_id': conv_id, 'model': model}
    # 2.5) CTX-01：指代对齐 / 歧义反问 / 旧消息检索（先于事项/意图路由）
    ref = None
    clarify = ''
    recall = None
    ref_reply = None
    try:
        from app.office import conversation_context as office_conv_ctx

        ref = office_conv_ctx.resolve_reference(actor, text, conv_id)
        if ref and ref.get('kind') == 'ambiguous':
            clarify = str(ref.get('clarify') or '')
        elif office_conv_ctx.recall_cue(text) and (
                not ref or ref.get('kind') in (None, 'none', 'message')):
            recall = office_conv_ctx.recall_answer(
                actor, text, conv_id, exclude_message_id=user_msg.get('id'))
        elif (ref and ref.get('kind') == 'none'
              and (ref.get('cue') or ref.get('explicit')) and ref.get('clarify')):
            clarify = str(ref.get('clarify') or '')
        # S16-FIX：指代唯一命中为工单/任务时先做最小处理（只读回读 / 缺目标反问 / 已结束说明）
        if not clarify and recall is None and ref:
            ref_reply = _reference_reply(actor, text, ref)
    except Exception as exc:                            # noqa: BLE001 - 指代失败不影响原路由
        logger.debug('office reference resolve failed: %s', exc)
    # 3) 事项引擎（CASE-01）：命中/续接事项先走事项流程；否则走原意图路由
    case_hit = None
    if not clarify and recall is None and not ref_reply:
        try:
            from app.office import cases as office_cases

            case_hit = office_cases.handle_turn(
                actor, text=text, conversation_id=conv_id, run_id=run_id,
                user_message_id=user_msg.get('id'))
        except Exception as exc:                        # noqa: BLE001 - 事项失败回落原路由
            logger.warning('office case turn failed: %s', exc)
            case_hit = None
    mod_t0 = time.time()
    if clarify:
        route = {
            'status': 'clarify', 'route_code': 'CTX-CLARIFY',
            'intent_code': 'conversation.clarify', 'intent_rule_code': 'CTX-CLARIFY',
            'intent_rule_id': None, 'intent_rule_name': '指代澄清',
            'confidence': 1.0, 'matched_by': 'reference',
            'slots': {'candidates': (ref or {}).get('candidates') or []},
            'missing_slots': [], 'module': 'chat', 'capabilities': [], 'priority': 0,
            'rule_version': 0, 'text': text[:500],
        }
        yield {'type': 'route', 'run_id': run_id,
               **{k: route.get(k) for k in (
                   'route_code', 'intent_code', 'intent_rule_code', 'intent_rule_id',
                   'confidence', 'matched_by', 'slots', 'missing_slots', 'module', 'status',
                   'rule_version')}}
        _update_run(run_id, conversation_id=conv_id, chat_message_id=user_msg.get('id'),
                    intent_code=route.get('intent_code') or '',
                    intent_rule_id=None, confidence=1.0, route_trace=route)
        releases = office_context.release_info()
        ctx = office_context.build_context(actor, route, text, session_id=session_id or '',
                                           releases=releases)
        dialogue = _recent_dialogue(conv_id, exclude_message_id=user_msg.get('id'))
        evidence = _base_evidence(route)
        evidence.update({'status': 'clarify', 'summary': clarify, 'skip_llm': True,
                         'unsure': True,
                         'facts': {'clarify': clarify,
                                   'candidates': (ref or {}).get('candidates') or []}})
        mod_ms = int((time.time() - mod_t0) * 1000)
    elif recall is not None:
        route = {
            'status': 'recall' if recall.get('hit') else 'recall_miss',
            'route_code': 'CTX-RECALL', 'intent_code': 'conversation.recall',
            'intent_rule_code': 'CTX-RECALL', 'intent_rule_id': None,
            'intent_rule_name': '旧消息检索', 'confidence': 1.0,
            'matched_by': 'recall', 'slots': {'terms': recall.get('terms') or []},
            'missing_slots': [], 'module': 'chat', 'capabilities': [], 'priority': 0,
            'rule_version': 0, 'text': text[:500],
        }
        yield {'type': 'route', 'run_id': run_id,
               **{k: route.get(k) for k in (
                   'route_code', 'intent_code', 'intent_rule_code', 'intent_rule_id',
                   'confidence', 'matched_by', 'slots', 'missing_slots', 'module', 'status',
                   'rule_version')}}
        _update_run(run_id, conversation_id=conv_id, chat_message_id=user_msg.get('id'),
                    intent_code=route.get('intent_code') or '',
                    intent_rule_id=None, confidence=1.0, route_trace=route)
        releases = office_context.release_info()
        ctx = office_context.build_context(actor, route, text, session_id=session_id or '',
                                           releases=releases)
        dialogue = _recent_dialogue(conv_id, exclude_message_id=user_msg.get('id'))
        evidence = _base_evidence(route)
        evidence.update({'status': 'recall' if recall.get('hit') else 'not_found',
                         'summary': recall.get('text') or '', 'skip_llm': True,
                         'unsure': not recall.get('hit'),
                         'facts': {'recall': {
                             'hit': recall.get('hit'), 'terms': recall.get('terms') or [],
                             'items': (recall.get('items') or [])[:5]}}})
        evidence.setdefault('tools', []).append(_tool(
            'search_messages', {'query': text},
            {'hit': recall.get('hit'), 'count': len(recall.get('items') or []),
             'terms': recall.get('terms') or []}))
        mod_ms = int((time.time() - mod_t0) * 1000)
    elif ref_reply:
        # S16-FIX：指代唯一命中后的确定性答复（不调模型、不写业务库）
        _st = str(ref_reply.get('status') or 'done')
        route = {
            'status': _st, 'route_code': 'CTX-REFERENCE',
            'intent_code': 'conversation.reference', 'intent_rule_code': 'CTX-REFERENCE',
            'intent_rule_id': None, 'intent_rule_name': '指代答复',
            'confidence': 1.0, 'matched_by': 'reference',
            'slots': {'ref_kind': (ref or {}).get('kind'),
                      'chosen': (ref or {}).get('chosen') or {}},
            'missing_slots': [], 'module': 'chat', 'capabilities': [], 'priority': 0,
            'rule_version': 0, 'text': text[:500],
        }
        yield {'type': 'route', 'run_id': run_id,
               **{k: route.get(k) for k in (
                   'route_code', 'intent_code', 'intent_rule_code', 'intent_rule_id',
                   'confidence', 'matched_by', 'slots', 'missing_slots', 'module', 'status',
                   'rule_version')}}
        _update_run(run_id, conversation_id=conv_id, chat_message_id=user_msg.get('id'),
                    intent_code=route.get('intent_code') or '',
                    intent_rule_id=None, confidence=1.0, route_trace=route)
        releases = office_context.release_info()
        ctx = office_context.build_context(actor, route, text, session_id=session_id or '',
                                           releases=releases)
        dialogue = _recent_dialogue(conv_id, exclude_message_id=user_msg.get('id'))
        evidence = _base_evidence(route)
        evidence.update({'status': _st, 'summary': ref_reply.get('answer') or '',
                         'skip_llm': True,
                         'unsure': bool(ref_reply.get('unsure')),
                         'facts': ref_reply.get('facts') or {}})
        if ref_reply.get('tool'):
            evidence.setdefault('tools', []).append(
                _tool(ref_reply['tool'].get('name') or 'workorder.get',
                      ref_reply['tool'].get('args') or {},
                      ref_reply['tool'].get('result'),
                      is_error=bool(ref_reply['tool'].get('is_error'))))
        mod_ms = int((time.time() - mod_t0) * 1000)
    elif case_hit:
        route = case_hit.get('route') or {}
        yield {'type': 'route', 'run_id': run_id,
               **{k: route.get(k) for k in (
                   'route_code', 'intent_code', 'intent_rule_code', 'intent_rule_id',
                   'confidence', 'matched_by', 'slots', 'missing_slots', 'module', 'status',
                   'rule_version')}}
        _update_run(run_id, conversation_id=conv_id, chat_message_id=user_msg.get('id'),
                    intent_code=route.get('intent_code') or '',
                    intent_rule_id=route.get('intent_rule_id'),
                    confidence=route.get('confidence') or 0, route_trace=route)
        releases = office_context.release_info()
        ctx = office_context.build_context(actor, route, text, session_id=session_id or '',
                                           releases=releases)
        dialogue = _recent_dialogue(conv_id, exclude_message_id=user_msg.get('id'))
        evidence = case_hit.get('evidence') or _base_evidence(route)
        mod_ms = int((time.time() - mod_t0) * 1000)
    else:
        # 3) 路由（同会话上下文；追问取上一轮 route_trace）
        previous = office_context.load_previous_route(conv_id)
        effective_todo_ref = todo_ref
        if (not effective_todo_ref and ref and ref.get('kind') == 'task'
                and ref.get('chosen')):
            effective_todo_ref = ref['chosen'].get('id')
        route = office_intent.route(
            text, actor, todo_ref=effective_todo_ref, draft_id=draft_id, previous_route=previous)
        yield {'type': 'route', 'run_id': run_id,
               **{k: route.get(k) for k in (
                   'route_code', 'intent_code', 'intent_rule_code', 'intent_rule_id',
                   'confidence', 'matched_by', 'slots', 'missing_slots', 'module', 'status',
                   'rule_version')}}
        _update_run(run_id, conversation_id=conv_id, chat_message_id=user_msg.get('id'),
                    intent_code=route.get('intent_code') or '',
                    intent_rule_id=route.get('intent_rule_id'),
                    confidence=route.get('confidence') or 0, route_trace=route)
        _maybe_reask_rephrase(actor, conv_id=conv_id, login=_login(actor), text=text,
                              run_id=run_id, message_id=user_msg.get('id'), route=route)
        releases = office_context.release_info()
        ctx = office_context.build_context(actor, route, text, session_id=session_id or '',
                                           releases=releases)
        dialogue = _recent_dialogue(conv_id, exclude_message_id=user_msg.get('id'))
        # 4) 模块
        mod_t0 = time.time()
        try:
            evidence = _run_module(route, actor, text, run_id=run_id,
                                   conversation_id=conv_id,
                                   user_message_id=user_msg.get('id'), channel='secretary')
        except Exception as exc:                        # noqa: BLE001
            logger.warning('office module failed: %s', exc)
            evidence = _base_evidence(route)
            evidence.update({'status': 'error', 'unsure': True, 'skip_llm': True,
                             'summary': '处理这句话时出错（%s），没有生成结果。'
                                        % type(exc).__name__})
        mod_ms = int((time.time() - mod_t0) * 1000)
    if evidence.get('status') == 'forbidden':
        yield {'type': 'error', 'run_id': run_id, 'code': 'FUNCTION_FORBIDDEN',
               'message': evidence.get('summary') or ''}
    if evidence.get('error_code'):
        yield {'type': 'error', 'run_id': run_id, 'code': evidence['error_code'],
               'message': evidence.get('summary') or ''}
    tools = evidence.get('tools') or []
    for t in tools:
        yield {'type': 'tool-call-start', 'run_id': run_id,
               'tool_call_id': t.get('call_id'), 'name': t.get('name'),
               'args': t.get('args') or {}}
        yield {'type': 'tool-call-result', 'run_id': run_id,
               'tool_call_id': t.get('call_id'),
               'result': (t.get('result') if isinstance(t.get('result'), str)
                          else json.dumps(t.get('result'), ensure_ascii=False, default=str)),
               'is_error': bool(t.get('is_error'))}
    # 5) citations 落库
    citations = _insert_citations(run_id, evidence.get('citations') or [])
    for c in citations:
        yield {'type': 'citation', 'run_id': run_id, 'seq': c.get('seq'),
               'citation_type': c.get('citation_type'), 'ref_id': c.get('ref_id'),
               'title': c.get('title') or '', 'version_no': c.get('version_no') or '',
               'snippet': c.get('snippet') or ''}
    # CASE-01：事项步骤/确认单（独立事件，前端可先渲染事项卡再看回答）
    if evidence.get('case'):
        yield {'type': 'case', 'run_id': run_id, 'case': evidence['case']}
    # 6) 答案（模型/降级）
    ans = _prepare_answer(actor, route, text, evidence, citations, ctx, dialogue)
    answer = ans.get('answer') or ''
    model_status = ans.get('status') or 'skipped'
    if model_status == 'model_unavailable':
        yield {'type': 'error', 'run_id': run_id, 'code': 'MODEL_UNAVAILABLE',
               'message': '模型暂时不可用，已按规则模板降级（写操作未执行）'}
    elif model_status == 'model_output_invalid':
        yield {'type': 'error', 'run_id': run_id, 'code': 'MODEL_OUTPUT_INVALID',
               'message': '模型输出未通过结构/引用/数字校验，已按规则模板降级'}
    for i in range(0, len(answer), 160):
        yield {'type': 'text-delta', 'run_id': run_id, 'text': answer[i:i + 160]}
    # 7) 卡片 + 助手消息
    card = _final_card(evidence, answer, citations, route, run_id)
    yield {'type': 'card', 'run_id': run_id, 'card': card}
    assistant = None
    try:
        assistant, logins = _append_message(
            conv_id, login='secretary', kind='card',
            body={'text': answer, 'run_id': run_id},
            sender_kind='bot', card_json=card, reply_to_id=user_msg.get('id'))
        await chat_ws.push_message(logins, assistant)
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office assistant message save failed: %s', exc)
    if assistant:
        _update_run(run_id, chat_message_id=int(assistant.get('id') or 0))
        try:
            case_id = int((evidence.get('facts') or {}).get('case_run_id') or 0)
            if case_id:
                from app.office import cases as office_cases

                office_cases.set_message_anchor(case_id, int(assistant.get('id') or 0))
        except Exception:                               # noqa: BLE001 - 锚点失败不影响回答
            pass
    # 8) module_run + 隐式反馈
    if not evidence.get('skip_module_run') and route.get('module'):
        _record_module_run(
            run_id, route.get('module') or '', {'text': text[:500],
                                                'route': route.get('intent_code')},
            {'status': evidence.get('status'), 'summary': evidence.get('summary'),
             'facts': evidence.get('facts'), 'tools': evidence.get('tools')},
            'ask' if evidence.get('status') in ('ask',) else
            ('failed' if evidence.get('status') == 'error' else 'done'),
            error='' if evidence.get('status') != 'error' else evidence.get('summary') or '',
            elapsed_ms=mod_ms)
    _feedback_hooks(actor, run_id=run_id, conversation_id=conv_id,
                    user_message_id=user_msg.get('id'), session_id=session_id,
                    route=route, evidence=evidence)
    # 9) run 收尾
    ms = int((time.time() - started) * 1000)
    status = 'stopped' if _stopped(run_id) else ('failed' if evidence.get('status') == 'error'
                                                  and not answer else 'done')
    snapshot = _answer_snapshot(answer, citations, route, evidence, model,
                                ctx.get('context_version') or {}, guard_status=model_status)
    _update_run(run_id, conversation_id=conv_id,
                chat_message_id=(assistant or {}).get('id') or user_msg.get('id'),
                intent_code=route.get('intent_code') or '',
                intent_rule_id=route.get('intent_rule_id'),
                confidence=route.get('confidence') or 0,
                route_trace={**route, 'guard': {'model': model_status,
                                                'issues': ans.get('issues') or []}},
                release_batch_id=ctx.get('release_batch_id'),
                answer_snapshot=snapshot,
                context_version=ctx.get('context_version') or {})
    _end_run(run_id, status, error='', ms=ms)
    STOP.discard(str(run_id))
    yield {'type': 'finish', 'run_id': run_id, 'session_id': session_id,
           'conversation_id': conv_id, 'status': status, 'answer': answer,
           'artifacts': [], 'usage': {'tokens': 0}, 'ms': ms,
           'route': snapshot['route'], 'guard': {'model': model_status,
                                                 'issues': ans.get('issues') or []},
           'degraded': bool(ans.get('degraded')), 'message_id': assistant.get('id')
           if assistant else None}


# ── group @秘书 ─────────────────────────────────────────────────────────

def _triggers() -> list[str]:
    raw = os.getenv('OFFICE_SECRETARY_TRIGGERS') or '@我的秘书,@秘书'
    return [x.strip() for x in raw.split(',') if x.strip()]


def strip_trigger(text: str) -> str | None:
    """文本命中群触发词 → 返回去掉触发词后的正文；否则 None。"""
    t = str(text or '')
    hit = None
    for trig in sorted(_triggers(), key=len, reverse=True):
        if trig and trig in t:
            hit = trig
            break
    if hit is None:
        return None
    t = t.replace(hit, ' ')
    t = re.sub(r'(?<!\w)@[^\s@]{1,20}', ' ', t)          # 去掉其它 @名字
    return re.sub(r'\s+', ' ', t).strip()


def group_reply(conv_id: int, source_message_id: int, actor, text: str) -> dict | None:
    """群 @秘书：一条回复按源消息 id 幂等；返回写入的助手消息（已存在/沉默返回 None）。"""
    _ensure()
    if not _uid(actor):
        return None
    # 幂等预检
    with SessionLocalChat() as db:
        hit = db.execute(sa_text(
            "SELECT id FROM ad_chat.chat_message WHERE conversation_id = :c "
            "AND reply_to_id = :m AND sender_login = 'secretary' AND deleted_flag = 0 LIMIT 1"),
            {'c': int(conv_id), 'm': int(source_message_id)}).scalar()
    if hit:
        return None
    try:
        info = _conv_and_logins(actor, conv_id)
    except ValueError:
        return None
    if info.get('kind') != 'group':
        return None
    previous = office_context.load_previous_route(conv_id)
    route = office_intent.route(text, actor, previous_route=previous)
    ic = route.get('intent_code') or ''
    status = route.get('status')
    if ic == 'chat.smalltalk' or status in ('unmatched', 'not_configured', 'fallback'):
        return None                                     # 闲聊/无匹配：沉默
    run_id = _start_run(info.get('session_id'), actor, _model_name())
    releases = office_context.release_info()
    ctx = office_context.build_context(actor, route, text,
                                       session_id=info.get('session_id') or '',
                                       releases=releases)
    try:
        evidence = _run_module(route, actor, text, run_id=run_id,
                               conversation_id=int(conv_id),
                               user_message_id=int(source_message_id), channel='group')
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office group module failed: %s', exc)
        evidence = _base_evidence(route)
        evidence.update({'status': 'error', 'unsure': True, 'skip_llm': True,
                         'summary': '处理失败（%s）。' % type(exc).__name__})
    if evidence.get('silent') or route.get('status') == 'ask':
        # 群内缺槽位追问不刷屏（保持一条/沉默）；只有明确可答的才回复
        if route.get('status') == 'ask':
            _end_run(run_id, 'done', ms=0)
            return None
        _end_run(run_id, 'done', ms=0)
        return None
    citations = _insert_citations(run_id, evidence.get('citations') or [])
    answer = str(evidence.get('summary') or '')
    card = _final_card(evidence, answer, citations, route, run_id)
    reply, logins = _append_message(
        int(conv_id), login='secretary', kind='card',
        body={'text': answer, 'run_id': run_id}, sender_kind='bot',
        card_json=card, reply_to_id=int(source_message_id))
    mod_ms = 0
    if not evidence.get('skip_module_run') and route.get('module'):
        _record_module_run(run_id, route.get('module') or '',
                           {'text': text[:500], 'channel': 'group'},
                           {'status': evidence.get('status'), 'summary': answer,
                            'facts': evidence.get('facts'), 'tools': evidence.get('tools')},
                           'done', elapsed_ms=mod_ms)
    snapshot = _answer_snapshot(answer, citations, route, evidence, _model_name(),
                                ctx.get('context_version') or {}, guard_status='skipped')
    _update_run(run_id, conversation_id=int(conv_id),
                chat_message_id=int(reply.get('id') or source_message_id),
                intent_code=route.get('intent_code') or '',
                intent_rule_id=route.get('intent_rule_id'),
                confidence=route.get('confidence') or 0,
                route_trace={**route, 'channel': 'group', 'message_id': int(reply['id'])},
                release_batch_id=ctx.get('release_batch_id'),
                answer_snapshot=snapshot, context_version=ctx.get('context_version') or {})
    _end_run(run_id, 'done', ms=0)
    _feedback_hooks(actor, run_id=run_id, conversation_id=int(conv_id),
                    user_message_id=int(source_message_id),
                    session_id=info.get('session_id'), route=route, evidence=evidence)
    return reply
