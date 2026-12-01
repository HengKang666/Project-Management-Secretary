"""文档 ↔ 五段：人只写文档，模型把文档翻成五段配置。

两件事在这里：
- `render_doc`：五段 → 中文文档。确定性的，用来给已有工作流反写一份起点，也是新建时的骨架。
- `doc_to_spec`：文档 → 五段。先让模型从表清单里挑表，再给这几张表的完整列生成配置；
  不过校验就把错误回给模型再改一轮，最多两轮，剩下的问题原样报回去。
"""
from __future__ import annotations

import ast
import json
import re
from typing import Callable

from app.wf import meta, spec as spec_mod
from app.wf.expr import FUNCS, Expr, ExprError
from app.wf.spec import COND_OPS

SECTION_LABEL = {'source': '取数', 'calc': '计算', 'judge': '判断', 'write': '回填'}

TEMPLATE = """## 取数

从哪张表取、取哪些列，以及关联和排除条件。

## 计算

一行代表什么（分组列），每个结果怎么算。

## 判断

满足什么条件算命中，档位是什么。

## 回填

写到哪张表，按什么键对上，回填哪几列。

## 备注

口径上的例外、坑、为什么这么定。
"""


# ── 五段 → 文档（中文描述，不是公式）────────────────────────────────────
_CMP_WORD = {
    'Eq': '等于', 'NotEq': '不等于', 'Lt': '小于', 'LtE': '小于等于',
    'Gt': '大于', 'GtE': '大于等于', 'In': '属于', 'NotIn': '不属于',
}


def _short(text: str) -> str:
    """列注释常常一长串（「决算颜色：绿/黄/橙/红」「投产时间（ERP）（口径）」），
    称呼只取最前面那一段，够认人就行。"""
    t = str(text or '').strip()
    for sep in ('（', '(', '：', ':', '，', ',', '；', ';'):
        i = t.find(sep)
        if i > 0:
            t = t[:i].strip()
    return t


def _col_label(db: str, table: str, col: str) -> str:
    """列的中文称呼：优先列注释，没注释才用列名。"""
    info = meta.get_table(db, table) or {}
    for c in info.get('columns') or []:
        if c['name'] == col:
            return _short(c.get('comment') or '') or col
    return col


def _labels(spec: dict) -> dict[str, str]:
    """`别名.列` 与裸列名 → 中文称呼。两个列注释一样时退回列名，免得说不清。"""
    rows: list[tuple[str, str, str]] = []
    for st in spec_mod.steps_of(spec):
        src = (st.get('source') or {})
        db = str(src.get('db') or meta.BIZ)
        for t in src.get('tables') or []:
            alias = str(t.get('alias') or '')
            for c in t.get('columns') or []:
                rows.append(('%s.%s' % (alias, c), str(c),
                             _col_label(db, str(t.get('table') or ''), str(c))))
    counts: dict[str, int] = {}
    for _ref, _plain, text in rows:
        counts[text] = counts.get(text, 0) + 1
    out: dict[str, str] = {}
    for ref, plain, text in rows:
        text = text if counts.get(text, 0) == 1 else '%s（%s）' % (text, plain)
        out[ref] = text
        out.setdefault(plain, text)
    return out


