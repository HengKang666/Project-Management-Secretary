import dayjs from 'dayjs'
import { agentHttp } from '../api/client'
import { APP_BASE } from '../api/base'
import type { AdviceSource, Attachment, Conv, Msg, Task, TaskPriority, TaskStatus } from './model'

/**
 * 聊天工作台 ↔ 后端 `/api/chat/*` 与 `/ws/chat`。
 *
 * 后端字段原样收，**映射只在本文件做**（契约 v0.2 第 16 节「字段对照」）：
 * due 要格式化、advice 是对象、priority/status 值域不同、owner 是对象。
 */

export interface ApiConv {
  id: number
  /** 后端：群 `group`，私聊 `direct`（老版本回过 `dm`，两边都认） */
  kind: 'group' | 'dm' | 'direct'
  name: string
  creator_login: string
  agent_session_id?: string | null
  member_count?: number
  members?: number
  last_seq: number
  unread: number
  /** 「我的秘书」私聊：后端标记，列表恒排第一 */
  pinned?: boolean
  /** CTX-01 之后会话对象也会带 is_secretary_dm；与 pinned 等价，用于协作页隐藏秘书 DM */
  is_secretary_dm?: boolean
  created_at: string
}

export interface ApiMsg {
  id: number
  conversation_id: number
  seq: number
  sender_login: string
  sender_name?: string
  sender_kind: 'human' | 'bot' | 'system'
  kind: 'text' | 'file' | 'image' | 'card' | 'system'
  body: string | Record<string, any> | null
  card_json: Record<string, any> | null
  reply_to_id: number | null
  recalled?: boolean
  created_at: string
}

export interface ApiMember {
  login: string
  name: string
  role: 'owner' | 'member'
  joined_at: string
  last_read_seq: number
}

export interface ApiAdvice {
  steps?: string[]
  basis?: string[]
  risks?: string[]
  missing?: string[]
  /** 知识库出处（最多 3 条） */
  sources?: AdviceSource[]
  /** true = 没检索到公司依据，给的是通用做法 */
  generic?: boolean
  /** 旧结构，仅兼容历史数据 */
  reasons?: string[]
}

export interface ApiTaskEvent {
  id: number
  action: string
  actor_login: string
  actor_name: string
  from_status: string
  to_status: string
  content: string
  /** 真实动作与期限等细节：accept/reject 放 action，reassign 放 old_due/new_due */
  payload?: Record<string, any> | null
  created_at: string
}

export interface ApiTask {
  id: number
  title: string
  owner: { id: string; name: string } | null
  due: string | null
  status: string
  priority: string
  done_way: string | null
  standard: string | null
  basis: string | null
  advice: ApiAdvice | null
  source_message_id: number | null
  conversation_id: number | null
  overdue?: boolean
  readonly?: boolean
  /** 回执凭证（T9）：数量 + 附件五字段 + 说明 */
  voucher_count?: number
  receipt_files?: Attachment[]
  receipt_text?: string
  closed_at?: string | null
}

export interface ApiDraftPayload {
  title?: string
  owner?: { id: string; name: string } | null
  due?: string | null
  standard?: string
  done_way?: string
  priority?: string
  basis?: string
  advice?: ApiAdvice | null
}

export interface ApiDraft {
  id: number
  message_id: number
  conversation_id: number
  payload: ApiDraftPayload
  status: 'pending' | 'confirmed' | 'dismissed'
  task_id: number | null
  created_by: string
  created_at: string
}

/** 消息搜索结果（W135 后端）：body 是带 <em> 的摘要，其余字符已 HTML 转义 */
export interface ApiSearchItem {
  conversation_id: number
  conversation_name: string
  message_id: number
  seq: number
  sender_login: string
  sender_name: string
  body: string
  created_at: string | null
}

export type SearchQuery = {
  q: string
  conversation_id?: number
  sender?: string
  from?: string
  to?: string
  limit?: number
  offset?: number
}

/** 文件搜索结果（RUN-01：GET /api/chat/search/files） */
export interface ApiFileSearchItem {
  message_id: number
  conversation_id: number
  seq: number
  sender_login: string
  kind: string
  file_name: string
  url: string
  file_size: number
  mime: string
  conv_kind: string
  conv_name: string
  created_at: string | null
}

