"""文档结构：五段定死，少一段不存、多一个槽不认；保存时逐槽校验。

单步形状（没有 steps 时就是这一份）：
{
  "source": {"db":"biz","tables":[{"table","alias","columns":[]}],
             "joins":[{"left","right","type"}], "filter":{...}, "limit":200000},
  "calc":   {"grain":[{"name","ref"}], "fields":[{"name","expr"}],
             "row_policy":"latest|sum|max|min|first", "order_ref":""},
  "judge":  {"rules":[{"when":[...],"op":"AND","then":{"hit":true,"tier":""}}],
             "default":{"hit":false,"tier":""}},
  "write":  {"db":"biz","table":"","mode":"update|upsert|insert",
             "key":[{"target","from"}], "map":[{"target","from"|"value"}], "miss":"keep|clear|expire"},
  "note":   ""
}

多步在这上面加一个 steps：一步一段 source + calc，下游用步骤名引用上游结果。
{
  "steps": [
    {"name": "项目基准", "source": {...}, "calc": {...}},
    {"name": "取三月值", "source": {"from": ["项目基准"], "joins": [...]}, "calc": {...}}
  ],
  "judge": {...}, "write": {...}
}

步骤的 source 多两个键：
  "from": ["上游步骤名"],  填了就只从步骤取数，不能再写 tables
  "union": true            多个 from 时表示把几支 union all 拼起来，列名与列数必须一致
步骤的 calc 多一个键：
  "having": {"op":"AND","items":[...]}   分组算完之后再筛，可以引用这一step算出来的名字
"""
from __future__ import annotations

from typing import Any

from app.wf import meta
from app.wf.expr import AGG_FUNCS, Expr, ExprError

COND_OPS = {
    'isnull': '为空', 'notnull': '不为空', 'eq': '等于', 'ne': '不等于',
    'gt': '大于', 'ge': '大于等于', 'lt': '小于', 'le': '小于等于',
    'in': '属于', 'notin': '不属于', 'contains': '包含', 'starts': '开头是', 'ends': '结尾是',
}
RESERVED = ('hit', 'tier')
UNION_ALIAS = 'u'


def _src_blank() -> dict:
    return {'db': meta.BIZ, 'tables': [], 'joins': [],
            'filter': {'op': 'AND', 'items': []}, 'limit': 200000}


def _calc_blank() -> dict:
    return {'grain': [], 'fields': [], 'row_policy': 'first', 'order_ref': '',
            'having': {'op': 'AND', 'items': []}}


def blank_step() -> dict:
    return {'name': '', 'source': _src_blank(), 'calc': _calc_blank()}


def blank() -> dict:
    return {
        'source': _src_blank(),
        'calc': _calc_blank(),
        'judge': {'rules': [], 'default': {'hit': False, 'tier': ''}},
        'write': {'db': meta.BIZ, 'table': '', 'mode': 'update',
                  'key': [], 'map': [], 'miss': 'keep'},
        'steps': [],
        'note': '',
    }


def steps_of(spec: dict) -> list[dict]:
    """有效步骤。写了 steps 就用它；没写就把 source + calc 当成唯一的一步。"""
    raw = spec.get('steps')
    steps = [s for s in (raw if isinstance(raw, list) else []) if isinstance(s, dict)]
    if steps:
        return steps
    return [{'name': '', 'source': spec.get('source') or {}, 'calc': spec.get('calc') or {}}]


def is_multi(spec: dict) -> bool:
    return bool([s for s in (spec.get('steps') if isinstance(spec.get('steps'), list) else [])
                 if isinstance(s, dict)])


# ── 引用解析 ────────────────────────────────────────────────────────────
def _table_refs(src: dict) -> dict[str, tuple[str, str]]:
    """能引用的来源列：`别名.列` 一定可以，`列` 在不重名时也可以。"""
    out: dict[str, tuple[str, str]] = {}
    plain: dict[str, list[str]] = {}
    for t in (src or {}).get('tables', []) or []:
        alias = str(t.get('alias') or '')
        for c in t.get('columns') or []:
            out['%s.%s' % (alias, c)] = (alias, c)
            plain.setdefault(c, []).append(alias)
    for c, aliases in plain.items():
        if len(aliases) == 1 and c not in out:
            out[c] = (aliases[0], c)
    return out


def source_refs(spec: dict) -> dict[str, tuple[str, str]]:
    return _table_refs(spec.get('source') or {})


