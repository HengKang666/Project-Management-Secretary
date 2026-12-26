import { useCallback, useEffect, useRef, useState } from 'react'
import { agentHttp } from '../../api/client'

/** 首页聚合（RUN-01）：`GET /api/office/home` + 会话名映射。 */

export type HomeTodoKind = 'task' | 'action_draft' | 'draft'

export interface HomeTodo {
  kind: HomeTodoKind | string
  id: number
  title: string
  source?: string
  source_kind?: string
  due_at?: string | null
  status?: string
  overdue?: boolean
  href?: string
  action_id?: string
  draft_id?: number
  conversation_id?: number | null
  message_id?: number | null
  owner_login?: string
  owner_name?: string
  priority?: string
  created_at?: string | null
  [k: string]: any
}

export interface HomeCounts {
  pending_confirm: number
  todo_today: number
  overdue: number
  unread: number
}

export interface HomeData {
  greeting: string
  counts: HomeCounts
  todo: HomeTodo[]
  unread?: number
  recent_runs?: any[]
}

export interface ConvBrief {
  id: number
  name: string
  pinned?: boolean
  kind?: string
}

export const homeApi = {
  home: (limit = 50) => agentHttp.get<any, HomeData>('/api/office/home', { params: { limit } }),
  /** 只用于待办里的会话名映射，不在首页铺会话列表 */
  conversations: () => agentHttp.get<any, { items: ConvBrief[] }>('/api/chat/conversations'),
}

export function convLabel(c: ConvBrief | undefined): string {
  if (!c) return ''
  if (c.pinned) return '我的秘书'
  return c.kind === 'group' ? `群聊「${c.name}」` : `「${c.name}」`
}

/**
 * 首页待办聚合：进入拉一次，之后每 intervalMs 轮询（页面隐藏时暂停）。
 * 数据/计数完全以 `/api/office/home` 为准；会话映射失败不影响待办显示。
 */
export function useTodayData(intervalMs = 30000) {
  const [data, setData] = useState<HomeData | null>(null)
  const [convs, setConvs] = useState<ConvBrief[]>([])
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')
  const seq = useRef(0)

  const load = useCallback(async () => {
    const my = ++seq.current
    try {
      const [d, c] = await Promise.all([
        homeApi.home(50),
        homeApi.conversations().catch(() => null),
      ])
      if (my !== seq.current) return
      setData(d)
      setErr('')
      if (c?.items) setConvs(c.items)
    } catch (e: any) {
      if (my !== seq.current) return
      setErr(e?.message || '首页待办加载失败')
    } finally {
      if (my === seq.current) setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
    const t = window.setInterval(() => {
      if (!document.hidden) void load()
    }, intervalMs)
    return () => window.clearInterval(t)
  }, [load, intervalMs])

  const convName = useCallback(
    (id: number | null | undefined) => {
      if (id === null || id === undefined) return ''
      return convLabel(convs.find((c) => Number(c.id) === Number(id)))
    },
    [convs]
  )

  return { data, loading, err, refresh: load, convName }
}