def _prose(node, names: dict[str, str]) -> str:
    """一条式子 → 一句中文。看不懂就抛 ExprError，由调用方退回原文。"""
    if isinstance(node, ast.Constant):
        v = node.value
        if isinstance(v, bool):
            return '是' if v else '不是'
        if isinstance(v, str):
            return '「%s」' % v
        return str(v)
    if isinstance(node, ast.Name):
        return names.get(node.id, node.id)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return names.get('%s.%s' % (node.value.id, node.attr), node.attr)
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.USub):
            return '负的' + _prose(node.operand, names)
        if isinstance(node.op, ast.Not):
            return '不满足「%s」' % _prose(node.operand, names)
        raise ExprError('看不懂的符号')
    if isinstance(node, ast.BinOp):
        left, right = _prose(node.left, names), _prose(node.right, names)
        word = {ast.Add: '加', ast.Sub: '减', ast.Mult: '乘', ast.Div: '除以',
                ast.Mod: '除以 %s 的余数' % right}.get(type(node.op))
        if word is None:
            raise ExprError('看不懂的四则运算')
        if isinstance(node.op, ast.Mod):
            return '%s 除以 %s 的余数' % (left, right)
        return '%s %s %s' % (left, word, right)
    if isinstance(node, ast.BoolOp):
        joiner = ' 并且 ' if isinstance(node.op, ast.And) else ' 或者 '
        return joiner.join(_prose(v, names) for v in node.values)
    if isinstance(node, ast.Compare):
        parts, left = [], node.left
        for op, right in zip(node.ops, node.comparators):
            word = _CMP_WORD.get(type(op).__name__)
            if word is None:
                raise ExprError('看不懂的比较')
            parts.append('%s %s %s' % (_prose(left, names), word, _prose(right, names)))
            left = right
        return '，而且 '.join(parts)
    if isinstance(node, ast.List):
        return '、'.join(_prose(x, names) for x in node.elts)
    if isinstance(node, ast.IfExp):
        return '%s 就 %s，否则 %s' % (_prose(node.test, names), _prose(node.body, names),
                                     _prose(node.orelse, names))
    if isinstance(node, ast.Call):
        return _call_prose(node, names)
    raise ExprError('看不懂这种写法')


def _call_prose(node, names: dict[str, str]) -> str:
    name = str(getattr(node.func, 'id', ''))
    a = [_prose(x, names) for x in node.args]
    a = a + [''] * (4 - len(a))
    if name == 'today':
        return '今天'
    if name == 'now':
        return '现在'
    if name == 'datediff':
        return '%s 到 %s 相差的天数' % (a[0], a[1]) if node.args[1:] else '%s 到今天的天数' % a[0]
    if name == 'round':
        return ('%s 保留 %s 位小数' % (a[0], a[1])) if node.args[1:] else ('%s 四舍五入取整' % a[0])
    if name == 'abs':
        return '%s 的绝对值' % a[0]
    if name == 'int':
        return '%s 取整数部分' % a[0]
    if name == 'num':
        return a[0]
    if name == 'len':
        return '「%s」的长度' % a[0]
    if name in ('coalesce', 'ifnull'):
        parts = [x for x in a if x]
        return '，没有就用 '.join(parts)
    if name == 'upper':
        return '%s 转成大写' % a[0]
    if name == 'lower':
        return '%s 转成小写' % a[0]
    if name == 'concat':
        return '把 %s 拼成一串' % '、'.join(x for x in a if x)
    if name == 'substr':
        return ('%s 从第 %s 个字起取 %s 个字' % (a[0], a[1], a[2])) if node.args[2:] else \
            ('%s 从第 %s 个字起往后取' % (a[0], a[1]))
    if name == 'isnull':
        return '%s 为空' % a[0]
    agg = {'sum': '合计', 'avg': '平均', 'count': '条数', 'countd': '去重条数'}.get(name)
    if agg and len(node.args) == 1:
        return '%s 的%s' % (a[0], agg)
    if name in ('min', 'max'):
        part = '最小值' if name == 'min' else '最大值'
        return ('%s 的%s' % (a[0], part)) if len(node.args) == 1 else \
            ('%s、%s 里较%s的' % (a[0], a[1], '小' if name == 'min' else '大'))
    raise ExprError('没有这个函数：%s' % name)


def _chain(node) -> tuple[list[tuple], object] | None:
    """分情况写法：把 if 链拆成（条件, 结果）若干条 + 兜底。"""
    if not isinstance(node, ast.IfExp):
        return None
    rows, cur = [], node
    while isinstance(cur, ast.IfExp):
        rows.append((cur.test, cur.body))
        cur = cur.orelse
    return rows, cur


def _sum_conds(node) -> list | None:
    """`(甲==1)+(乙==1)+(丙==1)` 这种：满足几项就记几分，翻成人话。"""
    if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Add):
        return None
    out: list = []
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.Add):
            stack.extend([cur.right, cur.left])
        elif isinstance(cur, ast.Compare):
            out.append(cur)
        else:
            return None
    return out if len(out) > 1 else None

