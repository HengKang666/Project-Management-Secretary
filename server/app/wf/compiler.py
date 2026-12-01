"""编译：把五段配置翻成一条 SELECT 和一套回填动作。人看的就是这里出来的原文。"""
from __future__ import annotations

from app.wf import meta, spec as spec_mod
from app.wf.expr import Expr, _sql_lit
from app.wf.spec import COND_OPS, source_refs

UNION_COLLATE = 'utf8mb4_general_ci'


def _q(db: str, ident: str) -> str:
    name = str(ident or '')
    if db == meta.FW:
        return '"' + name.replace('"', '""') + '"'
    return '`' + name.replace('`', '``') + '`'


def _coerce(v):
    """条件值：像数字就给数字，其余原样。"""
    if isinstance(v, (int, float, bool)) or v is None:
        return v
    s = str(v).strip()
    if s == '':
        return ''
    try:
        if s.lstrip('-').isdigit():
            return int(s)
        return float(s)
    except ValueError:
        return s


class Sql:
    """带占位符的 SQL 与参数。`text` 与 `params` 成对使用。"""

    def __init__(self, db: str):
        self.db = db
        self.params: list = []
        self.text = ''

    def ph(self, value) -> str:
        self.params.append(_coerce(value))
        return '%s'


def _cond_sql(c: dict, refs: dict, sql: Sql, db: str, col_of=None) -> str:
    ref = str(c.get('ref') or '')
    if col_of is not None:
        col = col_of(ref)
        if col is None:
            raise ValueError('条件里的 %s 找不到对应的列或结果名' % ref)
    else:
        target = refs.get(ref)
        if target is None:
            raise ValueError('条件里的 %s 不是已选的列' % ref)
        col = '%s.%s' % (_q(db, target[0]), _q(db, target[1]))
    op = str(c.get('op') or '')
    val = c.get('value')
    if op == 'isnull':
        return '(%s IS NULL)' % col
    if op == 'notnull':
        return '(%s IS NOT NULL)' % col
    if op == 'eq':
        return '(%s = %s)' % (col, sql.ph(val))
    if op == 'ne':
        return '(%s <> %s)' % (col, sql.ph(val))
    if op == 'gt':
        return '(%s > %s)' % (col, sql.ph(val))
    if op == 'ge':
        return '(%s >= %s)' % (col, sql.ph(val))
    if op == 'lt':
        return '(%s < %s)' % (col, sql.ph(val))
    if op == 'le':
        return '(%s <= %s)' % (col, sql.ph(val))
    if op in ('in', 'notin'):
        vals = val if isinstance(val, list) else [x.strip() for x in str(val or '').split(',') if x.strip()]
        if not vals:
            return '(1=0)' if op == 'in' else '(1=1)'
        holes = ', '.join(sql.ph(v) for v in vals)
        kw = 'IN' if op == 'in' else 'NOT IN'
        return '(%s %s (%s))' % (col, kw, holes)
    if op == 'contains':
        return '(%s LIKE %s)' % (col, sql.ph('%' + str(val or '') + '%'))
    if op == 'starts':
        return '(%s LIKE %s)' % (col, sql.ph(str(val or '') + '%'))
    if op == 'ends':
        return '(%s LIKE %s)' % (col, sql.ph('%' + str(val or '')))
    raise ValueError('不认识的运算 %s' % op)


def _filter_sql(flt: dict, refs: dict, sql: Sql, db: str, col_of=None) -> str:
    items = (flt or {}).get('items') or []
    if not items:
        return ''
    chunks = []
    for it in items:
        if str(it.get('kind') or 'cond') == 'group':
            inner = _filter_sql(it, refs, sql, db, col_of)
            if inner:
                chunks.append('(' + inner + ')')
            continue
        chunks.append(_cond_sql(it, refs, sql, db, col_of))
    joiner = ' OR ' if str((flt or {}).get('op') or 'AND').upper() == 'OR' else ' AND '
    return joiner.join(chunks)


