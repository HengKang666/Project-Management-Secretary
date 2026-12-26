import dayjs from 'dayjs'

/**
 * 聊天工作台的数据层。
 *
 * ⚠️ 本文件是**唯一**的假数据来源：会话、消息、任务、识别结果与回执文案都在这里。
 *    后端接口出来后替换本文件的查询与写入函数，组件不用改。
 */

export type ConvKind = 'group' | 'thread'
export type TaskStatus = 'proposed' | 'confirmed' | 'doing' | 'waiting' | 'done' | 'ignored'
export type PanelTab = 'conv' | 'mine' | 'sent'
export type TaskPriority = '高' | '中' | '低'

export interface Author {
  id: string
  name: string
  short: string
  color: string
  me?: boolean
  bot?: boolean
}

export interface Conv {
  id: string
  kind: ConvKind
  name: string
  short: string
  color: string
  members: number
  last: string
  time: string
  unread: number
  /** 「我的秘书」置顶会话 */
  pinned?: boolean
}

export interface Task {
  id: string
  convId: string
  /** 确认条挂在哪条消息下；空串 = 不在当前会话里显示 */
  msgId: string
  title: string
  due: string
  /** 完成标准：什么算做完 */
  standard: string
  /** 完成方式：怎么做 */
  method: string
  priority: TaskPriority
  /** 原话里命中判断的那几个字 */
  basis: string
  advice: string
  /** 执行建议的知识库出处 + 是否只有通用做法 */
  adviceSources?: AdviceSource[]
  adviceGeneric?: boolean
  owner: string
  ownerMe: boolean
  /** 后端 owner.id（改派时要原样回传） */
  ownerId?: string
  creator: string
  creatorMe: boolean
  status: TaskStatus
  /** 原话，详情里回看用 */
  source: string
  /** 以下三项只有接真实接口时才有（mock 恒为空） */
  /** 后端草稿 id：确认条要拿它调 confirm/dismiss */
  draftId?: number
  /** 后端任务 id：回执 / 催办要拿它调接口 */
  taskId?: number
  overdue?: boolean
  readonly?: boolean
  /** 回执凭证：数量 / 附件 / 说明 / 关闭时间 */
  voucherCount?: number
  receiptFiles?: Attachment[]
  receiptText?: string
  closedAt?: string | null
  /** 后端原样的 due（RFC3339），确认时原样回传 */
  dueRaw?: string | null
}

export type MsgKind = 'text' | 'file' | 'image' | 'card' | 'system'

export interface Attachment {
  url: string
  file_name: string
  file_size: number
  mime: string
  file_id: string
}

/** 执行建议的知识库出处（T12） */
export interface AdviceSource {
  n: number
  doc_id: number
  chunk_id: number
  doc_name: string
  version_no?: number
  heading_path?: string
  snippet?: string
}

export interface Msg {
  id: string
  convId: string
  who: Author
  text: string
  time: string
  /** 后端消息序号，mock 消息没有 */
  seq?: number
  taskId?: string
  /** 系统消息（回执 / 催办）：整行居中显示，不带头像 */
  system?: boolean
  /** 引用回复：被引用消息的 id */
  replyToId?: string
  kind?: MsgKind
  /** 文件 / 图片附件 */
  attachment?: Attachment
  /** 撤回后的消息：气泡显示「已撤回」灰态 */
  recalled?: boolean
  /** 发送时间（毫秒），用于判断 2 分钟内可撤回 */
  atMs?: number
  /** 结果卡（UI-02B）：后端 card_json 原样（仅 RUN-01 的七类 type 才渲染） */
  card?: Record<string, any>
  /** 这一轮运行 id（card_json.run_id 或消息 body.run_id） */
  runId?: string
}

export const ME: Author = { id: 'me', name: '我', short: '我', color: '#1677ff', me: true }
export const BOT: Author = { id: 'bot', name: '秘书', short: '秘', color: '#2f54eb', bot: true }

const WANG: Author = { id: 'wang', name: '王建国', short: '王', color: '#fa8c16' }
const LI: Author = { id: 'li', name: '李静', short: '李', color: '#13c2c2' }
const ZHAO: Author = { id: 'zhao', name: '赵磊', short: '赵', color: '#722ed1' }

export const STATUS: Record<TaskStatus, { text: string; color: string }> = {
  proposed: { text: '待确认', color: 'gold' },
  confirmed: { text: '已确认', color: 'blue' },
  doing: { text: '进行中', color: 'processing' },
  waiting: { text: '已回执待确认', color: 'purple' },
  done: { text: '已完成', color: 'green' },
  ignored: { text: '已撤回', color: 'default' },
}

