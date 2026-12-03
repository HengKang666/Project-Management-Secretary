import { agentHttp, http, siteHttp } from './client'

// ══════════════════════════════════════════════════════════════
//  类型
// ══════════════════════════════════════════════════════════════

export interface Page<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

export interface KnowledgeBase {
  id: number
  name: string
  description?: string
  embedding_model: string
  embedding_dim: number
  chunk_size: number
  chunk_overlap: number
  status: string
  /** 是否参与「智能问答」的默认检索范围（2026-10-15 新增）
   *
   * 用「库上打标记」而不是「配置里写 id 列表」：自增 id 会因删库/建库漂移
   * （删除不复用、新建拿更大值），写死的配置会悬空或失效。 */
  qa_enabled: boolean
  created_at: string
  updated_at: string
  document_count: number
  chunk_count: number
  visible_document_count: number
}

export interface DocItem {
  id: number
  kb_id: number
  root_id?: number
  version_no: number
  is_active: boolean
  filename: string
  file_ext: string
  file_size: number
  content_hash: string
  parse_status: string
  parse_error?: string
  has_conflict: boolean
  chunk_count: number
  /** 服务端落盘的绝对路径（排障用） */
  storage_path: string
  /** public = 所有人可见可检索；private = 仅上传者本人（管理员管理视图可见） */
  visibility: 'public' | 'private'
  owner_id?: number
  uploaded_by_app?: string
  created_at: string
  updated_at: string
  /** 自由标签，如 ['行政', '预算'] */
  tags: string[]
  conflict_count: number
}

/** 标签词表条目。标签本身是自由字符串，此表只用于「下拉复用 + 使用统计」。 */
export interface Tag {
  id: number
  name: string
  description?: string | null
  usage_count: number
  created_at: string
}

/** 通用操作响应。
 *
 * ⚠️ `warnings` 不是可有可无的装饰：删除文档时后端会把「自动回滚复活了哪个旧版本」
 *    「其向量模型已过期需重建」放在这里，必须展示给用户。
 */
export interface OkResult {
  ok: boolean
  message: string
  warnings: string[]
}

/** 上传响应。
 *
 * ⚠️ 后端上传已改为**异步受理**：POST 立刻返回 202 + task_id，
 *    doc_id 与冲突数要等后台任务跑完才写入 task.result。
 *    要拿最终结果请用 `docApi.uploadAndWait`（内部已封装轮询）。
 */
export interface UploadResult {
  task_id: string
  status: string
  message: string
  doc_id?: number
  chunk_count?: number
  /** >0 表示该文档已被挂起（暂不参与检索），需到「冲突管理」处理 */
  conflict_count: number
  /** 与之冲突的已有文档名 */
  conflict_docs: string[]
  warnings: string[]
  /** status=failed 时的失败原因 */
  error_msg?: string | null
  /** 冲突检测状态：checking=后台判定中（文档已入库可检索）/ done / failed */
  conflict_status?: 'checking' | 'done' | 'failed'
}

export interface AuditLog {
  id: number
  actor_type: string
  actor_id?: number
  actor_name?: string
  actor_app_id?: string
  action: string
  resource_type?: string
  resource_id?: number
  resource_name?: string
  detail?: Record<string, unknown>
  result: string
  ip?: string
  created_at: string
}

export interface TaskItem {
  id: string
  task_type: string
  ref_id?: number
  kb_id?: number
  status: string
  progress: number
  stage?: string
  error_msg?: string
  result?: Record<string, any>
  created_by_app?: string
  created_at: string
  started_at?: string
  finished_at?: string
}

export interface SearchResult {
  chunk_id: number
  doc_id: number
  doc_name: string
  kb_id: number
  kb_name?: string
  version_no: number
  heading_path?: string
  content: string
  /** parent-child：命中小块所属的父块上下文（同章节聚合），用于更完整的问答上下文 */
  parent_content?: string
  /** vector | keyword | hybrid —— 该结果由哪一路（或两路）召回 */
  source: string
  vector_score?: number
  keyword_score?: number
  fused_score?: number
  rerank_score?: number
  has_conflict: boolean
  tags: string[]
}

