# -*- coding: utf-8 -*-
"""随州供电业务系统 MCP 服务（MCP-01，示例）。

- Streamable HTTP（SDK 默认路径 /mcp），默认 127.0.0.1:8310（MCP_SUIZHOU_HOST/PORT 可覆盖）。
- 工具：workorder_get / workorder_update_status / budget_execution_dashboard / query_metric。
- 资源：suizhou://package、suizhou://docs/{id}（id = 33/34/35）。
- 身份：HTTP 请求头 Authorization: Bearer <token> 原样转发给随州接口；不打印/不落盘；
        写工具无 token 时明确拒绝；本服务不保存、不使用任何管理员 token。
- 数据包：mcp_servers/suizhou/package.yaml；只读库凭证从环境变量或平台库
        office.access_credential（PKG_<system>_<credential_ref>，与平台同一加密方式）解析；
        明文凭证不返回、不写日志。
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
from typing import Annotated, Any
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
        raise ApiError("未配置随州接口地址（SUIZHOU_BASE_URL 或 package connections.api.base_url）")
    return base


# ── 随州 REST 调用 ───────────────────────────────────────────────────────

def _redact(text: str) -> str:
    return re.sub(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+", "Bearer ***", str(text or ""))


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


def _suizhou_call(api_key: str, params: dict | None = None, auth_header: str = "") -> dict:
    api = get_api(api_key)
    if not api:
        raise ApiError("数据包缺少接口定义：%s" % api_key)
    path = str(api.get("path") or "")
    if not path.startswith("/") or ".." in path or "://" in path:
        raise ApiError("数据包接口路径不合法：%s" % api_key)
    url = _api_base_url() + path
    method = str(api.get("method") or "GET").upper()
    headers = {"Accept": "application/json"}
    if auth_header:
        headers["Authorization"] = auth_header
    timeout = float((get_connection("api") or {}).get("timeout_s") or 10)
    query = {k: v for k, v in (params or {}).items() if v is not None}
    try:
        with httpx.Client(timeout=max(timeout, 1.0), trust_env=False,
                          follow_redirects=False) as client:
            resp = client.request(method, url, params=query or None, headers=headers)
    except httpx.TimeoutException:
        raise ApiError("随州接口超时，请稍后重试：%s" % url) from None
    except httpx.HTTPError:
        raise ApiError("连不上随州接口：%s" % url) from None
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001
        raise ApiError("随州接口返回的不是 JSON（HTTP %d）" % resp.status_code) from None
    if not isinstance(body, dict):
        raise ApiError("随州接口返回格式不认识（HTTP %d）" % resp.status_code)
    code = body.get("code")
    ok_code = code is None or str(code) in ("0", "200")
    if resp.status_code >= 400 or not ok_code or body.get("ok") is False:
        msg = _redact(str(body.get("msg") or body.get("message") or "").strip())
        if str(code) == "30007":
            raise ApiError("需要随州登录：%s" % (msg or "您还未登录或登录失效，请重新登录！"))
        if str(code) == "30005":
            raise ApiError("随州接口无权限（30005）：%s" % (msg or "无权限"))
        raise ApiError("随州接口返回失败（HTTP %d%s）：%s" % (
            resp.status_code, ("，code=%s" % code) if code is not None else "",
            msg or "未知错误"))
    return body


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
        raise LoginRequired(
            "需要随州登录：缺少 Authorization: Bearer <当前用户的随州 token>；"
            "本服务不匿名返回数据，也不使用管理员代操。")
    try:
        info = _login_info(auth_header)
    except ApiError as exc:
        msg = str(exc)
        if not msg.startswith("需要随州登录"):
            msg = "需要随州登录：无法确认当前随州登录态（%s）" % msg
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


def _scope_for_metric(auth_header: str, table: dict) -> tuple[dict, list[tuple[str, Any]]]:
    """要求随州登录态；按本人范围过滤；表无对应组织字段 / 无组织信息 → 拒绝（不回落全量）。"""
    info = require_login(auth_header)
    scope = _scope_from_login(info)
    mode = scope["mode"]
    if mode == "all":
        return scope, []
    if mode == "none":
        raise QueryError("当前随州账号没有可用的供电所/县公司组织信息，无法确定数据范围，拒绝查询（不回落到全量）。")
    org = table.get("org_fields") if isinstance(table.get("org_fields"), dict) else {}
    if mode == "station":
        field = str(org.get("station") or "")
        if not field:
            raise QueryError("当前用户的供电所数据范围无法应用到该指标数据表（缺少供电所组织字段），拒绝查询（不回落到全量）。")
        scope = {**scope, "description": "按供电所范围过滤：%s=%s" % (field, scope["powerCompanyId"])}
        return scope, [(field, scope["powerCompanyId"])]
    if mode == "county":
        field = str(org.get("county") or "")
        if not field:
            raise QueryError("当前用户的县公司数据范围无法应用到该指标数据表（缺少县公司组织字段），拒绝查询（不回落到全量）。")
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
        raise QueryError("指标时间字段名不合法：%s" % time_field)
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
        raise QueryError("指标 %s 的公式契约不受支持（仅 count/sum/avg/min/max(字段)）：%s"
                         % (code, formula))
    func, column = fm.group(1).upper(), fm.group(2)
    table_name = str(metric.get("table") or "")
    table = get_table(table_name)
    if not table:
        raise QueryError("指标 %s 引用的数据表未在数据包定义：%s" % (code, table_name))
    if not _IDENT_RE.match(table_name):
        raise QueryError("数据表名不合法：%s" % table_name)
    conn_key = str(table.get("connection") or "")
    conn_cfg = get_connection(conn_key) or {}
    database = str(table.get("schema") or conn_cfg.get("database") or "").strip()
    if not _IDENT_RE.match(database):
        raise QueryError("数据包缺少合法的库名：%s" % table_name)
    if not _IDENT_RE.match(column):
        raise QueryError("指标公式字段名不合法：%s" % column)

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
            raise QueryError("维度名不合法：%s" % d)
        if d not in chosen:
            chosen.append(d)

    where: list[str] = []
    params: list[Any] = []
    for f in metric.get("filters") or []:
        if not isinstance(f, dict):
            raise QueryError("指标过滤条件格式不合法：%s" % code)
        field = str(f.get("field") or "")
        op_key = str(f.get("op") or "=").strip().lower()
        op = _OPS.get(op_key)
        if not op:
            raise QueryError("指标过滤操作符不受支持：%s" % op_key)
        if not _IDENT_RE.match(field):
            raise QueryError("指标过滤字段名不合法：%s" % field)
        value = f.get("value")
        if op == "IN":
            vals = value if isinstance(value, (list, tuple)) else [value]
            if not vals:
                raise QueryError("指标过滤 IN 条件为空：%s" % field)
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
            raise QueryError("数据范围字段名不合法：%s" % field)
        if field not in set(str(x) for x in org_fields.values()):
            raise QueryError("数据范围字段不在该表定义内：%s" % field)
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
        raise QueryError("数据包未定义指标：%s（首批可用：wo_count、wo_budget_total、"
                         "budget_amount_total、ai_wo_count）" % metric_code)
    table_preview = get_table(str(metric.get("table") or ""))
    if not table_preview:
        raise QueryError("指标 %s 引用的数据表未在数据包定义" % metric_code)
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

    sysinfo = _system()
    result = {
        "system": sysinfo,
        "metric": str(metric.get("code") or ""),
        "metric_name": str(metric.get("name") or ""),
        "period": (str(period).strip() if period not in (None, "") else None),
        "unit": str(metric.get("unit") or ""),
        "data_cutoff": datetime.now(TZ).isoformat(timespec="seconds"),
        "data_latest": latest,
        "data_time_field": time_field,
        "data_scope": scope,
        "definition": str(metric.get("definition") or ""),
        "table": info["table"],
        "time_range": info["time_range"],
        "dimensions": info["dimensions"],
        "rows": value_rows,
        "row_count": len(value_rows),
    }
    if not info["dimensions"]:
        result["value"] = value_rows[0].get("value") if value_rows else None
    return result


# ── MCP 服务、工具、资源 ─────────────────────────────────────────────────

WORKORDER_GET_DESC = (
    "按工单 id 查询随州业务系统工单现状（POST /api/power/workOrder/get，只读）。"
    "返回工单号、名称、状态 workStatus、供电所、预算等。"
    "必须携带当前用户有效的随州登录态（Authorization: Bearer <token> 原样转发）；"
    "无 token / 随州登录失效应明确返回“需要随州登录”，不返回任何数据。"
    "管理员可查全部；非管理员按 loginInfo 的供电所/县公司范围校验，工单不在本人范围、缺少组织信息或无法确认时拒绝。")
UPDATE_STATUS_DESC = (
    "修改随州业务系统工单状态（POST /api/power/workOrder/updateStatus，仅改 work_status，query 参数 id/workStatus）。"
    "写操作：平台上必须在本人确认后调用，必须携带当前用户的随州登录态 Authorization: Bearer <token>；"
    "无 token / 登录失效直接拒绝，本服务不使用管理员代操。"
    "调用写接口前会先只读读取该工单并按当前用户范围校验（管理员全部；非管理员本供电所/本县公司），"
    "不在范围或缺少组织信息时拒绝，不调用写接口。"
    "状态枚举：0 草稿、1 提交审核、2 审核中、3 审核通过待施工、4 已驳回、5 已取消、6 施工中、"
    "7 施工完成待验收、9 已修改待重新提交、10 验收完成（没有“已处理”；7 会生成验收任务）。"
    "不要用 /api/power/workOrder/update（全量更新，会清空成本明细）。")
DASHBOARD_DESC = (
    "查询随州预算执行年度看板（GET /api/power/budgetExecution/dashboard，只读）。"
    "必须携带当前用户有效的随州登录态（Authorization: Bearer <token>）；无 token / 登录失效返回“需要随州登录”，不返回数据。"
    "可按 year、countyCompanyId（县/市供电公司 id）、powerStationId（供电所 id）过滤；"
    "数据范围由随州接口按当前用户账号权限强制过滤（管理员全量；县公司/供电所按本人范围），传入本人范围外的机构参数会被拒绝。")
QUERY_METRIC_DESC = (
    "按随州 MCP 数据包中预定义的指标口径只读查询业务库（MySQL dlj_data/ai_data，只读事务），"
    "不接受任意 SQL。首批指标：wo_count（工单数，单位 个）、wo_budget_total（工单预算合计，元）、"
    "budget_amount_total（预算金额合计，元）、ai_wo_count（AI 工单数，个）。"
    "period 可选（'YYYY' 或 'YYYY-MM'；按年度统计的指标只支持 YYYY，不传则不限时间）；"
    "dims 可选，必须是该指标数据包定义内的维度。返回 system、metric、period、unit、data_cutoff、data_scope 及数值/分组行。"
    "必须携带当前用户有效的随州登录态（Authorization: Bearer <token>）；管理员全量；"
    "非管理员按 loginInfo 的供电所/县公司范围过滤，指标表没有对应组织字段或本人无组织信息时直接拒绝（不回落到全量）。")

TOOL_SUMMARY = [
    {"name": "workorder_get", "description": WORKORDER_GET_DESC,
     "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True,
     "parameters": {"id": "integer（必填）"}, "requires_user_token": True},
    {"name": "workorder_update_status", "description": UPDATE_STATUS_DESC,
     "readOnlyHint": False, "destructiveHint": True, "idempotentHint": False,
     "parameters": {"id": "integer（必填）", "workStatus": "integer（必填，0/1/2/3/4/5/6/7/9/10）"},
     "requires_user_token": True},
    {"name": "budget_execution_dashboard", "description": DASHBOARD_DESC,
     "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True,
     "parameters": {"year": "integer（可选）", "countyCompanyId": "integer（可选）",
                    "powerStationId": "integer（可选）"}, "requires_user_token": True},
    {"name": "query_metric", "description": QUERY_METRIC_DESC,
     "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True,
     "parameters": {"metric": "string（必填）", "period": "string（可选）",
                    "dims": "string[]（可选）"}, "requires_user_token": True},
]

server = MCPServer(
    name="suizhou-mcp",
    title="随州供电业务系统 MCP",
    description="随州后台 REST + 只读业务库（数据包）+ 随州文档的 MCP 适配器（示例）",
    instructions=(
        "随州供电业务系统的 MCP 服务（示例）。4 个工具都要求当前用户有效的随州登录态（Authorization: Bearer <用户随州 token>）；"
        "无 token 或随州登录失效时统一返回“需要随州登录”，不返回任何数据。"
        "只读工具：workorder_get、budget_execution_dashboard、query_metric；写工具：workorder_update_status"
        "（必须由平台本人确认后调用；写前先按当前用户范围校验对象）。"
        "管理员按 loginInfo 的 administrator 标志全量；非管理员按供电所/县公司范围限制，无组织信息或表无对应组织字段时拒绝，不回落全量。"
        "query_metric 只接受数据包已定义的指标与维度，不接受任意 SQL。"
        "业务标准见资源 suizhou://docs/33、34、35，数据包摘要见 suizhou://package。"),
    version="0.1.0",
)


@server.tool(name="workorder_get", description=WORKORDER_GET_DESC,
             annotations=ToolAnnotations(readOnlyHint=True))
def workorder_get(ctx: Context,
                  id: Annotated[int, Field(description="工单 id（正整数）")]) -> dict:
    try:
        if int(id) <= 0:
            raise ToolError("工单 id 必须是正整数")
        auth = _bearer(ctx)
        info = require_login(auth)
        body = _suizhou_call("workorder.get", {"id": int(id)}, auth)
        data = body.get("data")
        if not isinstance(data, dict):
            raise ToolError("随州未返回该工单信息")
        allowed, reason = _workorder_scope_decision(info, data)
        if not allowed:
            raise ToolError(reason)
        return {"ok": True, "code": body.get("code"), "message": body.get("msg") or "",
                "data": data}
    except (LoginRequired, ApiError, DataError) as exc:
        raise ToolError(str(exc)) from None


@server.tool(name="workorder_update_status", description=UPDATE_STATUS_DESC,
             annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True,
                                         idempotentHint=False))
def workorder_update_status(
        ctx: Context,
        id: Annotated[int, Field(description="工单 id（正整数）")],
        workStatus: Annotated[int, Field(description="目标状态：0/1/2/3/4/5/6/7/9/10")]) -> dict:
    if int(id) <= 0:
        raise ToolError("工单 id 必须是正整数")
    status = int(workStatus)
    if status not in WORK_STATUS_TEXT:
        raise ToolError("workStatus 必须是 0/1/2/3/4/5/6/7/9/10 之一（没有“已处理”，6 表示施工中）")
    auth = _bearer(ctx)
    try:
        info = require_login(auth)
        body = _suizhou_call("workorder.get", {"id": int(id)}, auth)
        data = body.get("data")
        if not isinstance(data, dict):
            raise ToolError("随州未返回该工单信息，无法确认数据范围，拒绝修改。")
        allowed, reason = _workorder_scope_decision(info, data)
        if not allowed:
            raise ToolError(reason)
        body = _suizhou_call("workorder.updateStatus",
                             {"id": int(id), "workStatus": status}, auth)
        return {"ok": True, "code": body.get("code"), "message": body.get("msg") or "",
                "data": body.get("data"), "id": int(id), "workStatus": status,
                "workStatusText": WORK_STATUS_TEXT.get(status, "")}
    except (LoginRequired, ApiError, DataError) as exc:
        raise ToolError(str(exc)) from None


@server.tool(name="budget_execution_dashboard", description=DASHBOARD_DESC,
             annotations=ToolAnnotations(readOnlyHint=True))
def budget_execution_dashboard(
        ctx: Context,
        year: Annotated[int | None, Field(description="年度，如 2026（可选）")] = None,
        countyCompanyId: Annotated[int | None, Field(description="县/市供电公司 id（可选）")] = None,
        powerStationId: Annotated[int | None, Field(description="供电所 id（可选）")] = None) -> dict:
    auth = _bearer(ctx)
    try:
        require_login(auth)
    except LoginRequired as exc:
        raise ToolError(str(exc)) from None
    params: dict[str, Any] = {}
    if year is not None:
        if int(year) < 2000 or int(year) > 2100:
            raise ToolError("year 必须是 2000–2100 之间的整数")
        params["year"] = int(year)
    for name, val in (("countyCompanyId", countyCompanyId), ("powerStationId", powerStationId)):
        if val is not None:
            if int(val) <= 0:
                raise ToolError("%s 必须是正整数" % name)
            params[name] = int(val)
    try:
        body = _suizhou_call("budgetExecution.dashboard", params, auth)
        return {"ok": True, "code": body.get("code"), "message": body.get("msg") or "",
                "data": body.get("data")}
    except ApiError as exc:
        raise ToolError(str(exc)) from None


@server.tool(name="query_metric", description=QUERY_METRIC_DESC,
             annotations=ToolAnnotations(readOnlyHint=True))
def query_metric(
        ctx: Context,
        metric: Annotated[str, Field(description="指标编码：wo_count/wo_budget_total/budget_amount_total/ai_wo_count")],
        period: Annotated[str | None, Field(description="统计周期：YYYY 或 YYYY-MM（可选；年度指标只支持 YYYY）")] = None,
        dims: Annotated[list[str] | None, Field(description="分组维度（可选，必须是该指标数据包定义内的维度）")] = None) -> dict:
    code = str(metric or "").strip()
    if not code:
        raise ToolError("metric 不能为空")
    if not isinstance(dims, list) and dims is not None:
        raise ToolError("dims 必须是字符串数组")
    try:
        return run_metric_query(code, period=period, dims=dims, auth_header=_bearer(ctx))
    except (QueryError, DataError, ApiError, LoginRequired) as exc:
        raise ToolError(str(exc)) from None


# ── 资源 ─────────────────────────────────────────────────────────────────

def package_summary() -> dict:
    api_conn = get_connection("api") or {}
    connections = []
    for conn in _items("connections"):
        if str(conn.get("type")) == "http":
            connections.append({
                "key": conn.get("key"), "type": "http",
                "base_url": _api_base_url() if conn.get("key") == "api" else conn.get("base_url"),
                "auth_mode": (conn.get("auth") or {}).get("mode"),
                "credential_ref": conn.get("credential_ref") or "",
                "timeout_s": conn.get("timeout_s"),
            })
        else:
            connections.append({
                "key": conn.get("key"), "type": conn.get("type"),
                "host": conn.get("host"), "port": conn.get("port"),
                "database": conn.get("database"), "readonly": bool(conn.get("readonly")),
                "credential_ref": conn.get("credential_ref") or "",
            })
    datasets = [{
        "name": t.get("name"), "connection": t.get("connection"), "schema": t.get("schema"),
        "object": t.get("object"), "time_field": t.get("time_field"),
        "org_fields": t.get("org_fields") or {}, "description": t.get("description") or "",
    } for t in _items("tables")]
    metrics = [{
        "code": m.get("code"), "name": m.get("name"), "formula": m.get("formula"),
        "table": m.get("table"), "time_field": m.get("time_field"),
        "dimensions": m.get("dimensions") or [], "filters": m.get("filters") or [],
        "unit": m.get("unit"), "definition": m.get("definition") or "",
        "synonyms": m.get("synonyms") or [],
    } for m in _items("metrics")]
    apis = [{
        "key": a.get("key"), "name": a.get("name"), "method": a.get("method"),
        "path": a.get("path"), "mode": a.get("mode"), "description": a.get("description") or "",
    } for a in _items("apis")]
    docs = [{
        "id": d.get("id"), "name": d.get("name"), "path": d.get("path"),
        "kind": d.get("kind"), "description": d.get("description") or "",
    } for d in _items("docs")]
    return {
        "package_version": PACKAGE.get("package_version"),
        "system": _system(),
        "description": PACKAGE.get("system", {}).get("description") or "",
        "connections": connections,
        "datasets": datasets,
        "metrics": metrics,
        "apis": apis,
        "docs": docs,
        "tools": TOOL_SUMMARY,
        "resources": ["suizhou://package", "suizhou://docs/{id}"],
        "data_policy_note": (
            "凭证明文不返回；只读库凭证运行期从环境变量或平台库加密表解析。"
            "4 个工具都要求当前用户有效的随州登录态（Authorization: Bearer <token>）；无 token / 登录失效不返回任何数据。"
            "管理员（loginInfo.administratorFlag）全量；非管理员按 powerCompanyId（供电所，优先）/powerSupplyCompanyId（县公司）限制："
            "workorder_get 与 workorder_update_status 校验工单所属组织；query_metric 按指标表组织字段过滤，"
            "表无对应组织字段或本人无组织信息时拒绝（不回落全量）；budget_execution_dashboard 由随州接口按本人 token 强制范围。"
            "query_metric 只接受数据包定义的指标与维度，不接受任意 SQL。"),
    }


@server.resource("suizhou://package", name="suizhou-package",
                 title="随州 MCP 数据包", description="数据包摘要：连接（脱敏）、数据集、口径、接口、文档与工具",
                 mime_type="application/json")
def package_resource() -> str:
    return json.dumps(package_summary(), ensure_ascii=False, indent=2)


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
                 title="随州文档", description="随州业务文档（id=33/34/35，读取 docs 下的 Markdown 文件）",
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
