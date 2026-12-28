/**
 * UI-04：AI 助手新接口（AGENT-01）。
 * 非流式；平台 JWT；会话/消息只按当前账号隔离。
 */
import { agentHttp } from '../client'

export interface AssistantConversation {
  id: number
  actor_login?: string
  title: string
  created_at: string
  updated_at: string
  message_count?: number
  last_message?: string
}

export interface AssistantSource {
  tool?: string
  tool_name?: string
  business_name?: string
  service_code?: string
  system?: string
  system_code?: string
  arguments?: Record<string, unknown>
  metric?: string
  metric_name?: string
  period?: string
  unit?: string
  value?: number | string | null
  data_cutoff?: string
  data_latest?: string
  data_scope?:
    | {
        mode?: string
        description?: string
        user?: { login?: string; name?: string; administrator?: boolean } | null
      }
    | string
  time_range?: { field?: string; from?: string; to?: string } | string
  workorder?: Record<string, unknown>
  [key: string]: unknown
}

export interface AssistantToolCall {
  tool: string
  arguments?: Record<string, unknown>
  status?: string
  blocked?: boolean
  confirmation_required?: boolean
  confirmation_id?: string
  service_code?: string
  tool_name?: string
  business_name?: string
  kind?: string
  mcp_call_id?: number
  error?: string
  message?: string
  source?: AssistantSource
}

/** BE-03：写操作待确认卡（字段以实际返回为准）。 */
export interface AssistantConfirmationField {
  label: string
  value: unknown
}

export interface AssistantConfirmation {
  id: string
  confirm_id?: string
  conversation_id?: number
  status: string
  title?: string
  fields?: AssistantConfirmationField[]
  note?: string
  expires_at?: string
  created_at?: string
  confirmed_at?: string | null
  cancelled_at?: string | null
  assistant_message_id?: number
  service_name?: string
  [key: string]: unknown
}

export interface AssistantConfirmResponse {
  ok: boolean
  confirm_id: string
  status: string
  execution_status?: string
  confirmation_status?: string
  conversation_id?: number
  assistant_message_id?: number
  answer?: string
  confirmation?: AssistantConfirmation
  error?: string
}

export interface AssistantCancelResponse {
  ok: boolean
  confirm_id: string
  status: string
  confirmation_status?: string
  conversation_id?: number
  assistant_message_id?: number
  answer?: string
  confirmation?: AssistantConfirmation
}

export interface AssistantMessage {
  id: number
  conversation_id: number
  actor_login?: string
  role: string
  content: string
  tool_calls?: AssistantToolCall[]
  sources?: AssistantSource[]
  status?: string
  model?: string
  created_at: string
}

export interface AssistantErrorInfo {
  code?: string
  message?: string
}

export interface AssistantTurnResponse {
  conversation_id: number
  user_message_id?: number
  assistant_message_id?: number
  status: string
  login_required?: boolean
  answer: string
  sources?: AssistantSource[]
  tool_calls?: AssistantToolCall[]
  confirmation?: AssistantConfirmation | null
  confirmations?: AssistantConfirmation[]
  model?: string
  steps?: number
  error?: AssistantErrorInfo
}

export const assistantApi = {
  /** 我的助手会话列表（最近在前）。 */
  conversations: (limit = 30) =>
    agentHttp.get<any, { items: AssistantConversation[]; total: number }>(
      '/api/office/assistant/conversations',
      { params: { limit } }
    ),
  /** 某个会话的历史消息（时间正序）。 */
  messages: (conversationId: number, limit = 200) =>
    agentHttp.get<any, { conversation: AssistantConversation; items: AssistantMessage[]; total: number }>(
      `/api/office/assistant/conversations/${conversationId}/messages`,
      { params: { limit } }
    ),
  /** 一轮对话：首次不带 conversation_id，回包里拿 conversation_id，后续带上。 */
  turn: (message: string, conversationId?: number | null) =>
    agentHttp.post<any, AssistantTurnResponse>(
      '/api/office/assistant/turns',
      conversationId ? { message, conversation_id: conversationId } : { message }
    ),
  /** BE-03：本人确认（一次性，未过期）。 */
  confirm: (confirmId: string) =>
    agentHttp.post<any, AssistantConfirmResponse>('/api/office/assistant/confirm', {
      confirm_id: confirmId,
    }),
  /** BE-03：本人取消（不执行任何修改）。 */
  cancel: (confirmId: string) =>
    agentHttp.post<any, AssistantCancelResponse>('/api/office/assistant/cancel', {
      confirm_id: confirmId,
    }),
}
