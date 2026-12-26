# -*- coding: utf-8 -*-
"""随州后台登录：秘书的登录改为**服务端转调**。

为什么这样做（2026-12-10）：
    员工密码的权威在随州（Spring + sa-token），秘书再算一遍哈希等于维护第二套
    「工号拼密码」规则；那条规则一旦随州调整就两边不一致，且本系统根本不需要知道密码。

接口（Fred 提供）：`POST {SUIZHOU_BASE_URL}/api/login/withoutCaptcha`，body：
    {"loginName": "...", "password": "..."}

响应形状**尚未联调**（等随州测试账号），这里按 SmartAdmin 系两种常见形状都收：
    {"code": 200, "data": {"token": "...", "loginName": "..."}}
    {"code": 1,   "data": {"token": "...", "loginName": "..."}}
取不到 loginName 就算失败——宁可登不上，也不能认错人。
"""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.core.config import settings

# 随州成功码（SmartAdmin 常见两种，别的一律当失败）
_OK_CODES = (0, 1, 200)
# 登录名可能出现在这些键里
_NAME_KEYS = ("loginName", "login_name", "username", "userName", "account", "login")

# 随州前端 encrypt.ts 的 SM4 密钥
_SM4_KEY = b"1024lab__1024lab"


def _encrypt_password(password: str) -> str:
    """按随州前端算法加密：SM4-ECB/PKCS7 → hex → Base64。"""
    padder = padding.PKCS7(128).padder()
    data = padder.update(password.encode()) + padder.finalize()
    enc = Cipher(algorithms.SM4(_SM4_KEY), modes.ECB()).encryptor()
    cipher_hex = (enc.update(data) + enc.finalize()).hex()
    return base64.b64encode(cipher_hex.encode()).decode()


class SuizhouAuthError(Exception):
    """随州登录失败。status 是给秘书接口用的 HTTP 状态码。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _post(url: str, payload: dict, timeout: float) -> tuple[int, str]:
    """唯一的 HTTP 出口：测试里 monkeypatch 它，不用起真随州。"""
    resp = httpx.post(url, json=payload, timeout=timeout,
                      headers={"Content-Type": "application/json"})
    return resp.status_code, resp.text


def _url() -> str:
    base = (settings.suizhou_base_url or "").strip().rstrip("/")
    path = (settings.suizhou_login_path or "").strip()
    if not path.startswith("/"):
        path = "/" + path
    return base + path


def _pick(d: Any, keys: tuple[str, ...]) -> Any:
    if not isinstance(d, dict):
        return None
    for k in keys:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _parse(body: str) -> dict:
    """从随州响应里取 loginName。取不到抛 BAD_RESPONSE。"""
    try:
        data = json.loads(body or "{}")
    except json.JSONDecodeError as exc:
        raise SuizhouAuthError(502, "SUIZHOU_BAD_RESPONSE", "随州返回的不是 JSON") from exc
    if not isinstance(data, dict):
        raise SuizhouAuthError(502, "SUIZHOU_BAD_RESPONSE", "随州返回格式不认识")

    code = data.get("code")
    if code is not None and int(code) not in _OK_CODES:
        msg = _pick(data, ("msg", "message", "error")) or "随州登录失败"
        raise SuizhouAuthError(401, "BAD_CREDENTIALS", msg)

    inner = data.get("data") if isinstance(data.get("data"), dict) else {}
    name = _pick(inner, _NAME_KEYS) or _pick(data, _NAME_KEYS)
    if not name:
        raise SuizhouAuthError(502, "SUIZHOU_BAD_RESPONSE",
                               "随州登录成功但没返回登录名（loginName）")
    return {"login_name": name, "token": _pick(inner, ("token", "tokenValue")) or ""}


def login(username: str, password: str) -> dict:
    """随州校验密码。成功返回 {"login_name": ..., "token": ...}，失败抛 SuizhouAuthError。"""
    if not (settings.suizhou_base_url or "").strip():
        raise SuizhouAuthError(503, "AUTH_NOT_CONFIGURED", "未配置随州登录地址")
    try:
        status, body = _post(_url(), {"loginName": username,
                                      "password": _encrypt_password(password),
                                      "loginDevice": 1},
                             float(settings.suizhou_login_timeout))
    except httpx.TimeoutException as exc:
        raise SuizhouAuthError(504, "SUIZHOU_TIMEOUT", "随州登录超时，请稍后重试") from exc
    except httpx.HTTPError as exc:
        raise SuizhouAuthError(503, "SUIZHOU_UNAVAILABLE",
                               "连不上随州登录服务：%s" % type(exc).__name__) from exc

    if status == 401:
        raise SuizhouAuthError(401, "BAD_CREDENTIALS", "用户名或密码错误")
    if status >= 500:
        raise SuizhouAuthError(502, "SUIZHOU_BAD_GATEWAY", "随州登录服务异常（HTTP %d）" % status)
    if status != 200:
        raise SuizhouAuthError(502, "SUIZHOU_BAD_GATEWAY",
                               "随州登录返回异常（HTTP %d）" % status)
    return _parse(body)
