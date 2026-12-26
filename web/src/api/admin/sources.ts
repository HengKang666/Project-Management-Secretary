import { agentHttp } from '../client'
import { APP_BASE } from '../base'

/**
 * 管理后台 · 数据源（DATA-01）：`/api/office/admin/sources*`。
 * 字段与 `server/app/office/admin_data_api.py` 对齐；凭证值不进前端（config 已打码，credential_ref 只是引用名）。
 */
const CFG = { baseURL: APP_BASE || '/' }
const P = '/api/office/admin'

export const SOURCE_KINDS = ['api', 'db', 'file'] as const
export const SOURCE_KIND_LABEL: Record<string, string> = {
  api: '接口',
  db: '只读库',
  file: '文件',
  mq: '中台消息（预留）',
  rpa: 'RPA（预留）',
}
export const SOURCE_STATUSES = ['draft', 'testing', 'active', 'disabled'] as const
export const SOURCE_STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  testing: '测试中',
  active: '已启用',
  disabled: '已停用',
}
export const SOURCE_STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  testing: 'blue',
  active: 'green',
  disabled: 'red',
}

export interface DataSource {
  id: number
  code: string
  name: string
  kind: string
  config: Record<string, any>
  credential_ref: string
  network_zone: string
  owner_login: string
  enabled: number | boolean
  status: string
  last_test_at?: string | null
  last_test_ok?: boolean | null
  last_test_msg?: string | null
  readonly_warning?: string
  created_by?: string
  created_at?: string | null
  updated_at?: string | null
}

export interface SourceListResult {
  items: DataSource[]
  total: number
  limit: number
  offset: number
  warning?: string
}

export interface SourceInput {
  code: string
  name?: string
  kind: string
  config: Record<string, any>
  credential_ref?: string
  network_zone?: string
  owner_login?: string
  enabled?: boolean
  status?: string
}

export type SourcePatch = Partial<Omit<SourceInput, 'code'>> & { code?: string }

export interface SourceTestResult {
  ok: boolean
  message: string
  elapsed_ms: number
  warning: string
}

export interface IntrospectField {
  source_name: string
  display_name?: string
  dtype?: string
  semantic_role?: string
  unit?: string
  nullable?: boolean
  pk?: boolean
  watermark?: boolean
  sensitive_level?: string
  mask_rule?: string
  description?: string
  sort_no?: number
  mapped_object_type?: string
  mapped_object_field?: string
}

export interface IntrospectDataset {
  id: number
  code: string
  name: string
  kind: string
  locator: Record<string, any>
  status: string
  created: boolean
  fields: IntrospectField[]
}

export interface IntrospectResult {
  datasets: IntrospectDataset[]
  created: number
  existing: number
  warning?: string
  source_id: number
}

export interface AccessPackFieldUpdate {
  dataset_id: number
  dataset_code?: string
  source_name: string
  changes: Record<string, string>
}

export interface AccessPackObjectMap {
  id?: number
  object_type?: string
  dataset_id?: number
  dataset_code?: string
  source_field?: string
  source_value?: string
  canonical_key?: string
  canonical_name?: string
  reason?: string
  message?: string
}

export interface AccessPackMetric {
  id?: number
  version_id?: number
  metric_id?: number
  code?: string
  name?: string
  dataset_id?: number
  dataset_code?: string
  field?: string
  formula?: string
  status?: string
  reason?: string
}

export interface AccessPackAcceptance {
  id?: number
  metric_id?: number
  metric_code?: string
  question?: string
  expected?: { pending?: boolean; expect?: { value?: unknown }; computed_by?: string; note?: string } | null
  pending?: boolean
  reason?: string
  existing_question_id?: number
}

export interface AccessPackResult {
  source_id: number
  source_code: string
  datasets: { id: number; code: string; name: string; kind: string; status: string }[]
  fields: { updated: AccessPackFieldUpdate[]; unchanged: number }
  created: {
    object_maps: AccessPackObjectMap[]
    metrics: AccessPackMetric[]
    acceptance_questions: AccessPackAcceptance[]
  }
  skipped: {
    object_maps: AccessPackObjectMap[]
    metrics: AccessPackMetric[]
    acceptance_questions: AccessPackAcceptance[]
  }
  notes: string[]
}

export const sourceAdminApi = {
  list: (params: { kind?: string; status?: string; enabled?: boolean; q?: string; limit?: number; offset?: number }) =>
    agentHttp.get<any, SourceListResult>(`${P}/sources`, { ...CFG, params }),
  create: (body: SourceInput) => agentHttp.post<any, DataSource>(`${P}/sources`, body, CFG),
  get: (id: number) => agentHttp.get<any, DataSource>(`${P}/sources/${id}`, CFG),
  update: (id: number, body: SourcePatch) => agentHttp.patch<any, DataSource>(`${P}/sources/${id}`, body, CFG),
  remove: (id: number) => agentHttp.delete<any, { ok: boolean; id: number }>(`${P}/sources/${id}`, CFG),
  test: (id: number) => agentHttp.post<any, SourceTestResult>(`${P}/sources/${id}/test`, {}, CFG),
  introspect: (id: number) => agentHttp.post<any, IntrospectResult>(`${P}/sources/${id}/introspect`, {}, CFG),
  draftAccessPack: (id: number) =>
    agentHttp.post<any, AccessPackResult>(`${P}/sources/${id}/draft-access-pack`, {}, CFG),
}
