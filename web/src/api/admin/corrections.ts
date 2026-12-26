import { agentHttp } from '../client'
import { APP_BASE } from '../base'
import type { EvalCaseListResult, EvalCaseRow } from './eval'

/**
 * 管理后台 · 反馈增强（FB-02）：纠错候选 + 处理单关联评测题 + 反馈度量。
 * 字段与 `server/app/office/corrections.py`、`admin_feedback_api.py`、`feedback_metrics.py` 对齐。
 */
const CFG = { baseURL: APP_BASE || '/' }
const FB = '/api/office/admin/feedback'

export const CORRECTION_STATUSES = [
  'draft',
  'submitted',
  'reviewing',
  'approved',
  'rejected',
  'published',
  'merged',
  'superseded',
] as const
export const CORRECTION_STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  submitted: '待审核',
  reviewing: '审核中',
  approved: '已通过',
  rejected: '已驳回',
  published: '已发布',
  merged: '已合并',
  superseded: '已取代',
}
export const CORRECTION_STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  submitted: 'orange',
  reviewing: 'blue',
  approved: 'green',
  rejected: 'red',
  published: 'purple',
  merged: 'default',
  superseded: 'default',
}

export const CORRECTION_TARGET_TYPES = [
  'metric',
  'rule',
  'mapping',
  'synonym',
  'intent_rule',
  'prompt',
  'retrieval',
  'tool',
  'doc',
  'role_template',
  'config',
] as const
export const CORRECTION_KINDS = [
  '',
  'alias',
  'synonym',
  'formula',
  'threshold',
  'mapping',
  'route',
  'doc',
  'prompt',
] as const
export const CORRECTION_KIND_LABEL: Record<string, string> = {
  '': '（未指定）',
  alias: 'alias',
  synonym: 'synonym',
  formula: 'formula',
  threshold: 'threshold',
  mapping: 'mapping',
  route: 'route',
  doc: 'doc',
  prompt: 'prompt',
}

export interface CorrectionRow {
  id: number
  created_at?: string | null
  updated_at?: string | null
  case_id: number
  event_id?: number | null
  kind?: string
  target_type: string
  target_id?: number | null
  target_code?: string
  base_version?: string
  current_value?: Record<string, any> | null
  proposed_value?: Record<string, any> | null
  before_snapshot?: Record<string, any> | null
  after_snapshot?: Record<string, any> | null
  diff_hash?: string
  evidence?: Record<string, any> | null
  status: string
  proposed_by?: string
  reviewed_by?: string
  reviewed_at?: string | null
  review_note?: string
  merged_release_id?: number | null
  config_change_id?: number | null
  publish_ref?: Record<string, any> | null
}

export interface CorrectionInput {
  target_type?: string
  target_code?: string
  target_id?: number
  kind?: string
  base_version?: string
  after_snapshot?: Record<string, any>
  proposed_value?: Record<string, any>
  before_snapshot?: Record<string, any>
  evidence?: Record<string, any>
  current_value?: Record<string, any>
}

export type CorrectionPatchInput = Omit<CorrectionInput, 'target_type'>

export interface CorrectionReviewInput {
  decision: 'approve' | 'reject'
  note?: string
  merged_into?: number
}

export interface CorrectionPublishInput {
  eval_run_id?: number
  eval_result?: Record<string, any>
  passed?: boolean
  summary?: string
  reason?: string
  effective?: string
  note?: string
}

export interface CorrectionListResult {
  items: CorrectionRow[]
  total: number
}

export const correctionApi = {
  listByCase: (caseId: number) =>
    agentHttp.get<any, CorrectionListResult>(`${FB}/cases/${caseId}/corrections`, CFG),
  get: (id: number) => agentHttp.get<any, CorrectionRow>(`${FB}/corrections/${id}`, CFG),
  create: (caseId: number, body: CorrectionInput) =>
    agentHttp.post<any, CorrectionRow>(`${FB}/cases/${caseId}/corrections`, body, CFG),
  update: (id: number, body: CorrectionPatchInput) =>
    agentHttp.patch<any, CorrectionRow>(`${FB}/corrections/${id}`, body, CFG),
  submit: (id: number) => agentHttp.post<any, CorrectionRow>(`${FB}/corrections/${id}/submit`, {}, CFG),
  review: (id: number, body: CorrectionReviewInput) =>
    agentHttp.post<any, CorrectionRow>(`${FB}/corrections/${id}/review`, body, CFG),
  publish: (id: number, body: CorrectionPublishInput) =>
    agentHttp.post<any, Record<string, any>>(`${FB}/corrections/${id}/publish`, body, CFG),
  caseEvalCases: (caseId: number) =>
    agentHttp.get<any, EvalCaseListResult>(`${FB}/cases/${caseId}/eval-cases`, CFG),
  addCaseEvalCase: (caseId: number, body: Record<string, any>) =>
    agentHttp.post<any, EvalCaseRow>(`${FB}/cases/${caseId}/eval-cases`, body, CFG),
  approveEvalCase: (id: number) =>
    agentHttp.post<any, EvalCaseRow>(`${FB}/eval-cases/${id}/approve`, {}, CFG),
}

// ── 反馈度量（FB-02） ──────────────────────────────────────────────────

export interface FeedbackMetrics {
  range: { from: string | null; to: string | null }
  group_by: string
  category: string
  cards: Record<string, any>
  series: { bucket: string; values: Record<string, number> }[]
}

export interface FeedbackMetricsQuery {
  from?: string
  to?: string
  group_by?: string
  category?: string
}

export const feedbackMetricsApi = {
  get: (params: FeedbackMetricsQuery) =>
    agentHttp.get<any, FeedbackMetrics>('/api/office/feedback/metrics', { ...CFG, params }),
}
