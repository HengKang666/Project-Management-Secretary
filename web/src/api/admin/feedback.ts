import { agentHttp } from '../client'
import { APP_BASE } from '../base'
import type { CasePatchInput, FeedbackCase, FeedbackEvent } from '../feedback'

/**
 * 管理后台 · 反馈处理队列（FB-01）：`/api/office/admin/feedback/*`。
 * 字段与 `server/app/office/feedback_cases.py` / `admin_feedback_api.py` 对齐。
 */
const CFG = { baseURL: APP_BASE || '/' }
const P = '/api/office/admin/feedback'

export interface CaseListQuery {
  status?: string
  owner?: string
  category?: string
  target?: string
  type?: string
  overdue?: '1'
  q?: string
  from?: string
  to?: string
  limit?: number
  offset?: number
}

export interface CaseListResult {
  items: FeedbackCase[]
  total: number
  limit: number
  offset: number
}

export interface CaseDetailResult {
  case: FeedbackCase
  events: FeedbackEvent[]
  timeline: { id: number; actor_name: string; actor_type: string; action: string; detail: Record<string, any>; result: string; created_at: string | null }[]
}

export const feedbackAdminApi = {
  list: (params: CaseListQuery) =>
    agentHttp.get<any, CaseListResult>(`${P}/cases`, { ...CFG, params }),
  detail: (id: number) => agentHttp.get<any, CaseDetailResult>(`${P}/cases/${id}`, CFG),
  patch: (id: number, body: CasePatchInput) =>
    agentHttp.patch<any, unknown>(`${P}/cases/${id}`, body, CFG),
}
