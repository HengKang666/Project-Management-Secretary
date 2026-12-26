# -*- coding: utf-8 -*-
"""聊天任务后台 job（W78）：逾期原群问一句。

- 每 10 分钟扫一次 `chat_task`：status in (pending, doing)、due_at 已过、有来源会话
- 在原群发一条 system 消息「「标题」这条今天到期，还需要吗？」
- 同任务同自然日只问一次（chat_task_notice 账本）；不发私聊、不推通知
"""
from __future__ import annotations

import logging
from datetime import datetime

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import text

from app.chat import notify, remind
from app.core.database import SessionLocalChat

logger = logging.getLogger(__name__)

INTERVAL_SECONDS = 600
_SCHED: dict = {'s': None}


def sweep(now: datetime | None = None) -> dict:
    """扫一轮；返回 {scanned, asked}。供单测直接调用。"""
    now = now or datetime.now().astimezone()
    with SessionLocalChat() as db:
        rows = db.execute(text(
            "SELECT id, title, owner_login, conversation_id FROM ad_chat.chat_task "
            "WHERE status IN ('pending','doing') AND deleted_flag = 0 "
            "  AND due_at IS NOT NULL AND due_at < :now "
            "  AND conversation_id IS NOT NULL"),
            {'now': now}).mappings().all()
    asked = 0
    for r in rows:
        try:
            if notify.overdue_once(int(r['id']), r['owner_login'] or '',
                                   r['title'] or '', int(r['conversation_id']), now=now):
                asked += 1
        except Exception as exc:                    # noqa: BLE001 - 单条失败不拖累整轮
            logger.warning('chat_overdue_failed task=%s: %s', r['id'], exc)
    return {'scanned': len(rows), 'asked': asked}


def _remind_sweep(now=None) -> dict:
    """旧的到期私聊提醒（remind 同口径），但跳过通知直派任务（它们走新通知提醒）。"""
    now = now or datetime.now().astimezone()
    with SessionLocalChat() as db:
        rows = db.execute(text(
            "SELECT id, title, owner_login, owner_name, due_at, advice, status "
            "FROM ad_chat.chat_task WHERE status IN ('pending','doing') "
            "AND deleted_flag = 0 AND due_at IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM ad_chat.chat_task_event e "
            "                WHERE e.task_id = ad_chat.chat_task.id AND e.action = 'dispatch' "
            "                  AND e.payload->>'source' = 'notification')")).mappings().all()
    sent = 0
    for r in rows:
        try:
            if remind._send(dict(r), now):
                sent += 1
        except Exception as exc:                    # noqa: BLE001 - 单条失败不拖累整轮
            logger.warning('remind_failed task=%s: %s', r['id'], exc)
    return {'scanned': len(rows), 'sent': sent}


def tick() -> None:
    try:
        res = sweep()
        if res['asked']:
            logger.info('聊天逾期提醒 | 扫描 %d 条，问出 %d 条',
                        res['scanned'], res['asked'])
    except Exception as exc:                        # noqa: BLE001
        logger.warning('聊天逾期提醒失败：%s', exc)
    try:
        rem = _remind_sweep()
        if rem['sent']:
            logger.info('聊天主动提醒 | 扫描 %d 条，私聊 %d 条',
                        rem['scanned'], rem['sent'])
    except Exception as exc:                        # noqa: BLE001
        logger.warning('聊天主动提醒失败：%s', exc)
    try:
        from app.chat import periodic

        per = periodic.sweep()
        if per['generated'] or per['reminded'] or per['pending'] or per['abandoned']:
            logger.info('周期任务 | 扫描 %d 条规则，生成 %d 条任务，私聊 %d 条（补发 %d），'
                        '待补发 %d 条，放弃 %d 条',
                        per['scanned'], per['generated'], per['reminded'], per['retried'],
                        per['pending'], per['abandoned'])
    except Exception as exc:                        # noqa: BLE001
        logger.warning('周期任务扫描失败：%s', exc)
    try:                                             # W153：未对账告警定时扫描（幂等）
        from app.actions import audit_api

        alerts = audit_api.scan_unreconciled()
        if alerts:
            logger.info('未对账告警 | 新增 %d 条管理员站内通知', len(alerts))
    except Exception as exc:                        # noqa: BLE001
        logger.warning('未对账告警扫描失败：%s', exc)
    try:                                             # DATA-02：办公平台预警扫描（异常不影响旧任务）
        from app.office import jobs as office_jobs

        office_jobs.tick()
    except Exception as exc:                        # noqa: BLE001
        logger.warning('办公平台预警扫描失败：%s', exc)
    try:                                             # N-02：通知到期/逾期提醒（幂等，失败不挡 tick）
        from app.office import notifications as office_notifications

        nrem = office_notifications.sweep_due()
        if nrem.get('sent'):
            logger.info('办公平台通知提醒 | 扫描 %d 批，发 %d 条，跳过 %d 条',
                        nrem.get('scanned') or 0, nrem.get('sent') or 0,
                        nrem.get('skipped') or 0)
    except Exception as exc:                        # noqa: BLE001
        logger.warning('办公平台通知提醒失败：%s', exc)


def start() -> None:
    if _SCHED['s'] is not None:
        return
    s = BackgroundScheduler()
    s.add_job(tick, IntervalTrigger(seconds=INTERVAL_SECONDS), id='chat_overdue',
              max_instances=1, coalesce=True)
    s.start()
    _SCHED['s'] = s
    # W150：启动时先补扫一次周期任务（服务停过 → 重启即补最近一个错过周期，不等 10 分钟）
    try:
        from app.chat import periodic

        per = periodic.sweep()
        if per['generated']:
            logger.info('周期任务启动补扫 | 扫描 %d 条规则，补生成 %d 条任务',
                        per['scanned'], per['generated'])
    except Exception as exc:                        # noqa: BLE001 - 补扫失败不影响启动
        logger.warning('周期任务启动补扫失败：%s', exc)
    # W131：启动预热模型（后台线程，失败不影响启动）
    try:
        from app.chat import intake

        intake.warm_model()
    except Exception as exc:                        # noqa: BLE001
        logger.warning('聊天识别模型预热失败：%s', exc)


def stop() -> None:
    s = _SCHED.pop('s', None)
    if s is not None:
        try:
            s.shutdown(wait=False)
        except Exception:                           # noqa: BLE001
            pass