def _field_lines(name: str, expr_text: str, names: dict[str, str]) -> list[str]:
    try:
        tree = Expr(expr_text).tree
    except ExprError:
        return ['- %s：算不出来，原式是 %s' % (name, expr_text)]
    sums = _sum_conds(tree)
    if sums:
        try:
            parts = [_prose(s, names) for s in sums]
        except ExprError:
            parts = []
        if parts:
            return ['- %s = 下面几条里满足几条就算几：%s。'
                    % (name, '；'.join('%d) %s' % (i, p) for i, p in enumerate(parts, 1)))]
    chain = _chain(tree)
    if chain:
        rows, fallback = chain
        out = ['- %s 分这几种情况：' % name]
        try:
            for cond, val in rows:
                out.append('    %s → %s' % (_prose(cond, names), _prose(val, names)))
            out.append('    其它情况 → %s' % _prose(fallback, names))
        except ExprError:
            return ['- %s = %s' % (name, expr_text)]
        return out
    try:
        return ['- %s = %s' % (name, _prose(tree, names))]
    except ExprError:
        return ['- %s = %s' % (name, expr_text)]


def _cond_prose(cond: dict, names: dict[str, str]) -> str:
    ref = str(cond.get('ref') or '')
    ref = names.get(ref, ref)
    op = str(cond.get('op') or '')
    if op in ('isnull', 'notnull'):
        return '%s %s' % (ref, COND_OPS[op])
    value = cond.get('value')
    if op in ('in', 'notin'):
        vals = value if isinstance(value, list) else [x.strip() for x in str(value or '').split(',') if x.strip()]
        text = '、'.join(str(x) for x in vals)
        return '%s %s %s' % (ref, COND_OPS.get(op, op), text)
    return '%s %s %s' % (ref, COND_OPS.get(op, op), value if value is not None else '空')


def _filter_prose(flt: dict, names: dict[str, str]) -> str:
    parts = []
    for it in (flt or {}).get('items') or []:
        if str(it.get('kind') or 'cond') == 'group':
            inner = _filter_prose(it, names)
            if inner:
                parts.append('（%s）' % inner)
            continue
        parts.append(_cond_prose(it, names))
    joiner = '，或者 ' if str((flt or {}).get('op') or 'AND').upper() == 'OR' else '，并且 '
    return joiner.join(parts)


def _source_lines(src: dict, sdb: str, names: dict[str, str], blank_hint: bool = False) -> list[str]:
    out: list[str] = []
    db_label = meta.DB_LABEL.get(sdb, sdb)
    tables = src.get('tables') or []
    if not tables and blank_hint:
        out.append('（还没选来源表）')
    for t in tables:
        table = str(t.get('table') or '？')
        info = meta.get_table(sdb, table) or {}
        title = (info.get('comment') or '').strip() or table
        cols = '、'.join(names.get('%s.%s' % (t.get('alias'), c), str(c))
                        for c in (t.get('columns') or []))
        out.append('从%s的「%s」（%s）里取这些：%s。'
                   % (db_label, title, table, cols or '（还没选列）'))
    for j in src.get('joins') or []:
        kind = {'left': '左连', 'inner': '内连'}.get(str(j.get('type') or 'inner'), '内连')
        left = names.get(str(j.get('left') or ''), str(j.get('left') or '？'))
        right = names.get(str(j.get('right') or ''), str(j.get('right') or '？'))
        out.append('和其它表关联（%s）：%s 等于 %s。' % (kind, left, right))
    flt = _filter_prose(src.get('filter') or {}, names)
    if flt:
        out.append('不算这样的行：%s。' % flt)
    if tables:
        out.append('最多取 %d 行。' % int(src.get('limit') or 200000))
    return out


def _calc_lines(calc: dict, names: dict[str, str]) -> list[str]:
    out: list[str] = []
    grain = calc.get('grain') or []
    fields = calc.get('fields') or []
    if grain:
        keys = '、'.join(names.get(str(g.get('ref') or ''), str(g.get('name') or '？')) for g in grain)
        out.append('按 %s 分组，一个对象一行。' % keys)
    if fields:
        out.append('算这些：')
        for f in fields:
            out += _field_lines(str(f.get('name') or '？'), str(f.get('expr') or ''), names)
    policy = str(calc.get('row_policy') or 'first')
    if policy != 'first':
        name = {'latest': '最新的一行', 'max': '这一项最大的那一行',
                'min': '这一项最小的那一行'}.get(policy, policy)
        order = names.get(str(calc.get('order_ref') or ''), str(calc.get('order_ref') or '？（没指定列）'))
        out.append('同一个对象有多行时，取%s（按 %s 判断）。' % (name, order))
    keep = _filter_prose(calc.get('having') or {}, names)
    if keep:
        out.append('算完之后只留下满足这些的行：%s。' % keep)
    if not (grain or fields):
        out.append('（还没定分组与计算列）')
    return out


