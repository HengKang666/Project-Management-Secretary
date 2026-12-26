# -*- coding: utf-8 -*-
"""指标口径编译与受控查询（office.semantic）。

入口：`query(actor, params)` / `query_metric = query`；`list_metrics`、`get_metric`、
`run_acceptance_question`。只读、白名单字段、服务端注入数据范围、行数上限与超时。
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
import re
import time
import uuid
from decimal import Decimal

from sqlalchemy import text

from app.core.database import chat_engine
from app.office import config as office_config
from app.office import policy as office_policy
from app.office.connectors import db as db_connector
from app.office.connectors.base import ConnectorError

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_MS = 3000
HARD_ROW_LIMIT = 5000
_IDENT_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
_CMP_OPS = ('=', '<>', '!=', '<', '<=', '>', '>=')
_AGGS = {'sum', 'count', 'avg', 'min', 'max'}
_FUNCS = {'sum', 'count', 'avg', 'min', 'max', 'coalesce', 'nullif', 'round', 'abs',
          'floor', 'ceil'}


class SemanticError(Exception):
    def __init__(self, status: int, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = detail or {}


class FormulaError(Exception):
    pass


# ── 公式解析（受限表达式）──────────────────────────────────────────────

_TOKEN_RE = re.compile(r"""
    \s*(?:
      (?P<number>\d+(?:\.\d+)?)
    | (?P<string>'(?:[^']|'')*')
    | (?P<op><=|>=|<>|!=|[+\-*/(),<>=])
    | (?P<ident>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)
    )
""", re.X)


def _tokenize(src: str):
    out = []
    pos = 0
    src = str(src or '')
    while pos < len(src):
        if src[pos:].strip() == '':
            break
        m = _TOKEN_RE.match(src, pos)
        if not m:
            raise FormulaError('公式在位置 %d 有非法字符：%s' % (pos, src[pos:pos + 10]))
        kind = m.lastgroup
        val = m.group(kind)
        if kind == 'string':
            out.append(('str', val[1:-1].replace("''", "'")))
        elif kind == 'number':
            out.append(('num', val))
        else:
            out.append((kind, val))
        pos = m.end()
    out.append(('eof', ''))
    return out


def _contains_aggregate(node) -> bool:
    kind = node[0]
    if kind == 'func':
        if node[1] in _AGGS:
            return True
        return any(_contains_aggregate(a) for a in node[2] if a[0] != 'star')
    if kind == 'case':
        return any(_contains_aggregate(c) or _contains_aggregate(v) for c, v in node[1]) \
            or (node[2] is not None and _contains_aggregate(node[2]))
    if kind in ('bin', 'cmp'):
        return _contains_aggregate(node[2]) or _contains_aggregate(node[3])
    if kind in ('and', 'or'):
        return _contains_aggregate(node[1]) or _contains_aggregate(node[2])
    if kind == 'unop':
        return _contains_aggregate(node[1])
    if kind == 'not':
        return _contains_aggregate(node[1])
    if kind == 'isnull':
        return _contains_aggregate(node[1])
    if kind == 'between':
        return _contains_aggregate(node[1]) or _contains_aggregate(node[2]) \
            or _contains_aggregate(node[3])
    return False


def _walk_identifiers(node):
    kind = node[0]
    if kind == 'field':
        yield node[1]
    elif kind == 'func':
        for a in node[2]:
            yield from _walk_identifiers(a)
    elif kind == 'case':
        for c, v in node[1]:
            yield from _walk_identifiers(c)
            yield from _walk_identifiers(v)
        if node[2] is not None:
            yield from _walk_identifiers(node[2])
    elif kind in ('bin', 'cmp'):
        yield from _walk_identifiers(node[2])
        yield from _walk_identifiers(node[3])
    elif kind in ('and', 'or'):
        yield from _walk_identifiers(node[1])
        yield from _walk_identifiers(node[2])
    elif kind in ('unop', 'not', 'isnull'):
        yield from _walk_identifiers(node[1])
    elif kind == 'between':
        yield from _walk_identifiers(node[1])
        yield from _walk_identifiers(node[2])
        yield from _walk_identifiers(node[3])


def _check_func(name: str, args):
    if name == 'count':
        if len(args) != 1:
            raise FormulaError('count 需要 1 个参数')
        if args[0][0] != 'star' and _contains_aggregate(args[0]):
            raise FormulaError('聚合函数不能嵌套')
        return
    if name in ('sum', 'avg', 'min', 'max'):
        if len(args) != 1:
            raise FormulaError('%s 需要 1 个参数' % name)
        if _contains_aggregate(args[0]):
            raise FormulaError('聚合函数不能嵌套')
        return
    if name == 'coalesce':
        if len(args) < 2:
            raise FormulaError('coalesce 至少需要 2 个参数')
        return
    if name == 'nullif':
        if len(args) != 2:
            raise FormulaError('nullif 需要 2 个参数')
        return
    if name == 'round':
        if len(args) not in (1, 2):
            raise FormulaError('round 需要 1~2 个参数')
        return
    if len(args) != 1:
        raise FormulaError('%s 需要 1 个参数' % name)


class _Parser:
    def __init__(self, tokens):
        self.toks = tokens
        self.i = 0

    def peek(self):
        return self.toks[self.i]

    def take(self):
        tok = self.toks[self.i]
        self.i += 1
        return tok

    def at(self, word: str) -> bool:
        k, v = self.peek()
        return k == 'ident' and v.upper() == word

    def expect(self, word: str):
        if not self.at(word):
            raise FormulaError('缺少关键字 %s（当前：%s）' % (word, self.peek()[1]))
        self.take()

    def parse(self):
        node = self.parse_or()
        if self.peek()[0] != 'eof':
            raise FormulaError('公式结尾有多余内容：%s' % self.peek()[1])
        return node

    def parse_or(self):
        node = self.parse_and()
        while self.at('OR'):
            self.take()
            node = ('or', node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_not()
        while self.at('AND'):
            self.take()
            node = ('and', node, self.parse_not())
        return node

    def parse_not(self):
        if self.at('NOT'):
            self.take()
            return ('not', self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_add()
        k, v = self.peek()
        if k == 'op' and v in _CMP_OPS:
            self.take()
            return ('cmp', v, left, self.parse_add())
        if k == 'ident' and v.upper() == 'IS':
            self.take()
            neg = False
            if self.at('NOT'):
                self.take()
                neg = True
            self.expect('NULL')
            return ('isnull', left, neg)
        if k == 'ident' and v.upper() == 'BETWEEN':
            self.take()
            low = self.parse_add()
            self.expect('AND')
            high = self.parse_add()
            return ('between', left, low, high, False)
        if k == 'ident' and v.upper() == 'NOT' and self.toks[self.i + 1][0] == 'ident' \
                and self.toks[self.i + 1][1].upper() == 'BETWEEN':
            self.take()
            self.take()
            low = self.parse_add()
            self.expect('AND')
            high = self.parse_add()
            return ('between', left, low, high, True)
        return left

    def parse_add(self):
        node = self.parse_mul()
        while True:
            k, v = self.peek()
            if k == 'op' and v in ('+', '-'):
                self.take()
                node = ('bin', v, node, self.parse_mul())
            else:
                return node

    def parse_mul(self):
        node = self.parse_unary()
        while True:
            k, v = self.peek()
            if k == 'op' and v in ('*', '/'):
                self.take()
                node = ('bin', v, node, self.parse_unary())
            else:
                return node

    def parse_unary(self):
        k, v = self.peek()
        if k == 'op' and v in ('+', '-'):
            self.take()
            return ('unop', v, self.parse_unary())
        return self.parse_primary()

    def parse_case(self):
        self.expect('CASE')
        whens = []
        while self.at('WHEN'):
            self.take()
            cond = self.parse_or()
            self.expect('THEN')
            val = self.parse_or()
            whens.append((cond, val))
        else_expr = None
        if self.at('ELSE'):
            self.take()
            else_expr = self.parse_or()
        self.expect('END')
        if not whens:
            raise FormulaError('CASE 至少需要一个 WHEN')
        return ('case', whens, else_expr)

    def parse_primary(self):
        k, v = self.peek()
        if k == 'num':
            self.take()
            return ('num', float(v) if '.' in v else int(v))
        if k == 'str':
            self.take()
            return ('str', v)
        if k == 'op' and v == '(':
            self.take()
            node = self.parse_or()
            if self.peek() != ('op', ')'):
                raise FormulaError('缺少右括号')
            self.take()
            return node
        if k == 'ident':
            up = v.upper()
            if up == 'NULL':
                self.take()
                return ('null',)
            if up == 'CASE':
                return self.parse_case()
            if up in ('AND', 'OR', 'NOT', 'THEN', 'WHEN', 'ELSE', 'END', 'BETWEEN', 'IS'):
                raise FormulaError('关键字位置不合法：%s' % v)
            self.take()
            if self.peek() == ('op', '('):
                name = v.lower()
                if name not in _FUNCS:
                    raise FormulaError('不支持的函数：%s' % v)
                self.take()
                if self.peek() == ('op', ')'):
                    self.take()
                    args = []
                elif self.peek() == ('op', '*'):
                    self.take()
                    if self.peek() != ('op', ')'):
                        raise FormulaError('count(*) 参数不合法')
                    self.take()
                    args = [('star',)]
                else:
                    args = [self.parse_or()]
                    while self.peek() == ('op', ','):
                        self.take()
                        args.append(self.parse_or())
                    if self.peek() != ('op', ')'):
                        raise FormulaError('缺少右括号')
                    self.take()
                _check_func(name, args)
                return ('func', name, args)
            return ('field', v)
        raise FormulaError('公式有无法识别的记号：%s' % (v,))


def parse_formula(formula: str):
    src = str(formula or '').strip()
    if not src:
        raise FormulaError('公式不能为空')
    return _Parser(_tokenize(src)).parse()


def formula_identifiers(formula: str) -> list[str]:
    return list(_walk_identifiers(parse_formula(formula)))


def formula_has_aggregate(formula: str) -> bool:
    return _contains_aggregate(parse_formula(formula))


def _render_sql(node, resolve_field, params) -> str:
    kind = node[0]
    if kind == 'num':
        v = node[1]
        if isinstance(v, float) and not math.isfinite(v):
            raise FormulaError('数字不合法')
        return str(v)
    if kind == 'str':
        params.append(node[1])
        return '%s'
    if kind == 'null':
        return 'NULL'
    if kind == 'star':
        return '*'
    if kind == 'field':
        return resolve_field(node[1])
    if kind == 'func':
        rendered = ['*' if a[0] == 'star' else _render_sql(a, resolve_field, params)
                    for a in node[2]]
        return '%s(%s)' % (node[1].upper(), ', '.join(rendered))
    if kind == 'case':
        parts = ['CASE']
        for cond, val in node[1]:
            parts.append('WHEN %s THEN %s' % (_render_sql(cond, resolve_field, params),
                                              _render_sql(val, resolve_field, params)))
        if node[2] is not None:
            parts.append('ELSE %s' % _render_sql(node[2], resolve_field, params))
        parts.append('END')
        return ' '.join(parts)
    if kind == 'bin':
        return '(%s %s %s)' % (_render_sql(node[2], resolve_field, params), node[1],
                               _render_sql(node[3], resolve_field, params))
    if kind == 'unop':
        return '(%s%s)' % (node[1], _render_sql(node[2], resolve_field, params))
    if kind == 'cmp':
        op = '<>' if node[1] == '!=' else node[1]
        return '(%s %s %s)' % (_render_sql(node[2], resolve_field, params), op,
                               _render_sql(node[3], resolve_field, params))
    if kind == 'isnull':
        return '(%s IS %sNULL)' % (_render_sql(node[1], resolve_field, params),
                                   'NOT ' if node[2] else '')
    if kind == 'between':
        return '(%s %sBETWEEN %s AND %s)' % (
            _render_sql(node[1], resolve_field, params), 'NOT ' if node[4] else '',
            _render_sql(node[2], resolve_field, params),
            _render_sql(node[3], resolve_field, params))
    if kind == 'and':
        return '(%s AND %s)' % (_render_sql(node[1], resolve_field, params),
                                _render_sql(node[2], resolve_field, params))
    if kind == 'or':
        return '(%s OR %s)' % (_render_sql(node[1], resolve_field, params),
                               _render_sql(node[2], resolve_field, params))
    if kind == 'not':
        return '(NOT %s)' % _render_sql(node[1], resolve_field, params)
    raise FormulaError('公式节点无法编译：%s' % kind)


# ── 指标/数据集读取 ─────────────────────────────────────────────────────

def _json_value(v):
    if isinstance(v, Decimal):
        try:
            return int(v) if v == v.to_integral_value() else float(v)
        except Exception:                               # noqa: BLE001
            return str(v)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    return v


def _json_block(value) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


def _timeout_ms() -> int:
    try:
        v = int(os.environ.get('OFFICE_QUERY_TIMEOUT_MS') or DEFAULT_TIMEOUT_MS)
    except (TypeError, ValueError):
        v = DEFAULT_TIMEOUT_MS
    return max(50, min(v, 60000))


def _system_item_map(item_type: str, ids) -> dict[int, dict]:
    """按 biz_system_item 查来源业务系统：{item_id: {code,name}}；表不存在/无关联返回空。"""
    clean = []
    for x in ids or []:
        try:
            i = int(x)
        except (TypeError, ValueError):
            continue
        if i > 0 and i not in clean:
            clean.append(i)
    if not clean:
        return {}
    try:
        with chat_engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT i.item_id, s.code, s.name
                  FROM office.biz_system_item i
                  JOIN office.biz_system s ON s.id = i.system_id
                 WHERE i.item_type = :t AND i.item_id = ANY(:ids)
                 ORDER BY i.id"""), {'t': str(item_type), 'ids': clean}).mappings().all()
    except Exception:                                   # noqa: BLE001 - 旧库/未建表安全降级
        return {}
    out: dict[int, dict] = {}
    for r in rows:
        try:
            iid = int(r.get('item_id'))
        except (TypeError, ValueError):
            continue
        if iid in out:
            continue
        code = str(r.get('code') or '').strip()
        name = str(r.get('name') or '').strip()
        if code or name:
            out[iid] = {'code': code, 'name': name}
    return out


