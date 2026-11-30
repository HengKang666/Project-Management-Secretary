# -*- coding: utf-8 -*-
"""文档管工作流（2026-11-30）：文档 ↔ 五段的单向与反向。

    python tests/test_wf_doc.py

不连模型、不连库：模型用假回答替身，元数据用内存里的两张假表。
钉住这几件事：
  A. 五段能反写成一份读得懂的文档（表、列、匹配键、算式、备注都在）；
  B. 文档能翻回五段，模型给的好答案原样通过；
  C. 模型把条件写成一句话时，不许 500，要报「哪一段、哪个名字」并给出可用名字；
  D. 一轮不过就带着错误与写法再要一次，修好了就算过；
  E. 模型答不成 JSON、挑不出表、文档太短 → 明确的 BriefError，不是崩。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILS: list[str] = []
OKS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (OKS if ok else FAILS).append(name)
    print(("  [ OK ] " if ok else "  [FAIL] ") + name + ((" | " + str(detail)) if detail else ""))


TABLES = {
    't_ledger': {
        'db': 'biz', 'name': 't_ledger', 'comment': '台账',
        'columns': [
            {'name': 'code', 'type': 'varchar(32)', 'nullable': False, 'comment': '编码'},
            {'name': 'due', 'type': 'date', 'nullable': True, 'comment': '截止日'},
            {'name': 'days_left', 'type': 'int', 'nullable': True, 'comment': '剩余天数'},
        ],
        'uniques': [['code']], 'primary': ['code'],
    },
    't_other': {
        'db': 'biz', 'name': 't_other', 'comment': '另一张表',
        'columns': [{'name': 'code', 'type': 'varchar(32)', 'nullable': False, 'comment': '编码'}],
        'uniques': [['code']], 'primary': ['code'],
    },
}

GOOD = {
    'source': {'db': 'biz', 'tables': [{'table': 't_ledger', 'alias': 't1',
                                       'columns': ['code', 'due']}],
               'joins': [], 'filter': {'op': 'AND', 'items': [
                   {'ref': 't1.code', 'op': 'notnull', 'value': ''}]},
               'limit': 200000},
    'calc': {'grain': [{'name': '编码', 'ref': 't1.code'}],
             'fields': [{'name': 'D', 'expr': 'datediff(t1.due, today())'}],
             'row_policy': 'first', 'order_ref': ''},
    'judge': {'rules': [{'when': [{'ref': 'D', 'op': 'lt', 'value': 0}],
                         'op': 'AND', 'then': {'hit': True, 'tier': 'high'}}],
              'default': {'hit': False, 'tier': ''}},
    'write': {'db': 'biz', 'table': 't_ledger', 'mode': 'update',
              'key': [{'target': 'code', 'from': '编码'}],
              'map': [{'target': 'days_left', 'from': 'D'},
                      {'target': 'due', 'value': '2026-01-01'}],
              'miss': 'keep'},
    'note': '窗口 = 截止日 − 今天；已完成的行不写剩余天数。',
}

DOC = """## 取数

从业务库取 t_ledger（别名 t1）的 code、due。排掉 code 为空的行。

## 计算

一行代表一个编码（编码 ← t1.code）。算一列 D = datediff(t1.due, today())。

## 判断

D 小于 0 → 命中，档位 high。都不满足时不命中。

## 回填

写到业务库 t_ledger，按 code ← 编码 对上，回填 days_left ← D。

## 备注

