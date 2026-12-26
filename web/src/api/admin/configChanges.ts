import { agentHttp } from '../client'
import { APP_BASE } from '../base'

/**
 * 管理后台 · 配置变更（FB-02）：`/api/office/config-changes*`。
 * 字段与 `server/app/office/config_change.py`、`api_feedback.py` 对齐。
 */
const CFG = { baseURL: APP_BASE || '/' }
const P = '/api/office/config-changes'

export const CONFIG_CHANGE_STATUSES = [
  'draft',
  'evaluated',
  'approved',
  'published',
  'rolled_back',
  'rejected',
] as const
export const CONFIG_CHANGE_STATUS_LABEL: Record<string, string> = {
  draft: '草稿',
  evaluated: '已评测',
  approved: '已批准',
  published: '已发布',
  rolled_back: '已回滚',
  rejected: '已驳回',
}
export const CONFIG_CHANGE_STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  evaluated: 'blue',
  approved: 'green',
  published: 'purple',
  rolled_back: 'orange',
  rejected: 'red',
}
export const CONFIG_CHANGE_KINDS = [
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
export const CONFIG_EFFECTIVES = ['next_request', 'next_deploy'] as const
export const CONFIG_EFFECTIVE_LABEL: Record<string, string> = {
  next_request: 'next_request（下次请求）',
  next_deploy: 'next_deploy（下次部署）',
}

export interface ConfigChangeRow {
  id: number
  created_at?: string | null
  updated_at?: string | null
  change_kind: string
  target_type: string
  target_code: string
  from_version?: string
  to_version?: string
  diff?: Record<string, any> | null
  summary?: string
  reason?: string
  case_id?: number | null
  correction_id?: number | null
  eval_run_id?: number | null
  eval_result?: Record<string, any> | null
  status: string
  effective?: string
  requested_by?: string
  approved_by?: string
  published_by?: string
  approved_at?: string | null
  published_at?: string | null
  rollback_of?: number | null
  rolled_back_by?: number | null
}

export interface ConfigChangeQuery {
  status?: string
  change_kind?: string
  target_type?: string
  case_id?: number
  correction_id?: number
  limit?: number
  offset?: number
}

export interface ConfigChangeListResult {
  items: ConfigChangeRow[]
  total: number
  limit: number
  offset: number
}

export interface ConfigEvaluateInput {
  eval_run_id?: number
  eval_result?: Record<string, any>
  passed?: boolean
}

export interface ConfigReasonInput {
  reason?: string
  note?: string
}

export const configChangeApi = {
  list: (params: ConfigChangeQuery) =>
    agentHttp.get<any, ConfigChangeListResult>(P, { ...CFG, params }),
  get: (id: number) => agentHttp.get<any, ConfigChangeRow>(`${P}/${id}`, CFG),
  evaluate: (id: number, body: ConfigEvaluateInput) =>
    agentHttp.post<any, ConfigChangeRow>(`${P}/${id}/evaluate`, body, CFG),
  approve: (id: number) => agentHttp.post<any, ConfigChangeRow>(`${P}/${id}/approve`, {}, CFG),
  reject: (id: number, body: ConfigReasonInput) =>
    agentHttp.post<any, ConfigChangeRow>(`${P}/${id}/reject`, body, CFG),
  publish: (id: number) => agentHttp.post<any, ConfigChangeRow>(`${P}/${id}/publish`, {}, CFG),
  rollback: (id: number, body: ConfigReasonInput) =>
    agentHttp.post<any, ConfigChangeRow>(`${P}/${id}/rollback`, body, CFG),
}