def _with_system(target: dict, system: dict | None) -> dict:
    """给指标/数据集/结果对象补来源系统字段（不覆盖已有业务字段）。"""
    info = system or None
    target['system'] = info
    target['system_code'] = str((info or {}).get('code') or '')
    target['system_name'] = str((info or {}).get('name') or '')
    target['system_legacy'] = not bool(info)
    return target


def _metric_system(metric_id):
    try:
        iid = int(metric_id)
    except (TypeError, ValueError):
        return None
    return _system_item_map('metric', [iid]).get(iid)


def _dataset_system(dataset_id):
    try:
        iid = int(dataset_id)
    except (TypeError, ValueError):
        return None
    return _system_item_map('dataset', [iid]).get(iid)


def _is_admin_actor(actor) -> bool:
    if bool(getattr(actor, 'is_admin', False)):
        return True
    try:
        return bool(office_policy.function_allowed(actor, 'office.admin.config'))
    except Exception:                                   # noqa: BLE001
        return False


def _record_gap(actor, question, missing_kind: str, missing_ref: str, detail: dict):
    try:
        with chat_engine.begin() as conn:
            gid = conn.execute(text("""
                INSERT INTO office.config_gap
                    (run_id, user_id, user_login, question, missing_kind, missing_ref, detail)
                VALUES (NULL, :uid, :login, :q, :kind, :ref, CAST(:detail AS jsonb))
                RETURNING id"""), {
                'uid': int(getattr(actor, 'user_id', 0) or 0) or None,
                'login': str(getattr(actor, 'username', '') or ''),
                'q': str(question or '')[:2000], 'kind': missing_kind,
                'ref': str(missing_ref or '')[:160], 'detail': _json_block(detail),
            }).scalar()
        return int(gid)
    except Exception as exc:                            # noqa: BLE001
        logger.warning('office config_gap write failed: %s', exc)
        return None


def _not_configured(metric_code: str, gap_id):
    return {
        'status': 'not_configured', 'message': '未配置口径', 'metric_code': metric_code,
        'gap_id': gap_id, 'columns': [], 'rows': [], 'row_count': 0,
    }


def _snapshot_match_metric(metric_code: str):
    snap = office_config.current('metrics') or {}
    for item in snap.get('metrics') or []:
        d = item.get('def') or {}
        v = item.get('version') or {}
        if d.get('code') == metric_code and v:
            return d, v
    return None, None


def _live_metric(metric_code: str, version_id=None):
    with chat_engine.connect() as conn:
        d = conn.execute(text('SELECT * FROM office.metric_def WHERE code = :c'),
                         {'c': metric_code}).mappings().first()
        if not d:
            return None, None
        if version_id is not None:
            v = conn.execute(text(
                'SELECT * FROM office.metric_version WHERE id = :i AND metric_id = :m'),
                {'i': int(version_id), 'm': d['id']}).mappings().first()
        else:
            v = conn.execute(text(
                "SELECT * FROM office.metric_version WHERE metric_id = :m "
                "AND status IN ('confirmed','published') ORDER BY version_no DESC LIMIT 1"),
                {'m': d['id']}).mappings().first()
            if v is None:
                v = conn.execute(text(
                    'SELECT * FROM office.metric_version WHERE metric_id = :m '
                    'ORDER BY version_no DESC LIMIT 1'), {'m': d['id']}).mappings().first()
        return dict(d), (dict(v) if v else None)


