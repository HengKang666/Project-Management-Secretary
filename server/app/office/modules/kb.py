# -*- coding: utf-8 -*-
"""知识问答模块适配（B08）：复用现有检索/引用 + doc_policy/visible_document_filter。

检索层（`app.services.kb_citations.search_citations` → `services/retrieval.search`）
已经走 `visible_document_filter`（含 office.doc_policy 叠加），模块不再自己拼权限条件。
未命中按 `KB_RULES` 明说「通用做法，无公司依据」，不编文件名/条款号。
"""
from __future__ import annotations

from app.office.modules.base import ModuleResult, new_result

SNIPPET_SHOW = 200


def run(actor, params: dict, run_id: str | None = None, *, route: dict | None = None) -> ModuleResult:
    """params：{question|query, top_k?, kb_ids?}。"""
    from app.services import kb_citations

    ev = new_result(route)
    ev['module'] = 'kb'
    if not ev.get('intent_code'):
        ev['intent_code'] = 'kb.ask'
    raw = dict(params or {})
    question = str(raw.get('question') or raw.get('query') or '').strip()
    try:
        top_k = max(1, min(int(raw.get('top_k') or 6), 6))
    except (TypeError, ValueError):
        top_k = 6
    kb_ids = raw.get('kb_ids') or None
    if not question:
        ev.update({'status': 'ask', 'missing': ['question'], 'unsure': True, 'skip_llm': True,
                   'summary': '请说明要查什么制度或流程。'})
        return ev
    tool = {'call_id': 'tc-kb', 'name': 'search_kb',
            'args': {'query': question, 'top_k': top_k}, 'result': None, 'is_error': False}
    ev['tools'].append(tool)
    try:
        res = kb_citations.search_citations(actor, question, top_k=top_k, kb_ids=kb_ids)
    except Exception as exc:                            # noqa: BLE001
        tool.update({'is_error': True, 'result': {'error': str(exc)[:200]}})
        ev.update({'status': 'error', 'unsure': True, 'skip_llm': True,
                   'summary': '知识库检索失败，暂时查不到依据；请稍后再试。'})
        return ev
    tool['result'] = {'hit': bool(res.get('hit')), 'total': res.get('total')}
    cits = res.get('citations') or []
    if not res.get('hit'):
        ev['facts'] = {'kb': {'hit': False, 'total': res.get('total') or 0,
                              'note': res.get('note') or ''}}
        ev.update({'status': 'not_found', 'unsure': True, 'skip_llm': True,
                   'summary': '没查到公司制度/文档依据（知识库未命中）；通用做法，无公司依据。'
                              '可以换一种说法，或请管理员补充相关制度文档。'})
        return ev
    lines = ['根据知识库检索到 %d 条依据：' % len(cits)]
    for c in cits:
        seq = c.get('n') or len(ev['citations']) + 1
        ev['citations'].append({
            'seq': seq, 'citation_type': 'chunk', 'ref_id': c.get('chunk_id'),
            'doc_id': c.get('doc_id'), 'chunk_id': c.get('chunk_id'),
            'title': c.get('doc_name') or '', 'version_no': str(c.get('version_no') or ''),
            'snippet': c.get('snippet') or '',
            'locator': {'heading_path': c.get('heading_path') or '',
                        'effective_date': c.get('effective_date')},
        })
        snippet = str(c.get('snippet') or '').strip().replace('\n', ' ')
        if len(snippet) > SNIPPET_SHOW:
            snippet = snippet[:SNIPPET_SHOW] + '…'
        lines.append('[%d] 《%s》%s（v%s）%s' % (
            seq, c.get('doc_name') or '文档',
            (' ' + c['heading_path']) if c.get('heading_path') else '',
            c.get('version_no') or '', ('：' + snippet) if snippet else ''))
    ev['facts'] = {'kb': {'hit': True, 'total': res.get('total'), 'citations': cits,
                          'truncated': bool(res.get('truncated')),
                          'note': res.get('note') or ''}}
    ev['summary'] = '\n'.join(lines)
    ev['cards'].append({'type': 'answer', 'summary': ev['summary'], 'citations': ev['citations']})
    return ev