窗口 = 截止日 − 今天。
"""


def make_meta():
    """把元数据换成内存里的假表，测试跑完再还原。"""
    import app.wf.meta as m

    saved = (m.list_tables, m.get_table, m.recommend_key)

    def list_tables(db: str, keyword: str = ''):
        return [{'db': v['db'], 'name': k, 'comment': v['comment'],
                 'column_count': len(v['columns']), 'key': list(v['uniques'][0])}
                for k, v in TABLES.items() if v['db'] == db]

    def get_table(db: str, name: str):
        return TABLES.get(name)

    def recommend_key(info: dict):
        return list((info or {}).get('uniques', [[]])[0])

    m.list_tables, m.get_table, m.recommend_key = list_tables, get_table, recommend_key
    return lambda: setattr(m, 'list_tables', saved[0]) or setattr(m, 'get_table', saved[1]) \
        or setattr(m, 'recommend_key', saved[2])


def first_only(spec_dict: dict):
    """假模型：挑表答 A，生成答 B（都是一个 JSON 就够）。"""
    calls = {'n': 0}

    def complete(system: str, user: str, json_mode: bool = True) -> str:
        calls['n'] += 1
        if '要读哪几张表' in user:
            return json.dumps({'tables': ['t_ledger']}, ensure_ascii=False)
        return json.dumps(spec_dict, ensure_ascii=False)

    complete.calls = calls
    return complete


def main() -> int:
    from app.wf import brief, spec as spec_mod

    restore = make_meta()
    try:
        print("\n── A. 五段 → 文档（中文描述）")
        doc = brief.render_doc(GOOD)
        check("五个小标题都在", all(h in doc for h in
                                 ('## 取数', '## 计算', '## 判断', '## 回填', '## 备注')))
        check("表名与中文称呼都在", 't_ledger' in doc and '台账' in doc
              and '编码' in doc and '截止日' in doc)
        check("算式翻成话，不出现函数名", '到今天 相差的天数' in doc.replace(' 到 今天', '到今天')
              and 'datediff(' not in doc and 'today()' not in doc)
        check("判断条件用中文说法", 'D 小于 0' in doc and '命中' in doc)
        check("回填键与固定值都说清了", '按 编码 对上' in doc and '固定值 2026-01-01' in doc)
        check("备注照抄", '窗口 = 截止日' in doc)

        chain = json.loads(json.dumps(GOOD))
        chain['calc']['fields'] = [
            {'name': '颜色', 'expr': '"红" if D < 0 else ("橙" if D <= 10 else "绿")'}]
        text = brief.render_doc(chain)
        check("分情况的写法排成一条条", '颜色 分这几种情况' in text
              and text.count('→') >= 3)
        steps = json.loads(json.dumps(GOOD))
        steps['calc']['fields'] = [
            {'name': '步数', 'expr': '(t1.code == "A") + (t1.code == "B")'}]
        check("满足几条算几的写法说人话",
              '满足几条就算几' in brief.render_doc(steps))

        print("\n── B. 文档 → 五段（模型给对的答案）")
        out = brief.doc_to_spec(DOC, complete=first_only(GOOD))
        check("没有问题", out['problems'] == [], out['problems'])
        check("一轮就过", out['rounds'] == 1, out['rounds'])
        check("认出的是 t_ledger", out['tables'] == ['biz.t_ledger'], out['tables'])
        check("翻回来还是那份五段",
              out['spec']['write']['table'] == 't_ledger'
              and out['spec']['calc']['grain'][0]['name'] == '编码')

        print("\n── C. 模型把条件写成一句话：报错不崩")
        half = json.loads(json.dumps(GOOD))
        half['judge']['rules'][0]['when'] = ['D 小于 0']
        out2 = brief.doc_to_spec(DOC, complete=first_only(half), rounds=1)
        p0 = out2['problems'][0] if out2['problems'] else {}
        check("有问题", bool(out2['problems']))
        check("指到判断这一段", p0.get('section_label') == '判断', p0.get('section_label'))
        check("给了这一段能用的名字", 'D' in (p0.get('hint') or ''), p0.get('hint'))

        print("\n── D. 一轮不过，带着错误再要一次")
        bad = json.loads(json.dumps(GOOD))
        bad['source']['tables'][0]['columns'] = ['code', 'nosuchcol']
        answers = {'n': 0}

        def repair(system: str, user: str, json_mode: bool = True) -> str:
            if '要读哪几张表' in user:
                return json.dumps({'tables': ['t_ledger']}, ensure_ascii=False)
            answers['n'] += 1
            return json.dumps(bad if answers['n'] == 1 else GOOD, ensure_ascii=False)

        out3 = brief.doc_to_spec(DOC, complete=repair)
        check("第二轮修好", out3['problems'] == [], out3['problems'])
        check("用了两轮", out3['rounds'] == 2, out3['rounds'])

        print("\n── E. 模型答不成配置时给明确错误")
        def not_json(system: str, user: str, json_mode: bool = True) -> str:
            return '这张表用来存台账。'

        try:
            brief.doc_to_spec(DOC, complete=not_json)
            check("答不成 JSON 要报错", False)
        except brief.BriefError as exc:
            check("答不成 JSON 要报错", 'JSON' in str(exc), str(exc))

        def no_table(system: str, user: str, json_mode: bool = True) -> str:
            if '要读哪几张表' in user:
                return json.dumps({'tables': ['t_not_exist']}, ensure_ascii=False)
            return json.dumps(GOOD, ensure_ascii=False)

        try:
            brief.doc_to_spec(DOC, complete=no_table)
            check("挑不出表要报错", False)
        except brief.BriefError as exc:
            check("挑不出表要报错", '表' in str(exc), str(exc))

        try:
            brief.doc_to_spec('太短', complete=no_table)
            check("文档太短要报错", False)
        except brief.BriefError as exc:
            check("文档太短要报错", '短' in str(exc), str(exc))

        cut = DOC.split('## 回填')[0] + '## 备注\n\n故意不写回填。\n'
        try:
            brief.doc_to_spec(cut, complete=no_table)
            check("少一段要报错", False)
        except brief.BriefError as exc:
            check("少一段要报错（点名是哪一段）", '回填' in str(exc), str(exc))
        check("五段齐全时没有缺项", brief.missing_sections(DOC) == [])

        print("\n── F. 校验遇到坏结构只报错、不抛异常")
        weird = spec_mod.normalize({'source': {'tables': [{'table': 't_ledger', 'alias': 't1',
                                                          'columns': ['code', 'due']}]},
                                    'judge': {'rules': [{'when': ['一句话']}]},
                                    'write': {'table': 't_ledger', 'key': 'code',
                                              'map': 'days_left'}})
        errors = spec_mod.validate(weird)
        check("坏结构照样返回错误列表", isinstance(errors, list) and len(errors) > 0, len(errors))
    finally:
        restore()

    print("\n结果：%d 通过 / %d 失败" % (len(OKS), len(FAILS)))
    if FAILS:
        print("失败项：", FAILS)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