def _live_metric_by_id(metric_id: int, version_id=None):
    with chat_engine.connect() as conn:
        d = conn.execute(text('SELECT * FROM office.metric_def WHERE id = :i'),
                         {'i': int(metric_id)}).mappings().first()
        if not d:
            return None, None
        if version_id is not None:
            v = conn.execute(text(
                'SELECT * FROM office.metric_version WHERE id = :i AND metric_id = :m'),
                {'i': int(version_id), 'm': d['id']}).mappings().first()
        else:
            v = conn.execute(text(
                'SELECT * FROM office.metric_version WHERE metric_id = :m '
                'ORDER BY version_no DESC LIMIT 1'), {'m': d['id']}).mappings().first()
        return dict(d), (dict(v) if v else None)


def _bundle_from_snapshot(da: dict, dataset_id: int):
    ds = None
    for d in da.get('datasets') or []:
        if int(d.get('id') or 0) == int(dataset_id):
            ds = d
            break
    if ds is None:
        return None
    fields = [f for f in (da.get('fields') or [])
              if int(f.get('dataset_id') or 0) == int(dataset_id)]
    src = None
    for s in da.get('sources') or []:
        if int(s.get('id') or 0) == int(ds.get('source_id') or 0):
            src = s
            break
    return {'dataset': dict(ds), 'fields': [dict(f) for f in fields],
            'source': (dict(src) if src else None)}


def _live_dataset(dataset_id: int, active_only: bool):
    with chat_engine.connect() as conn:
        ds = conn.execute(text('SELECT * FROM office.ds_dataset WHERE id = :i'),
                          {'i': int(dataset_id)}).mappings().first()
        if not ds:
            return None
        if not ds.get('enabled') or str(ds.get('status') or '') == 'disabled':
            return None
        if active_only and str(ds.get('status') or '') != 'active':
            return None
        src = conn.execute(text('SELECT * FROM office.ds_source WHERE id = :i'),
                           {'i': ds['source_id']}).mappings().first()
        if not src or not src.get('enabled') or str(src.get('status') or '') == 'disabled':
            return None
        if active_only and str(src.get('status') or '') != 'active':
            return None
        fields = conn.execute(text(
            'SELECT * FROM office.ds_field WHERE dataset_id = :i ORDER BY sort_no, id'),
            {'i': ds['id']}).mappings().all()
        return {'dataset': dict(ds), 'fields': [dict(f) for f in fields],
                'source': dict(src)}


def _resolve_dataset(dataset_id: int, trial: bool):
    if not trial:
        da = office_config.current('data_access')
        if da is not None:
            return _bundle_from_snapshot(da, dataset_id), 'snapshot'
        return _live_dataset(dataset_id, active_only=True), 'live'
    return _live_dataset(dataset_id, active_only=False), 'live'


def _fact_ref(version: dict):
    refs = version.get('source_refs') or []
    if not isinstance(refs, list):
        return None
    first = None
    for item in refs:
        if not isinstance(item, dict):
            continue
        if first is None:
            first = item
        if str(item.get('role') or '').lower() in ('fact', 'main', 'base'):
            return item
    return first


def _resolve_dataset_id(ref: dict):
    if ref.get('dataset_id') is not None:
        try:
            return int(ref['dataset_id'])
        except (TypeError, ValueError):
            return None
    code = str(ref.get('dataset_code') or '').strip()
    if not code:
        return None
    with chat_engine.connect() as conn:
        val = conn.execute(text('SELECT id FROM office.ds_dataset WHERE code = :c'),
                           {'c': code}).scalar()
    return int(val) if val is not None else None


def _metric_bundle(version: dict):
    fact = _fact_ref(version)
    if not fact:
        return None
    dataset_id = _resolve_dataset_id(fact)
    if dataset_id is None:
        return None
    bundle, _src = _resolve_dataset(dataset_id, trial=False)
    return bundle


# ── 时间与过滤 ──────────────────────────────────────────────────────────

def _is_year_field(meta: dict) -> bool:
    n = str(meta.get('source_name') or '').lower()
    return n in ('year', 'stat_year', 'nf_year') or n.endswith('_year')


def _year_value(meta: dict, year: int):
    dtype = str(meta.get('dtype') or '').lower()
    if 'int' in dtype or dtype == 'number':
        return int(year)
    return str(year)


def _period_bounds(period: str):
    s = str(period or '').strip()
    m = re.match(r'^(\d{4})$', s)
    if m:
        y = int(m.group(1))
        return y, dt.date(y, 1, 1), dt.date(y + 1, 1, 1)
    m = re.match(r'^(\d{4})[-_/]?(\d{2})$', s)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        if not 1 <= mo <= 12:
            raise SemanticError(400, 'BAD_TIME_RANGE', '时间格式无法识别：%s' % s)
        start = dt.date(y, mo, 1)
        end = dt.date(y + 1, 1, 1) if mo == 12 else dt.date(y, mo + 1, 1)
        return y, start, end
    m = re.match(r'^(\d{4})[-_ ]?[Qq]([1-4])$', s)
    if m:
        y, q = int(m.group(1)), int(m.group(2))
        mo = (q - 1) * 3 + 1
        start = dt.date(y, mo, 1)
        end = dt.date(y + 1, 1, 1) if mo == 10 else dt.date(y, mo + 3, 1)
        return y, start, end
    m = re.match(r'^(\d{4})-(\d{2})-(\d{2})$', s)
    if m:
        try:
            start = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            raise SemanticError(400, 'BAD_TIME_RANGE', '时间格式无法识别：%s' % s)
        return start.year, start, start + dt.timedelta(days=1)
    raise SemanticError(400, 'BAD_TIME_RANGE',
                        '时间格式无法识别：%s（支持 YYYY / YYYY-MM / YYYY-Qn / YYYY-MM-DD）' % s)


def _year_of(value) -> int:
    m = re.match(r'^(\d{4})', str(value or '').strip())
    if not m:
        raise SemanticError(400, 'BAD_TIME_RANGE', '时间格式无法识别：%s' % value)
    return int(m.group(1))


def _time_terms(version: dict, params: dict, fields_by_name: dict):
    period = params.get('period')
    t_from = params.get('time_from')
    t_to = params.get('time_to')
    if not (period or t_from or t_to):
        return []
    tname = str(version.get('time_field') or '').strip()
    if not tname:
        raise SemanticError(400, 'CONFIG_MISSING_FIELD', '该指标未配置时间字段，不能按时间筛选')
    meta = fields_by_name.get(tname)
    if not meta:
        raise SemanticError(400, 'CONFIG_MISSING_FIELD', '时间字段不在数据集白名单：%s' % tname)
    if not _IDENT_RE.match(tname):
        raise SemanticError(400, 'CONFIG_MISSING_FIELD', '时间字段名不合法：%s' % tname)
    if meta.get('sensitive_level') == 'secret':
        raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED', '时间字段为 secret，不能用于查询')
    yearish = _is_year_field(meta)
    terms = []

    def ge(col, val):
        terms.append(('%s >= %%s' % col, val))

    def lt(col, val):
        terms.append(('%s < %%s' % col, val))

    def le(col, val):
        terms.append(('%s <= %%s' % col, val))

    def eq(col, val):
        terms.append(('%s = %%s' % col, val))

    if period:
        year, start, end = _period_bounds(period)
        if yearish:
            eq(tname, _year_value(meta, year))
        else:
            ge(tname, start.isoformat())
            lt(tname, end.isoformat())
    if t_from:
        if yearish:
            ge(tname, _year_value(meta, _year_of(t_from)))
        else:
            _y, start, _e = _period_bounds(t_from)
            ge(tname, start.isoformat())
    if t_to:
        if yearish:
            le(tname, _year_value(meta, _year_of(t_to)))
        else:
            _y, _s, end = _period_bounds(t_to)
            lt(tname, end.isoformat())
    return terms


def _condition_sql(cond: dict, fields_by_name: dict, params: list):
    field = str(cond.get('field') or '').strip()
    meta = fields_by_name.get(field)
    if not meta:
        raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED',
                            '过滤字段不在数据集白名单：%s' % field)
    if not _IDENT_RE.match(field):
        raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED',
                            '过滤字段名不合法：%s' % field)
    if meta.get('sensitive_level') == 'secret':
        raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED', '字段 %s 为 secret，不能用于过滤' % field)
    op = str(cond.get('op') or '=').strip().lower()
    value = cond.get('value')
    if op in ('=', '!=', '<>', '>', '>=', '<', '<='):
        sql_op = '<>' if op in ('!=', '<>') else op
        params.append(value)
        return '%s %s %%s' % (field, sql_op)
    if op in ('in', 'not_in'):
        vals = list(value) if isinstance(value, (list, tuple)) else [value]
        if not vals:
            raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED', '过滤值列表为空：%s' % field)
        params.extend(vals)
        return '%s %s (%s)' % (field, 'IN' if op == 'in' else 'NOT IN',
                               ', '.join(['%s'] * len(vals)))
    if op == 'between':
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED', 'between 需要两个值：%s' % field)
        params.extend([value[0], value[1]])
        return '(%s BETWEEN %%s AND %%s)' % field
    if op in ('is_null', 'null'):
        return '%s IS NULL' % field
    if op in ('is_not_null', 'not_null'):
        return '%s IS NOT NULL' % field
    raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED', '不支持的过滤操作符：%s' % op)


