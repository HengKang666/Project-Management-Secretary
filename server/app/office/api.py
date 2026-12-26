# -*- coding: utf-8 -*-
"""office 用户侧子路由聚合（FND-01）：后续各票只填自己的子路由，不再改这里。

`app/main.py` 只注册一次，prefix `/api`。子路由自己带完整前缀：
- `api_home`    `/api/office`（首页）
- `api_modules` `/api/office`（我的秘书 / 8 模块 / 回放）
- `api_feedback`/`feedback_api` `/api/office`（反馈，同一 router 对象）
"""
from __future__ import annotations

from fastapi import APIRouter

from app.office import (api_data, api_feedback, api_home, api_modules, api_notifications,
                        case_api, conversation_api, feedback_api)  # noqa: F401

router = APIRouter()

# CLEAN-01：退役旧管理端点（配置发布 / 组织标准）；api_feedback 只保留反馈路由。
# feedback_api.router 与 api_feedback.router 是同一个对象。
_RETIRED_FEEDBACK_PREFIXES = (
    '/office/config-changes',
    '/office/admin/memory-standards',
    '/office/memory/standards',
)
api_feedback.router.routes = [
    r for r in api_feedback.router.routes
    if not str(getattr(r, 'path', '') or '').startswith(_RETIRED_FEEDBACK_PREFIXES)
]

router.include_router(api_home.router)
router.include_router(api_modules.router)
router.include_router(api_feedback.router)
router.include_router(api_notifications.router)
router.include_router(api_data.router)
router.include_router(case_api.router)
router.include_router(conversation_api.router)

# 设计定稿 §2 的兼容文件名（feedback_api 与 api_feedback 共用同一个 router 对象；
# 在这里导入一次，保证任一文件里追加的路由都会生效）。
_ALIASES = (feedback_api,)
