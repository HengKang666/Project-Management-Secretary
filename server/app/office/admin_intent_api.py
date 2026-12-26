# -*- coding: utf-8 -*-
"""管理后台-意图路由配置（ADM-01 / B11）。

前缀 `/api/office/admin`，功能码 `office.admin.config`：
- GET    /intent-rules                 列表（enabled/module/intent_code/q/分页）
- GET    /intent-rules/{id}            详情
- POST   /intent-rules                 新建（保存后发布 routes 域）
- PATCH  /intent-rules/{id}            修改（version_no+1，保存后发布 routes 域）
- DELETE /intent-rules/{id}            删除（发布 routes 域）

路由由 RUN-01 `intent.route()` 读取 `office.intent_rule`；每次保存/删除后调用
`office.config.publish_domains_detail(['routes'], actor, note=...)` 留不可变快照与版本。
写操作写 `base.audit_log`（intent_rule.create/update/delete）；默认 10 条种子不在本模块
里改（管理员仍可按配置修改/停用/删除单条规则）。
"""
from __future__ import annotations

import json
import logging
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core.database import chat_engine
from app.core.deps import CurrentActor, get_current_actor
from app.office import policy as office_policy

logger = logging.getLogger(__name__)
router = APIRouter(prefix='/office/admin', tags=['办公平台-管理-意图路由'])

_ADMIN_FUNCTION = 'office.admin.config'

INTENT_CODES = ('data.query', 'data.analysis', 'prescreen', 'alert.manage', 'writing',
                'action.write', 'task.dispatch', 'kb.ask', 'chat.smalltalk',
                'memory.remember', 'memory.recall')
MODULE_BY_INTENT = {
    'data.query': 'data', 'data.analysis': 'analysis', 'prescreen': 'prescreen',
    'alert.manage': 'alert', 'writing': 'writing', 'action.write': 'action',
    'task.dispatch': 'task', 'kb.ask': 'kb', 'chat.smalltalk': 'chat',
    'memory.remember': 'memory', 'memory.recall': 'memory',
}
MODULES = ('data', 'analysis', 'prescreen', 'alert', 'writing', 'action', 'task', 'kb',
           'chat', 'memory')
# 与 intent.extract_slots 能产出的槽位对齐（required_slots 只允许这些名字）
SLOT_NAMES = ('metric', 'time', 'action', 'object', 'object_type', 'object_id',
              'work_status', 'due', 'owner', 'owner_name', 'template_code', 'doc_type',
              'draft_id', 'todo_ref', 'context')
_CODE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$')
_PRIORITY_MIN, _PRIORITY_MAX = 0, 10000


def _admin(actor: CurrentActor = Depends(
        office_policy.require_function(_ADMIN_FUNCTION))) -> CurrentActor:
    return actor


def _err(status: int, code: str, message: str):
    raise HTTPException(status_code=status, detail={'code': code, 'message': message})


def _bad(message: str):
    _err(400, 'BAD_INTENT_RULE', message)


def _audit(action: str, actor: CurrentActor, *, resource_id: int | None,
           resource_name: str, detail: dict) -> None:
    try:
        from app.core.database import SessionLocal
        from app.services import audit as audit_svc

        db = SessionLocal()
        try:
            audit_svc.log_action(db, actor=actor, action=action,
                                 resource_type='office_intent_rule',
                                 resource_id=resource_id,
                                 resource_name=(resource_name or '')[:250],
                                 detail=detail, result='success', commit=True)
        finally:
            db.close()
    except Exception as exc:                            # noqa: BLE001 - 审计失败不回滚配置
        logger.warning('office intent rule audit failed (%s): %s', action, exc)


def _json(value, default):
    if value is None:
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return default
    return value