const COLORS = ['#1677ff', '#13c2c2', '#722ed1', '#fa8c16', '#eb2f96', '#52c41a']

const colorOf = (key: string) => {
  let h = 0
  for (let i = 0; i < key.length; i += 1) h = (h * 31 + key.charCodeAt(i)) >>> 0
  return COLORS[h % COLORS.length]
}

export const toConv = (c: ApiConv): Conv => {
  const isSec = !!(c.pinned || c.is_secretary_dm)
  return {
    id: String(c.id),
    kind: c.kind === 'group' ? 'group' : 'thread',
    name: isSec ? '我的秘书' : c.name,
    short: isSec ? '秘' : c.name.slice(0, 1),
    color: colorOf((isSec ? '我的秘书' : c.name) + c.id),
    members: c.member_count ?? c.members ?? 0,
    last: '',
    time: '',
    unread: c.unread ?? 0,
    pinned: isSec,
  }
}

export const msgText = (m: ApiMsg): string => {
  const body = m.body
  if (typeof body === 'string') return body
  if (body && typeof body === 'object') {
    if (typeof body.text === 'string') return body.text
    const name = String(body.file_name || body.name || '')
    if (name) return m.kind === 'image' ? `[图片] ${name}` : `[文件] ${name}`
  }
  if (m.kind === 'card') {
    // RUN-01 的七类结果卡把回答正文放在 card_json.answer（body.text 也有）
    const ans = m.card_json && typeof m.card_json === 'object' ? m.card_json.answer : ''
    return typeof ans === 'string' && ans ? ans : '[任务卡]'
  }
  if (m.kind === 'system') return body ? String(body) : '[系统消息]'
  return ''
}

const attachmentOf = (m: ApiMsg): Attachment | undefined => {
  if (m.kind !== 'file' && m.kind !== 'image') return undefined
  const body = m.body
  if (!body || typeof body !== 'object') return undefined
  return {
    url: String(body.url || ''),
    file_name: String(body.file_name || body.name || '附件'),
    file_size: Number(body.file_size || body.size || 0),
    mime: String(body.mime || ''),
    file_id: String(body.file_id || ''),
  }
}

export const toMsg = (m: ApiMsg, me: string, names: Record<string, string>): Msg => {
  const system = m.sender_kind === 'system'
  const name = system
    ? ''
    : m.sender_name || names[m.sender_login] || (m.sender_kind === 'bot' ? '秘书' : m.sender_login)
  const recalled = !!m.recalled
  const card = m.kind === 'card' && m.card_json && typeof m.card_json === 'object' ? m.card_json : undefined
  const bodyRunId =
    m.body && typeof m.body === 'object' && typeof (m.body as any).run_id === 'string'
      ? String((m.body as any).run_id)
      : ''
  return {
    id: String(m.id),
    convId: String(m.conversation_id),
    seq: m.seq,
    who: {
      id: m.sender_login,
      name,
      short: name.slice(0, 1),
      color: colorOf(m.sender_login || name),
      me: !!me && m.sender_login === me,
      bot: m.sender_kind === 'bot',
    },
    text: recalled ? '' : msgText(m),
    time: dayjs(m.created_at).format('HH:mm'),
    taskId: m.card_json?.task_id ? String(m.card_json.task_id) : undefined,
    replyToId: m.reply_to_id ? String(m.reply_to_id) : undefined,
    system,
    kind: m.kind,
    attachment: recalled ? undefined : attachmentOf(m),
    recalled,
    atMs: dayjs(m.created_at).valueOf(),
    card: recalled ? undefined : card,
    runId: recalled ? undefined : (card?.run_id ? String(card.run_id) : bodyRunId) || undefined,
  }
}

/** RFC3339(+08:00) → 「今天 18:00 / 明天 12:00 / 12月14日 18:00」，null → 未定 */
export function formatDue(iso?: string | null): string {
  if (!iso) return '未定'
  const d = dayjs(iso)
  if (!d.isValid()) return String(iso)
  const hm = d.format('HH:mm')
  const now = dayjs()
  if (d.isSame(now, 'day')) return `今天 ${hm}`
  if (d.isSame(now.add(1, 'day'), 'day')) return `明天 ${hm}`
  if (d.isSame(now.subtract(1, 'day'), 'day')) return `昨天 ${hm}`
  if (d.isSame(now, 'year')) return d.format('M月D日 HH:mm')
  return d.format('YYYY-MM-DD HH:mm')
}

