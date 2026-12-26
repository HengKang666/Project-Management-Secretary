# -*- coding: utf-8 -*-
"""智能写作模块适配（B08）：模板 + 受控数据/知识注入 → 草稿 docx（不动已有文档）。

- 模板：weekly_report（周报）/ notice（通知）/ report（汇报）/ minutes（会议纪要）/
  approval_opinion（审批意见，不代签）。`template_code`/`doc_type` 二选一或按主题词推断。
- 数据：`data_refs`（指标 code 或 {metric_code, period, dims, filters, limit}）→
  `office.semantic.query`；周报/汇报未给 data_refs 时自动取当前账号可用的已发布指标（最多 3 个）。
  未配置口径/查询失败如实写入草稿说明，不编数字。
- 知识：`sources` 含 kb 时检索（缺省为未指定时自动检索一次）；引用带文档名/版本/段落。
- 模型：`app.agent.llm.chat_text` 生成 `{title,sections}`，结构/引用/数字逐字来源校验；
  不可用或输出非法时按确定性模板生成并明示。草稿落 `doc_files`（docx/md），
  不改写任何已有文档正本；`office.module_run` 记 output（供回看/重渲染）。
"""
from __future__ import annotations

import concurrent.futures as _futures
import json
import os
import re
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import text

from app.core.database import chat_engine
from app.office import guard as office_guard
from app.office import semantic as office_semantic
from app.office.modules.base import (
    ModuleResult,
    metric_citation,
    new_result,
    record_module_run,
)

TEMPLATES = {
    'weekly_report': {
        'name': '周报', 'title': '工作周报', 'outline': ['本周完成', '主要数据', '存在问题', '下周计划'],
        'needs_data': True,
    },
    'notice': {
        'name': '通知', 'title': '通知', 'outline': ['事项', '具体要求', '时间安排'],
    },
    'report': {
        'name': '工作汇报', 'title': '工作汇报', 'outline': ['总体情况', '主要数据', '问题与建议', '下一步'],
        'needs_data': True,
    },
    'minutes': {
        'name': '会议纪要', 'title': '会议纪要', 'outline': ['会议基本情况', '议定事项', '分工与时限'],
    },
    'approval_opinion': {
        'name': '审批意见', 'title': '审批意见', 'outline': ['事由', '依据', '意见'],
        'no_sign': True,
    },
}

_TEMPLATE_WORDS = (
    ('审批意见', 'approval_opinion'), ('审批', 'approval_opinion'), ('意见', 'approval_opinion'),
    ('会议纪要', 'minutes'), ('纪要', 'minutes'), ('周报', 'weekly_report'),
    ('通知', 'notice'), ('汇报', 'report'), ('总结', 'report'), ('报告', 'report'),
)
_ALIASES = {'周报': 'weekly_report', 'weekly_report': 'weekly_report', 'weekly': 'weekly_report',
            '通知': 'notice', 'notice': 'notice',
            '汇报': 'report', '工作总结': 'report', 'report': 'report', 'summary': 'report',
            '会议纪要': 'minutes', '纪要': 'minutes', 'minutes': 'minutes',
            '审批意见': 'approval_opinion', '意见': 'approval_opinion',
            'approval_opinion': 'approval_opinion'}

MODEL_TIMEOUT = float(os.getenv('OFFICE_WRITING_MODEL_TIMEOUT') or 15.0)


def _login(actor) -> str:
    return str(getattr(actor, 'username', '') or '').strip()


def _is_admin(actor) -> bool:
    try:
        return bool(office_semantic._is_admin_actor(actor))
    except Exception:                                   # noqa: BLE001
        return False


def resolve_template(params: dict, topic: str) -> str:
    raw = dict(params or {})
    for key in ('template_code', 'doc_type', 'template'):
        v = str(raw.get(key) or '').strip()
        if not v:
            continue
        if v in TEMPLATES:
            return v
        if v in _ALIASES:
            return _ALIASES[v]
        for word, code in _TEMPLATE_WORDS:
            if word in v:
                return code
    t = str(topic or '')
    for word, code in _TEMPLATE_WORDS:
        if word in t:
            return code
    return 'report'


def _clean_subject(topic: str, words: tuple[str, ...]) -> str:
    s = str(topic or '').strip()
    s = re.sub(r'^(请|帮我|帮忙|给我|麻烦|起草|撰写|写|拟|出一份|来一份|一份|一个|一篇|本周|这周|本月|这个月)+',
               '', s).strip()
    for w in words:
        s = s.replace(w, '')
    return s.strip(' ，。：:、')