def _rule_out(row) -> dict:
    d = dict(row)
    for k, default in (('examples', []), ('keywords', []), ('required_slots', []),
                       ('slot_spec', {}), ('capabilities', []), ('config', {})):
        d[k] = _json(d.get(k), default)
    d['enabled'] = bool(d.get('enabled'))
    d['priority'] = int(d.get('priority') or 0)
    d['version_no'] = int(d.get('version_no') or 1)
    if hasattr(d.get('created_at'), 'isoformat'):
        d['created_at'] = d['created_at'].isoformat()
    if hasattr(d.get('updated_at'), 'isoformat'):
        d['updated_at'] = d['updated_at'].isoformat()
    return d


_SELECT = ('SELECT id, code, name, intent_code, module, examples, keywords, required_slots, '
           'slot_spec, capabilities, priority, enabled, config, version_no, updated_by, '
           'created_at, updated_at FROM office.intent_rule')


# ── 校验（code / 路由码 / 模块 / 优先级 / 槽位 / 关键词）─────────────────

def _validate(rule: dict) -> dict:
    code = str(rule.get('code') or '').strip()
    if not code:
        _bad('code 不能为空')
    if not _CODE_RE.match(code):
        _bad('code 只能是字母/数字/_.:-，长度 1-64：%s' % code)
    name = str(rule.get('name') or '').strip()
    if len(name) > 120:
        _bad('name 不能超过 120 字')
    intent_code = str(rule.get('intent_code') or '').strip()
    if intent_code not in INTENT_CODES:
        _bad('intent_code 不在支持的路由码内（可选：%s）' % ','.join(INTENT_CODES))
    module = str(rule.get('module') or '').strip() or MODULE_BY_INTENT[intent_code]
    if module not in MODULES:
        _bad('module 不在支持范围（可选：%s）' % ','.join(MODULES))
    examples = rule.get('examples')
    if not isinstance(examples, list) or len(examples) > 50:
        _bad('examples 必须是字符串数组（最多 50 条）')
    ex_out = []
    for x in examples:
        if not isinstance(x, str) or not x.strip():
            _bad('examples 每项必须是非空字符串')
        if len(x) > 500:
            _bad('examples 单条不能超过 500 字')
        ex_out.append(x.strip())
    keywords = rule.get('keywords')
    if not isinstance(keywords, list) or len(keywords) > 200:
        _bad('keywords 必须是数组（最多 200 条），每项 {word, weight}')
    kw_out = []
    for item in keywords:
        if not isinstance(item, dict):
            _bad('keywords 每项必须是 {word, weight} 对象')
        word = str(item.get('word') or '').strip()
        if not word or len(word) > 64:
            _bad('keywords.word 不能为空且最多 64 字')
        weight = item.get('weight', 1)
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            _bad('keywords.weight 必须是数字')
        if weight <= 0 or weight > 100:
            _bad('keywords.weight 必须在 0~100 之间')
        kw_out.append({'word': word, 'weight': weight})
    required = rule.get('required_slots')
    if not isinstance(required, list) or len(required) > 20:
        _bad('required_slots 必须是槽位名数组（最多 20 个）')
    req_out = []
    for s in required:
        if not isinstance(s, str) or s not in SLOT_NAMES:
            _bad('required_slots 含不支持的槽位：%s（可选：%s）' % (
                s, ','.join(SLOT_NAMES)))
        if s not in req_out:
            req_out.append(s)
    spec = rule.get('slot_spec')
    if not isinstance(spec, dict):
        _bad('slot_spec 必须是对象')
    for key in ('action_map', 'object_type_map', 'template_map'):
        v = spec.get(key)
        if v is not None:
            if not isinstance(v, dict) or any(
                    not isinstance(k, str) or not isinstance(val, str)
                    for k, val in v.items()):
                _bad('slot_spec.%s 必须是 字符串→字符串 对象' % key)
    if 'metrics' in spec and spec['metrics'] is not None:
        if not isinstance(spec['metrics'], list) or any(
                not isinstance(m, dict) for m in spec['metrics']):
            _bad('slot_spec.metrics 必须是对象数组')
    if 'metric_source' in spec and spec['metric_source'] is not None \
            and not isinstance(spec['metric_source'], str):
        _bad('slot_spec.metric_source 必须是字符串')
    caps = rule.get('capabilities')
    if not isinstance(caps, list) or any(not isinstance(c, str) or not c.strip()
                                         for c in caps):
        _bad('capabilities 必须是非空字符串数组')
    priority = rule.get('priority')
    if isinstance(priority, bool) or not isinstance(priority, int):
        _bad('priority 必须是整数')
    if priority < _PRIORITY_MIN or priority > _PRIORITY_MAX:
        _bad('priority 必须在 %d~%d 之间' % (_PRIORITY_MIN, _PRIORITY_MAX))
    enabled = rule.get('enabled')
    if not isinstance(enabled, bool):
        _bad('enabled 必须是布尔值')
    config = rule.get('config')
    if not isinstance(config, dict):
        _bad('config 必须是对象')
    for key in ('fallback', 'followup'):
        if key in config and not isinstance(config[key], bool):
            _bad('config.%s 必须是布尔值' % key)
    if 'ask_if_confidence_lt' in config:
        v = config['ask_if_confidence_lt']
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1:
            _bad('config.ask_if_confidence_lt 必须在 0~1 之间')
    try:
        json.dumps(spec, ensure_ascii=False)
        json.dumps(config, ensure_ascii=False)
    except (TypeError, ValueError):
        _bad('slot_spec / config 必须是合法 JSON 对象')
    return {'code': code, 'name': name, 'intent_code': intent_code, 'module': module,
            'examples': ex_out, 'keywords': kw_out, 'required_slots': req_out,
            'slot_spec': spec, 'capabilities': [str(c).strip() for c in caps],
            'priority': priority, 'enabled': enabled, 'config': config}


