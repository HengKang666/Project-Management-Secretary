import { agentHttp } from '../client'
import { APP_BASE } from '../base'

/**
 * 管理后台 · 规则定义 / 版本 / 确认 / 发布 / 预警 dry-run 扫描（DATA-02）：
 * `/api/office/admin/rules*`、`/api/office/admin/alerts/scan`。
 * 字段与 `server/app/office/admin_rules_api.py` 对齐；不编字段。
 */
const CFG = { baseURL: APP_BASE || '/' }
const P = '/api/office/admin'

export const RULE_KINDS = ['prescreen', 'alert', 'quality'] as const
export const RULE_KIND_LABEL: Record<string, string> = {
  prescreen: '预审',
  alert: '预警',
  quality: '质量',
}
export const RULE_KIND_COLOR: Record<string, string> = {
  prescreen: 'blue',
  alert: 'orange',
  quality: 'purple',
}
export const RULE_STATUSES = ['draft', 'active', 'retired'] as const
export const RULE_STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  active: '生效',
  retired: '已退役',
}
export const RULE_STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  active: 'green',
  retired: 'red',
}
export const RULE_VERSION_STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  confirmed: '已确认',
  published: '已发布',
  retired: '已退役',
}
export const RULE_VERSION_STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  confirmed: 'blue',
  published: 'green',
  retired: 'red',
}
export const RULE_SEVERITIES = ['info', 'warn', 'critical'] as const
export const RULE_SEVERITY_LABEL: Record<string, string> = {
  info: '提示',
  warn: '警告',
  critical: '严重',
}
export const RULE_SEVERITY_COLOR: Record<string, string> = {
  info: 'blue',
  warn: 'orange',
  critical: 'red',
}
/** 与 office/rules.py OPS 一致 */
export const CONDITION_OPS = ['=', '!=', '<>', '>', '>=', '<', '<=', 'in', 'not_in', 'between', 'is_null'] as const

export interface RuleDef {
  id: number
  code: string
  name: string
  kind: string
  scope: Record<string, any>
  owner_login: string
  status: string
  current_version_id: number | null
  current_version_no?: number | null
  current_severity?: string | null
  created_at?: string | null
  updated_at?: string | null
}

export interface RuleVersion {
  id: number
  rule_id: number
  version_no: number
  status: string
  condition: Record<string, any>
  threshold: any
  severity: string
  message_template: string
  suggestion: string
  basis_doc_id: number | null
  basis_clause: string
  trigger: Record<string, any>
  measure_refs: any[]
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

export interface RuleDetail extends RuleDef {
  versions: RuleVersion[]
}

export interface RuleListResult {
  items: RuleDef[]
  total: number
  limit: number
  offset: number
}

export interface RuleInput {
  code: string
  name?: string
  kind?: string
  scope?: Record<string, any>
  owner_login?: string
  status?: string
}

export interface RulePatchInput {
  name?: string
  kind?: string
  scope?: Record<string, any>
  owner_login?: string
  status?: string
}

export interface RuleVersionInput {
  condition: Record<string, any>
  threshold: any
  severity: string
  message_template: string
  suggestion: string
  basis_doc_id: number | null
  basis_clause: string
  trigger: Record<string, any>
  measure_refs: any[]
  owner_login: string
  effective_from: string | null
  change_note: string
}

export interface RulePublishResult {
  rule: RuleDef
  version: RuleVersion
  batch_id: string
  releases: unknown[]
  active: unknown[]
  release: unknown
}

export interface AlertScanHit {
  rule_code: string
  rule_name: string
  rule_id: number
  rule_version: number
  version_id: number
  severity: string
  owner_login: string
  object: string
  date: string
  dedupe_key: string
  actual: any
  threshold: any
  message: string
  suggestion: string
  basis?: Record<string, any>
  hit: boolean
  created: boolean
  duplicate: boolean
  task_id: number | null
}

export interface AlertScanError {
  rule_code?: string
  rule_version?: number
  owner_login?: string
  object?: string
  error?: { status?: number; code?: string; message?: string }
  [k: string]: any
}

export interface AlertScanResult {
  status: string
  message?: string
  dry_run: boolean
  scanned_rules: number
  evaluated: number
  hits: number
  created: number
  skipped: number
  items: AlertScanHit[]
  errors: AlertScanError[]
  notify?: { sent: number; skipped: number; failed: number; errors?: unknown[] }
  skipped_rules?: string[]
  run_id?: string
  date?: string
}

export const ruleAdminApi = {
  list: (params: { kind?: string; status?: string; q?: string; limit?: number; offset?: number }) =>
    agentHttp.get<any, RuleListResult>(`${P}/rules`, { ...CFG, params }),
  create: (body: RuleInput) => agentHttp.post<any, RuleDef>(`${P}/rules`, body, CFG),
  get: (id: number) => agentHttp.get<any, RuleDetail>(`${P}/rules/${id}`, CFG),
  update: (id: number, body: RulePatchInput) => agentHttp.patch<any, RuleDef>(`${P}/rules/${id}`, body, CFG),
  remove: (id: number) => agentHttp.delete<any, { ok: boolean; id: number }>(`${P}/rules/${id}`, CFG),
  versions: (id: number) => agentHttp.get<any, { items: RuleVersion[]; total: number }>(`${P}/rules/${id}/versions`, CFG),
  createVersion: (id: number, body: RuleVersionInput) =>
    agentHttp.post<any, RuleVersion>(`${P}/rules/${id}/versions`, body, CFG),
  confirmVersion: (id: number, versionId: number, note = '') =>
    agentHttp.post<any, RuleVersion>(`${P}/rules/${id}/versions/${versionId}/confirm`, { note }, CFG),
  publish: (id: number, body: { version_id?: number; note?: string }) =>
    agentHttp.post<any, RulePublishResult>(`${P}/rules/${id}/publish`, body, CFG),
  scan: (body: { dry_run?: boolean; rule_code?: string | null; force?: boolean }) =>
    agentHttp.post<any, AlertScanResult>(`${P}/alerts/scan`, { dry_run: true, force: true, ...body }, CFG),
}
