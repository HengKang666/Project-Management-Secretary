# -*- coding: utf-8 -*-
"""MCP-V2 真实验证（标准 MCP 客户端 + 只读库直查对照）。

- 默认连接 MCP_SUIZHOU_URL，缺省 http://127.0.0.1:8310/mcp。
- 不打印、不落盘 token/口令；凭据只从 ad_chat.suizhou_token 或环境变量读取/换取。
- 管理员：只用已存 admin 登录态；失效时不登录 admin，改用演示账号（并按提示用合成 loginInfo 覆盖全量口径）。
- 演示账号：已存登录态失效时，用 MCP_DEMO_PASSWORD 每账号只尝试登录一次；不重试。
- 写工具只验证拒绝/无操作路径与回读结构；不调用真实审批，也不做真实 3→6/6→7 修改。
  没有找到可安全还原的测试对象，因此没有执行任何成功写操作。
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
import server as suizhou_server  # noqa: E402

import httpx  # noqa: E402
from mcp.client.session import ClientSession  # noqa: E402
from mcp.client.streamable_http import (  # noqa: E402
    create_mcp_http_client,
    streamable_http_client,
)

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

URL = os.environ.get("MCP_SUIZHOU_URL", "http://127.0.0.1:8310/mcp").strip()
ROOT = suizhou_server.project_root()
BASE_URL = (os.environ.get("SUIZHOU_BASE_URL") or "http://127.0.0.1:11999").rstrip("/")

ADMIN_2026 = {
    "wo_count": 1225,
    "wo_budget_total": 38576592.35,
    "budget_amount_total": 27500000.00,
    "ai_wo_count": 1150,
}
NEW_ADMIN_2026 = {
    "pending_acceptance_count": 4,
    "accepted_count": 0,
    "rejected_count": 24,
    "budget_allocation_total": 27500000.00,
}
DEMO_LOGINS = ("GD20260418001", "xgscwb002")
STATION_ORDER = 9998371       # 两水供电所；流程历史可读
HISTORY_BLOCKED_ORDER = 9998893  # 两水供电所；流程历史受设备归属校验限制
COUNTY_FLOW_ORDER = 9998892   # 文峰供电所（高新区）
OUTSIDE_ORDER = 888091        # 新城供电所；不在 42 / 县 4 范围
NOOP_ORDER = 9997209          # 两水供电所；work_status=7，可安全验证同状态 no-op
SAFE_ORDERS = (STATION_ORDER, HISTORY_BLOCKED_ORDER, OUTSIDE_ORDER, NOOP_ORDER, COUNTY_FLOW_ORDER)


def check(cond, message: str):
    if not cond:
        raise AssertionError(message)
    print("  PASS %s" % message, flush=True)


def _eq(a, b) -> bool:
    try:
        return abs(float(a) - float(b)) < 0.01
    except (TypeError, ValueError):
        return a == b


def _redact(text: str) -> str:
    s = re.sub(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+", "Bearer ***", str(text or ""))
    return re.sub(r"\s+", " ", s).strip()


# ── 只读库直查对照 ───────────────────────────────────────────────────────

def _sql_scalar(conn_key: str, sql: str, params: tuple = ()):
    rows = suizhou_server._mysql_query(conn_key, sql, params)
    if not rows:
        return None
    v = rows[0].get("v")
    if hasattr(v, "to_integral_value"):
        return int(v) if v == v.to_integral_value() else float(v)
    return v


def _year_range(year: int = 2026) -> tuple[str, str]:
    return ("%04d-01-01" % year, "%04d-01-01" % (year + 1))


def direct_workorder_metrics(station_id: int | None = None, year: int = 2026) -> dict:
    a, b = _year_range(year)
    base = "FROM dlj_data.t_power_work_order WHERE deleted_flag='0' AND create_time >= %s AND create_time < %s"
    params: list = [a, b]
    if station_id is not None:
        base += " AND power_company_id=%s"
        params.append(str(station_id))
    out = {
        "wo_count": int(_sql_scalar("db_dlj", "SELECT COUNT(*) AS v " + base, tuple(params))),
        "wo_budget_total": float(_sql_scalar("db_dlj", "SELECT COALESCE(SUM(budget_total),0) AS v " + base, tuple(params))),
    }
    for code, status in (("pending_acceptance_count", "7"), ("accepted_count", "10"), ("rejected_count", "4")):
        out[code] = int(_sql_scalar("db_dlj",
            "SELECT COUNT(*) AS v " + base + " AND work_status=%s", tuple(params + [status])))
    return out


def direct_admin() -> dict:
    out = direct_workorder_metrics(None, 2026)
    a, b = _year_range(2026)
    out["budget_amount_total"] = float(_sql_scalar(
        "db_dlj", "SELECT COALESCE(SUM(budget_amount),0) AS v FROM dlj_data.t_power_company_budget_result "
                  "WHERE deleted_flag=0 AND year='2026'"))
    out["ai_wo_count"] = int(_sql_scalar(
        "db_ai", "SELECT COUNT(*) AS v FROM ai_data.t_power_ai_work_order WHERE year='2026'"))
    out["budget_allocation_total"] = float(_sql_scalar(
        "db_dlj", "SELECT COALESCE(SUM(total_budget),0) AS v FROM dlj_data.t_power_company_budget_allocation "
                  "WHERE deleted_flag=0 AND year='2026'"))
    return out


def direct_station(station_id: int) -> dict:
    out = direct_workorder_metrics(station_id, 2026)
    out["budget_amount_total"] = float(_sql_scalar(
        "db_dlj", "SELECT COALESCE(SUM(budget_amount),0) AS v FROM dlj_data.t_power_company_budget_result "
                  "WHERE deleted_flag=0 AND year='2026' AND power_station_id=%s", (station_id,)))
    out["ai_wo_count"] = int(_sql_scalar(
        "db_ai", "SELECT COUNT(*) AS v FROM ai_data.t_power_ai_work_order WHERE year='2026' "
                 "AND power_station_id=%s", (station_id,)))
    return out


def direct_county(county_id: int) -> dict:
    out = {}
    out["budget_amount_total"] = float(_sql_scalar(
        "db_dlj", "SELECT COALESCE(SUM(budget_amount),0) AS v FROM dlj_data.t_power_company_budget_result "
                  "WHERE deleted_flag=0 AND year='2026' AND county_company_id=%s", (county_id,)))
    out["ai_wo_count"] = int(_sql_scalar(
        "db_ai", "SELECT COUNT(*) AS v FROM ai_data.t_power_ai_work_order WHERE year='2026' "
                 "AND county_company_id=%s", (county_id,)))
    out["budget_allocation_total"] = float(_sql_scalar(
        "db_dlj", "SELECT COALESCE(SUM(total_budget),0) AS v FROM dlj_data.t_power_company_budget_allocation "
                  "WHERE deleted_flag=0 AND year='2026' AND county_company_id=%s", (county_id,)))
    return out


def direct_loss_year(station_name: str, year: int) -> float | None:
    rows = suizhou_server._mysql_query(
        "db_dlj", "SELECT loss_rate FROM dlj_data.t_power_push_station_year_summary "
                  "WHERE deleted_flag=0 AND station_name=%s AND stat_year=%s ORDER BY update_time DESC, id DESC LIMIT 1",
        (station_name, str(year)))
    if not rows or rows[0].get("loss_rate") is None:
        return None
    return float(rows[0]["loss_rate"])


def direct_loss_month(station_name: str, year: int, month: int) -> float | None:
    rows = suizhou_server._mysql_query(
        "db_dlj", "SELECT month_loss_rate FROM dlj_data.t_power_push_station_month_summary "
                  "WHERE deleted_flag=0 AND station_name=%s AND stat_month=%s AND summary_type='currentMonth' "
                  "ORDER BY update_time DESC, id DESC LIMIT 1",
        (station_name, "%04d%02d" % (year, month)))
    if not rows or rows[0].get("month_loss_rate") is None:
        return None
    return float(rows[0]["month_loss_rate"])


def direct_order_statuses() -> dict:
    rows = suizhou_server._mysql_query(
        "db_dlj", "SELECT id, work_status FROM dlj_data.t_power_work_order WHERE id IN (%s)"
                  % ",".join(["%s"] * len(SAFE_ORDERS)), tuple(SAFE_ORDERS))
    return {int(r["id"]): str(r["work_status"]) for r in rows if r.get("id") is not None}


# ── 登录态（只用已有的；管理员不重新登录）────────────────────────────────

def _sm4_password(password: str) -> str:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    padder = padding.PKCS7(128).padder()
    data = padder.update(password.encode("utf-8")) + padder.finalize()
    enc = Cipher(algorithms.SM4(b"1024lab__1024lab"), modes.ECB()).encryptor()
    cipher_hex = (enc.update(data) + enc.finalize()).hex()
    return base64.b64encode(cipher_hex.encode("ascii")).decode("ascii")


def login_once(login_name: str, password: str) -> tuple[str, str]:
    """返回 (Authorization 头, 错误信息)；只调用一次，不重试。"""
    try:
        with httpx.Client(timeout=20, trust_env=False) as client:
            resp = client.post(BASE_URL + "/api/login/withoutCaptcha",
                               json={"loginName": login_name, "password": _sm4_password(password),
                                     "loginDevice": 1})
    except httpx.HTTPError:
        return "", "登录服务不可达"
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001
        body = {}
    token = str((body.get("data") or {}).get("token") or "") if isinstance(body, dict) else ""
    if resp.status_code == 200 and token:
        return "Bearer " + token, ""
    return "", "HTTP %s code=%s msg=%s" % (
        resp.status_code, body.get("code") if isinstance(body, dict) else "?",
        _redact(str((body or {}).get("msg") or ""))[:80] if isinstance(body, dict) else "")


def _info_summary(info: dict) -> dict:
    return {"login": str(info.get("loginName") or ""),
            "administrator": bool(suizhou_server._is_admin_flag(info.get("administratorFlag"))),
            "mode": suizhou_server._scope_from_login(info).get("mode"),
            "companyId": info.get("powerCompanyId"),
            "countyId": info.get("powerSupplyCompanyId")}


def stored_tokens(logins: tuple[str, ...]) -> dict:
    """只取出已有登录态；返回 {login: Authorization}，不打印 token。"""
    try:
        import psycopg
        with psycopg.connect(suizhou_server._platform_pg_dsn(), connect_timeout=5) as conn:
            rows = conn.execute(
                "SELECT login, token, expires_at FROM ad_chat.suizhou_token WHERE login = ANY(%s)",
                (list(logins),)).fetchall()
    except Exception:  # noqa: BLE001
        return {}
    return {str(r[0]): "Bearer " + str(r[1]) for r in rows if r and str(r[1] or "").strip()}


def valid_auth(auth: str) -> dict | None:
    if not auth:
        return None
    try:
        return suizhou_server._login_info(auth)
    except Exception:  # noqa: BLE001
        return None


# ── MCP 客户端 ───────────────────────────────────────────────────────────

@asynccontextmanager
async def mcp_session(auth: str = ""):
    headers = {"Authorization": auth} if auth else None
    async with create_mcp_http_client(headers=headers) as http_client:
        async with streamable_http_client(URL, http_client=http_client) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


async def call(session, name: str, args: dict):
    res = await session.call_tool(name, args)
    text = "\n".join(getattr(c, "text", "") for c in (res.content or []))
    data = None
    if not res.is_error:
        try:
            data = json.loads(text)
        except Exception:  # noqa: BLE001
            data = text
    return res, data, text


async def expect_reject(session, name: str, args: dict, needles, label: str, forbid=None):
    res, data, text = await call(session, name, args)
    check(res.is_error, label + " 被拒绝")
    for needle in ([needles] if isinstance(needles, str) else needles):
        check(needle in text, label + " 错误含「%s」" % needle)
    for bad in (forbid or []):
        check(bad not in text, label + " 错误未泄露「%s」" % bad)
    return text


def _json_keys(obj) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(str(k))
            keys |= _json_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            keys |= _json_keys(v)
    return keys


def _contains_internal(text: str) -> list[str]:
    found = []
    for bad in ("/api/", "ResponseDTO", "t_power_", "http://", "https://", "Bearer ", "Authorization",
                "MySQL", "credential_ref", "jdbc:"):
        if bad.lower() in text.lower():
            found.append(bad)
    return found


def _check_items(items: list[dict], label: str) -> None:
    check(isinstance(items, list), label + " items 是数组")
    for it in items:
        check(isinstance(it, dict), label + " item 是对象")
        check(it.get("source") == "随州供电业务系统", label + " item 带 source")
        for bad in ("applicantNo", "applicantId", "attachmentFile", "attachmentVideo", "agoImg",
                    "duringImg", "laterImg", "longitude", "latitude", "deletedFlag", "currentTaskAssigneeId"):
            check(bad not in it, label + " 不返回敏感/内部字段 " + bad)


# ── 主流程 ───────────────────────────────────────────────────────────────

async def main() -> None:
    print("MCP_URL=%s" % URL, flush=True)
    before_statuses = direct_order_statuses()
    admin_direct = direct_admin()
    print("admin_direct=%s" % json.dumps(admin_direct, ensure_ascii=False), flush=True)
    for code, want in {**ADMIN_2026, **NEW_ADMIN_2026}.items():
        check(_eq(admin_direct[code], want), "直查 admin %s == %s" % (code, want))
    station_direct = direct_station(42)
    county_direct = direct_county(4)
    print("station42_direct=%s" % json.dumps(station_direct, ensure_ascii=False), flush=True)
    print("county4_direct=%s" % json.dumps(county_direct, ensure_ascii=False), flush=True)

    # 管理员只用已存 token；失效时不重新登录 admin，避免影响平台/其他会话。
    saved = stored_tokens(("admin",) + DEMO_LOGINS)
    admin_auth = ""
    admin_info = None
    if saved.get("admin"):
        admin_info = valid_auth(saved["admin"])
        if admin_info:
            admin_auth = saved["admin"]
            print("admin stored token: VALID", flush=True)
        else:
            print("admin stored token: INVALID (not logging in admin; use demo accounts)", flush=True)
    else:
        print("admin stored token: NONE (use demo accounts)", flush=True)

    auths: dict[str, str] = {}
    infos: dict[str, dict] = {}
    demo_password = os.environ.get("MCP_DEMO_PASSWORD") or ""
    for login in DEMO_LOGINS:
        info = valid_auth(saved.get(login, ""))
        auth = saved.get(login, "")
        if not info and demo_password:
            auth2, err = login_once(login, demo_password)   # 每个账号只尝一次
            if auth2:
                auth = auth2
                info = valid_auth(auth)
                print("demo login %s: OK (token hidden)" % login, flush=True)
            else:
                print("demo login %s: FAILED %s（不重试，使用合成 loginInfo 覆盖）" % (login, err), flush=True)
        elif info:
            print("demo stored token %s: VALID" % login, flush=True)
        else:
            print("demo %s: no valid saved token and MCP_DEMO_PASSWORD unset; skipped live" % login, flush=True)
        if info:
            auths[login] = auth
            infos[login] = info
            if login in ("GD20260418001", "xgscwb002"):
                print("  %s scope=%s" % (login, json.dumps(_info_summary(info), ensure_ascii=False)), flush=True)

    # ── 匿名会话：工具元数据、资源、所有工具拒绝 ─────────────────────────
    async with mcp_session("") as session:
        tools = await session.list_tools()
        tlist = list(tools.tools)
        names = [t.name for t in tlist]
        print("== list_tools: %s ==" % names, flush=True)
        expected = ["workorder_get", "workorder_search", "my_approvals", "workorder_flow", "station_lookup",
                    "budget_execution_dashboard", "query_metric", "station_line_loss",
                    "workorder_audit", "workorder_update_status"]
        check(set(names) == set(expected), "工具为 10 个且名称正确")
        by_name = {t.name: t for t in tlist}
        for name in ("workorder_get", "workorder_search", "my_approvals", "workorder_flow", "station_lookup",
                     "budget_execution_dashboard", "query_metric", "station_line_loss"):
            ann = by_name[name].annotations
            check(ann is not None and ann.read_only_hint is True and ann.destructive_hint is False,
                  "%s 注解只读" % name)
        for name in ("workorder_audit", "workorder_update_status"):
            ann = by_name[name].annotations
            check(ann is not None and ann.read_only_hint is False and ann.destructive_hint is True
                  and ann.idempotent_hint is False, "%s 注解为写/破坏/非幂等" % name)
        meta_text = json.dumps([t.model_dump(mode="json") for t in tlist], ensure_ascii=False)
        check(not _contains_internal(meta_text), "工具元数据不含接口路径/表名/凭据/连接：" + str(_contains_internal(meta_text)))
        check(by_name["workorder_search"].input_schema["properties"]["status"]["anyOf"][0]["items"]["enum"]
              == [0, 1, 2, 3, 4, 5, 6, 7, 9, 10], "workorder_search.status 为多选状态 enum")
        check(by_name["workorder_audit"].input_schema["properties"]["decision"]["enum"] == ["approve", "reject"],
              "workorder_audit.decision enum=approve/reject")
        check(by_name["workorder_update_status"].input_schema["properties"]["workStatus"]["enum"] == [6, 7],
              "workorder_update_status.workStatus enum=[6,7]")
        check(len(by_name["query_metric"].input_schema["properties"]["metric"]["enum"]) == 8,
              "query_metric.metric enum 为 8 个指标")
        for name in ("workorder_get", "workorder_search", "query_metric"):
            desc = by_name[name].description or ""
            check("token" not in desc.lower() and "接口" not in desc and "数据表" not in desc,
                  "%s 描述不出现 token/接口/数据表 字样" % name)

        resources = await session.list_resources()
        templates = await session.list_resource_templates()
        static_uris = {str(r.uri) for r in resources.resources}
        tpl_uris = {str(t.uri_template) for t in templates.resource_templates}
        check({"suizhou://package", "suizhou://dict/work-status", "suizhou://metrics"} <= static_uris,
              "静态资源包含 package/dict/metrics")
        check("suizhou://docs/{doc_id}" in tpl_uris, "文档资源模板存在")
        pkg_raw = (await session.read_resource("suizhou://package")).contents[0].text
        pkg = json.loads(pkg_raw)
        check(pkg["system"]["code"] == "suizhou", "suizhou://package 可读")
        check(not _contains_internal(pkg_raw), "suizhou://package 不含接口路径/表名/凭据/连接")
        check("connections" not in pkg and "apis" not in pkg, "suizhou://package 无连接/接口明细")
        pkg_keys = _json_keys(pkg)
        check(not ({"host", "port", "database", "credential_ref", "path"} & pkg_keys),
              "suizhou://package 无 host/port/database/credential_ref/path 字段")
        check(len(pkg["tools"]) == 10 and all(t.get("requires_user_login") is True for t in pkg["tools"]),
              "package 列出 10 个工具并要求用户登录")
        check(all("requires_user_token" not in t for t in pkg["tools"]), "package 不再使用 requires_user_token 字段")
        status = json.loads((await session.read_resource("suizhou://dict/work-status")).contents[0].text)
        check([x["code"] for x in status["statuses"]] == [0, 1, 2, 3, 4, 5, 6, 7, 9, 10],
              "work-status 资源含 0..10 状态")
        check(any(x["code"] == 7 and x["text"] == "施工完成待验收" for x in status["statuses"]),
              "work-status 资源说明 7=施工完成待验收")
        mres_raw = (await session.read_resource("suizhou://metrics")).contents[0].text
        mres = json.loads(mres_raw)
        check(len(mres["metrics"]) == 8, "metrics 资源含 8 个指标")
        check(not _contains_internal(mres_raw), "metrics 资源不含接口路径/表名/凭据/连接")
        for doc in pkg["docs"]:
            got = (await session.read_resource("suizhou://docs/%s" % doc["id"])).contents[0].text
            want = (ROOT / (suizhou_server._find("docs", "id", doc["id"]) or {}).get("path", "")).read_text(encoding="utf-8")
            check(got == want, "suizhou://docs/%s 与文件一致" % doc["id"])

        print("== 匿名调用 10 个工具 ==", flush=True)
        anon_cases = [
            ("workorder_get", {"id": OUTSIDE_ORDER}),
            ("workorder_search", {"company": "两水供电所"}),
            ("my_approvals", {"pageSize": 2}),
            ("workorder_flow", {"orderId": OUTSIDE_ORDER}),
            ("station_lookup", {"query": "两水"}),
            ("budget_execution_dashboard", {"year": 2026}),
            ("query_metric", {"metric": "wo_count", "period": "2026"}),
            ("station_line_loss", {"station": "两水供电所"}),
            ("workorder_audit", {"workOrderId": OUTSIDE_ORDER, "taskId": 1, "decision": "approve"}),
            ("workorder_update_status", {"id": OUTSIDE_ORDER, "workStatus": 6}),
        ]
        for name, args in anon_cases:
            await expect_reject(session, name, args, "需要随州登录", "匿名 " + name,
                                forbid=["powerCompanyName", "workName", "工单名称"])

    # ── 无效随州 token：拒绝且不返回数据 ────────────────────────────────
    async with mcp_session("Bearer invalid-token-for-mcp-v2-test") as session:
        print("== 无效 token ==", flush=True)
        await expect_reject(session, "workorder_get", {"id": OUTSIDE_ORDER}, "需要随州登录",
                            "无效 token workorder_get", forbid=["powerCompanyName", "workName"])
        await expect_reject(session, "workorder_audit",
                            {"workOrderId": OUTSIDE_ORDER, "taskId": 1, "decision": "approve"},
                            "需要随州登录", "无效 token workorder_audit")
        await expect_reject(session, "query_metric", {"metric": "wo_count", "period": "2026"},
                            "需要随州登录", "无效 token query_metric", forbid=["data_scope"])

    # ── 管理员 live（只有已存 token 有效时）────────────────────────────
    if admin_auth:
        async with mcp_session(admin_auth) as session:
            print("== admin live（全量，只读）==", flush=True)
            for code, want in {**ADMIN_2026, **NEW_ADMIN_2026}.items():
                res, data, text = await call(session, "query_metric", {"metric": code, "period": "2026"})
                check(not res.is_error, "admin query_metric %s 成功" % code)
                check(_eq(data.get("value"), want), "admin %s=%s" % (code, want))
                check(data.get("data_scope", {}).get("mode") == "all" and "user" not in data.get("data_scope", {}),
                      "admin %s data_scope=all（不含用户）" % code)
    else:
        print("== admin live: SKIPPED（已存 admin token 失效；按约束改用演示账号 + 合成 loginInfo）==", flush=True)

    # ── GD20260418001：两水供电所（42）────────────────────────────────
    if "GD20260418001" in auths:
        info = infos["GD20260418001"]
        check(info.get("administratorFlag") is False and int(info.get("powerCompanyId") or 0) == 42,
              "GD loginInfo：非管理员、powerCompanyId=42")
        async with mcp_session(auths["GD20260418001"]) as session:
            print("== GD20260418001（两水供电所 42）live ==", flush=True)
            # 工单摘要 + include
            res, data, text = await call(session, "workorder_get",
                                         {"id": STATION_ORDER, "include": ["history", "acceptance"]})
            check(not res.is_error, "GD workorder_get 含 include 成功")
            wo = (data or {}).get("workorder") or {}
            check(int(wo.get("id") or 0) == STATION_ORDER and wo.get("status") is not None
                  and wo.get("statusText"), "GD 工单摘要含 id/状态+中文")
            check(isinstance(data.get("history"), list) and len(data["history"]) >= 1,
                  "GD workorder_get history 已返回")
            check("acceptance" in data, "GD workorder_get acceptance 已返回（可为空）")
            check(data.get("data_scope", {}).get("mode") == "station"
                  and int(data.get("data_scope", {}).get("powerCompanyId") or 0) == 42,
                  "GD workorder_get data_scope=station/42")
            check("applicantNo" not in text and "attachmentFile" not in text and "agoImg" not in text,
                  "GD 摘要不返回申请人编号/附件/图片")
            res, data, text = await call(session, "workorder_get",
                                         {"id": HISTORY_BLOCKED_ORDER, "include": ["history"]})
            check(not res.is_error and "historyUnavailable" in (data or {}),
                  "GD 流程受限工单：摘要仍返回，history 标注不可用")
            await expect_reject(session, "workorder_get", {"id": OUTSIDE_ORDER},
                                ["不在当前用户的供电所数据范围内", "拒绝访问"], "GD 外所工单 888091",
                                forbid=["powerCompanyName", "workName", "模拟数据"])

            # 搜索
            res, data, text = await call(session, "workorder_search",
                                         {"company": "两水供电所", "pageSize": 3})
            check(not res.is_error, "GD workorder_search 按供电所名称成功")
            items = data.get("items") or []
            check(items and all(x.get("company") == "两水供电所" for x in items),
                  "GD 搜索只返回本供电所工单")
            check(data.get("total", 0) >= len(items) and isinstance(data.get("hasMore"), bool),
                  "GD 搜索含 total/hasMore")
            check(data.get("data_scope", {}).get("mode") == "station", "GD 搜索 data_scope=station")
            _check_items(items, "GD 搜索")
            res, data, text = await call(session, "workorder_search", {})
            check(not res.is_error and data.get("total") == station_direct["wo_count"],
                  "GD 搜索无筛选默认本年度（total=本所 2026 工单数）")
            check("note" in (data or {}) and "2026" in data["note"], "GD 无筛选搜索提示默认年份 2026")
            await expect_reject(session, "workorder_search", {"company": "新城供电所"},
                                ["没有找到你数据范围内的供电所或县公司", "station_lookup"],
                                "GD 搜索范围外单位")
            await expect_reject(session, "workorder_search", {"pageSize": 21},
                                ["pageSize", "1–20"], "GD 搜索 pageSize 超上限")
            res, data, text = await call(session, "workorder_search",
                                         {"company": "两水供电所", "area": "北郊办事处公变40244", "pageSize": 3})
            check(not res.is_error, "GD 搜索按台区名称成功")
            res, data, text = await call(session, "workorder_search",
                                         {"company": "两水供电所", "line": "10kV两56两厥一回线", "pageSize": 3})
            check(not res.is_error, "GD 搜索按线路名称成功")

            # 我的待审批
            res, data, text = await call(session, "my_approvals", {"pageSize": 2})
            check(not res.is_error, "GD my_approvals 成功")
            check(data.get("data_scope", {}).get("mode") == "station"
                  and "items" in data and "hasMore" in data and "note" in data,
                  "GD my_approvals 返回 items/hasMore/note/scope")
            check("不按日期筛选" in data.get("note", ""), "GD my_approvals 注明不按日期筛选/非全局")
            _check_items(data.get("items") or [], "GD 待审批")

            # 流程历史
            res, data, text = await call(session, "workorder_flow", {"orderId": STATION_ORDER})
            check(not res.is_error and isinstance(data.get("items"), list) and len(data["items"]) >= 1,
                  "GD workorder_flow 可取可读工单的流程")
            _check_items(data["items"], "GD 流程历史")
            await expect_reject(session, "workorder_flow", {"orderId": HISTORY_BLOCKED_ORDER},
                                "流程历史读取受限", "GD 流程受限工单",
                                forbid=["powerCompanyName", "workName"])
            await expect_reject(session, "workorder_flow", {"orderId": OUTSIDE_ORDER},
                                ["不在当前用户的供电所数据范围内", "拒绝访问"], "GD 外所流程")
            await expect_reject(session, "workorder_flow", {"orderId": 0}, "orderId 必须是正整数",
                                "GD 流程非法 orderId")

            # 供电所查询
            res, data, text = await call(session, "station_lookup", {"query": "两水"})
            check(not res.is_error and len(data.get("items") or []) == 1
                  and data["items"][0].get("id") == 42, "GD station_lookup 可解析两水供电所=42")
            res, data, text = await call(session, "station_lookup", {"query": "新城"})
            check(not res.is_error and data.get("items") == [] and data.get("message"),
                  "GD station_lookup 对范围外名称返回空并说明（不泄露）")

            # 线损率
            res, data, text = await call(session, "station_line_loss", {"station": "两水供电所", "year": 2026})
            check(not res.is_error and data.get("found") is True and _eq(data.get("value"), direct_loss_year("两水供电所", 2026)),
                  "GD 线损年度 2026 与直查一致=%s" % direct_loss_year("两水供电所", 2026))
            check(data.get("unit") == "%" and "中台推送" in (data.get("source") or ""),
                  "GD 线损返回单位为 % 且来源为中台推送汇总")
            res, data, text = await call(session, "station_line_loss",
                                         {"station": "两水供电所", "year": 2026, "month": 9})
            check(not res.is_error and data.get("found") is True and _eq(data.get("value"), direct_loss_month("两水供电所", 2026, 9)),
                  "GD 线损月度 2026-09 与直查一致=%s" % direct_loss_month("两水供电所", 2026, 9))
            dm = direct_loss_month("两水供电所", 2026, 10)
            res, data, text = await call(session, "station_line_loss",
                                         {"station": "两水供电所", "year": 2026, "month": 10})
            if dm is None:
                check(not res.is_error and data.get("found") is False and data.get("value") is None
                      and data.get("latestAvailableMonth") == "2026-09",
                      "GD 线损 2026-10 未发布时如实 found=false（最近 2026-09）")
            else:
                check(not res.is_error and _eq(data.get("value"), dm), "GD 线损 2026-10 与直查一致")
            await expect_reject(session, "station_line_loss", {"station": "新城供电所", "year": 2026},
                                ["没有找到你数据范围内的供电所", "station_lookup"], "GD 线损范围外供电所")
            await expect_reject(session, "station_line_loss", {"station": "两水供电所", "month": 13},
                                ["month", "1–12"], "GD 线损非法月份")

            # 指标
            for code in ("wo_count", "wo_budget_total", "budget_amount_total", "ai_wo_count",
                         "pending_acceptance_count", "accepted_count", "rejected_count"):
                res, data, text = await call(session, "query_metric", {"metric": code, "period": "2026"})
                check(not res.is_error, "GD query_metric %s 成功" % code)
                check(_eq(data.get("value"), station_direct[code]), "GD %s=%s（本所范围，与直查一致）" % (code, station_direct[code]))
                check(data.get("data_scope", {}).get("mode") == "station"
                      and int(data.get("data_scope", {}).get("powerCompanyId") or 0) == 42,
                      "GD %s data_scope=station/42" % code)
                check("table" not in data and "user" not in (data.get("data_scope") or {}),
                      "GD %s 不返回 table/user 内部信息" % code)
            await expect_reject(session, "query_metric", {"metric": "budget_allocation_total", "period": "2026"},
                                ["不能按你的供电所数据范围查询", "拒绝"], "GD 供电所范围查预算配置合计")
            await expect_reject(session, "query_metric", {"metric": "not_a_metric", "period": "2026"},
                                ["不支持的指标", "可用指标"], "GD 未知指标")
            await expect_reject(session, "query_metric", {"metric": "wo_count", "period": "2026-13"},
                                "period", "GD 非法 period")

            # 预算执行看板
            res, data, text = await call(session, "budget_execution_dashboard", {"year": 2026})
            check(not res.is_error, "GD 预算看板 2026 调用成功")
            summary = (data or {}).get("summary") or {}
            check(_eq(summary.get("budgetAmount"), station_direct["budget_amount_total"]),
                  "GD 看板 budgetAmount=本所预算金额 %s" % station_direct["budget_amount_total"])
            check(data.get("data_scope", {}).get("mode") == "station" and "children" in data,
                  "GD 看板返回 data_scope=station 与 children")
            await expect_reject(session, "budget_execution_dashboard", {"year": 2026, "powerStationId": 20},
                                ["无权限", "无权访问"], "GD 看板传外所")
            await expect_reject(session, "budget_execution_dashboard", {"year": 2026, "countyCompanyId": 1},
                                ["无权限", "无权访问"], "GD 看板传外县")

            # 写工具：只做拒绝/无操作路径，不执行真实写
            print("== 写工具：拒绝 / 同状态 no-op（不执行真实写）==", flush=True)
            await expect_reject(session, "workorder_audit",
                                {"workOrderId": OUTSIDE_ORDER, "taskId": 1, "decision": "approve"},
                                ["不在当前用户的供电所数据范围内", "拒绝访问"], "GD 审批外所工单")
            await expect_reject(session, "workorder_audit",
                                {"workOrderId": STATION_ORDER, "taskId": 999999999, "decision": "approve"},
                                ["没有找到审批任务", "my_approvals"], "GD 审批不存在的任务")
            await expect_reject(session, "workorder_audit",
                                {"workOrderId": STATION_ORDER, "taskId": 999999999, "decision": "reject"},
                                ["驳回必须填写审批意见", "未修改任何数据"], "GD 驳回缺意见")
            await expect_reject(session, "workorder_audit",
                                {"workOrderId": STATION_ORDER, "taskId": 1, "decision": "maybe"},
                                ["decision", "approve", "reject"], "GD 非法 decision")
            await expect_reject(session, "workorder_audit",
                                {"workOrderId": HISTORY_BLOCKED_ORDER, "taskId": 1, "decision": "approve"},
                                ["当前任务不在你的待办范围内", "无法确认任务归属", "my_approvals"],
                                "GD 流程受限工单的审批兜底校验")
            await expect_reject(session, "workorder_update_status", {"id": OUTSIDE_ORDER, "workStatus": 6},
                                ["不在当前用户的供电所数据范围内", "拒绝访问"], "GD 改状态外所工单")
            res, data, text = await call(session, "workorder_update_status", {"id": NOOP_ORDER, "workStatus": 7})
            check(not res.is_error and data.get("changed") is False and data.get("readbackOk") is True,
                  "GD 改状态同状态返回 no-op（未调用修改）")
            await expect_reject(session, "workorder_update_status", {"id": NOOP_ORDER, "workStatus": 6},
                                ["只允许施工进度", "未修改任何数据"], "GD 改状态 7→6 非法")
            await expect_reject(session, "workorder_update_status", {"id": NOOP_ORDER, "workStatus": 3},
                                ["只能是 6", "6（施工中）", "7（施工完成待验收）"], "GD 改状态非法目标 3")
    else:
        print("== GD20260418001 live：SKIPPED（未取得登录态）==", flush=True)

    # ── xgscwb002：高新区（4）──────────────────────────────────────────
    if "xgscwb002" in auths:
        info = infos["xgscwb002"]
        check(info.get("administratorFlag") is False and int(info.get("powerSupplyCompanyId") or 0) == 4,
              "xgscwb loginInfo：非管理员、powerSupplyCompanyId=4")
        async with mcp_session(auths["xgscwb002"]) as session:
            print("== xgscwb002（高新区 4）live ==", flush=True)
            res, data, text = await call(session, "my_approvals", {"pageSize": 2})
            check(not res.is_error, "xgscwb my_approvals 成功")
            check(data.get("data_scope", {}).get("mode") == "county"
                  and int(data.get("data_scope", {}).get("powerSupplyCompanyId") or 0) == 4,
                  "xgscwb my_approvals data_scope=county/4")
            check(data.get("total", 0) >= 1 and len(data.get("items") or []) >= 1,
                  "xgscwb my_approvals 可见本县待审批")
            check("不按日期筛选" in data.get("note", ""), "xgscwb my_approvals 注明非全局/不按日期")
            _check_items(data.get("items") or [], "xgscwb 待审批")

            res, data, text = await call(session, "workorder_flow", {"orderId": COUNTY_FLOW_ORDER})
            check(not res.is_error and isinstance(data.get("items"), list) and len(data["items"]) >= 1,
                  "xgscwb workorder_flow 可取本县工单流程")
            _check_items(data["items"], "xgscwb 流程历史")

            res, data, text = await call(session, "workorder_search", {"company": "高新区供电中心", "pageSize": 2})
            check(not res.is_error and data.get("data_scope", {}).get("mode") == "county",
                  "xgscwb 搜索按县公司名称成功")
            _check_items(data.get("items") or [], "xgscwb 搜索")

            res, data, text = await call(session, "station_lookup", {"query": "高新"})
            check(not res.is_error and any(x.get("type") == "county" and x.get("id") == 4 for x in (data.get("items") or [])),
                  "xgscwb station_lookup 含本县公司")
            res, data, text = await call(session, "station_lookup", {"kind": "station"})
            check(not res.is_error and len(data.get("items") or []) == 3,
                  "xgscwb station_lookup 只列本县下辖 3 个供电所")

            res, data, text = await call(session, "station_line_loss", {"station": "文峰供电所", "year": 2026})
            check(not res.is_error and data.get("found") is True and _eq(data.get("value"), direct_loss_year("文峰供电所", 2026)),
                  "xgscwb 线损 文峰 2026 与直查一致=%s" % direct_loss_year("文峰供电所", 2026))
            check(data.get("data_scope", {}).get("mode") == "county", "xgscwb 线损 data_scope=county")

            for code, want in county_direct.items():
                res, data, text = await call(session, "query_metric", {"metric": code, "period": "2026"})
                check(not res.is_error, "xgscwb query_metric %s 成功" % code)
                check(_eq(data.get("value"), want), "xgscwb %s=%s（本县范围，与直查一致）" % (code, want))
                check(data.get("data_scope", {}).get("mode") == "county"
                      and int(data.get("data_scope", {}).get("powerSupplyCompanyId") or 0) == 4,
                      "xgscwb %s data_scope=county/4" % code)
            await expect_reject(session, "query_metric", {"metric": "wo_count", "period": "2026"},
                                ["不能按你的县公司数据范围查询", "拒绝"], "xgscwb 县公司范围查工单数")

            res, data, text = await call(session, "budget_execution_dashboard", {"year": 2026})
            check(not res.is_error, "xgscwb 预算看板 2026 成功")
            summary = (data or {}).get("summary") or {}
            check(_eq(summary.get("budgetAmount"), county_direct["budget_amount_total"]),
                  "xgscwb 看板 budgetAmount=本县预算金额 %s" % county_direct["budget_amount_total"])
            await expect_reject(session, "budget_execution_dashboard", {"year": 2026, "countyCompanyId": 1},
                                ["无权限", "无权访问"], "xgscwb 看板传外县")
            await expect_reject(session, "budget_execution_dashboard", {"year": 2026, "powerStationId": 20},
                                ["无权限", "无权访问"], "xgscwb 看板传外所")
    else:
        print("== xgscwb002 live：SKIPPED（未取得登录态）==", flush=True)

    # ── 合成 loginInfo：管理员全量指标口径 + 无 token/出错拒绝 ─────────
    print("== 合成 loginInfo（无 live 登录依赖）==", flush=True)
    orig = suizhou_server._login_info
    admin_info = {"loginName": "admin", "actualName": "管理员", "roleCode": "admin", "employeeId": 1,
                  "administratorFlag": True, "powerCompanyId": None, "powerSupplyCompanyId": None}
    no_org = {"loginName": "nobody", "actualName": "无组织", "roleCode": "", "employeeId": 1003,
              "administratorFlag": False, "powerCompanyId": None, "powerSupplyCompanyId": None}
    try:
        try:
            suizhou_server.require_login("")
            check(False, "无 token 应被 require_login 拒绝")
        except suizhou_server.LoginRequired as exc:
            check("需要随州登录" in str(exc), "无 token → 需要随州登录")
        suizhou_server._login_info = lambda _a: (_ for _ in ()).throw(suizhou_server.ApiError("随州业务系统响应超时"))
        try:
            suizhou_server.require_login("Bearer synthetic")
            check(False, "loginInfo 出错应被拒绝")
        except suizhou_server.LoginRequired as exc:
            check("需要随州登录" in str(exc), "loginInfo 出错 → 需要随州登录")

        suizhou_server._login_info = lambda _a: admin_info
        for code, want in {**ADMIN_2026, **NEW_ADMIN_2026}.items():
            r = suizhou_server.run_metric_query(code, "2026", auth_header="Bearer synthetic")
            check(_eq(r["value"], want), "合成 admin %s=%s" % (code, want))
            check(r["data_scope"]["mode"] == "all" and "user" not in r["data_scope"],
                  "合成 admin %s data_scope=all（不含用户）" % code)
            check("table" not in r, "合成 admin %s 不返回 table" % code)

        suizhou_server._login_info = lambda _a: no_org
        for code in ("wo_count", "budget_amount_total", "budget_allocation_total"):
            try:
                suizhou_server.run_metric_query(code, "2026", auth_header="Bearer synthetic")
                check(False, "合成无组织 %s 应被拒绝" % code)
            except suizhou_server.QueryError as exc:
                check("没有可用的供电所/县公司组织信息" in str(exc), "合成无组织 %s → 拒绝（不回落全量）" % code)
    finally:
        suizhou_server._login_info = orig

    # ── 写操作没有实际发生（测试对象状态未被改动）────────────────────
    after_statuses = direct_order_statuses()
    print("== 测试对象状态 before/after ==", flush=True)
    check(before_statuses == after_statuses, "测试对象 work_status 未变（本次未执行任何成功写）")
    print("  before=%s" % json.dumps(before_statuses, ensure_ascii=False), flush=True)

    time.sleep(0.2)
    warn = []
    if not admin_auth:
        warn.append("admin live SKIPPED（已存 admin token 失效）")
    if "GD20260418001" not in auths or "xgscwb002" not in auths:
        warn.append("演示账号未全部 live 登录")
    warn.append("未执行真实审批/有效施工进度写（无安全可还原对象）")
    print("VERIFY_OVERALL=PASS" + ("（WARNING：%s）" % "；".join(warn) if warn else ""), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
