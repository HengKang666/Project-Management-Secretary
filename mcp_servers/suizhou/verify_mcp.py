# -*- coding: utf-8 -*-
"""MCP-04 真实验证：4 个工具都要求随州登录态；管理员全量；非管理员按供电所/县公司范围限制。

- 不打印、不落盘随州 token / 账号口令。
- 写工具只做范围校验的拒绝/放行判断，不调用 updateStatus（不真写）；服务日志无 updateStatus 调用。
- 演示账号（GD20260418001 / xgscwb002）口令从环境变量 MCP_DEMO_PASSWORD 读取；
  每个账号只尝试一次，失败即停（不重试），并用合成 loginInfo 覆盖范围逻辑。
- query_metric 的数值同时用同一只读凭证 + 同口径 SQL 直查对照。
- 若设置 MCP_SUIZHOU_SERVER_LOG_DIR，结束后扫描该目录 MCP-04-server.*.log：
  不含各账号 token、不含演示口令、不含 updateStatus 调用。
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
import server as suizhou_server  # noqa: E402  （复用数据包/直连/范围逻辑，不会启动服务）

import httpx  # noqa: E402
from mcp.client.session import ClientSession  # noqa: E402
from mcp.client.streamable_http import (  # noqa: E402
    create_mcp_http_client,
    streamable_http_client,
)

URL = os.environ.get("MCP_SUIZHOU_URL", "http://127.0.0.1:8310/mcp")
ROOT = suizhou_server.project_root()
ENV01_RECEIPT = Path(
    r"C:\Users\Fred\.dsh\bot\workspace\reports\2026-12-23-round2\tickets\ENV-01.md")
BASE_URL = (os.environ.get("SUIZHOU_BASE_URL") or "http://127.0.0.1:11999").rstrip("/")

ADMIN_2026 = {
    "wo_count": 1225,
    "wo_budget_total": 38576592.35,
    "budget_amount_total": 27500000.00,
    "ai_wo_count": 1150,
}
DEMO_ACCOUNTS = ("GD20260418001", "xgscwb002")

# 测试对象（2026-12-25 只读核对：都在随州业务库）
STATION_ORDER = 9998893      # power_company_id=42 两水供电所（GD20260418001 本所）
COUNTY_ORDER = 9999116       # power_company_id=45 文峰供电所（parent_id=4 高新区，xgscwb002 本县）
OUTSIDE_ORDER = 888091       # power_company_id=20 新城供电所（不在 42 / 县 4 范围）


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
    return re.sub(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+", "Bearer ***", str(text or ""))


# ── 登录（每次运行每个账号只尝试一次；失败不重试）────────────────────────

def _admin_password() -> str:
    pw = os.environ.get("SUIZHOU_ADMIN_PASSWORD") or ""
    if pw:
        return pw
    if ENV01_RECEIPT.is_file():
        for line in ENV01_RECEIPT.read_text(encoding="utf-8").splitlines():
            if "auth/login" in line and "admin/" in line:
                m = re.search(r"admin/([^\s`]+)", line)
                if m:
                    return m.group(1)
    raise RuntimeError("未提供本地测试管理员口令（SUIZHOU_ADMIN_PASSWORD 或本地 ENV-01 回执）")


def _sm4_password(password: str) -> str:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    padder = padding.PKCS7(128).padder()
    data = padder.update(password.encode("utf-8")) + padder.finalize()
    enc = Cipher(algorithms.SM4(b"1024lab__1024lab"), modes.ECB()).encryptor()
    cipher_hex = (enc.update(data) + enc.finalize()).hex()
    return base64.b64encode(cipher_hex.encode("ascii")).decode("ascii")


def login_once(login_name: str, password: str) -> tuple[str, str]:
    """返回 (Authorization 头, 错误信息)。只调用一次，不做任何重试。"""
    try:
        with httpx.Client(timeout=20, trust_env=False) as client:
            resp = client.post(BASE_URL + "/api/login/withoutCaptcha",
                               json={"loginName": login_name, "password": _sm4_password(password),
                                     "loginDevice": 1})
    except httpx.HTTPError:
        return "", "登录接口不可达"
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


def _login_info_summary(auth: str) -> dict:
    info = suizhou_server._login_info(auth)
    keys = ("loginName", "actualName", "administratorFlag", "powerCompanyId",
            "powerSupplyCompanyId", "roleCode", "departmentId", "departmentName")
    return {k: info.get(k) for k in keys if k in info}


# ── 只读直查对照 ─────────────────────────────────────────────────────────

def _sql_scalar(conn_key: str, sql: str):
    rows = suizhou_server._mysql_query(conn_key, sql)
    if not rows:
        return None
    v = rows[0].get("v")
    if hasattr(v, "to_integral_value"):
        return int(v) if v == v.to_integral_value() else float(v)
    return v


def direct_admin() -> dict:
    return {
        "wo_count": int(_sql_scalar(
            "db_dlj", "SELECT COUNT(*) AS v FROM dlj_data.t_power_work_order "
            "WHERE deleted_flag='0' AND create_time >= '2026-01-01' AND create_time < '2027-01-01'")),
        "wo_budget_total": float(_sql_scalar(
            "db_dlj", "SELECT COALESCE(SUM(budget_total),0) AS v FROM dlj_data.t_power_work_order "
            "WHERE deleted_flag='0' AND create_time >= '2026-01-01' AND create_time < '2027-01-01'")),
        "budget_amount_total": float(_sql_scalar(
            "db_dlj", "SELECT COALESCE(SUM(budget_amount),0) AS v FROM "
            "dlj_data.t_power_company_budget_result WHERE deleted_flag=0 AND year='2026'")),
        "ai_wo_count": int(_sql_scalar(
            "db_ai", "SELECT COUNT(*) AS v FROM ai_data.t_power_ai_work_order WHERE year='2026'")),
    }


def direct_station(station_id: int) -> dict:
    return {
        "wo_count": int(_sql_scalar(
            "db_dlj", "SELECT COUNT(*) AS v FROM dlj_data.t_power_work_order "
            "WHERE deleted_flag='0' AND create_time >= '2026-01-01' AND create_time < '2027-01-01' "
            "AND power_company_id=%d" % station_id)),
        "wo_budget_total": float(_sql_scalar(
            "db_dlj", "SELECT COALESCE(SUM(budget_total),0) AS v FROM dlj_data.t_power_work_order "
            "WHERE deleted_flag='0' AND create_time >= '2026-01-01' AND create_time < '2027-01-01' "
            "AND power_company_id=%d" % station_id)),
        "budget_amount_total": float(_sql_scalar(
            "db_dlj", "SELECT COALESCE(SUM(budget_amount),0) AS v FROM "
            "dlj_data.t_power_company_budget_result WHERE deleted_flag=0 AND year='2026' "
            "AND power_station_id=%d" % station_id)),
        "ai_wo_count": int(_sql_scalar(
            "db_ai", "SELECT COUNT(*) AS v FROM ai_data.t_power_ai_work_order WHERE year='2026' "
            "AND power_station_id=%d" % station_id)),
    }


def direct_county(county_id: int) -> dict:
    return {
        "budget_amount_total": float(_sql_scalar(
            "db_dlj", "SELECT COALESCE(SUM(budget_amount),0) AS v FROM "
            "dlj_data.t_power_company_budget_result WHERE deleted_flag=0 AND year='2026' "
            "AND county_company_id=%d" % county_id)),
        "ai_wo_count": int(_sql_scalar(
            "db_ai", "SELECT COUNT(*) AS v FROM ai_data.t_power_ai_work_order WHERE year='2026' "
            "AND county_company_id=%d" % county_id)),
    }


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
    check(getattr(res, "structured_content", None) is None, label + " 未返回结构化数据")
    for bad in (forbid or []):
        check(bad not in text, label + " 错误未泄露「%s」" % bad)
    return text


async def get_order(session, order_id: int) -> dict:
    res, data, text = await call(session, "workorder_get", {"id": order_id})
    if res.is_error:
        raise AssertionError("workorder_get(%s) failed: %s" % (order_id, _redact(text)[:200]))
    return (data or {}).get("data") or {}


async def metric(session, code: str, period: str = "2026") -> tuple[dict, dict]:
    res, data, text = await call(session, "query_metric", {"metric": code, "period": period})
    if res.is_error:
        raise AssertionError("query_metric(%s) failed: %s" % (code, _redact(text)[:200]))
    return res, data


async def dashboard(session, params: dict) -> tuple[bool, dict, str]:
    res, data, text = await call(session, "budget_execution_dashboard", params)
    return res.is_error, (data or {}).get("data") if isinstance(data, dict) else None, text


# ── 合成 loginInfo 范围逻辑（不依赖演示账号登录 / 不访问随州登录接口）──────

def synthetic_scope_checks(station_direct: dict, county_direct: dict) -> None:
    print("== synthetic loginInfo 范围逻辑（无 live 登录依赖）==", flush=True)
    infos = {
        "station42": {"loginName": "GD20260418001", "actualName": "两水供电所张三",
                      "administratorFlag": False, "powerCompanyId": 42, "powerSupplyCompanyId": 3},
        "county4": {"loginName": "xgscwb002", "actualName": "xgscwb演示",
                    "administratorFlag": False, "powerCompanyId": None, "powerSupplyCompanyId": 4},
        "none": {"loginName": "nobody", "actualName": "无组织演示",
                 "administratorFlag": False, "powerCompanyId": None, "powerSupplyCompanyId": None},
    }
    orig = suizhou_server._login_info
    try:
        try:
            suizhou_server.require_login("")
            check(False, "无 token 应被 require_login 拒绝")
        except suizhou_server.LoginRequired as exc:
            check("需要随州登录" in str(exc), "无 token → 需要随州登录")
        suizhou_server._login_info = lambda _a: (_ for _ in ()).throw(
            suizhou_server.ApiError("随州接口超时"))
        try:
            suizhou_server.require_login("Bearer synthetic")
            check(False, "loginInfo 出错应被拒绝")
        except suizhou_server.LoginRequired as exc:
            check("需要随州登录" in str(exc), "loginInfo 出错 → 需要随州登录")

        suizhou_server._login_info = lambda _a: infos["station42"]
        for code, want in station_direct.items():
            r = suizhou_server.run_metric_query(code, "2026", auth_header="Bearer synthetic")
            check(_eq(r["value"], want), "合成 station42 %s=%s（与直查一致）" % (code, want))
            check(r["data_scope"]["mode"] == "station", "合成 station42 %s data_scope.mode=station" % code)
        ok, _ = suizhou_server._workorder_scope_decision(infos["station42"], {"powerCompanyId": 42})
        bad, _ = suizhou_server._workorder_scope_decision(infos["station42"], {"powerCompanyId": 20})
        check(ok and not bad, "合成 station42：本所工单放行、外所工单拒绝")

        suizhou_server._login_info = lambda _a: infos["county4"]
        for code in ("wo_count", "wo_budget_total"):
            try:
                suizhou_server.run_metric_query(code, "2026", auth_header="Bearer synthetic")
                check(False, "合成 county4 %s 应因缺少县字段被拒" % code)
            except suizhou_server.QueryError as exc:
                check("缺少县公司组织字段" in str(exc), "合成 county4 %s 缺少县字段 → 拒绝" % code)
        for code, want in county_direct.items():
            r = suizhou_server.run_metric_query(code, "2026", auth_header="Bearer synthetic")
            check(_eq(r["value"], want), "合成 county4 %s=%s（与直查一致）" % (code, want))
            check(r["data_scope"]["mode"] == "county", "合成 county4 %s data_scope.mode=county" % code)
        ok, _ = suizhou_server._workorder_scope_decision(infos["county4"], {"powerCompanyId": 45})
        bad, _ = suizhou_server._workorder_scope_decision(infos["county4"], {"powerCompanyId": 20})
        check(ok and not bad, "合成 county4：本县工单放行、外县工单拒绝")

        suizhou_server._login_info = lambda _a: infos["none"]
        for code in ("wo_count", "wo_budget_total", "budget_amount_total", "ai_wo_count"):
            try:
                suizhou_server.run_metric_query(code, "2026", auth_header="Bearer synthetic")
                check(False, "合成无组织 %s 应被拒" % code)
            except suizhou_server.QueryError as exc:
                check("没有可用的供电所/县公司组织信息" in str(exc),
                      "合成无组织 %s → 拒绝（不回落全量）" % code)
        bad, _ = suizhou_server._workorder_scope_decision(infos["none"], {"powerCompanyId": 45})
        check(not bad, "合成无组织：工单访问拒绝（不回落全量）")
    finally:
        suizhou_server._login_info = orig


def scan_server_logs(auths: dict, demo_password: str) -> None:
    log_dir = (os.environ.get("MCP_SUIZHOU_SERVER_LOG_DIR") or "").strip()
    if not log_dir:
        print("server_log_scan=SKIPPED (MCP_SUIZHOU_SERVER_LOG_DIR not set)", flush=True)
        return
    text = ""
    files = sorted(Path(log_dir).glob("MCP-04-server.*.log"))
    for f in files:
        text += f.read_text(encoding="utf-8", errors="replace")
    print("== server log scan (%d files) ==" % len(files), flush=True)
    for login, auth in auths.items():
        tok = auth.split(" ", 1)[1] if " " in auth else ""
        check(bool(tok) and tok not in text, "服务日志不含 %s 的随州 token" % login)
    if demo_password:
        check(demo_password not in text, "服务日志不含演示账号口令")
    check("/api/power/workOrder/updateStatus" not in text,
          "服务日志无 updateStatus 调用（只做范围判断，未真写）")


async def main() -> None:
    print("MCP_URL=%s" % URL, flush=True)
    admin_direct = direct_admin()
    print("admin_direct=%s" % json.dumps(admin_direct, ensure_ascii=False), flush=True)
    for code, want in ADMIN_2026.items():
        check(_eq(admin_direct[code], want), "直查 admin %s == %s" % (code, want))
    station_direct = direct_station(42)
    county_direct = direct_county(4)
    print("station42_direct=%s" % json.dumps(station_direct, ensure_ascii=False), flush=True)
    print("county4_direct=%s" % json.dumps(county_direct, ensure_ascii=False), flush=True)

    admin_auth, admin_err = login_once("admin", _admin_password())
    if not admin_auth:
        raise RuntimeError("admin 登录失败：%s" % admin_err)
    print("== admin login ok (token not printed) ==", flush=True)

    auths = {"admin": admin_auth}
    demo_password = os.environ.get("MCP_DEMO_PASSWORD") or ""
    if demo_password:
        for login in DEMO_ACCOUNTS:
            auth, err = login_once(login, demo_password)   # 只尝试一次
            if auth:
                auths[login] = auth
                print("login %s ok (token not printed)" % login, flush=True)
            else:
                print("DEMO_LOGIN_FAILED %s: %s（不重试；该账号用合成 loginInfo 覆盖）"
                      % (login, err), flush=True)
    else:
        print("DEMO_LOGIN_SKIPPED: MCP_DEMO_PASSWORD 未设置（不登录演示账号；用合成 loginInfo 覆盖）",
              flush=True)

    # ── 匿名会话：所有工具必须拒绝；资源可读 ─────────────────────────────
    async with mcp_session("") as session:
        tools = await session.list_tools()
        names = [t.name for t in tools.tools]
        print("== list_tools (匿名仅元数据) ==", flush=True)
        print("  tools=%s" % names, flush=True)
        check(set(names) == {"workorder_get", "workorder_update_status",
                             "budget_execution_dashboard", "query_metric"}, "工具为 4 个")
        by_name = {t.name: t for t in tools.tools}
        ann = by_name["workorder_update_status"].annotations
        check(ann is not None and ann.read_only_hint is False and ann.destructive_hint is True
              and ann.idempotent_hint is False, "写工具注解 readOnlyHint=false/destructive=true/idempotent=false")
        for name in ("workorder_get", "budget_execution_dashboard", "query_metric"):
            check(bool(by_name[name].annotations and by_name[name].annotations.read_only_hint),
                  "%s 注解 readOnlyHint=true" % name)

        resources = await session.list_resources()
        templates = await session.list_resource_templates()
        print("  resources=%s templates=%s" % (
            [str(r.uri) for r in resources.resources],
            [str(t.uri_template) for t in templates.resource_templates]), flush=True)
        pkg = json.loads((await session.read_resource("suizhou://package")).contents[0].text)
        check(pkg["system"]["code"] == "suizhou", "suizhou://package 可读")
        check(all(t.get("requires_user_token") for t in pkg["tools"]),
              "package 摘要标明 4 个工具都 requires_user_token")
        check("4 个工具都要求当前用户有效的随州登录态" in pkg.get("data_policy_note", ""),
              "package data_policy_note 说明工具登录要求与范围")
        for doc in pkg["docs"]:
            got = (await session.read_resource("suizhou://docs/%s" % doc["id"])).contents[0].text
            want = (ROOT / doc["path"]).read_text(encoding="utf-8")
            check(got == want, "suizhou://docs/%s 与文件一致" % doc["id"])

        print("== 匿名调用 4 个工具 ==", flush=True)
        await expect_reject(session, "workorder_get", {"id": OUTSIDE_ORDER}, "需要随州登录",
                            "匿名 workorder_get", forbid=["powerCompanyName", "workName"])
        await expect_reject(session, "workorder_update_status",
                            {"id": OUTSIDE_ORDER, "workStatus": 6}, "需要随州登录",
                            "匿名 workorder_update_status")
        await expect_reject(session, "budget_execution_dashboard", {"year": 2026}, "需要随州登录",
                            "匿名 budget_execution_dashboard")
        await expect_reject(session, "query_metric", {"metric": "wo_count", "period": "2026"},
                            "需要随州登录", "匿名 query_metric", forbid=["data_scope"])

    # ── 无效随州 token：loginInfo 返回 30007 → 同样只报需要随州登录，不返回数据 ──
    async with mcp_session("Bearer invalid-token-for-mcp04-test") as session:
        print("== 无效随州 token 调用 4 个工具 ==", flush=True)
        await expect_reject(session, "workorder_get", {"id": OUTSIDE_ORDER}, "需要随州登录",
                            "无效 token workorder_get", forbid=["powerCompanyName", "workName"])
        await expect_reject(session, "workorder_update_status",
                            {"id": OUTSIDE_ORDER, "workStatus": 6}, "需要随州登录",
                            "无效 token workorder_update_status")
        await expect_reject(session, "budget_execution_dashboard", {"year": 2026},
                            "需要随州登录", "无效 token budget_execution_dashboard")
        await expect_reject(session, "query_metric", {"metric": "wo_count", "period": "2026"},
                            "需要随州登录", "无效 token query_metric", forbid=["data_scope"])

    # ── 管理员：全量 ────────────────────────────────────────────────────
    async with mcp_session(admin_auth) as session:
        print("== admin（全量）==", flush=True)
        w = await get_order(session, OUTSIDE_ORDER)
        check(int(w.get("id") or 0) == OUTSIDE_ORDER, "admin 可读 888091（外所）")
        for code, want in ADMIN_2026.items():
            res, data = await metric(session, code)
            check(_eq(data.get("value"), want), "admin %s=%s" % (code, want))
            check(_eq(data.get("value"), admin_direct[code]), "admin %s 与直查一致" % code)
            scope = data.get("data_scope") or {}
            check(scope.get("mode") == "all" and (scope.get("user") or {}).get("administrator") is True,
                  "admin %s data_scope.mode=all、administrator=true" % code)
        err, dash, text = await dashboard(session, {"year": 2026})
        check(not err, "admin 看板调用成功")
        summary = (dash or {}).get("summary") or {}
        print("  admin dashboard name=%s budgetAmount=%s" % (
            summary.get("name"), summary.get("budgetAmount")), flush=True)
        check(_eq(summary.get("budgetAmount"), admin_direct["budget_amount_total"]),
              "admin 看板 budgetAmount 与直查一致")

    # ── GD20260418001：两水供电所（powerCompanyId=42）────────────────────
    if "GD20260418001" in auths:
        auth = auths["GD20260418001"]
        info = _login_info_summary(auth)
        print("== GD20260418001 loginInfo %s ==" % json.dumps(info, ensure_ascii=False), flush=True)
        check(info.get("administratorFlag") is False and int(info.get("powerCompanyId") or 0) == 42,
              "loginInfo: 非管理员、powerCompanyId=42")
        async with mcp_session(auth) as session:
            own = await get_order(session, STATION_ORDER)
            check(int(own.get("id") or 0) == STATION_ORDER and str(own.get("powerCompanyId")) == "42",
                  "本所工单 %s 可读（powerCompanyId=42）" % STATION_ORDER)
            await expect_reject(session, "workorder_get", {"id": OUTSIDE_ORDER},
                                ["不在当前用户的供电所数据范围内", "拒绝访问"],
                                "GD 外所工单 888091", forbid=["powerCompanyName", "workName", "模拟数据"])
            for code, want in station_direct.items():
                res, data = await metric(session, code)
                check(_eq(data.get("value"), want), "GD %s=%s（本所范围）" % (code, want))
                scope = data.get("data_scope") or {}
                check(scope.get("mode") == "station" and int(scope.get("powerCompanyId") or 0) == 42,
                      "GD %s data_scope.mode=station、powerCompanyId=42" % code)
                check(_eq(data.get("value"), station_direct[code]), "GD %s 与直查一致" % code)
            err, dash, text = await dashboard(session, {"year": 2026})
            check(not err, "GD 看板本所调用成功")
            summary = (dash or {}).get("summary") or {}
            print("  GD dashboard name=%s budgetAmount=%s" % (
                summary.get("name"), summary.get("budgetAmount")), flush=True)
            check(_eq(summary.get("budgetAmount"), station_direct["budget_amount_total"]),
                  "GD 看板 budgetAmount 与本所直查一致（随州按本人范围过滤）")
            err, _, text = await dashboard(session, {"year": 2026, "powerStationId": 20})
            check(err and ("无权限" in text or "无权访问" in text),
                  "GD 看板传外所 powerStationId=20 被随州拒绝")
            err, _, text = await dashboard(session, {"year": 2026, "powerStationId": 42})
            check(not err, "GD 看板传本所 powerStationId=42 成功")
            await expect_reject(session, "workorder_update_status",
                                {"id": OUTSIDE_ORDER, "workStatus": 6},
                                ["不在当前用户的供电所数据范围内", "拒绝访问"],
                                "GD 写外所工单 888091")
            ok, why = suizhou_server._workorder_scope_decision(info, own)
            check(ok, "GD 写前范围校验对本所工单放行（只做判断，未调用写接口）")
    else:
        print("== GD20260418001: 未取得登录态，跳过 live 范围验证（合成检查覆盖）==", flush=True)

    # ── xgscwb002：高新区（powerSupplyCompanyId=4）───────────────────────
    if "xgscwb002" in auths:
        auth = auths["xgscwb002"]
        info = _login_info_summary(auth)
        print("== xgscwb002 loginInfo %s ==" % json.dumps(info, ensure_ascii=False), flush=True)
        check(info.get("administratorFlag") is False and info.get("powerCompanyId") in (None, 0, "")
              and int(info.get("powerSupplyCompanyId") or 0) == 4,
              "loginInfo: 非管理员、无 powerCompanyId、powerSupplyCompanyId=4")
        async with mcp_session(auth) as session:
            own = await get_order(session, COUNTY_ORDER)
            check(int(own.get("id") or 0) == COUNTY_ORDER and str(own.get("powerCompanyId")) == "45",
                  "本县工单 %s 可读（powerCompanyId=45，parent=4）" % COUNTY_ORDER)
            await expect_reject(session, "workorder_get", {"id": OUTSIDE_ORDER},
                                ["不在当前用户的县公司数据范围内", "拒绝访问"],
                                "xgscwb 外县工单 888091", forbid=["powerCompanyName", "workName", "模拟数据"])
            for code, want in county_direct.items():
                res, data = await metric(session, code)
                check(_eq(data.get("value"), want), "xgscwb %s=%s（本县范围）" % (code, want))
                scope = data.get("data_scope") or {}
                check(scope.get("mode") == "county" and int(scope.get("powerSupplyCompanyId") or 0) == 4,
                      "xgscwb %s data_scope.mode=county、powerSupplyCompanyId=4" % code)
                check(_eq(data.get("value"), county_direct[code]), "xgscwb %s 与直查一致" % code)
            for code in ("wo_count", "wo_budget_total"):
                await expect_reject(session, "query_metric", {"metric": code, "period": "2026"},
                                    "缺少县公司组织字段", "xgscwb %s" % code)
            err, dash, text = await dashboard(session, {"year": 2026})
            check(not err, "xgscwb 看板本县调用成功")
            summary = (dash or {}).get("summary") or {}
            print("  xgscwb dashboard name=%s budgetAmount=%s" % (
                summary.get("name"), summary.get("budgetAmount")), flush=True)
            check(_eq(summary.get("budgetAmount"), county_direct["budget_amount_total"]),
                  "xgscwb 看板 budgetAmount 与本县直查一致（随州按本人范围过滤）")
            err, _, text = await dashboard(session, {"year": 2026, "countyCompanyId": 1})
            check(err and ("无权限" in text or "无权访问" in text),
                  "xgscwb 看板传外县 countyCompanyId=1 被随州拒绝")
            err, _, text = await dashboard(session, {"year": 2026, "countyCompanyId": 4})
            check(not err, "xgscwb 看板传本县 countyCompanyId=4 成功")
            err, _, text = await dashboard(session, {"year": 2026, "powerStationId": 45})
            check(not err, "xgscwb 看板传本县下辖所 powerStationId=45 成功")
            err, _, text = await dashboard(session, {"year": 2026, "powerStationId": 20})
            check(err and ("无权限" in text or "无权访问" in text),
                  "xgscwb 看板传外所 powerStationId=20 被随州拒绝")
            await expect_reject(session, "workorder_update_status",
                                {"id": OUTSIDE_ORDER, "workStatus": 6},
                                ["不在当前用户的县公司数据范围内", "拒绝访问"],
                                "xgscwb 写外县工单 888091")
            ok, why = suizhou_server._workorder_scope_decision(info, own)
            check(ok, "xgscwb 写前范围校验对本县工单放行（只做判断，未调用写接口）")
    else:
        print("== xgscwb002: 未取得登录态，跳过 live 范围验证（合成检查覆盖）==", flush=True)

    synthetic_scope_checks(station_direct, county_direct)

    time.sleep(0.3)
    scan_server_logs(auths, demo_password)
    print("VERIFY_OVERALL=PASS%s" % (
        "" if len(auths) == 3 else "（WARNING：演示账号未全部 live 登录，已用合成 loginInfo 覆盖）"),
        flush=True)


if __name__ == "__main__":
    asyncio.run(main())
