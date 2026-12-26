# -*- coding: utf-8 -*-
"""office 管理后台子路由聚合（FND-01）：后续各票只填自己的子路由，不再改这里。

`app/main.py` 只注册一次，prefix `/api`。子路由自己带完整前缀：
- `admin_system_api`   `/api/office/admin`（权限接口；配置发布已退役，CLEAN-01）
- `admin_feedback_api`/`feedback_admin_api` `/api/office/admin/feedback`
- `admin_eval_api`/`eval_admin_api`         `/api/office/admin/eval`
- `admin_audit_api`    `/api/office/admin`（审计/运行记录）
- `case_api.admin_router` `/api/office/admin`（事项定义管理）
CLEAN-01 已退役：数据源/数据集与字段/指标口径/业务规则/工具登记/意图路由/配置发布/
旧接入包与业务系统 admin（旧 admin_packages/systems）。
"""
from __future__ import annotations

from fastapi import APIRouter

from app.office import (  # noqa: F401
    admin_audit_api,
    admin_eval_api,
    admin_feedback_api,
    admin_system_api,
    case_api,
    eval_admin_api,
    feedback_admin_api,
)

router = APIRouter()


def _kept(source, prefixes):
    """只保留指定前缀的子路由（CLEAN-01 停用旧管理端点；不改源模块定义）。"""
    out = APIRouter()
    out.routes = [r for r in source.routes
                  if str(getattr(r, 'path', '') or '').startswith(tuple(prefixes))]
    return out


# 配置发布（/office/admin/releases*）已退役；权限接口仍被工作台 PeopleSection 权限页签调用，保留。
router.include_router(_kept(admin_system_api.router, (
    '/office/admin/function-grants', '/office/admin/data-policies', '/office/admin/doc-policies')))
router.include_router(admin_feedback_api.router)
router.include_router(admin_eval_api.router)
router.include_router(admin_audit_api.router)
router.include_router(case_api.admin_router)

# 设计定稿 §2 的兼容文件名（与 canonical router 为同一个对象）
_ALIASES = (feedback_admin_api, eval_admin_api)