def _dimension_whitelist(version: dict) -> list[str]:
    out = []
    for item in (version.get('dimensions') or []):
        name = ''
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            for key in ('field', 'source_name', 'name', 'code'):
                if item.get(key):
                    name = str(item[key]).strip()
                    break
        if name and name not in out:
            out.append(name)
    return out


def _norm_dims(raw, version: dict, fields_by_name: dict) -> list[str]:
    if raw is None:
        raw = []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED', 'dims 必须是字段名数组')
    allowed = set(_dimension_whitelist(version))
    out = []
    for item in raw:
        name = str(item or '').strip()
        if not name or name in out:
            continue
        if allowed and name not in allowed:
            raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED',
                                '维度未在指标口径中登记：%s' % name)
        meta = fields_by_name.get(name)
        if not meta:
            raise SemanticError(400, 'CONFIG_MISSING_FIELD', '维度字段不在数据集白名单：%s' % name)
        if not _IDENT_RE.match(name):
            raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED', '维度字段名不合法：%s' % name)
        if meta.get('sensitive_level') == 'secret':
            raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED', '维度字段为 secret：%s' % name)
        if str(meta.get('semantic_role') or '') not in ('dimension', 'key', 'time'):
            raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED',
                                '字段不能作为分组维度：%s（semantic_role=%s）'
                                % (name, meta.get('semantic_role')))
        out.append(name)
    return out


def _request_filters(raw, fields_by_name: dict) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, dict):
        raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED', 'filters 必须是 {字段: 值}')
    out = []
    for key, value in raw.items():
        name = str(key or '').strip()
        if not name:
            continue
        if isinstance(value, dict):
            out.append({'field': name, 'op': str(value.get('op') or '='), 'value': value.get('value')})
        elif value is None:
            out.append({'field': name, 'op': 'is_null'})
        elif isinstance(value, (list, tuple)):
            out.append({'field': name, 'op': 'in', 'value': list(value)})
        else:
            out.append({'field': name, 'op': '=', 'value': value})
    return out


def _version_filters(version: dict) -> list[dict]:
    raw = version.get('filters') or []
    if isinstance(raw, dict):
        return _request_filters(raw, {})
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if isinstance(item, dict) and item.get('field'):
            out.append(item)
    return out


def _default_filters(dataset: dict) -> list[dict]:
    scope = dataset.get('default_scope')
    if not isinstance(scope, dict):
        return []
    raw = scope.get('filters')
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict) and x.get('field')]
    return []


def _alias_for(metric_code: str, dims: list[str]) -> str:
    alias = re.sub(r'[^a-z0-9_]', '_', str(metric_code or '').lower()).strip('_') or 'value'
    if not re.match(r'^[a-z_]', alias):
        alias = 'm_' + alias
    alias = alias[:60]
    if alias in dims:
        alias = alias + '_value'
    return alias


def _org_field(version: dict, dataset: dict, fields_by_name: dict):
    candidates = []
    scope = dataset.get('default_scope')
    if isinstance(scope, dict) and scope.get('org_field'):
        candidates.append(str(scope['org_field']).strip())
    if version.get('org_field'):
        candidates.append(str(version['org_field']).strip())
    candidates.extend(['power_station_id', 'power_company_id', 'company_id', 'station_id'])
    for name in candidates:
        if name and name in fields_by_name and _IDENT_RE.match(name):
            return name
    return ''


def _unit_field(dataset: dict, fields_by_name: dict):
    candidates = []
    scope = dataset.get('default_scope')
    if isinstance(scope, dict) and scope.get('unit_field'):
        candidates.append(str(scope['unit_field']).strip())
    candidates.extend(['county_company_id', 'county_id', 'unit_id'])
    for name in candidates:
        if name and name in fields_by_name and _IDENT_RE.match(name):
            return name
    return ''


# ── 编译执行 ────────────────────────────────────────────────────────────

def _compile_and_run(actor, params: dict, def_row: dict, version: dict, bundle: dict,
                     *, trial: bool):
    ds = bundle['dataset']
    fields = bundle['fields']
    source = bundle['source']
    if not source:
        raise SemanticError(400, 'CONFIG_MISSING_FIELD', '指标引用的数据源不存在或未发布')
    if str(source.get('kind') or '') != 'db' or str(ds.get('kind') or '') not in ('db_table', 'db_view'):
        raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED',
                            '指标聚合查询目前只支持 db_table/db_view 数据集（当前：%s/%s）'
                            % (source.get('kind'), ds.get('kind')))
    fields_by_name = {}
    for f in fields:
        fields_by_name[str(f.get('source_name'))] = f

    decision = office_policy.resolve_data_scope(
        actor, dataset_code=str(ds.get('code')), metric_code=str(def_row.get('code')))
    if not decision.allowed:
        raise SemanticError(403, 'DATA_SCOPE_FORBIDDEN',
                            decision.message or '当前账号无权访问该指标数据范围',
                            detail={'reason': decision.reason})
    spec = decision.row_filter_spec()
    mode = spec.get('mode')

    try:
        ast = parse_formula(str(version.get('formula') or ''))
    except FormulaError as exc:
        raise SemanticError(400, 'BAD_FORMULA', '指标公式不合法：%s' % exc)
    if not _contains_aggregate(ast):
        raise SemanticError(400, 'BAD_FORMULA', '指标公式必须是聚合表达式（sum/count/avg/min/max）')

    fact_code = str(ds.get('code') or '')
    fact_id = str(ds.get('id') or '')

    def resolve_field(identifier: str) -> str:
        raw = str(identifier or '')
        name = raw
        if '.' in raw:
            prefix, _, name = raw.partition('.')
            if prefix not in (fact_code, fact_id):
                raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED',
                                    '公式引用了未登记/不支持的数据集：%s' % prefix)
        meta = fields_by_name.get(name)
        if not meta:
            raise SemanticError(400, 'CONFIG_MISSING_FIELD',
                                '公式字段未在数据集字段白名单中：%s' % name)
        if not _IDENT_RE.match(name):
            raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED',
                                '公式字段名不合法：%s' % name)
        if meta.get('sensitive_level') == 'secret':
            raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED',
                                '字段 %s 为 secret，不能进入指标公式' % name)
        return name

    formula_params: list = []
    try:
        formula_sql = _render_sql(ast, resolve_field, formula_params)
    except FormulaError as exc:
        raise SemanticError(400, 'BAD_FORMULA', '指标公式不合法：%s' % exc)

    dims = _norm_dims(params.get('dims'), version, fields_by_name)
    scope_frags, scope_params = [], []
    if mode == 'all':
        pass
    elif mode == 'org_ids':
        col = _org_field(version, ds, fields_by_name)
        if not col:
            raise SemanticError(400, 'CONFIG_MISSING_FIELD',
                                '数据集未配置供电所字段（scope 需要 org_ids）')
        scope_frags.append('%s IN (%s)' % (col, ', '.join(['%s'] * len(spec['org_ids']))))
        scope_params.extend(spec['org_ids'])
    elif mode == 'unit_ids':
        col = _unit_field(ds, fields_by_name)
        if not col:
            raise SemanticError(400, 'CONFIG_MISSING_FIELD',
                                '数据集未配置县公司字段（scope 需要 unit_ids）')
        scope_frags.append('%s IN (%s)' % (col, ', '.join(['%s'] * len(spec['unit_ids']))))
        scope_params.extend(spec['unit_ids'])
    elif mode == 'custom':
        for cond in spec.get('conditions') or []:
            scope_frags.append(_condition_sql(cond, fields_by_name, scope_params))
    else:
        raise SemanticError(403, 'DATA_SCOPE_FORBIDDEN', '当前账号的数据范围为空')

    default_frags, default_params = [], []
    for cond in _default_filters(ds):
        default_frags.append(_condition_sql(cond, fields_by_name, default_params))
    version_frags, version_params = [], []
    for cond in _version_filters(version):
        version_frags.append(_condition_sql(cond, fields_by_name, version_params))

    request_frags, request_params = [], []
    for cond in _request_filters(params.get('filters'), fields_by_name):
        request_frags.append(_condition_sql(cond, fields_by_name, request_params))

    time_terms = _time_terms(version, params, fields_by_name)
    time_frags, time_params = [], []
    for frag, val in time_terms:
        time_frags.append(frag)
        time_params.append(val)

    # 行数上限
    try:
        policy_limit = int(spec.get('row_limit') or 2000)
    except (TypeError, ValueError):
        policy_limit = 2000
    policy_limit = max(1, min(policy_limit, HARD_ROW_LIMIT))
    req_limit = params.get('limit')
    if req_limit is not None:
        try:
            req_limit = int(req_limit)
        except (TypeError, ValueError):
            raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED', 'limit 必须是整数')
        if req_limit < 1 or req_limit > HARD_ROW_LIMIT:
            raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED',
                                'limit 必须在 1~%d 之间' % HARD_ROW_LIMIT)
        effective = min(req_limit, policy_limit)
    else:
        effective = policy_limit

    table = db_connector.table_ref(ds)
    alias = _alias_for(str(def_row.get('code') or ''), dims)
    select_items = list(dims) + ['%s AS %s' % (formula_sql, alias)]
    sql = 'SELECT %s FROM %s' % (', '.join(select_items), table)
    base_frags = scope_frags + default_frags + version_frags
    base_params = scope_params + default_params + version_params
    all_frags = base_frags + request_frags + time_frags
    all_params = base_params + request_params + time_params
    if all_frags:
        sql += ' WHERE ' + ' AND '.join('(%s)' % f for f in all_frags)
    if dims:
        sql += ' GROUP BY %s ORDER BY %s' % (', '.join(dims), ', '.join(dims))
    fetch_limit = effective + 1
    sql += ' LIMIT %s'
    exec_params = formula_params + all_params + [fetch_limit]
    timeout_ms = _timeout_ms()

    try:
        out = db_connector.execute_readonly(
            source, sql, exec_params, timeout_ms=timeout_ms, max_rows=fetch_limit, guard=True)
    except ConnectorError as exc:
        if exc.code == 'QUERY_TIMEOUT':
            raise SemanticError(408, 'QUERY_TIMEOUT', exc.message)
        if exc.code == 'DATASOURCE_UNAVAILABLE':
            raise SemanticError(503, 'DATASOURCE_UNAVAILABLE', exc.message)
        raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED', exc.message)

    rows = out.get('rows') or []
    if len(rows) > effective:
        raise SemanticError(400, 'CONTROLLED_QUERY_REJECTED',
                            '结果行数超过上限（%d 行），请增加筛选条件或分组维度' % effective)
    cols = list(out.get('columns') or [])
    mask_meta = list(fields) + [{'source_name': alias, 'sensitive_level': 'none',
                                 'mask_rule': 'none'}]
    masks = dict(spec.get('field_masks') or {})
    lower_masks = {str(k).lower(): v for k, v in masks.items()}
    for col in (out.get('columns') or []):
        if col not in masks and str(col).lower() in lower_masks:
            masks[col] = lower_masks[str(col).lower()]
    masked = office_policy.mask_fields(rows, masks=masks, fields=mask_meta)
    rows_out = [{k: _json_value(v) for k, v in row.items()} for row in masked]

    # 数据时间：watermark 字段优先，其次 time_field
    data_time = None
    wm_field = ''
    for f in fields:
        if f.get('watermark') and f.get('sensitive_level') != 'secret':
            wm_field = str(f.get('source_name'))
            break
    if not wm_field:
        tf = str(version.get('time_field') or '').strip()
        if tf and tf in fields_by_name and fields_by_name[tf].get('sensitive_level') != 'secret':
            wm_field = tf
    if wm_field:
        dsql = 'SELECT MAX(%s) AS data_time FROM %s' % (wm_field, table)
        if base_frags:
            dsql += ' WHERE ' + ' AND '.join('(%s)' % f for f in base_frags)
        try:
            dout = db_connector.execute_readonly(
                source, dsql, base_params, timeout_ms=timeout_ms, max_rows=1, guard=True)
            drows = dout.get('rows') or []
            if drows:
                data_time = _json_value(drows[0].get('data_time'))
        except ConnectorError:
            data_time = None

    metric_system = _metric_system(def_row.get('id'))
    dataset_system = _dataset_system(ds.get('id'))
    result = {
        'status': 'ok',
        'run_id': params.get('run_id'),
        'metric': _with_system({
            'code': def_row.get('code'), 'name': def_row.get('name') or '',
            'version_no': version.get('version_no'), 'version_id': version.get('id'),
            'unit': version.get('unit') or '', 'definition': def_row.get('definition') or '',
            'trial': bool(trial),
        }, metric_system),
        'columns': cols, 'rows': rows_out, 'row_count': len(rows_out),
        'source': {
            'datasets': [_with_system({
                'id': ds.get('id'), 'code': ds.get('code'),
                'name': ds.get('name') or '', 'kind': ds.get('kind')}, dataset_system)],
            'data_time': data_time,
            'system': metric_system,
        },
        'scope': {
            'mode': mode, 'scope_kind': decision.scope_kind, 'policy_id': decision.policy_id,
            'row_limit': policy_limit, 'limit': effective,
        },
    }
    _with_system(result, metric_system)
    if params.get('include_sql') and _is_admin_actor(actor):
        result['sql'] = {
            'sql': sql, 'params': [str(p)[:200] for p in exec_params],
            'timeout_ms': timeout_ms, 'table': table,
        }
    return result