def render_doc(spec: dict) -> str:
    """把五段配置写成一份中文描述：列用列注释称呼，算式翻成话。"""
    spec = spec_mod.normalize(spec or {})
    judge = spec.get('judge') or {}
    write = spec.get('write') or {}
    names = _labels(spec)
    out: list[str] = []

    if spec_mod.is_multi(spec):
        for i, st in enumerate(spec_mod.steps_of(spec), 1):
            src = st.get('source') or {}
            sdb = str(src.get('db') or meta.BIZ)
            out += ['## 第 %d 步 %s' % (i, str(st.get('name') or '（没起名字）')), '',
                    '### 取数', '']
            ups = [str(x) for x in (src.get('from') or []) if str(x).strip()]
            if ups:
                out.append('接着「%s」的结果往下算。' % '」「'.join(ups))
            out += _source_lines(src, sdb, names)
            out += ['', '### 计算', '']
            out += _calc_lines(st.get('calc') or {}, names)
            out.append('')
    else:
        src = spec.get('source') or {}
        sdb = str(src.get('db') or meta.BIZ)
        out += ['## 取数', '']
        out += _source_lines(src, sdb, names, blank_hint=True)
        out += ['', '## 计算', '']
        out += _calc_lines(spec.get('calc') or {}, names)

    out += ['', '## 判断', '']
    rules = judge.get('rules') or []
    for i, r in enumerate(rules, 1):
        joiner = '，或者 ' if str(r.get('op') or 'AND').upper() == 'OR' else '，并且 '
        when = joiner.join(_cond_prose(c, names) for c in (r.get('when') or [])) or '（没有条件）'
        then = r.get('then') or {}
        tail = '命中' if then.get('hit') else '不命中'
        if then.get('tier'):
            tail += '，档位 %s' % then.get('tier')
        out.append('第 %d 条：%s → %s。' % (i, when, tail))
    if not rules:
        out.append('（还没有判断规则）')
    d = judge.get('default') or {}
    tail = '命中' if d.get('hit') else '不命中'
    if d.get('tier'):
        tail += '，档位 %s' % d.get('tier')
    out.append('都不满足时：%s。' % tail)

    out += ['', '## 回填', '']
    wtable = str(write.get('table') or '')
    wdb = str(write.get('db') or meta.BIZ)
    mode = {'update': '只更新已有的行', 'upsert': '有就更新、没有就插入',
            'insert': '只插入新行'}.get(str(write.get('mode') or 'update'),
                                      str(write.get('mode') or ''))
    if wtable:
        info = meta.get_table(wdb, wtable) or {}
        title = (info.get('comment') or '').strip() or wtable
        out.append('写到%s的「%s」（%s），%s。'
                   % (meta.DB_LABEL.get(wdb, wdb), title, wtable, mode))
        key = write.get('key') or []
        if key:
            parts = []
            for k in key:
                tgt = _col_label(wdb, wtable, str(k.get('target') or ''))
                src_name = str(k.get('from') or '')
                parts.append(tgt if tgt == src_name else '%s（取 %s）' % (tgt, src_name))
            out.append('按 %s 对上。' % '，'.join(parts))
        mp = write.get('map') or []
        if mp:
            parts = []
            for m in mp:
                tgt = _col_label(wdb, wtable, str(m.get('target') or ''))
                if m.get('from'):
                    parts.append('%s 填 %s' % (tgt, m.get('from')))
                else:
                    parts.append('%s 填固定值 %s' % (tgt, m.get('value')))
            out.append('回填这些：%s。' % '，'.join(parts))
        out.append('这一轮没算到的行保留原值不动。')
    else:
        out.append('（还没选目标表）')

    out += ['', '## 备注', '', str(spec.get('note') or '').strip() or '（无）']
    return '\n'.join(out)