export const MOCK_CONVS: Conv[] = [
  {
    id: 'g1',
    kind: 'group',
    name: '预算执行推进会',
    short: '预',
    color: '#1677ff',
    members: 8,
    last: '王建国：资金盘子这周能定吗',
    time: '12:41',
    unread: 0,
  },
  {
    id: 'g2',
    kind: 'group',
    name: '办公室周例会',
    short: '办',
    color: '#13c2c2',
    members: 12,
    last: '李静：会议纪要已发群里',
    time: '昨天',
    unread: 2,
  },
  {
    id: 'g3',
    kind: 'group',
    name: '重点项目推进群',
    short: '项',
    color: '#722ed1',
    members: 6,
    last: '我：我来，周四给初版',
    time: '周二',
    unread: 0,
  },
]

export const MOCK_MSGS: Record<string, Msg[]> = {
  g1: [
    {
      id: 'm1',
      convId: 'g1',
      who: WANG,
      time: '09:12',
      text: '下周一前把三季度预算执行分析发我，数据口径按上次那张表。',
      taskId: 'k1',
    },
    { id: 'm2', convId: 'g1', who: ME, time: '09:15', text: '收到，我先拉数据。' },
    {
      id: 'm3',
      convId: 'g1',
      who: LI,
      time: '10:02',
      text: '局里临时要一份资金盘子说明，明天中午前给我。',
      taskId: 'k2',
    },
    { id: 'm4', convId: 'g1', who: ME, time: '10:05', text: '好，下午给你初稿。' },
    {
      id: 'm5',
      convId: 'g1',
      who: BOT,
      time: '10:40',
      text: '已把「提供预算口径表」记给王建国，今天 18:00 前。',
      taskId: 'k8',
    },
    {
      id: 'm6',
      convId: 'g1',
      who: BOT,
      time: '10:41',
      text: '已把「确认调度会材料模板」记给赵磊，周五 12:00 前。',
      taskId: 'k9',
    },
    {
      id: 'm7',
      convId: 'g1',
      who: ZHAO,
      time: '11:20',
      text: '周五调度会的材料也别忘了，按新模板来。',
      taskId: 'k3',
    },
    { id: 'm8', convId: 'g1', who: WANG, time: '12:41', text: '资金盘子这周能定吗？' },
  ],
  g2: [
    {
      id: 'g2m1',
      convId: 'g2',
      who: LI,
      time: '昨天',
      text: '周例会纪要已发群里，大家看下有没有漏的。',
    },
    { id: 'g2m2', convId: 'g2', who: ME, time: '昨天', text: '收到。' },
  ],
  g3: [
    {
      id: 'g3m1',
      convId: 'g3',
      who: ZHAO,
      time: '周二',
      text: '项目二期立项材料要汇总，谁牵头？',
    },
    { id: 'g3m2', convId: 'g3', who: ME, time: '周二', text: '我来，周四给初版。' },
  ],
}

export const MOCK_TASKS: Task[] = [
  {
    id: 'k1',
    convId: 'g1',
    msgId: 'm1',
    title: '三季度预算执行分析',
    due: '下周一 18:00',
    standard: '一页结论 + 附表，数字与 9 月口径表对得上',
    method: '按 9 月口径汇总，出一页结论 + 附表',
    priority: '高',
    basis: '下周一前',
    advice: '先跟王建国确认口径表版本，结论放第一页；附表只留支撑数字，正文不超过一页。',
    owner: '我',
    ownerMe: true,
    creator: '王建国',
    creatorMe: false,
    status: 'proposed',
    source: '下周一前把三季度预算执行分析发我，数据口径按上次那张表。',
  },
  {
    id: 'k2',
    convId: 'g1',
    msgId: 'm3',
    title: '资金盘子说明',
    due: '明天 12:00',
    standard: '可用财力、已安排、缺口三个数写清，能对上预算系统',
    method: '一页说明，写清可用财力和缺口',
    priority: '高',
    basis: '明天中午前',
    advice: '先列可用财力、已安排、缺口三个数，再补一句原因；数字必须和预算系统对得上。',
    owner: '我',
    ownerMe: true,
    creator: '李静',
    creatorMe: false,
    status: 'proposed',
    source: '局里临时要一份资金盘子说明，明天中午前给我。',
  },
  {
    id: 'k3',
    convId: 'g1',
    msgId: 'm7',
    title: '周五调度会材料',
    due: '周五 17:00',
    standard: '进度和问题两栏齐全，问题带责任人和日期',
    method: '按新模板整理，含进度和问题两栏',
    priority: '中',
    basis: '周五',
    advice: '模板在共享盘「调度会」目录；进度只写能核实的，问题一栏每条都要带责任人和日期。',
    owner: '我',
    ownerMe: true,
    creator: '赵磊',
    creatorMe: false,
    status: 'proposed',
    source: '周五调度会的材料也别忘了，按新模板来。',
  },
  {
    id: 'k8',
    convId: 'g1',
    msgId: 'm5',
    title: '提供预算口径表',
    due: '今天 18:00',
    standard: '最新版口径表发到群里，并说明改了哪几行',
    method: '发最新版口径表到群里',
    priority: '中',
    basis: '今天 18:00',
    advice: '确认口径表是最新版本，附一句改了哪几行。',
    owner: '王建国',
    ownerMe: false,
    creator: '我',
    creatorMe: true,
    status: 'proposed',
    source: '（我在群里安排王建国今天 18:00 前提供口径表）',
  },
  {
    id: 'k9',
    convId: 'g1',
    msgId: 'm6',
    title: '确认调度会材料模板',
    due: '周五 12:00',
    standard: '新模板发到群文件，大家能用',
    method: '把新模板发到群文件',
    priority: '低',
    basis: '周五 12:00',
    advice: '模板确认后直接发群文件，避免口头传。',
    owner: '赵磊',
    ownerMe: false,
    creator: '我',
    creatorMe: true,
    status: 'confirmed',
    source: '（我在群里安排赵磊周五 12:00 前确认模板）',
  },
]