def query(actor, params, *, trial: bool = False):
    """受控指标查询。返回 ResultEnvelope；未配置口径返回 status=not_configured。"""
    params = dict(params or {})
    code = str(params.get('metric_code') or '').strip()
    if not code:
        raise SemanticError(400, 'BAD_REQUEST', '缺少 metric_code')
    if trial:
        def_row, version = _live_metric(code, params.get('version_id'))
        if not def_row or not version:
            raise SemanticError(404, 'METRIC_NOT_FOUND', '指标版本不存在：%s' % code)
        if str(version.get('status') or '') not in ('confirmed', 'published'):
            raise SemanticError(409, 'METRIC_NOT_CONFIRMED', '口径版本未确认，不能用于试跑/问数')
    else:
        def_row, version = _snapshot_match_metric(code)
        if not def_row:
            gap_id = _record_gap(actor, params.get('question') or '', 'metric', code,
                                 {'reason': 'not_configured'})
            return _not_configured(code, gap_id)

    fact = _fact_ref(version)
    if not fact:
        raise SemanticError(400, 'CONFIG_MISSING_FIELD', '指标口径未配置来源数据集（source_refs）')
    dataset_id = _resolve_dataset_id(fact)
    if dataset_id is None:
        raise SemanticError(400, 'CONFIG_MISSING_FIELD', '指标引用的数据集不存在')
    bundle, _src = _resolve_dataset(dataset_id, trial=trial)
    if not bundle:
        gap_id = _record_gap(actor, params.get('question') or '', 'dataset', str(dataset_id),
                             {'metric_code': code, 'reason': 'dataset_not_published'})
        raise SemanticError(400, 'CONFIG_MISSING_FIELD', '指标引用的数据集未发布或未启用',
                            detail={'gap_id': gap_id})
    return _compile_and_run(actor, params, def_row, version, bundle, trial=trial)


query_metric = query


def list_metrics(actor) -> list[dict]:
    """当前账号可问的已发布指标（按数据范围过滤）。"""
    out = []
    snap = office_config.current('metrics') or {}
    snap_items = snap.get('metrics') or []
    system_map = _system_item_map('metric', [
        (it.get('def') or {}).get('id') for it in snap_items])
    for item in snap_items:
        d = item.get('def') or {}
        v = item.get('version') or {}
        try:
            bundle = _metric_bundle(v)
            if not bundle:
                continue
            decision = office_policy.resolve_data_scope(
                actor, dataset_code=str(bundle['dataset'].get('code')),
                metric_code=str(d.get('code')))
            if not decision.allowed:
                continue
        except Exception:                               # noqa: BLE001
            continue
        try:
            system = system_map.get(int(d.get('id')))
        except (TypeError, ValueError):
            system = None
        out.append(_with_system({
            'code': d.get('code'), 'name': d.get('name') or '',
            'definition': d.get('definition') or '', 'category': d.get('category') or '',
            'unit': v.get('unit') or '', 'version_no': v.get('version_no'),
            'synonyms': v.get('synonyms') or [], 'owner_login': d.get('owner_login') or '',
        }, system))
    out.sort(key=lambda x: str(x.get('code') or ''))
    return out


