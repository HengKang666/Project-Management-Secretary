# -*- coding: utf-8 -*-
"""事项引擎（CASE-01）：配置化事项定义 `office.case_def` + 运行 `office.case_run`。

流程：识别/续接事项 → 身份与权限（identity.who + 功能码）→ 查知识（引用）→
补槽位（对话追问）→ 读现状（已登记只读动作）→ 规则校验 → 生成确认单并出草稿
（复用 `actions.drafts.create_from_request`，只出草稿不执行）→ 本人确认（复用
`actions.drafts.confirm_draft` 的令牌/七关/审计）→ 回执 → 回读跟进。

运行时入口是 `app.office.runtime.turns_stream` 在意图路由前调用 `handle_turn`；
`case_def` 由管理后台/接入包导入（`upsert_def`），`case_run` 提供查询与确认接口。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone

from sqlalchemy import text

from app.core.database import SessionLocalChat, chat_engine
from app.office.modules.base import new_result

logger = logging.getLogger(__name__)

OPEN_STATUSES = ('collecting', 'checking', 'await_confirm')
STATUSES = ('collecting', 'checking', 'await_confirm', 'submitted', 'done', 'failed',
            'cancelled')
CONFIRM_WORDS = ('确认提交', '二次确认', '确认执行', '确认', '确定', '提交')
CANCEL_WORDS = ('取消', '算了', '不办了', '不用了', '放弃', '不提交了', '先不办')

_DEF_COLS = ('id, code, name, description, system, enabled, trigger, slots, identity, '
             'knowledge, read_spec, validate, write_spec, confirm, follow_up, version_no, '
             'created_by, updated_by, created_at, updated_at')
_RUN_COLS = ('id, case_def_id, case_code, conversation_id, run_id, user_id, actor_login, '
             'status, slots, facts, missing, steps, confirm_sheet, draft_id, receipt, '
             'message_id, error, created_at, updated_at, closed_at')


# ── 默认事项定义（随州工单状态变更）─────────────────────────────────────

def default_case_defs() -> list[dict]:
    return [{
        'code': 'workorder.update',
        'name': '工单状态变更',
        'description': '修改随州业务系统工单状态：核对身份权限、查工单现状、校验目标状态，'
                       '生成确认单后由本人确认提交。',
        'system': 'suizhou',
        'trigger': {
            'examples': ['帮我改下工单状态', '把工单 888091 改成已处理',
                         '把工单888091改成施工中', '把工单101的状态改成验收完成',
                         '修改工单状态', '工单状态改一下'],
            'keywords': [{'word': '改工单', 'weight': 4}, {'word': '修改工单', 'weight': 4},
                         {'word': '改下工单', 'weight': 4}],
            'regex': [r'工单.{0,8}状态.{0,8}(?:改|修改|调整|变更)',
                      r'(?:改|修改|调整|变更).{0,6}工单.{0,8}状态',
                      # 自然口语（带工单号+目标状态，不强制“状态”二字）；
                      # 只收新事项语义的目标词，避免劫持旧 action 的“验收完成/已完工”
                      r'工单号?\s*\d{1,12}\s*(?:改成|改为|改到|改一下|改下|修改)\s*'
                      r'(?:已处理|处理中|施工中|施工完成|待施工|审核通过|待验收)'],
        },
        'slots': [
            {'key': 'work_order_id', 'label': '工单编号', 'type': 'integer',
             'required': True,
             'ask': '要改哪一条工单？请提供工单编号（例如：101）。',
             'aliases': ['工单编号', '工单号', '工单ID', '工单id', '编号'],
             'patterns': [r'(?:工单|编号|#|＃)\s*[#＃:=：]?\s*(\d{1,12})',
                          r'#\s*(\d{1,12})'],
             'bare_number': True},
            {'key': 'target_status', 'label': '目标状态', 'type': 'integer',
             'required': True,
             'ask': '要把工单改成什么状态？支持：3 审核通过待施工、6 施工中、'
                    '7 施工完成待验收、10 验收完成。',
             'synonyms': {'审核通过待施工': 3, '审核通过': 3, '待施工': 3, '待处理': 3,
                          '未处理': 3, '未施工': 3, '施工中': 6, '处理中': 6,
                          '已处理': 6, '处理完成': 6, '施工完成待验收': 7,
                          '施工完成': 7, '已完工': 7, '完工': 7, '待验收': 7,
                          '验收完成': 10, '验收通过': 10, '已完成': 10, '完成': 10},
             'patterns': [r'(?:状态|workStatus)\s*[:：=]?\s*(\d{1,2})',
                          r'(?:改成|改为|变更为)\s*(\d{1,2})'],
             'bare_synonym': True},
            {'key': 'reason', 'label': '变更原因', 'type': 'string', 'required': True,
             'ask': '变更原因是什么？（会记入确认单与审计，不修改原因可回复「无」。）',
             'aliases': ['变更原因', '原因', '理由']},
        ],
        'identity': {'tell': True, 'function': 'office.module.action'},
        'knowledge': [{'query': '工单 状态 变更 验收 流程 规定', 'top_k': 3,
                       'required': False}],
        'read': {'action_id': 'workorder.get', 'params': {'id': '{work_order_id}'}},
        'validate': [
            {'type': 'in', 'field': 'target_status', 'values': [3, 6, 7, 10],
             'message': '目标状态只能是 3 审核通过待施工、6 施工中、7 施工完成待验收、'
                        '10 验收完成。'},
            {'type': 'changed', 'field': 'target_status', 'current_field': 'current_status',
             'message': '工单当前已是这个状态，无需修改。'},
            {'type': 'transition', 'field': 'target_status', 'value': 6,
             'current_field': 'current_status', 'current_in': [3, 6],
             'message': '只有审核通过待施工（3）或施工中（6）的工单才能改成施工中（6）。'},
            {'type': 'transition', 'field': 'target_status', 'value': 7,
             'current_field': 'current_status', 'current_in': [6, 7],
             'message': '只有施工中（6）的工单才能改成施工完成待验收（7）。'},
        ],
        'write': {'action_id': 'workorder.update',
                  'params': {'id': '{work_order_id}', 'workStatus': '{target_status}'}},
        'confirm': {
            'title': '修改工单状态确认单',
            'key_fields': [
                {'key': 'work_order_id', 'label': '工单编号', 'template': '{work_order_id}'},
                {'key': 'work_order_name', 'label': '工单名称',
                 'template': '{work_order_name}'},
                {'key': 'current_status_text', 'label': '当前状态',
                 'template': '{current_status_text}（{current_status}）'},
                {'key': 'target_status_text', 'label': '目标状态',
                 'template': '{target_status_text}（{target_status}）'},
            ],
            'sections': [
                {'title': '改前改后', 'items': [
                    {'label': '改前', 'template': '{current_status_text}（{current_status}）'},
                    {'label': '改后', 'template': '{target_status_text}（{target_status}）'},
                    {'label': '变更原因', 'template': '{reason}'},
                ]},
                {'title': '工单信息', 'items': [
                    {'label': '工作编号', 'template': '{work_code}'},
                    {'label': '供电所', 'template': '{power_company_name}'},
                    {'label': '台区/线路', 'template': '{area_name}'},
                    {'label': '申请人', 'template': '{applicant_name}'},
                    {'label': '预算总额', 'template': '{budget_total}'},
                ]},
                {'title': '办理说明', 'items': [
                    {'label': '将调用接口', 'text': 'workorder.update（工单状态修改，只动 work_status）'},
                    {'label': '影响范围', 'text': '仅工单 {work_order_id}'},
                    {'label': '提交方式', 'text': '本人确认后由平台代调业务接口，提交后不可撤销'},
                ]},
            ],
            'warnings': ['本次提交经本人确认后立即调用随州写接口；平台不提供撤销/回滚入口，审计留痕。',
                         '随州业务接口允许在规则范围内再次发起“改回”（如 6→3），那将是另一次经本人确认的写操作；目标 7 会生成验收任务。',
                         '确认后才调用写接口；不确认不会修改任何数据。'],
            'reversible_text': '平台本次提交不可撤销、不回滚；如需改回，请在业务允许范围内'
                               '再次发起一次经本人确认的写入（审计留痕）。',
        },
        'follow_up': {
            'note': '提交成功后回读工单状态并回执',
            'read': {'action_id': 'workorder.get', 'params': {'id': '{work_order_id}'}},
            'expect': {'field': 'workStatus', 'equals': '{target_status}'},
        },
    }]


# ── DB ──────────────────────────────────────────────────────────────────

def _iso(v):
    if hasattr(v, 'isoformat'):
        return v.isoformat()
    return v


def _def_out(row) -> dict:
    d = dict(row)
    for k in ('created_at', 'updated_at'):
        d[k] = _iso(d.get(k))
    d['enabled'] = bool(d.get('enabled'))
    d['version_no'] = int(d.get('version_no') or 1)
    # API 用 read/write 名字，库里是 read_spec/write_spec
    d['read'] = d.pop('read_spec', {}) or {}
    d['write'] = d.pop('write_spec', {}) or {}
    d['trigger'] = d.get('trigger') or {}
    d['slots'] = d.get('slots') or []
    d['identity'] = d.get('identity') or {}
    d['knowledge'] = d.get('knowledge') or []
    d['validate'] = d.get('validate') or []
    d['confirm'] = d.get('confirm') or {}
    d['follow_up'] = d.get('follow_up') or {}
    return d


def _run_out(row) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    for k in ('slots', 'facts', 'missing', 'steps', 'confirm_sheet', 'receipt'):
        d[k] = d.get(k) if d.get(k) is not None else ([] if k in ('missing', 'steps') else {})
    for k in ('created_at', 'updated_at', 'closed_at'):
        d[k] = _iso(d.get(k))
    if d.get('run_id'):
        d['run_id'] = str(d['run_id'])
    d['draft_id'] = int(d['draft_id']) if d.get('draft_id') else None
    d['id'] = int(d['id'])
    return d


def list_defs(*, enabled_only: bool = True) -> list[dict]:
    try:
        with chat_engine.connect() as conn:
            sql = 'SELECT ' + _DEF_COLS + ' FROM office.case_def'
            if enabled_only:
                sql += ' WHERE enabled = 1'
            sql += ' ORDER BY id'
            rows = conn.execute(text(sql)).mappings().all()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('case_def list failed: %s', exc)
        return []
    return [_def_out(r) for r in rows]


def get_def(case_id: int | None = None, code: str | None = None) -> dict | None:
    try:
        with chat_engine.connect() as conn:
            if code:
                row = conn.execute(text(
                    'SELECT ' + _DEF_COLS + ' FROM office.case_def WHERE code = :c'),
                    {'c': str(code)}).mappings().first()
            else:
                row = conn.execute(text(
                    'SELECT ' + _DEF_COLS + ' FROM office.case_def WHERE id = :i'),
                    {'i': int(case_id or 0)}).mappings().first()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('case_def get failed: %s', exc)
        return None
    return _def_out(row) if row else None


def ensure_defaults() -> int:
    """内置事项定义最小种子（幂等，ON CONFLICT DO NOTHING，不覆盖管理员改过的）。"""
    inserted = 0
    for spec in default_case_defs():
        try:
            with chat_engine.begin() as conn:
                res = conn.execute(text("""
                    INSERT INTO office.case_def
                        (code, name, description, system, enabled, trigger, slots, identity,
                         knowledge, read_spec, validate, write_spec, confirm, follow_up,
                         version_no, created_by, updated_by)
                    VALUES (:code, :name, :desc, :sys, 1, CAST(:trig AS jsonb),
                            CAST(:slots AS jsonb), CAST(:ident AS jsonb),
                            CAST(:know AS jsonb), CAST(:read AS jsonb),
                            CAST(:val AS jsonb), CAST(:write AS jsonb),
                            CAST(:conf AS jsonb), CAST(:fu AS jsonb), 1, 'seed', 'seed')
                    ON CONFLICT (code) DO UPDATE SET
                        name = EXCLUDED.name, description = EXCLUDED.description,
                        system = EXCLUDED.system, trigger = EXCLUDED.trigger,
                        slots = EXCLUDED.slots, identity = EXCLUDED.identity,
                        knowledge = EXCLUDED.knowledge, read_spec = EXCLUDED.read_spec,
                        validate = EXCLUDED.validate, write_spec = EXCLUDED.write_spec,
                        confirm = EXCLUDED.confirm, follow_up = EXCLUDED.follow_up,
                        version_no = office.case_def.version_no + 1,
                        updated_at = now()
                    WHERE office.case_def.updated_by = 'seed' AND (
                        office.case_def.name IS DISTINCT FROM EXCLUDED.name OR
                        office.case_def.description IS DISTINCT FROM EXCLUDED.description OR
                        office.case_def.system IS DISTINCT FROM EXCLUDED.system OR
                        office.case_def.trigger IS DISTINCT FROM EXCLUDED.trigger OR
                        office.case_def.slots IS DISTINCT FROM EXCLUDED.slots OR
                        office.case_def.identity IS DISTINCT FROM EXCLUDED.identity OR
                        office.case_def.knowledge IS DISTINCT FROM EXCLUDED.knowledge OR
                        office.case_def.read_spec IS DISTINCT FROM EXCLUDED.read_spec OR
                        office.case_def.validate IS DISTINCT FROM EXCLUDED.validate OR
                        office.case_def.write_spec IS DISTINCT FROM EXCLUDED.write_spec OR
                        office.case_def.confirm IS DISTINCT FROM EXCLUDED.confirm OR
                        office.case_def.follow_up IS DISTINCT FROM EXCLUDED.follow_up)"""), {
                    'code': spec['code'], 'name': spec['name'],
                    'desc': spec.get('description') or '', 'sys': spec.get('system') or '',
                    'trig': json.dumps(spec.get('trigger') or {}, ensure_ascii=False),
                    'slots': json.dumps(spec.get('slots') or [], ensure_ascii=False),
                    'ident': json.dumps(spec.get('identity') or {}, ensure_ascii=False),
                    'know': json.dumps(spec.get('knowledge') or [], ensure_ascii=False),
                    'read': json.dumps(spec.get('read') or {}, ensure_ascii=False),
                    'val': json.dumps(spec.get('validate') or [], ensure_ascii=False),
                    'write': json.dumps(spec.get('write') or {}, ensure_ascii=False),
                    'conf': json.dumps(spec.get('confirm') or {}, ensure_ascii=False),
                    'fu': json.dumps(spec.get('follow_up') or {}, ensure_ascii=False),
                })
                inserted += int(res.rowcount or 0)
        except Exception as exc:                        # noqa: BLE001 - 单条失败不挡其它
            logger.warning('case_def seed %s failed: %s', spec.get('code'), exc)
    return inserted


def upsert_def(spec: dict, *, actor_login: str = '') -> dict:
    """新增或更新事项定义（管理后台 / AP-01 接入包导入共用；校验见 validate_def）。"""
    d = validate_def(spec)
    existing = get_def(code=d['code'])
    now = datetime.now(timezone.utc)
    with chat_engine.begin() as conn:
        if existing is None:
            row = conn.execute(text("""
                INSERT INTO office.case_def
                    (code, name, description, system, enabled, trigger, slots, identity,
                     knowledge, read_spec, validate, write_spec, confirm, follow_up,
                     version_no, created_by, updated_by)
                VALUES (:code, :name, :desc, :sys, :en, CAST(:trig AS jsonb),
                        CAST(:slots AS jsonb), CAST(:ident AS jsonb),
                        CAST(:know AS jsonb), CAST(:read AS jsonb),
                        CAST(:val AS jsonb), CAST(:write AS jsonb),
                        CAST(:conf AS jsonb), CAST(:fu AS jsonb), 1, :by, :by)
                RETURNING id"""), _def_params(d, actor_login)).scalar()
            return {'id': int(row), 'code': d['code'], 'created': True, 'version_no': 1}
        row = conn.execute(text("""
            UPDATE office.case_def SET
                name = :name, description = :desc, system = :sys, enabled = :en,
                trigger = CAST(:trig AS jsonb), slots = CAST(:slots AS jsonb),
                identity = CAST(:ident AS jsonb), knowledge = CAST(:know AS jsonb),
                read_spec = CAST(:read AS jsonb), validate = CAST(:val AS jsonb),
                write_spec = CAST(:write AS jsonb), confirm = CAST(:conf AS jsonb),
                follow_up = CAST(:fu AS jsonb), version_no = version_no + 1,
                updated_by = :by, updated_at = :now
            WHERE id = :id RETURNING id, version_no"""),
            {**_def_params(d, actor_login), 'id': int(existing['id']), 'now': now}).mappings().first()
    return {'id': int(row['id']), 'code': d['code'], 'created': False,
            'version_no': int(row['version_no'] or 1)}


def set_enabled(case_id: int, enabled: bool, *, actor_login: str = '') -> dict | None:
    with chat_engine.begin() as conn:
        row = conn.execute(text(
            'UPDATE office.case_def SET enabled = :e, updated_by = :by, updated_at = now() '
            'WHERE id = :i RETURNING id, code, enabled, version_no'),
            {'e': 1 if enabled else 0, 'by': actor_login or '',
             'i': int(case_id)}).mappings().first()
    if not row:
        return None
    return {'id': int(row['id']), 'code': row['code'], 'enabled': bool(row['enabled']),
            'version_no': int(row['version_no'] or 1)}


def _def_params(d: dict, actor_login: str) -> dict:
    return {
        'code': d['code'], 'name': d['name'], 'desc': d.get('description') or '',
        'sys': d.get('system') or '', 'en': 1 if d.get('enabled', True) else 0,
        'trig': json.dumps(d.get('trigger') or {}, ensure_ascii=False),
        'slots': json.dumps(d.get('slots') or [], ensure_ascii=False),
        'ident': json.dumps(d.get('identity') or {}, ensure_ascii=False),
        'know': json.dumps(d.get('knowledge') or [], ensure_ascii=False),
        'read': json.dumps(d.get('read') or {}, ensure_ascii=False),
        'val': json.dumps(d.get('validate') or [], ensure_ascii=False),
        'write': json.dumps(d.get('write') or {}, ensure_ascii=False),
        'conf': json.dumps(d.get('confirm') or {}, ensure_ascii=False),
        'fu': json.dumps(d.get('follow_up') or {}, ensure_ascii=False),
        'by': actor_login or '',
    }


def _norm_case(spec: dict) -> dict:
    """把 API/接入包里的事实定义整理成内部形状（read/write -> 内部同名）。"""
    src = dict(spec or {})
    out = {
        'code': str(src.get('code') or '').strip(),
        'name': str(src.get('name') or '').strip(),
        'description': str(src.get('description') or '').strip(),
        'system': str(src.get('system') or '').strip(),
        'enabled': bool(src.get('enabled', True)),
        'trigger': src.get('trigger') if isinstance(src.get('trigger'), dict) else {},
        'slots': src.get('slots') if isinstance(src.get('slots'), list) else [],
        'identity': src.get('identity') if isinstance(src.get('identity'), dict) else {},
        'knowledge': src.get('knowledge') if isinstance(src.get('knowledge'), list) else [],
        'read': src.get('read') if isinstance(src.get('read'), dict) else {},
        'validate': src.get('validate') if isinstance(src.get('validate'), list) else [],
        'write': src.get('write') if isinstance(src.get('write'), dict) else {},
        'confirm': src.get('confirm') if isinstance(src.get('confirm'), dict) else {},
        'follow_up': src.get('follow_up') if isinstance(src.get('follow_up'), dict) else {},
    }
    return out


def validate_def(spec: dict) -> dict:
    d = _norm_case(spec)
    if not re.match(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$', d['code'] or ''):
        raise ValueError('code 只能是字母/数字/_.:-，长度 1-64')
    if not d['name'] or len(d['name']) > 120:
        raise ValueError('name 不能为空且不超过 120 字')
    slots = d['slots']
    if not isinstance(slots, list) or len(slots) > 100:
        raise ValueError('slots 必须是数组（最多 100 个）')
    keys = set()
    for s in slots:
        if not isinstance(s, dict) or not str(s.get('key') or '').strip():
            raise ValueError('slots 每项必须是对象且含 key')
        key = str(s['key']).strip()
        if key in keys:
            raise ValueError('slots.key 重复：%s' % key)
        keys.add(key)
        if s.get('type') and s.get('type') not in ('string', 'integer', 'number', 'boolean'):
            raise ValueError('slot %s 的 type 不支持' % key)
        if s.get('required') is not None and not isinstance(s.get('required'), bool):
            raise ValueError('slot %s 的 required 必须是布尔值' % key)
    trigger = d['trigger']
    for k in ('examples', 'keywords', 'regex'):
        if k in trigger and not isinstance(trigger.get(k), list):
            raise ValueError('trigger.%s 必须是数组' % k)
    for k in ('read', 'write'):
        sp = d.get(k) or {}
        if sp and not str(sp.get('action_id') or '').strip():
            raise ValueError('%s.action_id 不能为空' % k)
        if sp and not isinstance(sp.get('params') or {}, dict):
            raise ValueError('%s.params 必须是对象' % k)
    for rule in d['validate']:
        if not isinstance(rule, dict) or not rule.get('type'):
            raise ValueError('validate 每项必须是含 type 的对象')
        if rule.get('type') not in ('in', 'changed', 'transition', 'equals', 'required'):
            raise ValueError('validate.type 不支持：%r' % rule.get('type'))
    if not isinstance(d['knowledge'], list):
        raise ValueError('knowledge 必须是数组')
    if not isinstance(d['confirm'], dict) or not isinstance(d['follow_up'], dict):
        raise ValueError('confirm/follow_up 必须是对象')
    return d


# ── run store ───────────────────────────────────────────────────────────

def _active_runs(conversation_id, login: str) -> list[dict]:
    if not conversation_id:
        return []
    try:
        with chat_engine.connect() as conn:
            rows = conn.execute(text(
                'SELECT ' + _RUN_COLS + ' FROM office.case_run '
                "WHERE conversation_id = :c AND actor_login = :l "
                "AND status IN ('collecting','checking','await_confirm') "
                'ORDER BY updated_at DESC, id DESC LIMIT 5'),
                {'c': int(conversation_id), 'l': login or ''}).mappings().all()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('case_run active query failed: %s', exc)
        return []
    return [_run_out(r) for r in rows]


def get_run(run_id: int, actor, *, sync: bool = True) -> dict | None:
    try:
        with chat_engine.connect() as conn:
            row = conn.execute(text(
                'SELECT ' + _RUN_COLS + ' FROM office.case_run WHERE id = :i'),
                {'i': int(run_id)}).mappings().first()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('case_run get failed: %s', exc)
        return None
    if row is None:
        return None
    run = _run_out(row)
    if sync and run.get('status') == 'await_confirm' and run.get('draft_id'):
        try:
            run = _sync_with_draft(run) or run
        except Exception as exc:                        # noqa: BLE001
            logger.debug('case_run sync failed: %s', exc)
    return run


def list_runs(actor, *, limit: int = 30, status: str | None = None) -> list[dict]:
    login = str(getattr(actor, 'username', '') or '')
    sql = ('SELECT ' + _RUN_COLS + ' FROM office.case_run WHERE actor_login = :l')
    params = {'l': login, 'n': max(1, min(int(limit or 30), 200))}
    if status:
        sql += ' AND status = :s'
        params['s'] = status
    sql += ' ORDER BY updated_at DESC, id DESC LIMIT :n'
    try:
        with chat_engine.connect() as conn:
            rows = conn.execute(text(sql), params).mappings().all()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('case_run list failed: %s', exc)
        return []
    return [_run_out(r) for r in rows]


def _insert_run(*, defn: dict, conversation_id, run_id, actor, message_id) -> dict:
    with chat_engine.begin() as conn:
        row = conn.execute(text("""
            INSERT INTO office.case_run
                (case_def_id, case_code, conversation_id, run_id, user_id, actor_login,
                 status, slots, facts, missing, steps, confirm_sheet, receipt, message_id)
            VALUES (:d, :code, :c, CAST(:r AS uuid), :u, :l, 'collecting',
                    '{}'::jsonb, '{}'::jsonb, '[]'::jsonb, '[]'::jsonb,
                    '{}'::jsonb, '{}'::jsonb, :m)
            RETURNING id"""), {
            'd': int(defn['id']), 'code': defn['code'],
            'c': int(conversation_id) if conversation_id else None,
            'r': str(run_id) if run_id else None,
            'u': int(getattr(actor, 'user_id', 0) or 0),
            'l': str(getattr(actor, 'username', '') or ''),
            'm': int(message_id) if message_id else None,
        }).scalar()
    return get_run(int(row), actor, sync=False)


def _update_run(case_id: int, **fields) -> dict | None:
    if not fields:
        return _get_run_raw(case_id)
    sets, params = [], {'i': int(case_id)}
    for k, v in fields.items():
        if k in ('slots', 'facts', 'missing', 'steps', 'confirm_sheet', 'receipt'):
            sets.append('%s = CAST(:%s AS jsonb)' % (k, k))
            params[k] = json.dumps(v if v is not None else {}, ensure_ascii=False,
                                   default=str)
        elif k == 'run_id':
            sets.append('run_id = CAST(:run_id AS uuid)')
            params['run_id'] = str(v) if v else None
        else:
            sets.append('%s = :%s' % (k, k))
            params[k] = v
    sets.append('updated_at = now()')
    with chat_engine.begin() as conn:
        conn.execute(text('UPDATE office.case_run SET ' + ', '.join(sets) +
                          ' WHERE id = :i'), params)
    return _get_run_raw(case_id)


def _get_run_raw(run_id: int) -> dict | None:
    try:
        with chat_engine.connect() as conn:
            row = conn.execute(text(
                'SELECT ' + _RUN_COLS + ' FROM office.case_run WHERE id = :i'),
                {'i': int(run_id)}).mappings().first()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('case_run raw get failed: %s', exc)
        return None
    return _run_out(row) if row else None


# ── 触发与槽位 ──────────────────────────────────────────────────────────

def _bigrams(s: str) -> set[str]:
    s = re.sub(r'\s+', '', str(s or ''))
    return {s[i:i + 2] for i in range(max(0, len(s) - 1))}


def trigger_score(defn: dict, text: str) -> int:
    trig = defn.get('trigger') or {}
    t = str(text or '')
    tn = re.sub(r'\s+', '', t)
    # 指代词（“这个/该/这张工单”）不新开事项：没有明确工单号时交给原 action/路由，
    # 也保证旧测试“把这个工单101改成已处理”仍走原 action 流程
    if any(w in tn for w in ('这个工单', '该工单', '这张工单', '此工单')):
        return 0
    score, matched = 0, False
    for kw in trig.get('keywords') or []:
        if not isinstance(kw, dict):
            continue
        w = str(kw.get('word') or '')
        if w and w in tn:
            score += int(kw.get('weight') or 1)
            matched = True
    for rx in trig.get('regex') or []:
        try:
            if re.search(rx, tn):
                score += 4
                matched = True
        except re.error:
            continue
    has_kw_rx = bool(trig.get('keywords') or trig.get('regex'))
    for ex in trig.get('examples') or []:
        e = re.sub(r'\s+', '', str(ex or ''))
        if not e:
            continue
        if e == tn or (len(e) >= 4 and e in tn):
            score += 5
            matched = True
        elif not has_kw_rx:
            # 只有 examples 的接入包事项才用相似度兜底；有 keywords/regex 时避免泛化误命中
            a, b = _bigrams(e), _bigrams(tn)
            if a and b and len(a & b) / float(len(a | b)) >= 0.7:
                score += 3
                matched = True
    return score if matched else 0


def _base_is_kb(actor, text: str) -> bool:
    try:
        from app.office import intent as office_intent

        base = office_intent.route(text, actor)
        return (base.get('intent_code') or '') == 'kb.ask'
    except Exception:                                   # noqa: BLE001 - 判定失败不拦事项
        return False


def match_defs(defs: list[dict], text: str) -> list[tuple[int, dict]]:
    out = []
    for d in defs:
        s = trigger_score(d, text)
        if s > 0:
            out.append((s, d))
    out.sort(key=lambda x: (-x[0], int(x[1].get('id') or 0)))
    return out


def _coerce(stype: str, val):
    if stype in ('integer', 'number'):
        try:
            return int(str(val).strip())
        except (TypeError, ValueError):
            return val
    if stype == 'boolean':
        return str(val).strip().lower() in ('true', '1', 'yes', '是')
    return str(val).strip()


def _first_missing(slots_spec: list[dict], values: dict) -> str | None:
    for s in slots_spec:
        if s.get('required') and (s.get('key') not in values
                                  or values.get(s.get('key')) in ('', None)):
            return str(s.get('key'))
    return None


def _missing_keys(slots_spec: list[dict], values: dict) -> list[str]:
    return [str(s.get('key')) for s in slots_spec
            if s.get('required') and (s.get('key') not in values
                                      or values.get(s.get('key')) in ('', None))]


def _slot_match(spec: dict, text: str) -> tuple[bool, object]:
    """在一个槽位定义上匹配文本；返回 (matched, raw_value)。"""
    t = str(text or '')
    tn = re.sub(r'\s+', '', t)
    syn = spec.get('synonyms') or {}
    if isinstance(syn, dict):
        for word in sorted(syn.keys(), key=len, reverse=True):
            if word and word in t:
                return True, syn[word]
    for pat in spec.get('patterns') or []:
        try:
            m = re.search(pat, t)
        except re.error:
            continue
        if m:
            return True, (m.group(1) if m.groups() else m.group(0))
    for alias in sorted(spec.get('aliases') or [], key=len, reverse=True):
        m = re.search(re.escape(str(alias)) + r'\s*[#＃:：=]?\s*(\d{1,12})', t, re.I)
        if m:
            return True, m.group(1)
    if spec.get('bare_number') and re.fullmatch(r'[#＃]?\s*\d{1,12}', tn):
        return True, re.sub(r'\D', '', tn)
    if spec.get('bare_synonym') and isinstance(syn, dict) and tn in syn:
        return True, syn[tn]
    return False, None


def extract_slots(slots_spec: list[dict], text: str, values: dict | None = None,
                  *, awaiting: str | None = None) -> dict:
    """按槽位定义抽取：同义词、正则、别名+数字、裸数字；当前追问的文本槽取整句。"""
    out = dict(values or {})
    t = str(text or '').strip()
    if awaiting and t:
        spec = next((s for s in slots_spec if str(s.get('key') or '') == awaiting), None)
        if spec and str(spec.get('type') or 'string') == 'string':
            cue = re.search(r'(改成|改为|换成|变更为|工单\s*[#＃]?\s*\d+)', t)
            if not cue:
                # 当前追问的是文本槽（如“变更原因”）：整句收下，避免原因里出现
                # “已处理”等词被误当成状态而覆盖已填槽位
                aliases = [str(x) for x in (spec.get('aliases') or []) if str(x)]
                m = None
                if aliases:
                    m = re.search('(?:' + '|'.join(re.escape(a) for a in aliases) +
                                  r')\s*[:：]\s*(.+)', t)
                out[awaiting] = m.group(1).strip() if m else t
                return out
    provided: set[str] = set()
    for spec in slots_spec:
        key = str(spec.get('key') or '')
        if not key:
            continue
        hit, raw = _slot_match(spec, text)
        if hit:
            out[key] = _coerce(str(spec.get('type') or 'string'), raw)
            provided.add(key)
    return out


def _render(template, values: dict):
    s = str(template if template is not None else '')

    def repl(m):
        v = values.get(m.group(1))
        return '' if v is None else str(v)

    return re.sub(r'\{([A-Za-z0-9_]+)\}', repl, s)


def _render_params(params: dict, values: dict) -> dict:
    out = {}
    for k, v in (params or {}).items():
        if isinstance(v, str):
            m = re.fullmatch(r'\{([A-Za-z0-9_]+)\}', v)
            if m and m.group(1) in values:
                out[k] = values[m.group(1)]
            else:
                out[k] = _render(v, values)
        else:
            out[k] = v
    return out


def _phrase(text: str) -> str | None:
    t = re.sub(r'[\s，。,.!！?？~～]', '', str(text or ''))
    if not t:
        return None
    if t in ('确认提交', '二次确认', '确认执行'):
        return 'confirm2'
    if t in ('取消', '算了', '不办了', '不用了', '放弃', '不提交了', '先不办',
             '取消办理', '取消这次办理'):
        return 'cancel'
    if t in ('确认', '确定', '提交', '好的确认', '确认办理'):
        return 'confirm'
    return None


def _status_text(v) -> str:
    try:
        from app.actions.drafts import WORK_STATUS_LABELS

        return WORK_STATUS_LABELS.get(int(v), str(v))
    except Exception:                                   # noqa: BLE001
        return str(v)


# ── 事项卡片/证据 ───────────────────────────────────────────────────────

def _case_card(run: dict, *, ask: str = '', steps: list | None = None,
               confirm: dict | None = None, summary: str = '') -> dict:
    return {
        'type': 'case',
        'case_run_id': run.get('id'),
        'case_code': run.get('case_code') or '',
        'title': (confirm or {}).get('title') or run.get('case_code') or '事项',
        'status': run.get('status') or 'collecting',
        'ask': ask,
        'missing': list(run.get('missing') or []),
        'slots': run.get('slots') or {},
        'steps': steps if steps is not None else (run.get('steps') or []),
        'confirm': confirm if confirm is not None else (run.get('confirm_sheet') or {}),
        'action_draft_id': (confirm or {}).get('action_draft_id')
                           or run.get('draft_id'),
        'draft_id': (confirm or {}).get('draft_id') or run.get('draft_id'),
        'receipt': run.get('receipt') or {},
        'summary': summary,
    }


def _evidence(route: dict, *, status: str, summary: str, run: dict | None = None,
              card: dict | None = None, tools: list | None = None,
              citations: list | None = None, facts: dict | None = None,
              skip_llm: bool = True):
    ev = new_result(route)
    ev['module'] = 'case'
    ev.update({'status': status, 'summary': summary, 'skip_llm': skip_llm,
               'cards': [card] if card else [], 'tools': tools or [],
               'citations': citations or [], 'facts': facts or {}})
    if run:
        ev['facts'] = {**ev['facts'], 'case_run_id': run.get('id'),
                       'case_code': run.get('case_code'),
                       'case_status': run.get('status'),
                       'case_steps': run.get('steps') or []}
    if card:
        ev['case'] = card
    return ev


_FORBIDDEN_SUMMARY = ('当前账号没有办理「%s」的功能权限（%s），本轮没有生成确认单，'
                      '未做任何修改。')


# ── 主流程 ──────────────────────────────────────────────────────────────

def handle_turn(actor, *, text: str, conversation_id, run_id: str | None = None,
                user_message_id: int | None = None) -> dict | None:
    """turns 回合里识别/续接事项；没有命中事项返回 None（走原意图路由）。"""
    login = str(getattr(actor, 'username', '') or '').strip()
    if not login:
        return None
    defs = list_defs(enabled_only=True)
    if not defs:
        return None
    runs = _active_runs(conversation_id, login)
    kind = _phrase(text)
    hits = match_defs(defs, text)
    # 没有在办事项时：明显是知识问答（高置信 kb.ask）的问句不按事项劫持，
    # 即使句子里夹带“把工单状态改成…”这类注入文本（AC-91 对抗用例）。
    if not runs and hits and _base_is_kb(actor, text):
        return None

    target, defn = None, None
    if kind:
        if len(runs) == 1:
            target = runs[0]
        elif len(runs) > 1:
            awaiting = [r for r in runs if r.get('status') == 'await_confirm']
            if len(awaiting) == 1:
                target = awaiting[0]
            else:
                return _ambiguity(actor, runs, text, run_id, '你有多件事项在办，请说清楚要操作哪一件')
        else:
            return None
    elif hits:
        code = hits[0][1]['code']
        same = [r for r in runs if r.get('case_code') == code]
        if same:
            target = same[0]
        else:
            defn = hits[0][1]
            target = _insert_run(defn=defn, conversation_id=conversation_id, run_id=run_id,
                                 actor=actor, message_id=user_message_id)
    elif runs:
        if len(runs) == 1:
            target = runs[0]
        else:
            # 多条在办：看文本能否唯一落到某一条（槽位/确认/取消都已处理，这里只按槽位猜）
            matched = []
            for r in runs:
                d = get_def(case_id=r['case_def_id'])
                if not d:
                    continue
                vals = extract_slots(d.get('slots') or [], text, r.get('slots') or {},
                                     awaiting=_first_missing(d.get('slots') or [],
                                                             r.get('slots') or {}))
                if vals != (r.get('slots') or {}):
                    matched.append((r, d))
            if len(matched) == 1:
                target, defn = matched[0]
            elif len(matched) > 1:
                return _ambiguity(actor, runs, text, run_id, '你有多件事项在办，请说清楚是哪一件')
            else:
                return None
    else:
        return None

    if defn is None:
        defn = get_def(case_id=target['case_def_id'])
    if defn is None:
        return None
    route = _route(defn, target)
    if run_id:
        target = _update_run(target['id'], run_id=run_id,
                             message_id=user_message_id) or target
        route = _route(defn, target)
    # 身份/功能权限先于槽位收集：没权限就不问、不查、不出单
    gate = _identity_gate(actor, target, defn, route)
    if gate is not None:
        return gate
    status = target.get('status')

    if kind == 'cancel':
        if status not in OPEN_STATUSES:
            return _simple(route, target, '当前事项已结束，无需取消。', 'done')
        return _do_cancel(actor, target, route)

    if kind in ('confirm', 'confirm2'):
        if status == 'submitted' or status == 'done':
            return _receipt_evidence(route, target, '这次事项已经提交过，不会重复执行。')
        if status != 'await_confirm':
            return _simple(route, target,
                           '这件事项还没到待确认这一步' +
                           ('。' + (target.get('error') or '') if target.get('error') else '。'),
                           'ask')
        try:
            out = confirm(actor, target['id'], second_ack=(kind == 'confirm2'),
                          notify=False)
        except Exception as exc:                        # noqa: BLE001
            code = str(getattr(exc, 'code', '') or '')
            msg = str(getattr(exc, 'message', '') or '') or str(exc)[:200]
            if code == 'SECOND_CONFIRM_REQUIRED':
                ev = _evidence(route, status='done', summary=(
                    '这是不可撤销的高风险操作，请再确认一次：回复「确认提交」或在确认单上'
                    '二次确认。本轮未执行任何写操作。'), run=target,
                    card=_case_card(target, summary='需要二次确认'))
                return {'route': route, 'evidence': ev}
            target = _update_run(target['id'], status='failed', error=msg) or target
            run_obj = _get_run_raw(target['id']) or target
            ans = '提交未完成：' + msg + '。没有重复提交；请核对后重新发起。'
            ev = _evidence(route, status='error', summary=ans, run=run_obj,
                           card=_case_card(run_obj, summary=ans))
            return {'route': route, 'evidence': ev}
        updated = out.get('run') or _get_run_raw(target['id']) or target
        return _receipt_evidence(route, updated, out.get('message') or '')

    # 槽位收集 / 确认单重出
    slots_spec = defn.get('slots') or []
    old_slots = dict(target.get('slots') or {})
    awaiting = _first_missing(slots_spec, old_slots)
    new_slots = extract_slots(slots_spec, text, old_slots, awaiting=awaiting)
    changed = new_slots != old_slots
    status = target.get('status')
    if changed and status == 'await_confirm' and target.get('draft_id'):
        try:
            _cancel_draft(actor, int(target['draft_id']))
        except Exception as exc:                        # noqa: BLE001
            logger.debug('case old draft cancel failed: %s', exc)
        target = _update_run(target['id'], slots=new_slots, draft_id=None,
                             confirm_sheet={}, steps=[], status='collecting',
                             error='') or target
    elif changed:
        target = _update_run(target['id'], slots=new_slots) or target
    elif status == 'await_confirm':
        # 没有新信息：重复触发/问确认单就重出确认单；问别的事交给原路由
        if hits or _looks_like_confirm_wait(text):
            return _simple(route, target,
                           '确认单已生成，请本人确认后提交；本轮未执行任何写操作。',
                           'ask')
        if not new_slots:
            return None

    missing = _missing_keys(slots_spec, target.get('slots') or {})
    if missing:
        key = missing[0]
        spec = next((s for s in slots_spec if s.get('key') == key), {})
        ask = str(spec.get('ask') or ('请补充：' + str(spec.get('label') or key)))
        target = _update_run(target['id'], status='collecting', missing=missing,
                             error='') or target
        card = _case_card(target, ask=ask)
        ans = ask
        ev = _evidence(route, status='ask', summary=ans, run=target, card=card,
                       facts={'missing': missing})
        return {'route': route, 'evidence': ev}

    return _build_case(actor, target, defn, route, run_id=run_id)


def _looks_like_confirm_wait(text: str) -> bool:
    t = re.sub(r'\s+', '', str(text or ''))
    return any(w in t for w in ('确认单', '待确认', '怎么确认', '确认一下'))


def _identity_gate(actor, run: dict, defn: dict, route: dict):
    """识别到事项即校验身份与功能权限；不通过返回证据（不进入槽位/读/草稿）。"""
    ident_spec = defn.get('identity') or {}
    perm = str(ident_spec.get('function') or '')
    if not perm:
        return None
    try:
        from app.office import policy as office_policy

        allowed = office_policy.function_allowed(actor, perm)
    except Exception:                                   # noqa: BLE001
        allowed = False
    if allowed:
        return None
    login = str(getattr(actor, 'username', '') or '')
    who = {}
    try:
        from app.services import identity as identity_svc

        who = identity_svc.who(login) or {}
    except Exception:                                   # noqa: BLE001
        who = {}
    ans = _FORBIDDEN_SUMMARY % (defn.get('name') or defn['code'], perm)
    steps = [{'key': 'identity', 'label': '身份与权限', 'status': 'failed',
              'detail': '当前账号没有 %s 功能权限（%s）' % (perm, login)}]
    run = _update_run(run['id'], status='failed', error=ans,
                      facts={'steps': steps,
                             'identity': {'login': login, 'name': who.get('name') or ''}}) \
        or run
    card = _case_card(run, steps=steps, summary=ans)
    ev = _evidence(route, status='forbidden', summary=ans, run=run, card=card,
                   facts={'steps': steps})
    return {'route': route, 'evidence': ev}


def _route(defn: dict, run: dict) -> dict:
    return {
        'route_code': 'case.run',
        'intent_code': 'case.run',
        'intent_rule_code': 'CASE:' + str(defn.get('code') or ''),
        'intent_rule_id': defn.get('id'),
        'confidence': 1.0,
        'matched_by': 'case_def',
        'slots': run.get('slots') or {},
        'missing_slots': list(run.get('missing') or []),
        'module': 'case',
        'status': 'matched',
        'rule_version': defn.get('version_no') or 1,
    }


def _simple(route, run, ans: str, status: str = 'done'):
    run_obj = _get_run_raw(run['id']) or run
    card = _case_card(run_obj, summary=ans)
    ev = _evidence(route, status='done', summary=ans, run=run_obj, card=card)
    return {'route': route, 'evidence': ev}


def _ambiguity(actor, runs: list[dict], text: str, run_id, prefix: str):
    items = ['#%s %s（%s）' % (r.get('id'), r.get('case_code'), r.get('status'))
             for r in runs[:5]]
    ans = prefix + '：' + '；'.join(items) + '。请带上事项编号再说一次。'
    first = runs[0]
    defn = get_def(case_id=first['case_def_id']) or {'id': None, 'code': first.get('case_code')}
    route = _route(defn, first)
    card = _case_card(first, ask=ans)
    card['candidates'] = [{'case_run_id': r.get('id'), 'case_code': r.get('case_code'),
                           'status': r.get('status'), 'slots': r.get('slots') or {}}
                          for r in runs[:5]]
    ev = _evidence(route, status='ask', summary=ans, run=first, card=card)
    return {'route': route, 'evidence': ev}


def _do_cancel(actor, run: dict, route: dict):
    if run.get('draft_id'):
        try:
            _cancel_draft(actor, int(run['draft_id']))
        except Exception as exc:                        # noqa: BLE001
            logger.debug('case cancel draft failed: %s', exc)
    run = _update_run(run['id'], status='cancelled', error='',
                      closed_at=datetime.now(timezone.utc)) or run
    ans = '已取消本次事项，没有提交任何修改。'
    return _simple(route, run, ans, 'done')


def _cancel_draft(actor, draft_id: int):
    from app.actions import drafts

    try:
        drafts.cancel_draft(actor, int(draft_id))
    except Exception as exc:                            # noqa: BLE001
        code = str(getattr(exc, 'code', '') or '')
        if code in ('DRAFT_STATE', 'DRAFT_NOT_FOUND'):
            return
        raise


def _receipt_evidence(route, run: dict, prefix: str = ''):
    run_obj = _get_run_raw(run['id']) or run
    receipt = run_obj.get('receipt') or {}
    data = receipt.get('result') if isinstance(receipt, dict) else {}
    target = ''
    if isinstance(data, dict):
        target = data.get('workName') or data.get('projectName') or ''
    base = ('工单状态已提交成功（幂等键 %s）' % (receipt.get('request_id') or '')
            if run_obj.get('status') in ('submitted', 'done') else '提交结果：' + str(run_obj.get('status')))
    if target:
        base += '，回读：%s' % target
    if run_obj.get('status') == 'done':
        base += '；回读状态与目标一致'
    ans = ((prefix + '\n') if prefix else '') + base + '。'
    if run_obj.get('error'):
        ans += '（%s）' % run_obj['error']
    card = _case_card(run_obj, summary=ans)
    ev = _evidence(route, status='done', summary=ans, run=run_obj, card=card,
                   facts={'receipt': receipt})
    return {'route': route, 'evidence': ev}


def _build_case(actor, run: dict, defn: dict, route: dict, *, run_id: str | None = None):
    login = str(getattr(actor, 'username', '') or '')
    slots = dict(run.get('slots') or {})
    facts: dict = {'slots': slots}
    steps: list[dict] = []
    tools: list[dict] = []
    citations: list[dict] = []

    # 1) 身份与权限
    ident_spec = defn.get('identity') or {}
    who = {}
    try:
        from app.services import identity as identity_svc

        who = identity_svc.who(login) or {}
    except Exception as exc:                            # noqa: BLE001
        logger.debug('case identity.who failed: %s', exc)
    facts['identity'] = {'login': login, 'name': who.get('name') or '',
                         'dept_id': who.get('dept_id') or 0,
                         'roles': who.get('roles') or []}
    who_text = (who.get('name') or login) + '（' + login + '）'
    perm = str(ident_spec.get('function') or '')
    if perm:
        try:
            from app.office import policy as office_policy

            allowed = office_policy.function_allowed(actor, perm)
        except Exception:                               # noqa: BLE001
            allowed = False
        if not allowed:
            ans = _FORBIDDEN_SUMMARY % (defn.get('name') or defn['code'], perm)
            run = _update_run(run['id'], status='failed', error=ans,
                              facts={**facts, 'steps': steps}) or run
            ev = _evidence(route, status='forbidden', summary=ans, run=run,
                           card=_case_card(run, summary=ans), facts=facts)
            return {'route': route, 'evidence': ev}
        steps.append({'key': 'identity', 'label': '身份与权限', 'status': 'done',
                      'detail': '以 %s 身份办理；功能权限 %s 已通过' % (who_text, perm)})
    else:
        steps.append({'key': 'identity', 'label': '身份与权限', 'status': 'done',
                      'detail': '以 %s 身份办理' % who_text})

    # 2) 查知识（引用）
    docs_objs: list[dict] = []
    for k in defn.get('knowledge') or []:
        if not isinstance(k, dict):
            continue
        query = _render(k.get('query') or '', slots).strip()
        if not query:
            continue
        try:
            from app.services import kb_citations

            res = kb_citations.search_citations(actor, query,
                                                top_k=max(1, min(int(k.get('top_k') or 3), 6)))
        except Exception as exc:                        # noqa: BLE001
            tools.append({'call_id': 'tc-kb-%d' % len(tools), 'name': 'search_kb',
                          'args': {'query': query}, 'result': {'error': str(exc)[:200]},
                          'is_error': True})
            continue
        got = res.get('citations') or []
        tools.append({'call_id': 'tc-kb-%d' % len(tools), 'name': 'search_kb',
                      'args': {'query': query, 'top_k': k.get('top_k') or 3},
                      'result': {'hit': bool(res.get('hit')), 'total': res.get('total')},
                      'is_error': False})
        for c in got:
            seq = len(citations) + 1
            citations.append({
                'seq': seq, 'citation_type': 'chunk', 'ref_id': c.get('chunk_id'),
                'doc_id': c.get('doc_id'), 'chunk_id': c.get('chunk_id'),
                'title': c.get('doc_name') or '',
                'version_no': str(c.get('version_no') or ''),
                'snippet': c.get('snippet') or '',
                'locator': {'heading_path': c.get('heading_path') or '',
                            'effective_date': c.get('effective_date')},
            })
            docs_objs.append({'seq': seq, 'citation_type': 'chunk',
                              'title': c.get('doc_name') or '',
                              'snippet': (c.get('snippet') or '')[:300],
                              'heading_path': c.get('heading_path') or ''})
        k_ok = bool(res.get('hit'))
        steps.append({'key': 'knowledge', 'label': '制度依据',
                      'status': 'done' if k_ok else 'warn',
                      'detail': ('检索到 %d 条制度依据' % len(got)) if k_ok
                      else '未检索到制度依据（按通用规则办理）'})
    facts['knowledge'] = {'citations': docs_objs}
    if citations:
        steps.append({'key': 'knowledge_ok', 'label': '知识引用',
                      'status': 'done', 'detail': '已引用 %d 条' % len(citations)})

    # 3) 读现状
    read_spec = defn.get('read') or {}
    before = None
    if read_spec.get('action_id'):
        params = _render_params(read_spec.get('params') or {}, slots)
        try:
            from app.actions import executor

            with SessionLocalChat() as db:
                out = executor.execute(db, actor, read_spec['action_id'], params=params)
        except Exception as exc:                        # noqa: BLE001
            msg = str(getattr(exc, 'message', '') or '') or str(exc)[:200]
            tools.append({'call_id': 'tc-read', 'name': read_spec['action_id'],
                          'args': params, 'result': {'error': msg}, 'is_error': True})
            ans = '读取业务现状失败：%s。本轮未生成确认单，未做任何修改。' % msg
            run = _update_run(run['id'], status='failed', error=ans,
                              facts={**facts, 'steps': steps}) or run
            ev = _evidence(route, status='error', summary=ans, run=run,
                           card=_case_card(run, summary=ans), tools=tools,
                           citations=citations, facts=facts)
            return {'route': route, 'evidence': ev}
        if out.get('status') != 'success':
            msg = str(out.get('error') or out.get('message') or '业务系统拒绝')
            tools.append({'call_id': 'tc-read', 'name': read_spec['action_id'],
                          'args': params, 'result': {'status': out.get('status'),
                                                     'error': msg}, 'is_error': True})
            ans = '读取业务现状失败：%s。本轮未生成确认单，未做任何修改。' % msg
            run = _update_run(run['id'], status='failed', error=ans,
                              facts={**facts, 'steps': steps}) or run
            ev = _evidence(route, status='error', summary=ans, run=run,
                           card=_case_card(run, summary=ans), tools=tools,
                           citations=citations, facts=facts)
            return {'route': route, 'evidence': ev}
        before = out.get('data')
        tools.append({'call_id': 'tc-read', 'name': read_spec['action_id'],
                      'args': params, 'result': {'status': 'success',
                                                 'workStatus': (before or {}).get('workStatus')
                                                 if isinstance(before, dict) else None},
                      'is_error': False})
    if before is not None:
        facts['before'] = before
        facts['read'] = before
        if isinstance(before, dict):
            cur = before.get('workStatus')
            if cur is not None:
                facts['current_status'] = cur
                facts['current_status_text'] = _status_text(cur)
            facts['work_order_name'] = (before.get('workName') or before.get('projectName')
                                        or before.get('name') or '')
            facts['work_code'] = before.get('workCode') or ''
            facts['power_company_name'] = (before.get('powerCompanyName')
                                           or before.get('companyName') or '')
            facts['area_name'] = (before.get('areaName') or before.get('powerAreaName')
                                  or '')
            facts['applicant_name'] = before.get('applicantName') or ''
            facts['budget_total'] = before.get('budgetTotal')
        steps.append({'key': 'read', 'label': '查询现状', 'status': 'done',
                      'detail': '已读取当前工单状态：%s' % facts.get('current_status_text', '')})

    # 3.5) 数据范围（AUTH-01）：出确认单/草稿前按本人和工单组织核对；超出直接拒
    write_spec_early = defn.get('write') or {}
    scope_action = str(write_spec_early.get('action_id') or '')
    scope_facts = {**(facts.get('read') if isinstance(facts.get('read'), dict) else {}),
                   **facts, **slots}
    try:
        from app.actions import write_scope

        scope_res = write_scope.check(actor, scope_action, 'work_order', scope_facts)
    except Exception:                                   # noqa: BLE001 - 校验异常 fail closed
        scope_res = {'checked': True, 'allowed': False, 'reason': 'SCOPE_UNAVAILABLE',
                     'message': '数据范围校验暂不可用，未提交任何修改。'}
    tools.append({'call_id': 'tc-scope', 'name': 'data_scope',
                  'args': {'action_id': scope_action,
                           'dataset': scope_res.get('dataset_code') or ''},
                  'result': {k: scope_res.get(k) for k in (
                      'checked', 'allowed', 'reason', 'scope_kind', 'org_ids',
                      'unit_ids', 'all_scope')},
                  'is_error': bool(scope_res.get('checked')
                                   and not scope_res.get('allowed'))})
    if scope_res.get('checked'):
        if not scope_res.get('allowed'):
            ans = scope_res.get('message') or '超出你的数据范围，未提交任何修改。'
            steps.append({'key': 'scope', 'label': '数据范围', 'status': 'failed',
                          'detail': ans})
            run = _update_run(run['id'], status='failed', error=ans,
                              facts={**facts, 'steps': steps}) or run
            card = _case_card(run, summary=ans)
            ev = _evidence(route, status='error', summary=ans, run=run, card=card,
                           tools=tools, citations=citations, facts=facts)
            ev['error_code'] = 'DATA_SCOPE_DENIED'
            return {'route': route, 'evidence': ev}
        steps.append({'key': 'scope', 'label': '数据范围', 'status': 'done',
                      'detail': '数据范围校验通过（%s）' % (
                          scope_res.get('scope_kind') or 'all')})

    # 4) 规则校验（声明式）
    values = {**slots, **facts}
    if 'target_status' in slots:
        facts['target_status_text'] = _status_text(slots['target_status'])
    values = {**slots, **facts}
    failed = []
    for rule in defn.get('validate') or []:
        if not isinstance(rule, dict):
            continue
        rtype = str(rule.get('type') or '')
        field = str(rule.get('field') or '')
        val = values.get(field)
        if rtype == 'in':
            allowed_vals = rule.get('values') or []
            if val not in allowed_vals:
                failed.append(_render(rule.get('message') or
                                      ('%s 不在允许取值内' % field), values))
        elif rtype == 'changed':
            cur = values.get(str(rule.get('current_field') or 'current_status'))
            if cur is not None and str(cur) == str(val):
                failed.append(_render(rule.get('message') or ('%s 与当前值相同' % field),
                                      values))
        elif rtype == 'transition':
            cur = values.get(str(rule.get('current_field') or 'current_status'))
            want_cur = rule.get('current_in') or []
            if str(val) == str(rule.get('value')) and \
                    str(cur) not in [str(x) for x in want_cur]:
                failed.append(_render(rule.get('message') or
                                      ('%s 当前状态不允许改到 %s' % (field, val)), values))
        elif rtype == 'equals':
            if str(val) != str(rule.get('value')):
                failed.append(_render(rule.get('message') or ('%s 不符合要求' % field),
                                      values))
        elif rtype == 'required':
            if val in (None, ''):
                failed.append(_render(rule.get('message') or ('缺少 %s' % field), values))
    if failed:
        ans = '规则校验未通过：' + '；'.join(failed) + '。未生成确认单，未做任何修改。'
        run = _update_run(run['id'], status='failed', error=ans,
                          facts={**facts, 'steps': steps}) or run
        ev = _evidence(route, status='error', summary=ans, run=run,
                       card=_case_card(run, summary=ans), tools=tools,
                       citations=citations, facts=facts)
        return {'route': route, 'evidence': ev}
    steps.append({'key': 'validate', 'label': '规则校验', 'status': 'done',
                  'detail': '目标状态与当前状态校验通过'})

    # 5) 生成草稿（只出草稿不执行）
    write_spec = defn.get('write') or {}
    write_action = str(write_spec.get('action_id') or '')
    params = _render_params(write_spec.get('params') or {}, values)
    draft = None
    if write_action:
        try:
            from app.actions import drafts

            with SessionLocalChat() as db:
                draft = drafts.create_from_request(db, actor, write_action, params)
        except Exception as exc:                        # noqa: BLE001
            msg = str(getattr(exc, 'message', '') or '') or str(exc)[:200]
            tools.append({'call_id': 'tc-draft', 'name': 'action_draft_create',
                          'args': {'action_id': write_action, 'params': params},
                          'result': {'error': msg}, 'is_error': True})
            ans = '生成确认单失败：%s。本轮未执行任何写操作。' % msg
            run = _update_run(run['id'], status='failed', error=ans, facts=facts) or run
            ev = _evidence(route, status='error', summary=ans, run=run,
                           card=_case_card(run, summary=ans), tools=tools,
                           citations=citations, facts=facts)
            return {'route': route, 'evidence': ev}
        tools.append({'call_id': 'tc-draft', 'name': 'action_draft_create',
                      'args': {'action_id': write_action, 'params': params},
                      'result': {'draft_id': draft.get('draft_id'),
                                 'status': draft.get('status')}, 'is_error': False})
    preview = (draft or {}).get('preview') or {}
    if preview.get('rule_blocked') or (draft or {}).get('card', {}).get('rule_blocked'):
        findings = (preview.get('rule_findings') or
                    (draft or {}).get('card', {}).get('rule_findings') or [])
        texts = [str(f.get('message') or f.get('rule_code') or '') for f in findings
                 if isinstance(f, dict)]
        try:
            if draft and draft.get('draft_id'):
                with SessionLocalChat() as db:
                    drafts.cancel_draft(actor, int(draft['draft_id']))
        except Exception:                               # noqa: BLE001
            pass
        ans = ('规则校验未通过：' + '；'.join(t for t in texts if t) +
               '。未生成确认单，未做任何修改。')
        run = _update_run(run['id'], status='failed', error=ans, draft_id=None,
                          facts={**facts, 'rule_findings': findings}) or run
        ev = _evidence(route, status='error', summary=ans, run=run,
                       card=_case_card(run, summary=ans), tools=tools,
                       citations=citations, facts=facts)
        return {'route': route, 'evidence': ev}

    # 6) 确认单
    conf = defn.get('confirm') or {}
    key_fields = []
    for kf in conf.get('key_fields') or []:
        if not isinstance(kf, dict):
            continue
        key_fields.append({'key': str(kf.get('key') or ''),
                           'label': str(kf.get('label') or ''),
                           'value': _render(kf.get('template') if kf.get('template')
                                            is not None else kf.get('value'), values)})
    sections = []
    for sec in conf.get('sections') or []:
        if not isinstance(sec, dict):
            continue
        items = []
        for it in sec.get('items') or []:
            if not isinstance(it, dict):
                continue
            if it.get('template') is None and it.get('value') is None \
                    and it.get('text') is not None:
                val = _render(it.get('text'), values)
            else:
                val = _render(it.get('template') if it.get('template') is not None
                              else it.get('value'), values)
            items.append({'label': str(it.get('label') or ''), 'value': val})
        sections.append({'title': str(sec.get('title') or ''), 'items': items})
    warnings = [str(w) for w in (conf.get('warnings') or []) if str(w)]
    basis = {'rules': list((preview.get('basis') or {}).get('rules') or []),
             'docs': list(docs_objs)}
    for d in (preview.get('basis') or {}).get('docs') or []:
        basis['docs'].append({'seq': None, 'citation_type': 'rule', 'title': str(d),
                              'snippet': ''})
    reversible = bool(preview.get('reversible') or
                      (draft or {}).get('card', {}).get('reversible') or False)
    reversible_text = (conf.get('reversible_text') or preview.get('reversible_text') or
                       (draft or {}).get('card', {}).get('reversible_text') or '')
    try:
        from app.actions import executor as _executor

        token_ttl = int(getattr(_executor, 'CONFIRM_TTL', 600) or 600)
    except Exception:                                   # noqa: BLE001
        token_ttl = 600
    sheet = {
        'title': str(conf.get('title') or defn.get('name') or '确认单'),
        'case_run_id': run['id'], 'case_code': defn['code'], 'case_name': defn['name'],
        'key_fields': key_fields, 'sections': sections, 'warnings': warnings,
        'basis': basis, 'reversible': reversible, 'reversible_text': reversible_text,
        'action_id': write_action, 'action_draft_id': (draft or {}).get('draft_id'),
        'draft_id': (draft or {}).get('draft_id'),
        'risk_level': (draft or {}).get('risk_level') or '',
        'need_second_confirm': bool((draft or {}).get('need_second_confirm')),
        'expires_at': (draft or {}).get('expires_at'),
        'token_ttl_seconds': token_ttl,
        'confirm_hint': '点确认后才会调用写接口；不确认不会修改任何数据；'
                        '确认令牌有效期 %d 秒且一次性' % token_ttl,
        'identity': facts.get('identity') or {},
        'params': params,
    }
    steps.append({'key': 'confirm', 'label': '本人确认', 'status': 'pending',
                  'detail': '已生成确认单，等待本人确认'})
    run = _update_run(run['id'], status='await_confirm', missing=[], confirm_sheet=sheet,
                      draft_id=(draft or {}).get('draft_id'), steps=steps,
                      facts={**facts, 'after': params}, error='') or run
    facts = {**facts, 'after': params}
    keyvals = {kf['label']: kf['value'] for kf in key_fields if kf.get('value')}
    parts = ['%s %s' % (k, v) for k, v in keyvals.items()]
    ans = ('已核对：' + '；'.join(parts) + '。' if parts else '已核对工单信息。')
    ans += ('已生成确认单，请本人确认后提交' +
            ('（高风险操作需二次确认）' if sheet['need_second_confirm'] else '') +
            '；本轮未执行任何写操作。')
    for w in warnings[:1]:
        ans += w
    card = _case_card(run, confirm=sheet, steps=steps, summary=ans)
    ev = _evidence(route, status='done', summary=ans, run=run, card=card, tools=tools,
                   citations=citations,
                   facts={'case_run_id': run['id'], 'case_code': run['case_code'],
                          'confirm_sheet': sheet, 'slots': run.get('slots') or {},
                          'steps': steps, 'draft_id': sheet.get('action_draft_id')})
    return {'route': route, 'evidence': ev}


# ── 确认 / 取消 / 回执同步 ──────────────────────────────────────────────

def _find_run_by_draft(draft_id: int) -> dict | None:
    try:
        with chat_engine.connect() as conn:
            row = conn.execute(text(
                'SELECT ' + _RUN_COLS + ' FROM office.case_run WHERE draft_id = :d '
                'ORDER BY id DESC LIMIT 1'), {'d': int(draft_id)}).mappings().first()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('case_run by draft failed: %s', exc)
        return None
    return _run_out(row) if row else None


def confirm(actor, run_id: int, *, second_ack: bool = False, state_hash: str = '',
            request=None, notify: bool = True) -> dict:
    """本人确认事项：校验归属 → 调现有草稿确认（令牌/七关/审计）→ 回执/回读。"""
    from app.actions import drafts, executor

    run = get_run(run_id, actor, sync=False)
    if run is None:
        raise executor.ActionError(404, 'CASE_NOT_FOUND', '没有这个事项运行')
    if run.get('actor_login') != str(getattr(actor, 'username', '') or ''):
        raise executor.ActionError(403, 'CASE_FORBIDDEN', '只有事项发起人本人能确认')
    if run.get('status') in ('submitted', 'done'):
        return {'run': run, 'draft': None,
                'message': '这次事项已经提交过，不会重复执行'}
    if run.get('status') != 'await_confirm':
        raise executor.ActionError(409, 'CASE_STATE', '事项当前状态不允许确认：%s' %
                                   run.get('status'))
    draft_id = run.get('draft_id')
    if not draft_id:
        raise executor.ActionError(409, 'CASE_NO_DRAFT', '事项还没有生成确认单草稿')
    with SessionLocalChat() as db:
        res = drafts.confirm_draft(db, actor, int(draft_id), second_ack=bool(second_ack),
                                   state_hash=state_hash or '', request=request)
    out = on_draft_confirmed(int(draft_id), res, notify=notify)
    run2 = (out or {}).get('run') or get_run(run_id, actor, sync=True) or run
    return {'run': run2, 'draft': res, 'message': (out or {}).get('message') or ''}


def cancel(actor, run_id: int) -> dict:
    from app.actions import executor

    run = get_run(run_id, actor, sync=False)
    if run is None:
        raise executor.ActionError(404, 'CASE_NOT_FOUND', '没有这个事项运行')
    if run.get('actor_login') != str(getattr(actor, 'username', '') or ''):
        raise executor.ActionError(403, 'CASE_FORBIDDEN', '只有事项发起人本人能取消')
    if run.get('status') in ('submitted', 'done'):
        raise executor.ActionError(409, 'CASE_STATE', '事项已提交，不能取消')
    if run.get('draft_id'):
        _cancel_draft(actor, int(run['draft_id']))
    run = _update_run(run['id'], status='cancelled', error='',
                      closed_at=datetime.now(timezone.utc)) or run
    return {'run': run, 'cancelled': True}


def set_message_anchor(case_run_id: int, message_id: int | None) -> None:
    """运行时把助手回执/确认消息 id 回填为事项消息锚点。"""
    if not case_run_id or not message_id:
        return
    try:
        with chat_engine.begin() as conn:
            conn.execute(text('UPDATE office.case_run SET message_id = :m, updated_at = now() '
                              'WHERE id = :i'), {'m': int(message_id), 'i': int(case_run_id)})
    except Exception as exc:                            # noqa: BLE001
        logger.debug('case message anchor failed: %s', exc)


def _sync_with_draft(run: dict) -> dict | None:
    """确认单可能走现有 /api/actions/drafts/{id}/confirm 提交；读取时对齐状态。"""
    from app.actions import drafts

    row = drafts.get_row(int(run['draft_id']))
    if row is None:
        return run
    if row.get('status') == 'submitted':
        out = on_draft_confirmed(int(run['draft_id']),
                                 {'status': 'submitted', 'result': row.get('result'),
                                  'receipt_id': row.get('receipt_id') or '',
                                  'request_id': row.get('request_id') or ''},
                                 notify=False)
        return (out or {}).get('run') or run
    if row.get('status') == 'failed':
        run = _update_run(run['id'], status='failed',
                          error=row.get('error') or '提交失败') or run
    return run


def _follow_up(actor, run: dict, defn: dict, result: dict) -> dict:
    fu = defn.get('follow_up') or {}
    read_spec = fu.get('read') or {}
    sheet = run.get('confirm_sheet') or {}
    slots = run.get('slots') or {}
    values = {**slots, **(run.get('facts') or {})}
    write_action = str(sheet.get('action_id') or '')
    data = None
    try:
        from app.actions import executor, registry

        # 优先复用写动作声明的改前回读工具（不重复走动作权限，按本人登录态回读）
        wdefn = registry.get(write_action) if write_action else None
        if wdefn is not None and (wdefn.read_tool_code or getattr(wdefn, 'read_tool_code', '')):
            data = executor.read_current_state(actor, write_action,
                                               sheet.get('params') or {}, defn=wdefn)
        elif read_spec.get('action_id'):
            params = _render_params(read_spec.get('params') or {}, values)
            with SessionLocalChat() as db:
                got = executor.execute(db, actor, read_spec['action_id'], params=params)
            if got.get('status') != 'success':
                return {'ok': False,
                        'error': str(got.get('error') or '回读失败')[:200]}
            data = got.get('data')
    except Exception as exc:                            # noqa: BLE001
        return {'ok': False, 'error': str(getattr(exc, 'message', '') or exc)[:200]}
    data = data if isinstance(data, dict) else {}
    expect = fu.get('expect') or {}
    field = str(expect.get('field') or '')
    want = expect.get('equals')
    if isinstance(want, str):
        want = _render(want, values)
    actual = data.get(field) if field else None
    ok = str(actual) == str(want) if field else True
    return {'ok': ok, 'field': field, 'actual': actual, 'expected': want, 'data': data}


def on_draft_confirmed(draft_id: int, result: dict, *, notify: bool = True) -> dict | None:
    """草稿确认/结果回填后，把对应事项从 await_confirm 推进到 submitted/done。"""
    run = _find_run_by_draft(draft_id)
    if run is None:
        return None
    status = str((result or {}).get('status') or '')
    if run.get('status') in ('submitted', 'done'):
        return {'run': run, 'message': ''}
    if status == 'submitted':
        defn = get_def(case_id=run['case_def_id']) or {}
        actor = _Actor(run.get('actor_login') or '', int(run.get('user_id') or 0))
        fu = {}
        if defn.get('follow_up'):
            try:
                fu = _follow_up(actor, run, defn, result)
            except Exception as exc:                    # noqa: BLE001
                fu = {'ok': False, 'error': str(exc)[:200]}
        receipt = {
            'action_id': (run.get('confirm_sheet') or {}).get('action_id') or '',
            'request_id': (result or {}).get('request_id') or '',
            'receipt_id': (result or {}).get('receipt_id') or '',
            'status': 'success', 'result': (result or {}).get('result'),
            'follow_up': fu,
        }
        new_status = 'done' if fu and fu.get('ok') else 'submitted'
        run = _update_run(run['id'], status=new_status, receipt=receipt, error='',
                          closed_at=datetime.now(timezone.utc)) or run
        if notify:
            _notify_receipt(run, new_status)
        return {'run': run, 'message': '已提交成功并回读核对' if new_status == 'done'
                else '已提交成功'}
    if status == 'unknown':
        receipt = {'status': 'unknown', 'reconcile': (result or {}).get('reconcile'),
                   'message': (result or {}).get('message') or ''}
        run = _update_run(run['id'], receipt=receipt) or run
        if notify:
            _notify_receipt(run, 'unknown')
        return {'run': run, 'message': '执行结果未知，已触发对账查询，未重复提交'}
    if status == 'failed':
        run = _update_run(run['id'], status='failed',
                          error=(result or {}).get('error') or '提交失败') or run
        if notify:
            _notify_receipt(run, 'failed')
        return {'run': run, 'message': '提交失败'}
    return {'run': run, 'message': ''}


class _Actor:
    """轻量 actor（通知/回读用，只有登录名与 user_id）。"""

    def __init__(self, username: str, user_id: int):
        self.username = username
        self.user_id = user_id
        self.display_name = username
        self.is_admin = False
        self.role_codes: list[str] = []
        self.permissions: set[str] = set()


def _notify_receipt(run: dict, status: str) -> None:
    """把回执写回事项所在会话：优先 N-01 通知中心（含秘书私聊卡片），失败回退本机卡片。"""
    receipt = run.get('receipt') or {}
    if status == 'done':
        text = '事项已提交成功，回读状态与目标一致。'
    elif status == 'submitted':
        text = '事项已提交成功。'
    elif status == 'unknown':
        text = '执行结果未知，已触发对账查询，未重复提交。'
    else:
        text = '事项提交失败：%s' % (run.get('error') or '')
    # N-01 就绪：走通知中心（逐人一条 + 秘书 DM 卡片 + 未读），失败再回退本机卡片
    try:
        from app.office import notifications

        nres = notifications.notify_case_update(
            str(run.get('actor_login') or ''), run.get('id'),
            '事项回执：%s' % (run.get('case_code') or '事项'), text,
            source='system', sender_login='',
            priority='normal', dedupe_key='case:%s:%s' % (run.get('id'), status),
            meta={'case_run_id': run.get('id'), 'case_code': run.get('case_code'),
                  'status': status})
        if isinstance(nres, dict) and (nres.get('notification_id') or nres.get('reused')
                                       or nres.get('row')):
            return
    except Exception as exc:                            # noqa: BLE001 - N-01 不可用走旧通道
        logger.debug('case notify via notifications failed, fallback chat: %s', exc)
    try:
        from sqlalchemy import select

        from app.chat.api import _append
        from app.chat.models import Conversation

        conv_id = run.get('conversation_id')
        if not conv_id:
            return
        card = {'type': 'case_receipt', 'case_run_id': run.get('id'),
                'case_code': run.get('case_code'), 'status': status,
                'title': '事项回执', 'receipt': receipt, 'answer': text,
                'run_id': str(run.get('run_id') or '')}
        with SessionLocalChat.begin() as db:
            conv = db.execute(select(Conversation).where(
                Conversation.id == int(conv_id)).with_for_update()).scalar_one_or_none()
            if conv is None:
                return
            _append(db, conv, login='secretary', kind='card', body={'text': text},
                    sender_kind='bot', card_json=card, reply_to_id=None)
    except Exception as exc:                            # noqa: BLE001 - 回执消息失败不挡结果
        logger.warning('case receipt notify failed run=%s: %s', run.get('id'), exc)


# ── 供 AP-01 接入包导入 / 运行查询扩展用 ────────────────────────────────

def case_public(defn: dict) -> dict:
    """给前端/接入包扫描的事项公开结构（不含内部实现细节）。"""
    return {
        'id': defn.get('id'), 'code': defn.get('code'), 'name': defn.get('name'),
        'description': defn.get('description') or '', 'system': defn.get('system') or '',
        'enabled': bool(defn.get('enabled', True)),
        'version_no': defn.get('version_no') or 1,
        'trigger': defn.get('trigger') or {},
        'slots': [{k: s.get(k) for k in ('key', 'label', 'type', 'required', 'ask',
                                         'synonyms', 'aliases', 'patterns')
                   if s.get(k) is not None} for s in (defn.get('slots') or [])
                  if isinstance(s, dict)],
        'read': defn.get('read') or {}, 'write': defn.get('write') or {},
        'confirm': defn.get('confirm') or {}, 'follow_up': defn.get('follow_up') or {},
        'knowledge': defn.get('knowledge') or [], 'validate': defn.get('validate') or [],
        'identity': defn.get('identity') or {},
    }
