# -*- coding: utf-8 -*-
"""落库的一次性确认令牌（ACT-01 / 后端设计 §5.2）。

- 签发 `issue(...)`：写 `office.action_token`（jti、用户、动作、草稿/批次、对象、
  params_hash、state_hash、风险、二次确认、过期时间），返回与旧格式兼容的
  `base64(payload).hmac` 令牌（payload 多带一个 jti `j`）。
- 校验 `verify(...)`：验签名 + 查表；actor/action/params_hash 必须一致；
  `used`/`expired`/`revoked`/未二次确认分别给出 CONFIRM_USED / CONFIRM_EXPIRED /
  CONFIRM_INVALID / SECOND_CONFIRM_REQUIRED。
- 消费 `consume(jti)`：单条 `UPDATE ... WHERE status='active' AND used_at IS NULL
  AND expires_at > now() RETURNING ...`，原子一次性。
- 取消草稿/重新确认时 `revoke_for_draft(draft_id)` 把该草稿仍在 active 的令牌置 revoked。
- 兼容：`OFFICE_ALLOW_STATELESS_TOKEN=1` 时接受没有 jti 的旧无状态令牌（默认关）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import time
import uuid
from datetime import timezone

from sqlalchemy import text

from app.core.database import chat_engine

logger = logging.getLogger(__name__)

DEFAULT_TTL = 600


class TokenError(Exception):
    """确认令牌业务错（executor 转 ActionError 并写审计）。"""

    def __init__(self, status: int, code: str, message: str, reason: str = ''):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.reason = reason or code


def _ttl(value=None) -> int:
    if value is not None:
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            pass
    try:
        return max(1, int(os.getenv('OFFICE_CONFIRM_TTL') or DEFAULT_TTL))
    except ValueError:
        return DEFAULT_TTL


def _login(actor) -> str:
    if isinstance(actor, str):
        return actor.strip()
    if isinstance(actor, dict):
        return str(actor.get('login') or actor.get('username') or '').strip()
    return str(getattr(actor, 'username', '') or '').strip()


def _ex():
    from app.actions import executor
    return executor


def _allow_legacy() -> bool:
    return (os.getenv('OFFICE_ALLOW_STATELESS_TOKEN') or '').strip().lower() in (
        '1', 'true', 'yes', 'on')


def _row_out(row) -> dict:
    if row is None:
        return {}
    d = dict(row)
    for k in ('expires_at', 'used_at', 'second_confirmed_at', 'created_at'):
        v = d.get(k)
        if v is not None and hasattr(v, 'isoformat'):
            d[k] = v.isoformat()
    return d


def issue(actor, defn, params, *, draft_id: int | None = None, batch_id: str | None = None,
          object_type: str = '', object_id: str = '', state_hash: str = '',
          risk: str = '', need_second_confirm: bool = False,
          second_confirmed: bool = False, ttl: int | None = None) -> dict:
    """签发并落库令牌；返回 {confirm_token, jti, token_id, params_hash, state_hash, ...}。"""
    if need_second_confirm and not second_confirmed:
        raise TokenError(409, 'SECOND_CONFIRM_REQUIRED',
                         '该操作属于高风险（金额/批量/不可撤销），需要二次确认（second_ack=true）',
                         reason='second_confirm_required')
    ex = _ex()
    login = _login(actor)
    h = ex.params_hash(params)
    jti = str(uuid.uuid4())
    ttl_s = _ttl(ttl)
    try:
        with chat_engine.begin() as conn:
            row = conn.execute(text("""
                INSERT INTO office.action_token
                    (jti, actor_login, action_id, draft_id, batch_id, object_type,
                     object_id, params_hash, state_hash, risk, need_second_confirm,
                     second_confirmed_at, expires_at, status)
                VALUES (CAST(:j AS uuid), :u, :a, :d, CAST(:b AS uuid), :ot, :oi,
                        :ph, :sh, :risk, :ns,
                        CASE WHEN :sc THEN now() ELSE NULL END,
                        now() + (:ttl * interval '1 second'), 'active')
                RETURNING id, expires_at"""), {
                'j': jti, 'u': login, 'a': defn.action_id, 'd': draft_id,
                'b': batch_id, 'ot': object_type or '', 'oi': object_id or '',
                'ph': h, 'sh': state_hash or '', 'risk': risk or defn.risk,
                'ns': bool(need_second_confirm), 'sc': bool(second_confirmed),
                'ttl': ttl_s,
            }).mappings().first()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office token issue failed: %s', exc)
        raise TokenError(503, 'TOKEN_ISSUE_FAILED', '确认令牌签发失败，请稍后重试') from exc
    expires_at = row['expires_at']
    exp_epoch = int(expires_at.timestamp())
    payload = {'j': jti, 'u': login, 'a': defn.action_id, 'h': h,
               'e': exp_epoch, 'n': secrets.token_hex(6)}
    body = ex._b64(json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode('utf-8'))
    sig = ex._b64(hmac.new(ex._secret(), body.encode('ascii'), hashlib.sha256).digest())
    return {
        'action_id': defn.action_id,
        'confirm_token': body + '.' + sig,
        'jti': jti,
        'token_id': int(row['id']),
        'params_hash': h,
        'state_hash': state_hash or '',
        'expires_at': expires_at.astimezone(timezone.utc).isoformat()
        if hasattr(expires_at, 'astimezone') else str(expires_at),
        'expires_in': ttl_s,
        'need_second_confirm': bool(need_second_confirm),
        'second_confirmed': bool(second_confirmed),
    }


def get_by_jti(jti: str) -> dict:
    try:
        with chat_engine.connect() as conn:
            row = conn.execute(text("""
                SELECT id, jti, actor_login, action_id, draft_id, batch_id, object_type,
                       object_id, params_hash, state_hash, risk, need_second_confirm,
                       second_confirmed_at, expires_at, used_at, used_by, status,
                       created_at, (expires_at <= now()) AS is_expired
                FROM office.action_token WHERE jti = CAST(:j AS uuid)"""),
                {'j': str(jti)}).mappings().first()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office token lookup failed: %s', exc)
        return {}
    return _row_out(row)


def _decode(token: str, actor, defn, params) -> dict:
    ex = _ex()
    token = (token or '').strip()
    if not token:
        raise TokenError(409, 'CONFIRM_REQUIRED', '这个动作需要确认后才能执行（缺确认令牌）')
    try:
        body, sig = token.split('.', 1)
        expect = ex._b64(hmac.new(ex._secret(), body.encode('ascii'), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expect):
            raise ValueError('signature mismatch')
        payload = json.loads(ex._unb64(body).decode('utf-8'))
    except Exception as exc:                            # noqa: BLE001
        raise TokenError(409, 'CONFIRM_INVALID', '确认令牌无效，请重新确认',
                         reason='bad_signature') from exc
    login = _login(actor)
    if payload.get('u') != login or payload.get('a') != defn.action_id:
        raise TokenError(409, 'CONFIRM_INVALID', '确认令牌与当前账号或动作不符',
                         reason='actor_or_action_mismatch')
    if payload.get('h') != ex.params_hash(params):
        raise TokenError(409, 'CONFIRM_INVALID', '确认令牌不是针对这组参数签发的，请重新确认',
                         reason='params_mismatch')
    if int(payload.get('e') or 0) < int(time.time()):
        raise TokenError(409, 'CONFIRM_EXPIRED', '确认令牌已过期，请重新确认',
                         reason='expired')
    return payload


def verify(token: str, actor, defn, params, *, allow_used: bool = False) -> dict:
    """校验令牌并返回令牌行（`legacy=True` 表示兼容的无状态旧令牌）。"""
    payload = _decode(token, actor, defn, params)
    jti = payload.get('j')
    if not jti:
        if _allow_legacy():
            return {'legacy': True, 'jti': None, 'state_hash': '', 'object_type': '',
                    'object_id': '', 'need_second_confirm': False, 'draft_id': None}
        raise TokenError(409, 'CONFIRM_INVALID', '确认令牌无效，请重新确认',
                         reason='missing_jti')
    row = get_by_jti(str(jti))
    if not row:
        raise TokenError(409, 'CONFIRM_INVALID', '确认令牌无效，请重新确认',
                         reason='token_not_found')
    if row['actor_login'] != _login(actor) or row['action_id'] != defn.action_id:
        raise TokenError(409, 'CONFIRM_INVALID', '确认令牌与当前账号或动作不符',
                         reason='actor_or_action_mismatch')
    if row['params_hash'] != payload.get('h'):
        raise TokenError(409, 'CONFIRM_INVALID', '确认令牌不是针对这组参数签发的，请重新确认',
                         reason='params_mismatch')
    if row['used_at'] is not None or row['status'] == 'used':
        if allow_used:
            return row
        raise TokenError(409, 'CONFIRM_USED', '确认令牌已使用过，请重新确认后再提交',
                         reason='token_used')
    if row['status'] == 'revoked':
        raise TokenError(409, 'CONFIRM_INVALID', '确认令牌已撤销，请重新确认',
                         reason='token_revoked')
    if row['status'] == 'expired' or row.get('is_expired'):
        raise TokenError(409, 'CONFIRM_EXPIRED', '确认令牌已过期，请重新确认',
                         reason='expired')
    if row['status'] != 'active':
        raise TokenError(409, 'CONFIRM_INVALID', '确认令牌无效，请重新确认',
                         reason='bad_status')
    if row.get('need_second_confirm') and not row.get('second_confirmed_at'):
        raise TokenError(409, 'SECOND_CONFIRM_REQUIRED',
                         '该操作属于高风险，需要二次确认（second_ack=true）',
                         reason='second_confirm_required')
    return row


def consume(jti: str, actor) -> dict:
    """原子消费（一次性）：active + 未用 + 未过期 → used；否则按原因报错。"""
    login = _login(actor)
    try:
        with chat_engine.begin() as conn:
            row = conn.execute(text("""
                UPDATE office.action_token
                   SET status = 'used', used_at = now(), used_by = :u
                 WHERE jti = CAST(:j AS uuid) AND status = 'active'
                   AND used_at IS NULL AND expires_at > now()
                RETURNING id, jti, actor_login, action_id, draft_id, batch_id, object_type,
                          object_id, state_hash, need_second_confirm, second_confirmed_at"""),
                {'j': str(jti), 'u': login}).mappings().first()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office token consume failed: %s', exc)
        raise TokenError(503, 'TOKEN_CONSUME_FAILED', '确认令牌消费失败，请稍后重试') from exc
    if row is not None:
        return _row_out(row)
    cur = get_by_jti(jti)
    if not cur:
        raise TokenError(409, 'CONFIRM_INVALID', '确认令牌无效，请重新确认',
                         reason='token_not_found')
    if cur['used_at'] is not None or cur['status'] == 'used':
        raise TokenError(409, 'CONFIRM_USED', '确认令牌已使用过，请重新确认后再提交',
                         reason='token_used')
    if cur['status'] == 'revoked':
        raise TokenError(409, 'CONFIRM_INVALID', '确认令牌已撤销，请重新确认',
                         reason='token_revoked')
    if cur['status'] == 'expired' or cur.get('is_expired'):
        raise TokenError(409, 'CONFIRM_EXPIRED', '确认令牌已过期，请重新确认',
                         reason='expired')
    raise TokenError(409, 'CONFIRM_INVALID', '确认令牌无效，请重新确认',
                     reason='bad_status')


def revoke_for_draft(draft_id: int | None) -> int:
    """把某草稿仍在 active 的令牌全部置 revoked（重新确认/取消草稿时用）。"""
    if draft_id is None:
        return 0
    try:
        with chat_engine.begin() as conn:
            res = conn.execute(text("""
                UPDATE office.action_token SET status = 'revoked'
                 WHERE draft_id = :d AND status = 'active'"""), {'d': int(draft_id)})
            return int(res.rowcount or 0)
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office token revoke failed draft=%s: %s', draft_id, exc)
        return 0