def get_metric(actor, code: str) -> dict:
    d, v = _snapshot_match_metric(str(code or '').strip())
    if not d:
        raise SemanticError(404, 'METRIC_NOT_FOUND', '指标不存在或未发布：%s' % code)
    bundle = _metric_bundle(v)
    if not bundle:
        raise SemanticError(400, 'CONFIG_MISSING_FIELD', '指标引用的数据集未发布或未启用')
    decision = office_policy.resolve_data_scope(
        actor, dataset_code=str(bundle['dataset'].get('code')), metric_code=str(d.get('code')))
    if not decision.allowed:
        raise SemanticError(403, 'DATA_SCOPE_FORBIDDEN',
                            decision.message or '当前账号无权访问该指标')
    ds = bundle['dataset']
    metric_system = _metric_system(d.get('id'))
    dataset_system = _dataset_system(ds.get('id'))
    out = {
        'code': d.get('code'), 'name': d.get('name') or '', 'category': d.get('category') or '',
        'definition': d.get('definition') or '', 'owner_login': d.get('owner_login') or '',
        'version': {
            'id': v.get('id'), 'version_no': v.get('version_no'), 'status': v.get('status'),
            'formula': v.get('formula'), 'dimensions': v.get('dimensions') or [],
            'filters': v.get('filters') or [], 'time_field': v.get('time_field') or '',
            'org_field': v.get('org_field') or '', 'unit': v.get('unit') or '',
            'frequency': v.get('frequency') or '', 'synonyms': v.get('synonyms') or [],
            'owner_login': v.get('owner_login') or '',
            'confirmed_by': v.get('confirmed_by') or '',
            'confirmed_at': _json_value(v.get('confirmed_at')),
            'published_by': v.get('published_by') or '',
            'published_at': _json_value(v.get('published_at')),
            'effective_from': _json_value(v.get('effective_from')),
        },
        'dimensions': _dimension_whitelist(v),
        'sources': [_with_system({
            'id': ds.get('id'), 'code': ds.get('code'), 'name': ds.get('name') or '',
            'kind': ds.get('kind')}, dataset_system)],
    }
    return _with_system(out, metric_system)


# ── 验收问题试跑/对账 ───────────────────────────────────────────────────

def _loose(v):
    if isinstance(v, Decimal):
        try:
            return float(v)
        except Exception:                               # noqa: BLE001
            return str(v)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: _loose(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_loose(x) for x in v]
    return v


def _to_decimal(v):
    if isinstance(v, bool):
        return None
    try:
        return Decimal(str(v))
    except Exception:                                   # noqa: BLE001
        return None


def _values_equal(a, b) -> bool:
    da, db_ = _to_decimal(a), _to_decimal(b)
    if da is not None and db_ is not None:
        try:
            return abs(da - db_) <= Decimal('0.000001') * max(Decimal(1), abs(db_))
        except Exception:                               # noqa: BLE001
            return False
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a.keys()) == set(b.keys()) and all(_values_equal(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_values_equal(x, y) for x, y in zip(a, b))
    return a == b


def _rows_equal(actual_rows, want_rows, columns) -> bool:
    if not isinstance(want_rows, list) or not isinstance(actual_rows, list):
        return False
    if len(actual_rows) != len(want_rows):
        return False
    for arow, wrow in zip(actual_rows, want_rows):
        if isinstance(wrow, dict):
            if not isinstance(arow, dict):
                return False
            for key, val in wrow.items():
                if key not in arow or not _values_equal(arow.get(key), val):
                    return False
        elif isinstance(wrow, (list, tuple)):
            vals = [arow.get(c) for c in columns] if isinstance(arow, dict) else arow
            if not _values_equal(vals, list(wrow)):
                return False
        elif not _values_equal(arow, wrow):
            return False
    return True


def _first_value(result: dict):
    rows = result.get('rows') or []
    cols = result.get('columns') or []
    if not rows or not cols:
        return None
    return rows[0].get(cols[-1])


def _sum_last_column(result: dict):
    rows = result.get('rows') or []
    cols = result.get('columns') or []
    if not cols:
        return None
    total = Decimal(0)
    for row in rows:
        d = _to_decimal(row.get(cols[-1]))
        if d is None:
            return None
        total += d
    return total


def _check_one(key: str, want, result: dict) -> dict:
    actual = None
    if key in ('value', 'equals'):
        actual = _first_value(result)
        passed = _values_equal(actual, want)
    elif key == 'row_count':
        actual = int(result.get('row_count') or 0)
        passed = _values_equal(actual, want)
    elif key == 'sum':
        actual = _sum_last_column(result)
        passed = _values_equal(actual, want)
    elif key == 'columns':
        actual = list(result.get('columns') or [])
        passed = _values_equal(actual, want)
    elif key == 'rows':
        actual = _loose(result.get('rows') or [])
        passed = _rows_equal(result.get('rows') or [], want, result.get('columns') or [])
    else:
        return {'key': key, 'expected': want, 'actual': None, 'passed': False,
                'message': '不支持的期望项：%s' % key}
    return {'key': key, 'expected': _loose(want), 'actual': _loose(actual), 'passed': bool(passed)}


def _run_metric_acceptance_question(q_row: dict, actor) -> dict:
    """按验收问题跑指标查询并与 expected 比对；返回 {passed, ok, checks, result}。"""
    expected = q_row.get('expected') or {}
    if not isinstance(expected, dict):
        expected = {}
    query_params = dict(expected.get('query') or {}) if isinstance(expected.get('query'), dict) else {}
    for key in ('metric_code', 'period', 'time_from', 'time_to', 'dims', 'filters', 'limit'):
        if key not in query_params and key in expected:
            query_params[key] = expected[key]
    version_id = expected.get('version_id')
    if version_id is None:
        version_id = query_params.pop('version_id', None)
    metric_code = str(query_params.get('metric_code') or '').strip()
    scope_type = str(q_row.get('scope_type') or '')
    scope_id = q_row.get('scope_id')
    target_version = None

    if not metric_code:
        if scope_type == 'metric' and scope_id:
            d, v = _live_metric_by_id(int(scope_id), version_id)
            if not d:
                return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                        'error': {'code': 'METRIC_NOT_FOUND', 'message': '验收问题关联的指标不存在'}}
            metric_code = str(d.get('code') or '')
            target_version = v
        else:
            return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                    'error': {'code': 'BAD_ACCEPTANCE',
                              'message': '验收问题缺少 metric_code（dataset/rule/tool 试跑不在 DATA-01 范围）'}}
        if not metric_code:
            return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                    'error': {'code': 'METRIC_NOT_FOUND', 'message': '验收问题关联的指标没有编码'}}
        query_params['metric_code'] = metric_code

    snap_def, snap_ver = _snapshot_match_metric(metric_code)
    trial = bool(version_id)
    if not trial:
        if scope_type == 'metric' and target_version is not None:
            trial = snap_def is None or target_version.get('id') != (snap_ver or {}).get('id')
        else:
            trial = snap_def is None
    try:
        if trial:
            if not version_id and target_version is not None:
                query_params['version_id'] = target_version.get('id')
            elif version_id:
                query_params['version_id'] = version_id
            result = query(actor, query_params, trial=True)
        else:
            result = query(actor, query_params)
    except SemanticError as exc:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                'metric_code': metric_code,
                'error': {'status': exc.status, 'code': exc.code, 'message': exc.message}}

    if not isinstance(result, dict) or result.get('status') != 'ok':
        return {'passed': False, 'ok': False, 'expected': expected, 'result': result,
                'metric_code': metric_code,
                'error': {'code': 'METRIC_NOT_CONFIGURED',
                          'message': (result or {}).get('message') or '未配置口径'}}

    checks = expected.get('expect') if isinstance(expected.get('expect'), dict) else None
    if checks is None:
        checks = {k: expected[k] for k in ('value', 'row_count', 'rows', 'sum', 'columns', 'equals')
                  if k in expected}
    if not checks:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': result,
                'metric_code': metric_code,
                'error': {'code': 'BAD_ACCEPTANCE',
                          'message': 'expected 缺少期望值（value/row_count/rows/sum/columns/equals）'}}
    check_rows = [_check_one(str(k), v, result) for k, v in checks.items()]
    return {
        'passed': all(c.get('passed') for c in check_rows), 'ok': True,
        'checks': check_rows, 'expected': _loose(expected), 'result': result,
        'metric_code': metric_code,
    }


# ── 验收问题运行（ADM-02：metric / dataset / rule / tool）──────────────

_ACCEPT_MODULE = {'metric': 'data', 'dataset': 'data', 'rule': 'prescreen', 'tool': 'action'}


def _live_dataset_bundle_for_acceptance(dataset_id=None, code=None):
    if dataset_id is None and code:
        with chat_engine.connect() as conn:
            did = conn.execute(text(
                'SELECT id FROM office.ds_dataset WHERE code = :c ORDER BY id DESC LIMIT 1'),
                {'c': str(code)}).scalar()
        if did is not None:
            dataset_id = int(did)
    if dataset_id is not None:
        bundle = _live_dataset(int(dataset_id), active_only=False)
        if bundle:
            return bundle, 'live'
    da = office_config.current('data_access')
    if da is not None:
        for d in da.get('datasets') or []:
            if (dataset_id is not None and int(d.get('id') or 0) == int(dataset_id)) or \
                    (code and str(d.get('code') or '') == str(code)):
                return _bundle_from_snapshot(da, int(d['id'])), 'snapshot'
    return None, ''