def step_names(step: dict) -> list[str]:
    """这一步算出来的名字：分组列 + 计算列（不含 hit / tier）。"""
    names: list[str] = []
    calc = (step or {}).get('calc') or {}
    for g in calc.get('grain', []) or []:
        n = str(g.get('name') or '').strip()
        if n and n not in names:
            names.append(n)
    for f in calc.get('fields', []) or []:
        n = str(f.get('name') or '').strip()
        if n and n not in names and n not in RESERVED:
            names.append(n)
    return names


def step_refs(steps: list[dict], idx: int) -> dict[str, tuple[str, str]]:
    """第 idx 步能引用哪些列：上游步骤的列、被关联的表的列、被关联步骤的列。

    一步的 FROM 只有一个：要么是第一个上游步骤，要么是第一张表；其余的都靠 joins 带进来。
    多支合并时拼完只有一个表，别名固定是 u。
    """
    step = steps[idx]
    src = step.get('source') or {}
    ups = [str(x) for x in (src.get('from') or []) if str(x).strip()]
    by_name = {str(s.get('name') or ''): s for s in steps[:idx]}

    pairs: list[tuple[str, str]] = []
    if len(ups) > 1:
        first = by_name.get(ups[0])
        for c in (step_names(first) if first else []):
            pairs.append((UNION_ALIAS, c))
    elif len(ups) == 1:
        up = by_name.get(ups[0])
        for c in (step_names(up) if up else []):
            pairs.append((ups[0], c))

    for t in (src.get('tables') or []):
        alias = str(t.get('alias') or '')
        if not alias:
            continue
        for c in (t.get('columns') or []):
            pairs.append((alias, str(c)))

    for j in _dicts(src.get('joins')):
        right = str(j.get('right') or '').split('.', 1)
        if len(right) == 2 and right[0] in by_name and right[0] not in ups:
            for c in step_names(by_name[right[0]]):
                pairs.append((right[0], c))

    out: dict[str, tuple[str, str]] = {}
    plain: dict[str, list[str]] = {}
    for alias, c in pairs:
        out['%s.%s' % (alias, c)] = (alias, c)
        plain.setdefault(c, []).append(alias)
    for c, aliases in plain.items():
        if len(set(aliases)) == 1 and c not in out:
            out[c] = (aliases[0], c)
    return out


def result_names(spec: dict, index: int | None = None) -> list[str]:
    """计算结果里能引用的名字：最后一步（或指定步）的分组列 + 计算列 + hit / tier。"""
    steps = steps_of(spec)
    idx = (len(steps) - 1) if index is None else index
    return step_names(steps[idx]) + list(RESERVED)


def allowed_names(spec: dict) -> set[str]:
    """判断与回填能引用的名字：最后一步的结果 + 这一步取到的列。"""
    steps = steps_of(spec)
    return set(step_names(steps[-1])) | set(RESERVED) | set(step_refs(steps, len(steps) - 1).keys())


def last_source_refs(spec: dict) -> dict[str, tuple[str, str]]:
    steps = steps_of(spec)
    return step_refs(steps, len(steps) - 1)


# ── 校验 ────────────────────────────────────────────────────────────────
def _err(section: str, slot: str, message: str) -> dict:
    return {'section': section, 'slot': slot, 'message': message}


def _dicts(v) -> list[dict]:
    """列表里只认对象。模型或前端塞进一句话时不炸，交给后面的校验报出来。"""
    return [x for x in (v if isinstance(v, list) else []) if isinstance(x, dict)]


def _check_filter(items, refs, allowed, errors, section='source', slot='filter', label='筛选条件'):
    for it in _dicts(items):
        kind = str(it.get('kind') or 'cond')
        if kind == 'group':
            if str(it.get('op') or 'AND').upper() not in ('AND', 'OR'):
                errors.append(_err(section, slot, '条件组只能用 AND 或 OR'))
            _check_filter(it.get('items') or [], refs, allowed, errors, section, slot, label)
            continue
        ref = str(it.get('ref') or '')
        op = str(it.get('op') or '')
        if not ref:
            errors.append(_err(section, slot, '有一条%s没选列' % label))
        elif ref not in allowed:
            errors.append(_err(section, slot, '%s里的 %s 不是这一步能引用的名字' % (label, ref)))
        if op not in COND_OPS:
            errors.append(_err(section, slot, '运算 %s 不认识' % op))