def _single_select(spec: dict) -> dict:
    """返回 {db, tables, sql, params, columns}；columns 是行里的键名（别名__列）。"""
    src = spec.get('source') or {}
    db = str(src.get('db') or meta.BIZ)
    sql = Sql(db)
    refs = source_refs(spec)

    select_parts: list[str] = []
    columns: list[str] = []
    for t in src.get('tables') or []:
        alias = str(t.get('alias'))
        for c in t.get('columns') or []:
            key = '%s__%s' % (alias, c)
            columns.append(key)
            select_parts.append('%s.%s AS %s' % (_q(db, alias), _q(db, c), _q(db, key)))

    first = (src.get('tables') or [{}])[0]
    frm = '%s %s' % (_q(db, str(first.get('table'))), _q(db, str(first.get('alias'))))

    for j in src.get('joins') or []:
        left = str(j.get('left') or '').split('.', 1)
        right = str(j.get('right') or '').split('.', 1)
        if len(left) != 2 or len(right) != 2:
            raise ValueError('关联条件写法不对：%s = %s' % (j.get('left'), j.get('right')))
        right_alias = right[0]
        tinfo = next((x for x in src.get('tables') or [] if str(x.get('alias')) == right_alias), None)
        if tinfo is None:
            raise ValueError('关联里用到的别名 %s 不在来源表里' % right_alias)
        kind = 'LEFT JOIN' if str(j.get('type') or 'inner') == 'left' else 'INNER JOIN'
        frm += ' %s %s %s ON %s.%s = %s.%s' % (
            kind, _q(db, str(tinfo.get('table'))), _q(db, right_alias),
            _q(db, left[0]), _q(db, left[1]), _q(db, right[0]), _q(db, right[1]))

    where = _filter_sql(src.get('filter') or {}, refs, sql, db)
    body = 'SELECT %s\nFROM %s' % (',\n       '.join(select_parts), frm)
    if where:
        body += '\nWHERE ' + where
    limit = int(src.get('limit') or 200000)
    body += '\nLIMIT %d' % max(1, min(limit, 500000))
    sql.text = body
    return {'db': db, 'sql': sql.text, 'params': sql.params, 'columns': columns}


def _step_resolve(steps: list[dict], idx: int, db: str):
    """这一步的「名字 → SQL 文本」：来源列直接给，算出来的列把式子再展开一遍。"""
    step = steps[idx]
    calc = step.get('calc') or {}
    refs = spec_mod.step_refs(steps, idx)
    grain = {str(g.get('name')): str(g.get('ref'))
             for g in (calc.get('grain') or []) if g.get('name')}
    fields = {str(f.get('name')): str(f.get('expr'))
              for f in (calc.get('fields') or []) if f.get('name')}
    stack: list[str] = []

    def resolve(key: str):
        # 顺序和 Python 那边一致：先认这一步算出来的名字，再认来源列。
        if key in grain:
            return resolve(grain[key])
        if key in fields:
            if key in stack:
                raise ValueError('算式绕回来了：%s' % key)
            stack.append(key)
            try:
                return Expr(fields[key]).to_sql(resolve)
            finally:
                stack.pop()
        if key in refs:
            alias, col = refs[key]
            return '%s.%s' % (_q(db, alias), _q(db, col))
        return None

    return resolve


def _having_col(calc: dict, db: str, resolve):
    """分组后筛选只能写结果名：按别名引用，MySQL 才认（裸列在 HAVING 里会被判成未分组列）。"""
    names = {str(g.get('name')) for g in (calc.get('grain') or []) if g.get('name')}
    names |= {str(f.get('name')) for f in (calc.get('fields') or []) if f.get('name')}

    def col_of(key: str):
        if key in names:
            return _q(db, key)
        return resolve(key)

    return col_of


