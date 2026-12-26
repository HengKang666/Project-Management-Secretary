import { agentHttp } from '../client'
import { APP_BASE } from '../base'

/**
 * 管理后台 · 权限（CORE-02 已上线）：`/api/office/admin/*`。
 * 字段与 `server/app/office/admin_system_api.py` 对齐，前端不造字段。
 */

/**
 * 这些页面挂在 `/admin/*` 二级路径下：`agentHttp` 的 baseURL 在根路径部署时是空串，
 * 相对 URL 会被解析到 `/admin/api/...` → 404。这里显式给以 "/" 结尾的 baseURL，
 * 带前缀部署时仍是 `${APP_BASE}/api/...`。
 */
const CFG = { baseURL: APP_BASE || '/' }
const P = '/api/office/admin'

export interface FunctionGrant {
  id: number
  role_code: string
  function_code: string
  allowed: boolean
  updated_by: string | null
  created_at: string | null
  updated_at: string | null
}

export interface FunctionGrantsResult {
  items: FunctionGrant[]
  total: number
  codes: string[]
}

export interface GrantInput {
  role_code: string
  function_code: string
  allowed: boolean
}

export interface ScopeExprItem {
  field: string
  op: string
  value_from?: string
  value?: unknown
}

export interface DataPolicy {
  id: number
  subject_type: string
  subject_value: string
  dataset_id: number | null
  metric_code: string | null
  scope_kind: string
  scope_expr: ScopeExprItem[]
  field_masks: Record<string, string>
  row_limit: number
  enabled: boolean | number
  updated_by?: string | null
  created_at?: string | null
  updated_at?: string | null
}

export interface DataPolicyQuery {
  subject_type?: string
  subject_value?: string
  dataset_id?: number
  metric_code?: string
  scope_kind?: string
  enabled?: boolean
}

export interface DataPolicyInput {
  subject_type: string
  subject_value?: string
  dataset_id?: number | null
  metric_code?: string | null
  scope_kind: string
  scope_expr?: ScopeExprItem[] | null
  field_masks?: Record<string, string>
  row_limit?: number
  enabled?: boolean
}

export interface DocPolicy {
  id: number
  doc_id: number | null
  kb_id: number | null
  subject_type: string
  subject_value: string
  effect: string
  sensitive_level: string
  enabled: boolean | number
  updated_by?: string | null
  created_at?: string | null
  updated_at?: string | null
}

export interface DocPolicyQuery {
  doc_id?: number
  kb_id?: number
  subject_type?: string
  subject_value?: string
  effect?: string
  enabled?: boolean
}

export interface DocPolicyInput {
  doc_id?: number | null
  kb_id?: number | null
  subject_type: string
  subject_value: string
  effect: string
  sensitive_level: string
  enabled?: boolean
}

/** 后端 `office.policy` 常量（UI 只用作可选项展示，提交值由后端校验） */
export const DATA_SUBJECT_TYPES = ['all', 'role', 'user', 'org'] as const
export const DATA_SCOPE_KINDS = ['all', 'dept', 'dept_tree', 'org', 'org_tree', 'unit', 'custom'] as const
export const DOC_SUBJECT_TYPES = ['role', 'user', 'org'] as const
export const DOC_EFFECTS = ['allow', 'deny'] as const
export const DOC_SENSITIVE_LEVELS = ['none', 'internal', 'sensitive', 'secret'] as const
export const CUSTOM_OPS = ['=', '!=', '>', '>=', '<', '<=', 'in', 'not_in', 'between', 'is_null'] as const
export const VALUE_FROMS = [
  'literal',
  'user.login',
  'user.dept_id',
  'user.dept_chain',
  'user.dept_subtree',
  'user.unit_ids',
  'user.station_ids',
  'user.subtree_station_ids',
  'user.roles',
] as const
export const MASK_RULES = ['none', 'hide', 'asterisk', 'last4', 'mask_middle', 'round_100'] as const

export const permissionAdminApi = {
  // 功能权限
  grants: () => agentHttp.get<any, FunctionGrantsResult>(`${P}/function-grants`, CFG),
  saveGrants: (items: GrantInput[], note = '') =>
    agentHttp.put<any, { items: FunctionGrant[]; updated: number }>(`${P}/function-grants`, { items, note }, CFG),
  patchGrant: (id: number, allowed: boolean) =>
    agentHttp.patch<any, FunctionGrant>(`${P}/function-grants/${id}`, { allowed }, CFG),

  // 数据权限
  dataPolicies: (params: DataPolicyQuery) =>
    agentHttp.get<any, { items: DataPolicy[]; total: number }>(`${P}/data-policies`, { ...CFG, params }),
  createDataPolicy: (body: DataPolicyInput) =>
    agentHttp.post<any, DataPolicy>(`${P}/data-policies`, body, CFG),
  patchDataPolicy: (id: number, body: Partial<DataPolicyInput>) =>
    agentHttp.patch<any, DataPolicy>(`${P}/data-policies/${id}`, body, CFG),
  enableDataPolicy: (id: number, enabled: boolean) =>
    agentHttp.post<any, DataPolicy>(`${P}/data-policies/${id}/${enabled ? 'enable' : 'disable'}`, {}, CFG),

  // 文档权限
  docPolicies: (params: DocPolicyQuery) =>
    agentHttp.get<any, { items: DocPolicy[]; total: number }>(`${P}/doc-policies`, { ...CFG, params }),
  createDocPolicy: (body: DocPolicyInput) =>
    agentHttp.post<any, DocPolicy>(`${P}/doc-policies`, body, CFG),
  patchDocPolicy: (id: number, body: Partial<DocPolicyInput>) =>
    agentHttp.patch<any, DocPolicy>(`${P}/doc-policies/${id}`, body, CFG),
  enableDocPolicy: (id: number, enabled: boolean) =>
    agentHttp.post<any, DocPolicy>(`${P}/doc-policies/${id}/${enabled ? 'enable' : 'disable'}`, {}, CFG),
}