# ── 文档 → 五段 ─────────────────────────────────────────────────────────
SYS = (
    '你是把中文文档翻成工作流配置的译员。只输出 JSON，不加解释、不加代码块标记。'
    '只能用我给的表名与列名，一个字母都不要改；推断不出来的槽位留空，不要编。'
)

def _complete_via_provider(system: str, user: str, json_mode: bool = True) -> str:
    from app.providers import Message, get_providers

    llm = get_providers().llm
    return llm.chat(
        [Message(role='system', content=system), Message(role='user', content=user)],
        temperature=0.0, json_mode=json_mode,
    )


def _table_catalog() -> tuple[str, dict[str, str]]:
    """给模型看的表清单：`业务库 名字 — 注释`；同时返回 名字 → 库 的索引。"""
    lines: list[str] = []
    index: dict[str, str] = {}
    for db in (meta.BIZ, meta.FW):
        label = meta.DB_LABEL.get(db, db)
        for t in meta.list_tables(db):
            name = t['name']
            index.setdefault(name, db)
            comment = (t.get('comment') or '').strip()
            lines.append('%s %s%s' % (label, name, (' — ' + comment) if comment else ''))
    return '\n'.join(lines), index


def _pick_tables(doc: str, complete: Callable[..., str]) -> list[tuple[str, str]]:
    catalog, index = _table_catalog()
    ask = (
        '下面是我们库里所有可用的表（一行一张）：\n\n' + catalog
        + '\n\n这是要把数据写进库里的工作流文档：\n\n' + doc
        + '\n\n这份文档要读哪几张表？写成 JSON：{"tables":["表名","表名"]}。'
        + '只写上面清单里出现过的表名；文档里没提到表就按意思挑最接近的。'
    )
    raw = complete(SYS, ask, json_mode=True)
    picked: list[tuple[str, str]] = []
    for name in _as_list(_load_json(raw).get('tables')):
        db = index.get(str(name))
        if db is None:
            continue
        if (str(name), db) not in picked:
            picked.append((str(name), db))
    return picked


def _spec_prompt(doc: str, picked: list[tuple[str, str]]) -> str:
    blocks: list[str] = []
    for name, db in picked:
        info = meta.get_table(db, name) or {}
        cols = []
        for c in info.get('columns') or []:
            tail = c.get('comment') or ''
            cols.append('%s(%s%s)' % (c['name'], c.get('type') or '?', (',' + tail) if tail else ''))
        key = meta.recommend_key(info) if info else []
        blocks.append('【%s.%s】%s\n  唯一键：%s\n  %s' % (
            meta.DB_LABEL.get(db, db), name, (info.get('comment') or '').strip() or '',
            '、'.join(key) or '（没有唯一键）', '、'.join(cols)))
    return (
        '可用的表与列（这是全部，只能用这里的名字）：\n\n' + '\n\n'.join(blocks)
        + '\n\n' + _spec_rules()
        + '\n\n要翻成配置的文档：\n\n' + doc
        + '\n\n只输出这一份 JSON（六个键都要有，没有内容的给空数组或空串）：\n'
        + json.dumps(dict(spec_mod.blank(), _unmapped=[]), ensure_ascii=False, indent=1)
    )


SHAPES = {
    'steps': '{"name":"项目基准","source":{"tables":[...]},"calc":{"grain":[...],"fields":[...]}}',
    'source.tables': '{"table":"t_xxx","alias":"t1","columns":["列1","列2"]}',
    'source.joins': '{"left":"t1.列","right":"t2.列","type":"left"}',
    'source.filter': '{"ref":"t1.列","op":"eq","value":"值"}',
    'calc.grain': '{"name":"项目编码","ref":"t1.project_code"}',
    'calc.fields': '{"name":"Df","expr":"datediff(t1.final_due_date, today())"}',
    'judge.rules': '{"when":[{"ref":"严重度","op":"eq","value":"红"}],"op":"AND",'
                   '"then":{"hit":true,"tier":"high"}}',
    'write.key': '{"target":"project_code","from":"项目编码"}',
    'write.map': '{"target":"final_color","from":"决算颜色"}',
}


