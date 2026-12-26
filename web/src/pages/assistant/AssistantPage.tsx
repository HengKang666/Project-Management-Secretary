import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import {
  ArrowLeftOutlined,
  ArrowUpOutlined,
  HistoryOutlined,
  LoadingOutlined,
  PlusOutlined,
  ReloadOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import { useAuth } from '../../store/auth'
import {
  assistantApi,
  type AssistantConversation,
  type AssistantMessage,
  type AssistantSource,
  type AssistantToolCall,
} from '../../api/office/assistant'

/**
 * 首页 → AI 助手（UI-04）：接 AGENT-01 新接口（非流式）。
 * - 左侧历史会话（GET /conversations），点开回填历史（GET /conversations/{id}/messages）；
 * - 发送走 POST /api/office/assistant/turns：首次不带 conversation_id，后续带上回包里的 id；
 * - 回答渲染 Markdown 粗体，下面列 sources 来源，tool_calls 折叠展示；
 * - 写操作本版只展示「需本人确认；本次未执行」，前端不造确认按钮、不调用写工具。
 */

const STATUS_LABEL: Record<string, string> = {
  login_required: '需要随州登录',
  mcp_error: '连接随州业务系统失败',
  model_error: '模型调用失败',
  error: '这次没有完成',
  max_steps: '步骤过多，未完成',
  no_tools: '随州业务系统没有可用工具',
}

const SOURCE_SYSTEM: Record<string, string> = { suizhou: '随州供电业务系统' }

const EXAMPLES = [
  '查一下工单 888091 现在的状态',
  '2026 年随州工单数是多少？',
  '把工单 888091 改成施工中',
]

interface UiMessage extends AssistantMessage {
  error?: { code?: string; message?: string }
}

function entityText(v: unknown): string {
  if (v == null) return ''
  if (typeof v === 'string') return v.trim()
  if (typeof v === 'number' || typeof v === 'boolean') return String(v)
  return ''
}

function fmtDateTime(v: unknown): string {
  const s = entityText(v)
  if (!s) return ''
  const d = new Date(s)
  if (Number.isNaN(d.getTime())) return s
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
}

function fmtWhen(iso?: string): string {
  if (!iso) return ''
  const d = dayjs(iso)
  if (!d.isValid()) return ''
  return d.isSame(dayjs(), 'day') ? d.format('HH:mm') : d.format('M月D日 HH:mm')
}

function fmtArgs(args?: Record<string, unknown>): string {
  if (!args || typeof args !== 'object') return ''
  try {
    return JSON.stringify(args)
  } catch {
    return ''
  }
}

function toolStatusText(t: AssistantToolCall): string {
  if (t.status === 'blocked') return '已拦截'
  if (t.status === 'failed') return '失败'
  if (t.status === 'done') return '完成'
  return t.status || '未知'
}

/** sources 里「有值才显示」的行。 */
function sourceRows(src: AssistantSource): Array<[string, string]> {
  const rows: Array<[string, string]> = []
  const sysRaw = entityText(src.system)
  const sys = sysRaw ? SOURCE_SYSTEM[sysRaw] || sysRaw : ''
  if (sys) rows.push(['系统', sys])
  if (src.tool) rows.push(['工具', String(src.tool)])

  const metricCode = entityText(src.metric)
  const metricName = entityText(src.metric_name)
  if (metricCode || metricName) {
    const label = metricName && metricCode ? `${metricName}（${metricCode}）` : metricName || metricCode
    rows.push(['指标', label])
  }
  const period = entityText(src.period)
  if (period) rows.push(['周期', period])

  const tr = src.time_range
  if (typeof tr === 'string') {
    if (tr.trim()) rows.push(['时间范围', tr.trim()])
  } else if (tr && typeof tr === 'object') {
    const from = entityText(tr.from)
    const to = entityText(tr.to)
    const field = entityText(tr.field)
    const rng = from && to ? `${from} 至 ${to}` : from || to
    if (rng) rows.push(['时间范围', field ? `${rng}（${field}）` : rng])
  }

  const cutoff = fmtDateTime(src.data_cutoff)
  if (cutoff) rows.push(['数据截止时间', cutoff])
  const latest = entityText(src.data_latest)
  if (latest) rows.push(['数据最新', latest])
  const unit = entityText(src.unit)
  if (unit) rows.push(['单位', unit])

  const scope = src.data_scope
  if (typeof scope === 'string') {
    if (scope.trim()) rows.push(['数据范围', scope.trim()])
  } else if (scope && typeof scope === 'object') {
    const desc = entityText(scope.description)
    const mode = entityText(scope.mode)
    const val = [desc, mode ? `mode=${mode}` : ''].filter(Boolean).join(' · ')
    if (val) rows.push(['数据范围', val])
  }

  if (src.value != null && (typeof src.value === 'string' || typeof src.value === 'number')) {
    rows.push(['数值', String(src.value)])
  }

  const w = src.workorder
  if (w && typeof w === 'object') {
    const wk = w as Record<string, unknown>
    const parts: string[] = []
    const idPart = wk.id != null ? `#${String(wk.id)}` : ''
    const code = entityText(wk.workCode)
    if (idPart || code) parts.push([idPart, code].filter(Boolean).join(' '))
    const name = entityText(wk.workName)
    if (name) parts.push(name)
    if (wk.workStatus != null) parts.push(`状态 ${entityText(wk.workStatus)}`)
    const company = entityText(wk.powerCompanyName)
    if (company) parts.push(company)
    const area = entityText(wk.powerAreaName)
    if (area) parts.push(area)
    const upd = entityText(wk.updateTime)
    if (upd) parts.push(`更新 ${upd}`)
    if (parts.length) rows.push(['工单', parts.join(' · ')])
  }
  return rows
}

/** 回答里的 **粗体** 与 `行内代码`；其余按纯文本输出（不注入 HTML）。 */
function RichText({ text }: { text: string }) {
  const parts = String(text || '').split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/g)
  return (
    <div className="msg-text asst-answer">
      {parts.map((p, i) => {
        if (p.length > 4 && p.startsWith('**') && p.endsWith('**')) {
          return <strong key={i}>{p.slice(2, -2)}</strong>
        }
        if (p.length > 2 && p.startsWith('`') && p.endsWith('`')) {
          return <code key={i}>{p.slice(1, -1)}</code>
        }
        return <span key={i}>{p}</span>
      })}
    </div>
  )
}

