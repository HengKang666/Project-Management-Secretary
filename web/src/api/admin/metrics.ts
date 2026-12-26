import { agentHttp } from '../client'
import { APP_BASE } from '../base'

/**
 * 管理后台 · 指标口径 / 版本 / 验收问题（DATA-01）：`/api/office/admin/metrics*`、`/acceptance-questions*`。
 * 字段与 `server/app/office/admin_data_api.py` 对齐；不编字段。
 */
const CFG = { baseURL: APP_BASE || '/' }
const P = '/api/office/admin'

export const METRIC_STATUSES = ['draft', 'active', 'retired'] as const
export const METRIC_STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  active: '生效',
  retired: '已退役',
}
export const METRIC_STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  active: 'green',
  retired: 'red',
}

export const VERSION_STATUSES = ['draft', 'confirmed', 'published', 'retired'] as const
export const VERSION_STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  confirmed: '已确认',
  published: '已发布',
  retired: '已退役',
}
export const VERSION_STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  confirmed: 'blue',
  published: 'green',
  retired: 'red',
}

export const ACCEPT_SCOPES = ['metric', 'dataset', 'rule', 'tool'] as const
export const ACCEPT_SCOPE_LABEL: Record<string, string> = {
  metric: '指标口径',
  dataset: '数据集',
  rule: '规则',
  tool: '工具',
}
export const FILTER_OPS = ['=', '!=', '>', '>=', '<', '<=', 'in', 'not_in', 'between', 'is_null', 'is_not_null'] as const

export interface MetricDef {
  id: number
  code: string
  name: string
  category: string
  definition: string
  owner_login: string
  status: string
  current_version_id: number | null
  current_version_no?: number | null
  unit?: string | null
  created_by?: string
  created_at?: string | null
  updated_at?: string | null
}

export interface MetricVersion {
  id: number
  metric_id: number
  version_no: number
  status: string
  formula: string
  source_refs: { dataset_id?: number; dataset_code?: string; role?: string }[]
  dimensions: (string | Record<string, any>)[]
  filters: { field: string; op: string; value?: any }[]
  time_field: string
  org_field: string
  unit: string
  frequency: string
  synonyms: string[]
  owner_login: string
  confirmed_by?: string | null
  confirmed_at?: string | null
  published_by?: string | null
  published_at?: string | null
  effective_from?: string | null
  change_note: string
  created_at?: string | null
  updated_at?: string | null
}

export interface MetricDetail extends MetricDef {
  versions: MetricVersion[]
}

export interface MetricListResult {
  items: MetricDef[]
  total: number
  limit: number
  offset: number
}

export interface MetricInput {
  code: string
  name?: string
  category?: string
  definition?: string
  owner_login?: string
  status?: string
}

export interface MetricPatchInput {
  name?: string
  category?: string
  definition?: string
  owner_login?: string
  status?: string
}

export interface MetricVersionInput {
  formula: string
  source_refs: { dataset_id: number; role?: string }[]
  dimensions: string[]
  filters: { field: string; op: string; value?: any }[]
  time_field: string
  org_field: string
  unit: string
  frequency: string
  synonyms: string[]
  owner_login: string
  change_note: string
}

export interface PublishResult {
  metric: MetricDef
  version: MetricVersion
  batch_id: string
  releases: unknown[]
  active: unknown[]
  release: unknown
}

export interface AcceptanceQuestion {
  id: number
  scope_type: string
  scope_id: number | null
  question: string
  expected: Record<string, any>
  enabled: number | boolean
  owner_login: string
  last_run: AcceptanceRun | null
  last_run_at?: string | null
  created_at?: string | null
  updated_at?: string | null
}

export interface AcceptanceCheck {
  key: string
  expected: any
  actual: any
  passed: boolean
  message?: string
}

export interface AcceptanceRun {
  passed: boolean
  ok: boolean
  checks?: AcceptanceCheck[]
  expected?: Record<string, any>
  result?: Record<string, any> | null
  metric_code?: string
  error?: { code?: string; message?: string; status?: number }
  id?: number
  question?: string
  scope_type?: string
  scope_id?: number | null
}

export interface AcceptanceListResult {
  items: AcceptanceQuestion[]
  total: number
  limit: number
  offset: number
}

export interface AcceptanceInput {
  scope_type: string
  scope_id?: number | null
  question: string
  expected: Record<string, any>
  enabled: boolean
  owner_login?: string
}

export type AcceptancePatch = Partial<AcceptanceInput>

export const metricAdminApi = {
  list: (params: { status?: string; q?: string; limit?: number; offset?: number }) =>
    agentHttp.get<any, MetricListResult>(`${P}/metrics`, { ...CFG, params }),
  create: (body: MetricInput) => agentHttp.post<any, MetricDef>(`${P}/metrics`, body, CFG),
  get: (id: number) => agentHttp.get<any, MetricDetail>(`${P}/metrics/${id}`, CFG),
  update: (id: number, body: MetricPatchInput) =>
    agentHttp.patch<any, MetricDef>(`${P}/metrics/${id}`, body, CFG),
  versions: (id: number) =>
    agentHttp.get<any, { items: MetricVersion[]; total: number }>(`${P}/metrics/${id}/versions`, CFG),
  createVersion: (id: number, body: MetricVersionInput) =>
    agentHttp.post<any, MetricVersion>(`${P}/metrics/${id}/versions`, body, CFG),
  confirmVersion: (id: number, versionId: number, note = '') =>
    agentHttp.post<any, MetricVersion>(`${P}/metrics/${id}/versions/${versionId}/confirm`, { note }, CFG),
  publish: (id: number, body: { version_id?: number; note?: string }) =>
    agentHttp.post<any, PublishResult>(`${P}/metrics/${id}/publish`, body, CFG),
  acceptanceList: (params: { scope_type?: string; scope_id?: number; enabled?: boolean; limit?: number; offset?: number }) =>
    agentHttp.get<any, AcceptanceListResult>(`${P}/acceptance-questions`, { ...CFG, params }),
  createAcceptance: (body: AcceptanceInput) =>
    agentHttp.post<any, AcceptanceQuestion>(`${P}/acceptance-questions`, body, CFG),
  updateAcceptance: (id: number, body: AcceptancePatch) =>
    agentHttp.patch<any, AcceptanceQuestion>(`${P}/acceptance-questions/${id}`, body, CFG),
  deleteAcceptance: (id: number) =>
    agentHttp.delete<any, { ok: boolean; id: number }>(`${P}/acceptance-questions/${id}`, CFG),
  runAcceptance: (id: number) =>
    agentHttp.post<any, AcceptanceRun>(`${P}/acceptance-questions/${id}/run`, {}, CFG),
}
