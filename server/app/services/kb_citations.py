# -*- coding: utf-8 -*-
"""给 agent / 执行建议用的「带三级引用的知识检索」（T12）。

复用知识库问答那条检索路径（`app.services.retrieval.search.search`，与
`/api/v1/search/chat` 同一服务、同一权限过滤），只把返回砍成引用需要的形状：

    {hit, query, total, citations: [{n, doc_id, chunk_id, doc_name,
     version_no, effective_date, heading_path, snippet(≤450字), has_conflict}],
     used_chars, truncated, note}

规矩（需求 v1.0）：
- 一次最多 6 条，按相关度截断；
- 单条片段 ≤450 字，全部片段合计 ≤3000 字，超出截断并在 note 里写「（已截断）」；
- 权限沿用检索层的 `visible_document_filter`（公开 + 本人上传），不新增授权；
- 未命中时 `hit=false` + 明确的 `note`，让模型在正文里写「通用做法，无公司依据」，
  而不是编文档名。
"""
from __future__ import annotations

MAX_ITEMS = 6
SNIPPET_CHARS = 450
TOTAL_CHARS = 3000
# 相关度门槛：检索层本身不设阈值（top_k 全返回），这里补上，避免「什么都能查到」。
RERANK_MIN = 0.15          # 有精排分时用精排分
VECTOR_MIN = 0.55          # 无精排时用余弦相似度（本项目 embedding 实测：相关≈0.7，无关≈0.3）

CITE_NOTE = ('引用规矩：正文里的 [n] 必须对应 citations 里同 n 的条目；'
             '不许写 citations 之外的文档名、文号、章节名；'
             '只有与问题直接相关的 citations 才能引用，都不相关就按未命中处理（写「通用做法，无公司依据」）；'
             '文档写了公司口径/规范就按文档说并标 [n]，技能库只给怎么做。')
NOT_FOUND_NOTE = ('知识库没有检索到相关资料（hit=false）。回答第一句必须原样写'
                  '「通用做法，无公司依据」；正文不要用《》写任何文件名、表名、证件名、'
                  '章节名；不得写「根据公司规定/按照制度」这类依据。')

_cols = ('chunk_id, doc_id, doc_name, version_no, effective_date, heading_path, '
         'content, has_conflict')


def _fallback_actor():
    """无登录身份（后台线程 / 离线脚本）时的兜底：只能看公开文档。"""
    from app.core.deps import CurrentActor

    return CurrentActor(type='service', user_id=None,
                        username='service:kb-citations',
                        display_name='秘书检索（无登录身份）',
                        role_ids=[], role_codes=['service'],
                        permissions={'search:query'})


def resolve_scope(kb_ids=None) -> list[int]:
    """检索范围：显式 > 问答上下文 > 默认库（按内容动态确定）。"""
    from app.secretary import kb_adapter

    if kb_ids:
        return [int(x) for x in kb_ids]
    return list(kb_adapter.current_scope()
                or kb_adapter.default_kb_ids() or [])


def _relevant(r) -> bool:
    """按相关度挑：有精排用精排分；没有精排时，向量路看相似度，关键词路（精确命中）直接留。"""
    rr = getattr(r, 'rerank_score', None)
    if rr is not None:
        return float(rr) >= RERANK_MIN
    if (getattr(r, 'source', '') or '') == 'keyword':
        return True
    return float(getattr(r, 'vector_score', 0) or 0) >= VECTOR_MIN


def search_citations(actor=None, query: str = '', top_k: int = MAX_ITEMS,
                     kb_ids=None, snippet_chars: int = SNIPPET_CHARS,
                     total_chars: int = TOTAL_CHARS) -> dict:
    """检索并返回三级引用；任何异常都降级成 hit=false，不把调用方带崩。"""
    q = (query or '').strip()
    top_k = max(1, min(int(top_k or MAX_ITEMS), MAX_ITEMS))
    snippet_chars = max(100, min(int(snippet_chars or SNIPPET_CHARS), SNIPPET_CHARS))
    total_chars = max(500, min(int(total_chars or TOTAL_CHARS), TOTAL_CHARS))
    out: dict = {'hit': False, 'query': q, 'total': 0, 'citations': [],
                 'used_chars': 0, 'truncated': False, 'note': NOT_FOUND_NOTE}
    if not q:
        out['error'] = 'query 为空'
        return out
    scope = resolve_scope(kb_ids)
    if not scope:
        # 没有可检索的知识库：直接按未命中返回，不去做 embedding（省时且语义正确）
        out['error'] = '没有可检索的知识库'
        return out
    from app.core.database import SessionLocal
    from app.services.retrieval.search import search as run_search

    effective_actor = actor or _fallback_actor()
    db = SessionLocal()
    try:
        resp = run_search(db, actor=effective_actor, query=q,
                          kb_ids=scope, top_k=top_k,
                          use_rerank=True)
    except Exception as exc:                        # noqa: BLE001 - 检索失败按没查到处理
        out['error'] = '%s: %s' % (type(exc).__name__, str(exc)[:200])
        return out
    finally:
        db.close()

    used = 0
    truncated = False
    citations: list[dict] = []
    candidates = [r for r in (resp.results or []) if _relevant(r)][:top_k]
    for i, r in enumerate(candidates, 1):
        body = (getattr(r, 'content', '') or '').strip()
        if not body:
            continue
        remain = total_chars - used
        if remain <= 30:
            truncated = True
            break
        limit = min(snippet_chars, remain)
        snippet = body[:limit]
        if len(body) > len(snippet):
            truncated = True
        citations.append({
            'n': i,
            'doc_id': int(r.doc_id),
            'chunk_id': int(r.chunk_id),
            'doc_name': r.doc_name or '',
            'version_no': int(getattr(r, 'version_no', 1) or 1),
            'effective_date': getattr(r, 'effective_date', None),
            'heading_path': getattr(r, 'heading_path', None) or '',
            'snippet': snippet,
            'has_conflict': bool(getattr(r, 'has_conflict', False)),
            'score': round(float(getattr(r, 'rerank_score', None)
                                  or getattr(r, 'vector_score', 0) or 0), 4),
            'source': getattr(r, 'source', '') or '',
        })
        used += len(snippet)
        if used >= total_chars:
            truncated = True
            break

    out.update({
        'hit': bool(citations),
        'total': int(getattr(resp, 'total', len(citations)) or len(citations)),
        'citations': citations,
        'used_chars': used,
        'truncated': truncated,
        'note': (CITE_NOTE + ('（片段已按 3000 字预算截断）' if truncated else ''))
        if citations else NOT_FOUND_NOTE,
    })
    return out


def citations_for_text(text: str, *, top_k: int = 3, actor=None) -> list[dict]:
    """执行建议用：把任务原话做一次检索，返回 ≤top_k 条引用（无命中回空列表）。"""
    res = search_citations(actor=actor, query=text, top_k=min(int(top_k), MAX_ITEMS))
    return list(res.get('citations') or [])
