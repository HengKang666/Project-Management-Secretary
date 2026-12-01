"""表达式：把文档里写的一行式子算成一个值。

只认白名单语法：列名、常量、四则、比较、and/or/not、三元、以及下面这些函数。
不许属性访问、不许下标、不许 lambda —— 文档是给人填的，不是给代码执行的。
"""
from __future__ import annotations

import ast
import datetime as _dt
import decimal
import math
import operator
from typing import Any

AGG_FUNCS = {'sum', 'avg', 'min', 'max', 'count', 'countd'}
FUNCS = {
    'today', 'now', 'round', 'abs', 'int', 'num', 'len',
    'datediff', 'coalesce', 'ifnull', 'upper', 'lower', 'concat', 'substr', 'isnull',
    # 多步要用的几个：造月份键、按月份加减、取年份、同层排名。
    'monthkey', 'addmonths', 'year', 'rank',
} | AGG_FUNCS
# 三元、比较这些写不成普通函数调用，SQL 里各有对应写法，见 _CMP_SQL 与 to_sql。


class ExprError(ValueError):
    pass


def _num(v):
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, (int, float)):
        return v
    # 业务库里的金额、比率列几乎都是 DECIMAL，pymysql 取回来是 Decimal。
    # 原来只认 int/float/str，Decimal 一律当空 —— 实测把「已花」算成 null（2026-12-01）。
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, str) and v.strip() != '':
        try:
            return float(v)
        except ValueError:
            return None
    return None


def _date(v):
    if isinstance(v, _dt.datetime):
        return v.date()
    if isinstance(v, _dt.date):
        return v
    if isinstance(v, str) and len(v) >= 10:
        try:
            return _dt.date.fromisoformat(v[:10])
        except ValueError:
            return None
    return None


def _add(a, b):
    if a is None or b is None:
        return None
    if isinstance(a, str) and isinstance(b, str):
        return a + b
    da, db = _date(a), _date(b)
    if da is not None and isinstance(b, int) and not isinstance(b, bool) and not isinstance(b, _dt.date):
        return da + _dt.timedelta(days=b)
    na, nb = _num(a), _num(b)
    if na is None or nb is None:
        return None
    return na + nb


def _sub(a, b):
    if a is None or b is None:
        return None
    da, db = _date(a), _date(b)
    if da is not None and db is not None:
        return (da - db).days
    na, nb = _num(a), _num(b)
    if na is None or nb is None:
        return None
    return na - nb


def _mul(a, b):
    na, nb = _num(a), _num(b)
    return None if na is None or nb is None else na * nb


def _div(a, b):
    na, nb = _num(a), _num(b)
    if na is None or nb is None or nb == 0:
        return None
    return na / nb


def _cmp(a, b, op):
    if a is None or b is None:
        return False
    da, db = _date(a), _date(b)
    if da is not None and db is not None:
        return op(da, db)
    na, nb = _num(a), _num(b)
    if na is not None and nb is not None:
        return op(na, nb)
    try:
        return op(str(a), str(b))
    except TypeError:
        return False


_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
}
_BIN = {
    ast.Add: _add,
    ast.Sub: _sub,
    ast.Mult: _mul,
    ast.Div: _div,
    ast.Mod: lambda a, b: None if _num(b) in (None, 0) else _num(a) % _num(b),
}
_CMP = {
    ast.Eq: lambda a, b: (_num(a) == _num(b)) if (_num(a) is not None and _num(b) is not None) else a == b,
    ast.NotEq: lambda a, b: not ((_num(a) == _num(b)) if (_num(a) is not None and _num(b) is not None) else a == b),
    ast.Lt: lambda a, b: _cmp(a, b, operator.lt),
    ast.LtE: lambda a, b: _cmp(a, b, operator.le),
    ast.Gt: lambda a, b: _cmp(a, b, operator.gt),
    ast.GtE: lambda a, b: _cmp(a, b, operator.ge),
    ast.In: lambda a, b: a in (b or []),
    ast.NotIn: lambda a, b: a not in (b or []),
}

# 出 SQL 时用的运算符表：值与上面那套一一对应。
_BIN_SQL = {
    ast.Add: '+',
    ast.Sub: '-',
    ast.Mult: '*',
    ast.Div: '/',
    ast.Mod: 'MOD',
}
_CMP_SQL = {
    ast.Eq: '=',
    ast.NotEq: '<>',
    ast.Lt: '<',
    ast.LtE: '<=',
    ast.Gt: '>',
    ast.GtE: '>=',
    ast.In: 'IN',
    ast.NotIn: 'NOT IN',
}