def _live_rule_row(rule_id=None, code=None, version_id=None, version_no=None):
    with chat_engine.connect() as conn:
        if code:
            d = conn.execute(text('SELECT * FROM office.rule_def WHERE code = :c'),
                             {'c': str(code)}).mappings().first()
        elif rule_id is not None:
            d = conn.execute(text('SELECT * FROM office.rule_def WHERE id = :i'),
                             {'i': int(rule_id)}).mappings().first()
        else:
            return None, None
        if not d:
            return None, None
        if version_id is not None:
            v = conn.execute(text(
                'SELECT * FROM office.rule_version WHERE id = :i AND rule_id = :r'),
                {'i': int(version_id), 'r': int(d['id'])}).mappings().first()
        elif version_no is not None:
            v = conn.execute(text(
                'SELECT * FROM office.rule_version WHERE rule_id = :r AND version_no = :n'),
                {'r': int(d['id']), 'n': int(version_no)}).mappings().first()
        else:
            v = conn.execute(text(
                'SELECT * FROM office.rule_version WHERE rule_id = :r '
                'ORDER BY version_no DESC LIMIT 1'), {'r': int(d['id'])}).mappings().first()
    return dict(d), (dict(v) if v else None)


def _live_tool_row(tool_id=None, action_id=None):
    with chat_engine.connect() as conn:
        if action_id:
            row = conn.execute(text('SELECT * FROM office.tool_def WHERE action_id = :a'),
                               {'a': str(action_id)}).mappings().first()
        elif tool_id is not None:
            row = conn.execute(text('SELECT * FROM office.tool_def WHERE id = :i'),
                               {'i': int(tool_id)}).mappings().first()
        else:
            return None
    return dict(row) if row else None


def _check_rule_one(key: str, want, res: dict) -> dict:
    if key == 'hit':
        actual = bool(res.get('hit'))
        passed = _values_equal(actual, want)
    elif key == 'pass':
        actual = not bool(res.get('hit'))
        passed = _values_equal(actual, want)
    elif key in ('value', 'actual'):
        actual = res.get('actual')
        passed = _values_equal(actual, want)
    elif key == 'threshold':
        actual = res.get('threshold')
        passed = _values_equal(actual, want)
    elif key == 'rule_code':
        actual = res.get('rule_code')
        passed = _values_equal(actual, want)
    elif key == 'rule_version':
        actual = res.get('rule_version')
        passed = _values_equal(actual, want)
    elif key in ('findings', 'rule_codes'):
        actual = [res.get('rule_code')] if res.get('hit') else []
        want_list = want if isinstance(want, (list, tuple)) else [want]
        passed = sorted(str(x) for x in actual) == sorted(str(x) for x in want_list)
    else:
        return {'key': key, 'expected': want, 'actual': None, 'passed': False,
                'message': '不支持的期望项：%s' % key}
    return {'key': key, 'expected': _loose(want), 'actual': _loose(actual), 'passed': bool(passed)}


def _check_tool_one(key: str, want, result: dict) -> dict:
    if key == 'registered':
        actual = bool(result.get('registered'))
    elif key in ('params_valid', 'validated'):
        actual = bool(result.get('params_valid'))
    elif key == 'executed':
        actual = bool(result.get('executed'))
    elif key in ('action_id', 'kind', 'risk', 'status', 'need_confirm', 'enabled'):
        actual = result.get(key)
    else:
        return {'key': key, 'expected': want, 'actual': None, 'passed': False,
                'message': '不支持的期望项：%s' % key}
    return {'key': key, 'expected': _loose(want), 'actual': _loose(actual),
            'passed': bool(_values_equal(actual, want))}


def _acceptance_facts(expected: dict, actor):
    from app.office import rules as office_rules

    if expected.get('payload') is not None:
        payload = expected.get('payload')
        if not isinstance(payload, dict):
            return None, {'status': 400, 'code': 'BAD_REQUEST', 'message': 'payload 必须是对象'}
        return dict(payload), None
    if isinstance(expected.get('facts'), dict):
        return dict(expected.get('facts')), None
    oid = expected.get('object_id')
    if oid is not None:
        try:
            return office_rules.load_object_facts(
                actor, str(expected.get('object_type') or ''), oid), None
        except office_rules.RuleEvalError as exc:
            return None, {'status': exc.status, 'code': exc.code, 'message': exc.message}
    return {}, None


def _run_dataset_acceptance(q_row: dict, actor) -> dict:
    from app.office import rules as office_rules

    expected = q_row.get('expected') if isinstance(q_row.get('expected'), dict) else {}
    q = expected.get('query') if isinstance(expected.get('query'), dict) else {}
    code = str(q.get('dataset_code') or expected.get('dataset_code') or '').strip()
    dataset_id = q.get('dataset_id', expected.get('dataset_id'))
    if dataset_id is None and str(q_row.get('scope_type') or '') == 'dataset':
        dataset_id = q_row.get('scope_id')
    if code:
        bundle, mode = _live_dataset_bundle_for_acceptance(code=code)
    elif dataset_id is not None:
        bundle, mode = _live_dataset_bundle_for_acceptance(dataset_id=int(dataset_id))
        if bundle:
            code = str(bundle['dataset'].get('code') or '')
    else:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                'error': {'code': 'BAD_ACCEPTANCE',
                          'message': 'dataset 验收问题缺少 dataset_code/scope_id'}}
    if not bundle:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                'dataset_code': code or None,
                'error': {'code': 'DATASET_NOT_CONFIGURED',
                          'message': '数据集未登记或未启用：%s' % (code or dataset_id)}}
    code = str(bundle['dataset'].get('code') or code)

    checks = expected.get('expect') if isinstance(expected.get('expect'), dict) else None
    if checks is None:
        checks = {k: expected[k] for k in ('value', 'row_count', 'rows', 'sum', 'columns', 'equals')
                  if k in expected}
    if not checks:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                'dataset_code': code,
                'error': {'code': 'BAD_ACCEPTANCE',
                          'message': 'expected 缺少期望值（value/row_count/rows/sum/columns/equals）'}}

    fields = q.get('fields', expected.get('fields'))
    filters = q.get('filters', expected.get('filters'))
    order_by = q.get('order_by', expected.get('order_by'))
    try:
        limit = int(q.get('limit', expected.get('limit', 50)) or 50)
    except (TypeError, ValueError):
        limit = 50
    want_rc = checks.get('row_count')
    if isinstance(want_rc, int) and not isinstance(want_rc, bool):
        limit = max(limit, want_rc + 1)
    limit = max(1, min(limit, HARD_ROW_LIMIT))
    try:
        fetched = office_rules.fetch_dataset_rows(
            actor, code, fields=fields, filters=filters, limit=limit,
            order_by=order_by, bundle=bundle)
    except office_rules.RuleEvalError as exc:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                'dataset_code': code,
                'error': {'status': exc.status, 'code': exc.code, 'message': exc.message}}
    rows = fetched.get('rows') or []
    masked = office_policy.mask_fields(rows, masks=fetched.get('masks') or {},
                                       fields=fetched.get('mask_fields') or [])
    rows_out = [{k: _json_value(v) for k, v in row.items()} for row in masked]
    result = {
        'dataset': {'id': bundle['dataset'].get('id'), 'code': code,
                    'name': bundle['dataset'].get('name') or '',
                    'kind': bundle['dataset'].get('kind')},
        'columns': list(fetched.get('columns') or []),
        'rows': rows_out, 'row_count': len(rows_out),
        'scope': fetched.get('scope') or {},
        'query': {'fields': fields, 'filters': filters, 'order_by': order_by,
                  'limit': limit, 'mode': mode},
    }
    check_rows = [_check_one(str(k), v, result) for k, v in checks.items()]
    return {'passed': all(c.get('passed') for c in check_rows), 'ok': True,
            'checks': check_rows, 'expected': _loose(expected), 'result': result,
            'dataset_code': code}