def _step_select(steps: list[dict], idx: int, sql: Sql) -> str:
    """第 idx 步编成一条 SELECT。分组列写进 SELECT 与 GROUP BY，计算列翻成 SQL。"""
    step = steps[idx]
    src = step.get('source') or {}
    calc = step.get('calc') or {}
    db = str(src.get('db') or meta.BIZ)
    refs = spec_mod.step_refs(steps, idx)
    resolve = _step_resolve(steps, idx, db)

    parts: list[str] = []
    groups: list[str] = []
    for g in calc.get('grain') or []:
        name = str(g.get('name') or '')
        ref = str(g.get('ref') or '')
        if not ref and 'value' in g:
            # 固定值的分组列：像视图里的 'station' AS level 那样，直接写常量，不参与分组。
            parts.append('%s AS %s' % (_sql_lit(g.get('value')), _q(db, name)))
            continue
        if ref not in refs:
            raise ValueError('分组列 %s 指向的 %s 不是这一步能引用的列' % (name, ref))
        alias, col = refs[ref]
        expr = '%s.%s' % (_q(db, alias), _q(db, col))
        parts.append('%s AS %s' % (expr, _q(db, name)))
        groups.append(expr)
    for f in calc.get('fields') or []:
        name = str(f.get('name') or '')
        parts.append('%s AS %s' % (Expr(str(f.get('expr') or '')).to_sql(resolve), _q(db, name)))
    if not parts:
        raise ValueError('这一步没有分组列也没有计算列')

    ups = [str(x) for x in (src.get('from') or []) if str(x).strip()]
    tables = src.get('tables') or []
    if ups:
        if len(ups) > 1:
            head = steps[_step_index(steps, ups[0])]
            cols = [str(c) for c in spec_mod.step_names(head)]
            # 几支的文字列排序规则可能不同，按清单统一，否则 UNION 会报 collation 混用。
            forced = [str(c) for c in (src.get('collate') or [])]
            picked = []
            for c in cols:
                if c in forced:
                    picked.append('%s COLLATE %s AS %s'
                                  % (_q(db, c), UNION_COLLATE, _q(db, c)))
                else:
                    picked.append(_q(db, c))
            branch = '\n  UNION ALL '.join(
                'SELECT %s FROM %s' % (', '.join(picked), _q(db, u)) for u in ups)
            frm = '(\n  %s\n) AS %s' % (branch, _q(db, spec_mod.UNION_ALIAS))
        else:
            frm = _q(db, ups[0])
    elif tables:
        first = tables[0]
        frm = '%s %s' % (_q(db, str(first.get('table'))), _q(db, str(first.get('alias'))))
    else:
        raise ValueError('这一步没有来源')

    earlier = {str(s.get('name')) for s in steps[:idx]}
    for j in src.get('joins') or []:
        left = str(j.get('left') or '').split('.', 1)
        right = str(j.get('right') or '').split('.', 1)
        if len(left) != 2 or len(right) != 2:
            raise ValueError('关联条件写法不对：%s = %s' % (j.get('left'), j.get('right')))
        kind = 'LEFT JOIN' if str(j.get('type') or 'inner') == 'left' else 'INNER JOIN'
        if right[0] in earlier:
            target = _q(db, right[0])
        else:
            tinfo = next((x for x in tables if str(x.get('alias')) == right[0]), None)
            if tinfo is None:
                raise ValueError('关联里用到的 %s 既不是前面的步骤也不是已选的表' % right[0])
            target = '%s %s' % (_q(db, str(tinfo.get('table'))), _q(db, right[0]))
        lhs = '%s.%s' % (_q(db, left[0]), _q(db, left[1]))
        rhs = '%s.%s' % (_q(db, right[0]), _q(db, right[1]))
        collate = str(j.get('collate') or '').strip()
        if collate:
            lhs = '%s COLLATE %s' % (lhs, collate)
            rhs = '%s COLLATE %s' % (rhs, collate)
        frm += ' %s %s ON %s = %s' % (kind, target, lhs, rhs)

    where = _filter_sql(src.get('filter') or {}, refs, sql, db)
    body = 'SELECT %s\nFROM %s' % (',\n       '.join(parts), frm)
    if where:
        body += '\nWHERE ' + where
    if groups:
        body += '\nGROUP BY ' + ', '.join(groups)
    having = _filter_sql(calc.get('having') or {}, refs, sql, db, _having_col(calc, db, resolve))
    if having:
        body += '\nHAVING ' + having
    if not ups:
        limit = int(src.get('limit') or 200000)
        body += '\nLIMIT %d' % max(1, min(limit, 500000))
    return body


def _step_index(steps: list[dict], name: str) -> int:
    for i, s in enumerate(steps):
        if str(s.get('name') or '') == name:
            return i
    raise ValueError('没有这一步：%s' % name)


def _multi_select(spec: dict) -> dict:
    """多步：前面的步骤都编成 WITH 里的一段，最后一步就是主查询。"""
    steps = spec_mod.steps_of(spec)
    db = str((steps[0].get('source') or {}).get('db') or meta.BIZ)
    sql = Sql(db)
    ctes = []
    for idx in range(len(steps) - 1):
        name = str(steps[idx].get('name') or '')
        if not name:
            raise ValueError('第 %d 步没起名字' % (idx + 1))
        ctes.append('%s AS (\n%s\n)' % (_q(db, name), _step_select(steps, idx, sql)))
    body = _step_select(steps, len(steps) - 1, sql)
    text = ('WITH ' + ',\n'.join(ctes) + '\n' + body) if ctes else body
    sql.text = text
    return {'db': db, 'sql': sql.text, 'params': sql.params,
            'columns': [str(c) for c in spec_mod.step_names(steps[-1])]}