const TIME_WORDS = /(今天|明天|后天|下周|本周|周[一二三四五六日]|月底|截止|前)/
const RECEIPT = /^(好了|好了[。！!]?|完成了?|做完了?|搞定了?|办好了?|已办)$/

export interface TaskDraft {
  title: string
  due: string
  standard: string
  method: string
  priority: TaskPriority
  basis: string
  advice: string
}

/** 模拟「从一句话里识别任务」：有时间词就给任务，否则只回一句话。 */
export function recognize(text: string): { task?: TaskDraft; reply?: string } {
  const hit = text.match(TIME_WORDS)
  if (!hit) {
    return { reply: '收到。这条里我没看出明确的交付和时间，先不建任务；要我记成待办就说一声。' }
  }
  return {
    task: {
      title: text.length > 24 ? `${text.slice(0, 24)}…` : text,
      due: '明天 18:00',
      standard: '结论能直接发群，数字和口径能对上',
      method: '按你给的口径整理成一段结论，直接发到群里',
      priority: '中',
      basis: hit[0],
      advice: '先确认收件人和口径，结论和依据分开写；发出前在群里留一句「已发」。',
    },
  }
}

export const isReceipt = (text: string) => RECEIPT.test(text.trim())

let seq = 0
const uid = (prefix: string) => `${prefix}-${Date.now()}-${++seq}`

export function makeMsg(convId: string, who: Author, text: string): Msg {
  return { id: uid('m'), convId, who, text, time: dayjs().format('HH:mm') }
}

export function makeTask(input: { convId: string; msgId: string; text: string; draft: TaskDraft }): Task {
  return {
    id: uid('k'),
    convId: input.convId,
    msgId: input.msgId,
    title: input.draft.title,
    due: input.draft.due,
    standard: input.draft.standard,
    method: input.draft.method,
    priority: input.draft.priority,
    basis: input.draft.basis,
    advice: input.draft.advice,
    owner: '我',
    ownerMe: true,
    creator: '我',
    creatorMe: true,
    status: 'proposed',
    source: input.text,
  }
}

/** 会话被一条新消息顶到前面：最后一条与时间跟着变 */
export function touchConv(conv: Conv, who: Author, text: string): Conv {
  const brief = text.length > 24 ? `${text.slice(0, 24)}…` : text
  return { ...conv, last: `${who.me ? '我' : who.name}：${brief}`, time: dayjs().format('HH:mm') }
}

/** 回执关哪个任务：本会话里负责人是我、已确认或进行中的最近一条 */
export function findReceiptTarget(tasks: Task[], convId: string): Task | null {
  const hit = [...tasks].reverse().find(
    (t) => t.convId === convId && t.ownerMe && (t.status === 'confirmed' || t.status === 'doing')
  )
  return hit ?? null
}

export function receiptMsg(convId: string, task: Task): Msg {
  return makeMsg(convId, BOT, `回执已记：「${task.title}」完成，任务关掉。`)
}

export function replyMsg(convId: string, text: string): Msg {
  return makeMsg(convId, BOT, text)
}

export const NO_RECEIPT_TASK = '这个会话里没有等我回执的任务。'

/** 「改一下」弹窗吐出的写库补丁，字段名与后端 confirm 的 patch 一致 */
export interface TaskEditPatch {
  title?: string
  priority?: string
  due?: string | null
  standard?: string
  done_way?: string
  /** 改派：{id: login, name} */
  owner?: { id: string; name: string }
}