export interface FilterNotice {
  message: string
  suggestion?: string
  relaxable_filters: string[]
  baseline_total: number
}

export interface SearchResponse {
  query: string
  total: number
  results: SearchResult[]
  took_ms: number
  recall_count: number
  filter_notice?: FilterNotice
  degraded: boolean
  degraded_reason?: string
}

export interface ProviderConfig {
  mode: string
  mode_label: string
  embedding: { kind: string; mode: string; model_id: string; ready: boolean; detail: string }
  rerank: { kind: string; mode: string; model_id: string; ready: boolean; detail: string }
  llm: { kind: string; mode: string; model_id: string; ready: boolean; detail: string }
  embedding_dim: number
  options: Record<string, any>
  notice: string
}

export interface ProviderTestResult {
  target: string
  ok: boolean
  provider: string
  model: string
  message: string
  latency_ms: number
}

// ══════════════════════════════════════════════════════════════
//  认证
// ══════════════════════════════════════════════════════════════

export const authApi = {
  login: (username: string, password: string) =>
    http.post<any, { access_token: string; user: any; roles: string[]; permissions: string[] }>(
      '/auth/login',
      { username, password }
    ),
  me: () => http.get<any, any>('/auth/me'),
}

// ══════════════════════════════════════════════════════════════
//  知识库
// ══════════════════════════════════════════════════════════════

export const kbApi = {
  list: (page = 1, pageSize = 50) =>
    http.get<any, Page<KnowledgeBase>>('/kb', { params: { page, page_size: pageSize } }),
  get: (id: number) => http.get<any, KnowledgeBase>(`/kb/${id}`),
  create: (data: Partial<KnowledgeBase>) => http.post<any, KnowledgeBase>('/kb', data),
  update: (id: number, data: Partial<KnowledgeBase>) =>
    http.patch<any, KnowledgeBase>(`/kb/${id}`, data),
  remove: (id: number) => http.delete<any, any>(`/kb/${id}`),
  stats: (id: number) => http.get<any, any>(`/kb/${id}/stats`),
  changeEmbeddingModel: (id: number, data: { embedding_model: string; embedding_dim: number; rebuild: boolean }) =>
    http.post<any, any>(`/kb/${id}/embedding-model`, data),
  /** 重建索引：切换向量模型后必做，否则检索会静默失效 */
  reindex: (id: number, onlyStale = true) =>
    http.post<any, any>(`/kb/${id}/reindex`, null, {
      params: { only_stale: onlyStale },
    }),
}

// ══════════════════════════════════════════════════════════════
//  文档
// ══════════════════════════════════════════════════════════════

