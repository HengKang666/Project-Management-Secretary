# -*- coding: utf-8 -*-
"""业务办理模块适配（B08）：写操作只生成 ACT-01 确认卡，运行时绝不执行。

`drafts.create_from_request` → 待确认草稿 + 确认卡；`executor.execute/confirm_draft`
只能由本人在 `POST /api/actions/drafts/{id}/confirm` 触发。
"""
from __future__ import annotations

import re

from sqlalchemy import text as sa_text

from app.core.database import SessionLocalChat
from app.office.modules.base import ModuleResult, new_result


def confirm_card(draft: dict, run_id: str) -> dict:
    base = dict(draft.get('card') or {})
    base.update({
        'type': 'confirm',
        'draft_id': draft.get('draft_id') or draft.get('id'),
        'action_id': draft.get('action_id') or base.get('action_id') or '',
        'run_id': run_id,
        'request_id': draft.get('request_id') or '',
        'payload': draft.get('payload') or base.get('params') or {},
        'reversible': bool(base.get('reversible')),
        'reversible_text': base.get('reversible_text') or '',
        'need_second_confirm': bool(draft.get('need_second_confirm')
                                    or base.get('need_second_confirm')),
        'risk_level': draft.get('risk_level') or base.get('risk_level') or '',
        'expires_at': draft.get('expires_at'),
        'status': draft.get('status') or 'pending',
    })
    return base


def run(actor, params: dict, run_id: str | None = None, *, route: dict | None = None) -> ModuleResult:
    """params：{text, slots: {action?, object_id?, work_status?, draft_id?}, channel?}。"""
    from app.actions import drafts, executor

    ev = new_result(route)
    ev['module'] = 'action'
    if not ev.get('intent_code'):
        ev['intent_code'] = 'action.write'
    raw = dict(params or {})
    text = str(raw.get('text') or '')
    slots = dict(raw.get('slots') or {})
    run_id = str(run_id or '')
    # 显式草稿回调：只定位，不重新生成
    if slots.get('draft_id'):
        try:
            d = drafts.get_for(actor, int(slots['draft_id']))
        except Exception as exc:                        # noqa: BLE001
            ev.update({'status': 'error', 'unsure': True, 'skip_llm': True,
                       'summary': '没有找到这个动作草稿（%s）。' % (
                           getattr(exc, 'message', None) or str(exc)[:200])})
            return ev
        card = confirm_card(d, run_id)
        ev['cards'].append(card)
        ev.update({'status': 'done', 'skip_llm': True,
                   'summary': '已定位待确认草稿 #%s（%s）。请本人点确认后才提交；本轮未执行任何写操作。'
                              % (d.get('draft_id'), d.get('action_id') or '')})
        return ev
    action_id = str(slots.get('action') or '').strip()
    if not action_id:
        ev.update({'status': 'ask', 'missing': ['action'], 'unsure': True, 'skip_llm': True,
                   'summary': '要办哪件事？目前支持修改工单状态（如：把工单101改成验收完成）'
                              '和预算调剂（需要县公司、年度和明细）。'})
        return ev
    p = {}
    if action_id == 'workorder.update':
        raw_id = slots.get('object_id')
        if raw_id is None or str(raw_id).strip() == '':
            ev.update({'status': 'ask', 'missing': ['object'], 'unsure': True,
                       'skip_llm': True,
                       'summary': '要改哪一条工单？请提供工单编号（例如：把工单101改成验收完成）。'})
            return ev
        try:
            p['id'] = int(raw_id)
        except (TypeError, ValueError):
            ev.update({'status': 'ask', 'missing': ['object'], 'unsure': True,
                       'skip_llm': True,
                       'summary': '工单编号要是数字（例如：把工单101改成验收完成）。'})
            return ev
        if slots.get('work_status') is None:
            ev.update({'status': 'ask', 'missing': ['work_status'], 'unsure': True,
                       'skip_llm': True,
                       'summary': '要把这条工单改成什么状态？支持：待处理/审核通过待施工（3）、'
                                  '施工中（6）、完工/待验收（7）、验收完成（10）。'})
            return ev
        p['workStatus'] = int(slots['work_status'])
    elif action_id == 'budget.adjustment.submit':
        m = re.search(r'(20\d{2})\s*年', text or '')
        if m:
            p['year'] = m.group(1)
        elif slots.get('time'):
            p['year'] = str(slots['time'])[:4]
        m = re.search(r'县公司\s*#?(\d+)', text or '')
        if m:
            p['countyCompanyId'] = int(m.group(1))
    ev['tools'].append({'call_id': 'tc-action', 'name': 'action_draft_create',
                        'args': {'action_id': action_id, 'params': p}, 'result': None,
                        'is_error': False})
    try:
        with SessionLocalChat() as db:
            draft = drafts.create_from_request(db, actor, action_id, p)
    except executor.ActionError as exc:
        ev['tools'][-1].update({'is_error': True,
                                'result': {'code': exc.code, 'message': exc.message}})
        st = 'ask' if exc.code in ('ACTION_BAD_PARAMS', 'ACTION_DRAFT_UNSUPPORTED') else 'error'
        ev.update({'status': st, 'unsure': True, 'skip_llm': True,
                   'summary': exc.message or '生成草稿失败，未执行任何写操作。'})
        return ev
    except Exception as exc:                            # noqa: BLE001
        ev['tools'][-1].update({'is_error': True, 'result': {'error': type(exc).__name__}})
        ev.update({'status': 'error', 'unsure': True, 'skip_llm': True,
                   'summary': '生成确认卡失败（%s），未执行任何写操作。' % type(exc).__name__})
        return ev
    if draft.get('created') is False and draft.get('status') == 'submitted':
        ev['summary'] = '这个草稿已经提交过了（#%s），不会重复执行。' % draft.get('draft_id')
    else:
        ev['summary'] = ('已生成待确认草稿 #%s（%s）：请在确认卡上核对改前改后信息后'
                         '由本人确认；本轮未执行任何写操作。'
                         % (draft.get('draft_id'), action_id))
    card = confirm_card(draft, run_id)
    ev['cards'].append(card)
    ev['facts'] = {'draft_id': draft.get('draft_id'), 'action_id': action_id,
                   'card': card, 'payload': draft.get('payload') or {}}
    ev['tools'][-1]['result'] = {'ok': True, 'draft_id': draft.get('draft_id'),
                                 'action_id': action_id, 'status': draft.get('status')}
    if run_id and draft.get('draft_id'):
        try:
            with SessionLocalChat.begin() as db:
                db.execute(sa_text('UPDATE ad_chat.chat_action_draft '
                                   'SET run_id = CAST(:r AS uuid) WHERE id = :i'),
                           {'r': run_id, 'i': int(draft['draft_id'])})
        except Exception:                               # noqa: BLE001
            pass
    return ev
