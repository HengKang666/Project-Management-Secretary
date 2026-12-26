# -*- coding: utf-8 -*-
"""office 定时任务（DATA-02）。`tick()` 由 chat.jobs.tick 调用；也可单独调用/测试。"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def tick(now=None, force: bool = False) -> dict:
    """跑一轮预警扫描（非 dry-run，按 trigger 调度）。失败如实返回，不抛。"""
    try:
        from app.office.modules import alert as alert_module

        res = alert_module.scan(dry_run=False, now=now, trigger='tick', force=force)
        if res.get('hits'):
            logger.info('办公平台预警扫描 | 规则 %s，命中 %s，新建 %s',
                        res.get('scanned_rules'), res.get('hits'), res.get('created'))
        return res
    except Exception as exc:                            # noqa: BLE001
        logger.warning('办公平台预警扫描失败：%s', exc)
        return {'status': 'error', 'message': str(exc)[:300]}