def _validate_step(steps: list[dict], idx: int, errors: list[dict]) -> None:
    step = steps[idx]
    src = step.get('source') or {}
    calc = step.get('calc') or {}
    tag = ('第 %d 步' % (idx + 1)) if len(steps) > 1 else ''

    ups = [str(x) for x in (src.get('from') or []) if str(x).strip()]
    tables = _dicts(src.get('tables'))

    if not ups and not tables:
        errors.append(_err('source', 'tables', (tag + '：' if tag else '') + '至少要选一张来源表'))

    known_steps = {str(s.get('name') or ''): i for i, s in enumerate(steps[:idx])}
    for u in ups:
        if u not in known_steps:
            errors.append(_err('source', 'from', (tag + '：' if tag else '')
                               + 'from 里的 %s 不是前面步骤的名字' % u))
    if len(ups) > 1:
        heads = [step_names(steps[known_steps[u]]) for u in ups if u in known_steps]
        if heads and any(h != heads[0] for h in heads[1:]):
            errors.append(_err('source', 'from', (tag + '：' if tag else '')
                               + '合并的几支列名与列数必须一致：%s'
                               % ' / '.join('[%s]' % '、'.join(h) for h in heads)))

    db = str(src.get('db') or meta.BIZ)
    aliases: dict[str, dict] = {}
    for t in tables:
        table = str(t.get('table') or '')
        alias = str(t.get('alias') or '').strip()
        if not table:
            errors.append(_err('source', 'tables', (tag + '：' if tag else '') + '有一张来源表没选表名'))
            continue
        if not alias:
            errors.append(_err('source', 'tables', (tag + '：' if tag else '')
                               + '表 %s 没起别名' % table))
            continue
        if alias in aliases:
            errors.append(_err('source', 'tables', (tag + '：' if tag else '') + '别名 %s 重复' % alias))
            continue
        if alias in known_steps:
            errors.append(_err('source', 'tables', (tag + '：' if tag else '')
                               + '别名 %s 和前面的步骤名撞了，换一个' % alias))
            continue
        info = meta.get_table(db, table)
        if info is None:
            errors.append(_err('source', 'tables', (tag + '：' if tag else '')
                               + '元数据里没有表 %s' % table))
            continue
        cols = t.get('columns') or []
        if not cols:
            errors.append(_err('source', 'tables', (tag + '：' if tag else '')
                               + '表 %s 一列都没选' % table))
        known = {c['name'] for c in info['columns']}
        for c in cols:
            if str(c) not in known:
                errors.append(_err('source', 'tables', (tag + '：' if tag else '')
                                   + '表 %s 没有列 %s' % (table, c)))
        aliases[alias] = {'table': table, 'columns': [str(c) for c in cols]}

    refs = step_refs(steps, idx)

    for j in _dicts(src.get('joins')):
        left, right = str(j.get('left') or ''), str(j.get('right') or '')
        for side in (left, right):
            if side and side not in refs:
                errors.append(_err('source', 'joins', (tag + '：' if tag else '')
                                   + '关联条件里的 %s 不是这一步能引用的列' % side))
        if left and right and left.split('.')[0] == right.split('.')[0]:
            errors.append(_err('source', 'joins', (tag + '：' if tag else '')
                               + '关联两边不能是同一张表'))
        if str(j.get('type') or 'inner') not in ('inner', 'left'):
            errors.append(_err('source', 'joins', (tag + '：' if tag else '')
                               + '关联方式只能是内连或左连'))

    _check_filter((src.get('filter') or {}).get('items'), refs, set(refs), errors)

    seen: list[str] = []
    for g in _dicts(calc.get('grain')):
        name = str(g.get('name') or '').strip()
        ref = str(g.get('ref') or '').strip()
        const = 'value' in g
        if not name:
            errors.append(_err('calc', 'grain', (tag + '：' if tag else '') + '分组列没起名字'))
            continue
        if name in RESERVED:
            errors.append(_err('calc', 'grain', (tag + '：' if tag else '') + '%s 是保留名，换一个' % name))
        if name in seen:
            errors.append(_err('calc', 'grain', (tag + '：' if tag else '') + '名字 %s 重复' % name))
        if name in known_steps:
            errors.append(_err('calc', 'grain', (tag + '：' if tag else '')
                               + '%s 和步骤名撞了，换一个' % name))
        seen.append(name)
        if const and ref:
            errors.append(_err('calc', 'grain', (tag + '：' if tag else '')
                               + '分组列 %s 只能二选一：取一列，或者填一个固定值' % name))
        elif const:
            continue
        elif not ref:
            errors.append(_err('calc', 'grain', (tag + '：' if tag else '')
                               + '分组列 %s 没写取哪一列' % name))
        elif ref not in refs:
            errors.append(_err('calc', 'grain', (tag + '：' if tag else '')
                               + '分组列 %s 指向的 %s 不是这一步能引用的列' % (name, ref)))

    for f in _dicts(calc.get('fields')):
        name = str(f.get('name') or '').strip()
        text = str(f.get('expr') or '').strip()
        if not name:
            errors.append(_err('calc', 'fields', (tag + '：' if tag else '') + '有一个计算列没起名字'))
            continue
        if name in RESERVED:
            errors.append(_err('calc', 'fields', (tag + '：' if tag else '') + '%s 是保留名，换一个' % name))
        if name in seen:
            errors.append(_err('calc', 'fields', (tag + '：' if tag else '') + '名字 %s 重复' % name))
        if name in known_steps:
            errors.append(_err('calc', 'fields', (tag + '：' if tag else '')
                               + '%s 和步骤名撞了，换一个' % name))
        usable = set(refs) | set(seen)
        seen.append(name)
        try:
            ex = Expr(text)
        except ExprError as exc:
            errors.append(_err('calc', 'fields', (tag + '：' if tag else '')
                               + '%s 的式子写不通：%s' % (name, exc)))
            continue
        for n in ex.names:
            if n not in usable:
                errors.append(_err('calc', 'fields', (tag + '：' if tag else '')
                                   + '%s 的式子引用了 %s，它既不是这一步的列，也不是前面算出来的列'
                                   % (name, n)))

    if not calc.get('grain'):
        errors.append(_err('calc', 'grain', (tag + '：' if tag else '')
                           + '至少要选一个分组列（一行代表什么）'))
    if str(calc.get('row_policy') or 'first') not in ('first', 'latest', 'sum', 'max', 'min'):
        errors.append(_err('calc', 'row_policy', (tag + '：' if tag else '') + '同键多行的取法不认识'))

    having = calc.get('having') or {}
    if _dicts(having.get('items')):
        ok = set(seen) | set(refs)
        _check_filter(having.get('items'), refs, ok, errors, 'calc', 'having', '分组后筛选条件')


