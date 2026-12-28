# -*- coding: utf-8 -*-
"""随州供电业务系统 MCP 服务（MCP-V2）。

- Streamable HTTP（SDK 默认路径 /mcp），默认 127.0.0.1:8310（MCP_SUIZHOU_HOST/PORT 可覆盖）。
- 工具面是业务动作，不按接口逐个暴露：查工单、我的待审批、流程历史、供电所/县公司查询、
  预算执行、指标、供电所线损、单笔审批、施工进度登记。
- 资源：suizhou://package、suizhou://dict/work-status、suizhou://metrics、
        suizhou://docs/{id}（id = 75/76/77/78/79/80）。
- 身份：HTTP 请求头 Authorization: Bearer <当前用户的随州登录态> 原样转发给随州接口；
        不打印、不落盘；无登录态不返回任何数据；本服务不保存、不使用任何管理员 token。
- 数据包：mcp_servers/suizhou/package.yaml；只读库凭证从环境变量或平台库
        office.access_credential（PKG_<system>_<credential_ref>，与平台同一加密方式）解析；
        明文凭证不返回、不写日志、不进入工具结果。
- query_metric 只按数据包内已定义的指标/维度/口径生成只读 SELECT，不接受任意 SQL。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import unquote, urlsplit

import httpx
import pymysql
import yaml
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError, ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_PROJECT_ROOT = BASE_DIR.parents[1]
PACKAGE_FILE = BASE_DIR / "package.yaml"
TZ = timezone(timedelta(hours=8))

WORK_STATUS_TEXT = {
    0: "草稿", 1: "提交审核", 2: "审核中", 3: "审核通过待施工", 4: "已驳回",
    5: "已取消", 6: "施工中", 7: "施工完成待验收", 9: "已修改待重新提交", 10: "验收完成",
}
PROJECT_TYPE_TEXT = {1: "项目申报", 2: "缺陷治理"}
TASK_STATUS_TEXT = {0: "待处理", 1: "处理中", 2: "已完成", 3: "已驳回"}
FLOW_STATUS_TEXT = {0: "草稿", 1: "进行中", 2: "已完成", 3: "已取消"}
ACCEPTANCE_NODES = {"COUNTY_ACCEPTANCE", "MARKETING_ACCEPTANCE"}
SOURCE = "随州供电业务系统"
MAX_PAGE_SIZE = 20
DEFAULT_PAGE_SIZE = 10


class PackError(Exception):
    pass


class ApiError(Exception):
    pass


class QueryError(Exception):
    pass


class DataError(Exception):
    pass


class LoginRequired(Exception):
    pass


# ── 项目根 / .env（只读）与数据包 ────────────────────────────────────────

def project_root() -> Path:
    raw = (os.environ.get("MCP_SUIZHOU_PROJECT_ROOT") or "").strip()
    return Path(raw).expanduser().resolve() if raw else DEFAULT_PROJECT_ROOT


_DOTENV: dict[str, str] | None = None


def _read_dotenv() -> dict[str, str]:
    global _DOTENV
    if _DOTENV is not None:
        return _DOTENV
    raw_path = (os.environ.get("MCP_SUIZHOU_ENV_FILE") or "").strip()
    path = Path(raw_path) if raw_path else (project_root() / ".env")
    out: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        text = ""
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        out[k] = v
    _DOTENV = out
    return out


def _env(name: str, default: str = "") -> str:
    v = os.environ.get(name)
    if v is not None and v != "":
        return v
    return _read_dotenv().get(name, default)


def _load_package() -> dict:
    try:
        raw = yaml.safe_load(PACKAGE_FILE.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise PackError("数据包读取失败：%s" % PACKAGE_FILE) from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("system"), dict):
        raise PackError("数据包格式不合法：%s" % PACKAGE_FILE)
    return raw


PACKAGE = _load_package()


def _items(section: str) -> list[dict]:
    val = PACKAGE.get(section) or []
    return [x for x in val if isinstance(x, dict)] if isinstance(val, list) else []


def _find(section: str, key: str, value) -> dict | None:
    for item in _items(section):
        if str(item.get(key) or "") == str(value):
            return item
    return None


def get_metric(code: str) -> dict | None:
    return _find("metrics", "code", code)


def get_table(name: str) -> dict | None:
    return _find("tables", "name", name)


def get_api(key: str) -> dict | None:
    return _find("apis", "key", key)


def get_connection(key: str) -> dict | None:
    return _find("connections", "key", key)


def _system() -> dict:
    s = PACKAGE.get("system") or {}
    return {"code": str(s.get("code") or ""), "name": str(s.get("name") or "")}


def _api_base_url() -> str:
    conn = get_connection("api") or {}
    base = (_env("SUIZHOU_BASE_URL") or str(conn.get("base_url") or "")).strip().rstrip("/")
    if not base:
        raise ApiError("随州业务系统暂时不可用，请稍后重试。")
    return base


# ── 随州 REST 调用 ───────────────────────────────────────────────────────

def _redact(text: str) -> str:
    return re.sub(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+", "Bearer ***", str(text or ""))


def _safe_message(text: str) -> str:
    """模型可见的错误文本：去掉 URL/内部路径/库表名/包装名，避免泄露实现细节。"""
    s = _redact(str(text or ""))
    s = re.sub(r"https?://\S+", "", s)
    s = re.sub(r"/api/\S*", "", s)
    s = re.sub(r"\bt_[A-Za-z0-9_]+\b", "业务数据", s)
    s = re.sub(r"(?i)ResponseDTO", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:400]


def _bearer(ctx: Context | None) -> str:
    if ctx is None:
        return ""
    try:
        headers = ctx.headers
    except Exception:  # noqa: BLE001
        return ""
    if not headers:
        return ""
    try:
        items = headers.items()
    except Exception:  # noqa: BLE001
        return ""
    for k, v in items:
        if str(k).lower() == "authorization":
            val = str(v or "").strip()
            if val.lower().startswith("bearer ") and len(val) > 7:
                return val
    return ""


def _suizhou_call(api_key: str, params: dict | None = None, auth_header: str = "",
                  body: dict | None = None, path_params: dict | None = None,
                  timeout_s: float | None = None) -> dict:
    api = get_api(api_key)
    if not api:
        raise ApiError("随州业务系统暂时不可用，请稍后重试。")
    raw_path = str(api.get("path") or "")
    if not raw_path.startswith("/") or ".." in raw_path or "://" in raw_path:
        raise ApiError("随州业务系统暂时不可用，请稍后重试。")
    path = raw_path
    for key in re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", raw_path):
        value = (path_params or {}).get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ApiError("随州业务系统暂时不可用，请稍后重试。")
        path = path.replace("{%s}" % key, str(value))
    if "{" in path:
        raise ApiError("随州业务系统暂时不可用，请稍后重试。")
    url = _api_base_url() + path
    method = str(api.get("method") or "GET").upper()
    headers = {"Accept": "application/json"}
    if auth_header:
        headers["Authorization"] = auth_header
    timeout = float(timeout_s if timeout_s is not None else ((get_connection("api") or {}).get("timeout_s") or 10))
    query = {k: v for k, v in (params or {}).items() if v is not None}
    try:
        with httpx.Client(timeout=max(timeout, 1.0), trust_env=False,
                          follow_redirects=False) as client:
            resp = client.request(method, url, params=query or None, json=body, headers=headers)
    except httpx.TimeoutException:
        raise ApiError("随州业务系统响应超时，请稍后重试（本次未改数据）。") from None
    except httpx.HTTPError:
        raise ApiError("暂时连不上随州业务系统，请稍后重试（本次未改数据）。") from None
    try:
        payload = resp.json()
    except Exception:  # noqa: BLE001
        raise ApiError("随州业务系统返回结果异常，请稍后重试（本次未改数据）。") from None
    if not isinstance(payload, dict):
        raise ApiError("随州业务系统返回结果异常，请稍后重试（本次未改数据）。")
    code = payload.get("code")
    ok_code = code is None or str(code) in ("0", "200")
    if resp.status_code >= 400 or not ok_code or payload.get("ok") is False:
        msg = _safe_message(str(payload.get("msg") or payload.get("message") or ""))
        if str(code) == "30007":
            raise ApiError("需要随州登录：您的随州登录已失效，请重新登录后重试。")
        if str(code) == "30005":
            raise ApiError("随州业务系统提示无权限：%s" % (msg or "无法执行该操作。"))
        raise ApiError(msg or "随州业务系统未能完成该操作，请稍后重试。")
    return payload


def _login_info(auth_header: str) -> dict:
    body = _suizhou_call("auth.loginInfo", None, auth_header)
    data = body.get("data")
    if not isinstance(data, dict):
        raise ApiError("随州未返回当前登录用户信息")
    return data


def _as_int(v) -> int | None:
    try:
        if v is None or v == "":
            return None
        return int(v)
    except (TypeError, ValueError):
        return None


def require_login(auth_header: str) -> dict:
    """所有工具的前置：必须带当前用户有效的随州登录态；失效/出错一律拒绝，不返回数据。"""
    if not auth_header:
        raise LoginRequired("需要随州登录：请先登录随州业务系统，再重试；本服务不返回匿名数据，也不使用管理员代操。")
    try:
        info = _login_info(auth_header)
    except ApiError as exc:
        msg = _safe_message(str(exc))
        if not msg.startswith("需要随州登录"):
            msg = "需要随州登录：无法确认当前登录状态（%s）" % msg
        raise LoginRequired(msg) from None
    if not isinstance(info, dict) or not str(info.get("loginName") or "").strip():
        raise LoginRequired("需要随州登录：随州未返回有效的当前登录用户信息。")
    return info


def _is_admin_flag(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "y")
    return bool(value)


def _scope_from_login(info: dict) -> dict:
    """按 loginInfo 推导当前用户范围：管理员全量；否则供电所优先，其次供电公司（县）。"""
    user = {
        "login": str(info.get("loginName") or ""),
        "name": str(info.get("actualName") or ""),
        "administrator": _is_admin_flag(info.get("administratorFlag")),
        "roleCode": str(info.get("roleCode") or ""),
    }
    if user["administrator"]:
        return {"mode": "all", "user": user, "description": "管理员：全部数据。"}
    pc = _as_int(info.get("powerCompanyId"))
    psc = _as_int(info.get("powerSupplyCompanyId"))
    if pc is not None and pc > 0:
        scope = {"mode": "station", "user": user, "powerCompanyId": pc,
                 "description": "按供电所范围过滤（powerCompanyId=%s）。" % pc}
        if psc is not None and psc > 0:
            scope["powerSupplyCompanyId"] = psc
        return scope
    if psc is not None and psc > 0:
        return {"mode": "county", "user": user, "powerSupplyCompanyId": psc,
                "description": "按供电公司（县公司）范围过滤（powerSupplyCompanyId=%s）。" % psc}
    return {"mode": "none", "user": user,
            "description": "当前随州账号没有可用的供电所/县公司组织信息，拒绝查询或访问。"}


def _public_scope(scope: dict) -> dict:
    """给模型看的数据范围摘要：不含登录名、姓名、角色、内部字段名。"""
    mode = str((scope or {}).get("mode") or "none")
    if mode == "all":
        return {"mode": "all", "description": "管理员：全部数据"}
    if mode == "station":
        return {"mode": "station",
                "powerCompanyId": scope.get("powerCompanyId"),
                "description": "仅本供电所范围"}
    if mode == "county":
        return {"mode": "county",
                "powerSupplyCompanyId": scope.get("powerSupplyCompanyId"),
                "description": "仅本县公司范围"}
    return {"mode": "none", "description": "未识别到可用的组织范围"}


def _scope_for_metric(auth_header: str, table: dict) -> tuple[dict, list[tuple[str, Any]]]:
    """要求随州登录态；按本人范围过滤；表无对应组织字段 / 无组织信息 → 拒绝（不回落全量）。"""
    info = require_login(auth_header)
    scope = _scope_from_login(info)
    mode = scope["mode"]
    if mode == "all":
        return scope, []
    if mode == "none":
        raise QueryError("当前随州账号没有可用的供电所/县公司组织信息，无法确定数据范围，已拒绝查询（不会返回全量数据）。")
    org = table.get("org_fields") if isinstance(table.get("org_fields"), dict) else {}
    if mode == "station":
        field = str(org.get("station") or "")
        if not field:
            raise QueryError("该指标不能按你的供电所数据范围查询（缺少可按供电所过滤的信息），已拒绝，不返回数据。")
        scope = {**scope, "description": "按供电所范围过滤：%s=%s" % (field, scope["powerCompanyId"])}
        return scope, [(field, scope["powerCompanyId"])]
    if mode == "county":
        field = str(org.get("county") or "")
        if not field:
            raise QueryError("该指标不能按你的县公司数据范围查询（缺少可按县公司过滤的信息），已拒绝，不返回数据。")
        scope = {**scope, "description": "按县公司范围过滤：%s=%s" % (field, scope["powerSupplyCompanyId"])}
        return scope, [(field, scope["powerSupplyCompanyId"])]
    raise QueryError("无法识别当前用户的数据范围，拒绝查询。")


def _station_parent_id(station_id: int) -> int | None:
    """只读查供电所->县公司（t_power_company.parent_id），用于县公司范围用户的工单校验。"""
    try:
        rows = _mysql_query(
            "db_dlj",
            "SELECT parent_id FROM dlj_data.t_power_company WHERE id = %s",
            (int(station_id),))
    except DataError:
        return None
    if not rows:
        return None
    return _as_int(rows[0].get("parent_id"))


def _workorder_scope_decision(info: dict, workorder: dict) -> tuple[bool, str]:
    """工单对象是否在当前用户范围内。拒绝消息不含工单内容。"""
    scope = _scope_from_login(info)
    mode = scope["mode"]
    if mode == "all":
        return True, ""
    if mode == "none":
        return False, "当前随州账号没有可用的供电所/县公司组织信息，无法确认工单数据范围，拒绝访问。"
    wc = _as_int(workorder.get("powerCompanyId")) if isinstance(workorder, dict) else None
    if wc is None:
        return False, "工单缺少所属供电所信息，无法确认数据范围，拒绝访问。"
    if mode == "station":
        if wc != scope["powerCompanyId"]:
            return False, "该工单不在当前用户的供电所数据范围内，拒绝访问。"
        return True, ""
    if mode == "county":
        parent = _station_parent_id(wc)
        if parent is None:
            return False, "无法确认工单所属供电所与县公司的关系，拒绝访问。"
        if parent != scope["powerSupplyCompanyId"]:
            return False, "该工单不在当前用户的县公司数据范围内，拒绝访问。"
        return True, ""
    return False, "无法确认当前用户的数据范围，拒绝访问。"


# ── 只读库凭证解析（环境变量 / 平台库加密表 / 项目 .env 回退）────────────

def _parse_mysql_dsn(value: str) -> dict | None:
    v = str(value or "").strip()
    if "://" not in v:
        return None
    try:
        u = urlsplit(v)
    except Exception:  # noqa: BLE001
        return None
    if not u.scheme.startswith("mysql"):
        return None
    user = unquote(u.username or "")
    if not user:
        return None
    return {
        "user": user,
        "password": unquote(u.password or ""),
        "host": u.hostname or "",
        "port": u.port or 3306,
        "database": unquote((u.path or "").lstrip("/")),
    }


def _parse_json_cred(value: str) -> dict | None:
    s = str(value or "").strip()
    if not s.startswith("{"):
        return None
    try:
        obj = json.loads(s)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(obj, dict):
        return None
    user = str(obj.get("user") or obj.get("username") or "")
    if not user:
        return None
    return {"user": user,
            "password": str(obj.get("password") or obj.get("passwd") or "")}


def _platform_pg_dsn() -> str:
    raw = (_env("MCP_PLATFORM_DATABASE_URL") or _env("PLATFORM_DATABASE_URL")
           or "postgresql://postgres@127.0.0.1:5434/ad_new").strip()
    return raw.replace("postgresql+psycopg://", "postgresql://", 1)


def _platform_credential(ref: str) -> str:
    """从平台库 office.access_credential 读取 PKG_<system>_<ref> 并解密；失败返回空串。"""
    key = "PKG_%s_%s" % (_system()["code"], ref)
    try:
        import psycopg

        with psycopg.connect(_platform_pg_dsn(), connect_timeout=5) as conn:
            row = conn.execute(
                "SELECT value_enc FROM office.access_credential WHERE ref = %s",
                (key,)).fetchone()
    except Exception:  # noqa: BLE001 - 平台库不可用则继续走环境变量回退
        return ""
    if not row:
        return ""
    try:
        from cryptography.fernet import Fernet

        seed = (_env("OFFICE_ACCESS_PACK_KEY") or _env("JWT_SECRET")
                or "dev-only-jwt-secret-please-change-in-production")
        fkey = base64.urlsafe_b64encode(
            hashlib.sha256(("office.access_pack:" + seed).encode("utf-8")).digest())
        return Fernet(fkey).decrypt(str(row[0]).encode("ascii")).decode("utf-8")
    except Exception:  # noqa: BLE001
        return ""


def _mysql_params(conn: dict) -> dict:
    ref = str(conn.get("credential_ref") or "")
    candidates: list[dict] = []

    raw = (_env("SUZHOU_DB_DSN") or _env("SUZHOU_DB_RO")).strip()
    if raw:
        for parse in (_parse_mysql_dsn, _parse_json_cred):
            parsed = parse(raw)
            if parsed:
                candidates.append(parsed)
                break
        else:
            env_user = (_env("SUZHOU_DB_USER") or "").strip()
            if env_user:
                candidates.append({"user": env_user, "password": raw})
    env_user = (_env("SUZHOU_DB_USER") or "").strip()
    if env_user and _env("SUZHOU_DB_PASSWORD"):
        candidates.append({"user": env_user, "password": _env("SUZHOU_DB_PASSWORD")})
    if ref:
        stored = _platform_credential(ref)
        if stored:
            parsed = _parse_mysql_dsn(stored) or _parse_json_cred(stored)
            if parsed:
                candidates.append(parsed)
    mysql_user = (_env("MYSQL_USER") or "").strip()
    if mysql_user and _env("MYSQL_PASSWORD"):
        candidates.append({"user": mysql_user, "password": _env("MYSQL_PASSWORD")})

    for cred in candidates:
        user = str(cred.get("user") or "").strip()
        if not user:
            continue
        host = str(cred.get("host") or conn.get("host") or "").strip()
        port = int(cred.get("port") or conn.get("port") or 3306)
        # 同一 credential_ref 共用 dlj_data/ai_data：库名始终以该连接的数据包配置为准
        database = str(conn.get("database") or cred.get("database") or "").strip()
        if not host or not database:
            continue
        return {"host": host, "port": port, "user": user,
                "password": str(cred.get("password") or ""), "database": database}
    raise DataError(
        "MySQL 只读凭证未配置：credential_ref=%s（可用环境变量 SUIZHOU_DB_RO/SUZHOU_DB_DSN，"
        "或平台库 office.access_credential 的 PKG_%s_%s）"
        % (ref or "（空）", _system()["code"], ref or "<ref>"))


def _mysql_query(conn_key: str, sql: str, params: tuple = ()) -> list[dict]:
    conn_cfg = get_connection(conn_key)
    if not conn_cfg or str(conn_cfg.get("type") or "") != "mysql":
        raise DataError("数据包连接不是 MySQL：%s" % conn_key)
    p = _mysql_params(conn_cfg)
    conn = None
    try:
        conn = pymysql.connect(
            host=p["host"], port=int(p["port"]), user=p["user"], password=p["password"],
            database=p["database"], charset="utf8mb4", connect_timeout=5,
            read_timeout=20, write_timeout=10, autocommit=True,
            cursorclass=pymysql.cursors.DictCursor)
        with conn.cursor() as cur:
            cur.execute("START TRANSACTION READ ONLY")
            cur.execute(sql, params or None)
            rows = cur.fetchall() or []
            cur.execute("ROLLBACK")
        return [dict(r) for r in rows]
    except pymysql.MySQLError as exc:
        raise DataError("只读查询失败：%s" % _redact(str(exc))[:300]) from None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


# ── 指标只读查询（只接受数据包定义）──────────────────────────────────────

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FORMULA_RE = re.compile(r"^(count|sum|avg|min|max)\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)$", re.I)
_PERIOD_RE = re.compile(r"^(\d{4})(?:-(0[1-9]|1[0-2]))?$")
_OPS = {"=": "=", "!=": "<>", "<>": "<>", ">": ">", ">=": ">=", "<": "<", "<=": "<=",
        "like": "LIKE", "in": "IN"}


def _json_value(v: Any) -> Any:
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat(sep=" ") if isinstance(v, datetime) else v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace")
    return v


def _period_clause(time_field: str, period: str | None) -> tuple[str, list[Any], dict | None]:
    if period is None or str(period).strip() == "":
        return "", [], None
    p = str(period).strip()
    m = _PERIOD_RE.match(p)
    if not m:
        raise QueryError("period 格式不合法：%s（支持 YYYY 或 YYYY-MM）" % p)
    year = int(m.group(1))
    month = int(m.group(2)) if m.group(2) else None
    if not _IDENT_RE.match(time_field):
        raise QueryError("该指标的定义暂不可用，请联系管理员。")
    if time_field == "year":
        if month is not None:
            raise QueryError("该指标按年度统计，period 只支持 YYYY")
        return "`year` = %s", [str(year)], {"field": "year", "value": str(year)}
    if month is None:
        start = "%04d-01-01" % year
        end = "%04d-01-01" % (year + 1)
    else:
        start = "%04d-%02d-01" % (year, month)
        ny, nm = (year + 1, 1) if month == 12 else (year, month + 1)
        end = "%04d-%02d-01" % (ny, nm)
    return ("`%s` >= %%s AND `%s` < %%s" % (time_field, time_field),
            [start, end], {"field": time_field, "from": start, "to": end})


def _build_metric_query(metric: dict, dims: list[str], period: str | None,
                        scope_filters: list[tuple[str, Any]]) -> tuple[str, list[Any], dict, dict]:
    code = str(metric.get("code") or "")
    formula = str(metric.get("formula") or "").strip()
    fm = _FORMULA_RE.match(formula)
    if not fm:
        raise QueryError("该指标的定义暂不可用，请联系管理员。")
    func, column = fm.group(1).upper(), fm.group(2)
    table_name = str(metric.get("table") or "")
    table = get_table(table_name)
    if not table:
        raise QueryError("该指标暂不可用，请联系管理员。")
    if not _IDENT_RE.match(table_name):
        raise QueryError("该指标暂不可用，请联系管理员。")
    conn_key = str(table.get("connection") or "")
    conn_cfg = get_connection(conn_key) or {}
    database = str(table.get("schema") or conn_cfg.get("database") or "").strip()
    if not _IDENT_RE.match(database):
        raise QueryError("该指标暂不可用，请联系管理员。")
    if not _IDENT_RE.match(column):
        raise QueryError("该指标暂不可用，请联系管理员。")

    allowed_dims = [str(d) for d in (metric.get("dimensions") or [])]
    chosen: list[str] = []
    for d in dims or []:
        d = str(d or "").strip()
        if not d:
            continue
        if d not in allowed_dims:
            raise QueryError("维度不在该指标定义内：%s（可用：%s）"
                             % (d, ", ".join(allowed_dims) or "无"))
        if not _IDENT_RE.match(d):
            raise QueryError("维度名不合法：%s（可用维度：%s）" % (d, ", ".join(allowed_dims) or "无"))
        if d not in chosen:
            chosen.append(d)

    where: list[str] = []
    params: list[Any] = []
    for f in metric.get("filters") or []:
        if not isinstance(f, dict):
            raise QueryError("该指标的定义暂不可用，请联系管理员。")
        field = str(f.get("field") or "")
        op_key = str(f.get("op") or "=").strip().lower()
        op = _OPS.get(op_key)
        if not op:
            raise QueryError("该指标的定义暂不可用，请联系管理员。")
        if not _IDENT_RE.match(field):
            raise QueryError("该指标的定义暂不可用，请联系管理员。")
        value = f.get("value")
        if op == "IN":
            vals = value if isinstance(value, (list, tuple)) else [value]
            if not vals:
                raise QueryError("该指标的定义暂不可用，请联系管理员。")
            where.append("`%s` IN (%s)" % (field, ", ".join(["%s"] * len(vals))))
            params.extend(vals)
        else:
            where.append("`%s` %s %%s" % (field, op))
            params.append(value)

    time_field = str(metric.get("time_field") or table.get("time_field") or "")
    period_sql, period_params, period_info = _period_clause(time_field, period)
    if period_sql:
        where.append(period_sql)
        params.extend(period_params)

    org_fields = table.get("org_fields") if isinstance(table.get("org_fields"), dict) else {}
    for field, value in scope_filters:
        field = str(field or "")
        if not _IDENT_RE.match(field):
            raise QueryError("该指标暂时不能按你的数据范围查询，已拒绝，不返回数据。")
        if field not in set(str(x) for x in org_fields.values()):
            raise QueryError("该指标暂时不能按你的数据范围查询，已拒绝，不返回数据。")
        where.append("`%s` = %%s" % field)
        params.append(value)

    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    parts = ["`%s`" % d for d in chosen] + ["%s(`%s`) AS `value`" % (func, column)]
    select_sql = "SELECT %s FROM `%s`.`%s`%s" % (
        ", ".join(parts), database, table_name, where_sql)
    if chosen:
        select_sql += " GROUP BY " + ", ".join("`%s`" % d for d in chosen)
        select_sql += " ORDER BY " + ", ".join("`%s`" % d for d in chosen)
    select_sql += " LIMIT 200"
    info = {
        "table": {"database": database, "name": table_name, "connection": conn_key},
        "formula": formula, "function": func.lower(), "column": column,
        "dimensions": chosen, "time_field": time_field, "time_range": period_info,
        "where": where, "params_count": len(params),
    }
    return select_sql, params, info, table


def run_metric_query(metric_code: str, period: str | None = None,
                     dims: list[str] | None = None,
                     auth_header: str = "") -> dict:
    metric = get_metric(metric_code)
    if not metric:
        codes = "、".join(str(m.get("code") or "") for m in _items("metrics"))
        raise QueryError("不支持的指标：%s。可用指标：%s" % (metric_code, codes or "无"))
    table_preview = get_table(str(metric.get("table") or ""))
    if not table_preview:
        raise QueryError("该指标暂不可用，请联系管理员。")
    scope, scope_filters = _scope_for_metric(auth_header, table_preview)
    sql, params, info, table = _build_metric_query(metric, dims or [], period, scope_filters)
    rows = _mysql_query(str(table.get("connection") or ""), sql, tuple(params))
    value_rows = [{k: _json_value(v) for k, v in r.items()} for r in rows]

    time_field = info["time_field"]
    latest = None
    if _IDENT_RE.match(time_field):
        try:
            latest_rows = _mysql_query(
                str(table.get("connection") or ""),
                "SELECT MAX(`%s`) AS `latest` FROM `%s`.`%s`" % (
                    time_field, info["table"]["database"], info["table"]["name"]))
            if latest_rows:
                latest = _json_value(latest_rows[0].get("latest"))
        except DataError:
            latest = None

    result = {
        "metric": str(metric.get("code") or ""),
        "metric_name": str(metric.get("name") or ""),
        "period": (str(period).strip() if period not in (None, "") else None),
        "unit": str(metric.get("unit") or ""),
        "definition": str(metric.get("definition") or ""),
        "dimensions": info["dimensions"],
        "rows": value_rows,
        "row_count": len(value_rows),
        "source": SOURCE,
        "data_scope": _public_scope(scope),
        "data_cutoff": datetime.now(TZ).isoformat(timespec="seconds"),
        "data_latest": latest,
    }
    if not info["dimensions"]:
        result["value"] = value_rows[0].get("value") if value_rows else None
    return result


# ── 业务摘要、身份范围与只读辅助 ─────────────────────────────────────────

def _iso_now() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def _num(v) -> float | None:
    if v is None or v == "":
        return None
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return None


def _fmt_num(v) -> str:
    if v is None:
        return ""
    try:
        s = ("%.4f" % float(v)).rstrip("0").rstrip(".")
        return s or "0"
    except (TypeError, ValueError):
        return str(v)


def _latest_ts(values) -> str | None:
    out: list[str] = []
    for v in values:
        if v is None:
            continue
        if isinstance(v, (datetime, date, Decimal)):
            v = _json_value(v)
        s = str(v).strip()
        if s:
            out.append(s)
    return max(out) if out else None


def _work_status_text(value) -> str | None:
    v = _as_int(value)
    if v is None:
        return None
    if v == -1:
        return "历史状态（-1）"
    return WORK_STATUS_TEXT.get(v, "未知状态（%s）" % v)


def _task_status_text(value) -> str | None:
    v = _as_int(value)
    if v is None:
        return None
    return TASK_STATUS_TEXT.get(v, "未知状态（%s）" % v)


def _attach_meta(result: dict, scope: dict, data_latest: str | None = None,
                 source: str = SOURCE) -> dict:
    result["source"] = source
    result["data_scope"] = _public_scope(scope)
    result["data_cutoff"] = _iso_now()
    result["data_latest"] = data_latest
    return result


def _tool_message(exc: BaseException) -> str:
    if isinstance(exc, (LoginRequired, ApiError, QueryError)):
        return _safe_message(str(exc)) or "处理失败，请稍后重试。"
    if isinstance(exc, DataError):
        return "暂时无法读取随州业务数据，请稍后重试（本次未改数据）。"
    return "处理失败，请稍后重试（本次未改数据）。"


def _api_permission_denied(exc: BaseException) -> bool:
    msg = str(exc or "")
    return "无权限" in msg or "无权访问" in msg


def _my_todo_raw(auth_header: str, body: dict) -> tuple[list[dict], int | None]:
    payload = _suizhou_call("workorder.myTodo", auth_header=auth_header, body=body, timeout_s=50)
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    items = data.get("list") if isinstance(data.get("list"), list) else []
    total = _as_int(data.get("total"))
    return [x for x in items if isinstance(x, dict)], total


def _org_items(info: dict) -> list[dict]:
    """本范围内的供电所/县公司（只读目录）。station 用户只看到本所，county 用户看到本县及下辖所。"""
    scope = _scope_from_login(info)
    mode = scope["mode"]
    if mode == "none":
        raise QueryError("当前随州账号没有可用的供电所/县公司组织信息，无法确定数据范围，已拒绝操作（不会返回全量数据）。")
    stations_raw = _mysql_query(
        "db_dlj",
        "SELECT c.id, c.name, c.parent_id, s.name AS county_name "
        "FROM dlj_data.t_power_company c "
        "LEFT JOIN dlj_data.t_power_supply_company s ON s.id = c.parent_id "
        "WHERE c.deleted_flag = 0 ORDER BY c.id")
    counties_raw = _mysql_query(
        "db_dlj",
        "SELECT id, name FROM dlj_data.t_power_supply_company WHERE deleted_flag = 0 ORDER BY id")
    stations: list[dict] = []
    for r in stations_raw:
        sid = _as_int(r.get("id"))
        if sid is None:
            continue
        stations.append({
            "type": "station", "id": sid, "name": str(r.get("name") or ""),
            "countyId": _as_int(r.get("parent_id")),
            "countyName": str(r.get("county_name") or "") or None,
        })
    counties = [{"type": "county", "id": _as_int(r.get("id")), "name": str(r.get("name") or "")}
                for r in counties_raw if _as_int(r.get("id")) is not None]
    if mode == "all":
        return stations + counties
    if mode == "station":
        own = [x for x in stations if x["id"] == scope.get("powerCompanyId")]
        if not own:
            raise QueryError("当前账号的供电所信息不在供电所目录中，无法确认数据范围，已拒绝操作。")
        return own
    if mode == "county":
        cid = scope.get("powerSupplyCompanyId")
        own_stations = [x for x in stations if x.get("countyId") == cid]
        own_county = [x for x in counties if x["id"] == cid]
        if not own_stations and not own_county:
            raise QueryError("当前账号的县公司信息不在业务目录中，无法确认数据范围，已拒绝操作。")
        return own_county + own_stations
    raise QueryError("无法识别当前用户的数据范围，拒绝操作。")


def _pick_one(items: list[dict], name: str, label: str) -> dict:
    q = str(name or "").strip().casefold()
    if not q:
        raise QueryError("%s不能为空。请提供名称，或先用 station_lookup 查询。" % label)
    exact = [x for x in items if x["name"].casefold() == q]
    matches = exact or [x for x in items if q in x["name"].casefold()]
    if not matches:
        raise QueryError("没有找到你数据范围内的%s：%s。可先用 station_lookup 查询本范围内的名称，再重试。" % (label, name))
    if len(matches) > 1:
        shown = "、".join("%s（%s）" % (x["name"], "县公司" if x["type"] == "county" else "供电所")
                          for x in matches[:5])
        raise QueryError("“%s”匹配到多个%s：%s。请写全名后重试。" % (name, label, shown))
    return matches[0]


def _resolve_company(info: dict, name: str) -> dict:
    return _pick_one(_org_items(info), name, "供电所或县公司")


def _resolve_asset(info: dict, name: str, kind: str, restrict_station_ids: set[int] | None = None) -> int:
    """在本人范围内按名称解析台区/线路；只返回 id。"""
    label = "台区" if kind == "area" else "线路"
    table = "t_power_area" if kind == "area" else "t_power_line"
    col = "area_name" if kind == "area" else "line_name"
    stations = [x for x in _org_items(info) if x["type"] == "station"]
    allowed = {int(x["id"]) for x in stations}
    if restrict_station_ids is not None:
        allowed &= {int(x) for x in restrict_station_ids}
    if not allowed:
        raise QueryError("当前账号没有可用的供电所范围，无法按%s过滤。请去掉该条件后重试。" % label)
    ids = sorted(allowed)
    ph = ",".join(["%s"] * len(ids))
    station_name = {int(x["id"]): x["name"] for x in stations}
    base_sql = ("SELECT id, %s AS name, power_id FROM dlj_data.%s "
                "WHERE deleted_flag = 0 AND power_id IN (%s) " % (col, table, ph))
    q = str(name or "").strip()
    if not q:
        raise QueryError("%s不能为空。请提供%s名称，或去掉该条件。" % (label, label))
    exact = _mysql_query("db_dlj", base_sql + "AND %s = %%s ORDER BY id LIMIT 2" % col, tuple(ids + [q]))
    rows = exact
    if not rows:
        rows = _mysql_query("db_dlj", base_sql + "AND LOCATE(%%s, %s) > 0 ORDER BY id LIMIT 20" % col,
                            tuple(ids + [q]))
    if not rows:
        raise QueryError("没有找到你数据范围内的%s：%s。可先用 station_lookup 确认供电所，或去掉该条件后重试。" % (label, name))
    if len(rows) > 1:
        shown = "、".join("%s（%s）" % (r.get("name"), station_name.get(_as_int(r.get("power_id")), "供电所"))
                          for r in rows[:5])
        raise QueryError("“%s”匹配到多个%s：%s。请补充供电所条件，或写全名后重试。" % (name, label, shown))
    return _as_int(rows[0].get("id")) or 0


def _resolve_loss_station(info: dict, name: str) -> dict:
    stations = [x for x in _org_items(info) if x["type"] == "station"]
    return _pick_one(stations, name, "供电所")


def _base_workorder(vo: dict) -> dict:
    status = _as_int(vo.get("workStatus"))
    ptype = _as_int(vo.get("projectType"))
    return {
        "id": _as_int(vo.get("id")),
        "workCode": vo.get("workCode") or None,
        "workName": vo.get("workName") or None,
        "status": status,
        "statusText": _work_status_text(status),
        "company": vo.get("powerCompanyName") or None,
        "county": vo.get("supplyCompanyName") or None,
        "area": vo.get("areaName") or vo.get("powerAreaName") or None,
        "line": vo.get("powerLineName") or None,
        "projectType": ptype,
        "projectTypeText": PROJECT_TYPE_TEXT.get(ptype) if ptype is not None else None,
        "budgetTotal": _num(vo.get("budgetTotal")),
        "currentNode": vo.get("currentNodeName") or None,
        "applicantName": vo.get("applicantName") or None,
        "createTime": _json_value(vo.get("createTime")),
        "updateTime": _json_value(vo.get("updateTime")),
        "source": SOURCE,
    }


def _detail_workorder(vo: dict) -> dict:
    out = _base_workorder(vo)
    flow_status = _as_int(vo.get("flowStatus"))
    out.update({
        "budgetEngineering": _num(vo.get("budgetEngineering")),
        "budgetMaterial": _num(vo.get("budgetMaterial")),
        "planStartTime": _json_value(vo.get("planStartTime")),
        "planEndTime": _json_value(vo.get("planEndTime")),
        "actualStartTime": _json_value(vo.get("actualStartTime")),
        "actualEndTime": _json_value(vo.get("actualEndTime")),
        "flowState": FLOW_STATUS_TEXT.get(flow_status) if flow_status is not None else None,
        "publishedAt": _json_value(vo.get("publishTime")),
    })
    return out


def _approval_item(vo: dict) -> dict:
    task_id = _as_int(vo.get("currentTaskId"))
    task_status = _as_int(vo.get("currentTaskStatus"))
    return {
        "workOrderId": _as_int(vo.get("id")),
        "workCode": vo.get("workCode") or None,
        "workName": vo.get("workName") or None,
        "status": _as_int(vo.get("workStatus")),
        "statusText": _work_status_text(vo.get("workStatus")),
        "company": vo.get("powerCompanyName") or None,
        "county": vo.get("supplyCompanyName") or None,
        "area": vo.get("areaName") or vo.get("powerAreaName") or None,
        "applicantName": vo.get("applicantName") or None,
        "taskId": task_id,
        "taskStatus": task_status,
        "taskStatusText": _task_status_text(task_status),
        "currentNode": vo.get("currentNodeName") or None,
        "budgetTotal": _num(vo.get("budgetTotal")),
        "updatedAt": _json_value(vo.get("updateTime")),
        "source": SOURCE,
    }


def _history_item(task: dict) -> dict:
    status = _as_int(task.get("taskStatus"))
    result = _as_int(task.get("result"))
    result_text = task.get("resultName") or (("通过" if result == 0 else "驳回") if result in (0, 1) else None)
    return {
        "taskId": _as_int(task.get("id")),
        "nodeName": task.get("nodeName") or None,
        "taskStatus": status,
        "taskStatusText": task.get("taskStatusName") or _task_status_text(status),
        "result": result,
        "resultText": result_text,
        "opinion": task.get("opinion") or None,
        "operatorName": task.get("operatorName") or None,
        "approvalRound": _as_int(task.get("approvalRound")),
        "time": _json_value(task.get("createTime")),
        "source": SOURCE,
    }


def _acceptance_item(rec: dict) -> dict:
    result = _as_int(rec.get("result"))
    return {
        "recordId": _as_int(rec.get("id")),
        "nodeName": rec.get("nodeName") or None,
        "result": result,
        "resultText": rec.get("resultName") or (("通过" if result == 0 else "不通过") if result in (0, 1) else None),
        "opinion": rec.get("opinion") or None,
        "operatorName": rec.get("operatorName") or None,
        "approvalRound": _as_int(rec.get("approvalRound")),
        "operatedAt": _json_value(rec.get("operateTime")),
        "source": SOURCE,
    }


def _get_workorder_for_user(auth_header: str, info: dict, order_id: int) -> dict:
    try:
        body = _suizhou_call("workorder.get", {"id": int(order_id)}, auth_header)
    except ApiError as exc:
        msg = str(exc)
        if "工单不存在" in msg or "不存在" in msg:
            raise ApiError("没有找到工单 %s。请确认工单 id，或用 workorder_search 按名称/单位查找。未返回内容。" % order_id) from None
        raise
    data = body.get("data")
    if not isinstance(data, dict):
        raise ApiError("没有找到工单 %s。请确认工单 id，或用 workorder_search 按名称/单位查找。" % order_id)
    allowed, reason = _workorder_scope_decision(info, data)
    if not allowed:
        raise QueryError(reason)
    return data


def _history_for_order(auth_header: str, order_id: int) -> list[dict]:
    body = _suizhou_call("workorder.flowHistory", auth_header=auth_header,
                         path_params={"orderId": int(order_id)})
    data = body.get("data")
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def _acceptance_for_order(auth_header: str, order_id: int) -> list[dict]:
    body = _suizhou_call("workorder.acceptanceList", auth_header=auth_header,
                         path_params={"orderId": int(order_id)})
    data = body.get("data")
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def _latest_of_history(*groups) -> str | None:
    vals: list[Any] = []
    for g in groups:
        if not isinstance(g, list):
            continue
        for x in g:
            if isinstance(x, dict):
                vals.extend([x.get("createTime"), x.get("operateTime"), x.get("updateTime")])
    return _latest_ts(vals)


# ── MCP 服务、工具、资源 ─────────────────────────────────────────────────

WORKORDER_GET_DESC = (
    "按工单 id 查询一张工单的业务摘要（编号、名称、状态+中文、供电所/县公司、台区/线路、项目类型、预算、当前节点、时间等）。"
    "默认只返回摘要，不返回附件、图片、长列表或内部字段。"
    "需要流程记录时传 include=['history']，需要验收记录时传 include=['acceptance']。"
    "流程历史/验收记录在随州按设备归属有限制、当前账号读不到时，结果会标注不可用，摘要仍返回。"
    "只知道名称/单位而不知道 id 时先用 workorder_search；查“待我审批”用 my_approvals；要审批用 workorder_audit。只读，不改变数据。"
)
UPDATE_STATUS_DESC = (
    "登记施工进度：本工具只用于登记施工进度，目标状态只接受 6（施工中）或 7（施工完成待验收），"
    "且只允许 3→6、6→7。"
    "不能把目标改成 3 或 10，不能回退或跳过；同状态会返回“未变更”的说明，不重复写；其他状态一律拒绝。"
    "把工单改成验收完成(10) 不是本工具能做的：验收由独立的验收接口/验收角色办理，助手第一版不开放验收写；"
    "如用户要求改 10，要明确说明这些，不要调用本工具尝试。"
    "写操作，必须由平台让本人确认后才可调用；不改变预算和明细，也不替代审批或验收。"
)
DASHBOARD_DESC = (
    "查询随州年度预算执行看板：可按县公司/供电所查询预算汇总与执行明细（看板返回 children 明细），已按当前用户范围过滤。"
    "可按 year、countyCompanyId（县公司 id）、powerStationId（供电所 id）缩小范围；只看汇总时不要传机构参数。"
    "机构 id 可先用 station_lookup 查。机构和数据范围由随州业务系统按当前登录账号强制校验，范围外会被拒绝。只读。"
)
QUERY_METRIC_DESC = (
    "查询随州业务系统预定义的统计指标。只接受预定义指标和维度，不接受任意查询或任意筛选。"
    "可用指标：wo_count（工单数）、wo_budget_total（工单预算合计，元）、budget_amount_total（预算金额合计，元）、"
    "ai_wo_count（AI 口径工单数）、pending_acceptance_count（待验收工单数）、accepted_count（验收完成工单数）、"
    "rejected_count（已驳回工单数）、budget_allocation_total（县公司预算配置合计，元）。"
    "可按该指标允许的维度（如供电所、县公司）分组查询；period 可用 YYYY 或 YYYY-MM（按年度统计的指标只用 YYYY）；"
    "dims 必须是该指标定义的维度，详见指标目录资源 suizhou://metrics。"
    "数据范围按本人权限限制；如果该指标无法按你的组织范围过滤，会明确拒绝，不返回全量数据。只读。"
)
SEARCH_DESC = (
    "按名称关键词、状态 status（可多选）、项目类型、供电所或县公司、台区、线路、发布年份 publishYear 或创建时间查找工单，"
    "返回分页摘要（默认 10 条，最多 20 条）及 total、hasMore。"
    "可按状态 status 多选；查待验收用 status=['7']。发布年份用 publishYear 筛选（年份口径按创建时间，待业务确认）。"
    "供电所/台区/线路用业务名称，只会在本人数据范围内解析；名称不唯一时会要求写全名。"
    "不知道工单 id 时用本工具；已知 id 用 workorder_get；找“待我审批”用 my_approvals。"
    "名称关键词只匹配工单名称，不按工单编号搜索。不传任何筛选条件时默认查当前年份的第一页。只读。"
)
GET_DESC = WORKORDER_GET_DESC
APPROVALS_DESC = (
    "查看当前登录人名下的待审批工单（我的待办）。只返回本人节点角色匹配、申请人在本人部门子树内、"
    "且尚未分配给具体办理人的当前审批任务；不含已分配给具体人的任务，不按日期筛选，也不是全局待审批列表。"
    "需要审批通过/驳回时，先用本工具取得 workOrderId 和 taskId，再用 workorder_audit（必须本人确认，一次一条）。"
    "可用 workOrderId、workName、taskStatus（0=待处理，1=处理中）过滤；分页默认 10、最多 20。只读。"
)
FLOW_DESC = (
    "查看一张工单的完整流程历史：各审批轮次的节点、任务状态、审批结果、意见、办理人和时间。"
    "用于判断当前节点、是否已审批/驳回，或回答“这张工单走到哪了”。"
    "查本人待审批用 my_approvals；审批用 workorder_audit。只读，不改变数据。"
)
STATION_DESC = (
    "按名称查询当前用户数据范围内的供电所和县公司，返回名称、id 及所属县公司。"
    "用于把“两水供电所/曾都区供电公司”等业务名称解析为 id，或列出本范围内可选的单位。"
    "管理员可查全部；其他人只查本人供电所，或本县公司及下辖供电所；范围外单位不会出现。只读。"
)
LINE_LOSS_DESC = (
    "按供电所名称查询线损率（单位：百分比）。不传 month 时查年度线损率；传 month（1–12）时查该年该月的当月线损率。"
    "year 不传时取该供电所最近有数据的年份；传 month 但 year 不传时，取最近有月度数据的年份。"
    "只查本人供电所，或本人县公司下辖供电所的范围；数据来源为中台推送的供电所汇总，返回数据截止/最近更新时间和数据范围。"
    "查不到、该月未发布或供电所不在范围内时，会如实说明，不编造数值。只读。"
)
AUDIT_DESC = (
    "对一张工单的一条当前待审批任务执行“通过”或“驳回”。一次一条，不批量、不代他人、不自动重试。"
    "调用前请先用 my_approvals 找本人在办的 workOrderId 和 taskId；可用 workorder_get 核对工单当前节点，"
    "用 workorder_flow 查流程历史（受设备归属限制时可能读不到）。"
    "只处理当前节点、当前轮次、待处理或处理中的任务；验收节点不走本工具。"
    "通过、驳回都必须填写审批意见（必填，最多 500 字）；用户未给出审批意见时，先向用户确认，不替用户编造；驳回必须说明原因。"
    "nextAssigneeId 和 nextAssigneeName 仅在明确要把下一节点交给某人时同时提供；不传则下一节点仍为待领取。"
    "没有“能不能批”的预校验接口；当前只能按已读信息做条件判断，最终以提交审批时随州业务系统的校验结果为准。"
    "提交后工具会读回任务/工单状态并返回 readbackOk；回读异常不自动重试。"
    "写操作，必须由平台让本人确认后才可调用；管理员也不能代替他人审批。"
)
AUDIT_TITLE = "审批工单"
UPDATE_TITLE = "登记施工进度"

TOOL_SUMMARY = [
    {"name": "workorder_get", "title": "工单详情", "description": GET_DESC,
     "read_only": True, "destructive": False, "requires_user_login": True,
     "parameters": [{"name": "id", "required": True, "type": "integer"},
                    {"name": "include", "required": False, "type": "array",
                     "enum": ["history", "acceptance"]}]},
    {"name": "workorder_search", "title": "查工单", "description": SEARCH_DESC,
     "read_only": True, "destructive": False, "requires_user_login": True,
     "parameters": [{"name": "keyword", "type": "string"},
                    {"name": "status", "type": "integer[]", "enum": [0, 1, 2, 3, 4, 5, 6, 7, 9, 10]},
                    {"name": "projectType", "type": "integer", "enum": [1, 2]},
                    {"name": "company", "type": "string"}, {"name": "area", "type": "string"},
                    {"name": "line", "type": "string"}, {"name": "publishYear", "type": "integer"},
                    {"name": "createTimeBegin", "type": "string"}, {"name": "createTimeEnd", "type": "string"},
                    {"name": "page", "type": "integer", "default": 1},
                    {"name": "pageSize", "type": "integer", "default": 10, "max": 20}]},
    {"name": "my_approvals", "title": "我的待审批", "description": APPROVALS_DESC,
     "read_only": True, "destructive": False, "requires_user_login": True,
     "parameters": [{"name": "workOrderId", "type": "integer"}, {"name": "workName", "type": "string"},
                    {"name": "taskStatus", "type": "integer", "enum": [0, 1]},
                    {"name": "page", "type": "integer", "default": 1},
                    {"name": "pageSize", "type": "integer", "default": 10, "max": 20}]},
    {"name": "workorder_flow", "title": "工单流程历史", "description": FLOW_DESC,
     "read_only": True, "destructive": False, "requires_user_login": True,
     "parameters": [{"name": "orderId", "required": True, "type": "integer"}]},
    {"name": "station_lookup", "title": "供电所/县公司查询", "description": STATION_DESC,
     "read_only": True, "destructive": False, "requires_user_login": True,
     "parameters": [{"name": "query", "type": "string"},
                    {"name": "kind", "type": "string", "enum": ["station", "county"]}]},
    {"name": "budget_execution_dashboard", "title": "预算执行看板", "description": DASHBOARD_DESC,
     "read_only": True, "destructive": False, "requires_user_login": True,
     "parameters": [{"name": "year", "type": "integer"}, {"name": "countyCompanyId", "type": "integer"},
                    {"name": "powerStationId", "type": "integer"}]},
    {"name": "query_metric", "title": "指标查询", "description": QUERY_METRIC_DESC,
     "read_only": True, "destructive": False, "requires_user_login": True,
     "parameters": [{"name": "metric", "required": True, "type": "string",
                     "enum": ["wo_count", "wo_budget_total", "budget_amount_total", "ai_wo_count",
                              "pending_acceptance_count", "accepted_count", "rejected_count",
                              "budget_allocation_total"]},
                    {"name": "period", "type": "string"}, {"name": "dims", "type": "string[]"}]},
    {"name": "station_line_loss", "title": "供电所线损率", "description": LINE_LOSS_DESC,
     "read_only": True, "destructive": False, "requires_user_login": True,
     "parameters": [{"name": "station", "required": True, "type": "string"},
                    {"name": "year", "type": "integer"}, {"name": "month", "type": "integer", "min": 1, "max": 12}]},
    {"name": "workorder_audit", "title": AUDIT_TITLE, "description": AUDIT_DESC,
     "read_only": False, "destructive": True, "requires_user_login": True,
     "parameters": [{"name": "workOrderId", "required": True, "type": "integer"},
                    {"name": "taskId", "required": True, "type": "integer"},
                    {"name": "decision", "required": True, "type": "string", "enum": ["approve", "reject"]},
                    {"name": "opinion", "required": True, "type": "string"}, {"name": "nextAssigneeId", "type": "integer"},
                    {"name": "nextAssigneeName", "type": "string"}]},
    {"name": "workorder_update_status", "title": UPDATE_TITLE, "description": UPDATE_STATUS_DESC,
     "read_only": False, "destructive": True, "requires_user_login": True,
     "parameters": [{"name": "id", "required": True, "type": "integer"},
                    {"name": "workStatus", "required": True, "type": "integer", "enum": [6, 7]}]},
]

server = MCPServer(
    name="suizhou-mcp",
    title="随州供电业务系统",
    description="随州供电业务系统的业务助手：查工单、待审批、流程、预算、指标与线损，以及经确认的单笔审批和施工进度登记。",
    instructions=(
        "随州供电业务系统。先用 station_lookup 查单位，用 workorder_search 找工单，已知 id 用 workorder_get，"
        "查“待我审批”用 my_approvals，查流程用 workorder_flow；汇总/指标用 budget_execution_dashboard 或 query_metric，"
        "线损用 station_line_loss。所有工具都按当前用户范围返回（管理员全部，其他人本人供电所或县公司；无组织信息拒绝）。"
        "写操作只有 workorder_audit（单笔通过/驳回）和 workorder_update_status（仅施工进度 3→6、6→7），"
        "必须由平台让本人确认后才调用；不批量、不代他人、不自动重试。状态字典、指标口径和业务文档见 suizhou:// 资源。"
    ),
    version="2.0.0",
)


def _order_state(order: dict) -> dict:
    status = _as_int(order.get("workStatus"))
    flow = _as_int(order.get("flowStatus"))
    return {"status": status, "statusText": _work_status_text(status),
            "flowState": FLOW_STATUS_TEXT.get(flow) if flow is not None else None,
            "currentNode": order.get("currentNodeName") or None}


def _task_state(task: dict | None) -> dict | None:
    if not isinstance(task, dict):
        return None
    status = _as_int(task.get("taskStatus"))
    result = _as_int(task.get("result"))
    return {"taskStatus": status, "taskStatusText": task.get("taskStatusName") or _task_status_text(status),
            "result": result,
            "resultText": task.get("resultName") or (("通过" if result == 0 else "驳回") if result in (0, 1) else None)}


def _bad_page(page: int, page_size: int) -> None:
    if int(page) < 1:
        raise ToolError("page 必须是大于等于 1 的整数。")
    if int(page_size) < 1 or int(page_size) > MAX_PAGE_SIZE:
        raise ToolError("pageSize 必须是 1–%d 之间的整数（默认 %d）。" % (MAX_PAGE_SIZE, DEFAULT_PAGE_SIZE))


@server.tool(name="workorder_get", title="工单详情", description=GET_DESC,
             annotations=ToolAnnotations(title="工单详情", readOnlyHint=True, destructiveHint=False,
                                         idempotentHint=True, openWorldHint=False))
def workorder_get(
        ctx: Context,
        id: Annotated[int, Field(description="工单 id（正整数）")],
        include: Annotated[list[Literal["history", "acceptance"]] | None,
                           Field(description="可选附加内容：history=流程历史，acceptance=验收记录；可多选，默认不返回。")] = None,
) -> dict:
    try:
        if int(id) <= 0:
            raise ToolError("工单 id 必须是正整数。")
        auth = _bearer(ctx)
        info = require_login(auth)
        scope = _scope_from_login(info)
        order = _get_workorder_for_user(auth, info, int(id))
        result: dict = {"workorder": _detail_workorder(order)}
        wanted = {str(x) for x in (include or [])}
        latest_parts: list[Any] = [order.get("updateTime"), order.get("createTime")]
        if "history" in wanted:
            try:
                history = _history_for_order(auth, int(id))
            except ApiError as exc:
                if not _api_permission_denied(exc):
                    raise
                result["historyUnavailable"] = "当前账号可查看该工单摘要，但随州按设备归属范围未允许读取它的流程记录；未返回流程历史。"
            else:
                result["history"] = [_history_item(x) for x in history]
                latest_parts.extend(x.get("createTime") for x in history)
        if "acceptance" in wanted:
            try:
                acceptance = _acceptance_for_order(auth, int(id))
            except ApiError as exc:
                if not _api_permission_denied(exc):
                    raise
                result["acceptanceUnavailable"] = "当前账号可查看该工单摘要，但随州按设备归属范围未允许读取它的验收记录；未返回验收记录。"
            else:
                result["acceptance"] = [_acceptance_item(x) for x in acceptance]
                latest_parts.extend(x.get("operateTime") for x in acceptance)
        _attach_meta(result, scope, _latest_ts(latest_parts))
        return result
    except ToolError:
        raise
    except (LoginRequired, ApiError, QueryError, DataError) as exc:
        raise ToolError(_tool_message(exc)) from None
    except Exception:  # noqa: BLE001
        raise ToolError("处理失败，请稍后重试（本次未改数据）。") from None


@server.tool(name="workorder_search", title="查工单", description=SEARCH_DESC,
             annotations=ToolAnnotations(title="查工单", readOnlyHint=True, destructiveHint=False,
                                         idempotentHint=True, openWorldHint=False))
def workorder_search(
        ctx: Context,
        keyword: Annotated[str | None, Field(description="工单名称关键词（不是工单编号）；可选。")] = None,
        status: Annotated[list[Literal[0, 1, 2, 3, 4, 5, 6, 7, 9, 10]] | None,
                          Field(description="工单状态，可多选：0=草稿，1=提交审核，2=审核中，3=审核通过待施工，4=已驳回，5=已取消，6=施工中，7=施工完成待验收，9=已修改待重新提交，10=验收完成。")] = None,
        projectType: Annotated[Literal[1, 2] | None, Field(description="项目类型：1=项目申报，2=缺陷治理；可选。")] = None,
        company: Annotated[str | None, Field(description="供电所或县公司名称（如“两水供电所”“曾都区供电公司”）；只匹配本人范围内的单位。")] = None,
        area: Annotated[str | None, Field(description="台区名称（如“黄寨4#公变”）；可选。")] = None,
        line: Annotated[str | None, Field(description="线路名称（如“10kV蒋75帝明世家线”）；可选。")] = None,
        publishYear: Annotated[int | None, Field(description="发布年份（按工单创建时间，年份口径待业务确认），例如 2026；可选。")] = None,
        createTimeBegin: Annotated[str | None, Field(description="创建日期起（YYYY-MM-DD，含当日）；可选。")] = None,
        createTimeEnd: Annotated[str | None, Field(description="创建日期止（YYYY-MM-DD，含当日）；可选。")] = None,
        page: Annotated[int, Field(description="页码，默认 1。")] = 1,
        pageSize: Annotated[int, Field(description="每页条数，默认 10，最多 20。")] = DEFAULT_PAGE_SIZE,
) -> dict:
    try:
        _bad_page(int(page), int(pageSize))
        auth = _bearer(ctx)
        info = require_login(auth)
        scope = _scope_from_login(info)
        body: dict[str, Any] = {"pageNum": int(page), "pageSize": int(pageSize)}
        keyword_s = str(keyword or "").strip()
        if keyword_s:
            if len(keyword_s) > 200:
                raise ToolError("keyword 太长（最多 200 个字符）。")
            body["workName"] = keyword_s
        statuses = [int(x) for x in (status or [])]
        if statuses:
            body["workStatus"] = sorted(set(statuses))
        if projectType is not None:
            if int(projectType) not in PROJECT_TYPE_TEXT:
                raise ToolError("projectType 只能是 1（项目申报）或 2（缺陷治理）。")
            body["projectType"] = int(projectType)
        publish_year = int(publishYear) if publishYear is not None else None
        if publish_year is not None:
            if publish_year < 1900 or publish_year > 2100:
                raise ToolError("publishYear 必须是 1900–2100 之间的年份，例如 2026。")
            body["publishYear"] = publish_year
        dates: dict[str, str] = {}
        for key, label in (("createTimeBegin", "createTimeBegin"), ("createTimeEnd", "createTimeEnd")):
            val = {"createTimeBegin": createTimeBegin, "createTimeEnd": createTimeEnd}[key]
            s = str(val or "").strip()
            if s:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
                    raise ToolError("%s 格式应为 YYYY-MM-DD，例如 2026-01-31。未查询。" % label)
                try:
                    datetime.strptime(s, "%Y-%m-%d")
                except ValueError:
                    raise ToolError("%s 不是有效日期：%s。格式应为 YYYY-MM-DD。未查询。" % (label, s)) from None
                dates[key] = s
                body[key] = s
        if "createTimeBegin" in dates and "createTimeEnd" in dates and dates["createTimeBegin"] > dates["createTimeEnd"]:
            raise ToolError("createTimeBegin 不能晚于 createTimeEnd。未查询。")

        company_s = str(company or "").strip()
        area_s = str(area or "").strip()
        line_s = str(line or "").strip()
        for label, val in (("company", company_s), ("area", area_s), ("line", line_s)):
            if len(val) > 150:
                raise ToolError("%s 太长（最多 150 个字符）。" % label)
        restrict_station_ids: set[int] | None = None
        if company_s:
            item = _resolve_company(info, company_s)
            if item["type"] == "station":
                body["powerCompanyId"] = int(item["id"])
                restrict_station_ids = {int(item["id"])}
            else:
                body["powerSupplyCompanyId"] = int(item["id"])
                restrict_station_ids = {int(x["id"]) for x in _org_items(info)
                                        if x["type"] == "station" and x.get("countyId") == int(item["id"])}
        if area_s:
            body["powerAreaId"] = _resolve_asset(info, area_s, "area", restrict_station_ids)
        if line_s:
            body["powerLineId"] = _resolve_asset(info, line_s, "line", restrict_station_ids)

        has_filter = any([keyword_s, statuses, projectType is not None, company_s, area_s, line_s,
                          publish_year is not None, dates])
        defaulted_year = False
        if not has_filter:
            body["publishYear"] = datetime.now(TZ).year
            defaulted_year = True

        payload = _suizhou_call("workorder.pageQuery", auth_header=auth, body=body)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        raw_items = data.get("list") if isinstance(data.get("list"), list) else []
        items = [_base_workorder(x) for x in raw_items if isinstance(x, dict)]
        total = _as_int(data.get("total"))
        total = total if total is not None else len(items)
        result: dict[str, Any] = {
            "items": items,
            "total": total,
            "page": int(page),
            "pageSize": int(pageSize),
            "hasMore": int(page) * int(pageSize) < total,
        }
        if defaulted_year:
            result["note"] = "未提供筛选条件，默认查询 %d 年的第一页；可用 year、状态、单位等条件缩小或跨年查询。" % body["publishYear"]
        if not items:
            result["message"] = "没有符合条件的工单。可以放宽条件后重试。"
        latest = _latest_ts([x.get("updateTime") for x in raw_items] + [x.get("createTime") for x in raw_items])
        _attach_meta(result, scope, latest)
        return result
    except ToolError:
        raise
    except (LoginRequired, ApiError, QueryError, DataError) as exc:
        raise ToolError(_tool_message(exc)) from None
    except Exception:  # noqa: BLE001
        raise ToolError("处理失败，请稍后重试（本次未改数据）。") from None


@server.tool(name="my_approvals", title="我的待审批", description=APPROVALS_DESC,
             annotations=ToolAnnotations(title="我的待审批", readOnlyHint=True, destructiveHint=False,
                                         idempotentHint=True, openWorldHint=False))
def my_approvals(
        ctx: Context,
        workOrderId: Annotated[int | None, Field(description="按工单 id 过滤；可选。")] = None,
        workName: Annotated[str | None, Field(description="按工单名称关键词过滤；可选。")] = None,
        taskStatus: Annotated[Literal[0, 1] | None, Field(description="任务状态：0=待处理，1=处理中；可选。")] = None,
        page: Annotated[int, Field(description="页码，默认 1。")] = 1,
        pageSize: Annotated[int, Field(description="每页条数，默认 10，最多 20。")] = DEFAULT_PAGE_SIZE,
) -> dict:
    try:
        _bad_page(int(page), int(pageSize))
        auth = _bearer(ctx)
        info = require_login(auth)
        scope = _scope_from_login(info)
        body: dict[str, Any] = {"pageNum": int(page), "pageSize": int(pageSize)}
        if workOrderId is not None:
            if int(workOrderId) <= 0:
                raise ToolError("workOrderId 必须是正整数。")
            body["workOrderId"] = int(workOrderId)
        name = str(workName or "").strip()
        if name:
            if len(name) > 200:
                raise ToolError("workName 太长（最多 200 个字符）。")
            body["workName"] = name
        if taskStatus is not None:
            body["taskStatus"] = int(taskStatus)
        raw_items, total = _my_todo_raw(auth, body)
        items = [_approval_item(x) for x in raw_items]
        total = total if total is not None else len(items)
        result: dict[str, Any] = {
            "items": items,
            "total": total,
            "page": int(page),
            "pageSize": int(pageSize),
            "hasMore": int(page) * int(pageSize) < total,
            "note": "只返回本人角色/申请人部门子树内、未分配的当前待办；不含已分配任务；不按日期筛选；不是全局待审批列表。",
        }
        if not items:
            result["message"] = "当前没有符合条件的待审批任务。"
        latest = _latest_ts([x.get("updateTime") for x in raw_items] + [x.get("createTime") for x in raw_items])
        _attach_meta(result, scope, latest)
        return result
    except ToolError:
        raise
    except (LoginRequired, ApiError, QueryError, DataError) as exc:
        raise ToolError(_tool_message(exc)) from None
    except Exception:  # noqa: BLE001
        raise ToolError("处理失败，请稍后重试（本次未改数据）。") from None


@server.tool(name="workorder_flow", title="工单流程历史", description=FLOW_DESC,
             annotations=ToolAnnotations(title="工单流程历史", readOnlyHint=True, destructiveHint=False,
                                         idempotentHint=True, openWorldHint=False))
def workorder_flow(
        ctx: Context,
        orderId: Annotated[int, Field(description="工单 id（正整数）")],
) -> dict:
    try:
        if int(orderId) <= 0:
            raise ToolError("orderId 必须是正整数。")
        auth = _bearer(ctx)
        info = require_login(auth)
        scope = _scope_from_login(info)
        order = _get_workorder_for_user(auth, info, int(orderId))
        try:
            history = _history_for_order(auth, int(orderId))
        except ApiError as exc:
            if _api_permission_denied(exc):
                raise ToolError("流程历史读取受限：当前账号可以查看该工单摘要，但随州按设备归属范围未允许读取它的流程记录；未返回流程数据。"
                                "可核对设备归属或使用范围更宽的账号。") from None
            raise
        result: dict[str, Any] = {
            "workOrderId": int(orderId),
            "workorder": _base_workorder(order),
            "items": [_history_item(x) for x in history],
            "total": len(history),
        }
        if not history:
            result["message"] = "这张工单暂无流程任务记录。"
        latest_parts: list[Any] = [order.get("updateTime"), order.get("createTime")]
        latest_parts.extend(x.get("createTime") for x in history)
        _attach_meta(result, scope, _latest_ts(latest_parts))
        return result
    except ToolError:
        raise
    except (LoginRequired, ApiError, QueryError, DataError) as exc:
        raise ToolError(_tool_message(exc)) from None
    except Exception:  # noqa: BLE001
        raise ToolError("处理失败，请稍后重试（本次未改数据）。") from None


@server.tool(name="station_lookup", title="供电所/县公司查询", description=STATION_DESC,
             annotations=ToolAnnotations(title="供电所/县公司查询", readOnlyHint=True, destructiveHint=False,
                                         idempotentHint=True, openWorldHint=False))
def station_lookup(
        ctx: Context,
        query: Annotated[str | None, Field(description="名称关键词（如“两水”“曾都”）；不传时列出本人范围内的全部单位。")] = None,
        kind: Annotated[Literal["station", "county"] | None, Field(description="只查供电所（station）或只查县公司（county）；可选。")] = None,
) -> dict:
    try:
        auth = _bearer(ctx)
        info = require_login(auth)
        scope = _scope_from_login(info)
        items = _org_items(info)
        if kind == "station":
            items = [x for x in items if x["type"] == "station"]
        elif kind == "county":
            items = [x for x in items if x["type"] == "county"]
        q = str(query or "").strip().casefold()
        if q:
            items = [x for x in items if q in x["name"].casefold()]
        out = []
        for x in items[:100]:
            y = {"type": "station" if x["type"] == "station" else "county",
                 "id": x["id"], "name": x["name"], "source": SOURCE}
            if x["type"] == "station":
                y["countyId"] = x.get("countyId")
                y["countyName"] = x.get("countyName")
            out.append(y)
        result: dict[str, Any] = {"items": out, "total": len(items), "truncated": len(items) > 100}
        if not out:
            result["message"] = "在本人数据范围内没有找到匹配的供电所/县公司。请检查名称或换一个关键词。"
        _attach_meta(result, scope, None)
        return result
    except ToolError:
        raise
    except (LoginRequired, ApiError, QueryError, DataError) as exc:
        raise ToolError(_tool_message(exc)) from None
    except Exception:  # noqa: BLE001
        raise ToolError("处理失败，请稍后重试（本次未改数据）。") from None


@server.tool(name="budget_execution_dashboard", title="预算执行看板", description=DASHBOARD_DESC,
             annotations=ToolAnnotations(title="预算执行看板", readOnlyHint=True, destructiveHint=False,
                                         idempotentHint=True, openWorldHint=False))
def budget_execution_dashboard(
        ctx: Context,
        year: Annotated[int | None, Field(description="年度，如 2026；可选。")] = None,
        countyCompanyId: Annotated[int | None, Field(description="县公司 id（可先用 station_lookup 查）；可选。")] = None,
        powerStationId: Annotated[int | None, Field(description="供电所 id（可先用 station_lookup 查）；可选。")] = None,
) -> dict:
    try:
        auth = _bearer(ctx)
        info = require_login(auth)
        scope = _scope_from_login(info)
        params: dict[str, Any] = {}
        if year is not None:
            if int(year) < 1900 or int(year) > 2100:
                raise ToolError("year 必须是 1900–2100 之间的整数，例如 2026。")
            params["year"] = int(year)
        for name, val in (("countyCompanyId", countyCompanyId), ("powerStationId", powerStationId)):
            if val is not None:
                if int(val) <= 0:
                    raise ToolError("%s 必须是正整数（可先用 station_lookup 查机构 id）。" % name)
                params[name] = int(val)
        payload = _suizhou_call("budgetExecution.dashboard", params, auth)
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ApiError("预算看板暂时没有数据。请稍后重试。")
        children = data.get("children") if isinstance(data.get("children"), list) else []
        shown = children[:MAX_PAGE_SIZE]
        result: dict[str, Any] = {
            "year": data.get("year", year),
            "summary": data.get("summary"),
            "children": shown,
            "childrenTotal": len(children),
            "hasMore": len(children) > len(shown),
        }
        if len(children) > len(shown):
            result["note"] = "明细较多，只显示前 %d 项；请用县公司/供电所参数缩小范围。" % len(shown)
        _attach_meta(result, scope, None)
        return result
    except ToolError:
        raise
    except (LoginRequired, ApiError, QueryError, DataError) as exc:
        raise ToolError(_tool_message(exc)) from None
    except Exception:  # noqa: BLE001
        raise ToolError("处理失败，请稍后重试（本次未改数据）。") from None


@server.tool(name="query_metric", title="指标查询", description=QUERY_METRIC_DESC,
             annotations=ToolAnnotations(title="指标查询", readOnlyHint=True, destructiveHint=False,
                                         idempotentHint=True, openWorldHint=False))
def query_metric(
        ctx: Context,
        metric: Annotated[str, Field(description="指标编码；可用值见枚举。", json_schema_extra={"enum": ["wo_count", "wo_budget_total", "budget_amount_total", "ai_wo_count", "pending_acceptance_count", "accepted_count", "rejected_count", "budget_allocation_total"]})],
        period: Annotated[str | None, Field(description="统计周期：YYYY 或 YYYY-MM；按年度统计的指标只支持 YYYY；可选。")] = None,
        dims: Annotated[list[str] | None, Field(description="分组维度（可选，必须是该指标定义的维度，见 suizhou://metrics）。")] = None,
) -> dict:
    try:
        return run_metric_query(str(metric), period=period, dims=dims, auth_header=_bearer(ctx))
    except ToolError:
        raise
    except (LoginRequired, ApiError, QueryError, DataError) as exc:
        raise ToolError(_tool_message(exc)) from None
    except Exception:  # noqa: BLE001
        raise ToolError("处理失败，请稍后重试（本次未改数据）。") from None


@server.tool(name="station_line_loss", title="供电所线损率", description=LINE_LOSS_DESC,
             annotations=ToolAnnotations(title="供电所线损率", readOnlyHint=True, destructiveHint=False,
                                         idempotentHint=True, openWorldHint=False))
def station_line_loss(
        ctx: Context,
        station: Annotated[str, Field(description="供电所名称（如“两水供电所”）；可用 station_lookup 查。")],
        year: Annotated[int | None, Field(description="年份，例如 2026；不传时取最近有数据的年份。")] = None,
        month: Annotated[int | None, Field(description="月份 1–12；传了查当月线损率，不传查年度线损率；可选。")] = None,
) -> dict:
    try:
        name = str(station or "").strip()
        if not name:
            raise ToolError("station 不能为空。请提供供电所名称，可先用 station_lookup 查询。")
        if len(name) > 200:
            raise ToolError("station 太长（最多 200 个字符）。")
        if year is not None and (int(year) < 1900 or int(year) > 2100):
            raise ToolError("year 必须是 1900–2100 之间的整数，例如 2026。")
        if month is not None and (int(month) < 1 or int(month) > 12):
            raise ToolError("month 必须是 1–12 之间的整数。")
        auth = _bearer(ctx)
        info = require_login(auth)
        scope = _scope_from_login(info)
        item = _resolve_loss_station(info, name)
        sname = item["name"]
        station_info = {"name": sname, "county": item.get("countyName")}
        source = "随州中台推送供电所汇总"
        month_n = int(month) if month is not None else None
        if month_n is not None:
            if year is None:
                rows = _mysql_query(
                    "db_dlj",
                    "SELECT MAX(LEFT(stat_month, 4)) AS v FROM dlj_data.t_power_push_station_month_summary "
                    "WHERE deleted_flag = 0 AND summary_type = 'currentMonth' AND station_name = %s", (sname,))
                yr = _as_int(rows[0].get("v")) if rows and rows[0].get("v") is not None else None
                if yr is None:
                    result: dict[str, Any] = {
                        "found": False, "station": station_info,
                        "period": {"year": None, "month": month_n, "type": "month"},
                        "value": None, "unit": "%", "valueText": None,
                        "message": "该供电所暂无月度线损数据。请确认供电所名称，或改用年度查询。",
                    }
                    _attach_meta(result, scope, None, source=source)
                    return result
            else:
                yr = int(year)
            mon = "%04d%02d" % (yr, month_n)
            rows = _mysql_query(
                "db_dlj",
                "SELECT stat_month, month_loss_rate, sales_volume, update_time, create_time "
                "FROM dlj_data.t_power_push_station_month_summary "
                "WHERE deleted_flag = 0 AND station_name = %s AND stat_month = %s AND summary_type = 'currentMonth' "
                "ORDER BY update_time DESC, id DESC LIMIT 1", (sname, mon))
            row = rows[0] if rows else None
            value = _json_value(row.get("month_loss_rate")) if row else None
            period = {"year": yr, "month": month_n, "type": "month"}
            if row is None or value is None:
                latest_rows = _mysql_query(
                    "db_dlj",
                    "SELECT MAX(stat_month) AS v FROM dlj_data.t_power_push_station_month_summary "
                    "WHERE deleted_flag = 0 AND station_name = %s AND summary_type = 'currentMonth' "
                    "AND month_loss_rate IS NOT NULL", (sname,))
                latest_month = (latest_rows[0].get("v") if latest_rows else None) or None
                msg = "该供电所 %d 年 %d 月的月度线损率尚未发布，暂无数据。" % (yr, month_n)
                if latest_month:
                    lm = str(latest_month)
                    msg += "最近可用月份为 %s 年 %s 月。" % (lm[:4], lm[4:6])
                result = {"found": False, "station": station_info, "period": period,
                          "value": None, "unit": "%", "valueText": None, "message": msg}
                if latest_month:
                    result["latestAvailableMonth"] = "%s-%s" % (str(latest_month)[:4], str(latest_month)[4:6])
                _attach_meta(result, scope, None, source=source)
                return result
            sales = _json_value(row.get("sales_volume")) if row else None
            latest = _latest_ts([row.get("update_time") if row else None, row.get("create_time") if row else None])
            result = {"found": True, "station": station_info, "period": period,
                      "value": value, "unit": "%", "valueText": "%s%%" % _fmt_num(value),
                      "salesVolume": sales, "salesVolumeUnit": "kWh" if sales is not None else None}
            _attach_meta(result, scope, latest, source=source)
            return result
        # 年度
        if year is None:
            rows = _mysql_query(
                "db_dlj",
                "SELECT MAX(stat_year) AS v FROM dlj_data.t_power_push_station_year_summary "
                "WHERE deleted_flag = 0 AND station_name = %s AND loss_rate IS NOT NULL", (sname,))
            yr = _as_int(rows[0].get("v")) if rows and rows[0].get("v") is not None else None
            if yr is None:
                result = {"found": False, "station": station_info,
                          "period": {"year": None, "month": None, "type": "year"},
                          "value": None, "unit": "%", "valueText": None,
                          "message": "该供电所暂无年度线损数据。请确认供电所名称，或换一个年份。"}
                _attach_meta(result, scope, None, source=source)
                return result
        else:
            yr = int(year)
        rows = _mysql_query(
            "db_dlj",
            "SELECT stat_year, loss_rate, sales_volume, update_time, create_time "
            "FROM dlj_data.t_power_push_station_year_summary "
            "WHERE deleted_flag = 0 AND station_name = %s AND stat_year = %s "
            "ORDER BY update_time DESC, id DESC LIMIT 1", (sname, str(yr)))
        row = rows[0] if rows else None
        value = _json_value(row.get("loss_rate")) if row else None
        period = {"year": yr, "month": None, "type": "year"}
        if row is None or value is None:
            latest_rows = _mysql_query(
                "db_dlj",
                "SELECT MAX(stat_year) AS v FROM dlj_data.t_power_push_station_year_summary "
                "WHERE deleted_flag = 0 AND station_name = %s AND loss_rate IS NOT NULL", (sname,))
            latest_year = (latest_rows[0].get("v") if latest_rows else None) or None
            msg = "该供电所 %d 年的年度线损率暂无数据。" % yr
            if latest_year:
                msg += "最近可用年份为 %s 年。" % str(latest_year)
            result = {"found": False, "station": station_info, "period": period,
                      "value": None, "unit": "%", "valueText": None, "message": msg}
            if latest_year:
                result["latestAvailableYear"] = _as_int(latest_year)
            _attach_meta(result, scope, None, source=source)
            return result
        sales = _json_value(row.get("sales_volume")) if row else None
        latest = _latest_ts([row.get("update_time") if row else None, row.get("create_time") if row else None])
        result = {"found": True, "station": station_info, "period": period,
                  "value": value, "unit": "%", "valueText": "%s%%" % _fmt_num(value),
                  "salesVolume": sales, "salesVolumeUnit": "kWh" if sales is not None else None}
        _attach_meta(result, scope, latest, source=source)
        return result
    except ToolError:
        raise
    except (LoginRequired, ApiError, QueryError, DataError) as exc:
        raise ToolError(_tool_message(exc)) from None
    except Exception:  # noqa: BLE001
        raise ToolError("处理失败，请稍后重试（本次未改数据）。") from None


@server.tool(name="workorder_audit", title=AUDIT_TITLE, description=AUDIT_DESC,
             annotations=ToolAnnotations(title=AUDIT_TITLE, readOnlyHint=False, destructiveHint=True,
                                         idempotentHint=False, openWorldHint=False))
def workorder_audit(
        ctx: Context,
        workOrderId: Annotated[int, Field(description="工单编号")],
        taskId: Annotated[int, Field(description="当前审批任务编号")],
        decision: Annotated[str, Field(description="审批决定", json_schema_extra={"enum": ["approve", "reject"], "enumDescriptions": ["通过", "驳回"]})],
        opinion: Annotated[str, Field(description="审批意见")],
        nextAssigneeId: Annotated[int | None, Field(description="下一节点办理人编号")] = None,
        nextAssigneeName: Annotated[str | None, Field(description="下一节点办理人姓名")] = None,
) -> dict:
    try:
        if int(workOrderId) <= 0 or int(taskId) <= 0:
            raise ToolError("workOrderId 和 taskId 都必须是正整数。未修改任何数据。")
        if decision not in ("approve", "reject"):
            raise ToolError("decision 只能是 approve（通过）或 reject（驳回）。未修改任何数据。")
        opinion_s = str(opinion or "").strip()
        if not opinion_s or len(opinion_s) > 500:
            raise ToolError("审批意见必填，请先向用户确认意见；未修改任何数据。")
        if (nextAssigneeId is None) != (nextAssigneeName is None):
            raise ToolError("nextAssigneeId 和 nextAssigneeName 要么同时提供，要么都不提供。未修改任何数据。")
        next_name: str | None = None
        next_id: int | None = None
        if nextAssigneeId is not None:
            if int(nextAssigneeId) <= 0:
                raise ToolError("nextAssigneeId 必须是正整数。未修改任何数据。")
            next_id = int(nextAssigneeId)
            next_name = str(nextAssigneeName or "").strip()
            if not next_name:
                raise ToolError("nextAssigneeName 不能为空；必须与 nextAssigneeId 同时提供。未修改任何数据。")
            if len(next_name) > 50:
                raise ToolError("nextAssigneeName 太长（最多 50 个字符）。未修改任何数据。")

        auth = _bearer(ctx)
        info = require_login(auth)
        scope = _scope_from_login(info)
        order = _get_workorder_for_user(auth, info, int(workOrderId))
        flow_now = _as_int(order.get("flowStatus"))
        node_now = str(order.get("currentNodeCode") or "")
        if flow_now != 1:
            raise ToolError("该工单流程不在进行中，不能审批。请先用 workorder_get 确认工单当前状态；未修改任何数据。")
        if node_now in ACCEPTANCE_NODES:
            raise ToolError("该工单当前是验收节点，不能走普通审批。验收不在本工具范围；未修改任何数据。")
        before_order = _order_state(order)
        employee_id = _as_int(info.get("employeeId"))

        history: list[dict] | None = None
        history_denied = False
        try:
            history = _history_for_order(auth, int(workOrderId))
        except ApiError as exc:
            if not _api_permission_denied(exc):
                raise
            history_denied = True

        task: dict | None = None
        todo_item: dict | None = None
        if not history_denied and history is not None:
            task = next((x for x in history if _as_int(x.get("id")) == int(taskId)), None)
            if not isinstance(task, dict):
                raise ToolError("工单 %s 下没有找到审批任务 %s。请先用 my_approvals 获取当前待办，再重试；未修改任何数据。"
                                % (workOrderId, taskId))
            task_status = _as_int(task.get("taskStatus"))
            if task_status not in (0, 1):
                raise ToolError("该审批任务当前状态为“%s”，不能重复审批。请先用 my_approvals 查看最新待办；未修改任何数据。"
                                % (_task_status_text(task_status) or "未知"))
            if _as_int(task.get("approvalRound")) != _as_int(order.get("approvalRound")):
                raise ToolError("该审批任务不是工单当前审批轮次（可能已过期或被重新提交覆盖）。请用 my_approvals 获取最新任务；未修改任何数据。")
            node_code = str(task.get("nodeCode") or "")
            if node_code in ACCEPTANCE_NODES:
                raise ToolError("该任务属于验收节点，不能通过普通审批处理；验收不在本工具范围。未修改任何数据。")
            if node_code != node_now:
                raise ToolError("该审批任务不是工单当前待处理节点。请先用 my_approvals 获取最新任务；未修改任何数据。")
            operator_id = _as_int(task.get("operatorId"))
            if operator_id is not None and employee_id is not None and operator_id != employee_id:
                raise ToolError("该审批任务已分配给其他办理人，不能用当前账号处理。未修改任何数据。")
            before_task = _task_state(task)
        else:
            # 流程历史对非全市账号有额外的设备归属限制；此时用“我的待办”确认
            # 这个任务确实是当前账号名下、未分配、当前轮次的待办。
            raw_items, _ = _my_todo_raw(auth, {"workOrderId": int(workOrderId), "pageNum": 1,
                                               "pageSize": MAX_PAGE_SIZE})
            todo_item = next((x for x in raw_items if _as_int(x.get("currentTaskId")) == int(taskId)), None)
            if not isinstance(todo_item, dict):
                raise ToolError("当前任务不在你的待办范围内，或无法确认任务归属（流程历史读取受限）。"
                                "请先用 my_approvals 获取当前待办；未修改任何数据。")
            task_status = _as_int(todo_item.get("currentTaskStatus"))
            if task_status not in (0, 1):
                raise ToolError("该审批任务当前状态不是待处理/处理中。请先用 my_approvals 查看最新待办；未修改任何数据。")
            before_task = {"taskStatus": task_status,
                           "taskStatusText": _task_status_text(task_status),
                           "assigneeName": todo_item.get("currentTaskAssigneeName") or None,
                           "source": SOURCE}

        payload: dict[str, Any] = {"workOrderId": int(workOrderId), "taskId": int(taskId),
                                   "result": 0 if decision == "approve" else 1}
        if opinion_s:
            payload["opinion"] = opinion_s
        if next_id is not None:
            payload["nextAssigneeId"] = next_id
            payload["nextAssigneeName"] = next_name
        _suizhou_call("workorder.multiLevelAudit", auth_header=auth, body=payload)

        order_after = None
        history_after: list[dict] | None = None
        readback_error = None
        try:
            order_after = _get_workorder_for_user(auth, info, int(workOrderId))
        except (ApiError, QueryError) as exc:
            readback_error = _tool_message(exc)
        if isinstance(order_after, dict):
            try:
                history_after = _history_for_order(auth, int(workOrderId))
            except ApiError:
                history_after = None
        task_after = next((x for x in (history_after or []) if _as_int(x.get("id")) == int(taskId)), None)
        after_task = _task_state(task_after)
        readback_ok = False
        if isinstance(order_after, dict):
            after_flow = _as_int(order_after.get("flowStatus"))
            after_node = str(order_after.get("currentNodeCode") or "")
            if decision == "reject":
                readback_ok = _as_int(order_after.get("workStatus")) == 4 and after_flow == 3
            else:
                readback_ok = (after_flow == 2) or (after_node != node_now)
            if history_after is not None and task_after is None:
                readback_ok = False
            if history_after is not None and task_after is not None:
                if decision == "reject":
                    readback_ok = (readback_ok and _as_int(task_after.get("taskStatus")) == 3 and
                                   _as_int(task_after.get("result")) == 1)
                else:
                    readback_ok = (readback_ok and _as_int(task_after.get("taskStatus")) == 2 and
                                   _as_int(task_after.get("result")) == 0)
        latest_parts: list[Any] = [order.get("updateTime"), order.get("createTime")]
        if isinstance(order_after, dict):
            latest_parts.extend([order_after.get("updateTime"), order_after.get("createTime")])
        latest_parts.extend(x.get("createTime") for x in (history_after or []))
        result: dict[str, Any] = {
            "changed": True,
            "decision": decision,
            "workOrderId": int(workOrderId),
            "taskId": int(taskId),
            "opinion": opinion_s or None,
            "nextAssigneeId": next_id,
            "nextAssigneeName": next_name,
            "before": {"workOrder": before_order, "task": before_task},
            "after": {"workOrder": _order_state(order_after) if isinstance(order_after, dict) else None,
                      "task": after_task},
            "readbackOk": readback_ok,
        }
        if readback_error:
            result["message"] = "审批已提交，但回读时遇到问题：%s 请稍后手工核对；本次不自动重试。" % readback_error
        elif not readback_ok:
            result["message"] = "审批已提交，但回读结果与预期不完全一致。请稍后手工核对（不要自动重试）。"
        _attach_meta(result, scope, _latest_ts(latest_parts))
        return result
    except ToolError:
        raise
    except (LoginRequired, ApiError, QueryError, DataError) as exc:
        raise ToolError(_tool_message(exc)) from None
    except Exception:  # noqa: BLE001
        raise ToolError("处理失败，请稍后重试（本次未改数据）。") from None


@server.tool(name="workorder_update_status", title=UPDATE_TITLE, description=UPDATE_STATUS_DESC,
             annotations=ToolAnnotations(title=UPDATE_TITLE, readOnlyHint=False, destructiveHint=True,
                                         idempotentHint=False, openWorldHint=False))
def workorder_update_status(
        ctx: Context,
        id: Annotated[int, Field(description="工单 id（正整数）")],
        workStatus: Annotated[int, Field(description="目标状态：6=施工中（仅当前为 3 时），7=施工完成待验收（仅当前为 6 时）；本工具只用于登记施工进度（3→6、6→7），不能改成 3 或 10，不能回退或跳过。", json_schema_extra={"enum": [6, 7]})],
) -> dict:
    try:
        if int(id) <= 0:
            raise ToolError("工单 id 必须是正整数。未修改任何数据。")
        target = int(workStatus)
        if target not in (6, 7):
            if target == 10:
                raise ToolError("不能把工单改成验收完成(10)：本工具只用于登记施工进度 3→6、6→7；"
                                "验收由独立的验收接口/验收角色办理，助手第一版不开放验收写。未修改任何数据。")
            raise ToolError("workStatus 只能是 6（施工中）或 7（施工完成待验收）；"
                            "不能把目标改成 3 或 10，不能回退或跳过。未修改任何数据。")
        auth = _bearer(ctx)
        info = require_login(auth)
        scope = _scope_from_login(info)
        order = _get_workorder_for_user(auth, info, int(id))
        current = _as_int(order.get("workStatus"))
        before = _order_state(order)
        if current == target:
            result: dict[str, Any] = {
                "changed": False, "before": {"workOrder": before}, "after": {"workOrder": before},
                "readbackOk": True,
                "message": "当前已是“%s”，无需修改。未调用修改。" % (_work_status_text(target) or target),
            }
            _attach_meta(result, scope, _latest_ts([order.get("updateTime"), order.get("createTime")]))
            return result
        allowed = (current == 3 and target == 6) or (current == 6 and target == 7)
        if not allowed:
            raise ToolError("当前工单状态为“%s”。本工具只允许施工进度：3→6（审核通过待施工→施工中）或 6→7（施工中→施工完成待验收）；"
                            "目标状态 %d（%s）不适用。未修改任何数据。"
                            % (_work_status_text(current) or (current if current is not None else "未知"), target,
                               _work_status_text(target) or target))
        _suizhou_call("workorder.updateStatus", {"id": int(id), "workStatus": target}, auth)
        order_after = None
        readback_error = None
        try:
            order_after = _get_workorder_for_user(auth, info, int(id))
        except (ApiError, QueryError) as exc:
            readback_error = _tool_message(exc)
        after_status = _as_int(order_after.get("workStatus")) if isinstance(order_after, dict) else None
        readback_ok = after_status == target
        result = {
            "changed": bool(readback_ok),
            "before": {"workOrder": before},
            "after": {"workOrder": _order_state(order_after) if isinstance(order_after, dict) else None},
            "readbackOk": readback_ok,
        }
        if readback_error:
            result["message"] = "修改已提交，但回读时遇到问题：%s 请稍后手工核对；本次不自动重试。" % readback_error
        elif not readback_ok:
            result["message"] = "修改已提交，但回读状态仍是“%s”（期望“%s”）。未确认成功，请稍后手工核对；本次不自动重试。" % (
                _work_status_text(after_status) or "未知", _work_status_text(target) or target)
        else:
            result["message"] = "已登记为“%s”。" % (_work_status_text(target) or target)
            if target == 7:
                result["message"] += "工单进入待验收；验收由相应验收人按流程处理，本工具未执行验收。"
        latest_parts: list[Any] = [order.get("updateTime"), order.get("createTime")]
        if isinstance(order_after, dict):
            latest_parts.extend([order_after.get("updateTime"), order_after.get("createTime")])
        _attach_meta(result, scope, _latest_ts(latest_parts))
        return result
    except ToolError:
        raise
    except (LoginRequired, ApiError, QueryError, DataError) as exc:
        raise ToolError(_tool_message(exc)) from None
    except Exception:  # noqa: BLE001
        raise ToolError("处理失败，请稍后重试（本次未改数据）。") from None


# ── 资源 ─────────────────────────────────────────────────────────────────

def _metric_scope_support(metric: dict) -> list[str]:
    table = get_table(str(metric.get("table") or ""))
    org = (table or {}).get("org_fields") if isinstance((table or {}).get("org_fields"), dict) else {}
    out = ["管理员"]
    if org.get("station"):
        out.append("供电所")
    if org.get("county"):
        out.append("县公司")
    return out


def metrics_resource() -> dict:
    items = []
    for m in _items("metrics"):
        table = get_table(str(m.get("table") or "")) or {}
        time_field = str(m.get("time_field") or table.get("time_field") or "")
        items.append({
            "code": str(m.get("code") or ""),
            "name": str(m.get("name") or ""),
            "unit": str(m.get("unit") or ""),
            "definition": str(m.get("definition") or ""),
            "time_field": time_field,
            "dimensions": [str(x) for x in (m.get("dimensions") or [])],
            "period": "YYYY" if time_field == "year" else "YYYY 或 YYYY-MM",
            "scope_support": _metric_scope_support(m),
        })
    return {
        "title": "随州业务指标",
        "metrics": items,
        "line_loss": {
            "tool": "station_line_loss",
            "name": "供电所线损率",
            "unit": "%",
            "periods": ["年度", "月度（月份 1–12）"],
            "source": "中台推送供电所汇总",
            "description": "按供电所名称查询年度或当月线损率；只返回本人范围内的供电所；查不到或该月未发布会如实说明。",
        },
        "notes": [
            "period 按指标时间口径：年度指标只用 YYYY；其他指标可用 YYYY 或 YYYY-MM。",
            "dims 只能使用该指标列出的维度；dimension 为空时返回总数/单值。",
            "所有指标按当前用户的数据范围过滤；没有可按该范围过滤的信息时会拒绝，不返回全量。",
        ],
    }


def work_status_lookup() -> dict:
    return {
        "title": "随州工单状态",
        "statuses": [{"code": k, "text": v} for k, v in sorted(WORK_STATUS_TEXT.items())],
        "notes": [
            "状态 8 未定义；历史数据中可能有 -1（历史状态），不代表正常状态。",
            "施工进度登记只允许 3→6、6→7；7=施工完成待验收，不是验收完成；验收完成是 10。",
            "审批通过/驳回使用 workorder_audit，一次一条；验收不在本服务工具中开放。",
            "AI 工单数的粗粒度状态不与本状态字典混用。",
        ],
    }


def package_summary() -> dict:
    datasets = []
    for t in _items("tables"):
        name = str(t.get("business_name") or "").strip()
        if not name:
            continue
        datasets.append({"name": name, "description": str(t.get("description") or ""),
                         "time_field": str(t.get("time_field") or "")})
    metrics = metrics_resource()["metrics"]
    docs = [{"id": d.get("id"), "name": d.get("name"), "description": d.get("description") or ""}
            for d in _items("docs")]
    return {
        "package_version": PACKAGE.get("package_version"),
        "system": _system(),
        "description": PACKAGE.get("system", {}).get("description") or "",
        "datasets": datasets,
        "metrics": metrics,
        "docs": docs,
        "tools": TOOL_SUMMARY,
        "resources": ["suizhou://package", "suizhou://dict/work-status", "suizhou://metrics", "suizhou://docs/{id}"],
        "data_policy_note": (
            "所有工具都要求当前用户先登录随州业务系统；管理员为全部数据，其他人为本人供电所或县公司范围；"
            "没有组织信息、或指标/数据无法按本人范围过滤时拒绝，不返回全量数据。"
            "写工具仅在平台完成本人确认后调用，一次一条，不批量、不代他人、不自动重试。"
            "工具结果不包含登录账号或内部连接信息。"
        ),
    }


@server.resource("suizhou://package", name="suizhou-package", title="随州业务数据包",
                 description="业务数据集、指标、文档与工具摘要（不含连接、凭据和内部路径）",
                 mime_type="application/json")
def package_resource() -> str:
    return json.dumps(package_summary(), ensure_ascii=False, indent=2)


@server.resource("suizhou://dict/work-status", name="suizhou-work-status",
                 title="随州工单状态字典", description="工单状态编码与中文含义、施工进度与验收提示",
                 mime_type="application/json")
def work_status_resource() -> str:
    return json.dumps(work_status_lookup(), ensure_ascii=False, indent=2)


@server.resource("suizhou://metrics", name="suizhou-metrics",
                 title="随州业务指标目录", description="可用指标、单位、维度、周期与数据范围支持；以及线损查询说明",
                 mime_type="application/json")
def metrics_resource_text() -> str:
    return json.dumps(metrics_resource(), ensure_ascii=False, indent=2)


def read_doc(doc_id: str) -> str:
    key = str(doc_id or "").strip()
    doc = _find("docs", "id", key)
    if not doc:
        ids = ", ".join(str(d.get("id")) for d in _items("docs"))
        raise ResourceNotFoundError("随州文档不存在：%s（可用 id：%s）" % (key, ids))
    rel = str(doc.get("path") or "")
    target = (project_root() / rel).resolve() if rel else None
    if target is None:
        raise ResourceNotFoundError("文档未配置路径：%s" % doc.get("name"))
    try:
        target.relative_to(project_root())
    except ValueError:
        raise ResourceNotFoundError("文档路径不合法：%s" % doc.get("name")) from None
    if not target.is_file():
        raise ResourceNotFoundError("文档文件不存在：%s" % doc.get("name"))
    return target.read_text(encoding="utf-8")


@server.resource("suizhou://docs/{doc_id}", name="suizhou-doc",
                 title="随州业务文档", description="随州业务文档（读取业务文档库中的 Markdown 文件）",
                 mime_type="text/markdown")
def doc_resource(doc_id: str) -> str:
    return read_doc(doc_id)


def main() -> None:
    try:
        port = int((_env("MCP_SUIZHOU_PORT", "8310") or "8310").strip())
    except ValueError:
        raise SystemExit("MCP_SUIZHOU_PORT 必须是整数") from None
    host = (_env("MCP_SUIZHOU_HOST", "127.0.0.1") or "127.0.0.1").strip()
    # 路径用 SDK 默认 /mcp
    server.run(transport="streamable-http", host=host, port=port)


if __name__ == "__main__":
    main()