export const docApi = {
  list: (kbId: number, params: Record<string, unknown> = {}) =>
    http.get<any, Page<DocItem>>(`/kb/${kbId}/documents`, { params }),
  get: (id: number) => http.get<any, DocItem>(`/documents/${id}`),
  chunks: (id: number, limit = 50) =>
    http.get<any, any[]>(`/documents/${id}/chunks`, { params: { limit } }),
  versions: (id: number) => http.get<any, any[]>(`/documents/${id}/versions`),
  remove: (id: number) => http.delete<any, OkResult>(`/documents/${id}`),
  /** 把某个历史版本恢复为当前活跃版本（版本历史里点「恢复」用） */
  restore: (id: number) => http.post<any, OkResult>(`/documents/${id}/restore`),
  /** 覆盖式设置标签；传空数组表示清空 */
  setTags: (id: number, tags: string[]) =>
    http.post<any, DocItem>(`/documents/${id}/tags`, { tags }),
  removeTag: (id: number, name: string) =>
    http.delete<any, DocItem>(`/documents/${id}/tags/${encodeURIComponent(name)}`),
  /** 切换公开 / 私有（仅上传者本人或管理员可操作） */
  setVisibility: (id: number, visibility: 'public' | 'private') =>
    http.patch<any, DocItem>(`/documents/${id}/visibility`, { visibility }),
  /**
   * 下载原文件。
   * ⚠️ 必须用 blob 拉取后触发下载 —— 原生 <a href> 带不上 Authorization 头，
   *    会直接 401。这是「带鉴权下载」的通用写法。
   */
  download: async (id: number, filename: string) => {
    const blob = await http.get<any, Blob>(`/documents/${id}/download`, {
      responseType: 'blob',
    })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
  },
  /**
   * 预览原文件（内联返回）。
   *
   * ⚠️ 与下载同理：**必须用 blob 拉取** —— `<iframe src>` / `<img src>` 带不上
   *    Authorization 头，直链会 401。后端 `/content` 返回 `inline`，不触发下载。
   *
   * @returns objectURL 与撤销函数；用完务必调用 revoke()
   */
  preview: async (id: number): Promise<{ url: string; revoke: () => void }> => {
    const blob = await http.get<any, Blob>(`/documents/${id}/content`, {
      responseType: 'blob',
    })
    const url = URL.createObjectURL(blob)
    return { url, revoke: () => URL.revokeObjectURL(url) }
  },
  upload: (kbId: number, file: File, isPublic: boolean, tags: string[]) => {
    const form = new FormData()
    form.append('file', file)
    form.append('is_public', isPublic ? 'true' : 'false')
    form.append('tags', JSON.stringify(tags))
    return http.post<any, UploadResult>(`/kb/${kbId}/documents`, form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
  },

  /** 上传并**等待后台任务完成**，返回最终结果。
   *
   * ⚠️ 为什么必须有它：上传接口现在只返回 202 + task_id（立即返回，实测 25ms）。
   *    直接用 `upload` 拿到的 conflict_count 恒为 0、doc_id 为 undefined，
   *    会让「检出冲突」这类提示静默失效 —— 功能看似正常，实际从未生效。
   *
   * @param onTick 每次轮询回调（可传进度，用于展示）
   */
  uploadAndWait: async (
    kbId: number,
    file: File,
    isPublic: boolean,
    tags: string[],
    onTick?: (pct: number) => void,
  ): Promise<UploadResult> => {
    const accepted = await docApi.upload(kbId, file, isPublic, tags)
    const deadline = Date.now() + 10 * 60 * 1000

    // ⚠️ 两段式（2026-10-15）：后端只要「解析 + 向量化入库」完成就置 done，
    //    文档此刻**已可检索**；冲突检测要真调 LLM（数十秒），在后台继续跑，
    //    结论写回**同一条任务**（result.conflict_status）。
    //    这里最多额外等 conflictWaitMs 让冲突结论搭同一趟车回来；等不到就先把
    //    「已入库」结果交给用户 —— 不再让上传弹窗卡在冲突判定上。
    const conflictWaitMs = 45 * 1000
    let doneAt: number | null = null

    const pack = (t: any, cs: UploadResult['conflict_status']): UploadResult => {
      const result = (t.result ?? {}) as Record<string, any>
      return {
        task_id: accepted.task_id,
        status: t.status,
        message: accepted.message,
        doc_id: result.doc_id,
        chunk_count: result.chunk_count,
        conflict_count: result.conflict_count ?? 0,
        conflict_docs: result.conflict_docs ?? [],
        warnings: result.note ? [String(result.note)] : [],
        error_msg: t.error_msg,
        conflict_status: cs,
      }
    }

    while (Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, 700))
      const t = await taskApi.get(accepted.task_id)
      onTick?.(t.progress ?? 0)

      if (t.status === 'failed') return pack(t, 'failed')
      if (t.status !== 'done') continue

      const cs = (((t.result ?? {}) as Record<string, any>).conflict_status ??
        'done') as UploadResult['conflict_status']
      if (cs !== 'checking') return pack(t, cs)

      if (doneAt === null) doneAt = Date.now()
      if (Date.now() - doneAt > conflictWaitMs) return pack(t, 'checking')
    }
    throw new Error('任务超时未完成，请到「任务」列表查看')
  },
}