/** advice 对象 → 一段话；空段跳过 */
export function adviceText(a?: ApiAdvice | null): string {
  if (!a) return ''
  const out: string[] = []
  if (a.steps?.length) out.push(a.steps.map((s, i) => `${i + 1}. ${s}`).join('；'))
  const basis = a.basis?.length ? a.basis : a.reasons
  if (basis?.length) out.push(`依据：${basis.join('；')}`)
  if (a.risks?.length) out.push(`风险：${a.risks.join('；')}`)
  if (a.missing?.length) out.push(`缺料：${a.missing.join('；')}`)
  return out.join('\n')
}

const STATUS_IN: Record<string, TaskStatus> = {
  pending: 'confirmed',
  doing: 'doing',
  waiting: 'waiting',
  closed: 'done',
  cancelled: 'ignored',
}

const PRIORITY_IN: Record<string, TaskPriority> = { high: '高', mid: '中', low: '低' }
const PRIORITY_OUT: Record<string, string> = { 高: 'high', 中: 'mid', 低: 'low' }

export const statusOf = (s: string): TaskStatus => STATUS_IN[s] ?? 'confirmed'
export const priorityOf = (p?: string | null): TaskPriority => PRIORITY_IN[p ?? ''] ?? '中'
export const priorityWire = (p: TaskPriority): string => PRIORITY_OUT[p] ?? 'mid'

/** 后端 Task → 工作台 Task（原话 source 不返回，用 source_message_id 回查后另行填入） */
export const toTask = (t: ApiTask, me: string): Task => ({
  id: String(t.id),
  taskId: t.id,
  convId: t.conversation_id == null ? '' : String(t.conversation_id),
  msgId: t.source_message_id == null ? '' : String(t.source_message_id),
  title: t.title,
  due: formatDue(t.due),
  dueRaw: t.due ?? null,
  standard: t.standard ?? '',
  method: t.done_way ?? '',
  priority: priorityOf(t.priority),
  basis: t.basis ?? '',
  advice: adviceText(t.advice),
  adviceSources: t.advice?.sources ?? [],
  adviceGeneric: !!t.advice?.generic,
  owner: t.owner?.name || t.owner?.id || '未指派',
  ownerMe: !!me && t.owner?.id === me,
  ownerId: t.owner?.id,
  creator: '',
  creatorMe: false,
  status: statusOf(t.status),
  source: '',
  overdue: !!t.overdue,
  readonly: !!t.readonly,
  voucherCount: Number(t.voucher_count ?? 0),
  receiptFiles: t.receipt_files ?? [],
  receiptText: t.receipt_text ?? '',
  closedAt: t.closed_at ?? null,
})

/** 草稿 → 工作台 Task（待确认，可带用户改过的 patch） */
export const toDraftTask = (d: ApiDraft, me: string, patch?: Partial<ApiDraftPayload>): Task => {
  const p: ApiDraftPayload = { ...(d.payload ?? {}), ...(patch ?? {}) }
  const owner = p.owner
  return {
    id: `d${d.id}`,
    draftId: d.id,
    convId: String(d.conversation_id),
    msgId: String(d.message_id),
    title: p.title || '未命名任务',
    due: formatDue(p.due),
    dueRaw: p.due ?? null,
    standard: p.standard ?? '',
    method: p.done_way ?? '',
    priority: priorityOf(p.priority),
    basis: p.basis ?? '',
    advice: adviceText(p.advice),
    adviceSources: p.advice?.sources ?? [],
    adviceGeneric: !!p.advice?.generic,
    owner: owner?.name || owner?.id || '我',
    ownerMe: !!me && owner?.id === me,
    ownerId: owner?.id,
    creator: '',
    creatorMe: false,
    status: 'proposed',
    source: '',
  }
}

const P = '/api/chat'

