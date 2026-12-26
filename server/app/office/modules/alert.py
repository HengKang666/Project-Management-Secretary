# -*- coding: utf-8 -*-
"""智能预警（DATA-02）：按 active 预警规则扫描、落个人待办 + 私聊、查询与解释。"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import time
import uuid

from sqlalchemy import text

from app.core.database import chat_engine
from app.core.deps import CurrentActor
from app.office import rules as office_rules
from app.office import semantic as office_semantic

logger = logging.getLogger(__name__)

_LAST_TICK: dict[str, dt.datetime] = {}
_ALERT_STATUS = ('pending', 'doing', 'closed', 'cancelled')


def reset_schedule_state() -> None:
    _LAST_TICK.clear()


def _jsonb(value) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


def _iso(v):
    return v.isoformat() if hasattr(v, 'isoformat') else (v if v is not None else '')


def _norm_now(now) -> dt.datetime:
    if now is None:
        return dt.datetime.now().astimezone()
    if isinstance(now, str):
        try:
            now = dt.datetime.fromisoformat(now.replace('Z', '+00:00'))
        except ValueError:
            raise office_rules.RuleEvalError(400, 'BAD_TIME', 'now 必须是 ISO 时间')
    if now.tzinfo is None:
        now = now.astimezone()
    return now


def _schedule_minutes(trigger: dict):
    s = trigger.get('schedule')
    if s is None:
        s = trigger.get('interval_minutes')
        if s is None:
            return None
        try:
            return max(1, int(s))
        except (TypeError, ValueError):
            return None
    if isinstance(s, (int, float)):
        return max(1, int(s))
    text_s = str(s).strip().lower()
    if text_s in ('manual', 'none', 'off'):
        return -1
    if text_s == 'hourly':
        return 60
    if text_s in ('daily', 'day'):
        return 1440
    m = re.match(r'^(\d+)\s*(m|min|minutes|h|hour|hours|d|day|days)$', text_s)
    if m:
        n = int(m.group(1))
        unit = m.group(2)
        if unit.startswith('d'):
            return n * 1440
        if unit.startswith('h'):
            return n * 60
        return max(1, n)
    return None


def _due(rule_code: str, trigger: dict, now: dt.datetime) -> bool:
    minutes = _schedule_minutes(trigger)
    if minutes == -1:
        return False
    last = _LAST_TICK.get(rule_code)
    if last is None or minutes is None:
        return True
    return (now - last).total_seconds() >= minutes * 60


def actor_for_login(login: str) -> CurrentActor:
    login = str(login or '').strip()
    row = None
    try:
        with chat_engine.connect() as conn:
            row = conn.execute(text(
                "SELECT id, username, display_name, role FROM base.app_user "
                "WHERE username = :l AND status = 'active' LIMIT 1"), {'l': login}
            ).mappings().first()
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office alert actor lookup failed (%s): %s', login, exc)
    role = str(row.get('role') or '') if row else ''
    return CurrentActor(
        type='user', user_id=int(row['id']) if row else None, username=login,
        display_name=(str(row.get('display_name') or login) if row else login),
        role_codes=([role] if role else []), permissions=set())


def _level(severity: str) -> str:
    return {'critical': 'high', 'warn': 'mid', 'info': 'low'}.get(str(severity), 'mid')


def _parse_dedupe(key: str):
    s = str(key or '')
    if not s.startswith('alert:'):
        return '', '', ''
    rest = s[len('alert:'):]
    rule_code, sep, tail = rest.partition(':')
    if not sep:
        return rule_code, '', ''
    obj, sep2, date_s = tail.rpartition(':')
    if not sep2:
        return rule_code, tail, ''
    return rule_code, obj, date_s


def _fmt(v) -> str:
    return str(office_rules.jsonable(v))


def _explanation_text(def_row: dict, version: dict, res: dict) -> str:
    basis = res.get('basis') or {}
    lines = []
    if res.get('message'):
        lines.append(str(res['message']))
    lines.append('规则：%s（版本 v%s，严重级 %s）' % (
        def_row.get('code'), version.get('version_no'), version.get('severity')))
    lines.append('实际值：%s；阈值：%s' % (_fmt(res.get('actual')), _fmt(res.get('threshold'))))
    if basis.get('doc_id') or basis.get('clause') or basis.get('doc_name'):
        basis_txt = '依据：'
        if basis.get('doc_name'):
            basis_txt += '《%s》' % basis['doc_name']
        if basis.get('clause'):
            basis_txt += ' %s' % basis['clause']
        if not basis.get('doc_name') and basis.get('doc_id'):
            basis_txt += '文档 %s' % basis['doc_id']
        lines.append(basis_txt)
    if res.get('suggestion'):
        lines.append('建议：%s' % res['suggestion'])
    return '\n'.join(x for x in lines if str(x).strip())


def _existing_task_id(dedupe_key: str):
    with chat_engine.connect() as conn:
        val = conn.execute(text(
            'SELECT id FROM ad_chat.chat_task WHERE dedupe_key = :k AND deleted_flag = 0'),
            {'k': dedupe_key}).scalar()
    return int(val) if val is not None else None


def _write_explain_event(task_id: int, payload: dict) -> None:
    try:
        with chat_engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO ad_chat.chat_task_event
                    (task_id, action, actor_login, actor_name, to_status, content, payload)
                VALUES (:t, 'note', 'office_alert', '智能预警', '', '预警依据',
                        CAST(:p AS jsonb))"""), {'t': int(task_id), 'p': _jsonb(payload)})
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office alert explain event failed task=%s: %s', task_id, exc)