def _title_for(code: str, params: dict, topic: str, period: str) -> str:
    given = str((params or {}).get('title') or '').strip()
    if given:
        return given[:80]
    tpl = TEMPLATES[code]
    if code == 'weekly_report':
        return '本周工作周报' if ('本周' in topic or '这周' in topic) else '工作周报'
    if code == 'notice':
        subj = _clean_subject(topic, ('起草', '写', '通知', '一份', '关于'))
        if not subj:
            return '通知'
        return subj if '通知' in subj else subj + '的通知'
    if code == 'approval_opinion':
        return tpl['title']
    return (period + ' ' if period else '') + tpl['title']


def _data_refs(raw: dict, code: str) -> list:
    refs = raw.get('data_refs')
    if isinstance(refs, (str, dict)):
        return [refs]
    return list(refs) if isinstance(refs, list) else []


_CST = timezone(timedelta(hours=8))
_GRAN_RANK = {'day': 0, 'week': 0, 'month': 1, 'quarter': 2, 'year': 3}
_GRAN_LABEL = {'day': '日', 'week': '周', 'month': '月度', 'quarter': '季度', 'year': '年度'}


def _granularity_of(period: str) -> str:
    s = str(period or '').strip()
    if re.match(r'^\d{4}$', s):
        return 'year'
    if re.match(r'^\d{4}[-_/]?\d{2}$', s):
        return 'month'
    if re.match(r'^\d{4}[-_ ]?[Qq][1-4]$', s):
        return 'quarter'
    if re.match(r'^\d{4}-\d{2}-\d{2}$', s):
        return 'day'
    return ''


def _metric_frequency(actor, code: str) -> str:
    """指标可用时间粒度（year/month/quarter/day/week）；取不到返回空（按年兜底）。"""
    try:
        m = office_semantic.get_metric(actor, code) or {}
    except Exception:                                   # noqa: BLE001 - 取不到粒度时按年兜底
        return ''
    v = m.get('version') or {}
    f = str(v.get('frequency') or '').strip().lower()
    tf = str(v.get('time_field') or '').strip().lower()
    if f in ('year', '年', '年度'):
        return 'year'
    if f in ('month', '月', '月度'):
        return 'month'
    if f in ('quarter', '季', '季度'):
        return 'quarter'
    if f in ('week', '周', 'weekly'):
        return 'week'
    if f in ('day', '日', 'daily'):
        return 'day'
    if tf in ('year', '年'):
        return 'year'
    return ''