def _run_rule_acceptance(q_row: dict, actor) -> dict:
    from app.office import rules as office_rules

    expected = q_row.get('expected') if isinstance(q_row.get('expected'), dict) else {}
    q = expected.get('query') if isinstance(expected.get('query'), dict) else {}
    code = str(q.get('rule_code') or expected.get('rule_code') or '').strip()
    rule_id = q.get('rule_id', expected.get('rule_id'))
    if rule_id is None and str(q_row.get('scope_type') or '') == 'rule':
        rule_id = q_row.get('scope_id')
    version_id = q.get('version_id', expected.get('version_id'))
    version_no = q.get('rule_version', expected.get('rule_version'))
    if code:
        def_row, version = _live_rule_row(code=code, version_id=version_id, version_no=version_no)
    elif rule_id is not None:
        def_row, version = _live_rule_row(rule_id=int(rule_id), version_id=version_id,
                                          version_no=version_no)
    else:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                'error': {'code': 'BAD_ACCEPTANCE',
                          'message': 'rule 验收问题缺少 rule_code/scope_id'}}
    if not def_row:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                'rule_code': code or None,
                'error': {'code': 'RULE_NOT_FOUND',
                          'message': '规则不存在：%s' % (code or rule_id)}}
    code = str(def_row.get('code') or code)

    snap = office_config.current('rules') or {}
    snap_item = None
    for item in snap.get('rules') or []:
        d = item.get('def') or {}
        v = item.get('version') or {}
        if str(d.get('code') or '') == code and v:
            snap_item = item
            break
    snap_ver = (snap_item or {}).get('version') or {}
    if not version:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                'rule_code': code,
                'error': {'code': 'RULE_NOT_CONFIGURED',
                          'message': '规则没有可试跑的版本：%s' % code}}
    trial = snap_item is None or int(snap_ver.get('id') or 0) != int(version.get('id') or 0)
    if trial:
        if str(version.get('status') or '') not in ('confirmed', 'published'):
            return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                    'rule_code': code,
                    'error': {'status': 409, 'code': 'RULE_NOT_CONFIRMED',
                              'message': '规则版本未确认，不能用于试跑/预审'}}
        item = {'def': def_row, 'version': version}
    else:
        item = {'def': snap_item.get('def') or def_row, 'version': snap_ver}

    facts, ferr = _acceptance_facts(expected, actor)
    if ferr:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                'rule_code': code, 'error': ferr}
    metric_params = q.get('metric_params', expected.get('metric_params'))
    if not isinstance(metric_params, dict):
        metric_params = {}
    res = office_rules.evaluate_rule(item, actor=actor, facts=facts or {},
                                     metric_params=metric_params)
    rule_meta = {
        'id': def_row.get('id'), 'code': code, 'name': def_row.get('name') or '',
        'kind': def_row.get('kind') or '', 'version_no': version.get('version_no'),
        'version_id': version.get('id'), 'trial': bool(trial),
    }
    result = {
        'rule': rule_meta, 'hit': bool(res.get('hit')), 'pass': not bool(res.get('hit')),
        'actual': res.get('actual'), 'threshold': res.get('threshold'),
        'message': res.get('message') or '', 'finding': res.get('finding'),
        'basis': res.get('basis'), 'evidence': res.get('evidence') or [],
        'findings': [res['finding']] if res.get('finding') else [],
        'facts_used': facts or {},
        'checked_rules': [{
            'rule_code': res.get('rule_code'), 'rule_version': res.get('rule_version'),
            'rule_id': res.get('rule_id'), 'version_id': res.get('version_id'),
            'name': res.get('rule_name'), 'severity': res.get('severity'),
            'hit': bool(res.get('hit')),
            'status': 'error' if res.get('error') else 'checked',
            'error': res.get('error'),
        }],
    }
    if res.get('error'):
        return {'passed': False, 'ok': False, 'expected': expected, 'result': result,
                'rule_code': code, 'error': res.get('error')}
    checks = expected.get('expect') if isinstance(expected.get('expect'), dict) else None
    if checks is None:
        checks = {k: expected[k] for k in ('hit', 'pass', 'value', 'actual', 'threshold',
                                           'rule_code', 'rule_version', 'findings', 'rule_codes')
                  if k in expected}
    if not checks:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': result,
                'rule_code': code,
                'error': {'code': 'BAD_ACCEPTANCE',
                          'message': 'expected 缺少期望值（hit/pass/value/threshold/rule_code/findings）'}}
    check_rows = [_check_rule_one(str(k), v, res) for k, v in checks.items()]
    return {'passed': all(c.get('passed') for c in check_rows), 'ok': True,
            'checks': check_rows, 'expected': _loose(expected), 'result': result,
            'rule_code': code}


def _run_tool_acceptance(q_row: dict, actor) -> dict:
    expected = q_row.get('expected') if isinstance(q_row.get('expected'), dict) else {}
    q = expected.get('query') if isinstance(expected.get('query'), dict) else {}
    action_id = str(q.get('action_id') or expected.get('action_id') or '').strip()
    tool_id = q.get('tool_id', expected.get('tool_id'))
    if tool_id is None and str(q_row.get('scope_type') or '') == 'tool':
        tool_id = q_row.get('scope_id')
    if action_id:
        row = _live_tool_row(action_id=action_id)
    elif tool_id is not None:
        row = _live_tool_row(tool_id=int(tool_id))
    else:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                'error': {'code': 'BAD_ACCEPTANCE',
                          'message': 'tool 验收问题缺少 action_id/scope_id'}}
    if not row:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': None,
                'action_id': action_id or None,
                'error': {'code': 'TOOL_NOT_FOUND',
                          'message': '工具未登记：%s' % (action_id or tool_id)}}
    params = q.get('params', expected.get('params'))
    params = {} if params is None else params
    params_valid = True
    params_errors: list[str] = []
    if not isinstance(params, dict):
        params_valid = False
        params_errors = ['params 必须是 JSON 对象']
    else:
        try:
            from app.actions import executor
            from app.office import tools as office_tools

            executor.validate_params(office_tools._defn_from_row(row), params)
        except Exception as exc:                        # noqa: BLE001 - 参数校验失败如实返回
            params_valid = False
            params_errors = [str(getattr(exc, 'message', '') or str(exc))[:300]]
    result = {
        'registered': True,
        'action_id': row.get('action_id'), 'title': row.get('title') or '',
        'kind': row.get('kind') or '', 'risk': row.get('risk') or '',
        'need_confirm': bool(row.get('need_confirm')),
        'status': row.get('status') or '', 'enabled': bool(row.get('enabled')),
        'params_valid': params_valid, 'params_errors': params_errors,
        'executed': False, 'read_only': str(row.get('kind') or '') == 'read',
        'execute_supported': False,
    }
    execute = q.get('execute', expected.get('execute'))
    if execute:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': result,
                'action_id': row.get('action_id'),
                'error': {'code': 'TOOL_EXECUTION_UNSUPPORTED', 'unsupported': True,
                          'message': '验收试跑只做工具登记与参数校验，不执行工具调用（写工具绝不执行）；'
                                     '只读工具连通性请用 POST /api/office/admin/tools/{id}/test'}}
    checks = expected.get('expect') if isinstance(expected.get('expect'), dict) else None
    if checks is None:
        checks = {k: expected[k] for k in ('registered', 'params_valid', 'validated', 'executed',
                                           'action_id', 'kind', 'risk', 'status', 'need_confirm',
                                           'enabled') if k in expected}
    if not checks:
        return {'passed': False, 'ok': False, 'expected': expected, 'result': result,
                'action_id': row.get('action_id'),
                'error': {'code': 'BAD_ACCEPTANCE',
                          'message': 'expected 缺少期望值（registered/params_valid/kind/risk/status 等）'}}
    check_rows = [_check_tool_one(str(k), v, result) for k, v in checks.items()]
    return {'passed': all(c.get('passed') for c in check_rows), 'ok': True,
            'checks': check_rows, 'expected': _loose(expected), 'result': result,
            'action_id': row.get('action_id')}


def _record_acceptance_run(q_row: dict, actor, scope: str, out: dict, run_id: str,
                           elapsed_ms: int):
    module = _ACCEPT_MODULE.get(scope, 'data')
    expected = q_row.get('expected') if isinstance(q_row.get('expected'), dict) else {}
    inp = {
        'kind': 'acceptance',
        'acceptance_question_id': q_row.get('id'),
        'scope_type': scope,
        'scope_id': q_row.get('scope_id'),
        'question': q_row.get('question') or '',
        'actor_login': str(getattr(actor, 'username', '') or ''),
    }
    for key in ('metric_code', 'dataset_code', 'rule_code', 'action_id'):
        val = out.get(key) if out.get(key) is not None else expected.get(key)
        if val:
            inp[key] = val
    err = out.get('error') if isinstance(out.get('error'), dict) else {}
    status = 'done' if out.get('ok') else 'failed'
    try:
        with chat_engine.begin() as conn:
            mid = conn.execute(text("""
                INSERT INTO office.module_run
                    (run_id, module, input, output, status, error, elapsed_ms)
                VALUES (CAST(:r AS uuid), :m, CAST(:i AS jsonb), CAST(:o AS jsonb),
                        :s, :e, :ms)
                RETURNING id"""), {
                'r': run_id, 'm': module, 'i': _json_block(inp), 'o': _json_block(out),
                's': status, 'e': str(err.get('message') or '')[:2000],
                'ms': int(elapsed_ms),
            }).scalar()
        return int(mid) if mid is not None else None
    except Exception as exc:                            # noqa: BLE001 - 记账失败不影响验收返回
        logger.warning('acceptance module_run insert failed: %s', exc)
        return None


def run_acceptance_question(q_row: dict, actor) -> dict:
    """按验收问题 scope 运行（metric/dataset/rule/tool）并写 module_run 证据。"""
    started = time.perf_counter()
    scope = str(q_row.get('scope_type') or 'metric')
    if scope == 'dataset':
        out = _run_dataset_acceptance(q_row, actor)
    elif scope == 'rule':
        out = _run_rule_acceptance(q_row, actor)
    elif scope == 'tool':
        out = _run_tool_acceptance(q_row, actor)
    else:
        out = _run_metric_acceptance_question(q_row, actor)
    run_id = str(uuid.uuid4())
    elapsed = int((time.perf_counter() - started) * 1000)
    mid = _record_acceptance_run(q_row, actor, scope, out, run_id, elapsed)
    out['scope_type'] = scope
    out['run_id'] = run_id
    out['module_run_id'] = mid
    return out
