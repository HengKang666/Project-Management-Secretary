# -*- coding: utf-8 -*-
"""任务督办模块适配（B08）：桥接现有 chat 任务（自查/催办/草稿派发/确认条/回执/周期）。

任务派发仍走 `chat.intake.maybe_draft` + 原确认条；草稿 payload 带 `_source_run_id`，
确认建任务时由 `chat.api.confirm_draft` 写入 `ad_chat.chat_task.source_run_id`。
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from sqlalchemy import text as sa_text

from app.core.database import SessionLocalChat
from app.office.modules.base import ModuleResult, new_result


def _tool(name: str, args: dict, result, *, is_error: bool = False) -> dict:
    return {'call_id': 'tc-' + name, 'name': name, 'args': args or {}, 'result': result,
            'is_error': bool(is_error)}


def task_card(items: list[dict], *, title: str = '我的待办', summary: str = '',
              draft: dict | None = None, run_id: str = '') -> dict:
    card = {'type': 'task', 'title': title, 'items': items, 'summary': summary,
            'run_id': run_id}
    if draft:
        p = draft.get('payload') or {}
        owner = p.get('owner') if isinstance(p.get('owner'), dict) else {}
        card.update({'draft_id': draft.get('id') or draft.get('draft_id'),
                     'status': 'pending',
                     'owner_login': owner.get('login') or p.get('owner_login') or '',
                     'owner_name': owner.get('name') or '',
                     'due': p.get('due') or p.get('due_at'),
                     'conversation_id': draft.get('conversation_id'),
                     'message_id': draft.get('message_id')})
    return card


def link_source_run(draft_id, run_id: str | None) -> None:
    """给任务草稿记来源 run（确认建任务时写入 chat_task.source_run_id）。"""
    if not draft_id or not run_id:
        return
    try:
        with SessionLocalChat.begin() as db:
            db.execute(sa_text(
                "UPDATE ad_chat.chat_task_draft SET payload = payload || CAST(:p AS jsonb) "
                "WHERE id = :i"), {'p': json.dumps({'_source_run_id': str(run_id)}),
                                   'i': int(draft_id)})
    except Exception:                                   # noqa: BLE001 - 留痕失败不挡派发
        pass


def run(actor, params: dict, run_id: str | None = None, *, route: dict | None = None) -> ModuleResult:
    """params：{text, slots?, conversation_id?, user_message_id?, channel?}。"""
    from app.chat import task_store
    from app.chat.task_view import CST, rfc3339

    ev = new_result(route)
    ev['module'] = 'task'
    if not ev.get('intent_code'):
        ev['intent_code'] = 'task.dispatch'
    raw = dict(params or {})
    text = str(raw.get('text') or '')
    slots = dict(raw.get('slots') or {})
    login = str(getattr(actor, 'username', '') or '').strip()
    conversation_id = raw.get('conversation_id')
    user_message_id = raw.get('user_message_id')
    channel = str(raw.get('channel') or 'secretary')
    run_id = str(run_id or '')
    # 显式待办引用
    tr = slots.get('todo_ref')
    if tr:
        try:
            from app.agent import runtime as agent_runtime

            ref = agent_runtime.parse_todo_ref(tr)
            if ref and ref.get('kind') in ('task', 'alert'):
                item = task_store.task_detail(login, int(ref['id']),
                                              is_admin=bool(getattr(actor, 'is_admin', False)))
                ev['facts'] = {'task': item}
                ev['tools'].append(_tool('todo_get', ref, {'ok': True}))
                ev['summary'] = '待办 #%s：%s（%s，截止 %s）' % (
                    item.get('id'), item.get('title') or '', item.get('status') or '',
                    item.get('due_at') or '无')
                ev['cards'].append(task_card([item], title=item.get('title') or '待办',
                                             summary=ev['summary'], run_id=run_id))
                return ev
        except Exception as exc:                        # noqa: BLE001
            ev.update({'status': 'error', 'unsure': True, 'skip_llm': True,
                       'summary': '读取待办失败（%s）。' % (
                           getattr(exc, 'message', None) or str(exc)[:200])})
            return ev
    # 催办
    owner_name = str(slots.get('owner_name') or '').strip()
    if owner_name or '催' in text:
        name = owner_name or ((re.search(r'催(?:一下|一催)?\s*([\u4e00-\u9fa5]{2,4})',
                                         text) or [None, ''])[1] or '')
        target = None
        try:
            sent = task_store.sent(login, 100) or []
        except Exception:                               # noqa: BLE001
            sent = []
        for t in sent:
            if str(t.get('status') or '') in ('closed', 'cancelled'):
                continue
            if name and (name in str(t.get('owner_name') or '') or
                         name == str(t.get('owner_login') or '')):
                target = t
                break
        if target is None:
            ev.update({'status': 'ask', 'unsure': True, 'skip_llm': True,
                       'summary': '没找到你发出的、负责人是「%s」的未结束任务，无法催办。'
                                  % (name or '（未指明）')})
            return ev
        ev['tools'].append(_tool('task_urge', {'task_id': target['id'], 'text': text}, None))
        try:
            res = task_store.urge({'login': login, 'is_admin': bool(
                getattr(actor, 'is_admin', False))}, int(target['id']), text=text or '')
        except Exception as exc:                        # noqa: BLE001
            code_ = getattr(exc, 'code', 'URGE_FAILED')
            msg = getattr(exc, 'message', None) or str(exc)[:200]
            ev['tools'][-1].update({'is_error': True, 'result': {'code': code_, 'message': msg}})
            ev.update({'status': 'error', 'unsure': True, 'skip_llm': True,
                       'summary': '催办失败（%s）：%s' % (code_, msg)})
            return ev
        ev['tools'][-1]['result'] = {'ok': True, 'notice_id': res.get('notice_id')}
        ev['summary'] = '已催办：%s（负责人 %s）' % (
            target.get('title') or '', target.get('owner_name') or target.get('owner_login') or '')
        ev['facts'] = {'urged': target.get('id'), 'result': res.get('notice_id')}
        ev['cards'].append(task_card([target], title='已催办', summary=ev['summary'],
                                     run_id=run_id))
        return ev
    # 查询待办（含「看下这周有什么逾期的」）
    queryish = any(k in text for k in (
        '待办', '逾期', '任务', '这周', '本周', '有哪些', '看看', '查一下', '到期', '进度'))
    if queryish:
        try:
            tasks = task_store.my_open(login, 100) or []
        except Exception as exc:                        # noqa: BLE001
            ev.update({'status': 'error', 'unsure': True, 'skip_llm': True,
                       'summary': '读取待办失败（%s）。' % type(exc).__name__})
            return ev
        now = rfc3339(datetime.now(CST))
        if '逾期' in text:
            tasks = [t for t in tasks if t.get('due_at') and str(t['due_at']) < now]
        ev['tools'].append(_tool('list_todos', {'status': 'open'}, {'count': len(tasks)}))
        items = [{'id': t.get('id'), 'title': t.get('title') or '', 'status': t.get('status'),
                  'due_at': t.get('due_at'), 'priority': t.get('level'),
                  'overdue': bool(t.get('due_at') and str(t['due_at']) < now),
                  'source_kind': t.get('source_kind') or 'chat'} for t in tasks]
        if not tasks:
            summary = '你目前没有逾期的待办。' if '逾期' in text else '你目前没有未完成的待办。'
        else:
            summary = '你目前有 %d 条待办：' % len(items) + '；'.join(
                '%s%s' % (x['title'], '（已逾期）' if x['overdue'] else '') for x in items[:10])
        ev['facts'] = {'tasks': items}
        ev['summary'] = summary
        ev['cards'].append(task_card(items, title='我的待办', summary=summary,
                                     run_id=run_id))
        return ev
    # 任务派发：私聊复用现有 intake（群内保持既有任务识别边界，不重复建草稿）
    if channel == 'group':
        ev.update({'status': 'silent', 'skip_llm': True, 'silent': True})
        return ev
    if not conversation_id or not user_message_id:
        ev.update({'status': 'ask', 'unsure': True, 'skip_llm': True,
                   'summary': '要派什么任务？请说清事、负责人和期限。'})
        return ev
    from app.chat import intake

    ev['tools'].append(_tool('task_draft', {'text': text}, None))
    try:
        draft = intake.maybe_draft('text', text, message_id=int(user_message_id),
                                   conversation_id=int(conversation_id),
                                   login=login,
                                   name=getattr(actor, 'display_name', '') or login,
                                   is_group=False)
    except Exception as exc:                            # noqa: BLE001
        ev['tools'][-1].update({'is_error': True, 'result': {'error': type(exc).__name__}})
        ev.update({'status': 'error', 'unsure': True, 'skip_llm': True,
                   'summary': '任务草稿识别失败（%s），没有创建任何任务。' % type(exc).__name__})
        return ev
    if not draft:
        ev['tools'][-1]['result'] = {'ok': False, 'reason': 'not_task'}
        ev.update({'status': 'ask', 'unsure': True, 'skip_llm': True,
                   'summary': '这句话没有识别出可派发的任务；请补充清楚的事、负责人和期限。'})
        return ev
    if run_id and draft.get('id'):
        link_source_run(draft.get('id'), run_id)
    p = draft.get('payload') or {}
    owner = p.get('owner') if isinstance(p.get('owner'), dict) else {}
    ev['tools'][-1]['result'] = {'ok': True, 'draft_id': draft.get('id')}
    ev['facts'] = {'draft': draft}
    ev['summary'] = ('已生成任务草稿（待确认）：%s；负责人 %s；截止 %s。'
                     '确认后才会真正派发。' % (
                         p.get('title') or '', owner.get('name') or owner.get('login') or '待定',
                         p.get('due') or '待定'))
    ev['cards'].append(task_card([], title=p.get('title') or '任务草稿',
                                 summary=ev['summary'], draft=draft, run_id=run_id))
    return ev
