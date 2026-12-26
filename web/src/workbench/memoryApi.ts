import { agentHttp } from '../api/client'
import { APP_BASE } from '../api/base'

/**
 * 我的记忆（/api/chat/memory，MEM-01 后接口）。
 *
 * 只读写本人口径：接口用 JWT 定人，前端不传 user_id，也不缓存别人的数据。
 * 字段与 `server/app/chat/memory_store.py::_row_out` 对齐，不做本地改写。
 */
export interface ApiMemory {
  id: number
  /** 后端 kind：preference / fact / artifact（原值，前端只做显示映射） */
  type: string
  text: string
  slot: string | null
  status: 'active' | 'superseded' | string
  superseded_by: number | null
  usage_count: number
  last_used_at: string | null
  /** 来源：user（页面/你让记的）、tool（工具）、import（导入）、''（未标注） */
  source: string
  source_ref: string
  updated_at: string | null
  created_at: string | null
}

export interface MemoryListResult {
  items: ApiMemory[]
  total: number
  include_history: boolean
}

export interface MemoryAddResult {
  ok: boolean
  memory_id: number
  slot: string | null
  superseded: number[]
  deduped: boolean
  item: ApiMemory | null
}

export interface MemoryUpdateResult {
  ok: boolean
  old_id: number
  new_id: number
  memory_id: number
  slot: string | null
  superseded: number[]
  deduped: boolean
  item: ApiMemory | null
}

export const MEMORY_KINDS = [
  { value: 'preference', label: '偏好' },
  { value: 'fact', label: '事实' },
  { value: 'artifact', label: '产物' },
] as const

export const MEMORY_SLOTS = ['称呼', '汇报风格', '时间口径', '格式偏好', '常用对象', '底线', '其他'] as const

/**
 * `agentHttp` 的 baseURL 是 APP_BASE；根路径部署时它是空串，接口会被解析到当前页面目录下
 * （/me/memory 页面 → /me/api/chat/memory → 404）。这里显式给一个以 "/" 结尾的 baseURL，
 * 让请求落回 `/api/...`；带前缀部署时仍是 `${APP_BASE}/api/...`。
 */
const CFG = { baseURL: APP_BASE || '/' }

export const memoryApi = {
  list: (includeHistory = false) =>
    agentHttp.get<any, MemoryListResult>('/api/chat/memory', {
      ...CFG,
      params: includeHistory ? { include_history: true } : {},
    }),
  add: (body: { kind: string; text: string; slot?: string | null }) =>
    agentHttp.post<any, MemoryAddResult>('/api/chat/memory', body, CFG),
  update: (id: number, body: { text: string; slot?: string | null }) =>
    agentHttp.patch<any, MemoryUpdateResult>(`/api/chat/memory/${id}`, body, CFG),
  remove: (id: number) => agentHttp.delete<any, { ok: boolean; id: number }>(`/api/chat/memory/${id}`, CFG),
  forgetAll: () => agentHttp.post<any, { ok: boolean; deleted: number }>('/api/chat/memory/forget-all', {}, CFG),
}