def _alert_title(def_row: dict, version: dict, res: dict) -> str:
    code = str(def_row.get('code') or '')
    msg = str(res.get('message') or '').strip() or ('预警 %s 命中' % code)
    extra = []
    if code and code not in msg:
        extra.append('规则 %s' % code)
    actual = res.get('actual')
    threshold = res.get('threshold')
    if actual is not None and _fmt(actual) not in msg:
        extra.append('实际 %s' % _fmt(actual))
    if threshold is not None and _fmt(threshold) not in msg:
        extra.append('阈值 %s' % _fmt(threshold))
    if extra:
        msg = '%s（%s）' % (msg, '，'.join(extra))
    return msg[:240]


def _create_task(def_row: dict, version: dict, res: dict, owner: str, subject: str,
                 dedupe_key: str) -> dict | None:
    from app.chat.task_store import create_task

    owner_name = ''
    try:
        from app.services import identity as identity_svc

        owner_name = str(identity_svc.who(owner).get('name') or '')
    except Exception:                                   # noqa: BLE001
        owner_name = ''
    requirement = _explanation_text(def_row, version, res)
    title = _alert_title(def_row, version, res)
    me = {'login': str(def_row.get('owner_login') or version.get('owner_login') or 'office_alert'),
          'name': '智能预警'}
    try:
        task = create_task(
            me, title=title, requirement=requirement, owner_login=owner,
            level=_level(str(version.get('severity') or 'warn')), owner_name=owner_name,
            dedupe_key=dedupe_key, source='alert', source_text=requirement)
        return task
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office alert create task failed (%s): %s', dedupe_key, exc)
        return None


def _task_event_meta(task_id: int, def_row: dict, version: dict, res: dict, owner: str,
                     object_val: str, day: str, dedupe_key: str) -> dict:
    basis = res.get('basis') or {'doc_id': None, 'clause': '', 'doc_name': None}
    return {
        'kind': 'office_alert_explain', 'rule_code': def_row.get('code'),
        'rule_id': def_row.get('id'), 'rule_name': def_row.get('name') or '',
        'rule_version': version.get('version_no'), 'version_id': version.get('id'),
        'severity': version.get('severity') or 'warn', 'actual': res.get('actual'),
        'threshold': res.get('threshold'), 'message': res.get('message'),
        'suggestion': res.get('suggestion') or '', 'basis': basis, 'owner_login': owner,
        'object': object_val, 'date': day, 'dedupe_key': dedupe_key,
    }