def _spec_rules() -> str:
    ops = '、'.join('%s=%s' % (k, v) for k, v in COND_OPS.items())
    funcs = '、'.join(sorted(FUNCS))
    return (
        '填写规则：\n'
        '1. source.tables：每张表给 table / alias（t1、t2 这样）/ columns（只写要用的列）。\n'
        '2. source.joins：关联写 left="t1.列"、right="t2.列"、type 取 inner 或 left。\n'
        '3. source.filter.items：条件写 ref（"t1.列"）、op、value；不重名时 ref 也可以只写列名。'
        'op 取值：' + ops + '。\n'
        '4. calc.grain：一行代表什么，name 是结果里的名字，ref 是取的列。\n'
        '5. calc.fields：name 是结果名，expr 是算式。算式语法：只能引用已选的列（写 别名.列）、'
        '分组名、前面算出的列名；支持数字、字符串、+ - * / %、比较、and/or/not、'
        '"A if 条件 else B"；函数只有这些：' + funcs + '。例子：datediff(t1.due_date, today()) 、'
        '"红" if P <= 25 else "绿" 。\n'
        '6. calc.row_policy：同一个对象有多行时取哪行，first / latest / max / min，配合 order_ref 写列。\n'
        '7. judge.rules：按顺序匹配，第一条成立的算数。when 里的 ref 可以写计算结果名，也可以写 别名.列。'
        'then.hit 为 true 表示命中，then.tier 是档位文字（没有就空串）。judge.default 是都不满足时的结论。\n'
        '8. write：table 是目标表，mode 取 update（只更新已有行）/ upsert / insert；'
        'key 是匹配键（target 目标列、from 取哪个结果名）；map 是要回填的列'
        '（target 目标列，from 取哪个结果名，或者写 value 填固定值）；miss 一律填 keep。\n'
        '9. note：把文档里口径上的例外、坑原样抄进来。\n'
        '10. 文档里没提到的槽位不要自己发明；文档写不清的地方按最直白的意思填。\n'
        '11. 再加一个键 "_unmapped"：文档里写到的表名、列名，在上面清单里找不到对应的，'
        '把文档里的原话一项项列成数组；全都对得上就给空数组。\n'
        '12. 文档里分了「第 1 步 / 第 2 步」时，把 steps 写成数组，每项 '
        '{"name":"步骤名","source":{...},"calc":{...}}，source 与 calc 的写法同上；'
        '没分步骤时 steps 给空数组，用顶层 source / calc。\n'
        '13. 下游步骤接着上游算：source 里写 "from":["上一步的步骤名"]；写了 from 就不用再写 tables。'
        '关联上游的列写 步骤名.结果名。\n'
        '14. 一步合并几支：source 写 "from":["甲","乙","丙"]，几支的列名与列数必须一样；'
        '合并之后引用列写 列名 就行。\n'
        '15. 判断与回填只写一份，引用的名字来自最后一步的结果。\n\n'
        '每一项照这个结构写（键名一个都不能改）：\n'
        '- steps 一项：' + SHAPES['steps'] + '\n'
        '- source.tables 一项：' + SHAPES['source.tables'] + '\n'
        '- source.joins 一项：' + SHAPES['source.joins'] + '\n'
        '- source.filter.items 一项：' + SHAPES['source.filter'] + '\n'
        '- calc.grain 一项：' + SHAPES['calc.grain'] + '\n'
        '- calc.fields 一项：' + SHAPES['calc.fields'] + '\n'
        '- judge.rules 一条：' + SHAPES['judge.rules'] + '\n'
        '- judge.default：{"hit":false,"tier":""}\n'
        '- write.key 一项：' + SHAPES['write.key'] + '\n'
        '- write.map 一项：' + SHAPES['write.map'] + '；填固定值时写 {"target":"列","value":"固定值"}\n'
    )


def _load_json(raw: str) -> dict:
    text = str(raw or '').strip()
    if text.startswith('```'):
        text = re.sub(r'^```[a-zA-Z]*\s*', '', text)
        text = re.sub(r'```\s*$', '', text).strip()
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise BriefError('模型没按格式回答（不是 JSON）：%s' % str(exc)[:120]) from exc
    if not isinstance(data, dict):
        raise BriefError('模型回答的不是一份配置（是 %s）' % type(data).__name__)
    return data


