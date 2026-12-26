import { agentHttp } from '../api/client'
import { APP_BASE } from '../api/base'

/**
 * 回答反馈（FB-01 / UI-02C）：`/api/office`。
 * 显式：POST /api/office/messages/{message_id}/feedback（也有 /runs/{run_id}/feedback）。
 * 隐式 beacon：POST /api/office/feedback/implicit，前端只发 copy / adopt（其余信号由服务端钩子写入）。
 * 字段与 server/app/office/api_feedback.py 的 FeedbackIn / ImplicitIn 对齐，不造字段。
 */
export type FeedbackType = 'useful' | 'useless' | 'correction' | 'not_found'
export type CorrectionFlavor =
  | 'correct_answer'
  | 'correct_metric'
  | 'correct_rule'
  | 'correct_mapping'
  | 'missing_doc'

export interface FeedbackPayload {
  type: FeedbackType
  content?: string
  note?: string
  flavor?: CorrectionFlavor
  reason_tags?: string[]
  target?: Record<string, string>
  expected?: string
  corrected_answer?: string
  client_token?: string
  channel?: string
}

export interface FeedbackResult {
  ok: boolean
  event_id: number
  case_id?: number | null
  case_status?: string | null
  category?: string
  target?: string
  owner_login?: string
  due_at?: string | null
  dedupe?: string
}

export interface ImplicitResult {
  ok: boolean
  event_id?: number
  signal_type?: string
  dedupe?: string
}

const CFG = { baseURL: APP_BASE || '/' }

/** 幂等 token：用同一个 token 重试不会重复落事件 */
export function newFeedbackToken(): string {
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID()
    }
  } catch {
    /* 老浏览器没有 crypto.randomUUID */
  }
  return `fb-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

export const feedbackApi = {
  submitMessage: (messageId: number, body: FeedbackPayload) =>
    agentHttp.post<any, FeedbackResult>(`/api/office/messages/${messageId}/feedback`, body, CFG),
  submitRun: (runId: string, body: FeedbackPayload) =>
    agentHttp.post<any, FeedbackResult>(`/api/office/runs/${runId}/feedback`, body, CFG),
  /** 前端只发 copy / adopt；失败由调用方静默吞掉 */
  implicit: (signal: 'copy' | 'adopt', target: { messageId?: number; runId?: string }) =>
    agentHttp.post<any, ImplicitResult>(
      '/api/office/feedback/implicit',
      {
        signal_type: signal,
        message_id: target.messageId,
        run_id: target.runId,
        client_token: newFeedbackToken(),
        channel: 'im',
      },
      CFG
    ),
}

/** 把接口错误翻成人话：403/404/422 不泄露内部细节，也不暴露别人的消息是否存在 */
export function feedbackErrorText(e: any, fallback = '反馈提交失败，请稍后重试'): string {
  const code = e?.code
  if (code === 'FEEDBACK_FORBIDDEN') return '只能反馈自己的回答'
  if (code === 'FEEDBACK_TARGET_NOT_FOUND') return '这条回答已不存在或不可见'
  if (code === 'FEEDBACK_SNAPSHOT_REQUIRED') return '这条回答没有留存快照，暂时不能反馈'
  if (code === 'FEEDBACK_TYPE_INVALID') return '反馈类型不支持'
  if (code === 'FEEDBACK_BAD_CHANNEL') return '反馈渠道不正确'
  if (code === 'FEEDBACK_SIGNAL_NOT_ALLOWED') return '这类信号不会由前端上报'
  if (code === 'FEEDBACK_TARGET_REQUIRED') return '没有找到要反馈的回答'
  if (e?.status === 401) return '登录已失效，请重新登录'
  if (e?.status === 403) return '没有权限反馈这条回答'
  if (e?.status === 404) return '这条回答已不存在或不可见'
  if (e?.status === 422) return '这条回答暂时不能反馈（缺少可复盘的回答存档）'
  if (e?.status === 400) return '反馈内容不符合要求，请检查后重试'
  if (e?.status && e.status >= 500) return '反馈服务暂时不可用，请稍后重试'
  return fallback
}