def _writing_time_plan(code: str, topic: str, period: str) -> dict | None:
    """周报默认按「本周」取数；显式 period 优先。返回时间计划。"""
    explicit = str(period or '').strip()
    if explicit:
        return {'explicit': True, 'requested': explicit,
                'kind': _granularity_of(explicit) or 'period', 'label': explicit}
    if code != 'weekly_report':
        return None
    d = datetime.now(_CST).date()
    t = str(topic or '')
    if '上周' in t:
        d = d - timedelta(days=7)
    elif '下周' in t:
        d = d + timedelta(days=7)
    ws = d - timedelta(days=d.weekday())
    we = ws + timedelta(days=6)
    return {
        'explicit': False, 'requested': '本周', 'kind': 'week',
        'week_start': ws.isoformat(), 'week_end': we.isoformat(),
        'year': str(d.year), 'month': '%04d-%02d' % (d.year, d.month),
        'quarter': '%04d-Q%d' % (d.year, (d.month - 1) // 3 + 1),
        'date': d.isoformat(), 'label': '%s~%s' % (ws.isoformat(), we.isoformat()),
    }


def _effective_time(plan: dict | None, freq: str) -> dict:
    """按指标粒度决定实际查询周期；取不到周粒度时退到可用粒度并写说明。"""
    if not plan:
        return {}
    gran = (freq or '').strip().lower()
    if plan.get('explicit'):
        req = str(plan.get('requested') or '')
        kind = str(plan.get('kind') or '')
        if not gran or not kind or kind not in _GRAN_RANK:
            return {'period': req, 'data_period': req, 'data_granularity': kind,
                    'period_note': ''}
        if _GRAN_RANK.get(gran, 3) > _GRAN_RANK.get(kind, 0):
            y = int(req[:4]) if req[:4].isdigit() else datetime.now(_CST).year
            mo = None
            m = re.match(r'^\d{4}[-_/]?(\d{2})', req)
            if m:
                mo = int(m.group(1))
            fb, label = str(y), '%d 年' % y
            if gran == 'quarter':
                mm = mo or datetime.now(_CST).month
                fb = '%04d-Q%d' % (y, (mm - 1) // 3 + 1)
                label = fb
            elif gran == 'month':
                mm = mo or datetime.now(_CST).month
                fb = '%04d-%02d' % (y, mm)
                label = fb
            note = ('该指标仅有%s粒度，数据期间按 %s 取数（非 %s）'
                    % (_GRAN_LABEL.get(gran, gran), label, req))
            return {'period': fb, 'data_period': label, 'data_granularity': gran,
                    'period_note': note}
        return {'period': req, 'data_period': req, 'data_granularity': kind,
                'period_note': ''}
    # 周报默认本周；指标粒度不是周/日时，退到可用粒度并明确写出
    y, mo, q = plan.get('year'), plan.get('month'), plan.get('quarter')
    ws, we = plan.get('week_start'), plan.get('week_end')
    if gran in ('week', 'day'):
        return {'time_from': ws, 'time_to': we, 'period': '',
                'data_period': '%s~%s（本周）' % (ws, we), 'data_granularity': 'week',
                'period_note': ''}
    if gran == 'month':
        return {'period': mo, 'data_period': '%s（月度粒度，非本周）' % mo,
                'data_granularity': 'month',
                'period_note': '该指标仅有月度粒度，数据期间为 %s（非本周 %s~%s）。'
                               % (mo, ws, we)}
    if gran == 'quarter':
        return {'period': q, 'data_period': '%s（季度粒度，非本周）' % q,
                'data_granularity': 'quarter',
                'period_note': '该指标仅有季度粒度，数据期间为 %s（非本周 %s~%s）。'
                               % (q, ws, we)}
    return {'period': y, 'data_period': '%s 年（年度粒度，非本周）' % y,
            'data_granularity': 'year',
            'period_note': '该指标仅有年度粒度，数据期间为 %s 年（非本周 %s~%s）。'
                           % (y, ws, we)}


def _collect_data(actor, refs: list, period: str,
                  time_plan: dict | None = None) -> tuple[list[dict], list[dict]]:
    data: list[dict] = []
    cites: list[dict] = []
    for ref in refs or []:
        item: dict = {}
        if isinstance(ref, str):
            code = ref.strip()
            item = {'metric_code': code}
        elif isinstance(ref, dict):
            code = str(ref.get('metric_code') or ref.get('code') or '').strip()
            item = {k: ref[k] for k in ('period', 'time_from', 'time_to', 'dims', 'filters',
                                        'limit') if ref.get(k) is not None}
            item['metric_code'] = code
        else:
            continue
        if not code:
            continue
        freq = _metric_frequency(actor, code)
        eff: dict = {}
        if item.get('period'):
            eff = _effective_time({'explicit': True, 'requested': item['period'],
                                   'kind': _granularity_of(item['period']) or 'period'}, freq)
        elif item.get('time_from') or item.get('time_to'):
            eff = {'data_period': '%s~%s' % (item.get('time_from') or '',
                                             item.get('time_to') or ''),
                   'data_granularity': '', 'period_note': ''}
        elif time_plan:
            eff = _effective_time(time_plan, freq)
        elif period:
            eff = {'period': period, 'data_period': period, 'data_granularity': '',
                   'period_note': ''}
        for k in ('period', 'time_from', 'time_to'):
            if eff.get(k):
                item[k] = eff[k]
        try:
            res = office_semantic.query(actor, dict(item))
        except Exception as exc:                        # noqa: BLE001
            data.append({'metric_code': code, 'status': 'error',
                         'code': getattr(exc, 'code', 'QUERY_FAILED'),
                         'message': getattr(exc, 'message', None) or str(exc)[:200],
                         'period': item.get('period') or '',
                         'data_period': eff.get('data_period') or '',
                         'data_granularity': eff.get('data_granularity') or '',
                         'period_note': eff.get('period_note') or ''})
            continue
        if res.get('status') == 'not_configured':
            data.append({'metric_code': code, 'status': 'not_configured',
                         'period': item.get('period') or '',
                         'data_period': eff.get('data_period') or '',
                         'data_granularity': eff.get('data_granularity') or '',
                         'period_note': eff.get('period_note') or ''})
            continue
        metric = res.get('metric') or {}
        data.append({
            'metric_code': code, 'status': 'ok', 'metric': metric,
            'columns': res.get('columns') or [], 'rows': (res.get('rows') or [])[:20],
            'row_count': res.get('row_count'), 'source': res.get('source') or {},
            'scope': res.get('scope') or {}, 'period': item.get('period') or '',
            'time_from': item.get('time_from') or '', 'time_to': item.get('time_to') or '',
            'data_period': eff.get('data_period') or '',
            'data_granularity': eff.get('data_granularity') or '',
            'period_note': eff.get('period_note') or '',
        })
        cites.append(metric_citation(metric))
    return data, cites


def _auto_metric_refs(actor) -> list[str]:
    try:
        items = office_semantic.list_metrics(actor) or []
    except Exception:                                   # noqa: BLE001
        return []
    return [str(m.get('code')) for m in items[:3] if m.get('code')]


def _collect_kb(actor, raw: dict, topic: str, query: str = '') -> tuple[list[dict], dict]:
    sources = raw.get('sources')
    auto = sources is None
    use = auto
    if isinstance(sources, (str, dict)):
        sources = [sources]
    if isinstance(sources, list):
        for s in sources:
            if isinstance(s, str) and s.lower() in ('kb', 'knowledge', 'doc', 'docs'):
                use = True
            elif isinstance(s, dict) and str(s.get('type') or '').lower() in (
                    'kb', 'knowledge', 'doc', 'docs'):
                use = True
    if not use:
        return [], {'searched': False, 'hit': False, 'total': 0}
    q = str(query or raw.get('kb_query') or topic or '').strip()
    if not q:
        return [], {'searched': False, 'hit': False, 'total': 0}
    try:
        from app.services import kb_citations

        res = kb_citations.search_citations(actor, q, top_k=3)
    except Exception as exc:                            # noqa: BLE001
        return [], {'searched': True, 'hit': False, 'total': 0,
                    'error': str(exc)[:200]}
    cites: list[dict] = []
    for c in res.get('citations') or []:
        cites.append({
            'citation_type': 'chunk', 'ref_id': c.get('chunk_id'),
            'doc_id': c.get('doc_id'), 'chunk_id': c.get('chunk_id'),
            'title': c.get('doc_name') or '', 'version_no': str(c.get('version_no') or ''),
            'snippet': c.get('snippet') or '',
            'locator': {'heading_path': c.get('heading_path') or '',
                        'effective_date': c.get('effective_date')},
        })
    return cites, {'searched': True, 'hit': bool(res.get('hit')),
                   'total': res.get('total') or 0}


def _assign_seqs(cites: list[dict]) -> None:
    for i, c in enumerate(cites, 1):
        c['seq'] = i


def _data_lines(data: list[dict], cites: list[dict]) -> list[str]:
    lines: list[str] = []
    if not data:
        lines.append('暂无已配置的指标口径数据，本稿未写入任何数字。')
        return lines
    for d in data:
        code = d.get('metric_code') or ''
        st = d.get('status')
        if st == 'not_configured':
            lines.append('指标 %s 未配置口径，未写入数字。' % code)
            continue
        if st != 'ok':
            lines.append('指标 %s 查询失败（%s），未写入数字。' % (
                code, d.get('code') or d.get('message') or 'error'))
            continue
        metric = d.get('metric') or {}
        seq = next((c.get('seq') for c in cites
                    if c.get('citation_type') == 'metric'
                    and (c.get('locator') or {}).get('metric_code') == code), '')
        dp = str(d.get('data_period') or d.get('period') or '').strip()
        head = '《%s》（口径 v%s，单位：%s%s）%s' % (
            metric.get('name') or code, metric.get('version_no') or '',
            metric.get('unit') or '—', ('；数据期间：%s' % dp) if dp else '',
            (' [%s]' % seq) if seq else '')
        rows = d.get('rows') or []
        cols = d.get('columns') or []
        body = ''
        if rows and isinstance(rows[0], dict):
            keys = cols or list(rows[0].keys())
            body = '；'.join('，'.join('%s=%s' % (k, r.get(k)) for k in keys) for r in rows[:5])
        src = d.get('source') or {}
        ds = '、'.join(str(x.get('code') or x.get('name') or '')
                       for x in (src.get('datasets') or []) if x)
        tail = '（来源：%s%s）' % (ds or '受控查询',
                                 ('；数据时间：%s' % src.get('data_time'))
                                 if src.get('data_time') else '')
        lines.append(head + ('：' + body if body else '') + tail)
    return lines


def _kb_lines(cites: list[dict], kb: dict) -> list[str]:
    chunks = [c for c in cites if c.get('citation_type') == 'chunk']
    if not chunks:
        return ['未检索到公司制度依据（通用做法，无公司依据）。']
    out = []
    for c in chunks[:3]:
        snip = str(c.get('snippet') or '').strip().replace('\n', ' ')
        if len(snip) > 150:
            snip = snip[:150] + '…'
        out.append('[%s]《%s》%s（v%s）：%s' % (
            c.get('seq'), c.get('title') or '文档',
            ((c.get('locator') or {}).get('heading_path') or ''),
            c.get('version_no') or '', snip))
    return out


def _task_lines(tasks: list[dict]) -> list[str]:
    return ['我的未完成待办：' + '；'.join(
        '%s%s' % (t.get('title') or '', ('（截止 %s）' % t['due_at']) if t.get('due_at') else '')
        for t in tasks[:5])] if tasks else []


def _template_sections(code: str, topic: str, title: str, period: str, data: list[dict],
                       cites: list[dict], kb: dict, tasks: list[dict]) -> list[dict]:
    dl = _data_lines(data, cites)
    kl = _kb_lines(cites, kb)
    body_topic = topic or title
    if code == 'weekly_report':
        secs = [
            {'heading': '本周完成',
             'body': '本周工作按计划推进；以下为系统按模板生成的草稿，具体事项请结合实际情况补充。'},
            {'heading': '主要数据', 'body': '\n'.join(dl)},
            {'heading': '存在问题', 'body': '暂未发现需专项说明的问题；以已获取数据与制度依据为准。'},
            {'heading': '下周计划', 'body': '继续推进未完成事项，按计划落实。'},
        ]
        tl = _task_lines(tasks)
        if tl:
            secs.append({'heading': '本周待办', 'body': '\n'.join(tl)})
        return secs
    if code == 'notice':
        return [
            {'heading': '事项', 'body': body_topic},
            {'heading': '具体要求', 'body': '\n'.join(kl)},
            {'heading': '时间安排',
             'body': (period if period else '按通知要求执行。')},
        ]
    if code == 'minutes':
        return [
            {'heading': '会议基本情况', 'body': '会议主题：' + body_topic},
            {'heading': '议定事项', 'body': '\n'.join(kl)},
            {'heading': '分工与时限', 'body': '按会议确定的时限落实，待明确。'},
        ]
    if code == 'approval_opinion':
        return [
            {'heading': '事由', 'body': body_topic},
            {'heading': '依据', 'body': '\n'.join(kl)},
            {'heading': '意见', 'body': '建议按事由与依据办理（本意见为草稿，请审批人核对后确认）。'},
            {'heading': '说明', 'body': '本意见为草稿，不代签；提交仍回原业务系统。'},
        ]
    return [
        {'heading': '总体情况', 'body': body_topic},
        {'heading': '主要数据', 'body': '\n'.join(dl)},
        {'heading': '问题与建议', 'body': '\n'.join(kl)},
        {'heading': '下一步', 'body': '按计划推进，具体安排另行明确。'},
    ]


def _data_tables(data: list[dict]) -> list[dict]:
    tables: list[dict] = []
    for d in data:
        if d.get('status') != 'ok':
            continue
        cols = [str(c) for c in (d.get('columns') or [])]
        rows = d.get('rows') or []
        if not cols or not rows:
            continue
        metric = d.get('metric') or {}
        src = d.get('source') or {}
        ds = '、'.join(str(x.get('code') or x.get('name') or '')
                       for x in (src.get('datasets') or []) if x)
        dp = str(d.get('data_period') or d.get('period') or '').strip()
        cap = '数据附表：%s（口径 v%s；来源 %s%s%s）' % (
            metric.get('name') or d.get('metric_code') or '', metric.get('version_no') or '',
            ds or '受控查询',
            ('；数据期间 %s' % dp) if dp else '',
            ('；数据时间 %s' % src.get('data_time')) if src.get('data_time') else '')
        body = []
        for r in rows[:10]:
            if isinstance(r, dict):
                body.append(['' if r.get(c) is None else str(r.get(c)) for c in cols])
            elif isinstance(r, (list, tuple)):
                body.append([str(x) for x in r][:len(cols)])
        if body:
            tables.append({'caption': cap, 'header': cols, 'rows': body})
    return tables


def _call_model(messages: list[dict]) -> str:
    from app.agent import llm

    def _run():
        return llm.chat_text(messages, max_tokens=1500)

    with _futures.ThreadPoolExecutor(max_workers=1) as ex:
        fut = ex.submit(_run)
        raw = fut.result(timeout=MODEL_TIMEOUT)
    if not str(raw or '').strip():
        raise RuntimeError('empty')
    return str(raw)


def _model_sections(topic: str, title: str, code: str, period: str, outline: list[str],
                    data: list[dict], cites: list[dict], kb: dict,
                    tasks: list[dict]) -> dict:
    """模型生成 `{title,sections}`；结构/引用/数字校验不过或不可用返回 status。"""
    tpl = TEMPLATES[code]
    ev_text = '\n'.join([
        '用户主题：' + (topic or ''),
        '时间范围：' + (period or ''),
        '模板：' + tpl['name'] + '；章节：' + '、'.join(outline),
        '数据：' + json.dumps(data, ensure_ascii=False, default=str),
        '引用：' + json.dumps([{'n': c.get('seq'), 'title': c.get('title') or '',
                               'version_no': c.get('version_no') or '',
                               'snippet': c.get('snippet') or ''} for c in cites],
                             ensure_ascii=False, default=str),
        '待办：' + json.dumps([{'title': t.get('title') or '', 'due_at': t.get('due_at')}
                              for t in tasks[:10]], ensure_ascii=False, default=str),
    ])
    system = ('你是办公写作助手。只返回严格 JSON：'
              '{"title":"文档标题","sections":[{"heading":"小节标题","body":"正文"}]}。'
              '严格按给定章节顺序和标题写，每节正文非空、中文正式文风；'
              '只能使用本轮数据和引用；正文引用写成 [n]，引用编号只能用 '
              + str([c.get('seq') for c in cites]) + '；'
              '每个数字必须在本轮证据里逐字找到，禁止换算、四舍五入或编造；'
              '数据期间/粒度必须照证据写（如年度粒度不得写成“本周数”）；'
              '未提供的数据不要补数字，改为文字说明。')
    messages = [{'role': 'system', 'content': system},
                {'role': 'user', 'content': ('用户主题：%s\n\n本轮证据：\n%s' % (
                    (topic or '')[:500], ev_text))[:18000]}]
    try:
        raw = _call_model(messages)
    except Exception as exc:                            # noqa: BLE001
        return {'status': 'model_unavailable', 'issues': [type(exc).__name__],
                'title': title, 'sections': []}
    payload = office_guard.parse_model_json(raw)
    if not isinstance(payload, dict) or not isinstance(payload.get('sections'), list):
        return {'status': 'model_output_invalid', 'issues': [office_guard.MODEL_OUTPUT_INVALID],
                'title': title, 'sections': []}
    sections: list[dict] = []
    for s in payload.get('sections') or []:
        if not isinstance(s, dict):
            return {'status': 'model_output_invalid',
                    'issues': [office_guard.MODEL_OUTPUT_INVALID], 'title': title,
                    'sections': []}
        heading = str(s.get('heading') or '').strip()[:80]
        body = str(s.get('body') or '').strip()[:6000]
        if not body:
            return {'status': 'model_output_invalid',
                    'issues': [office_guard.MODEL_OUTPUT_INVALID], 'title': title,
                    'sections': []}
        sections.append({'heading': heading, 'body': body})
    if not sections or len(sections) > 15:
        return {'status': 'model_output_invalid', 'issues': [office_guard.MODEL_OUTPUT_INVALID],
                'title': title, 'sections': []}
    model_title = str(payload.get('title') or '').strip()[:80] or title
    check_text = '\n'.join([model_title] + [x['heading'] for x in sections]
                           + [x['body'] for x in sections])
    ok, _data, issues = office_guard.validate_model_payload(
        {'answer': check_text}, citations=cites, evidence_text=ev_text)
    if not ok:
        return {'status': 'model_output_invalid', 'issues': issues, 'title': title,
                'sections': []}
    return {'status': 'ok', 'issues': [], 'title': model_title, 'sections': sections}


def _docx_bytes(title: str, sections: list[dict], tables: list[dict]) -> bytes:
    from app.secretary import docgen

    with tempfile.TemporaryDirectory(prefix='office_writing_') as td:
        out = Path(td) / 'draft.docx'
        docgen.write_docx(
            out, title,
            [(s.get('heading') or '', s.get('body') or '') for s in sections],
            [(t.get('caption') or '', list(t.get('header') or []),
              [list(r) for r in (t.get('rows') or [])]) for t in tables])
        return out.read_bytes()


def _md_bytes(title: str, sections: list[dict], tables: list[dict]) -> bytes:
    lines = ['# ' + (title or '草稿'), '']
    for s in sections:
        lines.append('## ' + (s.get('heading') or ''))
        lines.append('')
        lines.append(s.get('body') or '')
        lines.append('')
    for t in tables:
        if t.get('caption'):
            lines.append('### ' + str(t['caption']))
            lines.append('')
        header = [str(x) for x in (t.get('header') or [])]
        if header:
            lines.append('| ' + ' | '.join(header) + ' |')
            lines.append('| ' + ' | '.join(['---'] * len(header)) + ' |')
            for r in t.get('rows') or []:
                lines.append('| ' + ' | '.join(str(x) for x in r) + ' |')
            lines.append('')
    lines.append('> 本文件由系统辅助生成，数据与结论请人工复核后使用。')
    return '\n'.join(lines).encode('utf-8')


def _save_draft(actor, title: str, sections: list[dict], tables: list[dict],
                fmt: str = 'docx') -> dict:
    from app.secretary import doc_files

    uid = int(getattr(actor, 'user_id', 0) or 0)
    if not uid:
        raise ValueError('缺少用户身份，无法生成文件')
    fmt = 'md' if str(fmt or '').lower() in ('md', 'markdown') else 'docx'
    safe_title = re.sub(r'[\\/:*?"<>|\r\n\t]', ' ', title or '草稿').strip()[:60] or '草稿'
    if fmt == 'md':
        content = _md_bytes(title, sections, tables)
        filename = safe_title + '.md'
    else:
        content = _docx_bytes(title, sections, tables)
        filename = safe_title + '.docx'
    meta = doc_files.save(uid, filename, content, user_code=_login(actor), purpose='chat')
    return {'file_id': meta['file_id'], 'name': meta['name'], 'kind': fmt,
            'url': '/api/files/%s/download' % meta['file_id'], 'size': meta.get('size')}


def run(actor, params: dict, run_id: str | None = None, *, route: dict | None = None) -> ModuleResult:
    """params：{template_code?|doc_type?, topic, period?, title?, data_refs?, sources?,
    format?（docx|md）}。返回含 `draft{file_id,name,url,kind}` 的 ModuleResult。"""
    started = time.perf_counter()
    run_id = str(run_id or uuid.uuid4())
    raw = dict(params or {})
    ev = new_result(route)
    ev['module'] = 'writing'
    if not ev.get('intent_code'):
        ev['intent_code'] = 'writing'
    topic = str(raw.get('topic') or raw.get('question') or raw.get('text') or '').strip()
    period = str(raw.get('period') or '').strip()
    code = resolve_template(raw, topic)
    tpl = TEMPLATES[code]
    input_obj = {'actor_login': _login(actor), 'template_code': code, 'topic': topic[:500],
                 'period': period, 'data_refs': raw.get('data_refs') or [],
                 'sources': raw.get('sources'), 'format': raw.get('format') or 'docx'}

    def _done():
        status_col = ('done' if ev.get('status') == 'done' else
                      'ask' if ev.get('status') in ('ask', 'not_configured', 'no_data',
                                                    'not_found') else 'failed')
        record_module_run(run_id, 'writing', input_obj,
                          {'status': ev.get('status'), 'summary': ev.get('summary'),
                           'facts': ev.get('facts'), 'cards': ev.get('cards'),
                           'citations': len(ev.get('citations') or [])},
                          status_col,
                          error='' if status_col != 'failed' else (ev.get('summary') or ''),
                          elapsed_ms=int((time.perf_counter() - started) * 1000))
        ev.mark_recorded()
        ev['run_id'] = run_id
        return ev

    if not topic:
        ev.update({'status': 'ask', 'unsure': True, 'skip_llm': True,
                   'summary': '请说明要写什么、给谁看（例如：写本周周报 / 起草设备验收通知）。'})
        return _done()

    refs = _data_refs(raw, code)
    if not refs and tpl.get('needs_data') and raw.get('auto_data', True) is not False:
        refs = _auto_metric_refs(actor)
    time_plan = _writing_time_plan(code, topic, period)
    data, cites = _collect_data(actor, refs, period, time_plan=time_plan)
    period_notes: list[str] = []
    for _d in data:
        _n = str(_d.get('period_note') or '').strip()
        if _n and _n not in period_notes:
            period_notes.append(_n)
    kb_cites, kb = _collect_kb(actor, raw, topic)
    cites.extend(kb_cites)
    _assign_seqs(cites)
    tasks: list[dict] = []
    if code in ('weekly_report', 'report', 'minutes'):
        try:
            from app.chat import task_store

            tasks = task_store.my_open(_login(actor), 20) or []
        except Exception:                               # noqa: BLE001
            tasks = []

    title = _title_for(code, raw, topic, period)
    outline = list(tpl.get('outline') or [])
    sections = _template_sections(code, topic, title, period, data, cites, kb, tasks)
    model_status = 'template'
    issues: list[str] = []
    if raw.get('use_model', True) is not False:
        gen = _model_sections(topic, title, code, period, outline, data, cites, kb, tasks)
        model_status = gen.get('status') or 'template'
        issues = list(gen.get('issues') or [])
        if model_status == 'ok':
            title = gen.get('title') or title
            sections = gen.get('sections') or sections
    if period_notes:
        sections = list(sections) + [{'heading': '数据说明', 'body': '\n'.join(period_notes)}]
    tables = _data_tables(data)
    fmt = raw.get('format') or 'docx'
    try:
        draft = _save_draft(actor, title, sections, tables, fmt)
    except Exception as exc:                            # noqa: BLE001
        ev.update({'status': 'error', 'unsure': True, 'skip_llm': True,
                   'summary': '草稿文件生成失败（%s），没有生成任何文件。' % str(exc)[:200]})
        return _done()
    prefix = ''
    if model_status == 'model_unavailable':
        prefix = '模型暂时不可用，已按模板生成草稿；'
        issues = issues or ['model_unavailable']
    elif model_status == 'model_output_invalid':
        prefix = '模型输出未通过结构/引用/数字校验，已按模板生成草稿；'
    ev['citations'] = cites
    ev['facts'] = {
        'template_code': code, 'doc_type': code, 'title': title,
        'outline': [s.get('heading') or '' for s in sections],
        'sections': sections, 'tables': tables, 'draft': draft, 'format': draft['kind'],
        'data': data, 'kb': kb, 'tasks': [{'id': t.get('id'), 'title': t.get('title') or '',
                                           'due_at': t.get('due_at')}
                                          for t in tasks[:10]],
        'model_status': model_status, 'issues': issues,
        'citations': len(cites),
        'period_notes': period_notes,
        'time_plan': time_plan or {},
    }
    data_note = ''
    if not data or all(d.get('status') != 'ok' for d in data):
        data_note = '当前没有已配置并取到数据的指标口径，草稿未写入任何数字。'
    period_note_text = '；'.join(period_notes).rstrip('。')
    summary = (prefix + '已生成《%s》草稿（%s），共 %d 节，引用 %d 条；%s%s'
               '请在子页面预览/下载；本轮只生成新草稿，未改动任何已有文档。'
               % (title, draft['kind'], len(sections), len(cites),
                  (data_note if data_note else ''),
                  ('数据期间说明：%s。' % period_note_text) if period_note_text else '',
                  )) + (('（本稿为草稿，不代签，提交仍回原业务系统。）'
                         if tpl.get('no_sign') else ''))
    ev['summary'] = summary
    ev['status'] = 'done'
    ev['unsure'] = bool(model_status in ('model_unavailable', 'model_output_invalid'))
    ev['skip_llm'] = True
    card = {
        'type': 'doc', 'title': title, 'template_code': code, 'doc_type': code,
        'draft': draft, 'outline': ev['facts']['outline'],
        'citations': len(cites), 'data_count': len(data),
        'model_status': model_status, 'summary': summary,
    }
    ev['cards'].append(card)
    return _done()


def _latest(actor, run_id: str) -> dict:
    try:
        uuid.UUID(str(run_id))
    except (ValueError, TypeError):
        raise LookupError('RUN_NOT_FOUND')
    with chat_engine.connect() as conn:
        row = conn.execute(text(
            "SELECT id, input, output, status, error, elapsed_ms, created_at "
            "FROM office.module_run WHERE run_id = CAST(:r AS uuid) "
            "AND module = 'writing' ORDER BY id DESC LIMIT 1"), {'r': str(run_id)}
        ).mappings().first()
    if not row:
        raise LookupError('RUN_NOT_FOUND')
    return dict(row)


def get_run(actor, run_id: str) -> dict:
    row = _latest(actor, run_id)
    inp = row.get('input') or {}
    if str(inp.get('actor_login') or '') != _login(actor) and not _is_admin(actor):
        raise PermissionError('NOT_RUN_OWNER')
    out = dict(row.get('output') or {})
    out['run_id'] = str(run_id)
    out['elapsed_ms'] = row.get('elapsed_ms')
    created = row.get('created_at')
    out['created_at'] = created.isoformat() if hasattr(created, 'isoformat') else None
    return out


def render(actor, run_id: str, fmt: str = 'docx') -> dict:
    """按已保存的草稿内容重新生成文件（不改写已有文档正本）。"""
    row = _latest(actor, run_id)
    inp = row.get('input') or {}
    if str(inp.get('actor_login') or '') != _login(actor) and not _is_admin(actor):
        raise PermissionError('NOT_RUN_OWNER')
    out = dict(row.get('output') or {})
    facts = out.get('facts') or {}
    title = str(facts.get('title') or inp.get('topic') or '草稿')
    sections = facts.get('sections') or []
    tables = facts.get('tables') or []
    draft = _save_draft(actor, title, sections, tables, fmt or 'docx')
    return {'run_id': str(run_id), 'status': 'ok', 'draft': draft}
