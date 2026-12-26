# -*- coding: utf-8 -*-
"""草稿建议异步回填（W68）。

发消息只做规则识别 + 落草稿（advice 先空），POST 立刻返回；
本模块在后台线程生成 advice（模型 1.2s 超时、失败模板），再更新草稿并推 WS 事件：

    {"type": "draft_update", "conversation_id": <id>, "draft": {完整草稿对象}}

注意：这里用独立线程池，不依赖请求所在 event loop 的生命周期（TestClient 每个请求
会关自己的 loop）；WS 推送通过 `run_coroutine_threadsafe` 投回捕获到的主 loop。

确认时 advice 还没回填也允许为空，不阻塞、不报错。
"""
from __future__ import annotations

import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor

from app.chat import advice

logger = logging.getLogger(__name__)

_EXEC = ThreadPoolExecutor(max_workers=4, thread_name_prefix='draft-advice')


def schedule(draft: dict, text: str, logins: list[str]) -> None:
    """把回填任务丢进后台线程；没有 event loop（纯同步调用）也能生成，只是不推 WS。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    _EXEC.submit(_run, draft, text, list(logins or []), loop)


def _run(draft: dict, text: str, logins: list[str], loop) -> None:
    draft_id = int(draft['id'])
    try:
        payload = dict(draft.get('payload') or {})
        generated = advice.generate(text, payload)
        updated = _fill(draft_id, generated)
        if updated is None:
            return
        event = {'type': 'draft_update',
                 'conversation_id': updated['conversation_id'],
                 'draft': updated}
        _deliver(logins, event, loop)
    except Exception as exc:                            # noqa: BLE001 - 后台失败不影响消息
        logger.warning('draft_advice_error draft=%s: %s', draft_id, exc)


def _deliver(logins: list[str], event: dict, loop) -> None:
    """把事件投回主 loop 的 WS 广播；loop 已关（如单测）就只跳过推送。"""
    if loop is None or not loop.is_running():
        return
    try:
        asyncio.run_coroutine_threadsafe(_push(logins, event), loop)
    except Exception as exc:                            # noqa: BLE001 - 推不到不影响库
        logger.warning('draft_advice_push_error: %s', exc)


async def _push(logins: list[str], event: dict) -> None:
    from app.chat import ws

    await ws.push_event(logins, event)


def _fill(draft_id: int, generated: dict) -> dict | None:
    """把 advice 写回草稿 payload，返回与 GET /tasks/drafts 同结构的草稿对象。"""
    from app.chat.models import Draft
    from app.core.database import SessionLocalChat

    with SessionLocalChat.begin() as db:
        d = db.get(Draft, int(draft_id))
        if d is None:
            return None
        payload = dict(d.payload or {})
        payload['advice'] = generated
        d.payload = payload
        db.flush()
        # 草稿已经确认成任务了：把建议和「查了什么」补到任务上（同一条事件就地更新）
        if d.status == 'confirmed' and d.task_id:
            _sync_task(db, int(d.task_id), generated)
        return {'id': d.id, 'message_id': d.message_id,
                'conversation_id': d.conversation_id, 'payload': payload,
                'status': d.status, 'task_id': d.task_id,
                'created_by': d.created_by,
                'created_at': d.created_at.isoformat() if d.created_at else None}


def _sync_task(db, task_id: int, generated: dict) -> None:
    from sqlalchemy import text

    from app.chat import task_store

    try:
        db.execute(text('UPDATE ad_chat.chat_task SET advice = CAST(:a AS jsonb), '
                        'updated_at = now() WHERE id = :i AND deleted_flag = 0'),
                   {'a': json.dumps(generated, ensure_ascii=False), 'i': int(task_id)})
        task_store.set_advice_trace(
            int(task_id), task_store.advice_trace_payload(generated), db=db)
    except Exception as exc:                            # noqa: BLE001 - 补写失败不影响回填
        logger.warning('advice_sync_task_failed task=%s: %s', task_id, exc)