// ══════════════════════════════════════════════════════════════
//  标签
// ══════════════════════════════════════════════════════════════

// ══════════════════════════════════════════════════════════════
//  检索
// ══════════════════════════════════════════════════════════════

export const searchApi = {
  search: (data: {
    query: string
    kb_ids: number[]
    /** 标签过滤（全部命中），如 ['行政', '预算'] */
    tag_filters?: string[]
    top_k?: number
    rerank?: boolean
  }) => http.post<any, SearchResponse>('/search', data),
}

// ══════════════════════════════════════════════════════════════
//  任务
// ══════════════════════════════════════════════════════════════

export const taskApi = {
  list: (params: Record<string, unknown> = {}) =>
    http.get<any, Page<TaskItem>>('/tasks', { params }),
  get: (id: string) => http.get<any, TaskItem>(`/tasks/${id}`),
}

// ══════════════════════════════════════════════════════════════
//  审计
// ══════════════════════════════════════════════════════════════

export const auditApi = {
  list: (params: Record<string, unknown> = {}) =>
    http.get<any, Page<AuditLog>>('/audit-logs', { params }),
  stats: () => http.get<any, any>('/audit-logs/stats'),
  actions: () => http.get<any, any[]>('/audit-logs/actions'),
}

// ══════════════════════════════════════════════════════════════
//  模型
// ══════════════════════════════════════════════════════════════

export const modelApi = {
  config: () => http.get<any, ProviderConfig>('/models/config'),
  test: (data: Record<string, unknown>) =>
    http.post<any, { mode: string; results: ProviderTestResult[]; all_ok: boolean }>(
      '/models/test',
      data
    ),
  switchMode: (mode: string) => http.post<any, ProviderConfig>('/models/switch', { mode }),
}

// ══════════════════════════════════════════════════════════════
//  系统
// ══════════════════════════════════════════════════════════════

export const systemApi = {
  health: () => http.get<any, any>('/system/health'),
  formats: () => http.get<any, any>('/system/formats'),
  info: () => http.get<any, any>('/system/info'),
  /** 设置页只读信息：员工源（MySQL 地址/表/状态）与存储目录 */
  settings: () =>
    http.get<any, {
      employee_source: {
        kind: string
        host: string
        port: number
        database: string
        table: string
        ok: boolean
        detail: string
      }
      storage: { upload_dir: string; output_dir: string; max_upload_mb: number }
    }>('/system/settings'),
}

// ══════════════════════════════════════════════════════════════
//  问数：历史对话
//
//  ⚠️ 这两个接口在 `/api/*`（**不是** /api/v1），所以走 agentHttp。
//  服务端已按「当前登录用户」过滤，前端拿到的就是自己的会话。
// ══════════════════════════════════════════════════════════════

/** 会话列表项（GET /api/sessions） */
export interface ChatSession {
  session_id: string
  /** 归属用户（管理员切「全部用户」时用来区分是谁的；普通用户恒等于自己） */
  user_id?: number | null
  user_code?: string | null
  /** 会话标题（建会话时取首个问题前 50 字） */
  title?: string | null
  ai_model?: string | null
  channel?: string | null
  client_ip?: string | null
  /** 消息数（一轮 = 用户 + AI 两条） */
  msg_count?: number
  status?: number | null
  create_time?: string | null
  last_msg_at?: string | null
  ended_at?: string | null
  /** 该会话的问答轮次总数 */
  ask_count: number
  /** 其中「知识缺口」（模型答不了）的轮次数 */
  gap_count: number
}

export interface ChatSessionListResult {
  total: number
  returned: number
  limit: number
  offset: number
  truncated: boolean
  sessions: ChatSession[]
  error?: string
  /** 当前账号有没有「看全部用户」的权限（服务端判定，前端据此决定开关显不显示） */
  can_view_all?: boolean
  /** 本次请求实际有没有按「全部用户」返回（权限不足时服务端会降级为 false） */
  all_users?: boolean
}