export type MsgQuery = {
  before_seq?: number
  after_seq?: number
  around_message_id?: number
  limit?: number
}

export const chatApi = {
  list: () => agentHttp.get<any, { items: ApiConv[] }>(`${P}/conversations`),
  detail: (id: string) => agentHttp.get<any, ApiConv & { members_detail: ApiMember[] }>(`${P}/conversations/${id}`),
  create: (name: string, members: string[]) =>
    agentHttp.post<any, ApiConv>(`${P}/conversations`, { name, members }),
  /** 打开与某人的私聊（幂等：同一个人永远同一个会话） */
  direct: (login: string) =>
    agentHttp.post<any, ApiConv>(`${P}/conversations/direct`, { login }),
  members: (id: string) => agentHttp.get<any, { items: ApiMember[] }>(`${P}/conversations/${id}/members`),
  addMembers: (id: string, logins: string[]) =>
    agentHttp.post<any, { items: ApiMember[] }>(`${P}/conversations/${id}/members`, { logins }),
  removeMember: (id: string, login: string) =>
    agentHttp.delete<any, { ok: boolean }>(`${P}/conversations/${id}/members/${encodeURIComponent(login)}`),
  messages: (id: string, params: MsgQuery) =>
    agentHttp.get<any, { items: ApiMsg[]; has_more?: boolean; hit_message_id?: number; hit_seq?: number }>(
      `${P}/conversations/${id}/messages`,
      { params },
    ),
  /** 任意 kind 的消息（file/image 用） */
  sendRaw: (id: string, kind: string, body: unknown, replyToId?: string) =>
    agentHttp.post<any, ApiMsg>(`${P}/conversations/${id}/messages`, {
      kind,
      body,
      ...(replyToId ? { reply_to_id: Number(replyToId) } : {}),
    }),
  /** 上传聊天附件（后端转随州文件服务；随州没登录态会 503，由调用方给人话提示） */
  upload: (file: File) => {
    const fd = new FormData()
    fd.append('file', file)
    return agentHttp.post<any, Attachment>(`${P}/files`, fd)
  },
  /** 撤回自己 2 分钟内的消息 */
  recallMessage: (id: string) =>
    agentHttp.post<any, { ok: boolean; recalled: boolean }>(`${P}/messages/${id}/recall`),
  /** 人工「转任务」：把一条已有消息生成草稿（幂等；created=false = 之前转过） */
  messageToTask: (id: string) =>
    agentHttp.post<any, { draft: ApiDraft; created: boolean }>(`${P}/messages/${id}/to_task`, {}),
  /** 搜消息（只搜我是成员的会话；q 必填，中文走 ILIKE） */
  searchMessages: (params: SearchQuery) =>
    agentHttp.get<any, { total: number; items: ApiSearchItem[] }>(`${P}/search`, { params }),
  /** 按文件名搜我所在会话的附件（RUN-01：q 必填；指定非成员会话 403 NOT_MEMBER） */
  searchFiles: (params: { q: string; conversation_id?: number; limit?: number; offset?: number }) =>
    agentHttp.get<any, { total: number; items: ApiFileSearchItem[]; has_more: boolean }>(
      `${P}/search/files`,
      { params }
    ),
  /** 发起人撤回未关闭任务 */
  cancelTask: (taskId: number) =>
    agentHttp.post<any, { task: ApiTask; was: string }>(`${P}/tasks/${taskId}/cancel`, { reason: '' }),
  /**
   * 文字消息：body 发 {text}（与秘书/系统消息同一结构，消息搜索按 body->>'text' 命中）；
   * 后端 _body_text() 两种都认，老数据里的纯字符串照样能读。
   */
  send: (id: string, text: string, replyToId?: string) =>
    agentHttp.post<any, ApiMsg>(`${P}/conversations/${id}/messages`, {
      kind: 'text',
      body: { text },
      ...(replyToId ? { reply_to_id: Number(replyToId) } : {}),
    }),
  read: (id: string, seq: number) =>
    agentHttp.post<any, { conversation_id: number; login: string; last_read_seq: number; unread: number }>(
      `${P}/conversations/${id}/read`,
      { seq },
    ),
  /** 「我的秘书」私聊（无则建，幂等） */
  secretary: () => agentHttp.get<any, ApiConv>(`${P}/secretary`),
  /** 秘书摘要：今天几件、逾期几件、下一条 */
  secretaryBrief: () =>
    agentHttp.get<any, { today: number; overdue: number; next_due_title: string | null }>(
      `${P}/secretary/brief`,
    ),
  /** 删除私聊会话（秘书会话会被后端拒绝，文案由后端给） */
  removeConversation: (id: string) =>
    agentHttp.delete<any, { ok: boolean }>(`${P}/conversations/${id}`),

  // ── 任务链路（第二段） ──
  drafts: (conversationId: string, status = 'pending') =>
    agentHttp.get<any, { items: ApiDraft[] }>(`${P}/tasks/drafts`, { params: { conversation_id: conversationId, status } }),
  confirm: (draftId: number, patch: Partial<ApiDraftPayload> = {}) =>
    agentHttp.post<any, { draft: ApiDraft; task: ApiTask }>(`${P}/tasks/${draftId}/confirm`, { patch }),
  dismiss: (draftId: number) =>
    agentHttp.post<any, { draft: ApiDraft }>(`${P}/tasks/${draftId}/dismiss`, {}),
  myTodo: () => agentHttp.get<any, { items: ApiTask[] }>(`${P}/todo/my`),
  sentTodo: () => agentHttp.get<any, { items: ApiTask[] }>(`${P}/todo/sent`),
  /** 任务详情（含过程事件；发起人/负责人/管理员可见） */
  taskDetail: (taskId: number) =>
    agentHttp.get<any, ApiTask & { events?: ApiTaskEvent[]; creator?: { id: string; name: string } }>(
      `${P}/tasks/${taskId}`,
    ),
  receipt: (taskId: number, text: string, files: Attachment[] = []) =>
    agentHttp.post<any, { task: ApiTask; message: ApiMsg | null }>(`${P}/tasks/${taskId}/receipt`, { text, files }),
  urge: (taskId: number, text: string) =>
    agentHttp.post<any, { notice_id: number; message: ApiMsg | null }>(`${P}/tasks/${taskId}/urge`, { text }),
}