class IntentRuleIn(BaseModel):
    code: str = ''
    name: str = ''
    intent_code: str = ''
    module: str = ''
    examples: list = Field(default_factory=list)
    keywords: list = Field(default_factory=list)
    required_slots: list = Field(default_factory=list)
    slot_spec: dict = Field(default_factory=dict)
    capabilities: list = Field(default_factory=list)
    priority: int = 100
    enabled: bool = True
    config: dict = Field(default_factory=dict)


class IntentRulePatchIn(BaseModel):
    code: str | None = None
    name: str | None = None
    intent_code: str | None = None
    module: str | None = None
    examples: list | None = None
    keywords: list | None = None
    required_slots: list | None = None
    slot_spec: dict | None = None
    capabilities: list | None = None
    priority: int | None = None
    enabled: bool | None = None
    config: dict | None = None


def _publish_routes(actor: CurrentActor, note: str) -> dict:
    try:
        from app.office import config as office_config

        rel = office_config.publish_domains_detail(['routes'], actor, note=note)
        return {'batch_id': rel.get('batch_id'), 'releases': rel.get('releases') or [],
                'active': rel.get('active') or []}
    except Exception as exc:                            # noqa: BLE001 - 保存已成功，发布结果如实返回
        logger.warning('intent rule routes publish failed: %s', exc)
        return {'batch_id': None, 'releases': [], 'active': [],
                'error': '%s: %s' % (type(exc).__name__, str(exc)[:200])}


# ── CRUD ────────────────────────────────────────────────────────────────

@router.get('/intent-rules', summary='意图路由规则列表（配置驱动路由）')
def intent_rules_list(enabled: bool | None = None, module: str | None = None,
                      intent_code: str | None = None, q: str | None = None,
                      limit: int = Query(100, ge=1, le=200),
                      offset: int = Query(0, ge=0),
                      actor: CurrentActor = Depends(_admin)):
    where, params = [], {'lim': limit, 'off': offset}
    if enabled is not None:
        where.append('enabled = :en')
        params['en'] = 1 if enabled else 0
    if module:
        where.append('module = :module')
        params['module'] = module
    if intent_code:
        where.append('intent_code = :ic')
        params['ic'] = intent_code
    if q and q.strip():
        where.append("(code ILIKE :q OR name ILIKE :q OR intent_code ILIKE :q "
                     "OR examples::text ILIKE :q OR keywords::text ILIKE :q)")
        params['q'] = '%' + q.strip() + '%'
    cond = (' WHERE ' + ' AND '.join(where)) if where else ''
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*) FROM office.intent_rule' + cond),
                                 params).scalar() or 0)
        rows = conn.execute(text(
            _SELECT + cond + ' ORDER BY priority DESC, id LIMIT :lim OFFSET :off'),
            params).mappings().all()
    return {'items': [_rule_out(r) for r in rows], 'total': total,
            'limit': limit, 'offset': offset}