function SourceList({ sources }: { sources?: AssistantSource[] }) {
  const list = (sources || []).map((s) => ({ rows: sourceRows(s) })).filter((s) => s.rows.length > 0)
  if (!list.length) return null
  return (
    <div className="asst-sources" data-testid="assistant-sources">
      <div className="asst-sources-title">
        来源 <span className="asst-sources-count">{list.length}</span>
      </div>
      {list.map((s, i) => (
        <div className="asst-source" data-testid="assistant-source" key={i}>
          {s.rows.map(([k, v]) => (
            <div className="asst-source-row" key={k}>
              <span className="asst-source-k">{k}</span>
              <span className="asst-source-v">{v}</span>
            </div>
          ))}
        </div>
      ))}
    </div>
  )
}

function ToolCalls({ calls }: { calls?: AssistantToolCall[] }) {
  const list = calls || []
  if (!list.length) return null
  const done = list.filter((t) => t.status === 'done').length
  const failed = list.filter((t) => t.status === 'failed').length
  const blocked = list.filter((t) => t.status === 'blocked').length
  const writeBlocked = list.filter((t) => t.blocked && t.confirmation_required)
  return (
    <div className="asst-toolcall" data-testid="assistant-toolcalls">
      {writeBlocked.map((t, i) => (
        <div className="asst-blocked" data-testid="assistant-blocked" role="note" key={`b-${i}`}>
          <strong>写操作，需本人确认；本次未执行</strong>
          <span className="asst-blocked-meta">
            {t.tool}
            {t.arguments && Object.keys(t.arguments).length ? ` · ${fmtArgs(t.arguments)}` : ''}
          </span>
        </div>
      ))}
      <details className="asst-tools" data-testid="assistant-tool-details">
        <summary>
          工具调用 {list.length} 次
          <span className="asst-tools-counts">
            {done} 完成 · {failed} 失败 · {blocked} 拦截
          </span>
        </summary>
        <div className="asst-tool-list">
          {list.map((t, i) => (
            <div
              className="asst-tool"
              data-testid="assistant-tool"
              data-tool={t.tool}
              data-status={t.status || ''}
              key={i}
            >
              <div className="asst-tool-head">
                <code className="asst-tool-name">{t.tool}</code>
                <span className={`asst-tool-badge ${t.status || 'unknown'}`}>{toolStatusText(t)}</span>
              </div>
              {t.arguments && Object.keys(t.arguments).length > 0 && (
                <div className="asst-tool-argline">
                  <span>参数</span>
                  <code>{fmtArgs(t.arguments)}</code>
                </div>
              )}
              {t.blocked && t.confirmation_required ? (
                <div className="asst-tool-note blocked">写操作，需本人确认；本次未执行</div>
              ) : t.status === 'blocked' ? (
                <div className="asst-tool-note blocked">该工具不在可用范围内（本版只读），本次未执行。</div>
              ) : t.status === 'failed' ? (
                <div className="asst-tool-note failed">失败：{t.error || t.message || '工具调用失败'}</div>
              ) : t.message ? (
                <div className="asst-tool-note">{t.message}</div>
              ) : null}
            </div>
          ))}
        </div>
      </details>
    </div>
  )
}

