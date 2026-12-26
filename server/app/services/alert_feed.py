# -*- coding: utf-8 -*-
"""预警读取适配层：把 `ad_chat.chat_task` 里的预警任务映射成旧 `/api/alerts/daily` 形状。

2026-12-11 W69：预警的落脚点从旧收件箱换成 `chat_task`（`dedupe_key like 'alert:%'`，
派单时写入）。对外接口形状不变（外部定时任务按 `alerts[].type/level/title/count` 取值），
这里只做字段翻译。
"""

from __future__ import annotations

_OK_STATUS = ("open", "processing")


def rows_to_alerts(rows: list[dict], unread: int | None = None) -> dict:
    """收件箱行 → 旧接口的 alerts 列表。rows 允许是 ORM 行或 dict。"""
    def g(r, key, default=None):
        if isinstance(r, dict):
            return r.get(key, default)
        return getattr(r, key, default)

    items: list[dict] = []
    for r in rows or []:
        payload = g(r, "payload") or {}
        if not isinstance(payload, dict):
            payload = {}
        items.append({
            "id": g(r, "id"),
            "type": g(r, "source_key") or g(r, "kind") or "",
            "level": payload.get("level") or "",
            "title": g(r, "title") or g(r, "object_name") or "",
            "message": g(r, "message") or "",
            "count": int(payload.get("count") or payload.get("alert_count") or 1),
            "sent_at": str(g(r, "last_seen") or g(r, "created_at") or ""),
        })
    total = unread if unread is not None else len(items)
    return {"alerts": items, "unread": total, "total": total}


def _query(login: str, limit: int) -> tuple[list[dict], int]:
    """W69：预警来源的任务改读 `ad_chat.chat_task`（只认 dedupe_key 以 alert: 开头的）。"""
    from sqlalchemy import text

    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        rows = db.execute(text(
            "select id, 'task' as kind, 'task' as source_key, title as object_name, "
            "       title, '' as message, "
            "       jsonb_build_object('level', priority, 'count', 1) as payload, "
            "       created_at as last_seen, created_at "
            "from ad_chat.chat_task "
            "where owner_login = :l and status in ('pending','doing') "
            "  and deleted_flag = 0 and dedupe_key like 'alert:%' "
            "order by created_at desc limit :n"), {"l": login, "n": int(limit)}).mappings().all()
        total = db.execute(text(
            "select count(*) from ad_chat.chat_task "
            "where owner_login = :l and status in ('pending','doing') "
            "  and deleted_flag = 0 and dedupe_key like 'alert:%'"),
            {"l": login}).scalar_one()
    return [dict(r) for r in rows], int(total or 0)


def daily_alerts(login: str, limit: int = 10, query=None) -> dict:
    """某人的待处理预警。query 可注入，测试时不用连库。

    :return: {"alerts": [...], "unread": n, "total": n}；库不可用会抛异常，由调用方兜。
    """
    rows, total = (query or _query)(login, limit)
    return rows_to_alerts(rows, unread=total)