@router.get('/intent-rules/{rule_id}', summary='意图路由规则详情')
def intent_rule_get(rule_id: int, actor: CurrentActor = Depends(_admin)):
    with chat_engine.connect() as conn:
        row = conn.execute(text(_SELECT + ' WHERE id = :i'), {'i': int(rule_id)}).mappings().first()
    if row is None:
        _err(404, 'INTENT_RULE_NOT_FOUND', '意图路由规则不存在：%s' % rule_id)
    return _rule_out(row)


@router.post('/intent-rules', summary='新建意图路由规则（保存后发布 routes 域）')
def intent_rule_create(body: IntentRuleIn, actor: CurrentActor = Depends(_admin)):
    data = _validate(body.model_dump())
    try:
        with chat_engine.begin() as conn:
            dup = conn.execute(text(
                'SELECT id FROM office.intent_rule WHERE code = :c'),
                {'c': data['code']}).scalar()
            if dup is not None:
                _err(409, 'INTENT_RULE_EXISTS', '规则编号已存在：%s' % data['code'])
            row = conn.execute(text("""
                INSERT INTO office.intent_rule
                    (code, name, intent_code, module, examples, keywords, required_slots,
                     slot_spec, capabilities, priority, enabled, config, version_no,
                     updated_by)
                VALUES (:code, :name, :intent_code, :module, CAST(:examples AS jsonb),
                        CAST(:keywords AS jsonb), CAST(:required_slots AS jsonb),
                        CAST(:slot_spec AS jsonb), CAST(:capabilities AS jsonb),
                        :priority, :enabled, CAST(:config AS jsonb), 1, :by)
                RETURNING id, code, name, intent_code, module, examples, keywords,
                          required_slots, slot_spec, capabilities, priority, enabled,
                          config, version_no, updated_by, created_at, updated_at"""), {
                'code': data['code'], 'name': data['name'], 'intent_code': data['intent_code'],
                'module': data['module'],
                'examples': json.dumps(data['examples'], ensure_ascii=False),
                'keywords': json.dumps(data['keywords'], ensure_ascii=False),
                'required_slots': json.dumps(data['required_slots'], ensure_ascii=False),
                'slot_spec': json.dumps(data['slot_spec'], ensure_ascii=False),
                'capabilities': json.dumps(data['capabilities'], ensure_ascii=False),
                'priority': data['priority'], 'enabled': 1 if data['enabled'] else 0,
                'config': json.dumps(data['config'], ensure_ascii=False),
                'by': str(getattr(actor, 'username', '') or ''),
            }).mappings().one()
    except HTTPException:
        raise
    rule = _rule_out(row)
    rel = _publish_routes(actor, 'intent_rule.create %s' % rule['code'])
    _audit('intent_rule.create', actor, resource_id=rule['id'], resource_name=rule['code'],
           detail={'rule': {k: rule[k] for k in ('code', 'name', 'intent_code', 'module',
                                                 'priority', 'enabled')},
                   'release_batch_id': rel.get('batch_id')})
    rule['release'] = rel
    return rule


