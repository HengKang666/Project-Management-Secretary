import { agentHttp } from '../client'
import { APP_BASE } from '../base'

/**
 * 管理后台 · 业务系统 / 标准业务系统接入包（二轮 AP-01）。
 * 路径与字段对齐 `server/app/office/admin_packages_api.py`、`packages.py`（`/api/office/admin/...`）。
 * 凭证值只在提交时经过前端内存，接口只回 `credential_refs` / `credentials_configured` 逻辑名，不回显明文。
 */
const CFG = { baseURL: APP_BASE || '/' }
const P = '/api/office/admin'

export interface BizSystem {
  id: number
  code: string
  name: string
  owner_login: string
  description: string
  env: string
  status: string
  enabled: number | boolean
  current_package_id?: number | null
  created_by?: string
  created_at?: string | null
  updated_at?: string | null
  dataset_count?: number
  metric_count?: number
  case_count?: number
  api_count?: number
  rule_count?: number
}

export interface SystemItem {
  item_type: string
  item_id?: number | null
  item_key: string
  item_name: string
}

export interface SystemPackageVersion {
  id: number
  version_no: number
  scan_status: string
  import_status: string
  created_by?: string
  created_at?: string | null
  scanned_at?: string | null
  imported_at?: string | null
  filename?: string
}

export interface BizSystemDetail extends BizSystem {
  items?: Record<string, SystemItem[]>
  packages?: SystemPackageVersion[]
}

export interface SystemListResult {
  items: BizSystem[]
  total: number
  limit: number
  offset: number
}

export interface SystemPatch {
  name?: string
  owner_login?: string
  description?: string
  env?: string
  status?: string
  enabled?: boolean
}

export interface PackageConnection {
  key: string
  type: string
  credential_ref?: string
  base_url?: string
  auth?: { mode?: string; provider?: string; header?: string; scheme?: string }
  test_path?: string
  openapi_path?: string
  timeout_s?: number
  host?: string
  port?: number
  database?: string
  schema?: string
  readonly?: boolean
}

export interface PackageApi {
  key: string
  name?: string
  method?: string
  path?: string
  mode?: string
  connection?: string
  risk?: string
  confirm?: boolean
  object?: string
  permission?: string
  input?: Record<string, any>
  output?: Record<string, any>
  timeout?: number
  description?: string
}

export interface PackageTable {
  name: string
  connection?: string
  schema?: string
  object?: string
  time_field?: string
  org_fields?: Record<string, string>
  description?: string
  dataset_code?: string
}

export interface PackageMetric {
  code: string
  name?: string
  formula?: string
  table?: string
  dimensions?: string[]
  time_field?: string
  unit?: string
  synonyms?: string[]
  owner?: string
  definition?: string
  filters?: unknown[]
  description?: string
}

export interface PackageCase {
  code: string
  name?: string
  description?: string
  system?: string
  enabled?: boolean
  trigger?: Record<string, any>
  slots?: any[]
  identity?: Record<string, any>
  knowledge?: unknown[]
  read?: { action_id?: string; params?: Record<string, any> }
  validate?: unknown[]
  write?: { action_id?: string; params?: Record<string, any> }
  confirm?: Record<string, any>
  follow_up?: Record<string, any>
}

export interface PackageRule {
  code: string
  name?: string
  kind?: string
  condition?: unknown
  threshold?: unknown
  severity?: string
  message?: string
  suggestion?: string
  basis_clause?: string
  trigger?: unknown
  owner?: string
  description?: string
}

export interface PackagePermissionFunction {
  role_code?: string
  function_code?: string
  allowed?: boolean
  [key: string]: any
}

export interface PackageDataPolicy {
  subject_type?: string
  subject_value?: string
  table?: string
  metric_code?: string
  scope_kind?: string
  scope_expr?: unknown[]
  field_masks?: Record<string, string>
  row_limit?: number
  enabled?: boolean
  [key: string]: any
}

export interface PackagePermissions {
  functions?: PackagePermissionFunction[]
  data_policies?: PackageDataPolicy[]
}

export interface PackageAcceptance {
  scope_type?: string
  ref?: string
  target_code?: string
  question: string
  expected?: Record<string, any>
  pending?: boolean
  pending_note?: string
  owner?: string
}

export interface PackageDoc {
  name?: string
  path?: string
  kind?: string
  description?: string
}

export interface PackageParsed {
  package_version: number
  system: { code: string; name: string; owner?: string; description?: string; env?: string }
  connections: PackageConnection[]
  apis: PackageApi[]
  tables: PackageTable[]
  metrics: PackageMetric[]
  cases: PackageCase[]
  rules: PackageRule[]
  permissions: PackagePermissions
  acceptance_questions: PackageAcceptance[]
  docs: PackageDoc[]
}

export interface PackageAttachmentMeta {
  filename?: string
  size?: number
  sha256?: string
  metrics_parsed?: number
  [key: string]: any
}

export interface ScanConnection {
  key: string
  type: string
  ok: boolean
  message?: string
  elapsed_ms?: number
}

export interface ScanTableField {
  source_name: string
  display_name?: string
  dtype?: string
  semantic_role?: string
  sensitive_level?: string
  mapped_object_type?: string
  mapped_object_field?: string
  [key: string]: any
}

export interface ScanTable {
  name: string
  connection?: string
  dataset_code?: string
  kind?: string
  ok?: boolean
  error?: string
  fields?: ScanTableField[]
  time_field?: string
  object?: string
  [key: string]: any
}

export interface ScanSummary {
  connections?: number
  connections_ok?: number
  tables?: number
  fields?: number
  apis?: number
  metrics?: number
  cases?: number
  rules?: number
  acceptance_questions?: number
  object_maps?: number
}

