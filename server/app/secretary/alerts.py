# -*- coding: utf-8 -*-
"""每日预警（系统账号调用）：按账号返回「这个人今天该办的事」。

用途没变（原来 `/api/alerts/daily` 就是这个语义），数据源在 2026-12-10 换成
**预警任务**（`ad_chat.chat_task`，`dedupe_key like 'alert:%'`）：旧引擎 `app.workflow` 已随框架替换删除，
且新框架里没有 `store.list_notifies`，预警的落脚点改成每人一行收件箱。
字段翻译在 `app/services/alert_feed.py`，对外形状保持原样（调用方按
`alerts[].type/level/title/count` 取值）。
待办库不可达时返回 `status=unknown` + 原因，**不许 500** —— 调用方是定时任务，
一次失败可以下次再来，抛 500 只会让对方以为接口挂了。
"""
from __future__ import annotations

import time


def daily(account: str, today: str | None = None, when: str | None = None,
          limit: int = 10) -> dict:
    acct = (account or "").strip()
    out = {"status": "ok", "account": acct, "alerts": [], "checked_at": _now(today, when)}
    if not acct:
        out.update({"status": "bad_request", "error": "缺少 account"})
        return out
    try:
        from app.services import alert_feed

        res = alert_feed.daily_alerts(acct, limit)
    except Exception as exc:                          # noqa: BLE001 - 待办库可能没起
        out.update({"status": "unknown",
                    "error": "%s: %s" % (type(exc).__name__, str(exc)[:160])})
        return out

    items = res.get("alerts") or []
    out["alerts"] = items
    out["unread"] = res.get("unread", len(items))
    out["total"] = res.get("total", len(items))
    if not items:
        out["status"] = "empty"
    return out


def _now(today: str | None, when: str | None) -> str:
    if when:
        return when
    return (today + " 00:00:00") if today else time.strftime("%Y-%m-%d %H:%M:%S")