def _as_list(v) -> list:
    return v if isinstance(v, list) else []


def _bool(v) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    return str(v).strip().lower() in ('true', '1', 'yes', '是', '命中')


def _conds(v) -> list[dict]:
    """条件列表：模型偶尔会把一条条件写成一句话，那种留不下来，丢掉交给下一轮修。"""
    out = []
    for c in _as_list(v):
        if not isinstance(c, dict):
            continue
        if str(c.get('kind') or 'cond') == 'group':
            c['items'] = _conds(c.get('items'))
        out.append(c)
    return out


def _tidy_src_calc(holder: dict) -> None:
    if not isinstance(holder.get('source'), dict):
        holder['source'] = {}
    if not isinstance(holder.get('calc'), dict):
        holder['calc'] = {}
    src, calc = holder['source'], holder['calc']

    src['tables'] = [t for t in _as_list(src.get('tables')) if isinstance(t, dict)]
    for t in src['tables']:
        t['columns'] = [str(c) for c in _as_list(t.get('columns'))
                        if isinstance(c, (str, int, float))]
    src['joins'] = [j for j in _as_list(src.get('joins')) if isinstance(j, dict)]
    if not isinstance(src.get('filter'), dict):
        src['filter'] = {'op': 'AND', 'items': []}
    src['filter']['items'] = _conds(src['filter'].get('items'))
    src['from'] = [str(x) for x in _as_list(src.get('from')) if str(x).strip()]

    calc['grain'] = [g for g in _as_list(calc.get('grain')) if isinstance(g, dict)]
    calc['fields'] = [f for f in _as_list(calc.get('fields')) if isinstance(f, dict)]
    if not isinstance(calc.get('having'), dict):
        calc['having'] = {'op': 'AND', 'items': []}
    calc['having']['items'] = _conds(calc['having'].get('items'))


def _tidy(data: dict) -> dict:
    """模型给的答案先摆正：该是对象的不是对象就丢掉，布尔写成字符串就认回来。"""
    steps = []
    for s in _as_list(data.get('steps')):
        if isinstance(s, dict):
            s['name'] = str(s.get('name') or '')
            steps.append(s)
    data['steps'] = steps
    for holder in [data] + steps:
        _tidy_src_calc(holder)

    judge = data['judge']
    write = data['write']
    rules = []
    for r in _as_list(judge.get('rules')):
        if not isinstance(r, dict):
            continue
        r['when'] = _conds(r.get('when'))
        if not isinstance(r.get('then'), dict):
            r['then'] = {'hit': _bool(r.get('hit')), 'tier': str(r.get('tier') or '')}
        r['then']['hit'] = _bool(r['then'].get('hit'))
        rules.append(r)
    judge['rules'] = rules
    if not isinstance(judge.get('default'), dict):
        judge['default'] = {'hit': False, 'tier': ''}
    judge['default']['hit'] = _bool(judge['default'].get('hit'))

    write['key'] = [k for k in _as_list(write.get('key')) if isinstance(k, dict)]
    write['map'] = [m for m in _as_list(write.get('map')) if isinstance(m, dict)]
    return data


class BriefError(ValueError):
    """模型那边出的问题（不是文档的错）：没答成 JSON、挑不出表、调用失败。"""


def _error_lines(errors: list[dict]) -> str:
    """把校验错误回给模型时，连这一项的写法一起给，光说「没有条件」它不知道怎么改。"""
    out, seen = [], set()
    for e in errors:
        section = SECTION_LABEL.get(e.get('section'), e.get('section'))
        out.append('- %s：%s' % (section, e.get('message')))
        slot = '%s.%s' % (e.get('section'), e.get('slot'))
        if slot in SHAPES and slot not in seen:
            seen.add(slot)
            out.append('  这一项的写法：' + SHAPES[slot])
    return '\n'.join(out)


def _hint(spec: dict, err: dict) -> str:
    """这一节能用的名字：校验报错时告诉人该改成什么。"""
    slot = str(err.get('slot') or '')
    section = str(err.get('section') or '')
    names: list[str] = []
    if section in ('source',) and slot in ('joins', 'filter'):
        names = sorted(spec_mod.source_refs(spec))
    elif section in ('calc', 'judge', 'write'):
        names = sorted(spec_mod.allowed_names(spec) - {'hit', 'tier'}) + ['hit', 'tier']
    if not names:
        return ''
    head = '、'.join(names[:30])
    more = ' 等 %d 个' % len(names) if len(names) > 30 else ''
    return '这一段能用的名字：%s%s。' % (head, more)


