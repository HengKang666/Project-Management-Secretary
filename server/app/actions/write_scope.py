# -*- coding: utf-8 -*-
"""写操作的数据范围校验（AUTH-01）：平台侧按人拦截，不依赖随州接口权限。

- 复用 `office.policy.resolve_data_scope(actor, dataset_code=...)`（data_policy）。
- 只对已登记的数据集生效：数据集未导入（演示空状态/旧测试）时不改变旧行为；
  数据集存在后，无策略/无范围/无法确认目标组织一律拒绝（fail closed）。
- 目标组织从动作回读的业务对象里取（如工单 `powerCompanyId`）；org 比供电所，
  unit 比县公司，custom 按条件比对，all 直接放行。
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# 写动作 → 数据范围规格。目前完整闭环覆盖工单状态变更；后续动作按同一形状扩展即可。
SPECS: dict[str, dict] = {
    'workorder.update': {
        'dataset': 'suizhou__t_power_work_order',
        'object_type': 'work_order',
        'label': '工单',
        'org_fields': ['powerCompanyId', 'power_company_id', 'powerStationId',
                       'power_station_id', 'companyId', 'stationId'],
        'unit_fields': ['countyCompanyId', 'county_company_id', 'countyId', 'county_id'],
        'station_to_unit': True,
    },
}


def spec_for(action_id: str, object_type: str = '') -> dict | None:
    key = str(action_id or '').strip()
    if key in SPECS:
        return SPECS[key]
    ot = str(object_type or '').strip()
    for spec in SPECS.values():
        if ot and spec.get('object_type') == ot:
            return spec
    return None


def _first_int(facts: dict, fields: list[str]):
    for f in fields or []:
        v = facts.get(f)
        if v is None or v == '':
            continue
        try:
            return int(v)
        except (TypeError, ValueError):
            continue
    return None


def _org_names(ids) -> str:
    ids = [int(x) for x in (ids or [])]
    if not ids:
        return ''
    names: dict[int, str] = {}
    try:
        from app.services import identity

        identity._load_org_maps()
        for recs in identity.STATIONS_BY_DEPT.values():
            for rec in recs:
                names[int(rec['id'])] = rec.get('name') or ''
        for recs in identity.COUNTIES_BY_DEPT.values():
            for rec in recs:
                names.setdefault(int(rec['id']), rec.get('name') or '')
    except Exception:                                   # noqa: BLE001 - 仅用于美化错误文案
        pass
    return '、'.join('%s%s' % (i, ('（' + names[i] + '）') if names.get(i) else '')
                    for i in ids)


def _units_for_station(station_id) -> list[int]:
    """供电所 → 县公司 id（工单业务表没有县字段时兜底）。业务库只读。"""
    try:
        sid = int(station_id)
    except (TypeError, ValueError):
        return []
    try:
        from app.services import identity

        identity._load_org_maps()
        dept = None
        for d, recs in identity.STATIONS_BY_DEPT.items():
            if any(int(rec['id']) == sid for rec in recs):
                dept = int(d)
                break
        if not dept:
            return []
        chain = set(identity.dept_chain(dept))
        out: list[int] = []
        for d, recs in identity.COUNTIES_BY_DEPT.items():
            if int(d) in chain:
                for rec in recs:
                    cid = int(rec['id'])
                    if cid not in out:
                        out.append(cid)
        return out
    except Exception:                                   # noqa: BLE001
        return []


def _camel(field: str) -> str:
    parts = [p for p in str(field or '').split('_') if p]
    if not parts:
        return ''
    return parts[0] + ''.join(p[:1].upper() + p[1:] for p in parts[1:])


def _cond_ok(facts: dict, cond: dict) -> bool:
    field = str(cond.get('field') or '')
    op = str(cond.get('op') or '=')
    want = cond.get('value')
    actual = facts.get(field)
    if actual is None:
        actual = facts.get(_camel(field))
    if actual is None:
        return False
    if op in ('=', '=='):
        return str(actual) == str(want)
    if op == '!=':
        return str(actual) != str(want)
    if op in ('in', 'not_in'):
        vals = want if isinstance(want, (list, tuple, set)) else [want]
        vals = [str(x) for x in vals]
        hit = str(actual) in vals
        return hit if op == 'in' else not hit
    if op == 'between':
        try:
            lo, hi = want if isinstance(want, (list, tuple)) and len(want) == 2 else (None, None)
            a = float(actual)
            return lo is not None and hi is not None and float(lo) <= a <= float(hi)
        except (TypeError, ValueError):
            return False
    if op == 'is_null':
        return actual is None
    if op == 'like':
        return str(want or '').strip('%') in str(actual)
    return False


def _deny(spec: dict, message: str, *, reason: str, decision=None) -> dict:
    out = {
        'checked': True, 'allowed': False, 'reason': reason, 'message': message,
        'dataset_code': spec.get('dataset') or '', 'label': spec.get('label') or '对象',
    }
    if decision is not None:
        out.update({
            'policy_id': decision.policy_id, 'scope_kind': decision.scope_kind,
            'subject_type': decision.subject_type, 'subject_value': decision.subject_value,
            'org_ids': list(decision.org_ids or []), 'unit_ids': list(decision.unit_ids or []),
            'all_scope': bool(decision.all_scope),
        })
    return out


def check(actor, action_id: str, object_type: str = '',
          facts: dict | None = None) -> dict:
    """校验 actor 能否对该对象执行写动作；返回 {checked, allowed, reason, message, ...}。"""
    spec = spec_for(action_id, object_type)
    if spec is None:
        return {'checked': False, 'allowed': True, 'reason': 'NO_WRITE_SCOPE_SPEC'}
    dataset = spec.get('dataset') or ''
    label = spec.get('label') or '对象'
    from app.core.database import chat_engine
    from sqlalchemy import text

    try:
        with chat_engine.connect() as conn:
            exists = conn.execute(text(
                'SELECT 1 FROM office.ds_dataset WHERE code = :c'), {'c': dataset}).scalar()
    except Exception as exc:                            # noqa: BLE001 - 校验不可用按拒绝
        logger.warning('write scope dataset lookup failed: %s', exc)
        return _deny(spec, '数据范围校验暂不可用，未提交任何修改。', reason='SCOPE_UNAVAILABLE')
    if not exists:
        # 数据集尚未导入：旧能力/旧测试保持原行为（AUTH-01 在接入包导入后生效）
        return {'checked': False, 'allowed': True, 'reason': 'DATASET_NOT_REGISTERED',
                'dataset_code': dataset}
    try:
        from app.office import policy as office_policy

        decision = office_policy.resolve_data_scope(actor, dataset_code=dataset)
    except Exception as exc:                            # noqa: BLE001 - fail closed
        logger.warning('write scope resolve failed: %s', exc)
        return _deny(spec, '数据范围校验暂不可用，未提交任何修改。', reason='SCOPE_UNAVAILABLE')
    if not decision.allowed:
        why = decision.message or ('当前账号没有该%s所属数据集的数据范围授权' % label)
        return _deny(spec, '超出你的数据范围：%s；未提交任何修改。' % why,
                     reason=str(decision.reason or 'DATA_SCOPE_DENIED'), decision=decision)

    f = dict(facts or {})
    base = {
        'checked': True, 'allowed': True, 'reason': '', 'message': '',
        'dataset_code': dataset, 'label': label,
        'policy_id': decision.policy_id, 'scope_kind': decision.scope_kind,
        'subject_type': decision.subject_type, 'subject_value': decision.subject_value,
        'org_ids': list(decision.org_ids or []), 'unit_ids': list(decision.unit_ids or []),
        'all_scope': bool(decision.all_scope),
    }
    if decision.all_scope:
        return base
    kind = str(decision.scope_kind or '')
    if kind in ('org', 'dept', 'org_tree', 'dept_tree'):
        target = _first_int(f, spec.get('org_fields') or [])
        base['target_org_ids'] = [target] if target is not None else []
        allowed_ids = list(decision.org_ids or [])
        if target is None:
            return _deny(spec, '无法确认该%s的所属供电所，未提交任何修改。' % label,
                         reason='TARGET_ORG_UNKNOWN', decision=decision)
        if int(target) not in [int(x) for x in allowed_ids]:
            return _deny(spec, '超出你的数据范围：该%s属于供电所 %s，你只能操作 %s；'
                               '未提交任何修改。' % (
                                   label, _org_names([target]),
                                   _org_names(allowed_ids) or '（无）'),
                         reason='ORG_OUT_OF_SCOPE', decision=decision)
        return base
    if kind == 'unit':
        target_units: list[int] = []
        t = _first_int(f, spec.get('unit_fields') or [])
        if t is not None:
            target_units = [t]
        elif spec.get('station_to_unit'):
            org = _first_int(f, spec.get('org_fields') or [])
            target_units = _units_for_station(org) if org is not None else []
        base['target_unit_ids'] = target_units
        allowed_units = [int(x) for x in (decision.unit_ids or [])]
        if not target_units:
            return _deny(spec, '无法确认该%s的所属县公司，未提交任何修改。' % label,
                         reason='TARGET_UNIT_UNKNOWN', decision=decision)
        if not any(int(u) in allowed_units for u in target_units):
            return _deny(spec, '超出你的数据范围：该%s不属于你可操作的县公司；'
                               '未提交任何修改。' % label,
                         reason='UNIT_OUT_OF_SCOPE', decision=decision)
        return base
    if kind == 'custom':
        conds = list(decision.conditions or [])
        if not conds:
            return _deny(spec, '数据范围为自定义条件但未配置条件，未提交任何修改。',
                         reason='EMPTY_SCOPE', decision=decision)
        for cond in conds:
            if not _cond_ok(f, cond):
                return _deny(spec, '超出你的数据范围：该%s不满足你的数据范围条件；'
                                   '未提交任何修改。' % label,
                             reason='CUSTOM_OUT_OF_SCOPE', decision=decision)
        return base
    return _deny(spec, '不支持的数据范围类型（%s），未提交任何修改。' % kind,
                 reason='BAD_SCOPE_KIND', decision=decision)