/**
 * 员工库检索（加成员 / 建群选人用）。
 *
 * `GET /api/chat/employees?q=&limit=` 直接回 `dept_id` 和 `dept_name`
 * （后端补了就给，暂时为空时前端只显示部门 id），不再调用已下线的 `/api/todo/people`。
 */
export interface ApiEmployee {
  login: string
  name: string
  dept_id: number | null
  /** 后端补的部门名；暂时为空就退回显示部门 id */
  dept_name?: string | null
  employee_id: number | null
}

export const employeeApi = {
  /** q 支持姓名与登录名模糊匹配；q 为空回前 limit 个在职员工 */
  search: (q: string, limit = 20) =>
    agentHttp.get<any, { items: ApiEmployee[] }>('/api/chat/employees', { params: { q, limit } }),
  /** 全部同事分页（`total` 是全量人数） */
  list: (limit = 50, offset = 0) =>
    agentHttp.get<any, { items: ApiEmployee[]; total: number }>('/api/chat/employees', {
      params: { limit, offset },
    }),
}

/**
 * 一次性 WebSocket 票据（SEC-01）：用平台 JWT（Authorization 头）换 60 秒有效、只用一次的票据。
 * 平台 JWT 不再拼进 WS URL。
 */
export async function fetchWsTicket(): Promise<string> {
  const r = await agentHttp.post<any, { ticket?: string; expires_in?: number }>('/api/chat/ws-ticket')
  const ticket = r?.ticket
  if (!ticket) throw new Error('WebSocket 票据没有取到')
  return ticket
}

/**
 * 连 `/ws/chat` 的地址：每次连接/重连都必须调用本函数（先取一张新票；旧票一次性，不能复用）。
 * `afterSeq` 照旧用于断线补拉。
 */
export const wsUrl = async (afterSeq = 0) => {
  const ticket = await fetchWsTicket()
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${location.host}${APP_BASE}/ws/chat?ticket=${encodeURIComponent(ticket)}&after_seq=${afterSeq}`
}
