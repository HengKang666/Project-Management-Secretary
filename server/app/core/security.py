"""密码哈希、JWT 签发校验、密钥脱敏。

设计要点
--------
1. 用户密码分两套来源：
   - **统一用户表 dlj_data.t_employee**（HR 系统维护，只读）：2026-12-10 起登录改为
     服务端转调随州（`services/suizhou_auth.py`），本系统**不再校验**员工密码，
     原先「password + '_' + uid.upper() + '_' + uid.lower()」那套拼法已删除。
   - 本地 bcrypt（历史遗留 / 测试）→ `verify_password`
2. JWT     ：PyJWT，HS256
"""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
import jwt

from app.core.config import settings

# ══════════════════════════════════════════════════════════════
#  密码
# ══════════════════════════════════════════════════════════════

_BCRYPT_MAX_BYTES = 72


def _prepare_password(password: str) -> bytes:
    """bcrypt 只支持前 72 字节，超长密码先做摘要以保证等效安全强度。"""
    raw = password.encode("utf-8")
    if len(raw) > _BCRYPT_MAX_BYTES:
        # 先 sha256 再 base64，得到定长 44 字节，避免静默截断
        return base64.b64encode(hashlib.sha256(raw).digest())
    return raw


def hash_password(password: str) -> str:
    """生成密码哈希（bcrypt，仅本地测试/遗留用途）。"""
    return bcrypt.hashpw(_prepare_password(password), bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, hashed: str) -> bool:
    """校验密码（bcrypt）。任何异常都视为校验失败。"""
    try:
        return bcrypt.checkpw(_prepare_password(password), hashed.encode())
    except (ValueError, TypeError):
        return False


# ══════════════════════════════════════════════════════════════
#  JWT
# ══════════════════════════════════════════════════════════════


def create_access_token(subject: str | int, extra: dict[str, Any] | None = None) -> str:
    """签发访问令牌。subject 为用户 id。

    ★ 密钥与载荷都绑当前现场（FR-LOGIN-001）：切库后密钥变、sid 也对不上，
      旧 token 必然失效 —— 用户必须重新登录，不会把 A 现场的身份带去 B 现场。
    """
    from app.core import site

    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(subject),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.access_token_expire_minutes)).timestamp()),
        "typ": "access",
        "sid": site.site_id(),
    }
    if extra:
        payload.update(extra)
    return jwt.encode(payload, site.jwt_key(), algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict[str, Any] | None:
    """解析访问令牌，失败返回 None（不抛异常，便于中间件处理）。"""
    from app.core import site

    try:
        payload = jwt.decode(token, site.jwt_key(), algorithms=[settings.jwt_algorithm])
    except jwt.PyJWTError:
        return None
    if str(payload.get("sid") or "") != site.site_id():
        return None
    return payload


# ══════════════════════════════════════════════════════════════
#  密钥脱敏展示
# ══════════════════════════════════════════════════════════════


def mask_secret(secret: str, keep_head: int = 6, keep_tail: int = 4) -> str:
    """脱敏展示，如 sk-ab****cd12。"""
    if not secret:
        return ""
    if len(secret) <= keep_head + keep_tail:
        return "*" * len(secret)
    return f"{secret[:keep_head]}{'*' * 6}{secret[-keep_tail:]}"
