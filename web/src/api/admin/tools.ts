import { agentHttp } from '../client'
import { APP_BASE } from '../base'

/**
 * 管理后台 · 工具登记 / 策略（ACT-01）：`/api/office/admin/tools*`。
 * 字段与 `server/app/office/admin_tools_api.py` 对齐；不编字段。
 */
const CFG = { baseURL: APP_BASE || '/' }
const P = '/api/office/admin'

/** 与 office.constants.FUNCTION_CODES 一致 */
export const TOOL_FUNCTION_CODES = [
  'office.home',
  'office.chat',
  'office.module.data_query',
  'office.module.analysis',
  'office.module.prescreen',
  'office.module.alert',
  'office.module.writing',
  'office.module.action',
  'office.module.task',
  'office.module.kb',
  'office.admin.config',
  'office.admin.audit',
  'office.admin.feedback',
  'office.admin.eval',
  'office.admin.memory',
] as const

export const TOOL_RISKS = ['L0', 'L1', 'L2', 'L3'] as const
export const TOOL_RISK_LABEL: Record<string, string> = {
  L0: 'L0 只读',
  L1: 'L1 低',
  L2: 'L2 中',
  L3: 'L3 高',
}
export const TOOL_RISK_COLOR: Record<string, string> = {
  L0: 'green',
  L1: 'blue',
  L2: 'orange',
  L3: 'red',
}
export const TOOL_KINDS = ['read', 'write'] as const
export const TOOL_KIND_LABEL: Record<string, string> = { read: '只读', write: '写' }
export const TOOL_STATUSES = ['draft', 'testing', 'active', 'disabled'] as const
export const TOOL_STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  testing: '测试中',
  active: '生效',
  disabled: '已停用',
}
export const TOOL_STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  testing: 'blue',
  active: 'green',
  disabled: 'red',
}
export const POLICY_SUBJECT_TYPES = ['all', 'role', 'user', 'function'] as const
export const POLICY_SUBJECT_LABEL: Record<string, string> = {
  all: '全体（all）',
  role: '角色（role）',
  user: '用户（user）',
  function: '功能码（function）',
}

export interface ToolPolicy {
  id: number
  tool_id: number
  subject_type: string
  subject_value: string
  allow: boolean
  max_batch: number
  require_second_confirm: boolean
  rate_limit: Record<string, any>
  effective_from: string | null
  effective_to: string | null
  enabled: boolean | number
  updated_by?: string
  created_at?: string | null
  updated_at?: string | null
}

export interface ToolRow {
  id: number
  action_id: string
  title: string
  system: string
  kind: string
  risk: string
  need_confirm: boolean
  http: Record<string, any>
  params_schema: Record<string, any>
  response_schema: Record<string, any>
  timeout_s: number
  idempotency: string
  permission_code: string
  function_code: string
  audit_code: string
  reconcile: Record<string, any> | null
  object_type: string
  object_id_field: string
  read_tool_code: string
  read_params: Record<string, any>
  undo_tool_code: string
  reversible: boolean
  second_confirm_rule: Record<string, any>
  builtin: boolean
  enabled: boolean
  status: string
  version_no: number
  owner_login?: string
  created_by?: string
  created_at?: string | null
  updated_at?: string | null
  policies?: ToolPolicy[]
}

export interface ToolListResult {
  items: ToolRow[]
  total: number
}

/** POST /tools / PATCH /tools/{id} 允许字段（action_id 仅创建时可填；builtin 不可改） */
export interface ToolInput {
  action_id?: string
  title?: string
  system?: string
  kind?: string
  risk?: string
  need_confirm?: boolean
  http?: Record<string, any>
  params_schema?: Record<string, any>
  response_schema?: Record<string, any>
  timeout_s?: number
  idempotency?: string
  permission_code?: string
  function_code?: string
  audit_code?: string
  reconcile?: Record<string, any> | null
  object_type?: string
  object_id_field?: string
  read_tool_code?: string
  read_params?: Record<string, any>
  undo_tool_code?: string
  reversible?: boolean
  second_confirm_rule?: Record<string, any>
  status?: string
  enabled?: boolean
}

export interface ToolTestInput {
  params: Record<string, any>
  execute: boolean
}

export interface ToolTestResult {
  ok: boolean
  tool_id: number
  action_id: string
  validated: boolean
  called: boolean
  message?: string
  result?: Record<string, any>
  error?: { code?: string; message?: string }
}

export interface PolicyInput {
  subject_type: string
  subject_value: string
  allow: boolean
  max_batch: number
  require_second_confirm: boolean
  rate_limit: Record<string, any>
  effective_from: string | null
  effective_to: string | null
  enabled: boolean
}

export type PolicyPatchInput = Partial<PolicyInput>

export const toolAdminApi = {
  list: () => agentHttp.get<any, ToolListResult>(`${P}/tools`, CFG),
  get: (id: number) => agentHttp.get<any, ToolRow>(`${P}/tools/${id}`, CFG),
  create: (body: ToolInput) => agentHttp.post<any, ToolRow>(`${P}/tools`, body, CFG),
  update: (id: number, body: ToolInput) => agentHttp.patch<any, ToolRow>(`${P}/tools/${id}`, body, CFG),
  publish: (id: number) => agentHttp.post<any, ToolRow & { reloaded?: any }>(`${P}/tools/${id}/publish`, {}, CFG),
  enable: (id: number) => agentHttp.post<any, ToolRow & { reloaded?: any }>(`${P}/tools/${id}/enable`, {}, CFG),
  disable: (id: number) => agentHttp.post<any, ToolRow & { reloaded?: any }>(`${P}/tools/${id}/disable`, {}, CFG),
  test: (id: number, body: ToolTestInput) =>
    agentHttp.post<any, ToolTestResult>(`${P}/tools/${id}/test`, body, CFG),
  policies: (id: number) =>
    agentHttp.get<any, { items: ToolPolicy[] }>(`${P}/tools/${id}/policies`, CFG),
  createPolicy: (id: number, body: PolicyInput) =>
    agentHttp.post<any, ToolPolicy>(`${P}/tools/${id}/policies`, body, CFG),
  updatePolicy: (id: number, policyId: number, body: PolicyPatchInput) =>
    agentHttp.patch<any, ToolPolicy>(`${P}/tools/${id}/policies/${policyId}`, body, CFG),
}
