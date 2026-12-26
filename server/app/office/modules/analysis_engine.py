# -*- coding: utf-8 -*-
"""智能分析引擎（MOD-AN-01）：diff / rank / trend / attribution。

所有数字来自 DATA-01 `office.semantic.query` 的真实查询与确定性计算；不调用模型生成数字。
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal, InvalidOperation

from app.office import config as office_config
from app.office import semantic as office_semantic
from app.office.semantic import SemanticError

ANALYSIS_TYPES = ('diff', 'rank', 'trend', 'attribution')

DIM_SYNONYMS = {
    'power_station_id': ['供电所', '供电所ID', '供电所编号', '站所', '供电单位'],
    'county_company_id': ['县公司', '县公司ID', '县公司编号', '区县', '县'],
    'work_status': ['工单状态', '状态'],
    'year': ['年度', '年份'],
}

_TREND_CUES = ('趋势', '走势', '逐年', '近三年', '近3年', '过去三年', '三年')
_ATTR_CUES = ('为什么', '为何', '差在哪', '差异来自', '贡献', '归因', '拆解', '主要来自',
              '什么原因', '原因')
_RANK_CUES = ('排名', '排行', '排序', 'top', '最高', '最低', '最大', '最小', '最多', '最少',
              '前三', '前五', '前3', '前5', '前 3', '前 5', '垫底')
_DIFF_CUES = ('差多少', '差额', '对比', '同比', '环比', '增长', '下降', '增加', '减少',
              '少了', '多了', '多多少', '少多少')


class AnalysisError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


# ── 数值/格式工具 ───────────────────────────────────────────────────────

def _dec(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _fmt(v) -> str:
    if v is None:
        return 'N/A'
    d = _dec(v)
    if d is None:
        return str(v)
    if d == d.to_integral_value():
        return str(int(d))
    return format(d.normalize(), 'f')


def _fmt_pct(p) -> str:
    if p is None:
        return 'N/A'
    try:
        return format(p.quantize(Decimal('0.01')), 'f') + '%'
    except Exception:                                   # noqa: BLE001
        return str(p)


def _jsonable(v):
    if isinstance(v, Decimal):
        try:
            return int(v) if v == v.to_integral_value() else float(v)
        except Exception:                               # noqa: BLE001
            return str(v)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


# ── 指标与问题解析 ──────────────────────────────────────────────────────

def _active_metrics():
    snap = office_config.current('metrics') or {}
    return [it for it in (snap.get('metrics') or [])
            if isinstance(it, dict) and it.get('def') and it.get('version')]


def _terms_for_metric(item):
    d = item.get('def') or {}
    v = item.get('version') or {}
    terms = []
    for t in [d.get('code'), d.get('name'), *(v.get('synonyms') or [])]:
        s = str(t or '').strip().lower()
        if s and s not in terms:
            terms.append(s)
    return terms


def _match_metrics_question(question: str, items: list[dict]) -> list[dict]:
    q = str(question or '').lower()
    hits = []
    for item in items:
        best = ''
        pos = None
        for s in _terms_for_metric(item):
            idx = q.find(s)
            if idx >= 0 and len(s) > len(best):
                best = s
                pos = idx
        if pos is not None:
            hits.append((pos, -len(best), item))
    hits.sort(key=lambda x: (x[0], x[1]))
    out, seen = [], set()
    for _pos, _neg, item in hits:
        code = str((item.get('def') or {}).get('code') or '')
        if code in seen:
            continue
        seen.add(code)
        out.append(item)
    return out


def _allowed_dims(item) -> list[str]:
    return office_semantic._dimension_whitelist(item.get('version') or {})


def _field_meta_for_item(item) -> dict:
    da = office_config.current('data_access') or {}
    version = item.get('version') or {}
    refs = version.get('source_refs') or []
    fact_id = None
    if refs and isinstance(refs[0], dict):
        fact_id = refs[0].get('dataset_id')
    out = {}
    for f in da.get('fields') or []:
        if fact_id is not None and str(f.get('dataset_id')) == str(fact_id):
            out[str(f.get('source_name'))] = f
    return out


def _dim_terms(item):
    """返回 [(term, field_name)]，用于从问句识别维度。"""
    allowed = _allowed_dims(item)
    metas = _field_meta_for_item(item)
    out = []
    for dim in allowed:
        names = [dim]
        meta = metas.get(dim) or {}
        for k in ('display_name', 'source_name'):
            if meta.get(k):
                names.append(str(meta[k]))
        names.extend(DIM_SYNONYMS.get(dim, []))
        for term in names:
            term = str(term or '').strip()
            if not term:
                continue
            if len(term) >= 2 or term == '县':
                out.append((term, dim))
    # 长词优先
    out.sort(key=lambda x: -len(x[0]))
    return out


def _parse_dims_question(question: str, item) -> list[str]:
    q = str(question or '').lower()
    hits = []
    seen = set()
    for term, dim in _dim_terms(item):
        if dim in seen:
            continue
        idx = q.find(term.lower())
        if idx >= 0:
            hits.append((idx, -len(term), dim))
            seen.add(dim)
    hits.sort(key=lambda x: (x[0], x[1]))
    return [h[2] for h in hits]


def _parse_question_time(question: str) -> dict:
    q = str(question or '')
    years = []
    for m in re.finditer(r'(20\d{2})', q):
        y = m.group(1)
        if y not in years:
            years.append(y)
    rng = None
    m = re.search(r'(20\d{2})\s*年?\s*(?:-|—|–|~|～|到|至)\s*(20\d{2})\s*年?', q)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        lo, hi = min(a, b), max(a, b)
        if hi - lo <= 10:
            rng = [str(x) for x in range(lo, hi + 1)]
    pair = None
    m = re.search(r'(20\d{2})\s*年?[^0-9]{0,40}?(?:比|较)\s*(20\d{2})', q)
    if m:
        pair = (m.group(1), m.group(2))
    else:
        m2 = re.search(r'(?:比|较)\s*(20\d{2})', q)
        if m2:
            pair = (None, m2.group(1))
        elif ('同比' in q or '环比' in q) and len(years) == 1:
            pair = (years[0], None)
    near3 = bool(re.search(r'近\s*[三3]\s*年|过去\s*[三3]\s*年|最近\s*[三3]\s*年', q))
    return {'years': years, 'range': rng, 'pair': pair, 'near3': near3}


def _previous_period(period: str):
    s = str(period or '').strip()
    m = re.match(r'^(\d{4})$', s)
    if m:
        return str(int(m.group(1)) - 1)
    m = re.match(r'^(\d{4})-(\d{1,2})$', s)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        if mo <= 1:
            return '%04d-12' % (y - 1)
        return '%04d-%02d' % (y, mo - 1)
    m = re.match(r'^(\d{4})[-_ ]?[Qq]([1-4])$', s)
    if m:
        y, q = int(m.group(1)), int(m.group(2))
        if q == 1:
            return '%d-Q4' % (y - 1)
        return '%d-Q%d' % (y, q - 1)
    m = re.match(r'^(\d{4})-(\d{2})-(\d{2})$', s)
    if m:
        try:
            d = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))) - dt.timedelta(days=1)
        except ValueError:
            return None
        return d.isoformat()
    return None


def _default_trend_periods(period: str | None, now_year: int) -> list[str]:
    s = str(period or '').strip()
    if re.match(r'^(\d{4})$', s):
        y = int(s)
        return [str(y - 2), str(y - 1), str(y)]
    if re.match(r'^(\d{4})-(\d{2})$', s):
        y, mo = map(int, s.split('-'))
        out = []
        for i in (2, 1, 0):
            mm = mo - i
            yy = y
            while mm <= 0:
                mm += 12
                yy -= 1
            out.append('%04d-%02d' % (yy, mm))
        return out
    return [str(now_year - 2), str(now_year - 1), str(now_year)]


def _normalize_compare(compare) -> dict:
    if compare is None or compare == '':
        return {'mode': 'none'}
    if isinstance(compare, (list, tuple)):
        periods = [str(x).strip() for x in compare if str(x).strip()]
        if len(periods) < 2:
            raise AnalysisError(400, 'BAD_COMPARE', 'compare 周期数组至少需要两期')
        return {'mode': 'periods', 'periods': periods}
    if isinstance(compare, (int, float)):
        return {'mode': 'pair', 'base': str(compare), 'current': None}
    if isinstance(compare, str):
        return {'mode': 'pair', 'base': compare.strip(), 'current': None}
    if isinstance(compare, dict):
        if isinstance(compare.get('periods'), (list, tuple)):
            periods = [str(x).strip() for x in compare['periods'] if str(x).strip()]
            if len(periods) < 2:
                raise AnalysisError(400, 'BAD_COMPARE', 'compare.periods 至少需要两期')
            return {'mode': 'periods', 'periods': periods}
        base = None
        cur = None
        for k in ('from', 'base', 'base_period', 'previous', 'period'):
            if compare.get(k) is not None:
                base = str(compare.get(k)).strip()
                break
        for k in ('to', 'current', 'current_period', 'target'):
            if compare.get(k) is not None:
                cur = str(compare.get(k)).strip()
                break
        if base is None and cur is None:
            raise AnalysisError(400, 'BAD_COMPARE',
                                'compare 需为对比期或 {from,to}/{base,current}/{periods}')
        return {'mode': 'pair', 'base': base, 'current': cur}
    raise AnalysisError(400, 'BAD_COMPARE', 'compare 格式不支持')


def _infer_type(question: str, compare: dict, has_dims_hint: bool) -> str:
    q = str(question or '').lower()
    if any(k in q for k in _TREND_CUES):
        return 'trend'
    if any(k in q for k in _ATTR_CUES):
        return 'attribution'
    if any(k in q for k in _RANK_CUES):
        return 'rank'
    if any(k in q for k in _DIFF_CUES):
        return 'trend' if compare.get('mode') == 'periods' else 'diff'
    if compare.get('mode') == 'periods':
        return 'trend'
    if compare.get('mode') == 'pair':
        return 'attribution' if has_dims_hint else 'diff'
    if has_dims_hint:
        return 'rank'
    return 'diff'


def _resolve_pair(parsed: dict, compare: dict, period, now_year: int):
    base, current = None, None
    if compare.get('mode') == 'pair':
        base = compare.get('base')
        current = compare.get('current')
    if parsed.get('pair'):
        pc, pb = parsed['pair']
        if current is None:
            current = pc
        if base is None:
            base = pb
    if current is None and period:
        current = str(period)
    if current is None and parsed.get('years'):
        current = str(parsed['years'][-1])
    if current is None:
        current = str(now_year)
    if base is None:
        others = [y for y in parsed.get('years') or [] if str(y) != str(current)]
        if others:
            base = others[0]
        else:
            base = _previous_period(str(current))
    if base is None:
        raise AnalysisError(400, 'BAD_COMPARE', '无法确定对比基期（period/compare）')
    return str(base), str(current)


def _resolve_trend_periods(parsed: dict, compare: dict, period, now_year: int) -> list[str]:
    if compare.get('mode') == 'periods':
        return list(compare['periods'])
    if compare.get('mode') == 'pair':
        base, cur = compare.get('base'), compare.get('current')
        if base and cur:
            return [str(base), str(cur)]
    if parsed.get('range'):
        return list(parsed['range'])
    years = parsed.get('years') or []
    if len(years) >= 2:
        return list(years)
    if parsed.get('near3'):
        y = int(years[0]) if years else (int(period) if period and re.match(r'^\d{4}$', str(period))
                                         else now_year)
        return [str(y - 2), str(y - 1), str(y)]
    if period and re.match(r'^\d{4}$', str(period)) and re.search(r'趋势|走势|逐年', str(period)):
        return [str(int(period) - 2), str(int(period) - 1), str(int(period))]
    return _default_trend_periods(period, now_year)


# ── 证据/引用 ───────────────────────────────────────────────────────────

def _metric_meta(res: dict) -> dict:
    m = (res or {}).get('metric') or {}
    system = m.get('system') or (res or {}).get('system') or None
    return {
        'metric': m.get('code'), 'metric_name': m.get('name') or '',
        'version': m.get('version_no'), 'version_id': m.get('version_id'),
        'unit': m.get('unit') or '',
        'system': system, 'system_code': m.get('system_code') or '',
        'system_name': m.get('system_name') or '', 'system_legacy': not bool(system),
    }


def _evidence(res: dict, value, calc: str, **extra) -> dict:
    ev = _metric_meta(res)
    ev['value'] = _jsonable(value)
    ev['calc'] = calc
    src = (res or {}).get('source') or {}
    ev['source'] = {'datasets': src.get('datasets') or [],
                    'data_time': src.get('data_time')}
    scope = (res or {}).get('scope') or {}
    ev['scope'] = {'mode': scope.get('mode'), 'row_limit': scope.get('row_limit')}
    ev.update(extra)
    return ev


def _citations(res: dict) -> list[dict]:
    m = (res or {}).get('metric') or {}
    code = m.get('code')
    system = m.get('system') or (res or {}).get('system') or None
    return [{
        'citation_type': 'metric', 'ref_id': m.get('version_id'),
        'metric_code': code, 'version_no': str(m.get('version_no') or ''),
        'title': '%s（口径 v%s）' % (m.get('name') or code, m.get('version_no')),
        'snippet': (m.get('definition') or '')[:300],
        'system': system, 'system_code': m.get('system_code') or '',
        'system_name': m.get('system_name') or '',
    }]


def _finding(ftype: str, claim: str, evidence: dict, citations: list[dict]) -> dict:
    return {'type': ftype, 'claim': claim, 'evidence': evidence,
            'citations': citations}


def _group_label(dim_names: list[str], key: tuple) -> str:
    if not dim_names:
        return '合计'
    parts = []
    for n, v in zip(dim_names, key):
        parts.append('%s=%s' % (n, 'NULL' if v is None else v))
    return ', '.join(parts)


def _alias(res: dict):
    cols = (res or {}).get('columns') or []
    return cols[-1] if cols else None


def _dim_names(res: dict) -> list[str]:
    cols = (res or {}).get('columns') or []
    return list(cols[:-1]) if cols else []


def _scalar(res: dict):
    rows = (res or {}).get('rows') or []
    alias = _alias(res)
    if not rows or not alias:
        return None
    return rows[0].get(alias)


def _q(actor, code: str, period, dims, filters):
    params = {'metric_code': code, 'dims': list(dims or []),
              'filters': dict(filters or {})}
    if period is not None:
        params['period'] = str(period)
    try:
        res = office_semantic.query(actor, params)
    except SemanticError:
        raise
    if not isinstance(res, dict):
        return {'status': 'not_configured'}
    return res


def _pct(diff: Decimal, base: Decimal):
    if base == 0:
        return None
    return (diff / base) * Decimal(100)


# ── 四种分析 ────────────────────────────────────────────────────────────

def _analysis_rank(actor, item, dims, period, filters, limit):
    code = str((item.get('def') or {}).get('code') or '')
    res = _q(actor, code, period, dims, filters)
    if res.get('status') != 'ok':
        return {'status': res.get('status') or 'no_data', 'findings': [], 'res': res}
    rows = res.get('rows') or []
    alias = _alias(res)
    dim_names = _dim_names(res)
    pairs = []
    for row in rows:
        val = _dec(row.get(alias))
        if val is None:
            continue
        key = tuple(row.get(d) for d in dim_names)
        pairs.append((key, val))
    if not pairs:
        return {'status': 'no_data', 'findings': [], 'res': res}
    pairs.sort(key=lambda x: x[1], reverse=True)
    total_groups = len(pairs)
    if limit:
        pairs = pairs[:max(1, int(limit))]
    model = _metric_meta(res)
    unit = model.get('unit') or ''
    citations = _citations(res)
    findings = []
    for idx, (key, val) in enumerate(pairs, 1):
        label = _group_label(dim_names, key)
        dim_txt = ', '.join(dim_names) if dim_names else '合计'
        claim = '%s 年 %s 按 %s 排名第 %d：%s 为 %s %s（共 %d 组）。' % (
            period, model['metric_name'] or code, dim_txt, idx, label, _fmt(val), unit,
            total_groups)
        ev = _evidence(
            res, val,
            '%s(%s, %s) = %s；按值降序 rank=%d/%d' % (
                code, period, label, _fmt(val), idx, total_groups),
            period=str(period), dimensions=dim_names, group=label,
            rank=idx, group_count=total_groups)
        findings.append(_finding('rank', claim, ev, citations))
    return {'status': 'ok', 'findings': findings, 'res': res,
            'group_count': total_groups}


def _analysis_diff(actor, item, base_period, current_period, filters):
    code = str((item.get('def') or {}).get('code') or '')
    cur_res = _q(actor, code, current_period, [], filters)
    if cur_res.get('status') != 'ok':
        return {'status': cur_res.get('status') or 'no_data', 'findings': []}
    base_res = _q(actor, code, base_period, [], filters)
    if base_res.get('status') != 'ok':
        return {'status': base_res.get('status') or 'no_data', 'findings': []}
    cur = _dec(_scalar(cur_res))
    base = _dec(_scalar(base_res))
    if cur is None or base is None:
        return {'status': 'no_data', 'findings': []}
    model = _metric_meta(cur_res)
    unit = model.get('unit') or ''
    diff = cur - base
    pct = _pct(diff, base)
    move = '增加' if diff > 0 else ('减少' if diff < 0 else '持平')
    pct_txt = ('（%s）' % _fmt_pct(pct)) if pct is not None else '（基期为 0，不计算百分比）'
    claim = '%s 年 %s 为 %s %s，较 %s 年 %s %s %s %s %s%s' % (
        current_period, model['metric_name'] or code, _fmt(cur), unit,
        base_period, _fmt(base), unit, move, _fmt(abs(diff)), unit, pct_txt)
    calc = '%s(%s)=%s；%s(%s)=%s；diff=%s-%s=%s' % (
        code, current_period, _fmt(cur), code, base_period, _fmt(base),
        _fmt(cur), _fmt(base), _fmt(diff))
    if pct is not None:
        calc += '；pct=diff/%s=%s%%' % (_fmt(base), _fmt(pct.quantize(Decimal('0.01'))))
    ev = _evidence(cur_res, diff, calc, current=_jsonable(cur), base=_jsonable(base),
                   diff=_jsonable(diff), pct=_jsonable(pct),
                   periods={'base': str(base_period), 'current': str(current_period)})
    return {'status': 'ok', 'findings': [
        _finding('diff', claim, ev, _citations(cur_res))], 'res': cur_res}


def _analysis_trend(actor, item, periods, dims, filters):
    code = str((item.get('def') or {}).get('code') or '')
    periods = [str(p) for p in periods or []]
    if len(periods) < 2:
        raise AnalysisError(400, 'BAD_COMPARE', '趋势分析至少需要两期')
    if not dims:
        series = []
        res0 = None
        for p in periods:
            res = _q(actor, code, p, [], filters)
            if res.get('status') != 'ok':
                return {'status': res.get('status') or 'no_data', 'findings': []}
            if res0 is None:
                res0 = res
            series.append((p, _dec(_scalar(res))))
        valid = [(p, v) for p, v in series if v is not None]
        if len(valid) < 2:
            return {'status': 'no_data', 'findings': []}
        findings = [_trend_finding(res0, code, series, None, None)]
        return {'status': 'ok', 'findings': findings, 'res': res0}
    # 分组趋势：每个组一条 series
    per_period = []
    res0 = None
    for p in periods:
        res = _q(actor, code, p, dims, filters)
        if res.get('status') != 'ok':
            return {'status': res.get('status') or 'no_data', 'findings': []}
        if res0 is None:
            res0 = res
        alias = _alias(res)
        dim_names = _dim_names(res)
        rows = {}
        for row in res.get('rows') or []:
            key = tuple(row.get(d) for d in dim_names)
            rows[key] = _dec(row.get(alias))
        per_period.append((p, dim_names, rows))
    dim_names = per_period[0][1]
    all_keys = []
    for _p, _dn, rows in per_period:
        for k in rows:
            if k not in all_keys:
                all_keys.append(k)
    findings = []
    for key in all_keys:
        series = [(p, rows.get(key)) for p, _dn, rows in per_period]
        valid = [(p, v) for p, v in series if v is not None]
        if len(valid) < 2:
            continue
        findings.append(_trend_finding(res0, code, series, dim_names, key))
    if not findings:
        return {'status': 'no_data', 'findings': []}
    return {'status': 'ok', 'findings': findings, 'res': res0}


def _trend_finding(res0, code, series, dim_names, key):
    model = _metric_meta(res0)
    unit = model.get('unit') or ''
    values = [(p, v) for p, v in series]
    valid = [(p, v) for p, v in values if v is not None]
    first_p, first_v = valid[0]
    last_p, last_v = valid[-1]
    changes = []
    for (p1, v1), (p2, v2) in zip(values, values[1:]):
        if v1 is None or v2 is None:
            changes.append({'from': p1, 'to': p2, 'diff': None, 'pct': None})
            continue
        d = v2 - v1
        changes.append({'from': p1, 'to': p2, 'diff': _jsonable(d),
                        'pct': _jsonable(_pct(d, v1))})
    overall = last_v - first_v
    direction = '上升' if overall > 0 else ('下降' if overall < 0 else '持平')
    change_txt = '；'.join(
        '%s→%s %s%s%s' % (
            c['from'], c['to'],
            '+' if c['diff'] is not None and c['diff'] > 0 else '',
            _fmt(c['diff']) if c['diff'] is not None else 'N/A',
            ('%s' % ('（%s）' % _fmt_pct(_dec(c['pct'])) if c['pct'] is not None else ''))
            if c['diff'] is not None else '') for c in changes)
    label = _group_label(dim_names or [], key or tuple())
    if dim_names:
        claim = '%s 的趋势（%s）：%s 年 %s %s → %s 年 %s %s（%s），逐期变化：%s。' % (
            model['metric_name'] or code, label, first_p, _fmt(first_v), unit,
            last_p, _fmt(last_v), unit, direction, change_txt)
    else:
        claim = '%s 从 %s 年 %s %s 变化到 %s 年 %s %s（%s），逐期变化：%s。' % (
            model['metric_name'] or code, first_p, _fmt(first_v), unit,
            last_p, _fmt(last_v), unit, direction, change_txt)
    calc_parts = ['%s(%s)=%s' % (code, p, _fmt(v)) for p, v in values]
    change_calcs = []
    for c, pair in zip(changes, list(zip(values, values[1:]))):
        change_calcs.append('%s→%s: %s→%s diff=%s' % (
            c['from'], c['to'], _fmt(pair[0][1]), _fmt(pair[1][1]),
            _fmt(c['diff']) if c['diff'] is not None else 'N/A'))
    calc = '；'.join(calc_parts) + ('；' + '；'.join(change_calcs) if change_calcs else '')
    series_out = [{'period': p, 'value': _jsonable(v)} for p, v in values]
    ev = _evidence(res0, last_v, calc, series=series_out, changes=changes,
                   direction=direction, periods=[str(p) for p in series],
                   group=label if dim_names else None)
    if dim_names:
        ev['dimensions'] = dim_names
        ev['group'] = label
    return _finding('trend', claim, ev, _citations(res0))


def _analysis_attribution(actor, item, base_period, current_period, dims, filters, limit):
    code = str((item.get('def') or {}).get('code') or '')
    cur_res = _q(actor, code, current_period, dims, filters)
    if cur_res.get('status') != 'ok':
        return {'status': cur_res.get('status') or 'no_data', 'findings': []}
    base_res = _q(actor, code, base_period, dims, filters)
    if base_res.get('status') != 'ok':
        return {'status': base_res.get('status') or 'no_data', 'findings': []}
    dim_names = _dim_names(cur_res)
    alias = _alias(cur_res)

    def group_map(res):
        out = {}
        for row in res.get('rows') or []:
            key = tuple(row.get(d) for d in dim_names)
            out[key] = _dec(row.get(alias))
        return out

    cur_map = group_map(cur_res)
    base_map = group_map(base_res)
    keys = list(cur_map.keys())
    for k in base_map:
        if k not in keys:
            keys.append(k)
    if not keys:
        return {'status': 'no_data', 'findings': []}
    groups = []
    total_cur = Decimal(0)
    total_base = Decimal(0)
    for key in keys:
        cv = cur_map.get(key)
        bv = base_map.get(key)
        cv = Decimal(0) if cv is None else cv
        bv = Decimal(0) if bv is None else bv
        diff = cv - bv
        total_cur += cv
        total_base += bv
        groups.append({'key': key, 'label': _group_label(dim_names, key),
                       'current': cv, 'base': bv, 'diff': diff})
    total_diff = total_cur - total_base
    # 用各组差之和校验总差（浮点/金额小数误差容忍 0.01）
    sum_group_diff = sum((g['diff'] for g in groups), Decimal(0))
    reconciled = abs(sum_group_diff - total_diff) <= Decimal('0.01')
    if not reconciled:
        total_diff = sum_group_diff
    # 贡献占比按总差计算；总差为 0 时占比无意义
    for g in groups:
        g['share'] = (g['diff'] / total_diff * Decimal(100)) if total_diff != 0 else None
    groups.sort(key=lambda g: abs(g['diff']), reverse=True)
    top = groups[0] if groups and groups[0]['diff'] != 0 else None
    if limit:
        group_findings = groups[:max(1, int(limit))]
    else:
        group_findings = groups
    model = _metric_meta(cur_res)
    unit = model.get('unit') or ''
    citations = _citations(cur_res)
    dim_txt = ', '.join(dim_names) if dim_names else '合计'
    top_txt = ''
    if top is not None:
        top_txt = '，最大贡献组为 %s（%s→%s，差 %s %s，贡献占比 %s）' % (
            top['label'], _fmt(top['base']), _fmt(top['current']), _fmt(top['diff']), unit,
            _fmt_pct(top['share']))
    claim = '%s 年 %s 按 %s 拆解：%s 年合计 %s %s，较 %s 年 %s %s %s %s %s%s；Σ各组差=%s（%s）。' % (
        current_period, model['metric_name'] or code, dim_txt, current_period,
        _fmt(total_cur), unit, base_period, _fmt(total_base), unit,
        '增加' if total_diff > 0 else ('减少' if total_diff < 0 else '持平'),
        _fmt(abs(total_diff)), unit, top_txt, _fmt(sum_group_diff),
        '与总差一致' if reconciled else '与总差不一致')
    top_calc = ''
    if top is not None:
        top_calc = '最大贡献组：%s(%s)-%s(%s)=%s-%s=%s（占比 %s）' % (
            top['label'], _fmt(top['current']), top['label'], _fmt(top['base']),
            _fmt(top['current']), _fmt(top['base']), _fmt(top['diff']),
            _fmt_pct(top['share']))
    calc = ('总差=%s-%s=%s；Σ各组差=%s；%s' % (
        _fmt(total_cur), _fmt(total_base), _fmt(total_diff), _fmt(sum_group_diff), top_calc))
    contributions = [{
        'group': g['label'], 'current': _jsonable(g['current']),
        'base': _jsonable(g['base']), 'diff': _jsonable(g['diff']),
        'share_pct': _jsonable(g['share']),
    } for g in groups]
    top_ev = None
    if top is not None:
        top_ev = {'group': top['label'], 'current': _jsonable(top['current']),
                  'base': _jsonable(top['base']), 'diff': _jsonable(top['diff']),
                  'share_pct': _jsonable(top['share'])}
    summary_ev = _evidence(
        cur_res, total_diff, calc, current_total=_jsonable(total_cur),
        base_total=_jsonable(total_base), total_diff=_jsonable(total_diff),
        sum_group_diff=_jsonable(sum_group_diff), reconciled=bool(reconciled),
        group_count=len(groups), top_contributor=top_ev,
        contributions=contributions, dimensions=dim_names,
        periods={'base': str(base_period), 'current': str(current_period)},
        current=str(current_period), base=str(base_period))
    findings = [_finding('attribution', claim, summary_ev, citations)]
    for g in group_findings:
        g_claim = '%s：%s 年 %s %s，%s 年 %s %s，差 %s %s（贡献占比 %s）。' % (
            g['label'], current_period, _fmt(g['current']), unit,
            base_period, _fmt(g['base']), unit, _fmt(g['diff']), unit,
            _fmt_pct(g['share']))
        g_calc = '%s(%s,%s)-%s(%s,%s)=%s-%s=%s' % (
            code, current_period, g['label'], code, base_period, g['label'],
            _fmt(g['current']), _fmt(g['base']), _fmt(g['diff']))
        g_ev = _evidence(
            cur_res, g['diff'], g_calc, current=_jsonable(g['current']),
            base=_jsonable(g['base']), diff=_jsonable(g['diff']),
            share_pct=_jsonable(g['share']), group=g['label'], dimensions=dim_names,
            periods={'base': str(base_period), 'current': str(current_period)})
        findings.append(_finding('attribution', g_claim, g_ev, citations))
    return {'status': 'ok', 'findings': findings, 'res': cur_res,
            'total_diff': total_diff, 'total_cur': total_cur, 'total_base': total_base,
            'top': top, 'groups': groups}


# ── 主入口 ──────────────────────────────────────────────────────────────

def _not_configured(message: str, params_echo: dict) -> dict:
    return {'status': 'not_configured', 'message': message, 'answer': message,
            'findings': [], 'params': params_echo}


def _no_data(message: str, params_echo: dict, findings=None) -> dict:
    return {'status': 'no_data', 'message': message,
            'answer': message, 'findings': findings or [], 'params': params_echo}


def analyze(actor, params: dict) -> dict:
    """纯分析：返回 {status, answer, findings, params, message?}（不写 module_run）。"""
    params = dict(params or {})
    question = str(params.get('question') or '').strip()
    raw_metrics = params.get('metrics')
    if raw_metrics is None:
        metric_codes = []
    elif isinstance(raw_metrics, str):
        metric_codes = [raw_metrics.strip()] if raw_metrics.strip() else []
    elif isinstance(raw_metrics, (list, tuple)):
        metric_codes = [str(x).strip() for x in raw_metrics if str(x or '').strip()]
    else:
        raise AnalysisError(400, 'BAD_REQUEST', 'metrics 必须是数组')
    raw_dims = params.get('dims')
    if raw_dims is None:
        dims_in = []
    elif isinstance(raw_dims, str):
        dims_in = [raw_dims.strip()] if raw_dims.strip() else []
    elif isinstance(raw_dims, (list, tuple)):
        dims_in = [str(x).strip() for x in raw_dims if str(x or '').strip()]
    else:
        raise AnalysisError(400, 'BAD_REQUEST', 'dims 必须是数组')
    filters = params.get('filters') or {}
    if not isinstance(filters, dict):
        raise AnalysisError(400, 'BAD_REQUEST', 'filters 必须是对象')
    period = params.get('period')
    period = str(period).strip() if period is not None and str(period).strip() else None
    limit = params.get('limit')
    if limit is not None:
        try:
            limit = max(1, min(int(limit), 500))
        except (TypeError, ValueError):
            raise AnalysisError(400, 'BAD_REQUEST', 'limit 必须是整数')
    type_in = params.get('analysis_type')
    if type_in:
        type_in = str(type_in).strip().lower()
        if type_in not in ANALYSIS_TYPES:
            raise AnalysisError(400, 'BAD_ANALYSIS_TYPE',
                                'analysis_type 只能是 %s' % '/'.join(ANALYSIS_TYPES))
    compare = _normalize_compare(params.get('compare'))
    parsed = _parse_question_time(question)
    now_year = dt.datetime.now().year

    items = _active_metrics()
    echo = {
        'question': question, 'metrics': metric_codes or None, 'dims': dims_in or None,
        'period': period, 'compare': params.get('compare') if params.get('compare') is not None else None,
        'filters': filters or {}, 'analysis_type': type_in,
    }
    if not items:
        return _not_configured('未配置口径：当前没有已发布的指标，无法分析（不编造数字）。', echo)

    chosen = []
    if metric_codes:
        missing = []
        for code in metric_codes:
            found = next((it for it in items
                          if str((it.get('def') or {}).get('code') or '') == code), None)
            if found is None:
                missing.append(code)
            elif found not in chosen:
                chosen.append(found)
        if missing:
            return _not_configured(
                '未配置口径：指标 %s 未发布或不存在，无法分析（不编造数字）。'
                % '、'.join(missing), echo)
    else:
        if not question:
            raise AnalysisError(400, 'BAD_REQUEST', '缺少 question 或 metrics')
        chosen = _match_metrics_question(question, items)
        if not chosen:
            return _not_configured(
                '未配置口径：问题中未识别到已发布指标，无法分析（不编造数字）。', echo)

    # 维度提示：显式 dims 或问题中出现维度词
    has_dims_hint = bool(dims_in)
    if not has_dims_hint and question:
        for item in chosen:
            if _parse_dims_question(question, item):
                has_dims_hint = True
                break
    if type_in:
        atype = type_in
    else:
        atype = _infer_type(question, compare, has_dims_hint)
    echo['analysis_type'] = atype

    all_findings = []
    statuses = []
    skipped = []
    answer_parts = []
    resolved_info = []
    for item in chosen:
        code = str((item.get('def') or {}).get('code') or '')
        name = str((item.get('def') or {}).get('name') or code)
        if dims_in:
            dims = list(dims_in)
        else:
            dims = _parse_dims_question(question, item) if question else []
        if not dims and atype in ('rank', 'attribution'):
            allowed = _allowed_dims(item)
            if not allowed:
                raise AnalysisError(400, 'CONFIG_MISSING_FIELD',
                                    '指标 %s 未配置可用于%s的维度' % (code, atype))
            preferred = [d for d in allowed if d in ('power_station_id', 'county_company_id')]
            dims = [preferred[0]] if preferred else [allowed[0]]
        if atype == 'trend':
            periods = _resolve_trend_periods(parsed, compare, period, now_year)
            out = _analysis_trend(actor, item, periods, dims, filters)
            used = {'periods': periods, 'dims': dims}
        elif atype == 'rank':
            base, current = _resolve_pair(parsed, compare, period, now_year)
            if period is None and compare.get('mode') == 'none':
                current = current
            out = _analysis_rank(actor, item, dims, current, filters, limit)
            used = {'period': current, 'dims': dims}
        elif atype == 'attribution':
            base, current = _resolve_pair(parsed, compare, period, now_year)
            out = _analysis_attribution(actor, item, base, current, dims, filters, limit)
            used = {'base': base, 'current': current, 'dims': dims}
        else:
            base, current = _resolve_pair(parsed, compare, period, now_year)
            out = _analysis_diff(actor, item, base, current, filters)
            used = {'base': base, 'current': current}
        statuses.append(out.get('status'))
        resolved_info.append({'metric': code, 'name': name, **used})
        if out.get('status') == 'ok':
            findings = out.get('findings') or []
            all_findings.extend(findings)
            res = out.get('res') or {}
            m = res.get('metric') or {}
            srcs = '、'.join(d.get('code') or '' for d in
                             ((res.get('source') or {}).get('datasets') or []))
            dt_time = (res.get('source') or {}).get('data_time')
            if atype == 'rank':
                top_n = findings[:3]
                answer_parts.append('%s 按 %s 排名（%s）：%s' % (
                    name, ', '.join(used.get('dims') or []), used.get('period'),
                    '；'.join(f['claim'] for f in top_n)))
            elif atype == 'trend':
                answer_parts.append('；'.join(f['claim'] for f in findings[:5])
                                    + ('（共 %d 组趋势）' % len(findings)
                                       if len(findings) > 5 else ''))
            elif atype == 'attribution':
                answer_parts.append(findings[0]['claim'] if findings else '')
                if findings and findings[0].get('evidence', {}).get('top_contributor'):
                    answer_parts.append('算式：' + findings[0]['evidence']['calc'])
            else:
                answer_parts.append(findings[0]['claim'] if findings else '')
            if findings:
                answer_parts.append('指标 %s（口径 v%s），数据来源：%s，数据时间：%s。'
                                    % (code, m.get('version_no'), srcs or '—', dt_time))
        elif out.get('status') == 'not_configured':
            skipped.append({'metric': code, 'status': 'not_configured',
                            'message': '未配置口径'})
        else:
            skipped.append({'metric': code, 'status': 'no_data',
                            'message': '无数据'})

    echo['resolved'] = resolved_info
    if all_findings:
        return {'status': 'ok', 'answer': '\n'.join(x for x in answer_parts if x),
                'findings': all_findings, 'params': echo,
                'skipped_metrics': skipped}
    if any(s == 'not_configured' for s in statuses):
        return _not_configured(
            '未配置口径：所选指标未发布或未配置，无法分析（不编造数字）。', echo)
    return _no_data(
        '查询结果为空或无足够数据支撑结论，无法分析（不编造数字）。', echo)


def run(actor, params: dict) -> dict:
    return analyze(actor, params)