def _module_run(run_id: str, module_input: dict, output: dict, elapsed_ms: int) -> None:
    try:
        with chat_engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO office.module_run
                    (run_id, module, input, output, status, error, elapsed_ms)
                VALUES (CAST(:run AS uuid), 'alert', CAST(:inp AS jsonb), CAST(:out AS jsonb),
                        'done', '', :ms)"""), {
                'run': run_id, 'inp': _jsonb(module_input), 'out': _jsonb(output),
                'ms': int(elapsed_ms),
            })
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office alert module_run failed: %s', exc)


def scan(*, dry_run: bool = True, actor=None, rule_code: str | None = None, now=None,
         trigger: str = 'manual', force: bool = True, record_run: bool = True) -> dict:
    """扫一轮预警规则。dry_run=True 只返回命中，不落待办/通知。"""
    started = time.perf_counter()
    now = _norm_now(now)
    day = now.date().isoformat()
    run_id = str(uuid.uuid4())
    rules = office_rules.load_active_rules('alert', rule_code)
    scanned_rules = 0
    evaluated = 0
    created = 0
    skipped = 0
    hits: list[dict] = []
    errors: list[dict] = []
    skipped_rules: list[str] = []
    new_tasks: list[dict] = []

    if not rules:
        output = {
            'status': 'not_configured', 'message': '未配置预警规则', 'dry_run': bool(dry_run),
            'scanned_rules': 0, 'evaluated': 0, 'hits': 0, 'created': 0, 'skipped': 0,
            'items': [], 'errors': [], 'run_id': run_id,
        }
        if record_run and trigger == 'manual':
            _module_run(run_id, {'trigger': trigger, 'dry_run': bool(dry_run)},
                        output, int((time.perf_counter() - started) * 1000))
        return output

    for item in rules:
        def_row = item.get('def') or {}
        version = item.get('version') or {}
        code = str(def_row.get('code') or '')
        trig = version.get('trigger') if isinstance(version.get('trigger'), dict) else {}
        if trigger == 'tick' and not force and not _due(code, trig, now):
            skipped_rules.append(code)
            continue
        scanned_rules += 1
        try:
            owners = []
            raw_owners = trig.get('owners')
            if isinstance(raw_owners, list):
                owners = [str(x).strip() for x in raw_owners if str(x or '').strip()]
            if not owners:
                one = str(trig.get('owner_login') or '').strip()
                if one:
                    owners = [one]
                else:
                    fallback = str(def_row.get('owner_login') or version.get('owner_login') or '').strip()
                    owners = [fallback] if fallback else []
            if not owners:
                errors.append({'rule_code': code, 'rule_version': version.get('version_no'),
                               'error': {'status': 400, 'code': 'NO_OWNER',
                                         'message': '预警规则未配置 owner_login/owners，不知道通知谁'}})
                continue
            metric_params = trig.get('metric_params') or trig.get('params')
            if not isinstance(metric_params, dict):
                metric_params = {}
            mode = str(trig.get('mode') or ('dataset' if trig.get('dataset_code') else 'metric'))
            if mode == 'dataset':
                ds_code = str(trig.get('dataset_code') or '').strip()
                if not ds_code:
                    errors.append({'rule_code': code, 'rule_version': version.get('version_no'),
                                   'error': {'status': 400, 'code': 'BAD_TRIGGER',
                                             'message': 'dataset 模式缺少 trigger.dataset_code'}})
                    continue
                obj_field = str(trig.get('object_field') or 'id').strip()
                owner_field = str(trig.get('owner_field') or '').strip()
                fields_wanted = trig.get('fields')
                if isinstance(fields_wanted, list):
                    fields_wanted = list(fields_wanted)
                    for extra in (obj_field, owner_field):
                        if extra and extra not in fields_wanted:
                            fields_wanted.append(extra)
                else:
                    fields_wanted = None
                try:
                    row_limit = int(trig.get('row_limit') or 500)
                except (TypeError, ValueError):
                    row_limit = 500
                row_limit = max(1, min(row_limit, 5000))
                for owner in owners:
                    actor_o = actor_for_login(owner)
                    try:
                        info = office_rules.fetch_dataset_rows(
                            actor_o, ds_code, fields=fields_wanted,
                            filters=trig.get('filters') or [], limit=row_limit)
                    except office_rules.RuleEvalError as exc:
                        errors.append({'rule_code': code, 'rule_version': version.get('version_no'),
                                       'owner_login': owner, 'error': {'status': exc.status,
                                                                       'code': exc.code,
                                                                       'message': exc.message}})
                        continue
                    for row in info.get('rows') or []:
                        if owner_field:
                            row_owner = str(row.get(owner_field) or '').strip()
                            if row_owner and row_owner != owner:
                                continue
                            recipient = row_owner or owner
                        else:
                            recipient = owner
                        raw_obj = row.get(obj_field) if obj_field else None
                        if raw_obj is None:
                            raw_obj = row.get('id')
                        object_val = str(raw_obj).strip() if raw_obj is not None else ''
                        if not object_val:
                            object_val = 'row'
                        res = office_rules.evaluate_rule(
                            item, actor=actor_o, facts=row, metric_params=metric_params)
                        evaluated += 1
                        _collect_hit(item, def_row, version, res, recipient, object_val, day,
                                     dry_run, hits, errors, new_tasks, code)
            else:
                object_base = str(trig.get('object') or trig.get('object_key') or '').strip()
                for owner in owners:
                    actor_o = actor_for_login(owner)
                    object_val = object_base
                    if not object_val:
                        if len(owners) > 1:
                            object_val = owner
                        else:
                            object_val = (office_rules.first_metric_ref(
                                version.get('condition') or {}) or code)
                    facts = trig.get('facts') if isinstance(trig.get('facts'), dict) else {}
                    res = office_rules.evaluate_rule(
                        item, actor=actor_o, facts=facts, metric_params=metric_params)
                    evaluated += 1
                    _collect_hit(item, def_row, version, res, owner, object_val, day,
                                 dry_run, hits, errors, new_tasks, code)
        finally:
            if trigger == 'tick':
                _LAST_TICK[code] = now

    if not dry_run and new_tasks:
        from app.chat import alert_notify

        try:
            notify = alert_notify.notify_tasks(new_tasks)
        except Exception as exc:                        # noqa: BLE001
            notify = {'sent': 0, 'skipped': 0, 'failed': len(new_tasks),
                      'errors': [{'error': str(exc)[:200]}]}
        notify_out = notify
    else:
        notify_out = {'sent': 0, 'skipped': 0, 'failed': 0, 'errors': []}
    created = sum(1 for x in hits if x.get('created'))
    skipped = sum(1 for x in hits if x.get('duplicate'))
    output = {
        'status': 'ok', 'dry_run': bool(dry_run), 'scanned_rules': scanned_rules,
        'evaluated': evaluated, 'hits': len(hits), 'created': created, 'skipped': skipped,
        'items': hits, 'errors': errors, 'notify': notify_out,
        'skipped_rules': skipped_rules, 'run_id': run_id, 'date': day,
    }
    if record_run and (rules or trigger == 'manual'):
        _module_run(run_id, {'trigger': trigger, 'dry_run': bool(dry_run),
                             'rule_codes': [str((x.get('def') or {}).get('code') or '')
                                            for x in rules]},
                    output, int((time.perf_counter() - started) * 1000))
    return output


def _collect_hit(item, def_row, version, res, owner, object_val, day, dry_run,
                 hits, errors, new_tasks, code):
    """处理单次求值：错误进 errors，命中进 hits，非 dry-run 落任务/依据事件。"""
    if res.get('error'):
        errors.append({'rule_code': code, 'rule_version': version.get('version_no'),
                       'owner_login': owner, 'object': object_val, 'error': res['error']})
        return
    if not res.get('hit'):
        return
    dedupe_key = 'alert:%s:%s:%s' % (code, object_val, day)
    basis = res.get('basis') or {'doc_id': None, 'clause': '', 'doc_name': None}
    out = {
        'rule_code': code, 'rule_id': def_row.get('id'),
        'rule_name': def_row.get('name') or '', 'rule_version': version.get('version_no'),
        'version_id': version.get('id'), 'severity': version.get('severity') or 'warn',
        'owner_login': owner, 'object': object_val, 'date': day, 'dedupe_key': dedupe_key,
        'actual': res.get('actual'), 'threshold': res.get('threshold'),
        'message': res.get('message') or '', 'suggestion': res.get('suggestion') or '',
        'basis': basis, 'hit': True, 'created': False, 'duplicate': False, 'task_id': None,
    }
    if dry_run:
        hits.append(out)
        return
    existing = _existing_task_id(dedupe_key)
    if existing is not None:
        out['duplicate'] = True
        out['task_id'] = existing
        hits.append(out)
        return
    task = _create_task(def_row, version, res, owner, object_val, dedupe_key)
    if not task:
        errors.append({'rule_code': code, 'rule_version': version.get('version_no'),
                       'owner_login': owner, 'object': object_val,
                       'error': {'status': 500, 'code': 'TASK_CREATE_FAILED',
                                 'message': '预警待办落库失败'}})
        return
    task_id = int(task.get('id'))
    out['created'] = True
    out['task_id'] = task_id
    hits.append(out)
    _write_explain_event(task_id, _task_event_meta(
        task_id, def_row, version, res, owner, object_val, day, dedupe_key))
    new_tasks.append(task)


def _explain_map(task_ids: list[int]) -> dict[int, dict]:
    ids = [int(x) for x in task_ids or [] if x is not None]
    if not ids:
        return {}
    with chat_engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT task_id, payload FROM ad_chat.chat_task_event "
            "WHERE task_id = ANY(CAST(:ids AS bigint[])) AND action = 'note' "
            "AND payload->>'kind' = 'office_alert_explain' ORDER BY id DESC"),
            {'ids': ids}).mappings().all()
    out: dict[int, dict] = {}
    for r in rows:
        out.setdefault(int(r['task_id']), r.get('payload') or {})
    return out


def list_alerts(actor, status: str | None = None, limit: int = 20, offset: int = 0) -> dict:
    login = str(getattr(actor, 'username', '') or '')
    limit = max(1, min(int(limit or 20), 100))
    offset = max(0, int(offset or 0))
    where = ["owner_login = :l", 'deleted_flag = 0', "dedupe_key LIKE 'alert:%'"]
    params: dict = {'l': login}
    s = str(status or '').strip().lower()
    if s in ('', 'open'):
        where.append("status IN ('pending','doing')")
    elif s == 'all':
        pass
    elif s in _ALERT_STATUS:
        where.append('status = :st')
        params['st'] = s
    else:
        raise office_rules.RuleEvalError(400, 'BAD_STATUS',
                                         'status 只能是 open/all/pending/doing/closed/cancelled')
    wsql = ' WHERE ' + ' AND '.join(where)
    with chat_engine.connect() as conn:
        total = int(conn.execute(text('SELECT count(*) FROM ad_chat.chat_task' + wsql),
                                 params).scalar() or 0)
        rows = conn.execute(text(
            'SELECT id, task_no, title, status, priority, owner_login, owner_name, '
            'source_text, dedupe_key, created_at, due_at, closed_at FROM ad_chat.chat_task'
            + wsql + ' ORDER BY created_at DESC, id DESC LIMIT :lim OFFSET :off'),
            {**params, 'lim': limit, 'off': offset}).mappings().all()
    ids = [int(r['id']) for r in rows]
    expl_map = _explain_map(ids)
    items = []
    for r in rows:
        key = str(r.get('dedupe_key') or '')
        rule_code, object_val, date_s = _parse_dedupe(key)
        expl = expl_map.get(int(r['id'])) or {}
        items.append({
            'id': int(r['id']), 'type': 'alert', 'kind': 'alert',
            'task_no': r.get('task_no') or '', 'title': r.get('title') or '',
            'status': r.get('status') or '', 'priority': r.get('priority') or 'mid',
            'level': r.get('priority') or 'mid',
            'severity': expl.get('severity') or r.get('priority') or 'mid',
            'owner_login': r.get('owner_login') or '', 'message': expl.get('message')
            or r.get('source_text') or '', 'count': 1,
            'rule_code': expl.get('rule_code') or rule_code, 'rule_version': expl.get('rule_version'),
            'object': expl.get('object') if expl.get('object') is not None else object_val,
            'date': expl.get('date') or date_s, 'dedupe_key': key,
            'created_at': _iso(r.get('created_at')), 'sent_at': _iso(r.get('created_at')),
            'due_at': _iso(r.get('due_at')) or None, 'closed_at': _iso(r.get('closed_at')) or None,
            'actual': expl.get('actual'), 'threshold': expl.get('threshold'),
            'suggestion': expl.get('suggestion') or '',
            'basis': expl.get('basis') or {'doc_id': None, 'clause': '', 'doc_name': None},
            'explanation': expl or None,
        })
    return {'items': items, 'alerts': items, 'total': total, 'limit': limit, 'offset': offset}


def explain_alert(actor, alert_id: int) -> dict:
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            'SELECT id, task_no, title, status, priority, owner_login, owner_name, '
            'source_text, dedupe_key, created_at, due_at, closed_at FROM ad_chat.chat_task '
            "WHERE id = :i AND deleted_flag = 0 AND dedupe_key LIKE 'alert:%'"),
            {'i': int(alert_id)}).mappings().first()
    if not row:
        raise office_rules.RuleEvalError(404, 'ALERT_NOT_FOUND', '预警不存在')
    owner = str(row.get('owner_login') or '')
    login = str(getattr(actor, 'username', '') or '')
    if owner != login and not office_semantic._is_admin_actor(actor):
        raise office_rules.RuleEvalError(403, 'NOT_ALERT_OWNER', '只能查看自己的预警解释')
    expl = _explain_map([int(row['id'])]).get(int(row['id'])) or {}
    key = str(row.get('dedupe_key') or '')
    rule_code, object_val, date_s = _parse_dedupe(key)
    return {
        'id': int(row['id']), 'task_no': row.get('task_no') or '',
        'title': row.get('title') or '', 'status': row.get('status') or '',
        'priority': row.get('priority') or 'mid', 'owner_login': owner,
        'rule_code': expl.get('rule_code') or rule_code,
        'rule_version': expl.get('rule_version'),
        'version_id': expl.get('version_id'),
        'severity': expl.get('severity') or row.get('priority') or 'mid',
        'actual': expl.get('actual'), 'threshold': expl.get('threshold'),
        'message': expl.get('message') or row.get('source_text') or '',
        'suggestion': expl.get('suggestion') or '',
        'basis': expl.get('basis') or {'doc_id': None, 'clause': '', 'doc_name': None},
        'object': expl.get('object') if expl.get('object') is not None else object_val,
        'date': expl.get('date') or date_s, 'dedupe_key': key,
        'missing_explanation': not bool(expl),
        'task': {
            'id': int(row['id']), 'task_no': row.get('task_no') or '',
            'title': row.get('title') or '', 'status': row.get('status') or '',
            'priority': row.get('priority') or 'mid', 'owner_login': owner,
            'created_at': _iso(row.get('created_at')),
            'due_at': _iso(row.get('due_at')) or None,
        },
    }
