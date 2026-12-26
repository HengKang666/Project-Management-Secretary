import { agentHttp } from '../client'
import { APP_BASE } from '../base'

/**
 * 组织标准 office.org_memory（FB-02）：
 * - 管理：`/api/office/admin/memory-standards*`（office.admin.memory）
 * - 我的建议：`/api/office/memory/standards`（登录用户只能进 pending）、`/mine`
 * 字段与 `server/app/office/org_memory.py`、`api_feedback.py` 对齐。
 */
const CFG = { baseURL: APP_BASE || '/' }

export const ORG_MEMORY_STATUSES = ['pending', 'published', 'retired'] as const
export const ORG_MEMORY_STATUS_LABEL: Record<string, string> = {
  pending: '待审核',
  published: '已发布',
  retired: '已停用',
}
export const ORG_MEMORY_STATUS_COLOR: Record<string, string> = {
  pending: 'orange',
  published: 'green',
  retired: 'default',
}
export const ORG_MEMORY_KINDS = ['standard', 'preference', 'fact'] as const
export const ORG_MEMORY_KIND_LABEL: Record<string, string> = {
  standard: '标准',
  preference: '偏好',
  fact: '事实',
}

export interface OrgMemoryRow {
  id: number
  kind: string
  text: string
  role_codes: string[]
  org_scope: Record<string, any>
  source_memory_id?: number | null
  status: string
  version_no: number
  superseded_by?: number | null
  published_by?: string
  published_at?: string | null
  created_by?: string
  created_at?: string | null
  updated_at?: string | null
  rolled_back_from?: number
}

export interface OrgMemoryListResult {
  items: OrgMemoryRow[]
  total: number
  limit: number
  offset: number
}

export interface OrgMemoryQuery {
  status?: string
  kind?: string
  limit?: number
  offset?: number
}

export interface OrgMemoryInput {
  kind?: string
  text: string
  role_codes?: string[]
  org_scope?: Record<string, any>
  source_memory_id?: number
  replaces_id?: number
}

export type OrgMemoryPatchInput = Partial<Omit<OrgMemoryInput, 'replaces_id' | 'source_memory_id'>>

export interface OrgMemoryPublishInput {
  note?: string
  replaces_id?: number
}

export const memoryStandardsAdminApi = {
  list: (params: OrgMemoryQuery) =>
    agentHttp.get<any, OrgMemoryListResult>('/api/office/admin/memory-standards', { ...CFG, params }),
  get: (id: number) =>
    agentHttp.get<any, OrgMemoryRow>(`/api/office/admin/memory-standards/${id}`, CFG),
  create: (body: OrgMemoryInput) =>
    agentHttp.post<any, OrgMemoryRow>('/api/office/admin/memory-standards', body, CFG),
  update: (id: number, body: OrgMemoryPatchInput) =>
    agentHttp.patch<any, OrgMemoryRow>(`/api/office/admin/memory-standards/${id}`, body, CFG),
  publish: (id: number, body: OrgMemoryPublishInput) =>
    agentHttp.post<any, OrgMemoryRow>(`/api/office/admin/memory-standards/${id}/publish`, body, CFG),
  retire: (id: number, body: OrgMemoryPublishInput) =>
    agentHttp.post<any, OrgMemoryRow>(`/api/office/admin/memory-standards/${id}/retire`, body, CFG),
  rollback: (id: number, body: OrgMemoryPublishInput) =>
    agentHttp.post<any, OrgMemoryRow>(`/api/office/admin/memory-standards/${id}/rollback`, body, CFG),
}

export const memoryStandardsMineApi = {
  submit: (body: OrgMemoryInput) =>
    agentHttp.post<any, OrgMemoryRow>('/api/office/memory/standards', body, CFG),
  mine: (params: { limit?: number; offset?: number }) =>
    agentHttp.get<any, OrgMemoryListResult>('/api/office/memory/standards/mine', { ...CFG, params }),
}