def validate(spec: dict) -> list[dict]:
    errors: list[dict] = []
    spec = spec or {}
    steps = steps_of(spec)

    if len(steps) > 1:
        names: list[str] = []
        for i, s in enumerate(steps):
            n = str(s.get('name') or '').strip()
            if not n:
                errors.append(_err('steps', 'name', '第 %d 步没起名字，下游要按名字引用' % (i + 1)))
                continue
            if n in names:
                errors.append(_err('steps', 'name', '步骤名 %s 重复' % n))
            names.append(n)
        dbs = {str((s.get('source') or {}).get('db') or meta.BIZ) for s in steps}
        if len(dbs) > 1:
            errors.append(_err('steps', 'db', '几步跨了不同的库（%s），一条 SQL 跑不了'
                               % '、'.join(sorted(dbs))))

    for idx in range(len(steps)):
        _validate_step(steps, idx, errors)

    judge = spec.get('judge') or {}
    write = spec.get('write') or {}
    allowed = list(allowed_names(spec))

    for idx, rule in enumerate(_dicts(judge.get('rules')), 1):
        when = _dicts(rule.get('when'))
        if not when:
            errors.append(_err('judge', 'rules', '第 %d 条没有条件' % idx))
        for cond in when:
            ref = str(cond.get('ref') or '')
            op = str(cond.get('op') or '')
            if ref not in allowed:
                errors.append(_err('judge', 'rules',
                                   '第 %d 条的条件列 %s 既不是计算结果也不是已选的列' % (idx, ref)))
            if op not in COND_OPS:
                errors.append(_err('judge', 'rules', '第 %d 条的运算 %s 不认识' % (idx, op)))
        then = rule.get('then') or {}
        if not isinstance(then.get('hit'), bool):
            errors.append(_err('judge', 'rules', '第 %d 条没写命中还是不命中' % idx))
    if not (judge.get('rules') or []):
        errors.append(_err('judge', 'rules', '至少要有一条判断规则'))

    wtable = str(write.get('table') or '')
    wdb = str(write.get('db') or meta.BIZ)
    if not wtable:
        errors.append(_err('write', 'table', '还没选回填到哪张表'))
    else:
        info = meta.get_table(wdb, wtable)
        if info is None:
            errors.append(_err('write', 'table', '元数据里没有表 %s' % wtable))
        else:
            known = {c['name'] for c in info['columns']}
            key = _dicts(write.get('key'))
            if not key:
                errors.append(_err('write', 'key', '没设匹配键'))
            for k in key:
                if str(k.get('target') or '') not in known:
                    errors.append(_err('write', 'key', '目标表没有列 %s' % k.get('target')))
                if str(k.get('from') or '') not in allowed:
                    errors.append(_err('write', 'key', '匹配键取值的 %s 既不是计算结果也不是已选的列'
                                       % k.get('from')))
            uniques = [set(u) for u in (info.get('uniques') or [])]
            if info.get('primary'):
                uniques.append(set(info['primary']))
            key_cols = {str(k.get('target') or '') for k in key if k.get('target')}
            if uniques and not any(u <= key_cols for u in uniques):
                errors.append(_err('write', 'key', '匹配键没盖住 %s 的唯一键，更新会写错行' % wtable))
            if not _dicts(write.get('map')):
                errors.append(_err('write', 'map', '没有一列要回填'))
            for m in _dicts(write.get('map')):
                tgt = str(m.get('target') or '')
                if tgt not in known:
                    errors.append(_err('write', 'map', '目标表没有列 %s' % tgt))
                if 'from' in m and str(m.get('from') or '') not in allowed:
                    errors.append(_err('write', 'map', '列 %s 取值的 %s 既不是计算结果也不是已选的列'
                                       % (tgt, m.get('from'))))
                if 'from' not in m and 'value' not in m:
                    errors.append(_err('write', 'map', '列 %s 没写取哪个值' % tgt))
    if str(write.get('mode') or 'update') not in ('update', 'upsert', 'insert'):
        errors.append(_err('write', 'mode', '写模式不认识'))
    if str(write.get('miss') or 'keep') != 'keep':
        errors.append(_err('write', 'miss', '本期只支持「本轮没算到的行保留不动」'))
    return errors