def build_select(spec: dict) -> dict:
    if spec_mod.is_multi(spec):
        return _multi_select(spec)
    return _single_select(spec)


def write_plan(spec: dict) -> dict:
    """回填动作：目标表、写哪些列、按什么键匹配。"""
    w = spec.get('write') or {}
    db = str(w.get('db') or meta.BIZ)
    return {
        'db': db,
        'table': str(w.get('table') or ''),
        'mode': str(w.get('mode') or 'update'),
        'key': [{'target': str(k.get('target') or ''), 'from': str(k.get('from') or '')}
                for k in (w.get('key') or [])],
        'map': [dict(m) for m in (w.get('map') or [])],
        'miss': str(w.get('miss') or 'keep'),
    }


def pick(row: dict, name: str):
    """取一个值：先认计算结果里的名字，再认本轮取到的列。"""
    if name in row:
        return row.get(name)
    src = row.get('__src__') or {}
    return src.get(name)


def build_update(plan: dict, row: dict) -> tuple[str, list]:
    """按一行结果拼一条 UPDATE。"""
    db = plan['db']
    sets, params = [], []
    for m in plan['map']:
        sets.append('%s = %%s' % _q(db, m.get('target')))
        params.append(_map_value(m, row))
    where, wparams = [], []
    for k in plan['key']:
        where.append('%s = %%s' % _q(db, k['target']))
        wparams.append(pick(row, k['from']))
    sql = 'UPDATE %s SET %s WHERE %s' % (_q(db, plan['table']), ', '.join(sets), ' AND '.join(where))
    return sql, params + wparams


def build_insert(plan: dict, row: dict) -> tuple[str, list]:
    db = plan['db']
    cols, holes, params = [], [], []
    for k in plan['key']:
        cols.append(_q(db, k['target']))
        holes.append('%s')
        params.append(pick(row, k['from']))
    for m in plan['map']:
        if m.get('target') in [k['target'] for k in plan['key']]:
            continue
        cols.append(_q(db, m.get('target')))
        holes.append('%s')
        params.append(_map_value(m, row))
    sql = 'INSERT INTO %s (%s) VALUES (%s)' % (_q(db, plan['table']), ', '.join(cols), ', '.join(holes))
    return sql, params


def _map_value(m: dict, row: dict):
    if 'from' in m and m.get('from'):
        return pick(row, str(m.get('from')))
    return m.get('value')


def preview_write(plan: dict) -> str:
    """回填语句的样子（给前端看，不执行）。"""
    db = plan['db']
    t = _q(db, plan['table'])
    sets = ', '.join('%s = ?' % _q(db, m.get('target')) for m in plan['map'])
    where = ' AND '.join('%s = ?' % _q(db, k['target']) for k in plan['key'])
    head = 'UPDATE %s SET %s WHERE %s;' % (t, sets or '—', where or '—')
    if plan['mode'] in ('insert', 'upsert'):
        cols = ', '.join(_q(db, k['target']) for k in plan['key'] +
                         [m for m in plan['map'] if m.get('target') not in [k['target'] for k in plan['key']]])
        head += '\n-- 没有对应行时：INSERT INTO %s (%s) VALUES (...);' % (t, cols)
    return head


def compile_all(spec: dict) -> dict:
    sel = build_select(spec)
    plan = write_plan(spec)
    return {
        'select': {'sql': sel['sql'], 'params': sel['params'], 'db': sel['db']},
        'select_preview': _preview(sel['sql'], sel['params']),
        'write': plan,
        'write_preview': preview_write(plan),
    }


def _preview(sql_text: str, params: list) -> str:
    parts = sql_text.split('%s')
    if len(parts) == 1:
        return sql_text
    buf = [parts[0]]
    for idx, seg in enumerate(parts[1:]):
        v = params[idx] if idx < len(params) else None
        if isinstance(v, str):
            buf.append("'" + v.replace("'", "''") + "'")
        elif v is None:
            buf.append('NULL')
        else:
            buf.append(repr(v))
        buf.append(seg)
    return ''.join(buf)


__all__ = ['build_select', 'write_plan', 'build_update', 'build_insert',
           'preview_write', 'compile_all', 'COND_OPS']