def explain(spec: dict, errors: list[dict]) -> list[dict]:
    """校验错误 → 页面能直接显示的一条条。"""
    out = []
    for e in errors or []:
        msg = str(e.get('message') or '')
        hint = _hint(spec, e)
        out.append({
            'section': str(e.get('section') or ''),
            'section_label': SECTION_LABEL.get(str(e.get('section') or ''), ''),
            'slot': str(e.get('slot') or ''),
            'message': msg,
            'hint': hint,
        })
    return out


SECTIONS = ('取数', '计算', '判断', '回填')
_HEAD_PREFIX = '#*->0123456789.、[]（）()一二三四五六七八九十 　'


def missing_sections(doc: str) -> list[str]:
    """文档得把四件事各说一段（一段一行、行首就是这四个词之一）。

    少一段不许存，免得模型替人猜一个；正文里顺口提一句不算写过这一段。
    """
    lines = [ln.strip() for ln in str(doc or '').split('\n') if ln.strip()]
    heads = []
    for ln in lines:
        core = ln.lstrip(_HEAD_PREFIX).strip()
        heads.append(core[:16])
        for sep in ('：', ':'):
            i = ln.find(sep)
            if 0 < i <= 20:
                heads.append(ln[:i].lstrip(_HEAD_PREFIX).strip()[:16])
    return [s for s in SECTIONS if not any(h.startswith(s) for h in heads)]


def doc_to_spec(doc: str, *, complete: Callable[..., str] | None = None,
                rounds: int = 2) -> dict:
    """文档 → 五段。

    返回 {spec, problems, warnings, tables, rounds}：
    - `problems` 是校验不过（哪一段、哪个名字、这一段能用的名字），有它就不许生效；
    - `warnings` 是文档里提到、库里对不上的名字（模型如实报的），提醒但不当场拦。
    """
    text = str(doc or '').strip()
    if len(text) < 20:
        raise BriefError('文档太短了，写不出要取什么、算什么')
    missing = missing_sections(text)
    if missing:
        raise BriefError('文档里少了「%s」这一段，补齐再存（取数 / 计算 / 判断 / 回填 / 备注）'
                         % '」「'.join(missing))
    chat = complete or _complete_via_provider

    picked = _pick_tables(text, chat)
    if not picked:
        raise BriefError('没从文档里认出要用哪张表，把表名写进文档再试一次')

    user = _spec_prompt(text, picked)
    raw = _load_json(chat(SYS, user, json_mode=True))
    spec = spec_mod.normalize(_tidy(raw))
    used = 1
    errors = spec_mod.validate(spec)
    while errors and used < max(1, rounds):
        user2 = (user + '\n\n上面这份配置校验不过，问题如下：\n' + _error_lines(errors)
                 + '\n\n请改正后重新输出整份 JSON，不要解释。')
        raw = _load_json(chat(SYS, user2, json_mode=True))
        spec = spec_mod.normalize(_tidy(raw))
        used += 1
        errors = spec_mod.validate(spec)

    warnings = [{'section': 'doc', 'section_label': '文档', 'slot': 'unmapped',
                 'message': '文档里写的「%s」在库里找不到对应的表或列' % str(name),
                 'hint': '改成表里真实的列名，或者确认这一项可以不要'}
                for name in _as_list(raw.get('_unmapped')) if str(name).strip()]
    return {
        'spec': spec,
        'problems': explain(spec, errors),
        'warnings': warnings,
        'tables': ['%s.%s' % (db, name) for name, db in picked],
        'rounds': used,
    }


def is_blank(spec: dict) -> bool:
    """还没配过的工作流：用它判断要不要给一份空骨架。"""
    if spec_mod.is_multi(spec):
        return False
    src = (spec or {}).get('source') or {}
    return not any(t.get('table') for t in src.get('tables') or [])


__all__ = ['TEMPLATE', 'BriefError', 'doc_to_spec', 'render_doc', 'explain', 'is_blank',
           'missing_sections']
