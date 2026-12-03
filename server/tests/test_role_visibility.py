# -*- coding: utf-8 -*-
"""配置分线的权限闸口（2026-12-03）。

    python tests/test_role_visibility.py

不连库：只验权限矩阵、require_permission 的 403 行为，以及关键写接口是否真挂上了依赖。
「页面藏没藏」在前端，这里只保证后端那道闸存在。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import HTTPException

from app.core.deps import CurrentActor, require_permission
from app.core.rbac_config import ALL_PERMISSIONS, permissions_for

FAILS = []
OKS = []

ADMIN_ONLY = ("prompt:manage", "agent:config", "conn:config", "catalog:manage")


def check(name, ok, detail=""):
    (OKS if ok else FAILS).append(name)
    print(("  [ OK ] " if ok else "  [FAIL] ") + name + ((" | " + str(detail)) if detail else ""))


def _actor(role):
    return CurrentActor(type="user", user_id=1 if role == "admin" else 2,
                        username=role, role_codes=[role], permissions=permissions_for(role))


def _gated(router_module, path, method):
    """该路由上有没有挂依赖（router 不启动也能查）。"""
    for r in router_module.router.routes:
        if getattr(r, "path", "") == path and method in (getattr(r, "methods", set()) or set()):
            return bool(getattr(r, "dependencies", None))
    return None


def main() -> int:
    admin, user = _actor("admin"), _actor("user")

    for code in ADMIN_ONLY:
        check("权限码已登记：%s" % code, code in ALL_PERMISSIONS)
        check("admin 有 %s" % code, code in admin.permissions)
        check("普通用户没有 %s" % code, code not in user.permissions)

    # require_permission 的实际行为
    checker = require_permission("conn:config")
    try:
        checker(admin)
        check("admin 过闸", True)
    except HTTPException as exc:
        check("admin 过闸", False, exc.status_code)

    for role, expect in (("user", 403),):
        try:
            checker(_actor(role))
            check("%s 被拒" % role, False, "没抛异常")
        except HTTPException as exc:
            check("%s 被拒" % role, exc.status_code == expect, exc.status_code)

    # 关键写接口确实挂了依赖（漏挂 = 页面藏了、接口仍敞开）
    from app.api.v1 import caliber, catalog, prompts, runtime, schema_map
    from app.agent import api as agent_api

    cases = [
        (runtime, "/runtime/config", "PUT", "conn:config"),
        (runtime, "/runtime/config", "GET", "conn:config"),
        (agent_api, "/agent/config", "PUT", "agent:config"),
        (agent_api, "/agent/config", "GET", "agent:config"),
    ]
    for mod, path, method, label in cases:
        check("%s %s 有依赖（%s）" % (method, path, label), _gated(mod, path, method) is True,
              "None=路由不存在，False=没挂")

    # 批量：提示词 / 词典 / 元数据的写接口一个都不能漏
    for mod, label in ((prompts, "prompts"), (caliber, "caliber"),
                       (catalog, "catalog"), (schema_map, "schema_map")):
        naked = [getattr(r, "path", "") for r in mod.router.routes
                 if set(getattr(r, "methods", set()) or set()) & {"POST", "PUT", "PATCH", "DELETE"}
                 and not getattr(r, "dependencies", None)]
        check("%s 的写接口都挂了闸" % label, not naked, naked)

    print("\n结果：%d 通过 / %d 失败" % (len(OKS), len(FAILS)))
    if FAILS:
        print("失败项：", FAILS)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
