import { agentHttp } from './client'
import { APP_BASE } from './base'

/**
 * 反馈（FB-01）：`/api/office/feedback/*`。
 * 字段与 `server/app/office/feedback_cases.py` 的 fmt_event / fmt_case 对齐，不造字段。
 *
 * 页面在 `/me/feedback`、`/admin/feedback` 二级路径下：根部署时 agentHttp 的 baseURL 为 ''，
 * 显式钉到 '/'，避免相对地址被解析到 `/me/api/...`、`/admin/api/...`。
 */
const CFG = { baseURL: APP_BASE || '/' }

export interface FeedbackEvent {
  id: number
  created_at: string | null
  source: string
  channel: string
  type: string
  signal_type: string
  content: string
  target_type: string
  target_id: string
  run_id: string | null
  session_id: string | null
  conversation_id: number | null
  chat_message_id: number | null
  message_id: number | null
  agent_item_id: number | null
  user_id: number | null
  user_login: string
  actor_ref: string
  role_code: string
  query_text: string
  query_hash: string
  answer_snapshot: Record<string, any>
  payload: Record<string, any>
  dedupe_key: string
  case_id: number | null
  processed: string
  processed_at: string | null
  release_batch_id: string | null
  route_code: string
  intent_rule_id: number | null
  metric_refs: unknown[]
  model: string
  /** 以下为 `/feedback/mine` 联表带出的处理单字段 */
  case_status?: string
  case_title?: string
  case_owner_login?: string
  case_category?: string
  case_published_at?: string | null
  case_due_at?: string | null
}

export interface FeedbackCase {
  id: number
  created_at: string | null
  updated_at: string | null
  event_id: number | null
  type: string
  category: string
  title: string
  detail: string
  target: string
  target_ref: Record<string, any>
  priority: string
  status: string
  owner_login: string
  owner_kind: string
  reporter_user_id: number | null
  reporter_login: string
  source_event_ids: number[]
  duplicate_count: number
  merged_into: number | null
  repeat_of: number | null
  dedupe_key: string
  sla_hours: number
  due_at: string | null
  overdue: boolean
  reopen_count: number
  reject_reason: string
  resolution: Record<string, any>
  resolution_note: string
  published_release_id: number | null
  notified_at: string | null
  created_by: string
  verified_by: string
  published_by: string
  first_triaged_at: string | null
  assigned_at: string | null
  fixing_at: string | null
  verified_at: string | null
  published_at: string | null
  rejected_at: string | null
}

export interface MyFeedbackResult {
  events: FeedbackEvent[]
  cases: FeedbackCase[]
  total: number
  cases_total: number
}

export interface CasePatchInput {
  status?: string
  owner_login?: string
  category?: string
  target?: string
  priority?: string
  resolution?: Record<string, any> | string
  resolution_note?: string
  reject_reason?: string
  note?: string
}

export const myFeedbackApi = {
  mine: (params: { limit?: number; offset?: number } = {}) =>
    agentHttp.get<any, MyFeedbackResult>('/api/office/feedback/mine', { ...CFG, params }),
}

// ── 枚举中文名（值域与后端 feedback_cases.py 常量一致） ──────────────────

export const FEEDBACK_TYPE_LABEL: Record<string, string> = {
  useful: '有用',
  useless: '没用',
  correction: '纠错',
  not_found: '没查到',
}

export const SIGNAL_LABEL: Record<string, string> = {
  useful: '有用',
  useless: '没用',
  correction: '纠错',
  correct_answer: '给正确答案',
  correct_metric: '换口径/指标',
  correct_rule: '改规则',
  correct_mapping: '改映射',
  missing_doc: '补文档',
  not_found: '没查到',
}

export const CASE_STATUS_LABEL: Record<string, string> = {
  new: '已收到',
  triaged: '已分诊',
  assigned: '已指派',
  fixing: '修复中',
  verified: '已验证',
  published: '已发布',
  rejected: '未采纳',
}

export const CASE_STATUS_COLOR: Record<string, string> = {
  new: 'default',
  triaged: 'blue',
  assigned: 'geekblue',
  fixing: 'orange',
  verified: 'cyan',
  published: 'green',
  rejected: 'red',
}

export const CASE_CATEGORY_LABEL: Record<string, string> = {
  unclassified: '待分类',
  personal_preference: '个人偏好',
  experience_standard: '组织标准',
  fact_correction: '事实纠错',
  metric_correction: '指标口径纠错',
  rule_correction: '规则纠错',
  mapping_correction: '映射纠错',
  intent_rule_correction: '意图规则纠错',
  missing_doc: '缺文档',
  answer_quality: '回答质量',
  tool_issue: '工具问题',
  config_gap: '配置缺失',
}

export const CASE_TARGET_LABEL: Record<string, string> = {
  '': '未定',
  personal_memory: '个人记忆',
  config: '配置',
  doc: '文档',
  eval_ticket: '评测题',
}

export const CASE_PRIORITY_LABEL: Record<string, string> = {
  high: '高',
  mid: '中',
  normal: '正常',
  low: '低',
}

/** 状态机（与 feedback_cases.TRANSITIONS 一致）：当前状态 → 可迁移到的下一状态 */
export const CASE_TRANSITIONS: Record<string, string[]> = {
  new: ['triaged', 'rejected'],
  triaged: ['assigned', 'rejected'],
  assigned: ['fixing', 'rejected'],
  fixing: ['verified', 'rejected'],
  verified: ['published', 'rejected'],
  published: ['fixing'],
  rejected: [],
}

export const CASE_STATUSES = ['new', 'triaged', 'assigned', 'fixing', 'verified', 'published', 'rejected']
export const CASE_CATEGORIES = Object.keys(CASE_CATEGORY_LABEL)
export const CASE_TARGETS = Object.keys(CASE_TARGET_LABEL)
export const CASE_PRIORITIES = ['high', 'mid', 'normal', 'low']
export const FEEDBACK_TYPES = ['useful', 'useless', 'correction', 'not_found']
