import { agentHttp } from '../client'
import { APP_BASE } from '../base'

/**
 * 管理后台 · 评测（EVAL-01 / B10）：`/api/office/admin/eval/*`。
 * 字段与 `server/app/office/admin_eval_api.py`、`eval_cases.py`、`app/api/v1/eval.py` 对齐；不编字段。
 */
const CFG = { baseURL: APP_BASE || '/' }
const P = '/api/office/admin/eval'

export const EVAL_CASE_STATUSES = ['new', 'approved', 'in_suite', 'retired', 'rejected'] as const
export const EVAL_CASE_STATUS_LABEL: Record<string, string> = {
  new: '待审核',
  approved: '已通过',
  in_suite: '已入题集',
  retired: '已退役',
  rejected: '已驳回',
}
export const EVAL_CASE_STATUS_COLOR: Record<string, string> = {
  new: 'orange',
  approved: 'green',
  in_suite: 'blue',
  retired: 'default',
  rejected: 'red',
}

/** 题项目标：/run 按题项的 target 选执行器 */
export const EVAL_TARGETS = ['ask', 'secretary_runtime'] as const
export const EVAL_TARGET_LABEL: Record<string, string> = {
  ask: 'ask（问数智能体）',
  secretary_runtime: 'secretary_runtime（秘书运行时）',
}
export const EVAL_JUDGES = ['substring', 'exact', 'human', 'rubric'] as const
export const EVAL_JUDGE_LABEL: Record<string, string> = {
  substring: 'substring（回答须含 expected_answer）',
  exact: 'exact（回答去空白后与 expected_answer 全等）',
  human: 'human（待人工判定）',
  rubric: 'rubric（评分说明，待人工判定）',
}

export interface EvalCaseRow {
  id: number
  source_feedback_case_id?: number | null
  case_id?: number | null
  event_id?: number | null
  correction_id?: number | null
  category?: string
  cls?: string
  question?: string
  expected?: Record<string, any> | null
  expect?: Record<string, any> | null
  context?: Record<string, any> | null
  rubric?: string
  difficulty?: string
  enabled?: boolean
  status?: string
  suite_id?: number | null
  last_run_id?: number | null
  last_passed?: boolean | null
  owner_login?: string
  note?: string
  created_by?: string
  created_at?: string | null
  updated_at?: string | null
}

export interface EvalCaseListResult {
  items: EvalCaseRow[]
  total: number
  limit: number
  offset: number
}

export interface EvalCaseQuery {
  status?: string
  category?: string
  case_id?: number
  correction_id?: number
  q?: string
  enabled?: boolean
  limit?: number
  offset?: number
}

export interface EvalCaseInput {
  case_id?: number
  correction_id?: number
  question?: string
  expect?: Record<string, any>
  expected?: Record<string, any>
  context?: Record<string, any>
  category?: string
  cls?: string
  rubric?: string
  difficulty?: string
  enabled?: boolean
  owner_login?: string
  note?: string
}

export type EvalCasePatchInput = Omit<EvalCaseInput, 'case_id' | 'correction_id'>

export type EvalDecision = 'approve' | 'reject' | 'retire'

export interface EvalToSuiteInput {
  suite_id?: number
  suite_name?: string
  target?: string
}

export interface EvalToSuiteResult {
  eval_case: EvalCaseRow
  suite_id: number
  suite_name: string
  appended: boolean
  item: Record<string, any>
}

export interface EvalSuite {
  id: number
  name: string
  note: string
  n: number
  questions: any[]
  created_at?: string | null
}

export interface EvalSuiteInput {
  name: string
  note?: string
  questions?: any[]
}

export interface EvalRun {
  id: number
  suite_id: number | null
  tag: string
  model: string
  total: number
  passed: number
  score: number | string
  by_class: Record<string, any>
  created_at?: string | null
}

export interface EvalRunInput {
  suite_id: number
  limit?: number
  tag?: string
}

export interface EvalRunResult {
  run_id: number
  total: number
  passed: number
  score: number | string
  by_class: Record<string, any>
  errors: number
  model: string
  suite_id: number
  tag: string
}

export interface EvalRunItem {
  seq: number
  cls: string
  question: string
  answer: string
  passed: boolean
  verdict: string
  secs: number | string
  case_id?: number | null
  extra?: Record<string, any> | null
}

export interface EvalRunDetail {
  run: EvalRun
  items: EvalRunItem[]
}

export interface EvalCompareRow {
  question: string
  case_id?: number | null
  cls: string
  a_passed: boolean
  b_passed: boolean
  a_verdict: string
  b_verdict: string
  changed: boolean
}

export interface EvalCompareResult {
  a: EvalRun
  b: EvalRun
  rows: EvalCompareRow[]
  gained: number
  lost: number
  score_before: number | string
  score_after: number | string
}

export const evalAdminApi = {
  listCases: (params: EvalCaseQuery) =>
    agentHttp.get<any, EvalCaseListResult>(`${P}/cases`, { ...CFG, params }),
  getCase: (id: number) => agentHttp.get<any, EvalCaseRow>(`${P}/cases/${id}`, CFG),
  createCase: (body: EvalCaseInput) => agentHttp.post<any, EvalCaseRow>(`${P}/cases`, body, CFG),
  updateCase: (id: number, body: EvalCasePatchInput) =>
    agentHttp.patch<any, EvalCaseRow>(`${P}/cases/${id}`, body, CFG),
  reviewCase: (id: number, decision: EvalDecision, note: string) =>
    agentHttp.post<any, EvalCaseRow>(`${P}/cases/${id}/review`, { decision, note }, CFG),
  toSuite: (id: number, body: EvalToSuiteInput) =>
    agentHttp.post<any, EvalToSuiteResult>(`${P}/cases/${id}/to-suite`, body, CFG),
  listSuites: () => agentHttp.get<any, { items: EvalSuite[] }>(`${P}/suites`, CFG),
  getSuite: (id: number) => agentHttp.get<any, EvalSuite>(`${P}/suites/${id}`, CFG),
  createSuite: (body: EvalSuiteInput) =>
    agentHttp.post<any, { id: number; n: number }>(`${P}/suites`, body, CFG),
  run: (body: EvalRunInput) => agentHttp.post<any, EvalRunResult>(`${P}/run`, body, CFG),
  listRuns: () => agentHttp.get<any, { items: EvalRun[] }>(`${P}/runs`, CFG),
  getRun: (id: number) => agentHttp.get<any, EvalRunDetail>(`${P}/runs/${id}`, CFG),
  compare: (a: number, b: number) =>
    agentHttp.get<any, EvalCompareResult>(`${P}/compare`, { ...CFG, params: { a, b } }),
  classes: () => agentHttp.get<any, { items: string[] }>(`${P}/classes`, CFG),
}
