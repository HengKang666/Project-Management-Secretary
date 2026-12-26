# -*- coding: utf-8 -*-
"""业务动作执行器（T13；ACT-01 升级）：权限 → 参数 → 确认令牌 → 幂等 → 读状态 → 代调随州 → 七关 → 审计 → 超时对账。

ACT-01 改动：
- 权限：旧权限码 + 功能码（CORE-02）+ 工具策略（office.tool_policy）；**去掉 L2/L3 仅管理员硬限制**；
  管理员不代操作（始终用当前 JWT actor，没有 on_behalf_of）。
- 确认令牌：`office.action_token` 落库一次性（`app/office/tokens.py`），绑定用户/动作/对象/
  params_hash/state_hash，TTL 默认 600s；高风险（金额/批量/不可撤销/策略要求）需 `second_ack`。
- 状态关：带 state_hash 的执行先回读（`tool_def.read_tool_code`）比对，变了 → 409 STATE_CHANGED，
  不再写业务系统；令牌在状态校验通过后才原子消费。
- 七关：每次建了 `action_run` 的执行都写 7 行 `office.action_gate`（失败/跳过关也写）。
- 只调登记过的业务系统接口（`_http_call`），不直改业务库；超时只对账不重试。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timedelta

import httpx

from app.actions import registry, store, write_scope
from app.core.config import settings
from app.office import tokens as office_tokens
from app.office import tools as office_tools

logger = logging.getLogger(__name__)

CONFIRM_TTL = office_tokens.DEFAULT_TTL      # 默认 600s（env OFFICE_CONFIRM_TTL 可配）

GATE_CODES = {
    1: 'permission', 2: 'current_state', 3: 'rule', 4: 'preview_confirmed',
    5: 'execute', 6: 'result', 7: 'audit',
}


class ActionError(Exception):
    """带明确错误码的动作业务错（API 层转 HTTPException）。"""

    def __init__(self, status: int, code: str, message: str, extra: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra or {}


# ── 参数 ────────────────────────────────────────────────────────

def canonical(params) -> str:
    return json.dumps(params or {}, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def params_hash(params) -> str:
    return hashlib.sha256(canonical(params).encode('utf-8')).hexdigest()


def snapshot_hash(snapshot) -> str:
    """改前状态快照的哈希（与 params_hash 分开；能处理非 JSON 原生类型）。"""
    body = json.dumps(snapshot if snapshot is not None else {}, sort_keys=True,
                      ensure_ascii=False, separators=(',', ':'), default=str)
    return hashlib.sha256(body.encode('utf-8')).hexdigest()


def _check_value(value, spec: dict, name: str) -> None:
    if value is None:
        return
    ptype = spec.get('type')
    if ptype == 'string' and not isinstance(value, str):
        raise ActionError(400, 'ACTION_BAD_PARAMS', '参数 %s 应为字符串' % name)
    if ptype == 'integer' and (isinstance(value, bool) or not isinstance(value, int)):
        raise ActionError(400, 'ACTION_BAD_PARAMS', '参数 %s 应为整数' % name)
    if ptype == 'number' and (isinstance(value, bool) or not isinstance(value, (int, float))):
        raise ActionError(400, 'ACTION_BAD_PARAMS', '参数 %s 应为数字' % name)
    if ptype == 'boolean' and not isinstance(value, bool):
        raise ActionError(400, 'ACTION_BAD_PARAMS', '参数 %s 应为布尔值' % name)
    if ptype == 'array':
        if not isinstance(value, list):
            raise ActionError(400, 'ACTION_BAD_PARAMS', '参数 %s 应为数组' % name)
        items = spec.get('items') or {}
        for i, item in enumerate(value):
            _check_value(item, items, '%s[%d]' % (name, i))
        return
    if ptype == 'object':
        if not isinstance(value, dict):
            raise ActionError(400, 'ACTION_BAD_PARAMS', '参数 %s 应为对象' % name)
        props = spec.get('properties') or {}
        for key in value:
            if key not in props and not spec.get('additionalProperties', False):
                raise ActionError(400, 'ACTION_BAD_PARAMS', '不认识的参数：%s.%s' % (name, key))
        for key in spec.get('required') or []:
            if key not in value or value[key] is None:
                raise ActionError(400, 'ACTION_BAD_PARAMS', '缺少必填参数：%s.%s' % (name, key))
        for key, sub in value.items():
            if sub is not None and key in props:
                _check_value(sub, props[key], '%s.%s' % (name, key))
        return
    if 'enum' in spec and value not in spec['enum']:
        raise ActionError(400, 'ACTION_BAD_PARAMS', '参数 %s 只能取 %s' % (name, spec['enum']))
    if ptype in ('integer', 'number'):
        if 'min' in spec and value < spec['min']:
            raise ActionError(400, 'ACTION_BAD_PARAMS', '参数 %s 不能小于 %s' % (name, spec['min']))
        if 'max' in spec and value > spec['max']:
            raise ActionError(400, 'ACTION_BAD_PARAMS', '参数 %s 不能大于 %s' % (name, spec['max']))


def validate_params(defn: registry.ActionDef, params) -> dict:
    params = {} if params is None else params
    if not isinstance(params, dict):
        raise ActionError(400, 'ACTION_BAD_PARAMS', '参数必须是 JSON 对象')
    schema = defn.params_schema or {}
    props = schema.get('properties') or {}
    for name in params:
        if name not in props and not schema.get('additionalProperties', False):
            raise ActionError(400, 'ACTION_BAD_PARAMS', '不认识的参数：%s' % name)
    required = set(schema.get('required') or []) | {
        k for k, v in props.items() if isinstance(v, dict) and v.get('required')}
    missing = sorted(k for k in required if k not in params or params[k] is None)
    if missing:
        raise ActionError(400, 'ACTION_BAD_PARAMS', '缺少必填参数：%s' % '、'.join(missing))
    for name, value in params.items():
        if value is not None and name in props:
            _check_value(value, props[name], name)
    return dict(params)


# ── 签名小工具（令牌格式兼容旧客户端）──────────────────────────────────

def _secret() -> bytes:
    try:
        from app.core import site

        key = site.jwt_key()
    except Exception:                                # noqa: BLE001 - 现场未配置时退回静态密钥
        key = settings.jwt_secret
    return ('action-confirm:' + str(key)).encode('utf-8')


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode('ascii').rstrip('=')


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def _declared_batch_count(params) -> int:
    return sum(len(v) for v in (params or {}).values() if isinstance(v, list))


def _enforce_batch_limit(policy: dict | None, params) -> None:
    """工具策略的批量上限（默认且硬上限 20）：参数里的列表条目总数超过 → 400 BATCH_TOO_LARGE。"""
    if not policy:
        return
    limit = min(int(policy.get('max_batch') or 20), 20)
    if _declared_batch_count(params) > limit:
        raise ActionError(400, 'BATCH_TOO_LARGE', '单次批量最多 %d 条' % limit)


def _check_permission(actor, defn: registry.ActionDef) -> dict | None:
    """旧权限码 + 工具策略 + CORE-02 功能码；不再有 L2/L3 仅管理员限制。返回策略判定。"""
    perms = getattr(actor, 'permissions', None) or set()
    if defn.permission and defn.permission not in perms:
        raise ActionError(403, 'ACTION_FORBIDDEN',
                          '没有执行这个动作的权限（需要 %s）' % defn.permission)
    pol = office_tools.policy_for(actor, defn)
    if pol is not None and not pol.get('allow'):
        raise ActionError(403, 'ACTION_FORBIDDEN',
                          '工具策略不允许（%s）' % (pol.get('reason') or 'POLICY_DENY'))
    fn = getattr(defn, 'function_code', '') or ''
    if fn:
        from app.office import policy as office_policy

        if not office_policy.function_allowed(actor, fn):
            raise ActionError(403, 'ACTION_FORBIDDEN',
                              '没有这个动作的功能权限（需要 %s）' % fn)
    return pol


def issue_confirm(actor, action_id: str, params=None, *, second_ack: bool = False,
                  draft_id: int | None = None, batch_id: str | None = None,
                  object_type: str | None = None,
                  object_id: str | None = None, state_hash: str | None = None) -> dict:
    """签发确认令牌（落库一次性）；返回 {confirm_token, token_id, jti, params_hash, ...}。

    `state_hash` 不传（None）且是带 `read_tool_code` 的写工具、本人有随州登录态时，
    先回读当前状态并绑 state_hash；显式传入（含 ''）则按传入值（草稿确认已自行回读）。
    """
    defn = registry.get(action_id)
    if defn is None:
        raise ActionError(404, 'ACTION_NOT_FOUND', '动作没有注册：%s' % action_id)
    pol = _check_permission(actor, defn)
    params = validate_params(defn, params)
    _enforce_batch_limit(pol, params)
    row = office_tools.tool_row(action_id)
    need = office_tools.needs_second_confirm(defn, row, params, pol)
    if need and not second_ack:
        raise ActionError(409, 'SECOND_CONFIRM_REQUIRED',
                          '该操作属于高风险（金额/批量/不可撤销），需要二次确认（second_ack=true）')
    ot, oid = office_tools.object_identity(defn, row, params)
    if state_hash is None:
        state_hash = ''
        read_code = str((row or {}).get('read_tool_code') or
                        getattr(defn, 'read_tool_code', '') or '')
        if read_code and defn.need_confirm:
            from app.chat import suizhou_token

            if suizhou_token.get(actor.username):
                snap = read_current_state(actor, action_id, params, defn=defn, row=row)
                state_hash = snapshot_hash(snap)
                # AUTH-01：签发确认令牌前先按本人数据范围核对目标对象（读现状后判）
                scope_ot = str((office_tools.tool_row(action_id) or {}).get('object_type') or
                               getattr(defn, 'object_type', '') or '')
                scope_res = write_scope.check(actor, action_id, scope_ot,
                                              {**(snap or {}), **(params or {})})
                if scope_res.get('checked') and not scope_res.get('allowed'):
                    raise ActionError(403, 'ACTION_FORBIDDEN',
                                      scope_res.get('message') or '超出你的数据范围，未提交任何修改',
                                      extra={'data_scope': scope_res})
    try:
        tk = office_tokens.issue(
            actor, defn, params, draft_id=draft_id, batch_id=batch_id,
            object_type=(object_type if object_type is not None else ot),
            object_id=(object_id if object_id is not None else oid),
            state_hash=state_hash or '', risk=defn.risk,
            need_second_confirm=need, second_confirmed=bool(second_ack and need))
    except office_tokens.TokenError as exc:
        raise ActionError(exc.status, exc.code, exc.message) from exc
    tk['need_second_confirm'] = need
    return tk


# ── 改前状态回读 ────────────────────────────────────────────────────────

def read_current_state(actor, action_id: str, params: dict, *, defn=None,
                       row=None) -> dict:
    """按 tool_def.read_tool_code 回读当前状态（只读业务接口），返回快照数据。"""
    defn = defn or registry.get(action_id)
    if defn is None:
        raise ActionError(404, 'ACTION_NOT_FOUND', '动作没有注册：%s' % action_id)
    row = row if row is not None else office_tools.tool_row(action_id)
    code = str((row or {}).get('read_tool_code') or getattr(defn, 'read_tool_code', '') or '')
    if not code:
        return None
    read_defn = registry.get(code)
    if read_defn is None:
        raise ActionError(422, 'STATE_CHECK_FAILED',
                          '状态回读动作没有注册：%s' % code)
    read_params = office_tools.read_params_for(defn, row, params)
    read_params = validate_params(read_defn, read_params)
    from app.chat import suizhou_token

    stoken = suizhou_token.get(actor.username)
    if not stoken:
        raise ActionError(401, 'SUIZHOU_LOGIN_REQUIRED',
                          '需要重新登录并授权随州账号（当前账号没有随州登录态）')
    try:
        http_status, text = _http_call(read_defn, read_params, stoken)
    except httpx.TimeoutException as exc:
        raise ActionError(503, 'ACTION_UNAVAILABLE', '读取当前状态超时（%s）' % code) from exc
    except httpx.HTTPError as exc:
        raise ActionError(503, 'ACTION_UNAVAILABLE',
                          '读取当前状态失败：%s' % type(exc).__name__) from exc
    parsed = _parse(http_status, text)
    if parsed['auth_error']:
        suizhou_token.invalidate(actor.username)
        raise ActionError(401, 'SUIZHOU_LOGIN_REQUIRED', '需要重新登录并授权随州账号（当前账号的随州登录态已失效），未执行写操作')
    if parsed.get('perm_error'):
        raise ActionError(403, 'ACTION_FORBIDDEN',
                          '本人没有这个动作的业务权限：%s' % (parsed.get('msg') or '无权限'))
    if not parsed['ok']:
        raise ActionError(422, 'STATE_CHECK_FAILED',
                          '读取当前状态失败：%s' % (parsed.get('msg') or '业务系统拒绝'))
    data = parsed.get('data')
    return data if data is not None else {}


# ── HTTP 代调（唯一的对外出口；测试里 monkeypatch `_http`）──────────────

def _url(path: str) -> str:
    base = (settings.suizhou_base_url or '').strip().rstrip('/')
    if not base:
        raise ActionError(503, 'ACTION_UNAVAILABLE', '未配置随州地址（SUIZHOU_BASE_URL）')
    return base + path


def _http(method: str, url: str, *, params=None, token: str = '',
          timeout: float = 10.0) -> tuple[int, str]:
    headers = {'Authorization': 'Bearer %s' % token} if token else {}
    method = method.upper()
    clean = {k: v for k, v in (params or {}).items() if v is not None}
    if method == 'GET':
        resp = httpx.request(method, url, params=clean or None, headers=headers, timeout=timeout)
    else:
        resp = httpx.request(method, url, json=clean or None, headers=headers, timeout=timeout)
    return resp.status_code, resp.text


def _http_call(defn: registry.ActionDef, params: dict, token: str) -> tuple[int, str]:
    """按动作声明的 params_in 走 query / json；POST+query 时把参数拼到 URL 上。"""
    spec = defn.http or {}
    method = str(spec.get('method') or 'GET').upper()
    clean = {k: v for k, v in (params or {}).items() if v is not None}
    mode = str(spec.get('params_in') or ('query' if method == 'GET' else 'json'))
    url = _url(spec['path'])
    if mode == 'query' and method != 'GET':
        if clean:
            from urllib.parse import urlencode

            url += ('&' if '?' in url else '?') + urlencode(clean)
        return _http(method, url, token=token, timeout=defn.timeout_s)
    return _http(method, url, params=clean, token=token, timeout=defn.timeout_s)


def _parse(status: int, text: str) -> dict:
    """随州 ResponseDTO：{code, msg, ok, data}；也兼容裸 JSON。"""
    try:
        data = json.loads(text or '{}')
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        code = data.get('code')
        msg = str(data.get('msg') or data.get('message') or data.get('errorMsg') or '')
        auth_error = status in (401, 403) or code == 30007 or '登录' in msg
        perm_error = (not auth_error) and (code == 30005 or ('权限' in msg))
        ok = False
        if not auth_error and not perm_error and status < 400:
            flag = data.get('ok')
            if flag is True or code in (0, 1, 200) or (flag is None and code is None):
                ok = True
        payload = data.get('data') if 'data' in data else data
        return {'ok': ok, 'auth_error': auth_error, 'perm_error': perm_error,
                'code': code, 'msg': msg, 'data': payload if ok else None}
    auth_error = status in (401, 403)
    ok = status < 400 and not auth_error
    return {'ok': ok, 'auth_error': auth_error, 'perm_error': False, 'code': None,
            'msg': '' if ok else ('HTTP %d' % status), 'data': data if ok else None}


def _summary(value, cap: int = 500) -> str:
    if value is None:
        return ''
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:                            # noqa: BLE001
            text = str(value)
    return text[:cap]


def _clip_params(params: dict) -> dict:
    out = {}
    for k, v in (params or {}).items():
        out[k] = v[:200] if isinstance(v, str) and len(v) > 200 else v
    return out


def _audit(db, actor, defn: registry.ActionDef, *, params: dict, key: str, run_id: int,
           result: str, elapsed_ms: int = 0, http_status: int | None = None,
           summary: str = '', extra: dict | None = None, request=None) -> bool:
    from app.services import audit as audit_svc

    detail = {
        'action_id': defn.action_id, 'risk': defn.risk,
        'params': _clip_params(params), 'params_hash': params_hash(params),
        'idempotency_key': key, 'http_status': http_status,
        'elapsed_ms': int(elapsed_ms), 'result_summary': summary,
    }
    if extra:
        detail.update(extra)
    try:
        audit_svc.log_action(db, actor=actor, action=defn.audit_code, resource_type='action',
                             resource_id=run_id, resource_name=defn.action_id,
                             detail=detail, result=result, request=request)
        db.commit()
        return True
    except Exception as exc:                            # noqa: BLE001 - 业务已成功不回滚
        logger.warning('action audit failed %s: %s', defn.action_id, exc)
        try:
            db.rollback()
        except Exception:                               # noqa: BLE001
            pass
        return False


def _audit_token(db, actor, defn, params, exc: office_tokens.TokenError) -> None:
    """令牌失败（重放/篡改/过期）审计：token.replay / token.invalid。"""
    from app.services import audit as audit_svc

    action = 'token.replay' if exc.code == 'CONFIRM_USED' else 'token.invalid'
    try:
        audit_svc.log_action(
            db, actor=actor, action=action, resource_type='action_token',
            resource_name=defn.action_id[:250],
            detail={'action_id': defn.action_id, 'params_hash': params_hash(params),
                    'code': exc.code, 'reason': exc.reason, 'message': exc.message},
            result='denied')
        db.commit()
    except Exception as e:                              # noqa: BLE001
        logger.warning('token audit failed: %s', e)
        try:
            db.rollback()
        except Exception:                               # noqa: BLE001
            pass


def _write_gates(run_id: int, gates: dict[int, tuple[str, str, dict]]) -> None:
    """写七关（1..7 全写；失败/跳过的关也写）。失败只 warning，不影响业务结果。"""
    from sqlalchemy import text

    from app.core.database import chat_engine

    try:
        with chat_engine.begin() as conn:
            for no in range(1, 8):
                code = GATE_CODES[no]
                st, detail = 'skipped', {}
                if no in gates:
                    code = gates[no][0] or code
                    st = gates[no][1] or 'skipped'
                    detail = gates[no][2] if len(gates[no]) > 2 else {}
                conn.execute(text("""
                    INSERT INTO office.action_gate
                        (action_run_id, gate_no, gate_code, status, detail)
                    VALUES (:r, :n, :c, :s, CAST(:d AS jsonb))
                    ON CONFLICT (action_run_id, gate_no) DO UPDATE
                       SET gate_code = EXCLUDED.gate_code, status = EXCLUDED.status,
                           detail = EXCLUDED.detail"""), {
                    'r': int(run_id), 'n': no, 'c': code, 's': st,
                    'd': json.dumps(detail or {}, ensure_ascii=False, default=str),
                })
    except Exception as exc:                            # noqa: BLE001
        logger.warning('action_gate write failed run=%s: %s', run_id, exc)


def _after_run(run_id: int, gates: dict, *, before=None, after=None,
               audit_ok: bool = False, audit_detail: dict | None = None) -> None:
    try:
        store.update_snapshots(run_id, before=before, after=after)
    except Exception as exc:                            # noqa: BLE001
        logger.warning('action_run snapshot update failed run=%s: %s', run_id, exc)
    gates[7] = ('audit', 'passed' if audit_ok else 'failed', audit_detail or {})
    _write_gates(run_id, gates)


def _state_out(defn: registry.ActionDef, row: dict, *, deduped: bool) -> dict:
    out = {
        'action_id': defn.action_id,
        'run_id': int(row['id']),
        'status': row['status'],
        'http_status': row.get('http_status'),
        'deduped': deduped,
    }
    if row['status'] == 'success':
        out['data'] = row.get('result')
    elif row['status'] == 'failed':
        out['error'] = row.get('error') or ''
    elif row['status'] == 'unknown':
        out['reconcile'] = row.get('reconcile')
        out['message'] = '执行结果未知（超时），已触发对账查询，未重试原请求'
    elif row['status'] == 'running':
        out['message'] = '同一幂等键的请求正在执行'
    return out


def _replay(db, actor, defn: registry.ActionDef, row: dict, *, params: dict, key: str,
            request=None) -> dict:
    if row['status'] == 'running':
        raise ActionError(409, 'ACTION_IN_PROGRESS', '同一幂等键的请求正在执行，请稍后再试')
    _audit(db, actor, defn, params=params, key=key, run_id=int(row['id']),
           result='deduped', elapsed_ms=0, http_status=row.get('http_status'),
           summary=_summary({'first_status': row['status'], 'result': row.get('result')}),
           extra={'deduped': True}, request=request)
    return _state_out(defn, row, deduped=True)


def _reconcile(defn: registry.ActionDef, token: str, params: dict) -> dict:
    """超时后的对账查询（只读）；不重试原写请求。"""
    spec = defn.reconcile
    if not spec:
        return {'performed': False, 'reason': '动作未声明对账查询'}
    method = str(spec.get('method') or 'GET').upper()
    try:
        status, text = _http(method, _url(spec['path']), params=params, token=token,
                             timeout=defn.timeout_s)
        parsed = _parse(status, text)
        return {'performed': True, 'method': method, 'http_status': status,
                'ok': bool(parsed['ok']), 'data': parsed.get('data') if parsed['ok'] else None,
                'summary': _summary(parsed.get('data') if parsed['ok'] else parsed.get('msg'))}
    except Exception as exc:                         # noqa: BLE001 - 对账失败不能吞掉 unknown 状态
        return {'performed': True, 'method': method, 'ok': False,
                'error': type(exc).__name__}


def _initial_gates(policy: dict | None, defn, params: dict, token_row: dict | None,
                   draft_id: int | None) -> dict:
    return {
        1: ('permission', 'passed', {
            'permission_code': defn.permission, 'function_code': getattr(defn, 'function_code', ''),
            'policy_id': (policy or {}).get('policy_id'),
            'policy_allow': (policy or {}).get('allow'),
        }),
        2: ('current_state', 'skipped', {}),
        3: ('rule', 'skipped', {'reason': 'not_evaluated'}),
        4: ('preview_confirmed', 'passed' if token_row else 'skipped', {
            'token_id': token_row.get('id') if token_row else None,
            'jti': token_row.get('jti') if token_row else None,
            'draft_id': draft_id,
            'state_hash': (token_row or {}).get('state_hash') or '',
            'second_confirmed': bool((token_row or {}).get('second_confirmed_at')),
            'legacy': bool((token_row or {}).get('legacy')),
        }),
        5: ('execute', 'skipped', {}),
        6: ('result', 'skipped', {}),
        7: ('audit', 'skipped', {}),
    }


def execute(db, actor, action_id: str, params=None, confirm_token: str = '',
            idempotency_key: str = '', request=None, *, draft_id: int | None = None) -> dict:
    """执行一个已注册动作：返回 {action_id, run_id, status, deduped, ...}。"""
    defn = registry.get(action_id)
    if defn is None:
        raise ActionError(404, 'ACTION_NOT_FOUND', '动作没有注册：%s' % action_id)
    policy = _check_permission(actor, defn)
    params = validate_params(defn, params)
    _enforce_batch_limit(policy, params)
    key = (idempotency_key or '').strip()

    store.ensure_schema()
    existing = store.find_by_key(actor.username, defn.action_id, key) if key else None

    token_row: dict | None = None
    if defn.need_confirm:
        try:
            token_row = office_tokens.verify(confirm_token, actor, defn, params,
                                             allow_used=existing is not None)
        except office_tokens.TokenError as exc:
            _audit_token(db, actor, defn, params, exc)
            raise ActionError(exc.status, exc.code, exc.message) from exc

    if existing is not None:
        # 重放时若携带的是新签发的 active 令牌，也一并消费掉（避免留作换幂等键再写一次）
        if (token_row and not token_row.get('legacy')
                and token_row.get('used_at') is None
                and token_row.get('status') == 'active'):
            try:
                office_tokens.consume(str(token_row['jti']), actor)
            except office_tokens.TokenError as exc:
                _audit_token(db, actor, defn, params, exc)
                raise ActionError(exc.status, exc.code, exc.message) from exc
        return _replay(db, actor, defn, existing, params=params, key=key, request=request)
    if not key and defn.risk != 'L0':
        raise ActionError(400, 'IDEMPOTENCY_KEY_REQUIRED', '写操作必须带 idempotency_key')

    from app.chat import suizhou_token

    stoken = suizhou_token.get(actor.username)
    if not stoken:
        raise ActionError(401, 'SUIZHOU_LOGIN_REQUIRED', '需要重新登录并授权随州账号（当前账号的随州登录态已失效），未执行写操作')

    tool_row = office_tools.tool_row(defn.action_id)
    ot, oid = office_tools.object_identity(defn, tool_row, params)
    run_id = store.insert_running(
        action_id=defn.action_id, actor_login=actor.username,
        idempotency_key=key, params=params, params_hash=params_hash(params),
        draft_id=draft_id, token_id=(token_row or {}).get('id') if token_row else None,
        object_type=(token_row or {}).get('object_type') or ot,
        object_id=(token_row or {}).get('object_id') or oid,
        batch_id=(token_row or {}).get('batch_id') if token_row else None)
    if run_id is None:                               # 并发撞了同幂等键
        existing = store.find_by_key(actor.username, defn.action_id, key)
        if existing is None:
            raise ActionError(409, 'ACTION_IN_PROGRESS', '同一幂等键的请求正在执行，请稍后再试')
        return _replay(db, actor, defn, existing, params=params, key=key, request=request)

    gates = _initial_gates(policy, defn, params, token_row, draft_id)
    audit_extra = {
        'draft_id': draft_id,
        'token_id': (token_row or {}).get('id') if token_row else None,
        'object_type': ot, 'object_id': oid,
        'state_hash': (token_row or {}).get('state_hash') or '',
        'batch_id': (token_row or {}).get('batch_id') if token_row else None,
        'function_code': getattr(defn, 'function_code', ''),
        'policy_id': (policy or {}).get('policy_id'),
        'before_snapshot': None,
    }

    before_state = None
    need_state = bool((token_row or {}).get('state_hash')) and bool(
        (tool_row or {}).get('read_tool_code') or getattr(defn, 'read_tool_code', ''))
    if need_state:
        try:
            before_state = read_current_state(actor, defn.action_id, params,
                                              defn=defn, row=tool_row)
            current_hash = snapshot_hash(before_state)
        except ActionError as exc:
            store.finish(run_id, status='failed', error='STATE_CHECK_FAILED', elapsed_ms=0)
            gates[2] = ('current_state', 'failed', {'error': exc.message,
                                                    'code': exc.code})
            audit_ok = _audit(db, actor, defn, params=params, key=key, run_id=run_id,
                              result='failed', summary='状态回读失败：%s' % exc.message,
                              extra=audit_extra, request=request)
            _after_run(run_id, gates, before=None, audit_ok=audit_ok)
            raise
        if current_hash != str(token_row.get('state_hash') or ''):
            gates[2] = ('current_state', 'failed', {
                'changed': True, 'expected_state_hash': token_row.get('state_hash'),
                'current_state_hash': current_hash,
            })
            store.finish(run_id, status='failed', error='STATE_CHANGED', elapsed_ms=0)
            audit_extra['before_snapshot'] = _summary(before_state)
            audit_ok = _audit(db, actor, defn, params=params, key=key, run_id=run_id,
                              result='failed',
                              summary='业务状态已变化，未写入（STATE_CHANGED）',
                              extra=audit_extra, request=request)
            _after_run(run_id, gates, before=before_state, audit_ok=audit_ok)
            raise ActionError(409, 'STATE_CHANGED', '业务状态已变化，请重新预览确认后再提交')
        gates[2] = ('current_state', 'passed', {
            'state_hash': current_hash, 'object_type': ot, 'object_id': oid})
        audit_extra['before_snapshot'] = _summary(before_state)
    elif (tool_row or {}).get('read_tool_code') or getattr(defn, 'read_tool_code', ''):
        gates[2] = ('current_state', 'skipped', {'reason': 'no state_hash in token'})

    # AUTH-01：写前数据范围（平台侧按人拦截；执行前用刚回读的对象组织重新判）
    scope_ot = (token_row or {}).get('object_type') or ot or getattr(defn, 'object_type', '')
    if write_scope.spec_for(defn.action_id, scope_ot):
        if before_state is None and ((tool_row or {}).get('read_tool_code')
                                     or getattr(defn, 'read_tool_code', '')):
            try:
                before_state = read_current_state(actor, defn.action_id, params,
                                                  defn=defn, row=tool_row)
                gates[2] = ('current_state', 'passed', {
                    'state_hash': (token_row or {}).get('state_hash') or '',
                    'object_type': ot, 'object_id': oid, 'scope_only': True})
            except ActionError as exc:
                store.finish(run_id, status='failed', error='STATE_CHECK_FAILED',
                             elapsed_ms=0)
                gates[2] = ('current_state', 'failed', {'error': exc.message,
                                                        'code': exc.code})
                audit_ok = _audit(db, actor, defn, params=params, key=key, run_id=run_id,
                                  result='failed',
                                  summary='读取对象组织失败：%s' % exc.message,
                                  extra=audit_extra, request=request)
                _after_run(run_id, gates, before=None, audit_ok=audit_ok)
                raise
        scope_res = write_scope.check(actor, defn.action_id, scope_ot,
                                      {**(before_state or {}), **(params or {})})
        if scope_res.get('checked'):
            if not scope_res.get('allowed'):
                gates[1] = ('permission', 'failed', {
                    'permission_code': defn.permission,
                    'function_code': getattr(defn, 'function_code', ''),
                    'policy_id': (policy or {}).get('policy_id'),
                    'policy_allow': (policy or {}).get('allow'),
                    'data_scope': scope_res,
                })
                store.finish(run_id, status='failed', error='DATA_SCOPE_DENIED',
                             elapsed_ms=0)
                audit_extra['before_snapshot'] = _summary(before_state)
                audit_ok = _audit(db, actor, defn, params=params, key=key, run_id=run_id,
                                  result='failed',
                                  summary='超出数据范围：%s' % (scope_res.get('message') or ''),
                                  extra={**audit_extra, 'data_scope': scope_res},
                                  request=request)
                _after_run(run_id, gates, before=before_state, audit_ok=audit_ok,
                           audit_detail={'data_scope_denied': True})
                if draft_id:
                    try:
                        office_tokens.revoke_for_draft(int(draft_id))
                    except Exception:                   # noqa: BLE001 - 撤销失败不挡拒绝
                        pass
                raise ActionError(403, 'ACTION_FORBIDDEN',
                                  scope_res.get('message') or '超出你的数据范围，未提交任何修改',
                                  extra={'data_scope': scope_res})
            gates[1] = ('permission', 'passed', {
                'permission_code': defn.permission,
                'function_code': getattr(defn, 'function_code', ''),
                'policy_id': (policy or {}).get('policy_id'),
                'policy_allow': (policy or {}).get('allow'),
                'data_scope': scope_res,
            })

    # QA-FIX-03 P1-1：第 3 关规则（执行前用真实改前+改后重新求值，命中阻断规则不提交）
    from app.actions import rule_gate

    ot_for_rule = (token_row or {}).get('object_type') or ot or ''
    if defn.risk == 'L0':
        gates[3] = ('rule', 'passed', {'read_only': True, 'checked': 0,
                                       'object_type': ot_for_rule})
    else:
        rule_facts = rule_gate.merge_facts(before_state, params)
        if draft_id and not isinstance(before_state, dict):
            try:
                from app.actions import drafts as _drafts

                _row = _drafts.get_row(int(draft_id))
                _pv = (_row or {}).get('preview')
                if isinstance(_pv, dict) and isinstance(_pv.get('before'), dict):
                    rule_facts = rule_gate.merge_facts(_pv.get('before'), params)
            except Exception:                           # noqa: BLE001 - 读草稿失败不挡规则求值
                pass
        rule_res = rule_gate.evaluate(actor, rule_facts, ot_for_rule)
        gates[3] = ('rule', rule_gate.gate_status(rule_res), {
            'blocked': bool(rule_res.get('blocked')), 'object_type': ot_for_rule,
            'checked': len(rule_res.get('checked_rules') or []),
            'findings': rule_res.get('findings') or [],
            'errors': rule_res.get('errors') or [],
            'basis': rule_res.get('basis') or {},
        })
        if rule_res.get('blocked'):
            findings = rule_res.get('findings') or []
            msg = '命中阻断规则：' + '；'.join(
                str(f.get('message') or f.get('rule_code') or '') for f in findings[:3])
            store.finish(run_id, status='failed', error='WRITE_BLOCKED_BY_RULE', elapsed_ms=0)
            audit_ok = _audit(db, actor, defn, params=params, key=key, run_id=run_id,
                              result='failed', summary=msg, extra=audit_extra, request=request)
            _after_run(run_id, gates, before=before_state, audit_ok=audit_ok,
                       audit_detail={'rule_blocked': True})
            raise ActionError(409, 'WRITE_BLOCKED_BY_RULE', msg, extra={
                'rule_blocked': True, 'rule_findings': findings,
                'basis': rule_res.get('basis') or {},
                'rule_errors': rule_res.get('errors') or [],
            })

    if defn.need_confirm and not (token_row or {}).get('legacy'):
        try:
            consumed = office_tokens.consume(str(token_row['jti']), actor)
            token_row.update(consumed)
            gates[4] = ('preview_confirmed', 'passed', {
                'token_id': token_row.get('id'), 'jti': token_row.get('jti'),
                'draft_id': draft_id,
                'state_hash': token_row.get('state_hash') or '',
                'second_confirmed': bool(token_row.get('second_confirmed_at')),
                'consumed': True,
            })
        except office_tokens.TokenError as exc:
            _audit_token(db, actor, defn, params, exc)
            gates[4] = ('preview_confirmed', 'failed', {'code': exc.code,
                                                        'reason': exc.reason})
            store.finish(run_id, status='failed', error=exc.code, elapsed_ms=0)
            audit_ok = _audit(db, actor, defn, params=params, key=key, run_id=run_id,
                              result='failed', summary='令牌校验失败：%s' % exc.message,
                              extra=audit_extra, request=request)
            _after_run(run_id, gates, before=before_state, audit_ok=audit_ok)
            raise ActionError(exc.status, exc.code, exc.message) from exc

    started = time.monotonic()
    try:
        http_status, text = _http_call(defn, params, stoken)
    except httpx.TimeoutException:
        elapsed = int((time.monotonic() - started) * 1000)
        store.finish(run_id, status='unknown', error='timeout', elapsed_ms=elapsed)
        reconcile = _reconcile(defn, stoken, params)
        store.set_reconcile(run_id, reconcile)
        gates[5] = ('execute', 'failed', {'timeout': True, 'http_out': 'timeout',
                                          'timeout_s': defn.timeout_s})
        gates[6] = ('result', 'warned', {'status': 'unknown',
                                         'reconcile_performed': reconcile.get('performed')})
        audit_ok = _audit(db, actor, defn, params=params, key=key, run_id=run_id,
                          result='unknown', elapsed_ms=elapsed,
                          summary=_summary(reconcile, 500),
                          extra={**audit_extra,
                                 'reconcile_performed': reconcile.get('performed')},
                          request=request)
        _after_run(run_id, gates, before=before_state, audit_ok=audit_ok)
        return {'action_id': defn.action_id, 'run_id': run_id, 'status': 'unknown',
                'deduped': False, 'reconcile': reconcile,
                'message': '执行超时，结果未知，已触发对账查询，未重试原请求'}
    except httpx.HTTPError as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        store.finish(run_id, status='failed', error=type(exc).__name__, elapsed_ms=elapsed)
        gates[5] = ('execute', 'failed', {'error': type(exc).__name__})
        gates[6] = ('result', 'failed', {'status': 'failed'})
        audit_ok = _audit(db, actor, defn, params=params, key=key, run_id=run_id,
                          result='failed', elapsed_ms=elapsed,
                          summary='连不上业务系统：%s' % type(exc).__name__,
                          extra=audit_extra, request=request)
        _after_run(run_id, gates, before=before_state, audit_ok=audit_ok)
        raise ActionError(503, 'ACTION_UNAVAILABLE',
                          '连不上业务系统：%s' % type(exc).__name__) from exc

    elapsed = int((time.monotonic() - started) * 1000)
    parsed = _parse(http_status, text)
    if parsed['auth_error']:
        suizhou_token.invalidate(actor.username)
        store.finish(run_id, status='failed', http_status=http_status,
                     error='SUIZHOU_LOGIN_REQUIRED', elapsed_ms=elapsed)
        gates[5] = ('execute', 'failed', {'http_status': http_status,
                                          'error': 'SUIZHOU_LOGIN_REQUIRED'})
        gates[6] = ('result', 'failed', {'status': 'failed'})
        audit_ok = _audit(db, actor, defn, params=params, key=key, run_id=run_id,
                          result='failed', http_status=http_status, elapsed_ms=elapsed,
                          summary='随州登录态失效', extra=audit_extra, request=request)
        _after_run(run_id, gates, before=before_state, audit_ok=audit_ok)
        raise ActionError(401, 'SUIZHOU_LOGIN_REQUIRED', '需要重新登录并授权随州账号（当前账号的随州登录态已失效），未执行写操作')
    if parsed.get('perm_error'):
        msg = parsed.get('msg') or '没有操作权限'
        store.finish(run_id, status='failed', http_status=http_status, error=msg,
                     elapsed_ms=elapsed)
        gates[5] = ('execute', 'passed', {'http_status': http_status})
        gates[6] = ('result', 'failed', {'status': 'failed', 'reason': 'BUSINESS_FORBIDDEN',
                                         'message': msg})
        audit_ok = _audit(db, actor, defn, params=params, key=key, run_id=run_id,
                          result='failed', http_status=http_status, elapsed_ms=elapsed,
                          summary='本人无权限：%s' % msg, extra=audit_extra, request=request)
        _after_run(run_id, gates, before=before_state, audit_ok=audit_ok)
        raise ActionError(403, 'ACTION_FORBIDDEN', '本人没有这个动作的业务权限：%s' % msg)
    if parsed['ok']:
        after = parsed.get('data')
        store.finish(run_id, status='success', http_status=http_status,
                     result=after, elapsed_ms=elapsed)
        summary = _summary(after) or (
            '已执行 %s（HTTP %s，%s）' % (defn.action_id, http_status, parsed.get('msg') or 'ok'))
        gates[5] = ('execute', 'passed', {'http_status': http_status,
                                          'elapsed_ms': elapsed})
        gates[6] = ('result', 'passed', {'status': 'success'})
        audit_ok = _audit(db, actor, defn, params=params, key=key, run_id=run_id,
                          result='success', http_status=http_status, elapsed_ms=elapsed,
                          summary=summary,
                          extra={**audit_extra, 'after_snapshot': _summary(after)},
                          request=request)
        _after_run(run_id, gates, before=before_state, after=after,
                   audit_ok=audit_ok, audit_detail={'audit_action': defn.audit_code})
        return {'action_id': defn.action_id, 'run_id': run_id, 'status': 'success',
                'http_status': http_status, 'data': after, 'deduped': False}

    msg = parsed.get('msg') or ('业务系统返回 HTTP %d' % http_status)
    store.finish(run_id, status='failed', http_status=http_status, error=msg,
                 elapsed_ms=elapsed)
    gates[5] = ('execute', 'passed', {'http_status': http_status})
    gates[6] = ('result', 'failed', {'status': 'failed', 'message': msg})
    audit_ok = _audit(db, actor, defn, params=params, key=key, run_id=run_id,
                      result='failed', http_status=http_status, elapsed_ms=elapsed,
                      summary=_summary(msg), extra=audit_extra, request=request)
    _after_run(run_id, gates, before=before_state, audit_ok=audit_ok)
    out = {'action_id': defn.action_id, 'run_id': run_id, 'status': 'failed',
           'http_status': http_status, 'error': msg, 'deduped': False}
    return out
