# -*- coding: utf-8 -*-
"""身份：登录名 → 员工 / 部门 / 角色 / 层级。

权威源在业务库（MySQL `dlj_data.t_employee` + `t_role_employee` / `t_role`），**只读**。
查一次缓存 5 分钟（设计 §6.1）：层级与部门会随组织变化，不能写进代码当常量。

层级表来自设计 §3.5（沿用旧 `dispatch_chain.py` 的结论）：
`sz` 0 / `xgscwb`·`cto`·`yxb` 1 / `sgscwb` 2 / `master` 3；不在表里的角色不参与派单。
"""
from __future__ import annotations

import time

from sqlalchemy import text

CACHE: dict[str, tuple[float, dict]] = {}
TTL_SECONDS = 300

LEVEL_BY_ROLE = {'sz': 0, 'xgscwb': 1, 'cto': 1, 'yxb': 1, 'sgscwb': 2, 'master': 3}


def _from_business_db(login: str) -> dict:
    from app.core.database import MySQLBusinessSession

    s = MySQLBusinessSession()
    try:
        row = s.execute(
            text("SELECT e.employee_id, e.login_name, e.actual_name, e.department_id "
                 "FROM t_employee e WHERE e.login_name = :l AND e.deleted_flag = 0 LIMIT 1"),
            {'l': login},
        ).mappings().first()
        if row is None:
            return {}
        roles = [r[0] for r in s.execute(
            text("SELECT r.role_code FROM t_role_employee re "
                 "JOIN t_role r ON r.role_id = re.role_id "
                 "WHERE re.employee_id = :e"),
            {'e': row['employee_id']},
        ).all()]
        levels = [LEVEL_BY_ROLE[r] for r in roles if r in LEVEL_BY_ROLE]
        return {
            'login': row['login_name'],
            'name': row['actual_name'] or '',
            'employee_id': int(row['employee_id']),
            'dept_id': int(row['department_id'] or 0),
            'roles': roles,
            'level': min(levels) if levels else -1,
        }
    finally:
        s.close()


def who(login: str) -> dict:
    """登录名 → 身份。查不到（或业务库连不上）退回「只有登录名」，待办照常列出。

    CORE-02 起补数据范围要用的字段（全部有默认空值，旧调用方无感）：
    `dept_chain`（祖先链）、`dept_subtree`（本人部门子树）、`unit_ids`（县公司 id）、
    `station_ids`（本人部门对应的所 id）、`subtree_station_ids`（子树对应的所 id）。
    """
    login = (login or '').strip()
    hit = CACHE.get(login)
    now = time.time()
    if hit is not None and now - hit[0] < TTL_SECONDS:
        return hit[1]
    try:
        ident = _from_business_db(login) or {}
    except Exception:                                    # noqa: BLE001 - 业务库不可用不该连坐待办
        ident = {}
    ident = {'login': login, 'name': '', 'employee_id': 0, 'dept_id': 0,
             'roles': [], 'level': -1, 'dept_chain': [], 'dept_subtree': [],
             'unit_ids': [], 'station_ids': [], 'subtree_station_ids': [], **ident}
    dept = int(ident.get('dept_id') or 0)
    if dept:
        try:
            ident['dept_chain'] = dept_chain(dept)
        except Exception:                               # noqa: BLE001
            ident['dept_chain'] = [dept]
        try:
            ident['dept_subtree'] = dept_subtree(dept)
        except Exception:                               # noqa: BLE001
            ident['dept_subtree'] = [dept]
        try:
            ident['unit_ids'] = county_ids_for_depts(ident['dept_chain'])
        except Exception:                               # noqa: BLE001
            ident['unit_ids'] = []
        try:
            ident['station_ids'] = station_ids_for_depts([dept])
        except Exception:                               # noqa: BLE001
            ident['station_ids'] = []
        try:
            ident['subtree_station_ids'] = station_ids_for_depts(ident['dept_subtree'])
        except Exception:                               # noqa: BLE001
            ident['subtree_station_ids'] = []
    CACHE[login] = (now, ident)
    return ident


def of(actor) -> dict:
    """请求身份 → 待办身份。登录名取自 Java 登录态换来的 JWT。"""
    ident = dict(who(str(getattr(actor, 'username', '') or '')))
    ident['is_admin'] = bool(getattr(actor, 'is_admin', False))
    return ident


# ── 组织树（部门父子关系，用于「下发往子树、上报往上级」）─────────────────

DEPT_PARENT: dict[int, int] = {}
DEPT_NAME: dict[int, str] = {}
DEPT_AT = [0.0]


def _load_depts() -> None:
    from app.core.database import MySQLBusinessSession

    s = MySQLBusinessSession()
    try:
        rows = s.execute(text("SELECT department_id, department_name, parent_id "
                              "FROM t_department")).all()
    finally:
        s.close()
    DEPT_PARENT.clear()
    DEPT_NAME.clear()
    for did, dname, pid in rows:
        DEPT_PARENT[int(did)] = int(pid or 0)
        DEPT_NAME[int(did)] = dname or ''


def dept_chain(dept_id: int) -> list[int]:
    """部门 → 自己、上级、…、根（缓存 5 分钟）。"""
    if not DEPT_PARENT:
        _load_depts()
        DEPT_AT[0] = time.time()
    out: list[int] = []
    cur = int(dept_id or 0)
    while cur and cur not in out:
        out.append(cur)
        cur = DEPT_PARENT.get(cur, 0)
    return out


def dept_name(dept_id: int) -> str:
    if not DEPT_NAME:
        dept_chain(dept_id)
    return DEPT_NAME.get(int(dept_id or 0), '')


