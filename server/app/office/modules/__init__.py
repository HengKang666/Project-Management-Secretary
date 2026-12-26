# -*- coding: utf-8 -*-
"""8 个功能模块适配器（B08）：统一 `ModuleResult`、记账与门禁见 `base`。"""
from __future__ import annotations

from app.office.modules.base import (  # noqa: F401
    ALLOWED_CARD_TYPES,
    MODULE_FUNCTION,
    ModuleResult,
    denied_function,
    finish_run,
    insert_citations,
    jsonable,
    metric_citation,
    model_name,
    module_function,
    new_result,
    record_module_run,
    start_run,
)