class Expr:
    """一条式子。eval(row, group) 算出一个值；group 用来做分组聚合。"""

    def __init__(self, text: str):
        self.text = str(text or '').strip()
        if not self.text:
            raise ExprError('式子为空')
        try:
            self.tree = ast.parse(self.text, mode='eval').body
        except SyntaxError as exc:
            raise ExprError('式子写法有问题：%s' % getattr(exc, 'msg', str(exc))) from exc
        self.names = self._names(self.tree)
        self.aggregated = any(isinstance(n, ast.Call) and getattr(n.func, 'id', '') in AGG_FUNCS
                              for n in ast.walk(self.tree))

    @staticmethod
    def _names(node) -> set[str]:
        """式子引用了哪些列：`别名.列` 记成整体，函数名与别名本身不算。"""
        out: set[str] = set()

        def walk(n):
            if isinstance(n, ast.Call):
                for a in n.args:
                    walk(a)
                for k in n.keywords:
                    walk(k.value)
                return
            if isinstance(n, ast.Attribute):
                if isinstance(n.value, ast.Name):
                    out.add('%s.%s' % (n.value.id, n.attr))
                else:
                    walk(n.value)
                return
            if isinstance(n, ast.Name):
                out.add(n.id)
                return
            for child in ast.iter_child_nodes(n):
                walk(child)

        walk(node)
        return out

    def eval(self, row: dict, group: list | None = None) -> Any:
        return self._ev(self.tree, row, group)

    # ── 内部 ───────────────────────────────────────────────────────────
    def _ev(self, node, row, group):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return row.get(node.id)
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name):
                return row.get('%s.%s' % (node.value.id, node.attr))
            raise ExprError('属性写法不支持')
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.USub):
                v = _num(self._ev(node.operand, row, group))
                return None if v is None else -v
            if isinstance(node.op, ast.Not):
                return not bool(self._ev(node.operand, row, group))
            raise ExprError('不支持的运算符')
        if isinstance(node, ast.BinOp):
            fn = _BIN.get(type(node.op))
            if fn is None:
                raise ExprError('不支持的四则运算')
            return fn(self._ev(node.left, row, group), self._ev(node.right, row, group))
        if isinstance(node, ast.BoolOp):
            vals = [bool(self._ev(v, row, group)) for v in node.values]
            return all(vals) if isinstance(node.op, ast.And) else any(vals)
        if isinstance(node, ast.Compare):
            left = self._ev(node.left, row, group)
            for op, comp in zip(node.ops, node.comparators):
                fn = _CMP.get(type(op))
                if fn is None:
                    raise ExprError('不支持的比较')
                right = self._ev(comp, row, group)
                if not fn(left, right):
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return self._ev(node.body, row, group) if bool(self._ev(node.test, row, group)) \
                else self._ev(node.orelse, row, group)
        if isinstance(node, ast.List):
            return [self._ev(x, row, group) for x in node.elts]
        if isinstance(node, ast.Call):
            return self._call(node, row, group)
        raise ExprError('这种写法不支持：%s' % type(node).__name__)

    def _call(self, node, row, group):
        if not isinstance(node.func, ast.Name):
            raise ExprError('函数名必须是名字')
        name = node.func.id
        if name not in FUNCS:
            raise ExprError('没有这个函数：%s' % name)

        if name in AGG_FUNCS and group is not None and len(node.args) == 1:
            vals = [self._ev(node.args[0], r, None) for r in group]
            vals = [v for v in vals if v is not None]
            if name == 'count':
                return len(vals)
            if name == 'countd':
                return len({str(v) for v in vals})
            nums = [_num(v) for v in vals]
            nums = [x for x in nums if x is not None]
            if not nums:
                return 0 if name == 'sum' else None
            if name == 'sum':
                return sum(nums)
            if name == 'avg':
                return sum(nums) / len(nums)
            if name == 'min':
                return min(nums)
            return max(nums)

        args = [self._ev(a, row, group) for a in node.args]

        if name == 'today':
            return _dt.date.today()
        if name == 'now':
            return _dt.datetime.now()
        if name == 'round':
            x = _num(args[0] if args else None)
            n = int(_num(args[1]) if len(args) > 1 else 0) or 0
            return None if x is None else round(x, n)
        if name == 'abs':
            x = _num(args[0] if args else None)
            return None if x is None else abs(x)
        if name == 'int':
            x = _num(args[0] if args else None)
            return None if x is None else int(x)
        if name == 'num':
            return _num(args[0] if args else None)
        if name == 'len':
            v = args[0] if args else None
            return 0 if v is None else len(str(v))
        if name == 'datediff':
            a, b = (_date(args[0]), _date(args[1])) if len(args) > 1 else (_date(args[0]) if args else None, None)
            return None if a is None or b is None else (a - b).days
        if name == 'coalesce':
            for v in args:
                if v is not None and v != '':
                    return v
            return None
        if name == 'ifnull':
            return args[0] if (len(args) > 0 and args[0] is not None) else (args[1] if len(args) > 1 else None)
        if name == 'upper':
            return None if not args or args[0] is None else str(args[0]).upper()
        if name == 'lower':
            return None if not args or args[0] is None else str(args[0]).lower()
        if name == 'concat':
            return ''.join('' if a is None else str(a) for a in args)
        if name == 'substr':
            if not args or args[0] is None:
                return None
            s = str(args[0])
            start = int(_num(args[1]) or 0) if len(args) > 1 else 0
            length = int(_num(args[2]) or 0) if len(args) > 2 else None
            return s[start:start + length] if length else s[start:]
        if name == 'isnull':
            return not args or args[0] is None or args[0] == ''
        if name in ('min', 'max'):
            vals = [_num(a) for a in args]
            vals = [v for v in vals if v is not None]
            if not vals:
                return None
            return min(vals) if name == 'min' else max(vals)
        if name == 'sum':
            return sum(_num(a) for a in args if _num(a) is not None)
        if name == 'avg':
            vals = [_num(a) for a in args if _num(a) is not None]
            return sum(vals) / len(vals) if vals else None
        if name == 'count':
            return len(args)
        if name == 'countd':
            return len({str(a) for a in args})
        if name == 'monthkey':
            d = _date(args[0] if args else None)
            return None if d is None else '%04d%02d' % (d.year, d.month)
        if name == 'addmonths':
            d = _date(args[0] if args else None)
            n = int(_num(args[1]) or 0) if len(args) > 1 else 0
            if d is None:
                return None
            m = d.month - 1 + n
            y = d.year + m // 12
            m = m % 12 + 1
            day = min(d.day, [31, 29 if y % 4 == 0 and (y % 100 != 0 or y % 400 == 0) else 28,
                              31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1])
            return _dt.date(y, m, day)
        if name == 'year':
            d = _date(args[0] if args else None)
            return None if d is None else d.year
        if name == 'rank':
            # 同层名次要跑完全部行才知道，只有出 SQL 时才算得出来。
            return None
        raise ExprError('没有这个函数：%s' % name)


    # ── 同一棵式子出 SQL（多步要交给数据库算）──────────────────────────
    def to_sql(self, lookup) -> str:
        """翻成 MySQL 文本。lookup(名字) 给出这个名字对应的 SQL，认不出返回 None。"""
        return self._sq(self.tree, lookup)

    def _ref(self, key: str, lk) -> str:
        got = lk(key)
        if got is None:
            raise ExprError('式子里的 %s 找不到对应的列或结果名' % key)
        return got

    def _sq(self, node, lk) -> str:
        if isinstance(node, ast.Constant):
            return _sql_lit(node.value)
        if isinstance(node, ast.Name):
            return self._ref(node.id, lk)
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name):
                return self._ref('%s.%s' % (node.value.id, node.attr), lk)
            raise ExprError('属性写法不支持')
        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.USub):
                return '(-%s)' % self._sq(node.operand, lk)
            if isinstance(node.op, ast.Not):
                return '(NOT %s)' % self._sq(node.operand, lk)
            raise ExprError('不支持的运算符')
        if isinstance(node, ast.BinOp):
            op = _BIN_SQL.get(type(node.op))
            if op is None:
                raise ExprError('不支持的四则运算')
            if isinstance(node.op, ast.Mod):
                return 'MOD(%s, %s)' % (self._sq(node.left, lk), self._sq(node.right, lk))
            return '(%s %s %s)' % (self._sq(node.left, lk), op, self._sq(node.right, lk))
        if isinstance(node, ast.BoolOp):
            joiner = ' AND ' if isinstance(node.op, ast.And) else ' OR '
            return '(' + joiner.join(self._sq(v, lk) for v in node.values) + ')'
        if isinstance(node, ast.Compare):
            out = []
            left = node.left
            for op, comp in zip(node.ops, node.comparators):
                word = _CMP_SQL.get(type(op))
                if word is None:
                    raise ExprError('不支持的比较')
                if word in ('IN', 'NOT IN'):
                    out.append('(%s %s %s)' % (self._sq(left, lk), word, self._sq(comp, lk)))
                else:
                    out.append('(%s %s %s)' % (self._sq(left, lk), word, self._sq(comp, lk)))
                left = comp
            return out[0] if len(out) == 1 else '(' + ' AND '.join(out) + ')'
        if isinstance(node, ast.IfExp):
            return '(CASE WHEN %s THEN %s ELSE %s END)' % (
                self._sq(node.test, lk), self._sq(node.body, lk), self._sq(node.orelse, lk))
        if isinstance(node, ast.List):
            return '(' + ', '.join(self._sq(x, lk) for x in node.elts) + ')'
        if isinstance(node, ast.Call):
            return self._call_sql(node, lk)
        raise ExprError('这种写法翻不成 SQL：%s' % type(node).__name__)

    def _call_sql(self, node, lk) -> str:
        if not isinstance(node.func, ast.Name):
            raise ExprError('函数名必须是名字')
        name = node.func.id
        if name not in FUNCS:
            raise ExprError('没有这个函数：%s' % name)
        args = [self._sq(a, lk) for a in node.args]

        if name in AGG_FUNCS:
            if name in ('min', 'max') and len(args) > 1:
                return '%s(%s)' % ('LEAST' if name == 'min' else 'GREATEST', ', '.join(args))
            if len(args) != 1:
                raise ExprError('%s 在 SQL 里只支持一个参数' % name)
            if name == 'countd':
                return 'COUNT(DISTINCT %s)' % args[0]
            return '%s(%s)' % (name.upper(), args[0])
        if name == 'today':
            return 'CURDATE()'
        if name == 'now':
            return 'NOW()'
        if name == 'round':
            return 'ROUND(%s)' % ', '.join(args)
        if name == 'abs':
            return 'ABS(%s)' % args[0]
        if name == 'int':
            # Python 的 int() 是朝零截断；SQL 的 CAST AS SIGNED 是四舍五入，差一个数。
            return 'TRUNCATE(%s, 0)' % args[0]
        if name == 'num':
            return 'CAST(%s AS DECIMAL(30,10))' % args[0]
        if name == 'len':
            return 'CHAR_LENGTH(%s)' % args[0]
        if name == 'datediff':
            return 'DATEDIFF(%s, %s)' % (args[0], args[1])
        if name == 'coalesce':
            return 'COALESCE(%s)' % ', '.join(args)
        if name == 'ifnull':
            return 'IFNULL(%s, %s)' % (args[0], args[1])
        if name == 'upper':
            return 'UPPER(%s)' % args[0]
        if name == 'lower':
            return 'LOWER(%s)' % args[0]
        if name == 'concat':
            return "CONCAT_WS('', %s)" % ', '.join(args)
        if name == 'substr':
            start = node.args[1] if len(node.args) > 1 else None
            if isinstance(start, ast.Constant) and isinstance(start.value, int):
                head = str(start.value + 1)
            else:
                head = '(%s + 1)' % (args[1] if len(args) > 1 else '1')
            rest = [args[0], head] + args[2:]
            return 'SUBSTRING(%s)' % ', '.join(rest)
        if name == 'isnull':
            # 空字符串也要算空：数值列直接写 = '' 在 MySQL 里会把 0 也判成空。
            return '(%s IS NULL OR CAST(%s AS CHAR) = %s)' % (args[0], args[0], _sql_lit(''))
        if name == 'monthkey':
            # 不用 DATE_FORMAT：语句里出现 % 会和驱动拼参数时的格式化打架。
            return "CONCAT(YEAR(%s), LPAD(MONTH(%s), 2, '0'))" % (args[0], args[0])
        if name == 'year':
            return 'YEAR(%s)' % args[0]
        if name == 'addmonths':
            n = node.args[1] if len(node.args) > 1 else ast.Constant(0)
            step = 0
            if isinstance(n, ast.Constant) and isinstance(n.value, int):
                step = n.value
            elif (isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub)
                  and isinstance(n.operand, ast.Constant) and isinstance(n.operand.value, int)):
                step = -n.operand.value
            return 'DATE_ADD(%s, INTERVAL %d MONTH)' % (args[0], step)
        if name == 'rank':
            if len(args) != 2:
                raise ExprError('rank 要两个参数：按什么分层、按什么排')
            return 'RANK() OVER (PARTITION BY %s ORDER BY %s DESC)' % (args[0], args[1])
        raise ExprError('没有这个函数：%s' % name)


def _sql_lit(v) -> str:
    if v is None:
        return 'NULL'
    if v is True:
        return '1'
    if v is False:
        return '0'
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def safe_float(v):
    n = _num(v)
    if n is None or isinstance(n, float) and (math.isnan(n) or math.isinf(n)):
        return None
    return n