@router.patch('/intent-rules/{rule_id}', summary='修改意图路由规则（保存后发布 routes 域）')
def intent_rule_patch(rule_id: int, body: IntentRulePatchIn,
                      actor: CurrentActor = Depends(_admin)):
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        _err(400, 'BAD_REQUEST', '没有要修改的字段')
    try:
        with chat_engine.begin() as conn:
            cur = conn.execute(text(_SELECT + ' WHERE id = :i FOR UPDATE'),
                               {'i': int(rule_id)}).mappings().first()
            if cur is None:
                _err(404, 'INTENT_RULE_NOT_FOUND', '意图路由规则不存在：%s' % rule_id)
            merged = _rule_out(cur)
            merged.update(changes)
            data = _validate(merged)
            if data['code'] != cur['code']:
                dup = conn.execute(text(
                    'SELECT id FROM office.intent_rule WHERE code = :c AND id <> :i'),
                    {'c': data['code'], 'i': int(rule_id)}).scalar()
                if dup is not None:
                    _err(409, 'INTENT_RULE_EXISTS', '规则编号已存在：%s' % data['code'])
            row = conn.execute(text("""
                UPDATE office.intent_rule SET
                    code = :code, name = :name, intent_code = :intent_code,
                    module = :module, examples = CAST(:examples AS jsonb),
                    keywords = CAST(:keywords AS jsonb),
                    required_slots = CAST(:required_slots AS jsonb),
                    slot_spec = CAST(:slot_spec AS jsonb),
                    capabilities = CAST(:capabilities AS jsonb),
                    priority = :priority, enabled = :enabled,
                    config = CAST(:config AS jsonb),
                    version_no = version_no + 1, updated_by = :by, updated_at = now()
                WHERE id = :i
                RETURNING id, code, name, intent_code, module, examples, keywords,
                          required_slots, slot_spec, capabilities, priority, enabled,
                          config, version_no, updated_by, created_at, updated_at"""), {
                'code': data['code'], 'name': data['name'], 'intent_code': data['intent_code'],
                'module': data['module'],
                'examples': json.dumps(data['examples'], ensure_ascii=False),
                'keywords': json.dumps(data['keywords'], ensure_ascii=False),
                'required_slots': json.dumps(data['required_slots'], ensure_ascii=False),
                'slot_spec': json.dumps(data['slot_spec'], ensure_ascii=False),
                'capabilities': json.dumps(data['capabilities'], ensure_ascii=False),
                'priority': data['priority'], 'enabled': 1 if data['enabled'] else 0,
                'config': json.dumps(data['config'], ensure_ascii=False),
                'by': str(getattr(actor, 'username', '') or ''), 'i': int(rule_id),
            }).mappings().one()
    except HTTPException:
        raise
    rule = _rule_out(row)
    rel = _publish_routes(actor, 'intent_rule.update %s' % rule['code'])
    _audit('intent_rule.update', actor, resource_id=rule['id'], resource_name=rule['code'],
           detail={'changes': {k: changes[k] for k in changes},
                   'old_code': cur['code'], 'version_no': rule['version_no'],
                   'release_batch_id': rel.get('batch_id')})
    rule['release'] = rel
    return rule


@router.delete('/intent-rules/{rule_id}', summary='删除意图路由规则（保存后发布 routes 域）')
def intent_rule_delete(rule_id: int, actor: CurrentActor = Depends(_admin)):
    with chat_engine.begin() as conn:
        row = conn.execute(text(
            'DELETE FROM office.intent_rule WHERE id = :i '
            'RETURNING id, code, name, intent_code, module, priority, enabled'),
            {'i': int(rule_id)}).mappings().first()
    if row is None:
        _err(404, 'INTENT_RULE_NOT_FOUND', '意图路由规则不存在：%s' % rule_id)
    rule = dict(row)
    rel = _publish_routes(actor, 'intent_rule.delete %s' % rule['code'])
    _audit('intent_rule.delete', actor, resource_id=int(rule['id']),
           resource_name=rule['code'],
           detail={'rule': rule, 'release_batch_id': rel.get('batch_id')})
    return {'ok': True, 'id': int(rule['id']), 'code': rule['code'], 'release': rel}
