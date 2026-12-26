import { agentHttp } from '../client'
import { APP_BASE } from '../base'
import type { IntrospectField } from './sources'

/**
 * 管理后台 · 数据集 / 字段 / 样例 / 对象映射（DATA-01）：`/api/office/admin/*`。
 */
const CFG = { baseURL: APP_BASE || '/' }
const P = '/api/office/admin'

export const DATASET_KINDS = ['db_view', 'db_table', 'api', 'file_sheet'] as const
export const DATASET_KIND_LABEL: Record<string, string> = {
  db_view: '库视图',
  db_table: '库表',
  api: '接口',
  file_sheet: '文件表',
}
export const DATASET_STATUSES = ['draft', 'active', 'disabled'] as const
export const DATASET_STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  active: '已启用',
  disabled: '已停用',
}
export const DATASET_STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  active: 'green',
  disabled: 'red',
}

export const SEMANTIC_ROLES = ['key', 'dimension', 'measure', 'time', 'text'] as const
export const SEMANTIC_ROLE_LABEL: Record<string, string> = {
  key: '主键/标识',
  dimension: '维度',
  measure: '度量',
  time: '时间',
  text: '文本',
}
export const SENSITIVE_LEVELS = ['none', 'internal', 'sensitive', 'secret'] as const
export const SENSITIVE_LEVEL_LABEL: Record<string, string> = {
  none: '无',
  internal: '内部',
  sensitive: '敏感',
  secret: '机密',
}
export const SENSITIVE_LEVEL_COLOR: Record<string, string> = {
  none: 'default',
  internal: 'blue',
  sensitive: 'orange',
  secret: 'red',
}
/** 与 office.policy.MASK_RULES 一致 */
export const MASK_RULES = ['none', 'hide', 'asterisk', 'last4', 'mask_middle', 'round_100'] as const
export const MASK_RULE_LABEL: Record<string, string> = {
  none: '不脱敏',
  hide: '隐藏（null）',
  asterisk: '全部 ***',
  last4: '保留后 4 位',
  mask_middle: '中间打码',
  round_100: '取整到百',
}

export interface DatasetRow {
  id: number
  source_id: number
  code: string
  name: string
  kind: string
  locator: Record<string, any>
  payload_schema: Record<string, any>
  default_scope: Record<string, any> | null
  owner_login: string
  enabled: number | boolean
  status: string
  created_at?: string | null
  updated_at?: string | null
  source_code?: string
  source_kind?: string
  source_name?: string
}

export interface DatasetField extends IntrospectField {
  id?: number
  dataset_id?: number
  sort_no?: number
  mapped_object_type?: string
  mapped_object_field?: string
  created_at?: string | null
  updated_at?: string | null
}

export interface DatasetDetail extends DatasetRow {
  fields: DatasetField[]
  source?: { id: number; code: string; name: string; kind: string; status: string }
}

export interface DatasetListQuery {
  source_id?: number
  kind?: string
  status?: string
  enabled?: boolean
  q?: string
  limit?: number
  offset?: number
}

export interface DatasetListResult {
  items: DatasetRow[]
  total: number
  limit: number
  offset: number
}

export interface DatasetPatchInput {
  name?: string
  kind?: string
  locator?: Record<string, any>
  payload_schema?: Record<string, any>
  default_scope?: Record<string, any> | null
  owner_login?: string
  enabled?: boolean
  status?: string
}

export interface FieldInput {
  source_name: string
  display_name?: string
  dtype?: string
  semantic_role?: string
  unit?: string
  nullable?: boolean
  pk?: boolean
  watermark?: boolean
  mapped_object_type?: string
  mapped_object_field?: string
  sensitive_level?: string
  mask_rule?: string
  description?: string
  sort_no?: number
}

export interface SampleResult {
  columns: string[]
  rows: Record<string, any>[]
  row_count: number
  warning?: string
}

export interface ObjectMapRow {
  id: number
  object_type: string
  source_dataset_id: number | null
  source_field: string
  source_value: string
  canonical_key: string
  canonical_name: string
  effective_from?: string | null
  effective_to?: string | null
  owner_login: string
  note: string
  created_at?: string | null
  updated_at?: string | null
}

export interface ObjectMapListResult {
  items: ObjectMapRow[]
  total: number
  limit: number
  offset: number
}

export interface ObjectMapInput {
  object_type: string
  source_dataset_id?: number | null
  source_field?: string
  source_value?: string
  canonical_key?: string
  canonical_name?: string
  owner_login?: string
  note?: string
}

export const datasetAdminApi = {
  list: (params: DatasetListQuery) =>
    agentHttp.get<any, DatasetListResult>(`${P}/datasets`, { ...CFG, params }),
  detail: (id: number) => agentHttp.get<any, DatasetDetail>(`${P}/datasets/${id}`, CFG),
  update: (id: number, body: DatasetPatchInput) =>
    agentHttp.patch<any, DatasetRow>(`${P}/datasets/${id}`, body, CFG),
  fields: (id: number) =>
    agentHttp.get<any, { items: DatasetField[]; total: number }>(`${P}/datasets/${id}/fields`, CFG),
  saveFields: (id: number, fields: FieldInput[]) =>
    agentHttp.post<any, { items: DatasetField[]; saved: number }>(`${P}/datasets/${id}/fields`, { fields }, CFG),
  sample: (id: number, limit = 20) =>
    agentHttp.get<any, SampleResult>(`${P}/datasets/${id}/sample`, { ...CFG, params: { limit } }),
  objectMaps: (params: { object_type?: string; source_dataset_id?: number; active?: boolean; limit?: number; offset?: number }) =>
    agentHttp.get<any, ObjectMapListResult>(`${P}/object-maps`, { ...CFG, params }),
  createObjectMap: (body: ObjectMapInput) =>
    agentHttp.post<any, ObjectMapRow>(`${P}/object-maps`, body, CFG),
  deleteObjectMap: (id: number) =>
    agentHttp.delete<any, { ok: boolean; id: number }>(`${P}/object-maps/${id}`, CFG),
}
