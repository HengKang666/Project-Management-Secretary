# -*- coding: utf-8 -*-
"""反馈子路由（设计定稿 §2 的兼容文件名；路由对象与 `api_feedback.router` 是同一个）。

后续票在任一文件追加路由都会注册到同一个 router：`app/office/api.py` 同时导入两者。
"""
from __future__ import annotations

from app.office.api_feedback import router  # noqa: F401