/**
 * 预设问题（2026-10-20 新增）。
 * 空输入框最劝退：给一批「点一下就能问」的真实示例，新用户不用猜该怎么描述。
 * 文案与分组的维护约定见服务端 `app/secretary/presets.py`。
 */
export interface PresetQuestion {
  id: string
  group: string
  text: string
}

/** 工具调用轨迹的一步（t_chat_trace_step） */
export interface TraceStep {
  trace_id: number
  step_no: number
  step_kind?: string | null
  round_no?: number | null
  tool_name?: string | null
  sql_text?: string | null
  result_rows?: number | null
  cost_ms?: number | null
  model_ms?: number | null
  /** 0 = 成功，1 = 失败（后端 `_save_steps`: `1 if err else 0`） */
  status?: number | null
  error_msg?: string | null
}

/** 一条消息（含该轮的问答口径与质量信息） */
export interface ChatMessage {
  id: number
  seq_no: number
  /** 1 = 用户提问，2 = AI 回答 */
  direction?: number | null
  sender_type?: number | null
  sender_id?: number | null
  reply_to_id?: number | null
  msg_type?: number | null
  content?: string | null
  model?: string | null
  latency_ms?: number | null
  create_time?: string | null

  // ── 以下来自 t_chat_query_trace，只有 AI 回答那条有 ──
  qa_id?: number | null
  /** 名称纠错后的问题 */
  fixed_question?: string | null
  /** 补全时间/地点后的问题 */
  completed_question?: string | null
  name_fix_used?: number | null
  completion_used?: number | null
  period_type?: string | null
  period_key?: string | null
  /** 时间口径文本 */
  time_text?: string | null
  /** 1 = 时间是系统默认（用户没说） */
  time_is_default?: number | null
  place?: string | null
  /** 1 = 地点是系统默认（用户没说） */
  place_is_default?: number | null
  db_query_count?: number | null
  sql_query_count?: number | null
  kb_query_count?: number | null
  /**
   * ⚠️ 服务端字段复用：`with_steps=false` 时是「轨迹步数」(number)；
   * `with_steps=true` 时被覆盖为轨迹数组。用前先判断类型。
   */
  steps?: number | TraceStep[] | null
  no_db_query?: number | null
  /** 1 = 证据不足而拒答（正常行为，不是故障） */
  unverified?: number | null
  /** 1 = 知识缺口 */
  is_gap?: number | null
  elapsed_ms?: number | null
  /** 1 = 赞 / 0 = 踩 / null = 未评 */
  feedback?: number | null
  feedback_note?: string | null
}

export interface ChatHistoryResult {
  session: Omit<ChatSession, 'ask_count' | 'gap_count'>
  total: number
  returned: number
  limit: number
  truncated: boolean
  messages: ChatMessage[]
  error?: string
}

