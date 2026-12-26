# -*- coding: utf-8 -*-
"""AI 办公平台后端常量：功能码与默认授予（FND-01）。

功能码由 CORE-02 的 `office.policy` 统一校验；本文件只提供清单与最小种子。
"""
from __future__ import annotations

FUNCTION_CODES = (
    'office.home',
    'office.chat',
    'office.module.data_query',
    'office.module.analysis',
    'office.module.prescreen',
    'office.module.alert',
    'office.module.writing',
    'office.module.action',
    'office.module.task',
    'office.module.kb',
    'office.admin.config',
    'office.admin.audit',
    'office.admin.feedback',
    'office.admin.eval',
    'office.admin.memory',
)

# 普通角色（user）默认授予：首页、IM 与 8 个功能模块；管理码只给 admin。
USER_FUNCTION_CODES = tuple(c for c in FUNCTION_CODES if not c.startswith('office.admin.'))

DEFAULT_GRANTS: tuple[tuple[str, str], ...] = (
    tuple(('admin', c) for c in FUNCTION_CODES)
    + tuple(('user', c) for c in USER_FUNCTION_CODES)
)