export default function AssistantPage() {
  const { user } = useAuth()
  const name = (user?.display_name || user?.username || '我').trim()
  const initial = name.slice(0, 1) || '我'
  const [sp, setSp] = useSearchParams()

  const [convs, setConvs] = useState<AssistantConversation[]>([])
  const [convLoading, setConvLoading] = useState(true)
  const [convError, setConvError] = useState('')
  const [activeId, setActiveId] = useState<number | null>(null)
  const [msgs, setMsgs] = useState<UiMessage[]>([])
  const [msgLoading, setMsgLoading] = useState(false)
  const [msgError, setMsgError] = useState('')
  const [booted, setBooted] = useState(false)
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [sendError, setSendError] = useState('')
  const [notice, setNotice] = useState('')
  const [convsOpen, setConvsOpen] = useState(false)

  const scrollRef = useRef<HTMLDivElement | null>(null)
  const taRef = useRef<HTMLTextAreaElement | null>(null)
  const bootRef = useRef(false)
  const qDoneRef = useRef(false)
  const msgSeqRef = useRef(0)
  const sendingRef = useRef(false)
  const lastFailedRef = useRef('')

  const loadMessages = useCallback(async (id: number) => {
    const seq = ++msgSeqRef.current
    setMsgLoading(true)
    setMsgError('')
    try {
      const r = await assistantApi.messages(id, 200)
      if (seq !== msgSeqRef.current) return
      setMsgs(r.items || [])
    } catch (e: any) {
      if (seq !== msgSeqRef.current) return
      setMsgs([])
      setMsgError(e?.message || '历史消息加载失败')
    } finally {
      if (seq === msgSeqRef.current) setMsgLoading(false)
    }
  }, [])

  // 首屏：会话列表 → 默认打开最近一条并加载历史；之后才允许消费首页带来的 ?q=
  useEffect(() => {
    if (bootRef.current) return
    bootRef.current = true
    void (async () => {
      setConvLoading(true)
      try {
        const r = await assistantApi.conversations(30)
        const list = r.items || []
        setConvs(list)
        setConvError('')
        if (list[0]) {
          setActiveId(list[0].id)
          await loadMessages(list[0].id)
        }
      } catch (e: any) {
        setConvError(e?.message || '会话列表加载失败')
      } finally {
        setConvLoading(false)
        setBooted(true)
      }
    })()
  }, [loadMessages])

  const refreshConversations = useCallback(async () => {
    try {
      const r = await assistantApi.conversations(30)
      setConvs(r.items || [])
      setConvError('')
    } catch {
      /* 列表刷新失败不打断当前对话 */
    }
  }, [])

  const reloadConversations = useCallback(async () => {
    setConvLoading(true)
    setConvError('')
    try {
      const r = await assistantApi.conversations(30)
      setConvs(r.items || [])
    } catch (e: any) {
      setConvError(e?.message || '会话列表加载失败')
    } finally {
      setConvLoading(false)
    }
  }, [])

  const sendText = useCallback(
    async (raw: string, convOverride?: number | null) => {
      const text = String(raw || '').trim()
      if (!text || sendingRef.current) return
      const cid = convOverride !== undefined ? convOverride : activeId
      sendingRef.current = true
      setSending(true)
      setSendError('')
      setNotice('')
      setInput('')
      lastFailedRef.current = text
      const tempId = -Date.now()
      const tempUser: UiMessage = {
        id: tempId,
        conversation_id: cid ?? 0,
        role: 'user',
        content: text,
        created_at: new Date().toISOString(),
      }
      setMsgs((prev) => [...prev, tempUser])
      try {
        const res = await assistantApi.turn(text, cid ?? null)
        const assistant: UiMessage = {
          id: res.assistant_message_id ?? tempId - 1,
          conversation_id: res.conversation_id,
          role: 'assistant',
          content: res.answer || '',
          status: res.status || 'done',
          sources: res.sources || [],
          tool_calls: res.tool_calls || [],
          model: res.model || '',
          created_at: new Date().toISOString(),
          error: res.error,
        }
        setMsgs((prev) => [...prev, assistant])
        if (cid == null) setActiveId(res.conversation_id)
        void refreshConversations()
      } catch (e: any) {
        // HTTP/网络失败：撤掉乐观用户气泡，把文字放回输入框，给出重试
        setMsgs((prev) => prev.filter((m) => m.id !== tempId))
        setInput((prev) => prev || text)
        setSendError(e?.message || '发送失败，请稍后再试')
      } finally {
        sendingRef.current = false
        setSending(false)
      }
    },
    [activeId, refreshConversations]
  )

  // 首页入口带来的文字：首屏完成后自动发送一次（并清掉地址栏参数）；附件本版不支持，给提示
  useEffect(() => {
    if (!booted || qDoneRef.current) return
    const q = (sp.get('q') || '').trim()
    const fids = (sp.get('file_ids') || '').trim()
    if (!q && !fids) {
      qDoneRef.current = true
      return
    }
    qDoneRef.current = true
    const next = new URLSearchParams(sp)
    next.delete('q')
    next.delete('file_ids')
    setSp(next, { replace: true })
    if (q) {
      void sendText(q, activeId)
      if (fids) setNotice('本版 AI 助手暂不支持随问题附文件，已只发送文字。')
    } else {
      setNotice('本版 AI 助手暂不支持随问题附文件；请把问题直接打在输入框里。')
    }
  }, [booted, sp, setSp, activeId, sendText])

  // 自动滚到最新
  useEffect(() => {
    const el = scrollRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [msgs, sending, msgLoading])

  // 输入框高度跟随内容
  useEffect(() => {
    const el = taRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 132)}px`
  }, [input])

  const openConversation = (id: number) => {
    if (sendingRef.current) return
    if (id === activeId) {
      setConvsOpen(false)
      return
    }
    setActiveId(id)
    setSendError('')
    setNotice('')
    setConvsOpen(false)
    void loadMessages(id)
  }

  const newConversation = () => {
    if (sendingRef.current) return
    msgSeqRef.current += 1
    setMsgLoading(false)
    setMsgError('')
    setActiveId(null)
    setMsgs([])
    setSendError('')
    setNotice('')
    setConvsOpen(false)
    window.setTimeout(() => taRef.current?.focus(), 0)
  }

  const retryFrom = (idx: number) => {
    if (sendingRef.current) return
    for (let i = idx - 1; i >= 0; i--) {
      const m = msgs[i]
      if (m.role === 'user' && m.content.trim()) {
        void sendText(m.content, activeId)
        return
      }
    }
  }

  const submit = () => {
    if (sendingRef.current) return
    const text = input.trim()
    if (!text) return
    void sendText(text, activeId)
  }

  // ── 消息渲染 ──
  const nodes: ReactNode[] = []
  let lastDay = ''
  msgs.forEach((m, idx) => {
    if (m.created_at) {
      const d = dayjs(m.created_at)
      const day = d.isValid() ? d.format('YYYY-MM-DD') : ''
      if (day && day !== lastDay) {
        lastDay = day
        nodes.push(
          <div className="date-sep" key={`day-${day}-${idx}`}>
            {d.isSame(dayjs(), 'day') ? '今天' : d.format('M月D日')}
          </div>
        )
      }
    }
    if (m.role === 'user') {
      nodes.push(
        <div className="msg user" data-role="user" data-testid="assistant-user-msg" key={m.id}>
          <div className="msg-avatar">{initial}</div>
          <div className="msg-col">
            <div className="msg-meta">
              <span className="mono">{fmtWhen(m.created_at)}</span>
              <span className="msg-name">你</span>
            </div>
            <div className="bubble">{m.content}</div>
          </div>
        </div>
      )
      return
    }
    const st = m.status || 'done'
    const isLast = idx === msgs.length - 1
    const errorLike = st !== 'done'
    const retryable = isLast && errorLike
    nodes.push(
      <div
        className="msg assistant"
        data-role="assistant"
        data-testid="assistant-msg"
        data-status={st}
        key={m.id}
      >
        <div className="msg-avatar ai">AI</div>
        <div className="msg-col">
          <div className="msg-meta">
            <span className="msg-name">AI 助手</span>
            <span className="mono">{fmtWhen(m.created_at)}</span>
          </div>
          {st === 'login_required' ? (
            <div className="asst-status warn" data-testid="assistant-login-required" role="status">
              <strong>需要随州登录</strong>
              <div className="asst-status-text">
                {m.content || '当前账号没有有效的随州登录态，请重新登录并授权随州账号。'}
              </div>
              {retryable && (
                <button
                  type="button"
                  className="asst-retry"
                  data-testid="assistant-retry"
                  onClick={() => retryFrom(idx)}
                >
                  <ReloadOutlined /> 重试
                </button>
              )}
            </div>
          ) : (
            <>
              {m.content ? <RichText text={m.content} /> : null}
              {errorLike && (
                <div
                  className={`asst-status ${st === 'no_tools' ? 'warn' : 'err'}`}
                  data-testid="assistant-error"
                  data-status={st}
                  role="status"
                >
                  <div className="asst-status-body">
                    <strong>{STATUS_LABEL[st] || '这次没有完成'}</strong>
                    {m.error?.message && m.error.message !== m.content && (
                      <div className="asst-status-text">{m.error.message}</div>
                    )}
                  </div>
                  {retryable && (
                    <button
                      type="button"
                      className="asst-retry"
                      data-testid="assistant-retry"
                      onClick={() => retryFrom(idx)}
                    >
                      <ReloadOutlined /> 重试
                    </button>
                  )}
                </div>
              )}
            </>
          )}
          <SourceList sources={m.sources} />
          <ToolCalls calls={m.tool_calls} />
        </div>
      </div>
    )
  })

  const convList = (
    <aside className="asst-convs" data-testid="assistant-conversations" aria-label="历史会话">
      <div className="asst-convs-head">
        <strong>历史会话</strong>
        <span>{convs.length}</span>
      </div>
      <div className="asst-convs-list">
        {convLoading && (
          <div className="asst-convs-empty">
            <LoadingOutlined spin /> 正在加载…
          </div>
        )}
        {!convLoading && convError && (
          <div className="asst-convs-err" role="alert">
            <div>会话列表没加载出来：{convError}</div>
            <button type="button" className="asst-retry" onClick={() => void reloadConversations()}>
              <ReloadOutlined /> 重试
            </button>
          </div>
        )}
        {!convLoading && !convError && convs.length === 0 && (
          <div className="asst-convs-empty">还没有会话。问一句就会留在这里。</div>
        )}
        {convs.map((c) => (
          <button
            key={c.id}
            type="button"
            className={`asst-conv${c.id === activeId ? ' active' : ''}`}
            onClick={() => openConversation(c.id)}
            data-testid={`assistant-conv-${c.id}`}
            aria-current={c.id === activeId ? 'true' : undefined}
            title={c.title || '新对话'}
            disabled={sending}
          >
            <span className="asst-conv-title">{c.title || '新对话'}</span>
            <span className="asst-conv-meta">
              <span>{fmtWhen(c.updated_at)}</span>
              <span>{c.message_count != null ? `${c.message_count} 条` : ''}</span>
            </span>
          </button>
        ))}
      </div>
    </aside>
  )

  return (
    <div className="assistant-page" data-testid="assistant-page">
      <div className="assistant-head assistant-head-wide">
        <Link to="/" className="assistant-back" aria-label="返回首页" data-testid="assistant-back">
          <ArrowLeftOutlined />
        </Link>
        <div className="assistant-title-wrap">
          <h1>AI 助手</h1>
          <p>查工单、查指标直接问；写操作本版只提示需本人确认，不会执行</p>
        </div>
        <div className="assistant-head-actions">
          <button
            type="button"
            className="asst-head-btn"
            onClick={newConversation}
            data-testid="assistant-new"
            disabled={sending}
          >
            <PlusOutlined /> 新对话
          </button>
          <button
            type="button"
            className={`asst-head-btn asst-convs-toggle${convsOpen ? ' active' : ''}`}
            onClick={() => setConvsOpen((v) => !v)}
            data-testid="assistant-convs-toggle"
            aria-expanded={convsOpen}
          >
            <HistoryOutlined /> {convsOpen ? '返回对话' : '会话'}
          </button>
        </div>
      </div>

      <div className={`assistant-layout${convsOpen ? ' show-convs' : ''}`}>
        {convList}
        <main className="assistant-main">
          <div className="chat-scroll assistant-scroll" ref={scrollRef} data-testid="assistant-chat">
            <div className="chat-col assistant-chat-col">
              {msgLoading && (
                <div className="asst-loading" data-testid="assistant-messages-loading">
                  <LoadingOutlined spin /> 正在加载会话…
                </div>
              )}
              {!msgLoading && msgError && (
                <div className="asst-msgerr" role="alert" data-testid="assistant-messages-error">
                  <span>历史消息没加载出来：{msgError}</span>
                  {activeId != null && (
                    <button type="button" className="asst-retry" onClick={() => void loadMessages(activeId)}>
                      <ReloadOutlined /> 重试
                    </button>
                  )}
                </div>
              )}
              {!msgLoading && !msgError && msgs.length === 0 && !sending && (
                <div className="asst-empty" data-testid="assistant-empty">
                  <div className="asst-empty-mark">AI</div>
                  <h2>问点什么？</h2>
                  <p>本版可以查随州工单、查指标口径；写操作只提示「需本人确认」，不会执行。</p>
                  <div className="asst-empty-examples">
                    {EXAMPLES.map((q) => (
                      <button
                        key={q}
                        type="button"
                        className="asst-example"
                        onClick={() => {
                          setInput(q)
                          window.setTimeout(() => taRef.current?.focus(), 0)
                        }}
                      >
                        {q}
                      </button>
                    ))}
                  </div>
                </div>
              )}
              {!msgLoading && nodes}
              {sending && (
                <div className="msg assistant" data-testid="assistant-sending">
                  <div className="msg-avatar ai">AI</div>
                  <div className="msg-col">
                    <div className="msg-meta">
                      <span className="msg-name">AI 助手</span>
                    </div>
                    <div className="msg-text asst-thinking">
                      <LoadingOutlined spin /> 正在查询，通常需要几秒…
                    </div>
                  </div>
                </div>
              )}
            </div>
          </div>

          {(sendError || notice) && (
            <div className="asst-banners">
              {sendError && (
                <div className="asst-send-error" role="alert" data-testid="assistant-send-error">
                  <span>发送失败：{sendError}</span>
                  <button
                    type="button"
                    className="asst-retry"
                    onClick={() => {
                      const t = lastFailedRef.current
                      if (t) void sendText(t, activeId)
                    }}
                  >
                    <ReloadOutlined /> 重试
                  </button>
                </div>
              )}
              {notice && <div className="asst-notice">{notice}</div>}
            </div>
          )}

          <div className="chat-foot asst-chat-foot">
            <form
              className="composer asst-composer"
              onSubmit={(e) => {
                e.preventDefault()
                submit()
              }}
              aria-label="继续跟 AI 助手说"
            >
              <textarea
                ref={taRef}
                className="composer-input"
                value={input}
                rows={1}
                aria-label="给 AI 助手发消息"
                placeholder="继续问 AI 助手，例如：查一下工单 888091 现在的状态"
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key !== 'Enter' || e.shiftKey) return
                  if (e.nativeEvent.isComposing) return
                  e.preventDefault()
                  submit()
                }}
              />
              <div className="composer-foot">
                <span className="hint">Enter 发送 · Shift+Enter 换行 · 回答通常需要几秒</span>
                <button
                  type="submit"
                  className="send-btn"
                  aria-label={sending ? '正在回答' : '发送'}
                  title={sending ? '正在回答…' : '发送'}
                  data-testid="assistant-send"
                  data-loading={sending ? 'true' : 'false'}
                  disabled={sending || !input.trim()}
                >
                  {sending ? <LoadingOutlined spin /> : <ArrowUpOutlined />}
                </button>
              </div>
            </form>
          </div>
        </main>
      </div>
    </div>
  )
}