export const chatHistoryApi = {
  /**
   * 会话列表（服务端按登录用户过滤，按最后活动时间倒序）。
   * allUsers=true 仅对管理员生效（服务端会再校验权限，普通用户传了也无效）。
   */
  sessions: (params?: { limit?: number; offset?: number; allUsers?: boolean }) =>
    agentHttp.get<any, ChatSessionListResult>('/api/sessions', {
      params: params
        ? { limit: params.limit, offset: params.offset, all_users: params.allUsers || undefined }
        : undefined,
    }),
  /** 某场会话的完整对话记录；withSteps=true 时每轮附带工具轨迹 */
  history: (sessionId: string, withSteps = false) =>
    agentHttp.get<any, ChatHistoryResult>('/api/history', {
      params: { session_id: sessionId, with_steps: withSteps },
    }),
  /**
   * 删除一场会话（服务端软删，仅限本人的）。
   * 走 POST 而不是 DELETE：部分反向代理会拦 DELETE，服务端两个都支持。
   * 归属不符时服务端返回 404（不返回 403，避免泄露 id 是否存在）。
   */
  remove: (sessionId: string) =>
    agentHttp.post<any, { ok: boolean; session_id: string }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/delete`,
    ),
}

/** 预设问题（问答页一键提问） */
export const presetApi = {
  list: () =>
    agentHttp.get<any, { total: number; groups: string[]; items: PresetQuestion[] }>(
      '/api/presets',
    ),
}

// ══════════════════════════════════════════════════════════════
//  说明书 / 注入 / 评测 / 指标口径（阶段 2–6）
// ══════════════════════════════════════════════════════════════

export type ConfigState = '可改' | '只读·库' | '只读·代码'

export interface SpecRole {
  code: string
  label: string
  description: string
  product: string
}

export interface SpecItem {
  id: number
  name: string
  role_code: string
  space: string
  when_to_use: string
  product: string
  owner: string
  version_no: number
  chars: number
  checks: number
  conflict_with: string[]
  updated_at: string
}

export interface SpecPending {
  id: number
  name: string
  role_code: string
  space: string
  status: string
  version_no: number
  chars: number
  when_to_use: string
  product: string
  owner: string
}

export interface SpecListResult {
  items: SpecItem[]
  pending: SpecPending[]
  menu: string
  count: number
}

export interface SpecPreview {
  id: number
  name: string
  chars: number
  slices: { no: number; text: string }[]
  menu_line: string
  missing: string[]
}

export interface SpecDetail {
  item: any
  owner: string
  body: string
  refs: { name: string; spec_id?: number; resolved: boolean }[]
  conflicts: { id: number; name: string; owner: string }[]
  versions: { version_no: number; chars: number; saved_by: string; saved_at: string }[]
  chars: number
}

export interface InjectionPart {
  name: string
  label: string
  chars: number
  injected: boolean
  share: number
}

export interface InjectPreviewData {
  total: number
  budget: number
  over_budget: boolean
  parts: InjectionPart[]
  compressed: { name: string; why: string; from: number; to: number }[]
  head?: string
  spec?: string
  question?: string
}

export interface InjectItem {
  k: string
  label: string
  chars: number
  source: string
  state: ConfigState
  updated_by: string
  version_no: number
  updated_at: string
}

export interface RegistryNode {
  group: string
  key: string
  label: string
  state: ConfigState
  storage: string
  page: string
  api: string
  affects: string
  updated_by?: string
  updated_at?: string
  version_no?: number
  chars?: number
  values?: Record<string, unknown>
}

export const specsApi = {
  roles: () => http.get<any, { items: SpecRole[] }>('/specs/roles'),
  list: (space?: string) =>
    http.get<any, SpecListResult>('/specs', { params: space ? { space } : undefined }),
  /** 新建技能：直接写正文，不用先传文件（落「待发布」） */
  create: (body: Record<string, unknown>) => http.post<any, any>('/specs', body),
  /** 存草稿：正文与四项一起写，状态回「待发布」 */
  save: (id: number, body: Record<string, unknown>) => http.put<any, any>(`/specs/${id}`, body),
  /** 编辑用原文：任何状态都能读（按归属） */
  edit: (id: number) => http.get<any, any>(`/specs/${id}/edit`),
  retired: () => http.get<any, { items: any[] }>('/specs/retired'),
  upload: (form: FormData) =>
    http.post<any, any>('/specs/upload', form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    }),
  classify: (id: number, data: Record<string, unknown>) =>
    http.post<any, any>(`/specs/${id}/classify`, data),
  get: (id: number) => http.get<any, SpecDetail>(`/specs/${id}`),
  preview: (id: number) => http.get<any, SpecPreview>(`/specs/${id}/preview`),
  publish: (id: number) => http.post<any, any>(`/specs/${id}/publish`),
  retire: (id: number) => http.post<any, any>(`/specs/${id}/retire`),
  enable: (id: number) => http.post<any, any>(`/specs/${id}/enable`),
  tryRun: (data: { name?: string; question?: string; spec_id?: number }) =>
    http.post<any, any>('/specs/try-run', data),
}

export const injectApi = {  items: () =>
    http.get<any, { items: InjectItem[]; budget: number; affects: string; note: string }>(
      '/inject/items',
    ),
  saveText: (k: string, body: string, scope = 'global') =>
    http.post<any, any>('/inject/text', { k, body, scope }),
  text: (k: string, scope = 'global') =>
    http.get<any, { k: string; body: string; label: string; chars: number; source: string }>(
      '/inject/text',
      { params: { k, scope } },
    ),
  budget: () => http.get<any, { resident_chars: number }>('/inject/budget'),
  setBudget: (resident_chars: number) =>
    http.post<any, any>('/inject/budget', { resident_chars }),
  preview: (params: { question?: string; spec_name?: string; session_id?: string }) =>
    http.get<any, InjectPreviewData>('/inject/preview', { params }),
  nodes: () =>
    http.get<any, { items: RegistryNode[]; summary: Record<string, number> }>('/inject/nodes'),
  report: (params: { qa_id?: number; limit?: number }) =>
    http.get<any, any>('/inject/report', { params }),
}

export const runtimeApi = {
  config: () => http.get<any, any>('/runtime/config'),
  save: (values: Record<string, unknown>) => http.put<any, any>('/runtime/config', values),
  test: (values: Record<string, unknown> = {}) => http.post<any, any>('/runtime/test', values),
}

export const catalogApi = {
  seed: () => http.post<any, any>('/catalog/seed'),
  tree: () => http.get<any, { items: any[] }>('/catalog/tree'),
  addNode: (name: string, parent_id?: number | null, note = '') =>
    http.post<any, any>('/catalog/node', { name, parent_id, note }),
  setNode: (id: number, enabled: boolean) =>
    http.post<any, any>(`/catalog/node/${id}/enabled`, { enabled }),
  terms: (dimension = '') => http.get<any, { items: any[] }>('/catalog/terms', { params: { dimension } }),
  addTerm: (dimension: string, term: string, synonyms = '', definition = '') =>
    http.post<any, any>('/catalog/term', { dimension, term, synonyms, definition }),
  setTerm: (id: number, enabled: boolean) =>
    http.post<any, any>(`/catalog/term/${id}/enabled`, { enabled }),
  doc: (id: number) => http.get<any, any>(`/catalog/doc/${id}`),
  docs: (kb_id: number) => http.get<any, { items: any[] }>('/catalog/docs', { params: { kb_id } }),
  saveDoc: (id: number, data: Record<string, unknown>) =>
    http.post<any, any>(`/catalog/doc/${id}`, data),
  completeness: () => http.get<any, any>('/catalog/completeness'),
  evalList: (kb_id = 0) => http.get<any, { items: any[] }>('/catalog/eval', { params: { kb_id } }),
  evalSeed: () => http.post<any, any>('/catalog/eval/seed'),
  evalAdd: (kb_id: number, question: string, expect_doc = '', note = '') =>
    http.post<any, any>('/catalog/eval', { kb_id, question, expect_doc, note }),
  evalRemove: (id: number) => http.delete<any, any>(`/catalog/eval/${id}`),
  evalRun: (data: { kb_ids: number[]; top_k?: number }) =>
    http.post<any, any>('/catalog/eval/run', data),
}

export const promptsApi = {
  overview: () => http.get<any, any>('/prompts/overview'),
  impact: () => http.get<any, any>('/prompts/impact'),
  impactBody: (key: string) => http.get<any, any>('/prompts/impact/body', { params: { key } }),
  impactOffice: () => http.get<any, any>('/prompts/impact/office'),
  impactOfficeBody: (key: string) =>
    http.get<any, any>('/prompts/impact/office/body', { params: { key } }),
  complete: () => http.get<any, any>('/prompts/complete'),
  saveComplete: (rows: unknown[]) => http.put<any, any>('/prompts/complete', { rows }),
  lexicon: (key: string, q = '', page = 1, pageSize = 20) =>
    http.get<any, any>(`/prompts/lexicon/${key}`, {
      params: { q, limit: pageSize, offset: (page - 1) * pageSize },
    }),
  lexiconTables: () => http.get<any, any>('/prompts/lexicon'),
  lexiconCreate: (key: string, data: Record<string, unknown>) =>
    http.post<any, any>(`/prompts/lexicon/${key}`, data),
  lexiconUpdate: (key: string, id: number, data: Record<string, unknown>) =>
    http.put<any, any>(`/prompts/lexicon/${key}/${id}`, data),
  lexiconDelete: (key: string, id: number) =>
    http.delete<any, any>(`/prompts/lexicon/${key}/${id}`),
  lexiconStatus: () => http.get<any, any>('/prompts/lexicon/status'),
  lexiconImport: (form: FormData) => http.post<any, any>('/prompts/lexicon/import', form),
  lexiconReload: () => http.post<any, any>('/prompts/lexicon/reload', {}),
  lexiconTry: (q: string) => http.post<any, any>('/prompts/lexicon/try', { q }),
  lexiconDownload: async (kind: 'template' | 'export', key: string) => {
    const blob = await http.get<any, Blob>(`/prompts/lexicon/${kind}/${key}`, {
      responseType: 'blob',
    })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${key}_${kind === 'template' ? 'template' : 'export'}.csv`
    a.click()
    URL.revokeObjectURL(url)
  },
  material: (slot: string) => http.get<any, any>(`/prompts/material/${slot}`),
  materialSave: (slot: string, sections: unknown[]) =>
    http.put<any, any>(`/prompts/material/${slot}`, { sections }),
  materialImport: (slot: string, text: string) =>
    http.post<any, any>(`/prompts/material/${slot}/import`, { text }),
  materialDeleted: (slot: string) =>
    http.get<any, any>(`/prompts/material/${slot}/deleted`),
  deleteSection: (id: number) => http.delete<any, any>(`/prompts/material/section/${id}`),
  restoreSection: (id: number) =>
    http.post<any, any>(`/prompts/material/section/${id}/restore`),
  texts: () => http.get<any, any>('/prompts/texts'),
  saveTextKey: (key: string, body: string) =>
    http.put<any, any>(`/prompts/texts/${key}`, { body }),
  resetTextKey: (key: string) => http.delete<any, any>(`/prompts/texts/${key}`),
  tools: () => http.get<any, any>('/prompts/tools'),
}

