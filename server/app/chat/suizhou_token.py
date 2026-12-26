# -*- coding: utf-8 -*-
"""随州登录态（sa-token）的服务端保管（W100）。

为什么要存：聊天附件要转调随州 `/api/support/file/upload`，那组接口认随州自己的
sa-token，不认本平台的 JWT。登录时随州会回一个 token，之前被丢掉了，于是上传永远
403/30007。现在按用户存下来，上传时服务端自己取，前端不用传明文。

存在哪：`ad_chat.suizhou_token`（一用户一行，聊天域的表，随 chat init 幂等建）。
比放进程缓存好的是**重启不丢**；比放本地文件好的是多进程/多实例一致、不进仓库。
过期：sa-token 默认 30 天，这里按 30 天记 `expires_at` 做兜底；真正的失效信号是
随州回 `30007 / 未登录`，那时立刻作废并让前端重新登录。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import text

from app.core.database import SessionLocalChat

TTL_DAYS = 30          # sa-token 默认超时时间（秒 2592000）


def save(login: str, token: str, ttl_days: int = TTL_DAYS) -> None:
    login = (login or '').strip()
    token = (token or '').strip()
    if not login or not token:
        return
    expire = datetime.now().astimezone() + timedelta(days=int(ttl_days))
    with SessionLocalChat.begin() as db:
        db.execute(text(
            'INSERT INTO ad_chat.suizhou_token (login, token, obtained_at, expires_at, updated_at) '
            'VALUES (:l, :t, now(), :e, now()) '
            'ON CONFLICT (login) DO UPDATE SET token = :t, obtained_at = now(), '
            '  expires_at = :e, updated_at = now()'),
            {'l': login, 't': token, 'e': expire})


def get(login: str) -> str:
    """取有效 token；没有或已过期返回空串（过期行顺手删掉）。"""
    login = (login or '').strip()
    if not login:
        return ''
    with SessionLocalChat.begin() as db:
        row = db.execute(text(
            'SELECT token, expires_at FROM ad_chat.suizhou_token WHERE login = :l'),
            {'l': login}).mappings().first()
        if row is None:
            return ''
        exp = row['expires_at']
        if exp is not None and exp <= datetime.now().astimezone():
            db.execute(text('DELETE FROM ad_chat.suizhou_token WHERE login = :l'), {'l': login})
            return ''
        return str(row['token'] or '')


def invalidate(login: str) -> None:
    login = (login or '').strip()
    if not login:
        return
    with SessionLocalChat.begin() as db:
        db.execute(text('DELETE FROM ad_chat.suizhou_token WHERE login = :l'), {'l': login})