def dept_subtree(dept_id: int) -> list[int]:
    """部门子树（含自己 + 所有下级部门）。组织树只有三层，内存反推即可（RES-01）。"""
    if not DEPT_PARENT:
        _load_depts()
    root = int(dept_id or 0)
    if not root:
        return []
    children: dict[int, list[int]] = {}
    for child, parent in DEPT_PARENT.items():
        children.setdefault(int(parent), []).append(int(child))
    out: list[int] = []
    stack = [root]
    while stack:
        cur = stack.pop()
        if cur in out:
            continue
        out.append(cur)
        stack.extend(children.get(cur, []))
    return sorted(out)


# ── 业务组织 ↔ 部门映射（只读 MySQL；RES-01 §2.3）────────────────────────
# 工单/预算按 county_company_id（县公司 id）/ power_station_id（所 id）存；
# 员工身份只有 department_id，需要经 t_power_supply_company / t_power_company 换算。

ORG_TTL_SECONDS = 300
ORG_AT = [0.0]
COUNTIES_BY_DEPT: dict[int, list[dict]] = {}
STATIONS_BY_DEPT: dict[int, list[dict]] = {}


def _load_org_maps(force: bool = False) -> None:
    now = time.time()
    if not force and ORG_AT[0] > 0 and now - ORG_AT[0] < ORG_TTL_SECONDS:
        return
    from app.core.database import MySQLBusinessSession

    s = MySQLBusinessSession()
    try:
        counties = s.execute(text(
            "SELECT id, name, department_id FROM t_power_supply_company")).mappings().all()
        stations = s.execute(text(
            "SELECT id, name, department_id FROM t_power_company")).mappings().all()
    finally:
        s.close()
    COUNTIES_BY_DEPT.clear()
    STATIONS_BY_DEPT.clear()
    for r in counties:
        dept = int(r['department_id'] or 0)
        if dept:
            COUNTIES_BY_DEPT.setdefault(dept, []).append(
                {'id': int(r['id']), 'name': r['name'] or '', 'dept_id': dept})
    for r in stations:
        dept = int(r['department_id'] or 0)
        if dept:
            STATIONS_BY_DEPT.setdefault(dept, []).append(
                {'id': int(r['id']), 'name': r['name'] or '', 'dept_id': dept})
    ORG_AT[0] = now


def county_ids_for_depts(dept_ids) -> list[int]:
    """部门列表 → 县公司 id（按部门链里的县级部门匹配 t_power_supply_company）。"""
    _load_org_maps()
    out: list[int] = []
    for d in dept_ids or []:
        for rec in COUNTIES_BY_DEPT.get(int(d or 0), []):
            if rec['id'] not in out:
                out.append(rec['id'])
    return out


def station_ids_for_depts(dept_ids) -> list[int]:
    """部门列表 → 供电所 id（t_power_company.department_id 匹配）。"""
    _load_org_maps()
    out: list[int] = []
    for d in dept_ids or []:
        for rec in STATIONS_BY_DEPT.get(int(d or 0), []):
            if rec['id'] not in out:
                out.append(rec['id'])
    return out


# ── 候选人（派任务时选人：单位 + 岗位）─────────────────────────────────

def candidates(unit_name: str = '', role_code: str = '', keyword: str = '',
               limit: int = 30) -> list[dict]:
    """按单位名 / 岗位 / 关键词找在职员工。业务库只读，不写任何东西。"""
    from app.core.database import MySQLBusinessSession

    sql = ["SELECT e.login_name, e.actual_name, e.department_id, r.role_code "
           "FROM t_employee e "
           "LEFT JOIN t_role_employee re ON re.employee_id = e.employee_id "
           "LEFT JOIN t_role r ON r.role_id = re.role_id "
           "LEFT JOIN t_department d ON d.department_id = e.department_id "
           "WHERE e.deleted_flag = 0 AND e.disabled_flag = 0"]
    kw: dict = {'limit': int(limit)}
    if unit_name:
        sql.append("AND d.department_name LIKE :unit")
        kw['unit'] = '%' + unit_name + '%'
    if role_code:
        sql.append("AND r.role_code = :role")
        kw['role'] = role_code
    if keyword:
        sql.append("AND (e.login_name LIKE :kw OR e.actual_name LIKE :kw)")
        kw['kw'] = '%' + keyword + '%'
    sql.append("ORDER BY e.department_id, e.login_name LIMIT :limit")
    s = MySQLBusinessSession()
    try:
        rows = s.execute(text(' '.join(sql)), kw).mappings().all()
    finally:
        s.close()
    out: list[dict] = []
    seen: set[str] = set()
    for r in rows:
        login = r['login_name']
        if login in seen:
            for item in out:
                if item['login_name'] == login and r['role_code'] \
                        and r['role_code'] not in item['roles']:
                    item['roles'].append(r['role_code'])
            continue
        seen.add(login)
        roles = [r['role_code']] if r['role_code'] else []
        levels = [LEVEL_BY_ROLE[x] for x in roles if x in LEVEL_BY_ROLE]
        out.append({'login_name': login, 'name': r['actual_name'] or '',
                    'dept_id': int(r['department_id'] or 0),
                    'dept_name': dept_name(int(r['department_id'] or 0)),
                    'roles': roles, 'level': min(levels) if levels else -1})
    return out


def above(dept_id: int, level: int, limit: int = 200) -> list[dict]:
    """某个部门链上、指定层级的人（升级时通知「上一级岗位」用）。"""
    chain = set(dept_chain(dept_id))
    return [c for c in candidates(limit=limit)
            if int(c['level']) == int(level) and int(c['dept_id']) in chain]
