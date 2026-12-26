# -*- coding: utf-8 -*-
"""内部接口（`/api/internal/*`，系统账号鉴权）。

系统账号能看到的东西：这个实例现在是哪个现场、库和模型通不通、系统令牌配没配。
**不含任何密钥、口令** —— 它给运维和对接方排障用，不是登录接口。

2026-12-11（T9）：加 `POST /api/internal/alerts/dispatch` —— 预警命中批次转成
负责人待办并给每人发一句秘书私聊。外部定时任务拿 `X-Internal-Token` 调，
不开放页面登录通道。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.core import site
from app.core.system_auth import require_system_token

router = APIRouter(prefix="/internal", tags=["内部（系统账号）"])

CST = timezone(timedelta(hours=8))


@router.get("/status", summary="本实例的现场与依赖状态（系统账号）")
def internal_status(source: str = Depends(require_system_token)):
    st = site.status()
    from app.secretary import runtime_cfg

    model = {}
    db = {}
    if st.get("ok"):
        try:
            vals = runtime_cfg.all()
            model = {"channel": vals.get("model_channel") or "",
                     "base_url": vals.get("llm_base_url") or "",
                     "model": vals.get("llm_model") or "",
                     "api_key_configured": bool(vals.get("llm_api_key"))}
            db = {"host": vals.get("db_host") or "", "port": vals.get("db_port") or "",
                  "db": vals.get("db_name") or "", "user": vals.get("db_user") or "",
                  "password_configured": bool(vals.get("db_password"))}
        except Exception as exc:                      # noqa: BLE001
            model = {"error": "%s: %s" % (type(exc).__name__, str(exc)[:120])}
    return {"ok": st.get("ok"), "auth": source, "site": st.get("site"),
            "site_id": st.get("site_id"), "business_empty": st.get("business_empty"),
            "error": st.get("error") or "", "model": model, "business_db": db,
            "system_token_configured": st.get("system_token_configured")}


def _bad(status: int, code: str, message: str, field: str = '') -> JSONResponse:
    detail: dict = {"code": code, "message": message}
    if field:
        detail["field"] = field
    return JSONResponse(status_code=status, content={"detail": detail})


def _parse_due(v) -> datetime:
    """ISO 8601；带 Z 换成 +00:00，不带时区按 +08:00 理解（现场口径）。"""
    s = str(v or "").strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CST)
    return dt


@router.post("/alerts/dispatch",
             summary="预警派单：转成负责人待办并发秘书私聊（系统账号）")
async def alerts_dispatch(request: Request, source: str = Depends(require_system_token)):
    """请求体：`{"batch_id": "...", "items": [{"alert_id","title","owner_login",
    "due_at","content"}]}`。

    - 幂等：同一 `batch_id` + `alert_id` 重放不新增待办、不重发私聊；
    - 批次号不同视为新一批；
    - 返回 `{batch_id, created, skipped, notified, failed, tasks}`，供外部核对。
    """
    try:
        raw = await request.body()
        data = json.loads(raw) if raw else {}
    except Exception:                               # noqa: BLE001
        return _bad(400, "BAD_JSON", "请求体不是合法 JSON")
    if not isinstance(data, dict):
        return _bad(422, "BAD_BODY", "请求体必须是 JSON 对象")

    batch = str(data.get("batch_id") or "").strip()
    if not batch:
        return _bad(422, "MISSING_FIELD", "batch_id 不能为空", "batch_id")
    items = data.get("items")
    if not isinstance(items, list) or not items:
        return _bad(422, "MISSING_FIELD", "items 不能为空，且必须是数组", "items")

    parsed: list[dict] = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            return _bad(422, "BAD_ITEM", "items[%d] 必须是对象" % i, "items[%d]" % i)
        for f in ("alert_id", "title", "owner_login"):
            if not str(it.get(f) or "").strip():
                return _bad(422, "MISSING_FIELD",
                            "items[%d].%s 不能为空" % (i, f), "items[%d].%s" % (i, f))
        due_raw = it.get("due_at")
        due_dt = None
        if due_raw not in (None, ""):
            try:
                due_dt = _parse_due(due_raw)
            except Exception:                       # noqa: BLE001 - 就是校验格式
                return _bad(400, "BAD_DUE_AT",
                            "items[%d].due_at 不是合法时间（ISO 8601，例如 "
                            "2026-12-15T18:00:00+08:00）" % i, "items[%d].due_at" % i)
        parsed.append({
            "alert_id": str(it.get("alert_id")).strip(),
            "title": str(it.get("title")).strip(),
            "owner_login": str(it.get("owner_login")).strip(),
            "due_at": due_dt,
            "due_text": "" if due_raw in (None, "") else str(due_raw).strip(),
            "content": str(it.get("content") or "").strip(),
        })

    from app.services import dispatch_from_digest as D

    try:
        res = await run_in_threadpool(
            D.dispatch_alert_batch, {"login": "system", "name": "系统预警"}, batch, parsed)
    except Exception as exc:                        # noqa: BLE001 - 派单本身出错也给结构化回包
        return JSONResponse(status_code=500, content={
            "detail": {"code": "DISPATCH_FAILED",
                       "message": "%s: %s" % (type(exc).__name__, str(exc)[:200])}})

    out = {k: res[k] for k in ("created", "skipped", "notified", "failed", "tasks")}
    out["batch_id"] = batch
    if res.get("warnings"):
        out["warnings"] = res["warnings"]
    return JSONResponse(content=out)
