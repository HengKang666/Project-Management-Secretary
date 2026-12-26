import type { Msg } from './types'

/** 知识库三级引用（T12）：doc_id + chunk_id + 版本 + 章节 + 片段 */
export type Citation = {
  n: number
  doc_id: number
  chunk_id: number
  doc_name: string
  version_no?: number
  heading_path?: string
  snippet?: string
}

/**
 * 从 assistant 消息的 search_kb 工具结果里取引用。
 * 一次回答可能调用多次 search_kb，取**最后一次有 citations** 的结果，与正文 [n] 对应。
 */
export function citationsOf(m: Msg): Citation[] {
  for (let i = m.parts.length - 1; i >= 0; i -= 1) {
    const p = m.parts[i]
    if (p.kind !== 'tool' || p.name !== 'search_kb' || !p.result || p.isError) continue
    try {
      const data = JSON.parse(p.result)
      const list = Array.isArray(data?.citations) ? data.citations : []
      const out = list
        .filter((c: any) => c && c.n != null && c.doc_id != null)
        .map((c: any) => ({
          n: Number(c.n),
          doc_id: Number(c.doc_id),
          chunk_id: Number(c.chunk_id || 0),
          doc_name: String(c.doc_name || ''),
          version_no: Number(c.version_no || 1),
          heading_path: String(c.heading_path || ''),
          snippet: String(c.snippet || ''),
        }))
      if (out.length) return out
    } catch {
      /* 不是引用结果，继续找上一条 */
    }
  }
  return []
}

/** 「预算执行分析模板 > 第二章 执行情况」→「第二章 执行情况」 */
export function sectionOf(headingPath?: string): string {
  if (!headingPath) return ''
  const parts = headingPath.split('>').map((s) => s.trim()).filter(Boolean)
  return parts.length > 1 ? parts[parts.length - 1] : headingPath
}
