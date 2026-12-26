# -*- coding: utf-8 -*-
"""配置变更 office.config_change（FB-02）：draft→evaluated→approved→published→rolled_back/rejected。

- 发布：把候选/手工变更合并进目标版本表（metric_version、rule_version、ds_object_map、
  intent_rule、tool_def、kb.document、cfg.prompt_text、org_memory），保留旧版本；再按域调用
  CORE-01 `office.config.publish_domains_detail` 生成 cfg_release/cfg_active；回写 config_change。
- 回滚：按 config_change.diff 里记录的 before/applied 还原目标生效版本，再优先
  `office.config.rollback_release(前一批次)` 把 cfg_active 指回旧快照（前一批次含目标域之外的域时
  改为按还原后的表重新 publish，避免误回滚别的域）；新建 config_change(rollback_of)，原单置
  rolled_back；关联 case 回 fixing（reopen_count+1）并通知反馈人。
- 审计：config.change / config.publish / config.rollback（resource_type='config_change'）、
  feedback.correction、feedback.case。
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone

from sqlalchemy import text

from app.core.database import chat_engine
from app.office import feedback_events as FE
from app.office import feedback_notify
from app.office.feedback_events import FeedbackError

logger = logging.getLogger(__name__)

CHANGE_KINDS = ('metric', 'rule', 'mapping', 'synonym', 'intent_rule', 'prompt',
                'retrieval', 'tool', 'doc', 'role_template', 'config')
STATUSES = ('draft', 'evaluated', 'approved', 'published', 'rolled_back', 'rejected')
EFFECTIVES = ('next_request', 'next_deploy')
ADMIN_FUNCTION = 'office.admin.feedback'

TARGET_DOMAINS = {
    'metric': ('metrics', 'data_access'),
    'rule': ('rules',),
    'mapping': ('data_access',),
    'synonym': ('data_access',),
    'intent_rule': ('routes',),
    'tool': ('tools',),
    'prompt': (),
    'doc': (),
    'role_template': (),
    'config': (),
    'retrieval': (),
}
_TARGET_CHANGE_KIND = {
    'metric': 'metric', 'rule': 'rule', 'mapping': 'mapping', 'synonym': 'synonym',
    'intent_rule': 'intent_rule', 'prompt': 'prompt', 'retrieval': 'retrieval',
    'tool': 'tool', 'doc': 'doc', 'role_template': 'role_template', 'config': 'config',
}


def _dumps(value) -> str:
    return json.dumps(FE.jsonable(value if value is not None else {}),
                      ensure_ascii=False, default=str)


def _jsonable(value):
    return FE.jsonable(value)


def _iso(v):
    return FE.iso(v)


def _login(user) -> str:
    return FE._login_of(user)


def _is_admin(user) -> bool:
    try:
        from app.office import policy
        return bool(policy.function_allowed(user, ADMIN_FUNCTION))
    except Exception as exc:                                # noqa: BLE001
        logger.warning('config_change function check failed: %s', exc)
        return False


def _require_admin(user):
    if not _is_admin(user):
        raise FeedbackError(403, 'FUNCTION_FORBIDDEN',
                            '缺少功能权限：%s' % ADMIN_FUNCTION)


def _fmt(row) -> dict:
    if not row:
        return {}
    out = dict(row)
    for key in ('created_at', 'updated_at', 'approved_at', 'published_at'):
        out[key] = _iso(out.get(key))
    return out


def _load(conn, change_id: int, *, for_update: bool = False):
    sql = 'SELECT * FROM office.config_change WHERE id = :i'
    if for_update:
        sql += ' FOR UPDATE'
    return conn.execute(text(sql), {'i': int(change_id)}).mappings().first()


# ── 创建 / 评测 / 审核 / 驳回 ──────────────────────────────────────────

def create_change(user, body: dict) -> int:
    _require_admin(user)
    body = body if isinstance(body, dict) else {}
    login = _login(user)
    correction_id = body.get('correction_id')
    try:
        correction_id = int(correction_id) if correction_id not in (None, '') else None
    except (TypeError, ValueError):
        raise FeedbackError(400, 'CONFIG_BAD_CORRECTION', 'correction_id 必须是整数')
    with chat_engine.begin() as conn:
        correction = None
        if correction_id:
            correction = conn.execute(text(
                'SELECT * FROM office.correction_candidate WHERE id = :i'),
                {'i': correction_id}).mappings().first()
            if not correction:
                raise FeedbackError(404, 'CORRECTION_NOT_FOUND',
                                    '没有这条纠错候选：%s' % correction_id)
            if str(correction.get('status') or '') != 'approved':
                raise FeedbackError(409, 'CORRECTION_STATE',
                                    '只有 approved 候选可以创建配置变更（当前：%s）'
                                    % correction.get('status'))
        target_type = str(body.get('target_type') or
                          (correction or {}).get('target_type') or '').strip()
        change_kind = str(body.get('change_kind') or
                          _TARGET_CHANGE_KIND.get(target_type, '') or '').strip()
        if change_kind not in CHANGE_KINDS:
            raise FeedbackError(400, 'CONFIG_BAD_KIND', '不支持的 change_kind：%s' % change_kind)
        target_code = str(body.get('target_code') if body.get('target_code') is not None
                          else (correction or {}).get('target_code') or '')
        case_id = body.get('case_id') if body.get('case_id') is not None else (
            (correction or {}).get('case_id'))
        try:
            case_id = int(case_id) if case_id not in (None, '') else None
        except (TypeError, ValueError):
            case_id = None
        effective = str(body.get('effective') or 'next_request').strip()
        if effective not in EFFECTIVES:
            raise FeedbackError(400, 'CONFIG_BAD_EFFECTIVE',
                                'effective 只能是 next_request/next_deploy')
        diff = {}
        if isinstance(body.get('diff'), dict):
            diff.update(body['diff'])
        if correction:
            diff.setdefault('before', correction.get('before_snapshot') or {})
            diff.setdefault('after', correction.get('after_snapshot') or {})
            diff.setdefault('target_id', correction.get('target_id'))
            diff.setdefault('kind', correction.get('kind') or '')
        if isinstance(body.get('after_snapshot'), dict):
            diff['after'] = body['after_snapshot']
        if isinstance(body.get('before_snapshot'), dict):
            diff['before'] = body['before_snapshot']
        if body.get('target_id') is not None:
            try:
                diff['target_id'] = int(body.get('target_id'))
            except (TypeError, ValueError):
                diff['target_id'] = None
        from_version = str(body.get('from_version') if body.get('from_version') is not None
                           else ((correction or {}).get('base_version') or ''))
        to_version = str(body.get('to_version') or '')
        row = conn.execute(text(
            'INSERT INTO office.config_change (change_kind, target_type, target_code, '
            'from_version, to_version, diff, summary, reason, case_id, correction_id, '
            "eval_result, status, effective, requested_by, created_at, updated_at) "
            "VALUES (:k, :tt, :tc, :fv, :tv, CAST(:diff AS jsonb), :summary, :reason, "
            " :case_id, :corr, '{}'::jsonb, 'draft', :eff, :by, now(), now()) RETURNING id"),
            {'k': change_kind, 'tt': target_type, 'tc': target_code, 'fv': from_version,
             'tv': to_version, 'diff': _dumps(diff),
             'summary': str(body.get('summary') or '')[:1000],
             'reason': str(body.get('reason') or '')[:2000],
             'case_id': case_id, 'corr': correction_id, 'eff': effective,
             'by': login}).mappings().first()
        change_id = int(row['id'])
        if correction_id:
            conn.execute(text(
                'UPDATE office.correction_candidate SET config_change_id = :c, '
                'updated_at = now() WHERE id = :i'),
                {'c': change_id, 'i': correction_id})
    _audit('config.change', user, change_id, 'create',
           {'change_kind': change_kind, 'target_type': target_type,
            'target_code': target_code, 'case_id': case_id, 'correction_id': correction_id,
            'status': 'draft'})
    return change_id


def evaluate_change(user, change_id: int, body: dict | None = None) -> dict:
    _require_admin(user)
    body = body if isinstance(body, dict) else {}
    login = _login(user)
    with chat_engine.begin() as conn:
        row = _load(conn, change_id, for_update=True)
        if not row:
            raise FeedbackError(404, 'CONFIG_CHANGE_NOT_FOUND',
                                '没有这条配置变更：%s' % change_id)
        if str(row.get('status') or '') != 'draft':
            raise FeedbackError(409, 'CONFIG_STATE',
                                '只有 draft 可以评测（当前：%s）' % row.get('status'))
        eval_run_id = body.get('eval_run_id')
        try:
            eval_run_id = int(eval_run_id) if eval_run_id not in (None, '') else None
        except (TypeError, ValueError):
            raise FeedbackError(400, 'CONFIG_BAD_EVAL', 'eval_run_id 必须是整数')
        result = body.get('eval_result')
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except (ValueError, TypeError):
                raise FeedbackError(400, 'CONFIG_BAD_EVAL', 'eval_result 必须是对象')
        result = dict(result) if isinstance(result, dict) else {}
        if body.get('passed') is not None:
            result['passed'] = bool(body.get('passed'))
        if eval_run_id is not None:
            result.setdefault('eval_run_id', eval_run_id)
        if eval_run_id is None and not result:
            result = {'gate': 'not_run', 'evaluated_by': login,
                      'note': '未提供自动回归结果（EVAL-01 未交付），转人工审核'}
        updated = conn.execute(text(
            "UPDATE office.config_change SET status = 'evaluated', eval_run_id = :run, "
            'eval_result = CAST(:res AS jsonb), updated_at = now() WHERE id = :i '
            'RETURNING *'),
            {'run': eval_run_id, 'res': _dumps(result), 'i': int(change_id)}).mappings().first()
    _audit('config.change', user, change_id, 'evaluate',
           {'status': 'evaluated', 'eval_run_id': eval_run_id,
            'eval_result': result})
    return _fmt(updated)


def approve_change(user, change_id: int, body: dict | None = None) -> dict:
    _require_admin(user)
    login = _login(user)
    with chat_engine.begin() as conn:
        row = _load(conn, change_id, for_update=True)
        if not row:
            raise FeedbackError(404, 'CONFIG_CHANGE_NOT_FOUND',
                                '没有这条配置变更：%s' % change_id)
        if str(row.get('status') or '') != 'evaluated':
            raise FeedbackError(409, 'CONFIG_STATE',
                                '只有 evaluated 可以审核（当前：%s）' % row.get('status'))
        er = row.get('eval_result') or {}
        if isinstance(er, dict) and er.get('passed') is False:
            raise FeedbackError(409, 'CONFIG_EVAL_FAILED', '回归评测未通过，不能批准')
        updated = conn.execute(text(
            "UPDATE office.config_change SET status = 'approved', approved_by = :by, "
            'approved_at = now(), updated_at = now() WHERE id = :i RETURNING *'),
            {'by': login, 'i': int(change_id)}).mappings().first()
    _audit('config.change', user, change_id, 'approve', {'status': 'approved'})
    return _fmt(updated)


def reject_change(user, change_id: int, body: dict | None = None) -> dict:
    _require_admin(user)
    body = body if isinstance(body, dict) else {}
    login = _login(user)
    reason = str(body.get('reason') or body.get('note') or '').strip()
    with chat_engine.begin() as conn:
        row = _load(conn, change_id, for_update=True)
        if not row:
            raise FeedbackError(404, 'CONFIG_CHANGE_NOT_FOUND',
                                '没有这条配置变更：%s' % change_id)
        if str(row.get('status') or '') not in ('draft', 'evaluated', 'approved'):
            raise FeedbackError(409, 'CONFIG_STATE',
                                '当前状态不能驳回：%s' % row.get('status'))
        diff = dict(row.get('diff') or {})
        diff['reject_reason'] = reason[:1000]
        updated = conn.execute(text(
            "UPDATE office.config_change SET status = 'rejected', "
            'diff = CAST(:diff AS jsonb), updated_at = now() WHERE id = :i RETURNING *'),
            {'diff': _dumps(diff), 'i': int(change_id)}).mappings().first()
        case_id = row.get('case_id')
        if case_id:
            c = conn.execute(text('SELECT * FROM office.feedback_case WHERE id = :i FOR UPDATE'),
                             {'i': int(case_id)}).mappings().first()
            if c and str(c.get('status') or '') not in ('published', 'rejected'):
                conn.execute(text(
                    "UPDATE office.feedback_case SET status = 'fixing', "
                    'fixing_at = COALESCE(fixing_at, now()), updated_at = now() WHERE id = :i'),
                    {'i': int(case_id)})
    _audit('config.change', user, change_id, 'reject',
           {'status': 'rejected', 'reason': reason[:500], 'case_id': row.get('case_id')})
    if row.get('case_id'):
        _audit('feedback.case', user, row.get('case_id'), 'config_rejected',
               {'from': 'verified', 'to': 'fixing', 'note': reason[:300],
                'config_change_id': int(change_id)}, resource_type='feedback_case')
        feedback_notify.notify_case(
            int(row['case_id']),
            '你的反馈处理单 #%s 的修改未通过评审，已退回继续处理。' % row['case_id'])
    return _fmt(updated)


# ── 发布 ────────────────────────────────────────────────────────────────

def _metric_current(conn, target_id=None, target_code=''):
    from app.office import corrections
    return corrections._metric_current(conn, target_id, target_code)


def _rule_current(conn, target_id=None, target_code=''):
    from app.office import corrections
    return corrections._rule_current(conn, target_id, target_code)


def _apply_target(conn, target_type: str, target_code: str, target_id, after: dict,
                  change_row, login: str) -> dict:
    """在调用方事务里把变更合并进目标版本表；返回 applied/from_version/to_version/domains。"""
    tt = str(target_type or '')
    after = after if isinstance(after, dict) else {}
    note = str((change_row or {}).get('summary') or '')[:500]
    if tt == 'metric':
        d, v = _metric_current(conn, target_id, target_code)
        if not d:
            raise FeedbackError(404, 'METRIC_NOT_FOUND', '指标不存在：%s' % target_code)
        base = dict(v) if v else {}
        def pick(key, default=None):
            return after[key] if key in after else base.get(key, default)
        formula = str(pick('formula', '') or '').strip()
        if not formula:
            raise FeedbackError(400, 'CORRECTION_BAD_AFTER', '指标版本缺 formula')
        version_no = int(conn.execute(text(
            'SELECT COALESCE(MAX(version_no), 0) + 1 FROM office.metric_version '
            'WHERE metric_id = :m'), {'m': int(d['id'])}).scalar() or 1)
        new_v = conn.execute(text(
            'INSERT INTO office.metric_version (metric_id, version_no, status, formula, '
            'source_refs, dimensions, filters, time_field, org_field, unit, frequency, '
            'synonyms, owner_login, confirmed_by, confirmed_at, published_by, '
            'published_at, effective_from, change_note, created_at, updated_at) '
            "VALUES (:m, :v, 'published', :formula, CAST(:sr AS jsonb), CAST(:dim AS jsonb), "
            " CAST(:flt AS jsonb), :tf, :of, :unit, :freq, CAST(:syn AS jsonb), :owner, "
            ' :by, now(), :by, now(), now(), :note, now(), now()) RETURNING id, version_no'),
            {'m': int(d['id']), 'v': version_no, 'formula': formula,
             'sr': _dumps(pick('source_refs', [])), 'dim': _dumps(pick('dimensions', [])),
             'flt': _dumps(pick('filters', [])), 'tf': str(pick('time_field', '') or ''),
             'of': str(pick('org_field', '') or ''), 'unit': str(pick('unit', '') or '')[:32],
             'freq': str(pick('frequency', '') or '')[:16],
             'syn': _dumps(pick('synonyms', [])), 'owner': str(pick('owner_login', '') or ''),
             'by': login, 'note': note}).mappings().first()
        conn.execute(text(
            "UPDATE office.metric_version SET status = 'retired', updated_at = now() "
            "WHERE metric_id = :m AND id <> :n AND status = 'published'"),
            {'m': int(d['id']), 'n': int(new_v['id'])})
        conn.execute(text(
            'UPDATE office.metric_def SET current_version_id = :n, status = \'active\', '
            'name = COALESCE(:name, name), definition = COALESCE(:def, definition), '
            'category = COALESCE(:cat, category), owner_login = COALESCE(:owner, owner_login), '
            'updated_at = now() WHERE id = :m'),
            {'n': int(new_v['id']), 'name': (str(after.get('name')) if after.get('name') is not None else None),
             'def': (str(after.get('definition')) if after.get('definition') is not None else None),
             'cat': (str(after.get('category')) if after.get('category') is not None else None),
             'owner': (str(after.get('owner_login')) if after.get('owner_login') is not None else None),
             'm': int(d['id'])})
        return {'applied': {'new_version_id': int(new_v['id']),
                            'previous_version_id': int(v['id']) if v else None,
                            'metric_id': int(d['id'])},
                'from_version': str(v.get('version_no') if v else ''),
                'to_version': str(new_v['version_no']),
                'domains': list(TARGET_DOMAINS['metric'])}
    if tt == 'rule':
        d, v = _rule_current(conn, target_id, target_code)
        if not d:
            raise FeedbackError(404, 'RULE_NOT_FOUND', '规则不存在：%s' % target_code)
        base = dict(v) if v else {}
        def rpick(key, default=None):
            return after[key] if key in after else base.get(key, default)
        severity = str(rpick('severity', 'warn') or 'warn')
        if severity not in ('info', 'warn', 'critical'):
            severity = 'warn'
        version_no = int(conn.execute(text(
            'SELECT COALESCE(MAX(version_no), 0) + 1 FROM office.rule_version '
            'WHERE rule_id = :r'), {'r': int(d['id'])}).scalar() or 1)
        new_v = conn.execute(text(
            'INSERT INTO office.rule_version (rule_id, version_no, status, condition, '
            'threshold, severity, message_template, suggestion, basis_doc_id, '
            'basis_clause, trigger, measure_refs, owner_login, confirmed_by, confirmed_at, '
            'published_by, published_at, effective_from, change_note, created_at, updated_at) '
            "VALUES (:r, :v, 'published', CAST(:cond AS jsonb), CAST(:thr AS jsonb), "
            " :sev, :mt, :sug, :bd, :bc, CAST(:trg AS jsonb), CAST(:mr AS jsonb), :owner, "
            ' :by, now(), :by, now(), now(), :note, now(), now()) RETURNING id, version_no'),
            {'r': int(d['id']), 'v': version_no, 'cond': _dumps(rpick('condition', {})),
             'thr': _dumps(rpick('threshold', {})), 'sev': severity,
             'mt': str(rpick('message_template', '') or ''),
             'sug': str(rpick('suggestion', '') or ''),
             'bd': rpick('basis_doc_id'), 'bc': str(rpick('basis_clause', '') or '')[:120],
             'trg': _dumps(rpick('trigger', {})), 'mr': _dumps(rpick('measure_refs', [])),
             'owner': str(rpick('owner_login', '') or ''), 'by': login, 'note': note}
        ).mappings().first()
        conn.execute(text(
            "UPDATE office.rule_version SET status = 'retired', updated_at = now() "
            "WHERE rule_id = :r AND id <> :n AND status = 'published'"),
            {'r': int(d['id']), 'n': int(new_v['id'])})
        kind = str(after.get('kind')) if after.get('kind') is not None else None
        if kind and kind not in ('prescreen', 'alert', 'quality'):
            kind = None
        scope = _dumps(after.get('scope')) if after.get('scope') is not None else None
        conn.execute(text(
            'UPDATE office.rule_def SET current_version_id = :n, status = \'active\', '
            'name = COALESCE(:name, name), kind = COALESCE(:kind, kind), '
            'scope = COALESCE(CAST(:scope AS jsonb), scope), '
            'owner_login = COALESCE(:owner, owner_login), updated_at = now() WHERE id = :r'),
            {'n': int(new_v['id']),
             'name': (str(after.get('name')) if after.get('name') is not None else None),
             'kind': kind, 'scope': scope,
             'owner': (str(after.get('owner_login')) if after.get('owner_login') is not None else None),
             'r': int(d['id'])})
        return {'applied': {'new_version_id': int(new_v['id']),
                            'previous_version_id': int(v['id']) if v else None,
                            'rule_id': int(d['id'])},
                'from_version': str(v.get('version_no') if v else ''),
                'to_version': str(new_v['version_no']),
                'domains': list(TARGET_DOMAINS['rule'])}
    if tt in ('mapping', 'synonym'):
        object_type = str(after.get('object_type') or
                          ('synonym' if tt == 'synonym' else 'mapping'))
        dataset_id = after.get('source_dataset_id')
        try:
            dataset_id = int(dataset_id) if dataset_id not in (None, '') else None
        except (TypeError, ValueError):
            dataset_id = None
        source_field = str(after.get('source_field') or '')
        source_value = str(after.get('source_value') or target_code or '').strip()
        canonical_name = str(after.get('canonical_name') or
                             after.get('canonical_key') or source_value).strip()
        canonical_key = str(after.get('canonical_key') or canonical_name).strip()
        if not source_value or not canonical_name:
            raise FeedbackError(400, 'CORRECTION_BAD_AFTER',
                                '映射纠错需要 source_value 和 canonical_name')
        closed = conn.execute(text(
            'UPDATE office.ds_object_map SET effective_to = now(), updated_at = now() '
            'WHERE object_type = :ot AND source_field = :sf AND source_value = :sv '
            'AND effective_to IS NULL AND source_dataset_id IS NOT DISTINCT FROM :ds '
            'RETURNING id'),
            {'ot': object_type, 'sf': source_field, 'sv': source_value,
             'ds': dataset_id}).scalars().all()
        new_m = conn.execute(text(
            'INSERT INTO office.ds_object_map (object_type, source_dataset_id, '
            'source_field, source_value, canonical_key, canonical_name, effective_from, '
            'owner_login, note, created_at, updated_at) '
            "VALUES (:ot, :ds, :sf, :sv, :ck, :cn, now(), :owner, :note, now(), now()) "
            'RETURNING id'),
            {'ot': object_type, 'ds': dataset_id, 'sf': source_field, 'sv': source_value,
             'ck': canonical_key, 'cn': canonical_name,
             'owner': str(after.get('owner_login') or ''),
             'note': str(after.get('note') or note or '')[:500]}).mappings().first()
        return {'applied': {'new_id': int(new_m['id']),
                            'closed_ids': [int(x) for x in closed]},
                'from_version': str(int(closed[0])) if closed else '',
                'to_version': str(int(new_m['id'])),
                'domains': list(TARGET_DOMAINS[tt])}
    if tt == 'intent_rule':
        existing = None
        if target_id:
            existing = conn.execute(text('SELECT * FROM office.intent_rule WHERE id = :i'),
                                    {'i': int(target_id)}).mappings().first()
        if not existing and target_code:
            existing = conn.execute(text('SELECT * FROM office.intent_rule WHERE code = :c'),
                                    {'c': str(target_code)}).mappings().first()
        fields = ('code', 'name', 'intent_code', 'module', 'examples', 'keywords',
                  'required_slots', 'slot_spec', 'capabilities', 'priority', 'enabled',
                  'config')
        json_fields = ('examples', 'keywords', 'required_slots', 'slot_spec',
                       'capabilities', 'config')
        if existing:
            base = dict(existing)
            vals = {k: (after[k] if k in after else base.get(k)) for k in fields}
            vals['code'] = str(vals.get('code') or target_code or base.get('code') or '')
            vals['intent_code'] = str(vals.get('intent_code') or 'ask')
            vals['enabled'] = 1 if vals.get('enabled') in (True, 1, '1', 'true') else 0
            try:
                vals['priority'] = int(vals.get('priority') if vals.get('priority') is not None else 100)
            except (TypeError, ValueError):
                vals['priority'] = 100
            non_json = {}
            for k in fields:
                if k in json_fields:
                    continue
                if k in ('priority', 'enabled'):
                    non_json[k] = vals.get(k)
                else:
                    non_json[k] = str(vals.get(k) or '')
            updated = conn.execute(text(
                'UPDATE office.intent_rule SET code = :code, name = :name, '
                'intent_code = :intent_code, module = :module, examples = CAST(:examples AS jsonb), '
                'keywords = CAST(:keywords AS jsonb), required_slots = CAST(:required_slots AS jsonb), '
                'slot_spec = CAST(:slot_spec AS jsonb), capabilities = CAST(:capabilities AS jsonb), '
                'priority = :priority, enabled = :enabled, config = CAST(:config AS jsonb), '
                'version_no = version_no + 1, updated_by = :by, updated_at = now() '
                'WHERE id = :i RETURNING id, version_no'),
                {**non_json,
                 **{k: _dumps(vals.get(k) if vals.get(k) is not None else
                              ([] if k in ('examples', 'keywords', 'required_slots',
                                           'capabilities') else {}))
                    for k in json_fields},
                 'by': login, 'i': int(existing['id'])}).mappings().first()
            return {'applied': {'intent_rule_id': int(existing['id']),
                                'before_version': int(existing.get('version_no') or 1),
                                'new_version': int(updated['version_no'])},
                    'from_version': str(existing.get('version_no') or ''),
                    'to_version': str(updated['version_no']),
                    'domains': list(TARGET_DOMAINS['intent_rule'])}
        code = str(after.get('code') or target_code or '').strip()
        if not code:
            raise FeedbackError(400, 'CORRECTION_BAD_AFTER', 'intent_rule 缺 code')
        vals = {k: after.get(k) for k in fields}
        new_r = conn.execute(text(
            'INSERT INTO office.intent_rule (code, name, intent_code, module, examples, '
            'keywords, required_slots, slot_spec, capabilities, priority, enabled, config, '
            'version_no, updated_by, created_at, updated_at) '
            "VALUES (:code, :name, :intent_code, :module, CAST(:examples AS jsonb), "
            " CAST(:keywords AS jsonb), CAST(:required_slots AS jsonb), CAST(:slot_spec AS jsonb), "
            " CAST(:capabilities AS jsonb), :priority, :enabled, CAST(:config AS jsonb), "
            ' 1, :by, now(), now()) RETURNING id'),
            {'code': code, 'name': str(vals.get('name') or code),
             'intent_code': str(vals.get('intent_code') or 'ask'),
             'module': str(vals.get('module') or ''),
             'examples': _dumps(vals.get('examples') or []),
             'keywords': _dumps(vals.get('keywords') or []),
             'required_slots': _dumps(vals.get('required_slots') or []),
             'slot_spec': _dumps(vals.get('slot_spec') or {}),
             'capabilities': _dumps(vals.get('capabilities') or []),
             'priority': int(vals.get('priority') or 100),
             'enabled': 1 if vals.get('enabled') in (None, True, 1, '1', 'true') else 0,
             'config': _dumps(vals.get('config') or {}), 'by': login}).mappings().first()
        return {'applied': {'intent_rule_id': int(new_r['id']), 'before_version': 0,
                            'new_version': 1},
                'from_version': '', 'to_version': '1',
                'domains': list(TARGET_DOMAINS['intent_rule'])}
    if tt == 'tool':
        existing = None
        if target_id:
            existing = conn.execute(text('SELECT * FROM office.tool_def WHERE id = :i'),
                                    {'i': int(target_id)}).mappings().first()
        if not existing and target_code:
            existing = conn.execute(text(
                'SELECT * FROM office.tool_def WHERE action_id = :a'),
                {'a': str(target_code)}).mappings().first()
        if not existing:
            raise FeedbackError(404, 'TOOL_NOT_FOUND', '工具不存在：%s' % target_code)
        base = dict(existing)
        def tpick(key, default=None):
            return after[key] if key in after else base.get(key, default)
        kind = str(tpick('kind', 'read') or 'read')
        if kind not in ('read', 'write'):
            kind = base.get('kind') or 'read'
        risk = str(tpick('risk', 'L0') or 'L0')
        if risk not in ('L0', 'L1', 'L2', 'L3'):
            risk = base.get('risk') or 'L0'
        timeout_s = tpick('timeout_s', base.get('timeout_s') or 10)
        updated = conn.execute(text(
            "UPDATE office.tool_def SET title = :title, system = :system, kind = :kind, "
            "risk = :risk, need_confirm = :need_confirm, http = CAST(:http AS jsonb), "
            "params_schema = CAST(:params_schema AS jsonb), response_schema = CAST(:resp AS jsonb), "
            "timeout_s = :timeout_s, idempotency = :idem, permission_code = :perm, "
            "function_code = :func, audit_code = :audit, reconcile = CAST(:rec AS jsonb), "
            "object_type = :otype, object_id_field = :oidf, read_tool_code = :rtc, "
            "read_params = CAST(:rp AS jsonb), undo_tool_code = :utc, reversible = :rev, "
            "second_confirm_rule = CAST(:scr AS jsonb), owner_login = :owner, "
            "status = 'active', enabled = 1, version_no = version_no + 1, updated_at = now() "
            "WHERE id = :i RETURNING version_no"),
            {'title': str(tpick('title', '') or ''),
             'system': str(tpick('system', '') or ''), 'kind': kind, 'risk': risk,
             'need_confirm': bool(tpick('need_confirm', True)),
             'http': _dumps(tpick('http', {})),
             'params_schema': _dumps(tpick('params_schema', {})),
             'resp': _dumps(tpick('response_schema', {})),
             'timeout_s': float(timeout_s or 10),
             'idem': str(tpick('idempotency', '') or ''),
             'perm': str(tpick('permission_code', '') or '')[:64],
             'func': str(tpick('function_code', '') or '')[:64],
             'audit': str(tpick('audit_code', '') or '')[:96],
             'rec': _dumps(tpick('reconcile')) if tpick('reconcile') is not None else None,
             'otype': str(tpick('object_type', '') or '')[:32],
             'oidf': str(tpick('object_id_field', '') or '')[:64],
             'rtc': str(tpick('read_tool_code', '') or '')[:64],
             'rp': _dumps(tpick('read_params', {})),
             'utc': str(tpick('undo_tool_code', '') or '')[:64],
             'rev': bool(tpick('reversible', False)),
             'scr': _dumps(tpick('second_confirm_rule', {})),
             'owner': str(tpick('owner_login', '') or ''),
             'i': int(existing['id'])}).mappings().first()
        return {'applied': {'tool_id': int(existing['id']),
                            'action_id': base.get('action_id'),
                            'before_version': int(base.get('version_no') or 1),
                            'new_version': int(updated['version_no'])},
                'from_version': str(base.get('version_no') or ''),
                'to_version': str(updated['version_no']),
                'domains': list(TARGET_DOMAINS['tool'])}
    if tt == 'prompt':
        key = str(after.get('key') or target_code or '').strip()
        body_text = after.get('body') if 'body' in after else after.get('text')
        if not key or body_text is None:
            raise FeedbackError(400, 'CORRECTION_BAD_AFTER', 'prompt 纠错需要 key 和 body')
        prev = conn.execute(text('SELECT version_no FROM cfg.prompt_text WHERE k = :k'),
                            {'k': key}).mappings().first()
        from app.secretary import prompt_text
        res = prompt_text.save(key, str(body_text), user=login)
        if res.get('error'):
            raise FeedbackError(400, 'PROMPT_SAVE_FAILED', str(res.get('error')))
        return {'applied': {'key': key, 'version_no': res.get('version_no')},
                'from_version': str((prev or {}).get('version_no') or 0),
                'to_version': str(res.get('version_no') or ''),
                'domains': list(TARGET_DOMAINS['prompt'])}
    if tt == 'doc':
        doc_id = target_id
        if doc_id is None and str(target_code or '').strip().isdigit():
            doc_id = int(str(target_code).strip())
        if doc_id is None:
            doc_id = after.get('document_id') or after.get('doc_id')
        try:
            doc_id = int(doc_id) if doc_id not in (None, '') else None
        except (TypeError, ValueError):
            doc_id = None
        if not doc_id:
            raise FeedbackError(400, 'CORRECTION_BAD_AFTER', 'doc 纠错需要文档 id')
        old = conn.execute(text('SELECT * FROM kb.document WHERE id = :i FOR UPDATE'),
                           {'i': int(doc_id)}).mappings().first()
        if not old:
            raise FeedbackError(404, 'DOC_NOT_FOUND', '文档不存在：%s' % doc_id)
        old = dict(old)
        doc_cols = ('kb_id', 'root_id', 'filename', 'file_ext', 'file_size',
                    'storage_path', 'content_hash', 'parse_status', 'parse_error',
                    'has_conflict', 'chunk_count', 'visibility', 'doc_type', 'tags',
                    'catalog_id', 'doc_kind', 'issuer', 'doc_no', 'signed_on',
                    'effective_from', 'status', 'secrecy', 'owner_id', 'uploaded_by_app')
        overridable = ('filename', 'file_ext', 'file_size', 'storage_path',
                       'content_hash', 'parse_status', 'parse_error', 'has_conflict',
                       'chunk_count', 'visibility', 'doc_type', 'tags', 'catalog_id',
                       'doc_kind', 'issuer', 'doc_no', 'signed_on', 'effective_from',
                       'status', 'secrecy', 'owner_id')
        new_vals = {k: old.get(k) for k in doc_cols}
        for k in overridable:
            if k in after and after.get(k) is not None:
                new_vals[k] = after.get(k)
        new_vals['version_no'] = int(old.get('version_no') or 1) + 1
        new_vals['is_active'] = True
        new_vals['superseded_by'] = None
        new_vals['retired_reason'] = None
        new_vals['root_id'] = old.get('root_id') or old.get('id')
        new_doc = conn.execute(text(
            'INSERT INTO kb.document (kb_id, root_id, version_no, is_active, '
            'superseded_by, retired_reason, filename, file_ext, file_size, storage_path, '
            'content_hash, parse_status, parse_error, has_conflict, chunk_count, '
            'visibility, doc_type, tags, catalog_id, doc_kind, issuer, doc_no, signed_on, '
            'effective_from, status, secrecy, owner_id, uploaded_by_app, created_at, '
            'updated_at) VALUES (:kb_id, :root_id, :version_no, true, NULL, NULL, '
            ':filename, :file_ext, :file_size, :storage_path, :content_hash, :parse_status, '
            ':parse_error, :has_conflict, :chunk_count, :visibility, :doc_type, :tags, '
            ':catalog_id, :doc_kind, :issuer, :doc_no, :signed_on, :effective_from, '
            ':status, :secrecy, :owner_id, :uploaded_by_app, now(), now()) RETURNING id'),
            new_vals).mappings().first()
        conn.execute(text(
            'INSERT INTO kb.document_chunk (doc_id, kb_id, chunk_index, content, '
            'heading_path, embedding_model, embedding, search_text, tags, is_retrievable, '
            'parent_content) SELECT :new, kb_id, chunk_index, content, heading_path, '
            'embedding_model, embedding, search_text, tags, is_retrievable, parent_content '
            'FROM kb.document_chunk WHERE doc_id = :old'),
            {'new': int(new_doc['id']), 'old': int(doc_id)})
        conn.execute(text(
            "UPDATE kb.document SET is_active = false, superseded_by = :n, "
            "retired_reason = 'superseded', updated_at = now() WHERE id = :i"),
            {'n': int(new_doc['id']), 'i': int(doc_id)})
        return {'applied': {'new_doc_id': int(new_doc['id']), 'old_doc_id': int(doc_id)},
                'from_version': str(old.get('version_no') or ''),
                'to_version': str(new_vals['version_no']),
                'domains': list(TARGET_DOMAINS['doc'])}
    if tt == 'role_template':
        text_value = str(after.get('text') or after.get('body') or '').strip()
        if not text_value:
            raise FeedbackError(400, 'CORRECTION_BAD_AFTER', 'role_template 缺 text')
        kind = str(after.get('kind') or 'standard')
        if kind not in ('standard', 'preference', 'fact'):
            kind = 'standard'
        new_r = conn.execute(text(
            'INSERT INTO office.org_memory (kind, text, role_codes, org_scope, '
            'source_memory_id, status, version_no, published_by, published_at, '
            'created_by, created_at, updated_at) '
            "VALUES (:k, :t, CAST(:roles AS jsonb), CAST(:scope AS jsonb), :src, "
            "'published', 1, :by, now(), :by, now(), now()) RETURNING id"),
            {'k': kind, 't': text_value[:4000],
             'roles': _dumps(list(after.get('role_codes') or [])),
             'scope': _dumps(after.get('org_scope') or {}),
             'src': after.get('source_memory_id'), 'by': login}).mappings().first()
        return {'applied': {'org_memory_id': int(new_r['id'])}, 'from_version': '',
                'to_version': '1', 'domains': list(TARGET_DOMAINS['role_template'])}
    raise FeedbackError(400, 'CORRECTION_TARGET_UNSUPPORTED',
                        '暂不支持发布该 target_type：%s' % tt)


def _restore_target(conn, change_row, login: str) -> dict:
    """按 config_change.diff 的 before/applied 还原目标（回滚用）。"""
    tt = str(change_row.get('target_type') or '')
    diff = change_row.get('diff') or {}
    before = diff.get('before') if isinstance(diff.get('before'), dict) else {}
    applied = diff.get('applied') if isinstance(diff.get('applied'), dict) else {}
    note = 'rollback config_change #%s' % change_row.get('id')
    if tt == 'metric':
        d = before.get('def') or {}
        v = before.get('version') or {}
        new_id = applied.get('new_version_id')
        prev_id = applied.get('previous_version_id') or v.get('id')
        if new_id:
            conn.execute(text(
                "UPDATE office.metric_version SET status = 'retired', updated_at = now() "
                'WHERE id = :i'), {'i': int(new_id)})
        if prev_id:
            conn.execute(text(
                "UPDATE office.metric_version SET status = 'published', updated_at = now() "
                'WHERE id = :i'), {'i': int(prev_id)})
        mid = applied.get('metric_id') or d.get('id')
        if mid:
            conn.execute(text(
                'UPDATE office.metric_def SET current_version_id = :v, status = \'active\', '
                'name = COALESCE(:name, name), definition = COALESCE(:def, definition), '
                'category = COALESCE(:cat, category), owner_login = COALESCE(:owner, owner_login), '
                'updated_at = now() WHERE id = :m'),
                {'v': int(prev_id) if prev_id else None,
                 'name': (str(d.get('name')) if d.get('name') is not None else None),
                 'def': (str(d.get('definition')) if d.get('definition') is not None else None),
                 'cat': (str(d.get('category')) if d.get('category') is not None else None),
                 'owner': (str(d.get('owner_login')) if d.get('owner_login') is not None else None),
                 'm': int(mid)})
        return {'type': 'metric', 'restored_version_id': int(prev_id) if prev_id else None,
                'note': note}
    if tt == 'rule':
        d = before.get('def') or {}
        v = before.get('version') or {}
        new_id = applied.get('new_version_id')
        prev_id = applied.get('previous_version_id') or v.get('id')
        if new_id:
            conn.execute(text(
                "UPDATE office.rule_version SET status = 'retired', updated_at = now() "
                'WHERE id = :i'), {'i': int(new_id)})
        if prev_id:
            conn.execute(text(
                "UPDATE office.rule_version SET status = 'published', updated_at = now() "
                'WHERE id = :i'), {'i': int(prev_id)})
        rid = applied.get('rule_id') or d.get('id')
        if rid:
            kind = d.get('kind') if d.get('kind') in ('prescreen', 'alert', 'quality') else None
            conn.execute(text(
                'UPDATE office.rule_def SET current_version_id = :v, status = \'active\', '
                'name = COALESCE(:name, name), kind = COALESCE(:kind, kind), '
                'scope = COALESCE(CAST(:scope AS jsonb), scope), '
                'owner_login = COALESCE(:owner, owner_login), updated_at = now() WHERE id = :r'),
                {'v': int(prev_id) if prev_id else None,
                 'name': (str(d.get('name')) if d.get('name') is not None else None),
                 'kind': kind,
                 'scope': _dumps(d.get('scope')) if isinstance(d.get('scope'), dict) else None,
                 'owner': (str(d.get('owner_login')) if d.get('owner_login') is not None else None),
                 'r': int(rid)})
        return {'type': 'rule', 'restored_version_id': int(prev_id) if prev_id else None,
                'note': note}
    if tt == 'prompt':
        key = str((applied or {}).get('key') or change_row.get('target_code') or '')
        old_body = before.get('body') if isinstance(before.get('body'), str) else ''
        from app.secretary import prompt_text
        res = prompt_text.save(key, old_body, user=login)
        if res.get('error'):
            raise FeedbackError(400, 'PROMPT_SAVE_FAILED', str(res.get('error')))
        return {'type': 'prompt', 'key': key, 'version_no': res.get('version_no'),
                'note': note}
    if tt == 'tool':
        tool_id = applied.get('tool_id')
        row = conn.execute(text('SELECT * FROM office.tool_def WHERE id = :i FOR UPDATE'),
                           {'i': int(tool_id)}).mappings().first() if tool_id else None
        if not row:
            return {'type': 'tool', 'skipped': 'tool not found'}
        b = before if isinstance(before, dict) else {}
        updated = conn.execute(text(
            "UPDATE office.tool_def SET title = :title, system = :system, kind = :kind, "
            "risk = :risk, need_confirm = :need_confirm, http = CAST(:http AS jsonb), "
            "params_schema = CAST(:params_schema AS jsonb), response_schema = CAST(:resp AS jsonb), "
            "timeout_s = :timeout_s, idempotency = :idem, permission_code = :perm, "
            "function_code = :func, audit_code = :audit, reconcile = CAST(:rec AS jsonb), "
            "object_type = :otype, object_id_field = :oidf, read_tool_code = :rtc, "
            "read_params = CAST(:rp AS jsonb), undo_tool_code = :utc, reversible = :rev, "
            "second_confirm_rule = CAST(:scr AS jsonb), owner_login = :owner, "
            "status = :status, enabled = :enabled, version_no = version_no + 1, "
            "updated_at = now() WHERE id = :i RETURNING version_no"),
            {'title': str(b.get('title') or ''), 'system': str(b.get('system') or ''),
             'kind': (b.get('kind') if b.get('kind') in ('read', 'write') else 'read'),
             'risk': (b.get('risk') if b.get('risk') in ('L0', 'L1', 'L2', 'L3') else 'L0'),
             'need_confirm': bool(b.get('need_confirm')),
             'http': _dumps(b.get('http')), 'params_schema': _dumps(b.get('params_schema')),
             'resp': _dumps(b.get('response_schema')),
             'timeout_s': float(b.get('timeout_s') or 10),
             'idem': str(b.get('idempotency') or ''),
             'perm': str(b.get('permission_code') or '')[:64],
             'func': str(b.get('function_code') or '')[:64],
             'audit': str(b.get('audit_code') or '')[:96],
             'rec': _dumps(b.get('reconcile')) if b.get('reconcile') is not None else None,
             'otype': str(b.get('object_type') or '')[:32],
             'oidf': str(b.get('object_id_field') or '')[:64],
             'rtc': str(b.get('read_tool_code') or '')[:64],
             'rp': _dumps(b.get('read_params')), 'utc': str(b.get('undo_tool_code') or '')[:64],
             'rev': bool(b.get('reversible')),
             'scr': _dumps(b.get('second_confirm_rule')),
             'owner': str(b.get('owner_login') or ''),
             'status': b.get('status') or 'draft',
             'enabled': 1 if b.get('enabled') in (1, True, '1') else 0,
             'i': int(row['id'])}).mappings().first()
        return {'type': 'tool', 'version_no': int(updated['version_no']), 'note': note}
    if tt == 'intent_rule':
        rid = applied.get('intent_rule_id')
        row = conn.execute(text('SELECT * FROM office.intent_rule WHERE id = :i FOR UPDATE'),
                           {'i': int(rid)}).mappings().first() if rid else None
        if not row:
            return {'type': 'intent_rule', 'skipped': 'intent_rule not found'}
        b = before if isinstance(before, dict) else {}
        updated = conn.execute(text(
            'UPDATE office.intent_rule SET code = :code, name = :name, '
            'intent_code = :intent_code, module = :module, examples = CAST(:examples AS jsonb), '
            'keywords = CAST(:keywords AS jsonb), required_slots = CAST(:required_slots AS jsonb), '
            'slot_spec = CAST(:slot_spec AS jsonb), capabilities = CAST(:capabilities AS jsonb), '
            'priority = :priority, enabled = :enabled, config = CAST(:config AS jsonb), '
            'version_no = version_no + 1, updated_by = :by, updated_at = now() '
            'WHERE id = :i RETURNING version_no'),
            {'code': str(b.get('code') or row['code']),
             'name': str(b.get('name') or ''), 'intent_code': str(b.get('intent_code') or 'ask'),
             'module': str(b.get('module') or ''),
             'examples': _dumps(b.get('examples') or []),
             'keywords': _dumps(b.get('keywords') or []),
             'required_slots': _dumps(b.get('required_slots') or []),
             'slot_spec': _dumps(b.get('slot_spec') or {}),
             'capabilities': _dumps(b.get('capabilities') or []),
             'priority': int(b.get('priority') or 100),
             'enabled': 1 if b.get('enabled') in (1, True, '1') else 0,
             'config': _dumps(b.get('config') or {}), 'by': login,
             'i': int(row['id'])}).mappings().first()
        return {'type': 'intent_rule', 'version_no': int(updated['version_no']), 'note': note}
    if tt in ('mapping', 'synonym'):
        new_id = applied.get('new_id')
        if new_id:
            conn.execute(text(
                'UPDATE office.ds_object_map SET effective_to = now(), updated_at = now() '
                'WHERE id = :i AND effective_to IS NULL'), {'i': int(new_id)})
        restored = []
        for m in (before.get('maps') or []):
            if not isinstance(m, dict) or not m.get('id'):
                continue
            conn.execute(text(
                'UPDATE office.ds_object_map SET effective_to = NULL, updated_at = now() '
                'WHERE id = :i'), {'i': int(m['id'])})
            restored.append(int(m['id']))
        return {'type': tt, 'restored_ids': restored, 'note': note}
    if tt == 'doc':
        new_id = applied.get('new_doc_id')
        old_id = applied.get('old_doc_id')
        if new_id:
            conn.execute(text(
                "UPDATE kb.document SET is_active = false, superseded_by = :o, "
                "retired_reason = 'rollback', updated_at = now() WHERE id = :i"),
                {'o': old_id, 'i': int(new_id)})
        if old_id:
            conn.execute(text(
                'UPDATE kb.document SET is_active = true, superseded_by = NULL, '
                "retired_reason = NULL, updated_at = now() WHERE id = :i"),
                {'i': int(old_id)})
        return {'type': 'doc', 'restored_doc_id': old_id, 'note': note}
    if tt == 'role_template':
        rid = applied.get('org_memory_id')
        if rid:
            conn.execute(text(
                "UPDATE office.org_memory SET status = 'retired', updated_at = now() "
                'WHERE id = :i'), {'i': int(rid)})
        return {'type': 'role_template', 'retired_org_memory_id': rid, 'note': note}
    raise FeedbackError(400, 'CORRECTION_TARGET_UNSUPPORTED',
                        '暂不支持回滚该 target_type：%s' % tt)


def _reload_tools() -> None:
    try:
        from app.office import tools as office_tools
        office_tools.load_published()
    except Exception as exc:                                # noqa: BLE001
        logger.warning('tool registry reload after config change failed: %s', exc)


def publish_change(user, change_id: int, body: dict | None = None) -> dict:
    _require_admin(user)
    login = _login(user)
    body = body if isinstance(body, dict) else {}
    with chat_engine.begin() as conn:
        row = _load(conn, change_id, for_update=True)
        if not row:
            raise FeedbackError(404, 'CONFIG_CHANGE_NOT_FOUND',
                                '没有这条配置变更：%s' % change_id)
        if str(row.get('status') or '') != 'approved':
            raise FeedbackError(409, 'CONFIG_STATE',
                                '只有 approved 可以发布（当前：%s）' % row.get('status'))
        correction = None
        if row.get('correction_id'):
            correction = conn.execute(text(
                'SELECT * FROM office.correction_candidate WHERE id = :i'),
                {'i': int(row['correction_id'])}).mappings().first()
        diff = dict(row.get('diff') or {})
        target_type = str(row.get('target_type') or
                          (correction or {}).get('target_type') or '')
        target_code = str(row.get('target_code') or
                          (correction or {}).get('target_code') or '')
        target_id = diff.get('target_id')
        if correction and correction.get('target_id') is not None:
            target_id = correction.get('target_id')
        try:
            target_id = int(target_id) if target_id not in (None, '') else None
        except (TypeError, ValueError):
            target_id = None
        after = None
        if correction:
            after = correction.get('after_snapshot') or correction.get('proposed_value')
        if not isinstance(after, dict):
            after = diff.get('after') if isinstance(diff.get('after'), dict) else {}
        if correction:
            base_version = str(correction.get('base_version') or '')
            if base_version:
                from app.office import corrections
                cur = corrections.current_version_of(conn, target_type, target_code, target_id)
                if cur and base_version != cur:
                    raise FeedbackError(
                        409, 'CORRECTION_STALE',
                        '目标版本已变：候选基于 %s，当前 %s，请重新生成候选'
                        % (base_version, cur))
        # 发布前抓当前目标（用于回滚）与 cfg_active 旧批次
        from app.office import corrections
        from app.office import config as office_config
        try:
            target_id = int(target_id) if target_id not in (None, '') else None
        except (TypeError, ValueError):
            target_id = None
        cap = corrections.capture_target(conn, target_type, target_code, target_id, after)
        before = cap.get('before') or {}
        before_active = {}
        for domain in TARGET_DOMAINS.get(target_type, ()):
            try:
                rel = office_config.current_release(domain)
            except Exception:                               # noqa: BLE001
                rel = None
            if rel:
                before_active[domain] = {
                    'release_id': rel.get('release_id'),
                    'batch_id': str(rel.get('batch_id') or ''),
                    'version_no': rel.get('version_no'),
                    'checksum': rel.get('checksum') or '',
                }
        applied_out = _apply_target(conn, target_type, target_code, target_id,
                                    after, row, login)
        applied = applied_out.get('applied') or {}
        domains = list(applied_out.get('domains') or TARGET_DOMAINS.get(target_type, ()))
        from_version = applied_out.get('from_version') or ''
        to_version = applied_out.get('to_version') or ''
        # 目标表已在本事务提交后，CORE-01 才看得到新内容
    cfg_detail = {'batch_id': None, 'releases': [], 'active': []}
    if domains:
        try:
            from app.office import config as office_config
            cfg_detail = office_config.publish_domains_detail(
                domains, user, note=body.get('note') or
                ('config_change #%d: %s' % (change_id, str(row.get('summary') or '')[:120])))
        except Exception as exc:                            # noqa: BLE001
            logger.warning('config publish domains failed change=%s: %s', change_id, exc)
            # 发布配置快照失败：尝试还原刚改的目标，避免表与快照不一致
            try:
                with chat_engine.begin() as conn:
                    _restore_target(conn, {'target_type': target_type,
                                           'target_code': target_code,
                                           'diff': {'before': before,
                                                    'applied': applied}}, login)
            except Exception as re_exc:                 # noqa: BLE001
                logger.warning('config publish rollback-target failed: %s', re_exc)
            if target_type == 'tool':
                _reload_tools()
            if hasattr(exc, 'status') and hasattr(exc, 'code'):
                raise FeedbackError(exc.status, exc.code, str(getattr(exc, 'message', exc)))
            raise FeedbackError(500, 'CONFIG_PUBLISH_FAILED',
                                '配置发布失败：%s' % str(exc)[:300])
    if target_type == 'tool':
        _reload_tools()
    with chat_engine.begin() as conn:
        cur = _load(conn, change_id, for_update=True)
        if not cur or str(cur.get('status') or '') != 'approved':
            raise FeedbackError(409, 'CONFIG_STATE', '发布时状态已变化，请重试')
        diff = dict(cur.get('diff') or {})
        diff.update({'before': before, 'after': after, 'applied': applied,
                     'target_id': target_id, 'domain': domains,
                     'batch_id': cfg_detail.get('batch_id'),
                     'releases': cfg_detail.get('releases') or [],
                     'before_active': before_active})
        updated = conn.execute(text(
            "UPDATE office.config_change SET status = 'published', from_version = :fv, "
            "to_version = :tv, published_by = :by, published_at = now(), "
            'diff = CAST(:diff AS jsonb), updated_at = now() WHERE id = :i RETURNING *'),
            {'fv': from_version, 'tv': to_version, 'by': login,
             'diff': _dumps(diff), 'i': int(change_id)}).mappings().first()
        correction_id = cur.get('correction_id')
        case_id = cur.get('case_id')
        if correction_id:
            conn.execute(text(
                "UPDATE office.correction_candidate SET status = 'published', "
                "publish_ref = CAST(:ref AS jsonb), config_change_id = :c, updated_at = now() "
                'WHERE id = :i'),
                {'ref': _dumps({'config_change_id': int(change_id),
                                'target_type': target_type, 'target_code': target_code,
                                'to_version': to_version,
                                'batch_id': cfg_detail.get('batch_id'),
                                'applied': applied}),
                 'c': int(change_id), 'i': int(correction_id)})
        if case_id:
            c = conn.execute(text(
                'SELECT * FROM office.feedback_case WHERE id = :i FOR UPDATE'),
                {'i': int(case_id)}).mappings().first()
            if c:
                res = dict(c.get('resolution') or {})
                ids = list(res.get('config_change_ids') or [])
                if int(change_id) not in ids:
                    ids.append(int(change_id))
                res['config_change_ids'] = ids
                if correction_id:
                    cids = list(res.get('correction_ids') or [])
                    if int(correction_id) not in cids:
                        cids.append(int(correction_id))
                    res['correction_ids'] = cids
                conn.execute(text(
                    "UPDATE office.feedback_case SET status = 'published', "
                    "verified_by = COALESCE(NULLIF(verified_by, ''), :vb), "
                    'verified_at = COALESCE(verified_at, now()), published_by = :pb, '
                    'published_at = now(), resolution = CAST(:res AS jsonb), '
                    'updated_at = now() WHERE id = :i'),
                    {'vb': str(cur.get('approved_by') or login), 'pb': login,
                     'res': _dumps(res), 'i': int(case_id)})
    _audit('config.publish', user, change_id, 'publish',
           {'change_kind': row.get('change_kind'), 'target_type': target_type,
            'target_code': target_code, 'from_version': from_version,
            'to_version': to_version, 'batch_id': cfg_detail.get('batch_id'),
            'domains': domains, 'approved_by': row.get('approved_by'),
            'published_by': login, 'case_id': row.get('case_id'),
            'correction_id': row.get('correction_id')})
    if row.get('correction_id'):
        _audit('feedback.correction', user, row.get('correction_id'), 'publish',
               {'case_id': row.get('case_id'), 'target_type': target_type,
                'target_code': target_code, 'to_version': to_version,
                'config_change_id': int(change_id), 'status': 'published'},
               resource_type='office_correction_candidate')
    case_id = row.get('case_id')
    if case_id:
        _audit('feedback.case', user, case_id, 'published',
               {'from': 'verified', 'to': 'published',
                'note': 'config_change #%d published' % change_id,
                'config_change_id': int(change_id)}, resource_type='feedback_case')
        res = feedback_notify.notify_case(
            int(case_id),
            '你反馈的问题已处理，处理单 #%s 已发布（配置变更 #%s）：%s。'
            % (case_id, change_id, str(row.get('summary') or '反馈已修复')[:120]))
    else:
        res = None
    final = _load_with_conn(change_id)
    return {'config_change': final,
            'publish': {'batch_id': cfg_detail.get('batch_id'),
                        'releases': cfg_detail.get('releases') or [],
                        'active': cfg_detail.get('active') or []},
            'target': {'target_type': target_type, 'target_code': target_code,
                       'from_version': from_version, 'to_version': to_version,
                       'applied': applied},
            'case_id': case_id, 'correction_id': row.get('correction_id'),
            'notification': res}


def _load_with_conn(change_id: int):
    with chat_engine.connect() as conn:
        return _fmt(_load(conn, change_id))


def rollback_change(user, change_id: int, body: dict | None = None) -> dict:
    _require_admin(user)
    login = _login(user)
    body = body if isinstance(body, dict) else {}
    with chat_engine.connect() as conn:
        row = _load(conn, change_id)
        if not row:
            raise FeedbackError(404, 'CONFIG_CHANGE_NOT_FOUND',
                                '没有这条配置变更：%s' % change_id)
        if str(row.get('status') or '') != 'published':
            raise FeedbackError(409, 'CONFIG_STATE', '只有 published 的变更可以回滚')
    diff = dict(row.get('diff') or {})
    target_type = str(row.get('target_type') or '')
    domains = list(TARGET_DOMAINS.get(target_type, ()))
    before_active = diff.get('before_active') if isinstance(diff.get('before_active'), dict) else {}
    with chat_engine.begin() as conn:
        cur = _load(conn, change_id, for_update=True)
        if not cur or str(cur.get('status') or '') != 'published':
            raise FeedbackError(409, 'CONFIG_STATE', '回滚时状态已变化，请重试')
        restore = _restore_target(conn, cur, login)
    if target_type == 'tool':
        _reload_tools()
    cfg_result: dict = {'method': 'none', 'domains': domains}
    if domains:
        from app.office import config as office_config
        prev_batches = []
        for info in before_active.values():
            b = str((info or {}).get('batch_id') or '')
            if b and b not in prev_batches:
                prev_batches.append(b)
        safe_batches = []
        if prev_batches:
            try:
                for b in prev_batches:
                    rels = office_config.get_batch(b)
                    batch_domains = {str(r.get('domain')) for r in rels}
                    if batch_domains and batch_domains.issubset(set(domains)):
                        safe_batches.append(b)
                    else:
                        safe_batches = []
                        break
            except Exception:                               # noqa: BLE001
                safe_batches = []
        cfg_result['previous_batches'] = prev_batches
        note = body.get('note') or ('rollback config_change #%d' % change_id)
        try:
            if safe_batches:
                rolled = []
                for b in safe_batches:
                    rolled.append(office_config.rollback_release(b, user, note=note))
                cfg_result.update({'method': 'rollback_release', 'batches': safe_batches,
                                   'results': rolled})
            else:
                detail = office_config.publish_domains_detail(domains, user, note=note)
                cfg_result.update({'method': 'publish_reverted',
                                   'batch_id': detail.get('batch_id'),
                                   'releases': detail.get('releases') or [],
                                   'active': detail.get('active') or []})
        except Exception as exc:                            # noqa: BLE001
            logger.warning('config rollback cfg failed change=%s: %s', change_id, exc)
            if hasattr(exc, 'status') and hasattr(exc, 'code'):
                raise FeedbackError(exc.status, exc.code, str(getattr(exc, 'message', exc)))
            raise FeedbackError(500, 'CONFIG_ROLLBACK_FAILED',
                                '配置回滚失败：%s' % str(exc)[:300])
    with chat_engine.begin() as conn:
        old = _load(conn, change_id, for_update=True)
        if not old or str(old.get('status') or '') != 'published':
            raise FeedbackError(409, 'CONFIG_STATE', '回滚时状态已变化，请重试')
        new_diff = {
            'rollback_of': int(change_id),
            'restored': restore,
            'cfg': cfg_result,
            'target_id': diff.get('target_id'),
            'previous_before_active': before_active,
            'reason': str(body.get('reason') or body.get('note') or '')[:1000],
        }
        new_row = conn.execute(text(
            'INSERT INTO office.config_change (change_kind, target_type, target_code, '
            'from_version, to_version, diff, summary, reason, case_id, correction_id, '
            'eval_result, status, effective, requested_by, approved_by, published_by, '
            'approved_at, published_at, rollback_of, created_at, updated_at) '
            "VALUES (:k, :tt, :tc, :fv, :tv, CAST(:diff AS jsonb), :summary, :reason, "
            " :case_id, :corr, '{}'::jsonb, 'published', :eff, :by, :by, :by, now(), now(), "
            ' :of, now(), now()) RETURNING *'),
            {'k': old.get('change_kind'), 'tt': old.get('target_type'),
             'tc': old.get('target_code'),
             'fv': old.get('to_version') or '', 'tv': old.get('from_version') or '',
             'diff': _dumps(new_diff),
             'summary': ('回滚 #%d：' % change_id) + str(old.get('summary') or '')[:500],
             'reason': str(body.get('reason') or body.get('note') or '')[:2000],
             'case_id': old.get('case_id'), 'corr': old.get('correction_id'),
             'eff': old.get('effective') or 'next_request', 'by': login,
             'of': int(change_id)}).mappings().first()
        new_id = int(new_row['id'])
        conn.execute(text(
            "UPDATE office.config_change SET status = 'rolled_back', rolled_back_by = :n, "
            'updated_at = now() WHERE id = :i'), {'n': new_id, 'i': int(change_id)})
        case_id = old.get('case_id')
        if case_id:
            c = conn.execute(text(
                'SELECT * FROM office.feedback_case WHERE id = :i FOR UPDATE'),
                {'i': int(case_id)}).mappings().first()
            if c and str(c.get('status') or '') == 'published':
                res = dict(c.get('resolution') or {})
                rids = list(res.get('rollback_config_change_ids') or [])
                if new_id not in rids:
                    rids.append(new_id)
                res['rollback_config_change_ids'] = rids
                conn.execute(text(
                    "UPDATE office.feedback_case SET status = 'fixing', "
                    'reopen_count = reopen_count + 1, fixing_at = now(), '
                    'resolution = CAST(:res AS jsonb), updated_at = now() WHERE id = :i'),
                    {'res': _dumps(res), 'i': int(case_id)})
    _audit('config.rollback', user, new_id, 'rollback',
           {'old_config_change_id': int(change_id), 'new_config_change_id': new_id,
            'change_kind': old.get('change_kind'), 'target_type': target_type,
            'target_code': old.get('target_code'),
            'from_version': old.get('to_version'), 'to_version': old.get('from_version'),
            'case_id': old.get('case_id'), 'domains': domains,
            'cfg_method': cfg_result.get('method'), 'restored': restore})
    case_id = old.get('case_id')
    reopened = None
    if case_id:
        _audit('feedback.case', user, case_id, 'reopen',
               {'from': 'published', 'to': 'fixing', 'note': 'config_change rollback',
                'rollback_change_id': new_id, 'old_config_change_id': int(change_id)},
               resource_type='feedback_case')
        reopened = feedback_notify.notify_case(
            int(case_id),
            '你反馈的问题（处理单 #%s）的修复已回滚，会继续处理（回滚记录 #%s）。'
            % (case_id, new_id))
    final = _load_with_conn(new_id)
    return {'rollback_change': final, 'original_change': _load_with_conn(change_id),
            'cfg': cfg_result, 'restored': restore,
            'reopened_case_id': case_id, 'notification': reopened}


def get_change(user, change_id: int) -> dict:
    _require_admin(user)
    with chat_engine.connect() as conn:
        row = _load(conn, change_id)
    if not row:
        raise FeedbackError(404, 'CONFIG_CHANGE_NOT_FOUND',
                            '没有这条配置变更：%s' % change_id)
    return _fmt(row)


def list_changes(user, *, status=None, change_kind=None, target_type=None,
                 case_id=None, correction_id=None, limit: int = 50,
                 offset: int = 0) -> dict:
    _require_admin(user)
    where = ['1 = 1']
    params: dict = {}
    if status:
        where.append('status = :s')
        params['s'] = str(status).strip()
    if change_kind:
        where.append('change_kind = :k')
        params['k'] = str(change_kind).strip()
    if target_type:
        where.append('target_type = :tt')
        params['tt'] = str(target_type).strip()
    if case_id:
        where.append('case_id = :c')
        params['c'] = int(case_id)
    if correction_id:
        where.append('correction_id = :r')
        params['r'] = int(correction_id)
    n = max(1, min(int(limit or 50), 200))
    off = max(0, int(offset or 0))
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*) FROM office.config_change WHERE ' +
                                      ' AND '.join(where)), params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT * FROM office.config_change WHERE ' + ' AND '.join(where) +
            ' ORDER BY id DESC LIMIT :n OFFSET :o'),
            {**params, 'n': n, 'o': off}).mappings().all()
    return {'items': [_fmt(r) for r in rows], 'total': total, 'limit': n, 'offset': off}


# ── 审计 ────────────────────────────────────────────────────────────────

def _audit(action: str, user, target_id, op: str, detail: dict,
           *, resource_type: str | None = None) -> None:
    try:
        from app.core.database import SessionLocal
        from app.services import audit as audit_svc

        db = SessionLocal()
        try:
            d = {'action': op, 'actor': _login(user)}
            d.update(detail or {})
            rtype = resource_type or 'config_change'
            audit_svc.log_action(
                db, actor=FE.as_actor(user), action=action,
                resource_type=rtype, resource_id=int(target_id or 0),
                resource_name=str((detail or {}).get('target_code') or '')[:250],
                detail=d, result='success', commit=True)
        finally:
            db.close()
    except Exception as exc:                                # noqa: BLE001
        logger.warning('config_change audit failed (%s): %s', action, exc)
