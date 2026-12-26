import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { App, Drawer, Spin } from 'antd'
import {
  ArrowUpOutlined,
  AudioOutlined,
  FileOutlined,
  FileTextOutlined,
  PaperClipOutlined,
  ReloadOutlined,
  RightOutlined,
  StopOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import { useAuth } from '../../store/auth'
import { agentHttp, getToken } from '../../api/client'
import {
  chatApi,
  formatDue,
  msgText,
  wsUrl,
  type ApiDraft,
  type ApiMsg,
} from '../../workbench/chatApi'
import { useSecretaryTurns } from '../../workbench/useSecretaryTurns'
import { officeFileApi } from '../../workbench/secretaryTurns'
import { attachmentErrorText } from '../../workbench/uploadError'
import { casesApi } from '../../api/office/cases'
import SecretaryCard from './SecretaryCard'

const mergeMsgs = (prev: ApiMsg[], incoming: ApiMsg[]): ApiMsg[] => {
  const map = new Map<number, ApiMsg>()
  for (const m of prev) map.set(m.id, m)
  for (const m of incoming) {
    const cur = map.get(m.id)
    map.set(m.id, cur ? { ...cur, ...m } : m)
  }
  return [...map.values()].sort((a, b) => (a.seq || 0) - (b.seq || 0))
}

const fmtSize = (n?: number) => {
  if (!n || n <= 0) return ''
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

const attOf = (m: ApiMsg): { name: string; size: number; url: string } | null => {
  if ((m.kind !== 'file' && m.kind !== 'image') || !m.body || typeof m.body !== 'object') return null
  const b: any = m.body
  const name = String(b.file_name || b.name || '附件')
  return { name, size: Number(b.file_size || b.size || 0), url: String(b.url || '') }
}

const cardFromRun = (run: any) => ({
  type: 'case',
  case_run_id: run?.id,
  case_code: run?.case_code || '',
  title: run?.confirm_sheet?.title || run?.case_code || '事项',
  status: run?.status || 'collecting',
  steps: Array.isArray(run?.steps) ? run.steps : [],
  confirm: run?.confirm_sheet || {},
  draft_id: run?.draft_id,
  action_draft_id: run?.draft_id,
  receipt: run?.receipt || {},
  summary: '',
})

const RUN_STATUS: Record<string, string> = {
  collecting: '收集中',
  checking: '核对中',
  await_confirm: '待确认',
  submitted: '已提交',
  done: '已完成',
  failed: '未完成',
  cancelled: '已取消',
}

/**
 * 我的秘书 · 对话（UI-01b）：每个用户唯一一条秘书长会话（无会话列表）。
 * 发消息走 POST /api/office/secretary/turns；右侧案头打开事项确认单（CASE-01）。
 */
export default function SecretaryChat() {
  const { user } = useAuth()
  const me = user?.username || ''
  const { message } = App.useApp()
  const [sp, setSp] = useSearchParams()
  const initial = (user?.display_name || user?.username || '我').trim().slice(0, 1) || '我'
  const aliveRef = useRef(true)
  const [convId, setConvId] = useState('')
  const convIdRef = useRef('')
  convIdRef.current = convId
  const [msgs, setMsgs] = useState<ApiMsg[]>([])
  const msgsRef = useRef<ApiMsg[]>([])
  msgsRef.current = msgs
  const [hasMore, setHasMore] = useState(false)
  const [loading, setLoading] = useState(true)
  const [loadErr, setLoadErr] = useState('')
  const [earlierBusy, setEarlierBusy] = useState(false)
  const [drafts, setDrafts] = useState<ApiDraft[]>([])
  const [input, setInput] = useState('')
  const [uploading, setUploading] = useState(false)
  const fileRef = useRef<HTMLInputElement>(null)
  const taRef = useRef<HTMLTextAreaElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const lastIdRef = useRef<number | null>(null)
  const readSeqRef = useRef(0)
  const [rec, setRec] = useState<'idle' | 'recording' | 'transcribing'>('idle')
  const recRef = useRef<{ mr: MediaRecorder; stream: MediaStream; chunks: Blob[] } | null>(null)

  const [caseCard, setCaseCard] = useState<any | null>(null)
  const [caseStage, setCaseStage] = useState<'idle' | 'second' | 'submitting' | 'done'>('idle')
  const [caseErr, setCaseErr] = useState('')
  const [caseNote, setCaseNote] = useState('')
  const [stateHash, setStateHash] = useState('')
  const [detailsOpen, setDetailsOpen] = useState(false)
  const [basisOpen, setBasisOpen] = useState(false)
  const [runs, setRuns] = useState<any[]>([])
  const [cites, setCites] = useState<any[] | null>(null)
  const [railOpen, setRailOpen] = useState(false)
  const caseSigRef = useRef('')
  const timersRef = useRef<number[]>([])
  const qDoneRef = useRef(false)

  useEffect(() => {
    aliveRef.current = true
    return () => {
      aliveRef.current = false
      for (const t of timersRef.current) window.clearTimeout(t)
      abortVoice()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const abortVoice = () => {
    const cur = recRef.current
    if (!cur) return
    try {
      cur.mr.onstop = null
      if (cur.mr.state !== 'inactive') cur.mr.stop()
    } catch {
      /* ignore */
    }
    cur.stream.getTracks().forEach((t) => t.stop())
    recRef.current = null
  }

  // ── 初始加载：唯一秘书会话 + 最近消息 + 待确认事项 + 待确认任务草稿 ──

  const syncLatest = useCallback(async (id: string) => {
    if (!id) return
    try {
      const r = await chatApi.messages(id, { limit: 50 })
      if (!aliveRef.current) return
      const items = r.items || []
      setMsgs((prev) => mergeMsgs(prev, items))
      const seq = items.reduce((a, x) => Math.max(a, x.seq || 0), 0)
      if (seq > readSeqRef.current) {
        readSeqRef.current = seq
        void chatApi.read(id, seq).catch(() => {})
      }
    } catch {
      /* 瞬时错误：下一次 WS/追加会补 */
    }
  }, [])

  const syncDrafts = useCallback(async (id: string) => {
    if (!id) return
    try {
      const r = await chatApi.drafts(id)
      if (aliveRef.current) setDrafts(r.items || [])
    } catch {
      /* 旧后端没有草稿接口时静默 */
    }
  }, [])

  const openCase = useCallback((c: any) => {
    const runId = Number(c?.case_run_id || c?.id || 0)
    if (!runId) return
    const sig = `${runId}:${String(c?.status || '')}:${c?.confirm && Object.keys(c.confirm).length ? 'c' : ''}`
    if (caseSigRef.current === sig) return
    caseSigRef.current = sig
    setCaseCard({ ...c })
    const st = String(c?.status || '')
    setCaseStage(st === 'await_confirm' ? 'idle' : st === 'submitted' || st === 'done' ? 'done' : 'idle')
    setCaseErr('')
    setCaseNote('')
    setDetailsOpen(false)
    setBasisOpen(false)
    const did = c?.confirm?.draft_id ?? c?.draft_id ?? c?.action_draft_id
    if (did) {
      agentHttp
        .get<any, any>(`/api/actions/drafts/${did}`)
        .then((d) => {
          if (aliveRef.current) setStateHash(String(d?.state_hash || d?.draft?.state_hash || ''))
        })
        .catch(() => {
          if (aliveRef.current) setStateHash('')
        })
    } else {
      setStateHash('')
    }
  }, [])

  const loadCases = useCallback(async () => {
    try {
      const r = await casesApi.runs({ limit: 10 })
      if (!aliveRef.current) return
      const items: any[] = r.items || []
      setRuns(items)
      const pend = items.find((x) => x?.status === 'await_confirm')
      if (pend) openCase(cardFromRun(pend))
    } catch {
      /* CASE 引擎未就绪：不影响对话 */
    }
  }, [openCase])

  const init = useCallback(async () => {
    setLoading(true)
    setLoadErr('')
    try {
      const conv = await chatApi.secretary()
      if (!aliveRef.current) return
      const id = String(conv.id)
      setConvId(id)
      const r = await chatApi.messages(id, { limit: 30 })
      if (!aliveRef.current) return
      const items = r.items || []
      setMsgs(items)
      setHasMore(!!r.has_more)
      const seq = items.reduce((a, x) => Math.max(a, x.seq || 0), 0)
      if (seq) {
        readSeqRef.current = seq
        void chatApi.read(id, seq).catch(() => {})
      }
      void syncDrafts(id)
      void loadCases()
      // 兜底：/cases/runs 不可用时，从已加载消息里的最新待确认 case 卡恢复右侧确认单
      window.setTimeout(() => {
        if (!aliveRef.current || caseSigRef.current) return
        const hit = [...items]
          .reverse()
          .find((m) => m.card_json && m.card_json.type === 'case' && m.card_json.status === 'await_confirm')
        if (hit) openCase(hit.card_json)
      }, 900)
    } catch (e: any) {
      if (aliveRef.current) setLoadErr(e?.message || '加载 AI 助手失败')
    } finally {
      if (aliveRef.current) setLoading(false)
    }
  }, [loadCases, openCase, syncDrafts])

  useEffect(() => {
    void init()
  }, [init])

  // ── SSE（turns）：run/route/tool-call/citation/case/text-delta/card/error/finish ──

  const {
    stream,
    send: sendTurns,
    stop: stopStream,
    retry: retryStream,
    dismiss: dismissStream,
  } = useSecretaryTurns({
    onSync: (cid) => {
      void syncLatest(cid)
    },
    onFinished: () => {
      // 后端在流里落库并推 WS；草稿/事项状态可能稍后才落，密一点补拉
      for (const ms of [120, 500, 1200, 2500, 4500]) {
        timersRef.current.push(
          window.setTimeout(() => {
            const cid = convIdRef.current
            if (!cid) return
            void syncLatest(cid)
            void syncDrafts(cid)
            void loadCases()
          }, ms)
        )
      }
      window.dispatchEvent(new Event('kb-unread-changed'))
    },
  })

  // case 事件 / 最终 case 卡：只有 await_confirm 才开右侧确认单
  useEffect(() => {
    const c = (stream as any)?.caseCard || (stream?.card?.type === 'case' ? stream.card : null)
    if (c && c.status === 'await_confirm') openCase(c)
  }, [stream?.caseCard, stream?.card, openCase])

  // 首页入口：?q=… / ?file_ids=…（消费后清掉地址栏参数）
  useEffect(() => {
    if (!convId || loading || qDoneRef.current) return
    if (!sp.has('q') && !sp.has('file_ids')) return
    qDoneRef.current = true
    const q = (sp.get('q') || '').trim()
    const fids = (sp.get('file_ids') || '')
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)
    const next = new URLSearchParams(sp)
    next.delete('q')
    next.delete('file_ids')
    setSp(next, { replace: true })
    if (q || fids.length) sendTurns(q, convId, fids.length ? fids : undefined)
  }, [convId, loading, sp, setSp, sendTurns])

  // WS：通知卡/事项回执/其他地方发到秘书会话的消息，到达即补拉（不依赖 onSync）
  useEffect(() => {
    if (!convId) return
    let ws: WebSocket | null = null
    let closed = false
    let retryTimer = 0
    let timer = 0
    /** 连续 4401（票据过期/无效/已用）次数；重新取票重试，连续被拒就停，避免死循环 */
    let authTries = 0
    const schedule = () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        if (closed) return
        void syncLatest(convId)
        void syncDrafts(convId)
        void loadCases()
      }, 300)
    }
    const connect = async () => {
      if (closed) return
      let url = ''
      try {
        // SEC-01：每次连接/重连都先取一张一次性票据，JWT 不进 URL
        url = await wsUrl(msgsRef.current.reduce((a, x) => Math.max(a, x.seq || 0), 0))
      } catch (e: any) {
        if (closed) return
        if (e?.status === 401) return
        retryTimer = window.setTimeout(() => void connect(), 5000)
        return
      }
      if (closed) return
      try {
        ws = new WebSocket(url)
      } catch {
        retryTimer = window.setTimeout(() => void connect(), 2500)
        return
      }
      ws.onopen = () => {
        authTries = 0
      }
      ws.onmessage = (ev) => {
        try {
          const data = JSON.parse(String(ev.data))
          if (data?.type === 'ping') {
            // 服务端 30 秒发 ping，不回 pong 会被 4408 断开
            ws?.send(JSON.stringify({ type: 'pong' }))
            return
          }
        } catch {
          /* 非 JSON 帧照旧触发补拉 */
        }
        schedule()
      }
      ws.onerror = () => {
        try {
          ws?.close()
        } catch {
          /* ignore */
        }
      }
      ws.onclose = (ev) => {
        if (closed) return
        if (ev.code === 4401) {
          authTries += 1
          if (authTries > 2) return
          retryTimer = window.setTimeout(() => void connect(), 800)
          return
        }
        retryTimer = window.setTimeout(() => void connect(), 2500)
      }
    }
    void connect()
    return () => {
      closed = true
      window.clearTimeout(timer)
      window.clearTimeout(retryTimer)
      try {
        ws?.close()
      } catch {
        /* ignore */
      }
    }
  }, [convId, syncLatest, syncDrafts, loadCases])

  // 新消息到达时滚到底（加载更早不改变最后一条 id，不跳）
  useEffect(() => {
    const last = msgs[msgs.length - 1]?.id ?? null
    if (last != null && last !== lastIdRef.current) {
      lastIdRef.current = last
      const el = scrollRef.current
      if (el) el.scrollTop = el.scrollHeight
    }
  }, [msgs])

  useEffect(() => {
    const el = taRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 132)}px`
  }, [input])

  // ── 发送 / 附件 / 语音 ──

  const canSend = !!input.trim() && !!convId
  const sendText = () => {
    const text = input.trim()
    if (!text || !convId) return
    if (stream?.status === 'streaming') {
      message.info('AI 助手还在回答，请稍等')
      return
    }
    setInput('')
    sendTurns(text, convId)
  }

  const pickFiles = async (files: FileList | null) => {
    if (!files?.length || !convId) return
    setUploading(true)
    try {
      for (const f of Array.from(files)) {
        try {
          const att = await chatApi.upload(f)
          const mime = att.mime || f.type || ''
          const kind: string =
            /^image\//i.test(mime) || /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(att.file_name || f.name) ? 'image' : 'file'
          const m = await chatApi.sendRaw(convId, kind, att)
          if (aliveRef.current) setMsgs((prev) => mergeMsgs(prev, [m]))
        } catch (e: any) {
          message.error(attachmentErrorText(e))
        }
      }
    } finally {
      if (aliveRef.current) setUploading(false)
    }
  }

  const toggleVoice = async () => {
    if (rec === 'transcribing') return
    if (rec === 'recording') {
      try {
        recRef.current?.mr.stop()
      } catch {
        /* ignore */
      }
      return
    }
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      message.warning('当前浏览器不支持录音，请使用最新版 Chrome / Edge')
      return
    }
    try {
      const streamAudio = await navigator.mediaDevices.getUserMedia({ audio: true })
      const chunks: Blob[] = []
      const opts = MediaRecorder.isTypeSupported?.('audio/webm') ? { mimeType: 'audio/webm' } : undefined
      const mr = opts ? new MediaRecorder(streamAudio, opts) : new MediaRecorder(streamAudio)
      mr.ondataavailable = (e) => {
        if (e.data && e.data.size) chunks.push(e.data)
      }
      mr.onstop = async () => {
        streamAudio.getTracks().forEach((t) => t.stop())
        recRef.current = null
        if (!aliveRef.current) return
        const blob = new Blob(chunks, { type: mr.mimeType || 'audio/webm' })
        if (!blob.size) {
          setRec('idle')
          message.warning('没有录到声音，请再试一次')
          return
        }
        setRec('transcribing')
        try {
          const res = await fetch('/api/asr', {
            method: 'POST',
            headers: { Authorization: `Bearer ${getToken() || ''}`, 'X-Filename': 'rec.webm' },
            body: blob,
          })
          const data: any = await res.json().catch(() => null)
          if (!res.ok) {
            const d = data?.detail
            const msg =
              (d && typeof d === 'object' && d.message) ||
              (typeof d === 'string' ? d : '') ||
              `语音识别失败（${res.status}）`
            throw new Error(msg)
          }
          const t = String(data?.text || '').trim()
          if (!t) throw new Error(String(data?.error || '没有识别到文字，请再说一次'))
          setInput((prev) => (prev.trim() ? `${prev.replace(/\s+$/, '')} ${t}` : t))
          message.success('已转成文字，可编辑后发送')
        } catch (e: any) {
          message.error(e?.message || '语音识别失败，请再试一次')
        } finally {
          if (aliveRef.current) setRec('idle')
        }
      }
      recRef.current = { mr, stream: streamAudio, chunks }
      mr.start()
      setRec('recording')
    } catch (e: any) {
      message.error(`无法使用麦克风：${e?.message || '权限被拒绝'}`)
      setRec('idle')
    }
  }

  const loadEarlier = async () => {
    if (!convId || earlierBusy) return
    const firstSeq = msgsRef.current.find((m) => m.seq)?.seq
    if (!firstSeq) return
    setEarlierBusy(true)
    try {
      const r = await chatApi.messages(convId, { before_seq: firstSeq, limit: 30 })
      if (!aliveRef.current) return
      setMsgs((prev) => mergeMsgs(prev, r.items || []))
      setHasMore(!!r.has_more)
    } catch (e: any) {
      message.error(e?.message || '拉更早的消息失败')
    } finally {
      if (aliveRef.current) setEarlierBusy(false)
    }
  }

  // ── 事项确认单（只走 case confirm，不绕过） ──

  const doConfirm = async () => {
    const c = caseCard
    if (!c || caseStage === 'submitting') return
    const need2 = !!c?.confirm?.need_second_confirm
    if (need2 && caseStage !== 'second') {
      setCaseStage('second')
      setCaseErr('')
      return
    }
    setCaseStage('submitting')
    setCaseErr('')
    setCaseNote('')
    try {
      const runId = Number(c.case_run_id || c.id)
      const res = await casesApi.confirm(runId, { second_ack: true, state_hash: stateHash || '' })
      const run = res?.run || null
      setCaseCard((prev: any) =>
        prev
          ? {
              ...prev,
              status: run?.status || 'submitted',
              receipt: run?.receipt || prev.receipt || {},
              steps: run?.steps || prev.steps,
            }
          : prev
      )
      setCaseStage(run?.status === 'await_confirm' ? 'idle' : 'done')
      setCaseNote(String(res?.message || ''))
      window.dispatchEvent(new Event('kb-unread-changed'))
      for (const ms of [120, 600, 1500, 3000]) {
        timersRef.current.push(
          window.setTimeout(() => {
            void syncLatest(convIdRef.current)
            void loadCases()
          }, ms)
        )
      }
      message.success(res?.message || '已提交，回执稍后回到这里')
    } catch (e: any) {
      const code = String(e?.code || '')
      if (code === 'SECOND_CONFIRM_REQUIRED') {
        setCaseStage('second')
        setCaseErr('这笔事项需要再确认一次，请核对后再次点击「确认提交」。')
      } else if (code === 'STATE_CHANGED') {
        setCaseStage('idle')
        setCaseErr('现状已变化，请重新让 AI 助手核对后再确认（本次没有提交任何改动）。')
      } else {
        setCaseStage('idle')
        setCaseErr(e?.message || '提交失败，请稍后再试')
      }
    }
  }

  const dismissCase = () => {
    setCaseCard(null)
    setCaseStage('idle')
    setCaseErr('')
    setCaseNote('')
    caseSigRef.current = ''
    message.info('已收起确认单；需要时可在对话里说「确认」继续')
  }

  const openAtt = async (url: string) => {
    if (!url) {
      message.info('这条附件没有可打开的链接')
      return
    }
    try {
      if (url.startsWith('/api/')) await officeFileApi.open(url)
      else window.open(url, '_blank', 'noopener')
    } catch (e: any) {
      message.error(e?.message || '打开附件失败')
    }
  }

  // ── 渲染：消息 / 流式临时气泡 / 右侧案头 ──

  const showStream =
    !!stream &&
    !(stream.messageId != null && msgs.some((m) => m.id === stream.messageId))

  const streamUserShown =
    !!stream &&
    !!stream.userText &&
    msgs.some(
      (m) =>
        m.sender_kind === 'human' &&
        m.sender_login === me &&
        msgText(m) === stream.userText &&
        // 只把最近一条当作本轮已落库的用户消息
        m.id >= (msgs[msgs.length - 1]?.id || 0) - 2
    )

  const renderAttachment = (m: ApiMsg) => {
    const att = attOf(m)
    if (!att || m.recalled) return null
    return (
      <button
        type="button"
        className="att-chip"
        title={att.name}
        onClick={() => void openAtt(att.url)}
      >
        <FileOutlined />
        <span>{att.name}</span>
        <span className="size">{fmtSize(att.size)}</span>
      </button>
    )
  }

  const renderMsg = (m: ApiMsg) => {
    const isSystem = m.sender_kind === 'system' || m.kind === 'system'
    const time = dayjs(m.created_at).format('HH:mm')
    if (isSystem) {
      return (
        <div className="msg-system" key={m.id} data-msg-id={m.id}>
          {m.recalled ? '消息已撤回' : msgText(m)}
        </div>
      )
    }
    const isUser = m.sender_kind === 'human' && m.sender_login === me
    const card = !m.recalled && m.card_json && typeof m.card_json === 'object' ? m.card_json : null
    const cardType = String(card?.type || '')
    let text = m.recalled ? '消息已撤回' : msgText(m)
    if (card && (cardType === 'task' || text === '[任务卡]')) text = ''
    const draft = drafts.find((d) => d.message_id === m.id && d.status === 'pending')
    const att = attOf(m)
    return (
      <div className={`msg${isUser ? ' user' : ''}`} key={m.id} data-msg-id={m.id} data-testid="secretary-msg">
        <div className={`msg-avatar${isUser ? '' : ' ai'}`}>{isUser ? initial : 'AI'}</div>
        <div className="msg-col">
          <div className="msg-meta">
            {isUser ? (
              <>
                <span className="mono">{time}</span>
                <span className="msg-name">你</span>
              </>
            ) : (
              <>
                <span className="msg-name">AI 助手</span>
                <span className="mono">{time}</span>
              </>
            )}
          </div>
          {text && !att ? isUser ? <div className="bubble">{text}</div> : <div className="msg-text">{text}</div> : null}
          {renderAttachment(m)}
          {card && (
            <SecretaryCard
              card={card}
              runId={String(card.run_id || (m.body as any)?.run_id || '') || undefined}
              messageId={String(m.id)}
              onCite={(items) => setCites(items)}
            />
          )}
          {draft && (
            <Link
              className="task-strip"
              to={`/chat?conv=${m.conversation_id}&msg=${m.id}&draft=${draft.id}`}
              data-testid="secretary-task-draft"
            >
              <span className="ts-ico">
                <FileTextOutlined />
              </span>
              <div className="ts-body">
                <div className="ts-id">任务草稿 #{draft.id} · 待你确认</div>
                <div className="ts-title">{String(draft.payload?.title || '待确认任务草稿')}</div>
              </div>
              <span className="ts-meta">查看旧确认条</span>
              <span className="tag amber">待确认</span>
              <RightOutlined className="chev" />
            </Link>
          )}
        </div>
      </div>
    )
  }

  const nodes: any[] = []
  let lastDay = ''
  for (const m of msgs) {
    const isSys = m.sender_kind === 'system' || m.kind === 'system'
    if (!isSys) {
      const day = dayjs(m.created_at).format('M月D日 dddd')
      if (day !== lastDay) {
        lastDay = day
        nodes.push(
          <div className="date-sep" key={`day-${m.id}`}>
            {day}
          </div>
        )
      }
    }
    nodes.push(renderMsg(m))
  }

  const streamCard = stream?.card || (stream as any)?.caseCard || null

  const renderStream = () => {
    if (!stream) return null
    return (
      <div className="msg-stream" data-testid="secretary-stream" data-status={stream.status}>
        {stream.userText && !streamUserShown && (
          <div className="msg user">
            <div className="msg-avatar">{initial}</div>
            <div className="msg-col">
              <div className="msg-meta">
                <span className="mono">{dayjs().format('HH:mm')}</span>
                <span className="msg-name">你</span>
              </div>
              <div className="bubble">{stream.userText}</div>
            </div>
          </div>
        )}
        <div className="msg">
          <div className="msg-avatar ai">AI</div>
          <div className="msg-col">
            <div className="msg-meta">
              <span className="msg-name">AI 助手</span>
              {stream.status === 'streaming' && <span className="typing" aria-label="正在回复"><i /><i /><i /></span>}
              <span className="mono">{dayjs().format('HH:mm')}</span>
            </div>
            {stream.text ? <div className="msg-text">{stream.text}</div> : null}
            {(stream.citations?.length || 0) > 0 &&
              !(Array.isArray(streamCard?.citations) && streamCard.citations.length > 0) && (
                <div className="sc-cites">
                  <span className="sc-cites-title">引用</span>
                  {(stream.citations || []).map((c: any, i: number) => (
                    <button
                      type="button"
                      key={`${c?.seq ?? i}-${c?.ref_id ?? i}`}
                      className="btn-link sc-cite"
                      onClick={() => setCites(stream.citations || [])}
                      title={String(c?.snippet || '')}
                    >
                      [{c?.seq ?? i + 1}] {String(c?.title || '出处')}
                    </button>
                  ))}
                </div>
              )}
            {streamCard && (
              <SecretaryCard
                card={streamCard}
                runId={stream.runId}
                messageId={stream.messageId != null ? String(stream.messageId) : undefined}
                onCite={(items) => setCites(items)}
              />
            )}
            {stream.status === 'streaming' && !stream.text && !streamCard && (
              <div className="msg-text sc-thinking">AI 助手正在核对…</div>
            )}
            {stream.notices?.length > 0 && (
              <div className="sc-notices">
                {stream.notices.map((n, i) => (
                  <div className="sc-hint" key={i}>
                    {n}
                  </div>
                ))}
              </div>
            )}
            {stream.status === 'error' && (
              <div className="callout danger" role="alert" data-testid="secretary-stream-error">
                <div style={{ flex: 1, minWidth: 0 }}>发送失败：{stream.error || 'AI 助手暂时没有响应'}</div>
                <button type="button" className="btn btn-secondary btn-sm" onClick={retryStream}>
                  <ReloadOutlined /> 重试
                </button>
                <button type="button" className="btn btn-ghost btn-sm" onClick={dismissStream}>
                  收起
                </button>
              </div>
            )}
          </div>
        </div>
      </div>
    )
  }

  // 右侧确认单
  const confirm = caseCard?.confirm && typeof caseCard.confirm === 'object' ? caseCard.confirm : {}
  const keyFields: any[] = Array.isArray(confirm.key_fields) ? confirm.key_fields : []
  const sections: any[] = Array.isArray(confirm.sections) ? confirm.sections : []
  const warnings: string[] = Array.isArray(confirm.warnings) ? confirm.warnings : []
  const diffSection = sections.find((s) =>
    (s?.items || []).some((it: any) => /改前|当前状态/.test(String(it?.label || '')))
  )
  const beforeItem = diffSection?.items?.find((it: any) => /改前|当前状态/.test(String(it?.label || '')))
  const afterItem = diffSection?.items?.find((it: any) => /改后|改为/.test(String(it?.label || '')))
  const basis = confirm.basis && typeof confirm.basis === 'object' ? confirm.basis : {}
  const basisRules: string[] = Array.isArray(basis.rules) ? basis.rules.map(String) : []
  const basisDocs: any[] = Array.isArray(basis.docs) ? basis.docs : []
  const showSuccess = !!caseCard && (caseStage === 'done' || ['submitted', 'done'].includes(String(caseCard.status || '')))
  const receipt = caseCard?.receipt && typeof caseCard.receipt === 'object' ? caseCard.receipt : {}
  // 确认令牌默认 600 秒（cases.py token_ttl_seconds）；expires_at 是草稿到期，不是确认令牌到期
  const confirmTtlSeconds = Number(confirm.token_ttl_seconds)
  const confirmTokenMinutes =
    Number.isFinite(confirmTtlSeconds) && confirmTtlSeconds > 0
      ? Math.max(1, Math.round(confirmTtlSeconds / 60))
      : null
  const otherRuns = runs
    .filter(
      (r) =>
        r?.status &&
        !['await_confirm', 'cancelled', 'failed'].includes(String(r.status)) &&
        !(caseCard && Number(r.id) === Number(caseCard.case_run_id || caseCard.id))
    )
    .slice(0, 3)

  const railPanel = (
    <>
      <div className="rail-head">
        <h3>待你确认</h3>
        <span className="rail-count">{caseCard ? 1 : 0}</span>
      </div>
      {!caseCard && (
        <div className="rail-empty" data-testid="case-rail-empty">
          现在没有需要你确认的事。AI 助手查到要你本人确认的事项，会放到这里；不会绕过你直接提交。
        </div>
      )}
      {caseCard && showSuccess && (
        <div className="confirm-card" data-testid="case-confirm-card" data-status={String(caseCard.status || 'submitted')}>
          <div className="cc-top">
            <span className="tag green">{String(caseCard.status) === 'done' ? '已完成' : '已提交'}</span>
            <span className="cc-kind">事项 · {String(caseCard.case_code || '')}</span>
          </div>
          <div className="cc-title">{String(confirm.title || caseCard.title || '办理结果')}</div>
          {caseNote && <div className="callout pine">{caseNote}</div>}
          {!caseNote && (
            <div className="callout green">
              <div>已确认提交，回执与结果会写回对话和通知。</div>
            </div>
          )}
          <dl className="kv">
            {receipt.request_id && (
              <>
                <dt>请求号</dt>
                <dd className="mono">{String(receipt.request_id)}</dd>
              </>
            )}
            {receipt.receipt_id && (
              <>
                <dt>回执号</dt>
                <dd className="mono">{String(receipt.receipt_id)}</dd>
              </>
            )}
            {receipt.action_id && (
              <>
                <dt>动作</dt>
                <dd>{String(receipt.action_id)}</dd>
              </>
            )}
            {receipt.status && (
              <>
                <dt>状态</dt>
                <dd>{String(receipt.status)}</dd>
              </>
            )}
          </dl>
          <div className="cc-foot">回执以对话里的「办理回执」卡片和通知页为准。</div>
        </div>
      )}
      {caseCard && !showSuccess && (
        <div
          className="confirm-card"
          data-testid="case-confirm-card"
          data-status={String(caseCard.status || 'await_confirm')}
        >
          <div className="cc-top">
            <span className="tag amber">待确认</span>
            <span className="cc-kind">事项 · {String(caseCard.case_code || '')}</span>
          </div>
          <div className="cc-title">{String(confirm.title || caseCard.title || '确认单')}</div>
          {keyFields.length > 0 && (
            <dl className="kv">
              {keyFields.slice(0, 8).map((f: any, i: number) => (
                <div key={f?.key || i} style={{ display: 'contents' }}>
                  <dt>{String(f?.label || f?.key || '')}</dt>
                  <dd>{f?.value === null || f?.value === undefined ? '—' : String(f.value)}</dd>
                </div>
              ))}
            </dl>
          )}
          {beforeItem && afterItem && (
            <div className="diff">
              <div className="diff-box">
                <span className="lab">{String(beforeItem.label)}</span>
                <span className="val">{String(beforeItem.value ?? beforeItem.text ?? '—')}</span>
              </div>
              <span className="diff-arrow">
                <RightOutlined />
              </span>
              <div className="diff-box to">
                <span className="lab">{String(afterItem.label)}</span>
                <span className="val">{String(afterItem.value ?? afterItem.text ?? '—')}</span>
              </div>
            </div>
          )}
          <div className="cc-src">
            {basisRules[0] || basisDocs[0]?.title
              ? `依据：${String(basisRules[0] || basisDocs[0]?.title || '')}`
              : '依据：没有查到相关规定'}
            {(basisRules.length + basisDocs.length) > 0 && (
              <button type="button" className="btn-link" onClick={() => setBasisOpen((v) => !v)}>
                查看 {basisRules.length + basisDocs.length} 条依据
              </button>
            )}
          </div>
          {basisOpen && (
            <div className="sc-basis" data-testid="case-confirm-basis">
              {basisRules.map((r, i) => (
                <div className="sc-basis-row" key={`r-${i}`}>
                  {r}
                </div>
              ))}
              {basisDocs.map((d, i) => (
                <div className="sc-basis-row" key={`d-${i}`}>
                  {d?.seq != null ? `[${d.seq}] ` : ''}
                  {String(d?.title || '出处')}
                  {d?.snippet ? `：${String(d.snippet).slice(0, 160)}` : ''}
                </div>
              ))}
            </div>
          )}
          {warnings.length > 0 && (
            <div className="warn-line">
              <span aria-hidden>!</span> {warnings.join(' ')}
            </div>
          )}
          {confirm.reversible === false && (
            <div className="warn-line">
              <span aria-hidden>!</span> 不可撤销：{String(confirm.reversible_text || '提交后业务系统没有撤回接口')}
            </div>
          )}
          {confirm.need_second_confirm && !showSuccess && (
            <div className="sc-hint">高风险操作，点击后还需再确认一次才会提交。</div>
          )}
          {sections.length > 0 && (
            <>
              <button
                type="button"
                className="cc-detail"
                onClick={() => setDetailsOpen((v) => !v)}
                aria-expanded={detailsOpen}
              >
                <span>详情、影响范围与办理说明</span>
                <RightOutlined style={{ transform: detailsOpen ? 'rotate(90deg)' : 'none' }} />
              </button>
              {detailsOpen && (
                <div className="sc-sections" data-testid="case-confirm-details">
                  {sections.map((s, i) => (
                    <div className="sc-section" key={i}>
                      <div className="sc-section-title">{String(s?.title || '')}</div>
                      {(s?.items || []).map((it: any, j: number) => (
                        <div className="sc-section-row" key={j}>
                          <span>{String(it?.label || '')}</span>
                          <span>{String(it?.value ?? it?.text ?? '')}</span>
                        </div>
                      ))}
                    </div>
                  ))}
                </div>
              )}
            </>
          )}
          {caseStage === 'second' && (
            <div className="callout amber" data-testid="case-second-confirm">
              <div>请再确认一次：提交后将执行「{String(confirm.action_id || caseCard.case_code || '该事项')}」，提交后不可撤销。</div>
            </div>
          )}
          {caseErr && (
            <div className="callout danger" role="alert" data-testid="case-confirm-error">
              <div>{caseErr}</div>
            </div>
          )}
          {confirm.confirm_hint && <div className="cc-foot sc-hint">{String(confirm.confirm_hint)}</div>}
          <div className="cc-actions">
            <button type="button" className="btn btn-secondary" onClick={dismissCase} disabled={caseStage === 'submitting'}>
              先不了
            </button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => void doConfirm()}
              disabled={caseStage === 'submitting'}
              data-testid="case-confirm-submit"
            >
              {caseStage === 'submitting' ? '正在提交…' : caseStage === 'second' ? '确认提交' : '确认提交'}
            </button>
          </div>
          <div className="cc-foot">
            仅你本人可确认
            {confirmTokenMinutes != null ? ` · 确认令牌约 ${confirmTokenMinutes} 分钟内有效` : ''}
            {confirm.expires_at ? ` · 草稿有效至 ${formatDue(confirm.expires_at)}` : ''}
            {confirmTokenMinutes == null && !confirm.expires_at ? ' · 确认令牌一次性有效' : ''}
          </div>
        </div>
      )}
      {otherRuns.length > 0 && (
        <>
          <div className="rail-sub">
            正在办 <span className="rail-count">{otherRuns.length}</span>
          </div>
          {otherRuns.map((r) => (
            <div className="mini-task" key={r.id}>
              <div className="mt-body">
                <div className="mt-id">事项 #{r.id}{r.updated_at ? ` · ${dayjs(r.updated_at).format('MM-DD HH:mm')}` : ''}</div>
                <div className="mt-title">{String(r.confirm_sheet?.title || r.case_code || '事项')}</div>
              </div>
              <span className="tag line">{RUN_STATUS[String(r.status)] || String(r.status)}</span>
            </div>
          ))}
        </>
      )}
    </>
  )

  const streaming = stream?.status === 'streaming'

  return (
    <div className="chat-body" data-testid="secretary-chat">
      <div className="chat-main">
        {caseCard && (
          <div className="chat-mobile-bar">
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => setRailOpen(true)}>
              待确认 1
            </button>
          </div>
        )}
        <div className="chat-scroll" ref={scrollRef} data-testid="secretary-chat-scroll">
          <div className="chat-col">
            {hasMore && (
              <div className="chat-archive">
                <span className="line" />
                {earlierBusy ? (
                  '正在加载更早的消息…'
                ) : (
                  <button type="button" className="btn-link" onClick={() => void loadEarlier()} data-testid="secretary-load-earlier">
                    查看更早的消息
                  </button>
                )}
                <span className="line" />
              </div>
            )}
            {loading && (
              <div style={{ textAlign: 'center', padding: '48px 0' }}>
                <Spin />
              </div>
            )}
            {!loading && loadErr && (
              <div className="callout danger" role="alert">
                <div style={{ flex: 1 }}>加载 AI 助手失败：{loadErr}</div>
                <button type="button" className="btn btn-secondary btn-sm" onClick={() => void init()}>
                  <ReloadOutlined /> 重试
                </button>
              </div>
            )}
            {!loading && !loadErr && (
              <>
                {nodes}
                {showStream && renderStream()}
                {!msgs.length && !showStream && (
                  <div className="empty" data-testid="secretary-empty">
                    <div className="empty-mark ai">AI</div>
                    <h3>今天想先办哪件？</h3>
                    <p>直接说就行。比如「查一下我的待办」「把工单状态改一下」。AI 助手会先查现状，需要你确认时把确认单放到右边。</p>
                  </div>
                )}
              </>
            )}
          </div>
        </div>

        <div className="chat-foot">
          <form
            className="composer"
            onSubmit={(e) => {
              e.preventDefault()
              sendText()
            }}
            aria-label="继续跟 AI 助手说"
          >
            <textarea
              ref={taRef}
              className="composer-input"
              value={input}
              rows={1}
              aria-label="给 AI 助手发消息"
              placeholder="继续跟 AI 助手说，或直接说“确认”…"
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key !== 'Enter' || e.shiftKey) return
                if (e.nativeEvent.isComposing) return
                e.preventDefault()
                sendText()
              }}
            />
            <div className="composer-foot">
              <input
                ref={fileRef}
                type="file"
                style={{ display: 'none' }}
                aria-label="选择附件"
                multiple
                accept=".pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.csv,.txt,.md,image/*"
                onChange={(e) => {
                  void pickFiles(e.target.files)
                  e.target.value = ''
                }}
              />
              <button
                type="button"
                className="icon-btn sm"
                aria-label="上传附件"
                title="上传附件"
                disabled={uploading || !convId || streaming}
                onClick={() => fileRef.current?.click()}
              >
                <PaperClipOutlined />
              </button>
              <button
                type="button"
                className="icon-btn sm"
                aria-label={rec === 'recording' ? '停止录音' : '语音输入'}
                title={rec === 'recording' ? '停止录音' : '语音输入'}
                disabled={rec === 'transcribing' || streaming}
                onClick={() => void toggleVoice()}
              >
                {rec === 'recording' ? <StopOutlined /> : <AudioOutlined />}
              </button>
              <span className="hint">{uploading ? '附件上传中…' : 'Enter 发送 · Shift+Enter 换行'}</span>
              {streaming ? (
                <button type="button" className="send-btn" aria-label="停止生成" data-testid="secretary-stop" onClick={() => void stopStream()}>
                  <StopOutlined />
                </button>
              ) : (
                <button type="submit" className="send-btn" aria-label="发送" data-testid="secretary-send" disabled={!canSend}>
                  <ArrowUpOutlined />
                </button>
              )}
            </div>
          </form>
        </div>
      </div>

      <aside className="rail" aria-label="待确认与正在办">
        {railPanel}
      </aside>

      <Drawer
        open={railOpen}
        onClose={() => setRailOpen(false)}
        placement="right"
        width={376}
        title="待确认与正在办"
        rootClassName="rail-drawer"
        styles={{ body: { padding: 16 } }}
      >
        {railPanel}
      </Drawer>

      <Drawer
        open={!!cites}
        onClose={() => setCites(null)}
        placement="right"
        width={480}
        title="引用"
        rootClassName="cite-drawer"
      >
        {(cites || []).map((c, i) => (
          <div className="cite-row" key={i}>
            <div className="cite-title">
              [{c?.seq ?? i + 1}] {String(c?.title || c?.doc_name || '出处')}
              {c?.version_no ? ` · v${c.version_no}` : ''}
            </div>
            {c?.snippet && <div className="cite-snippet">{String(c.snippet)}</div>}
          </div>
        ))}
      </Drawer>
    </div>
  )
}