export interface ScanReport {
  package_id?: number
  system_code?: string
  ok?: boolean
  connections?: ScanConnection[]
  tables?: ScanTable[]
  apis?: PackageApi[]
  metrics?: PackageMetric[]
  cases?: PackageCase[]
  rules?: PackageRule[]
  acceptance_questions?: PackageAcceptance[]
  permissions?: PackagePermissions
  docs?: PackageDoc[]
  object_maps?: any[]
  errors?: string[]
  warnings?: string[]
  summary?: ScanSummary
}

export interface ImportResult {
  package_id: number
  system_id: number
  system_code: string
  version_no: number
  batch_id?: number | null
  domains?: string[]
  created: Record<string, any[]>
  updated: Record<string, any[]>
  deferred_cases?: { code?: string; name?: string; reason?: string }[]
  case_def_ids?: Record<string, number>
  imported_apis?: string[]
  docs?: string[]
  note?: string
}

export interface PackageDetail {
  id: number
  system_id: number
  version_no: number
  spec_version?: string | number
  filename?: string
  raw_content?: string
  raw_format?: string
  sha256?: string
  parsed?: PackageParsed
  parse_status?: string
  parse_errors?: unknown
  attachments?: PackageAttachmentMeta[]
  note?: string
  scan_status?: string
  scan_result?: ScanReport | null
  scanned_at?: string | null
  import_status?: string
  import_result?: ImportResult | null
  imported_at?: string | null
  created_by?: string
  created_at?: string | null
  updated_at?: string | null
  system?: BizSystem
  credential_refs?: string[]
  credentials_configured?: string[]
  saved_credentials?: string[]
  previous_package_id?: number
}

export interface PackageSummary {
  id: number
  system_id: number
  version_no: number
  spec_version?: string
  filename?: string
  parse_status?: string
  scan_status?: string
  import_status?: string
  created_by?: string
  created_at?: string | null
  scanned_at?: string | null
  imported_at?: string | null
  note?: string
  system_code?: string
  system_name?: string
}

export interface PackageListResult {
  items: PackageSummary[]
  total: number
  limit: number
  offset: number
}

export interface PackageInput {
  content: string
  format?: string
  filename?: string
  credentials?: Record<string, string>
  attachments?: { filename: string; content_base64: string }[]
  note?: string
  auto_scan?: boolean
}

export interface ScanResponse {
  scan_result: ScanReport
  package: PackageDetail
}

export interface ImportResponse {
  import: ImportResult
  package: PackageDetail
}

export const CONNECTION_TYPE_LABEL: Record<string, string> = {
  api: 'API',
  http: 'API',
  mysql: 'MySQL 只读',
  postgres: 'PostgreSQL 只读',
}
export const SYSTEM_STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  active: '已启用',
  disabled: '已停用',
}
export const SCAN_STATUS_LABEL: Record<string, string> = {
  pending: '待扫描',
  done: '扫描通过',
  failed: '扫描失败',
}
export const IMPORT_STATUS_LABEL: Record<string, string> = {
  pending: '待确认接入',
  partial: '部分接入',
  imported: '已接入',
}

const pad = (n: number) => String(n).padStart(2, '0')
export const fmtTime = (v?: string | null): string => {
  if (!v) return '—'
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return String(v)
  const now = new Date()
  const sameDay = d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate()
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`
  if (sameDay) return `今天 ${hm}`
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`
}

export interface ApiErrInfo {
  status?: number
  code?: string
  message: string
  errors: string[]
}

export const apiErrInfo = (e: any): ApiErrInfo => ({
  status: e?.status,
  code: e?.code && e.code !== 'UNKNOWN' ? e.code : '',
  message: e?.message || '请稍后再试',
  errors: Array.isArray(e?.errors) ? e.errors.map((x: any) => String(x)) : [],
})

export const errLine = (e: ApiErrInfo): string => `${e.message}${e.code ? `（${e.code}）` : ''}`

export const bizSystemsApi = {
  list: (params?: { limit?: number; offset?: number }) =>
    agentHttp.get<any, SystemListResult>(`${P}/biz-systems`, { ...CFG, params }),
  get: (id: number) => agentHttp.get<any, BizSystemDetail>(`${P}/biz-systems/${id}`, CFG),
  patch: (id: number, body: SystemPatch) =>
    agentHttp.patch<any, BizSystem>(`${P}/biz-systems/${id}`, body, CFG),
  cases: (id: number) =>
    agentHttp.get<any, { items: any[] }>(`${P}/biz-systems/${id}/cases`, CFG),
}

export const accessPackagesApi = {
  list: (params?: { system_id?: number; status?: string; limit?: number; offset?: number }) =>
    agentHttp.get<any, PackageListResult>(`${P}/access-packages`, { ...CFG, params }),
  get: (id: number) => agentHttp.get<any, PackageDetail>(`${P}/access-packages/${id}`, CFG),
  scanReport: (id: number) => agentHttp.get<any, any>(`${P}/access-packages/${id}/scan`, CFG),
  create: (body: PackageInput) => agentHttp.post<any, PackageDetail>(`${P}/access-packages`, body, CFG),
  update: (id: number, body: PackageInput) =>
    agentHttp.put<any, PackageDetail>(`${P}/access-packages/${id}`, body, CFG),
  scan: (id: number) => agentHttp.post<any, ScanResponse>(`${P}/access-packages/${id}/scan`, {}, CFG),
  saveCredentials: (id: number, credentials: Record<string, string>) =>
    agentHttp.post<any, { saved: string[]; configured: string[] }>(
      `${P}/access-packages/${id}/credentials`,
      { credentials },
      CFG
    ),
  importPackage: (id: number) =>
    agentHttp.post<any, ImportResponse>(`${P}/access-packages/${id}/import`, {}, CFG),
}
