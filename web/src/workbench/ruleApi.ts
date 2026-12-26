import { agentHttp } from '../api/client'

/** 周期任务规则（W150 后端）：周几 1=周一…7=周日；几号 1..31；time=HH:MM；管理员 all=1 看全部 */
export interface ApiTaskRule {
  id: number
  title: string
  owner_login: string
  creator_login: string
  cycle: 'weekly' | 'monthly'
  day: number
  time: string
  done_way: string
  standard: string
  enabled: boolean
  next_run_at: string | null
  created_at: string | null
  updated_at: string | null
}

export interface RuleInput {
  title?: string
  owner_login?: string
  cycle?: 'weekly' | 'monthly'
  day?: number
  time?: string
  done_way?: string
  standard?: string
  enabled?: boolean
}

export const ruleApi = {
  list: (all = false) =>
    agentHttp.get<any, { items: ApiTaskRule[] }>('/api/chat/task-rules', {
      params: all ? { all: 1 } : {},
    }),
  create: (body: RuleInput) => agentHttp.post<any, ApiTaskRule>('/api/chat/task-rules', body),
  patch: (id: number, body: RuleInput) =>
    agentHttp.patch<any, ApiTaskRule>(`/api/chat/task-rules/${id}`, body),
  remove: (id: number) => agentHttp.delete<any, { ok: boolean; deleted: number }>(`/api/chat/task-rules/${id}`),
}