// ══════════════════════════════════════════════════════════════
//  现场配置（UI-001）：三条连接 + 连通性测试 + 保存并重连
// ══════════════════════════════════════════════════════════════

export const siteApi = {
  status: () => siteHttp.get<any, any>('/status'),
  config: () => siteHttp.get<any, any>('/config'),
  save: (body: Record<string, unknown>) => siteHttp.put<any, any>('/config', body),
  test: (body: Record<string, unknown>) => siteHttp.post<any, any>('/test', body),
}

// ══════════════════════════════════════════════════════════════
//  我的（2026-12-03）：个人偏好 / 我的资料库 —— 只返回本人那一份
// ══════════════════════════════════════════════════════════════

export const meApi = {
  prefs: () =>
    agentHttp.get<any, { user_id: number; prefs: Record<string, unknown>; whitelist: Record<string, string> }>(
      '/api/me/prefs'
    ),
  savePrefs: (prefs: Record<string, unknown>) =>
    agentHttp.post<any, any>('/api/me/prefs', { prefs }),
  personalKb: () => agentHttp.get<any, any>('/api/me/personal-kb'),
  setDocType: (docId: number, docType: 'rule' | 'doc') =>
    agentHttp.patch<any, any>(`/api/me/personal-kb/${docId}/type`, { doc_type: docType }),
}

// ══════════════════════════════════════════════════════════════
//  账号与权限（只读）：员工来自 HR 的 t_employee，本地不改
// ══════════════════════════════════════════════════════════════

export const usersApi = {
  list: () => http.get<any, any[]>('/users'),
  roles: () => http.get<any, any[]>('/roles'),
  permissions: () => http.get<any, any[]>('/permissions'),
}