def _norm_section(given, base: dict) -> dict:
    merged = dict(base)
    if isinstance(given, dict):
        merged.update(given)
    return merged


def normalize(spec: dict) -> dict:
    """把前端可能少传的槽补成默认值，多传的键丢掉。"""
    base = blank()
    spec = spec or {}
    out: dict[str, Any] = {}
    for sec in ('source', 'calc', 'judge', 'write'):
        out[sec] = _norm_section(spec.get(sec), base[sec])
    out['source'].setdefault('filter', {'op': 'AND', 'items': []})
    out['source'].setdefault('tables', [])
    out['source'].setdefault('joins', [])
    out['calc'].setdefault('grain', [])
    out['calc'].setdefault('fields', [])
    out['calc'].setdefault('having', {'op': 'AND', 'items': []})
    out['judge'].setdefault('rules', [])
    out['judge'].setdefault('default', {'hit': False, 'tier': ''})
    out['write'].setdefault('key', [])
    out['write'].setdefault('map', [])
    out['note'] = str(spec.get('note') or '')

    steps = []
    for s in _dicts(spec.get('steps')):
        one = {'name': str(s.get('name') or '')}
        one['source'] = _norm_section(s.get('source'), _src_blank())
        one['source'].setdefault('tables', [])
        one['source'].setdefault('joins', [])
        one['source'].setdefault('filter', {'op': 'AND', 'items': []})
        one['calc'] = _norm_section(s.get('calc'), _calc_blank())
        one['calc'].setdefault('grain', [])
        one['calc'].setdefault('fields', [])
        one['calc'].setdefault('having', {'op': 'AND', 'items': []})
        steps.append(one)
    out['steps'] = steps
    # 多步时不再用顶层 source / calc 跑，但保留原文，方便页面与文档两边对得上。
    return out


def uses_aggregate(spec: dict) -> bool:
    steps = steps_of(spec)
    for f in _dicts((steps[-1].get('calc') or {}).get('fields')):
        try:
            if Expr(str(f.get('expr') or '')).aggregated:
                return True
        except ExprError:
            continue
    return False


__all__ = ['blank', 'blank_step', 'validate', 'normalize', 'source_refs', 'result_names',
           'uses_aggregate', 'COND_OPS', 'RESERVED', 'AGG_FUNCS',
           'steps_of', 'is_multi', 'step_names', 'step_refs', 'allowed_names',
           'last_source_refs', 'UNION_ALIAS']
