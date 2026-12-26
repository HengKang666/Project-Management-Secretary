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
  mcp_call_id?: number
  error?: string
  message?: string
  source?: AssistantSource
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
}
