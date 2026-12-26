import { agentHttp } from '../client'
import { APP_BASE } from '../base'

/**
 * 管理后台 · 意图路由配置（ADM-01）：`/api/office/admin/intent-rules*`。
 * 字段与 `server/app/office/admin_intent_api.py` 对齐；每次保存/删除后自动发布 routes 域。
 */
const CFG = { baseURL: APP_BASE || '/' }
const P = '/api/office/admin/intent-rules'

/** 校验允许的 intent_code（9 种；种子里的 followup 只读展示） */
export const INTENT_CODES = [
  'data.query',
  'data.analysis',
  'prescreen',
  'alert.manage',
  'writing',
  'action.write',
  'task.dispatch',
  'kb.ask',
  'chat.smalltalk',
] as const
export const INTENT_CODE_LABEL: Record<string, string> = {
  'data.query': 'data.query（指标查询）',
  'data.analysis': 'data.analysis（数据分析）',
  prescreen: 'prescreen（预审）',
  'alert.manage': 'alert.manage（预警管理）',
  writing: 'writing（智能写作）',
  'action.write': 'action.write（业务办理）',
  'task.dispatch': 'task.dispatch（任务督办）',
  'kb.ask': 'kb.ask（知识问答）',
  'chat.smalltalk': 'chat.smalltalk（闲聊）',
  followup: 'followup（追问，默认种子）',
}
export const INTENT_MODULES = [
  'data',
  'analysis',
  'prescreen',
  'alert',
  'writing',
  'action',
  'task',
  'kb',
  'chat',
] as const
export const INTENT_MODULE_LABEL: Record<string, string> = {
  data: 'data（数据）',
  analysis: 'analysis（分析）',
  prescreen: 'prescreen（预审）',
  alert: 'alert（预警）',
  writing: 'writing（写作）',
  action: 'action（办理）',
  task: 'task（任务）',
  kb: 'kb（知识库）',
  chat: 'chat（闲聊）',
}
export const INTENT_SLOTS = [
  'metric',
  'time',
  'action',
  'object',
  'object_type',
  'object_id',
  'work_status',
  'due',
  'owner',
  'owner_name',
  'template_code',
  'doc_type',
  'draft_id',
  'todo_ref',
  'context',
] as const

export interface IntentKeyword {
  word: string
  weight: number
}

export interface IntentRuleRow {
  id: number
  code: string
  name: string
  intent_code: string
  module: string
  examples: string[]
  keywords: IntentKeyword[]
  required_slots: string[]
  slot_spec: Record<string, any>
  capabilities: string[]
  priority: number
  enabled: boolean
  config: Record<string, any>
  version_no: number
  updated_by?: string
  created_at?: string | null
  updated_at?: string | null
  release?: IntentRelease
}

export interface IntentRelease {
  batch_id?: string | null
  releases?: any[]
  active?: any[]
  error?: string
}

export interface IntentRuleQuery {
  enabled?: boolean
  module?: string
  intent_code?: string
  q?: string
  limit?: number
  offset?: number
}

export interface IntentRuleInput {
  code: string
  name?: string
  intent_code: string
  module?: string
  examples?: string[]
  keywords?: IntentKeyword[]
  required_slots?: string[]
  slot_spec?: Record<string, any>
  capabilities?: string[]
  priority?: number
  enabled?: boolean
  config?: Record<string, any>
}

export type IntentRulePatchInput = Partial<IntentRuleInput>

export interface IntentRuleListResult {
  items: IntentRuleRow[]
  total: number
  limit: number
  offset: number
}

export const intentRuleAdminApi = {
  list: (params: IntentRuleQuery) =>
    agentHttp.get<any, IntentRuleListResult>(P, { ...CFG, params }),
  get: (id: number) => agentHttp.get<any, IntentRuleRow>(`${P}/${id}`, CFG),
  create: (body: IntentRuleInput) => agentHttp.post<any, IntentRuleRow>(P, body, CFG),
  update: (id: number, body: IntentRulePatchInput) =>
    agentHttp.patch<any, IntentRuleRow>(`${P}/${id}`, body, CFG),
  remove: (id: number) =>
    agentHttp.delete<any, { ok: boolean; id: number; code: string; release?: IntentRelease }>(`${P}/${id}`, CFG),
}
