# -*- coding: utf-8 -*-
"""智能问数模块适配（B08）：包 DATA-01 受控查询 → 数据卡 + 指标口径引用。"""
from __future__ import annotations

from app.office import semantic as office_semantic
from app.office.modules.base import ModuleResult, metric_citation, new_result

_PARAM_KEYS = ('metric_code', 'period', 'time_from', 'time_to', 'dims', 'filters',
               'limit', 'include_sql', 'question', 'version_id')


def run(actor, params: dict, run_id: str | None = None, *, route: dict | None = None,
        question: str = '') -> ModuleResult:
    """params 同 `POST /api/office/data/query`（metric_code/period/dims/filters...）。"""
    ev = new_result(route)
    ev['module'] = 'data'
    if not ev.get('intent_code'):
        ev['intent_code'] = 'data.query'
    raw = dict(params or {})
    code = str(raw.get('metric_code') or '').strip()
    if not code:
        ev.update({'status': 'ask', 'missing': ['metric'], 'unsure': True, 'skip_llm': True,
                   'summary': '请补充要查的指标（目前没有匹配到已发布的指标口径）；'
                              '没有指标时我不会编数字。'})
        return ev
    q = {k: raw[k] for k in _PARAM_KEYS if k in raw and raw[k] is not None}
    if question and not q.get('question'):
        q['question'] = question
    tool = {'call_id': 'tc-data', 'name': 'query_metric', 'args': dict(q), 'result': None,
            'is_error': False}
    ev['tools'].append(tool)
    try:
        res = office_semantic.query(actor, q)
    except Exception as exc:                            # noqa: BLE001
        code_ = getattr(exc, 'code', 'QUERY_FAILED')
        msg = getattr(exc, 'message', None) or str(exc)[:300]
        tool.update({'is_error': True, 'result': {'code': code_, 'message': msg}})
        ev.update({'status': 'error', 'unsure': True, 'skip_llm': True,
                   'summary': '查询失败（%s）：%s' % (code_, msg)})
        return ev
    tool['result'] = {'status': res.get('status'), 'row_count': res.get('row_count'),
                      'columns': res.get('columns')}
    if res.get('status') == 'not_configured':
        ev.update({'status': 'not_configured', 'unsure': True, 'skip_llm': True,
                   'summary': '未配置口径：%s。请先在管理后台登记并发布这个指标口径，'
                              '再来问我。' % code})
        return ev
    metric = res.get('metric') or {}
    columns = res.get('columns') or []
    rows = res.get('rows') or []
    source = res.get('source') or {}
    data_time = source.get('data_time')
    system = metric.get('system') or res.get('system') or source.get('system') or None
    system_code = metric.get('system_code') or res.get('system_code') or ''
    system_name = metric.get('system_name') or res.get('system_name') or ''
    if not system and (system_code or system_name):
        system = {'code': system_code, 'name': system_name}
    tool['result'] = {'status': res.get('status'), 'row_count': res.get('row_count'),
                      'columns': res.get('columns'), 'metric': metric.get('code'),
                      'system': system}
    ev['source_system'] = system
    ev['citations'].append(metric_citation(metric))
    ev['facts'] = {'metric': metric, 'columns': columns, 'rows': rows[:50],
                   'row_count': res.get('row_count'), 'source': source,
                   'scope': res.get('scope'), 'system': system,
                   'system_code': system_code, 'system_name': system_name,
                   'system_legacy': not bool(system)}
    lines = ['按口径《%s》（版本 v%s，单位：%s）查询，共 %s 行。' % (
        metric.get('name') or metric.get('code') or code,
        metric.get('version_no') or '', metric.get('unit') or '—',
        res.get('row_count', len(rows)))]
    if not rows:
        lines.append('没有查到符合条件的数据。')
    else:
        shown = []
        for row in rows[:5]:
            if isinstance(row, dict):
                shown.append('，'.join('%s=%s' % (k, v) for k, v in row.items()))
            else:
                shown.append(str(row))
        lines.append('结果：' + '；'.join(shown))
    if system_name:
        lines.append('来源系统：%s%s' % (
            system_name, ('（%s）' % system_code) if system_code else ''))
    ds = [d.get('code') or d.get('name') or '' for d in (source.get('datasets') or [])]
    if ds:
        lines.append('来源数据集：' + '、'.join([x for x in ds if x]) +
                     ('；数据时间：%s' % data_time if data_time else ''))
    card = {'type': 'data_table', 'columns': columns, 'rows': rows,
            'metric_codes': [metric.get('code') or code], 'metric': metric,
            'source_system': system, 'system_code': system_code,
            'system_name': system_name, 'system_legacy': not bool(system),
            'time_range': {'period': q.get('period') or '',
                           'time_from': q.get('time_from') or '',
                           'time_to': q.get('time_to') or ''},
            'data_time': data_time, 'source': source, 'scope': res.get('scope'),
            'summary': '\n'.join(lines)}
    ev['cards'].append(card)
    ev['summary'] = '\n'.join(lines)
    return ev
