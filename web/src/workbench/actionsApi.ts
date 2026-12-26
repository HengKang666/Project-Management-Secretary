import { agentHttp } from '../api/client'

/**
 * 业务动作（T15/T16/T17/T18）：草稿确认卡、编排、审计、未对账。
 * 接口在 `/api/actions/*`；金额类字段一律按后端给的字符串原样展示，不做四舍五入/换算。
 */

export type DraftStatus = 'pending' | 'submitted' | 'failed' | 'unknown' | 'expired' | 'cancelled'

export interface ActionSideItem {
  powerStationId?: number
  powerStationName?: string
  beforeAmount?: string | number
  delta?: string | number
  afterAmount?: string | number
  occupiedAmount?: string | number
}

/** 后端 build_budget_card / create_workorder_draft 拼出来的确认卡 */
export interface ActionCardData {
  action_id?: string
  title?: string
  // 预算调剂（L1）
  county_company_id?: number
  county_name?: string
  year?: string | number
  total_budget?: string | number
  transfer_amount?: string | number
  reason?: string
  out?: ActionSideItem[]
  in?: ActionSideItem[]
  items?: { powerStationId?: number; delta?: string | number }[]
  // 工单状态（L2）
  work_order_id?: number
  work_order_name?: string
  before_status?: number
  before_status_text?: string
  after_status?: number
  after_status_text?: string
  warning?: string
  params?: Record<string, any>
  // 公共
  reversible?: boolean
  reversible_text?: string
  confirm_hint?: string
  /** ACT-01：二次确认 / 风险等级 / 规则提示（旧草稿没有这些字段） */
  need_second_confirm?: boolean
  risk_level?: string
  before?: any
  after?: any
  impact?: Record<string, any>
  basis?: unknown
  rule_blocked?: boolean
  rule_findings?: unknown[]
  [k: string]: any
}

export interface ActionDraft {
  draft_id: number
  id: number
  action_id: string
  actor_login: string
  task_id: number | null
  request_id: string
  payload: Record<string, any>
  preview: any
  card: ActionCardData
  status: DraftStatus
  result: any
  receipt_id: string
  error: string
  reconcile: any
  expires_at: string | null
  created_at: string | null
  confirmed_at: string | null
  submitted_at: string | null
  task_receipt?: any
  already_submitted?: boolean
  /** ACT-01 新字段（旧草稿/旧接口可能没有） */
  run_id?: string | null
  object_type?: string
  object_id?: string
  state_hash?: string
  risk_level?: string
  need_second_confirm?: boolean
  second_confirmed_at?: string | null
  undo_tool?: string
}

/** POST /api/actions/drafts/{id}/confirm 的 body（ACT-01）：二次确认 + 最新 state_hash */
export interface ConfirmDraftBody {
  second_ack?: boolean
  state_hash?: string
}

export interface ActionUndoResult {
  draft_id: number
  original_action_id: string
  action_id: string
  status: 'undone' | string
  undo?: any
  run_id?: string | null
}

export interface ActionRunStep {
  no: number
  key: string
  title: string
  status: 'pending' | 'running' | 'done' | 'failed' | 'skipped' | 'cancelled'
  summary?: string
  error?: string
  started_at?: string
  finished_at?: string
  elapsed_ms?: number
}

export interface ActionOrchestration {
  run_id: number
  id: number
  kind: string
  actor_login: string
  alert_id: string
  alert: Record<string, any>
  task_id: number | null
  conversation_id: number | null
  status: string
  current_step: number
  steps: ActionRunStep[]
  result: Record<string, any>
  error: string
  created_at: string | null
  updated_at: string | null
}

export interface AuditItem {
  id: number
  actor_login: string
  action_id: string
  status: string
  http_status?: number | null
  params_summary: string
  result_summary: string
  error: string
  elapsed_ms: number
  idempotency_key: string
  created_at: string | null
  reconciled_at?: string | null
}

export interface AuditQuery {
  login?: string
  action_id?: string
  status?: string
  from?: string
  to?: string
  limit?: number
  offset?: number
}

export interface UnreconciledItem {
  id: number
  action_id: string
  actor_login: string
  status: string
  idempotency_key: string
  params_summary: string
  result_summary: string
  error: string
  elapsed_ms: number
  reconcile: any
  created_at: string | null
  updated_at: string | null
  overdue_seconds: number
  overdue_hours: number
  over_threshold: boolean
}

export interface ActionDefPublic {
  action_id: string
  title: string
  system: string
  risk: string
  need_confirm: boolean
}

const A = '/api/actions'

export const actionsApi = {
  actions: () => agentHttp.get<any, { items: ActionDefPublic[] }>(A),
  listDrafts: () => agentHttp.get<any, { items: ActionDraft[] }>(`${A}/drafts`),
  getDraft: (id: number) => agentHttp.get<any, ActionDraft>(`${A}/drafts/${id}`),
  confirmDraft: (id: number, body: ConfirmDraftBody = {}) =>
    agentHttp.post<any, ActionDraft>(`${A}/drafts/${id}/confirm`, body),
  cancelDraft: (id: number) => agentHttp.post<any, ActionDraft>(`${A}/drafts/${id}/cancel`, {}),
  undoDraft: (id: number) => agentHttp.post<any, ActionUndoResult>(`${A}/drafts/${id}/undo`, {}),
  listOrchestrations: () => agentHttp.get<any, { items: ActionOrchestration[] }>(`${A}/orchestrations`),
  getOrchestration: (id: number) =>
    agentHttp.get<any, ActionOrchestration>(`${A}/orchestrations/${id}`),
  confirmOrchestration: (id: number) =>
    agentHttp.post<any, ActionOrchestration>(`${A}/orchestrations/${id}/confirm`, {}),
  cancelOrchestration: (id: number) =>
    agentHttp.post<any, ActionOrchestration>(`${A}/orchestrations/${id}/cancel`, {}),
  audit: (params: AuditQuery) => agentHttp.get<any, { items: AuditItem[]; total: number; limit: number; offset: number }>(
    `${A}/audit`,
    { params }
  ),
  unreconciled: () =>
    agentHttp.get<any, { items: UnreconciledItem[]; total: number; threshold_hours: number }>(
      `${A}/unreconciled`
    ),
}
