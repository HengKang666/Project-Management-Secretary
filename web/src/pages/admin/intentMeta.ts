/**
 * 审计页筛选项用的意图编码/模块常量（只读展示）。
 * 独立于 `api/admin/intentRules`：该 API 模块已随 CLEAN-01 退役，
 * 工作台运行记录的审计页不应再 import 它（UI-05）。
 */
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
