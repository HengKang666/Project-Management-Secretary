import { agentHttp } from '../client'
import { APP_BASE } from '../base'

/**
 * 管理后台 · 审计 / 回放 / 配置缺口 / 汇总 / 异常（ADM-01 / RUN-01）。
 * 字段与 `server/app/office/admin_audit_api.py`、`api_modules.py` 对齐；不编字段。
 */
const CFG = { baseURL: APP_BASE || '/' }
const A = '/api/office/admin'

export const AUDIT_SOURCES = ['all', 'action_run', 'audit_log'] as const
export const AUDIT_SOURCE_LABEL: Record<string, string> = {
  all: '全部',
  action_run: '动作执行（action_run）',
  audit_log: '审计日志（audit_log）',
}
export const AUDIT_STATUSES = ['success', 'failed', 'denied', 'cancelled', 'running'] as const
export const RUN_STATUSES = ['done', 'failed', 'stopped', 'running'] as const
export const GAP_STATUSES = ['open', 'resolved', 'ignored'] as const
export const GAP_STATUS_LABEL: Record<string, string> = {
  open: '待处理',
  resolved: '已解决',
  ignored: '已忽略',
}
export const GAP_STATUS_COLOR: Record<string, string> = {
  open: 'orange',
  resolved: 'green',
  ignored: 'default',
}
export const GAP_KINDS = ['metric', 'route', 'dataset', 'rule', 'doc', 'tool', 'object'] as const
export const ANOMALY_CATEGORIES = ['token_replay', 'token_invalid', 'batch', 'forbidden', 'other'] as const
export const ANOMALY_CATEGORY_LABEL: Record<string, string> = {
  token_replay: '令牌重放',
  token_invalid: '令牌无效',
  batch: '批量调用',
  forbidden: '越权拒绝',
  other: '其它',
}

export interface AdminSummary {
  generated_at?: string
  health?: { ok?: boolean; schema?: string; tables?: number; expected?: number; missing?: string[]; function_grants?: number }
  counts?: Record<string, Record<string, number | null> | null>
  releases?: { active?: any[]; recent?: any[] }
  gaps?: { open?: number | null; by_kind?: Record<string, number> }
  unreconciled?: { count?: number | null }
  alerts?: { total?: number | null; unread?: number | null }
  anomalies?: { window_hours?: number; fail_threshold?: number; counts?: Record<string, number | null> }
  runs?: { total?: number | null; last_24h?: number | null; failed_last_24h?: number | null }
  [key: string]: any
}

export interface AuditGate {
  gate_no: number
  gate_code: string
  status: string
  detail?: any
  created_at?: string | null
}

export interface AuditItem {
  source: string
  id: number
  at?: string | null
  actor?: string
  action?: string
  object_type?: string
  object_id?: string | number
  object_name?: string
  status?: string
  run_id?: string | null
  detail?: any
  draft_id?: number | null
  token_id?: number | null
  batch_id?: string | null
  idempotency_key?: string
  http_status?: number | null
  elapsed_ms?: number | null
  params_summary?: string
  result_summary?: string
  error?: string
  before_snapshot?: any
  after_snapshot?: any
  reconcile?: any
  reconciled_at?: string | null
  gates?: AuditGate[]
}

export interface AuditQuery {
  login?: string
  action?: string
  object?: string
  object_type?: string
  object_id?: string
  status?: string
  from?: string
  to?: string
  source?: string
  limit?: number
  offset?: number
}

export interface AuditListResult {
  items: AuditItem[]
  total: number
  counts: { action_run: number; audit_log: number }
  limit: number
  offset: number
  source: string
}

export interface AdminRunRoute {
  route_code?: string
  intent_code?: string
  intent_rule_code?: string
  intent_rule_id?: number | null
  confidence?: number | null
  matched_by?: string
  module?: string
  status?: string
  missing_slots?: string[]
}

export interface AdminRunItem {
  id: string
  session_id?: string
  user_id?: number
  user_login?: string
  model?: string
  status?: string
  error?: string
  tokens?: number
  ms?: number
  created_at?: string | null
  finished_at?: string | null
  conversation_id?: number | null
  chat_message_id?: number | null
  intent_code?: string
  intent_rule_id?: number | null
  confidence?: number | null
  release_batch_id?: string | null
  context_version?: Record<string, any> | null
  route?: AdminRunRoute
  answer_text?: string
  citations_count?: number
  guard?: string
  unsure?: boolean
}

export interface AdminRunQuery {
  login?: string
  user_id?: number
  intent_code?: string
  module?: string
  status?: string
  from?: string
  to?: string
  q?: string
  limit?: number
  offset?: number
}

export interface AdminRunListResult {
  items: AdminRunItem[]
  total: number
  limit: number
  offset: number
}

export interface ReplayResult {
  run: Record<string, any>
  route_trace?: Record<string, any>
  spans?: any[]
  citations?: any[]
  module_runs?: any[]
  actions?: any[]
  release?: { release_batch_id?: string | null; domains?: any[]; context_version?: any }
  answer_snapshot?: Record<string, any>
  replay?: boolean
  route?: Record<string, any>
}

export interface ConfigGapRow {
  id: number
  run_id?: string | null
  user_id?: number | null
  user_login?: string
  question?: string
  missing_kind?: string
  missing_ref?: string
  detail?: any
  status: string
  resolved_by?: string
  resolved_at?: string | null
  created_at?: string | null
  updated_at?: string | null
  claimed_by?: string
}

export interface ConfigGapListResult {
  items: ConfigGapRow[]
  total: number
  limit: number
  offset: number
  counts: { open: number; resolved: number; ignored: number; by_kind: Record<string, number> }
}

export interface ConfigGapQuery {
  status?: string
  kind?: string
  q?: string
  limit?: number
  offset?: number
}

export interface GapPatchInput {
  status?: 'open' | 'resolved' | 'ignored' | 'claimed'
  claim?: boolean
}

export interface AnomalyItem {
  category: string
  source: string
  id: number
  at?: string | null
  actor?: string
  action?: string
  status?: string
  object_type?: string
  object_id?: string
  object_name?: string
  detail?: any
}

export interface AnomaliesResult {
  window_hours: number
  since?: string | null
  fail_threshold: number
  counts: Record<string, number | null>
  items: AnomalyItem[]
  items_total: number
  frequent_failed: { actor_login?: string; action_id?: string; count: number; last_at?: string | null }[]
  alerts: { total?: number | null; unread?: number | null; items: any[] }
}

export interface AnomaliesQuery {
  hours?: number
  fail_threshold?: number
  category?: string
  limit?: number
  offset?: number
}

export const auditAdminApi = {
  summary: () => agentHttp.get<any, AdminSummary>(`${A}/summary`, CFG),
  audit: (params: AuditQuery) => agentHttp.get<any, AuditListResult>(`${A}/audit`, { ...CFG, params }),
  runs: (params: AdminRunQuery) => agentHttp.get<any, AdminRunListResult>(`${A}/runs`, { ...CFG, params }),
  replay: (runId: string) =>
    agentHttp.get<any, ReplayResult>(`/api/office/runs/${runId}/replay`, CFG),
  gaps: (params: ConfigGapQuery) =>
    agentHttp.get<any, ConfigGapListResult>(`${A}/config-gaps`, { ...CFG, params }),
  patchGap: (id: number, body: GapPatchInput) =>
    agentHttp.patch<any, ConfigGapRow>(`${A}/config-gaps/${id}`, body, CFG),
  anomalies: (params: AnomaliesQuery) =>
    agentHttp.get<any, AnomaliesResult>(`${A}/anomalies`, { ...CFG, params }),
}
