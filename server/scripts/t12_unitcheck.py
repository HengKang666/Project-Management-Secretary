# -*- coding: utf-8 -*-
"""T12 三级引用的单元校验（独占库 ad_new_t12_test，不连模型/知识库数据）。

用假检索结果验证 kb_citations 的硬规矩：
- 一次最多 6 条、单条 ≤450 字、合计 ≤3000 字、超出标 truncated；
- 相关度不够（无 rerank 且向量分低）→ hit=false + 通用做法提示；
- 有 rerank 分时按 rerank 门槛筛。
"""
from __future__ import annotations

import sys
from types import SimpleNamespace


def R(chunk_id, doc_id=1, content='', rerank=None, vector=0.9, source='vector',
      heading='第一章 总则', name='预算执行分析模板.md'):
    return SimpleNamespace(chunk_id=chunk_id, doc_id=doc_id, doc_name=name,
                           version_no=1, effective_date='2026-01-01',
                           heading_path=heading, content=content,
                           rerank_score=rerank, vector_score=vector,
                           source=source, has_conflict=False)


def main() -> int:
    import importlib

    from app.services import kb_citations

    retrieval = importlib.import_module('app.services.retrieval.search')

    original = retrieval.search
    ok = True

    def check(label, cond, detail=''):
        nonlocal ok
        print('%s %s %s' % ('PASS' if cond else 'FAIL', label, detail), flush=True)
        ok = ok and bool(cond)

    try:
        # 1) 8 条超长结果 → 最多 6 条、单条 ≤450、合计 ≤3000
        body = '预算执行情况' * 200            # 1200 字
        results = [R(i, content=body) for i in range(1, 9)]
        retrieval.search = lambda db, **kw: SimpleNamespace(
            results=results, total=len(results), filter_notice=None)
        res = kb_citations.search_citations(None, '预算执行分析', top_k=6)
        check('条数≤6', len(res['citations']) <= 6, 'n=%d' % len(res['citations']))
        check('单条≤450', all(len(c['snippet']) <= 450 for c in res['citations']),
              'max=%d' % max(len(c['snippet']) for c in res['citations']))
        check('合计≤3000', res['used_chars'] <= 3000, 'used=%d' % res['used_chars'])
        check('截断标记', res['truncated'] is True)
        check('编号连续', [c['n'] for c in res['citations']] ==
              list(range(1, len(res['citations']) + 1)))

        # 2) 相关度不够 → hit=false + 明确提示
        retrieval.search = lambda db, **kw: SimpleNamespace(
            results=[R(1, content='无关内容', vector=0.12, rerank=None)],
            total=1, filter_notice=None)
        res = kb_citations.search_citations(None, '食堂卫生许可证')
        check('相关度不足 hit=false', res['hit'] is False)
        check('提示通用做法', '通用做法' in res['note'] and '无公司依据' in res['note'])

        # 3) 有 rerank 分 → 按 rerank 门槛
        retrieval.search = lambda db, **kw: SimpleNamespace(
            results=[R(1, content='相关内容', rerank=0.42, vector=0.1, source='vector'),
                     R(2, content='低分', rerank=0.05, vector=0.1, source='vector')],
            total=2, filter_notice=None)
        res = kb_citations.search_citations(None, '预算模板')
        check('rerank 门槛筛选', res['hit'] is True and len(res['citations']) == 1,
              'n=%d' % len(res['citations']))
    finally:
        retrieval.search = original
    print('SUMMARY %s' % ('PASS' if ok else 'FAIL'))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
