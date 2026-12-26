# -*- coding: utf-8 -*-
"""速读结果 → 拟办清单 → 建任务（写 `ad_chat.chat_task`，替代已删除的 dispatch_service）。

为什么走 todo 而不是另写一套派单（2026-12-10）：
    `services/dispatch_service.py` 2026-11-06 已整体删除，旧派单链（10 张表、50 个路由）
    不存在了；现在任务写入口统一是 `app.chat.task_store.create_task`（主表 + 事件 + 通知）。
    再补一个「派单服务」等于
    复活旧链路，两边状态机迟早打架。所以这里只做**形状转换**，不动任务状态机。

形状：速读（digest）抽出的 item 是
    {"matter": "要做的事", "unit": "责任单位", "deadline": "时限",
     "materials": ["需上报的材料"], "quote": "支撑原文"}
任务表要的是 title / requirement / owner_login。转换规则：
    - title      = matter（去空白，≤200 字）
    - requirement= 时限 + 材料 + 原文依据，逐行拼；模型抽不到就不写
    - owner_login= 责任单位唯一匹配到一个人时才自动填；0 人或多人 → 不猜，
                   记一条 warning 让人指定（派错人的代价比不派大）
"""

from __future__ import annotations

from typing import Callable


def _clean(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return "、".join(str(x).strip() for x in v if str(x).strip())
    return str(v).strip()


def _requirement(item: dict) -> str:
    lines: list[str] = []
    deadline = _clean(item.get("deadline"))
    if deadline:
        lines.append("时限：%s" % deadline)
    materials = _clean(item.get("materials"))
    if materials:
        lines.append("需上报材料：%s" % materials)
    quote = _clean(item.get("quote"))
    if quote:
        lines.append("原文依据：%s" % quote)
    return "\n".join(lines)


def plan_tasks(items: list[dict] | None) -> dict:
    """把速读条目整理成待建任务清单（零写入）。"""
    tasks: list[dict] = []
    warnings: list[str] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        title = _clean(it.get("matter"))[:200]
        if not title:
            continue
        tasks.append({
            "title": title,
            "requirement": _requirement(it),
            "unit": _clean(it.get("unit")),
            "deadline": _clean(it.get("deadline")),
            "owner_login": "",
            "owner_candidates": [],
        })
    if not tasks:
        warnings.append("这篇速读里没有可执行事项（只有口号或空内容）")
    return {"tasks": tasks, "warnings": warnings}


def resolve_owners(tasks: list[dict],
                   people: Callable[[str], list[dict]]) -> list[str]:
    """按责任单位找人。唯一命中才填 owner_login；返回新增的警告。

    多人命中不取第一个：一个单位下可能有所长和专责，取错人是真事故。
    """
    warnings: list[str] = []
    for t in tasks:
        unit = t.get("unit") or ""
        if not unit:
            warnings.append("《%s》没有责任单位，需要手工指定负责人" % t["title"])
            continue
        try:
            rows = people(unit) or []
        except Exception as exc:                    # noqa: BLE001 - 业务库不可用不阻断预览
            warnings.append("《%s》查候选人失败：%s" % (t["title"], type(exc).__name__))
            continue
        logins = [str(r.get("login_name") or "") for r in rows if r.get("login_name")]
        t["owner_candidates"] = logins[:10]
        if len(logins) == 1:
            t["owner_login"] = logins[0]
        elif not logins:
            warnings.append("《%s》的责任单位「%s」在组织里找不到在职员工"
                            % (t["title"], unit))
        else:
            warnings.append("《%s》的责任单位「%s」匹配到 %d 人，请手工指定"
                            % (t["title"], unit, len(logins)))
    return warnings


def to_payload(task: dict, *, session_id: str | None = None) -> dict:
    """拟办条目 → 接口回显草稿（与旧 dispatch 通道字段对齐，前端不用改字段名）。"""
    return {
        "title": task.get("title") or "",
        "owner": task.get("owner_login") or "待指派",
        "due": task.get("deadline") or "待定",
        "requirement": task.get("requirement") or "",
        "priority": "",
        "evidence": task.get("requirement") or "",
        "need_review": not task.get("owner_login"),
        "source": "digest",
        "session_id": session_id,
    }


def plan_alerts(items: list[dict] | None) -> dict:
    """预警条目 → 待建任务清单（比 plan_tasks 多认 title / owner_login）。

    预警引擎给的条目可能已经解析好负责人；没给的仍按责任单位匹配，0 人或多人不猜。
    """
    tasks: list[dict] = []
    warnings: list[str] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        title = _clean(it.get("title") or it.get("matter"))[:200]
        if not title:
            continue
        tasks.append({
            "title": title,
            "requirement": _requirement(it),
            "unit": _clean(it.get("unit")),
            "deadline": _clean(it.get("deadline")),
            "owner_login": _clean(it.get("owner_login")),
            "owner_candidates": [],
        })
    if not tasks:
        warnings.append("这批预警里没有可执行事项")
    return {"tasks": tasks, "warnings": warnings}


def _people(unit: str) -> list[dict]:
    from app.services import identity as scope

    return scope.candidates(unit_name=unit) or []


def dispatch_alerts(me: dict, alerts: list[dict] | None, *, batch: str,
                    create: Callable[..., dict] | None = None,
                    people: Callable[[str], list[dict]] | None = None,
                    deliver: Callable[[int, str], None] | None = None) -> dict:
    """预警命中批次 → 负责人待办（幂等键 `alert:<batch>:<idx>`）+ 每人秘书私聊一句。

    与速读派单的区别：
    - `source='alert'`（写进 dispatch 事件 payload，便于溯源）；
    - 幂等键固定 `alert:<batch>:<idx>`，`alert_feed` 靠 `alert:` 前缀认出预警来源；
    - 建完任务后由 `app.chat.alert_notify` 给负责人私聊发一句（群消息一条不发）。
    私聊失败只记在 `notifications` 里（并写日志），任务照常落库。
    """
    from app.chat import alert_notify

    batch = (batch or "").strip()
    if not batch:
        raise ValueError("batch 不能为空（预警批次号是幂等键的一部分）")
    plan = plan_alerts(alerts)
    tasks = plan["tasks"]
    warnings = list(plan["warnings"])
    need_owner = [t for t in tasks if not t["owner_login"]]
    if need_owner:
        warnings += resolve_owners(need_owner, people or _people)
    res = create_tasks(me, tasks, create=create,
                       dedupe_prefix="alert:%s" % batch, source="alert")
    res["batch"] = batch
    res["warnings"] = warnings + res["warnings"]
    res["notifications"] = alert_notify.notify_tasks(res["created"], deliver=deliver)
    return res


def dispatch_alert_batch(me: dict, batch_id: str, items: list[dict], *,
                         create: Callable[..., dict] | None = None,
                         deliver: Callable[[int, str], None] | None = None) -> dict:
    """HTTP 预警派单入口的落库核心（幂等键 `alert:<batch_id>:<alert_id>`）。

    items 由接口层校验并解析好：{alert_id, title, owner_login, due_at(datetime|None),
    due_text, content}。同一 batch + alert_id 重放不新增、不重发；
    换 batch_id 视为新一批。返回给外部核对的五项计数 + 任务 id。
    """
    from app.chat import alert_notify

    batch = (batch_id or "").strip()
    if not batch:
        raise ValueError("batch_id 不能为空")
    tasks: list[dict] = []
    for it in items or []:
        alert_id = str(it.get("alert_id") or "").strip()
        req_lines = []
        if (it.get("due_text") or "").strip():
            req_lines.append("时限：%s" % it["due_text"].strip())
        if (it.get("content") or "").strip():
            req_lines.append("原文依据：%s" % it["content"].strip())
        tasks.append({
            "title": str(it.get("title") or "").strip()[:200],
            "requirement": "\n".join(req_lines),
            "owner_login": str(it.get("owner_login") or "").strip(),
            "due_at": it.get("due_at"),
            "dedupe_key": "alert:%s:%s" % (batch, alert_id),
        })
    keys = [t["dedupe_key"] for t in tasks]
    existing = _existing_keys(keys)
    res = create_tasks(me, tasks, create=create, source="alert")
    rows = res["created"]
    new_rows = [r for r in rows if r.get("dedupe_key") not in existing]
    skipped = sum(1 for r in rows if r.get("dedupe_key") in existing)
    notifications = alert_notify.notify_tasks(rows, deliver=deliver)
    out = {"batch_id": batch, "created": len(new_rows), "skipped": skipped,
           "notified": int(notifications["sent"]),
           "failed": int(notifications["failed"]) + len(res["failed"]),
           "tasks": [int(r["id"]) for r in rows],
           "notifications": notifications, "warnings": res["warnings"]}
    if res["failed"]:
        out["warnings"] = out["warnings"] + [
            "有 %d 条没建成：%s" % (len(res["failed"]),
                                   "; ".join(str(f.get("error") or "")[:80]
                                             for f in res["failed"][:3]))]
    return out


def _existing_keys(keys: list[str]) -> set[str]:
    if not keys:
        return set()
    from sqlalchemy import text

    from app.core.database import SessionLocalChat

    with SessionLocalChat() as db:
        rows = db.execute(text(
            "SELECT dedupe_key FROM ad_chat.chat_task "
            "WHERE dedupe_key = ANY(CAST(:k AS text[]))"),
            {"k": list(keys)}).scalars().all()
    return {str(r) for r in rows}


def create_tasks(me: dict, tasks: list[dict], *,
                 create: Callable[..., dict] | None = None,
                 dedupe_prefix: str | None = None,
                 source: str = "digest") -> dict:
    """按清单真建任务。没有 owner_login 的直接进 failed，不猜人。

    W69：默认写入 `ad_chat.chat_task`（新四表）；`dedupe_prefix` 给出时按
    `<prefix>:<序号>` 生成幂等键，同一批重跑不新增。
    """
    if create is None:
        from app.chat.task_store import create_task as create   # W69：新表

    created: list[dict] = []
    failed: list[dict] = []
    warnings: list[str] = []
    for idx, t in enumerate(tasks):
        owner = (t.get("owner_login") or "").strip()
        if not owner:
            failed.append({"title": t.get("title"), "error": "没有指定负责人"})
            continue
        owner_name = ""
        try:
            from app.services import identity as scope

            owner_name = scope.who(owner).get("name") or ""
        except Exception:                           # noqa: BLE001 - 姓名只是展示
            owner_name = ""
        kwargs = dict(title=t["title"], requirement=t.get("requirement") or "",
                      owner_login=owner, level="mid", owner_name=owner_name,
                      source=source, source_text=t.get("requirement") or "")
        if t.get("due_at") is not None:
            kwargs["due_at"] = t["due_at"]
        if t.get("dedupe_key"):
            kwargs["dedupe_key"] = str(t["dedupe_key"])
        elif dedupe_prefix:
            kwargs["dedupe_key"] = "%s:%d" % (dedupe_prefix, idx)
        try:
            row = create(me, **kwargs)
            if kwargs.get("dedupe_key"):
                row = dict(row, dedupe_key=kwargs["dedupe_key"])
            created.append(row)
        except Exception as exc:                    # noqa: BLE001 - 单条失败不拖累其余
            code = getattr(exc, "code", "")
            msg = getattr(exc, "message", "") or str(exc)
            failed.append({"title": t.get("title"), "owner_login": owner,
                           "error": ("%s：%s" % (code, msg)) if code else msg[:200]})
    if failed:
        warnings.append("有 %d 条没建成，看 failed 里的原因" % len(failed))
    return {"created": created, "failed": failed, "warnings": warnings}
