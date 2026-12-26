import { useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { App, Button, Input, Modal, Spin } from 'antd'
import { DeleteOutlined, FileTextOutlined, PaperClipOutlined } from '@ant-design/icons'
import {
  ME,
  MOCK_CONVS,
  MOCK_MSGS,
  MOCK_TASKS,
  NO_RECEIPT_TASK,
  findReceiptTarget,
  isReceipt,
  makeMsg,
  makeTask,
  receiptMsg,
  recognize,
  replyMsg,
  touchConv,
  type Attachment,
  type Conv,
  type Msg,
  type PanelTab,
  type Task,
  type TaskEditPatch,
  type TaskStatus,
} from '../workbench/model'
import {
  chatApi,
  employeeApi,
  priorityOf,
  toConv,
  toDraftTask,
  toMsg,
  toTask,
  wsUrl,
  type ApiDraft,
  type ApiDraftPayload,
  type ApiEmployee,
  type ApiMember,
  type ApiMsg,
  type ApiTask,
} from '../workbench/chatApi'
import { attachmentErrorText } from '../workbench/uploadError'
import { getToken } from '../api/client'
import { useAuth } from '../store/auth'
import ConversationList from '../workbench/ConversationList'
import MessageSearch from '../workbench/MessageSearch'
import MessageStream from '../workbench/MessageStream'
import TaskPanel from '../workbench/TaskPanel'
import TaskEditModal from '../workbench/TaskEditModal'
import NewGroupModal from '../workbench/NewGroupModal'
import MemberDrawer from '../workbench/MemberDrawer'
import { useSecretaryTurns } from '../workbench/useSecretaryTurns'

type Mode = 'checking' | 'live' | 'mock'
type WsState = 'idle' | 'connecting' | 'online' | 'offline' | 'auth'

export default function LegacyWorkbench({
  variant = 'legacy',
}: {
  /** collab：协作页（隐藏秘书 DM、默认选同事/群）；legacy：旧深链/旧会话（保留秘书会话） */
  variant?: 'legacy' | 'collab'
} = {}) {
  const collabVariant = variant === 'collab'
  const { user } = useAuth()
  const me = user?.username ?? ''
  const { message } = App.useApp()
  /** UI-02A：URL 深链 ?conv=<id>&msg=<id>&task=<id>&draft=<id> */
  const [sp, setSp] = useSearchParams()

  const [mode, setMode] = useState<Mode>('checking')
  const [wsState, setWsState] = useState<WsState>('idle')
  const [convs, setConvs] = useState<Conv[]>(MOCK_CONVS)
  /** 「我的秘书」会话 id：协作页据此隐藏秘书 DM；旧深链分支仍允许打开 */
  const [secretaryId, setSecretaryId] = useState('')
  const [msgsByConv, setMsgsByConv] = useState<Record<string, Msg[]>>(MOCK_MSGS)
  const [mockTasks, setMockTasks] = useState<Task[]>(MOCK_TASKS)
  const [drafts, setDrafts] = useState<ApiDraft[]>([])
  const [draftPatches, setDraftPatches] = useState<Record<number, Partial<ApiDraftPayload>>>({})
  const [mineTasks, setMineTasks] = useState<ApiTask[]>([])
  const [sentTasks, setSentTasks] = useState<ApiTask[]>([])
  const [brief, setBrief] = useState<{ today: number; overdue: number; next_due_title: string | null } | null>(null)
  const [members, setMembers] = useState<Record<string, ApiMember[]>>({})
  const [people, setPeople] = useState<ApiEmployee[]>([])
  const [peopleTotal, setPeopleTotal] = useState(0)
  const [peopleLoading, setPeopleLoading] = useState(false)
  const [hasMore, setHasMore] = useState<Record<string, boolean>>({})
  const [loadingEarlier, setLoadingEarlier] = useState(false)
  const [activeId, setActiveId] = useState(MOCK_CONVS[0].id)
  const [keyword, setKeyword] = useState('')
  /** 左侧栏切到消息搜索面板（Ctrl+K / 点「搜索消息」） */
  const [searchOpen, setSearchOpen] = useState(false)
  const [tab, setTab] = useState<PanelTab>('conv')
  const [pickedId, setPickedId] = useState('')
  const [editing, setEditing] = useState<Task | null>(null)
  const [receiptFor, setReceiptFor] = useState<Task | null>(null)
  const [busyId, setBusyId] = useState('')
  const [hit, setHit] = useState<{ id: string; n: number } | null>(null)
  const [newGroupOpen, setNewGroupOpen] = useState(false)
  const [memberOpen, setMemberOpen] = useState(false)
  const [uploading, setUploading] = useState(false)
  /** 转任务：正在转的消息 id + 要高亮的确认条任务 id */
  const [convertingId, setConvertingId] = useState('')
  const [flashTask, setFlashTask] = useState('')
  /** URL 深链要打开的任务 id / 要闪一下的动作卡 draft_id */
  const [deepTask, setDeepTask] = useState('')
  const [flashDraft, setFlashDraft] = useState('')
  /** 右栏任务面板：收起状态记在本地，刷新后保持 */
  const [sideOpen, setSideOpen] = useState(() => {
    // 协作页在窄屏默认收起任务栏（可点会话头「任务」以抽屉方式打开），避免三栏挤压溢出
    if (collabVariant && typeof window !== 'undefined' && window.innerWidth <= 1180) return false
    try {
      return localStorage.getItem('wb_side_open') !== '0'
    } catch {
      return true
    }
  })

  const wsRef = useRef<WebSocket | null>(null)
  const retryRef = useRef<number>(0)
  /** 每次连/重连的代号：弃用的连接（卸载、StrictMode 重挂、旧重试）不再重连 */
  const wsGenRef = useRef(0)
  /** 连续 4401（票据过期/无效/已用）次数：重新取票重试，连续被拒才转 auth */
  const authRetryRef = useRef(0)
  const timersRef = useRef<number[]>([])
  /** 全部同事：list 是权威数据，busy 防并发翻页 */
  const peopleRef = useRef<{ list: ApiEmployee[]; total: number; busy: boolean }>({
    list: [],
    total: 0,
    busy: false,
  })
  /** 已读游标去重：每个会话只发一次「更大的 seq」，200ms 内合并成一次请求 */
  const readSentRef = useRef<Record<string, number>>({})
  const readTimerRef = useRef<Record<string, number>>({})
  const stateRef = useRef({ convs, msgsByConv, activeId, members, mode })
  stateRef.current = { convs, msgsByConv, activeId, members, mode }

  /**
   * UI-02B / QA-FIX-04：「我的秘书」走 turns SSE，与确认子页左侧聊天共用 useSecretaryTurns。
   * 后端在流里落库并推 WS；这里只补拉（按 message_id 去重），回答先显示在临时气泡里。
   */
  const {
    stream,
    send: sendSecretary,
    stop: stopStream,
    retry: retryStream,
    dismiss: dismissStream,
  } = useSecretaryTurns({
    onSync: (convId) => syncAfter(convId),
    onFinished: (convId) => {
      // 这一轮可能生成任务草稿 / 动作草稿：和普通发送一样密一点探（后端不推新草稿）
      for (const ms of [80, 250, 550, 1000, 1800, 3000, 5000]) {
        timersRef.current.push(
          window.setTimeout(() => {
            void loadDrafts(convId)
            void loadTodos()
          }, ms)
        )
      }
    },
  })

  const isSecretaryConv = (c: Conv) => !!c.pinned || (!!secretaryId && c.id === secretaryId)
  const isSecretaryConvId = (id: string) => !!secretaryId && id === secretaryId
  const visibleConvs = useMemo(
    () => (collabVariant ? convs.filter((c) => !c.pinned && !(secretaryId && c.id === secretaryId)) : convs),
    [convs, collabVariant, secretaryId]
  )
  const active = visibleConvs.find((c) => c.id === activeId) ?? visibleConvs[0]
  const live = mode === 'live'

  // ── 后端 → 工作台视图 ──────────────────────────────────────────────

  const liveTasks = useMemo(() => {
    const out: Task[] = []
    const seen = new Set<string>()
    for (const d of drafts) {
      const t = toDraftTask(d, me, draftPatches[d.id])
      out.push(t)
      seen.add(t.id)
    }
    for (const t of mineTasks) {
      const v = toTask(t, me)
      if (!seen.has(v.id)) {
        out.push(v)
        seen.add(v.id)
      }
    }
    for (const t of sentTasks) {
      const v = toTask(t, me)
      if (!seen.has(v.id)) {
        out.push({ ...v, readonly: true })
        seen.add(v.id)
      }
    }
    return out
  }, [drafts, draftPatches, mineTasks, sentTasks, me])

  const tasks = live ? liveTasks : mockTasks

  /** 后端不回原话（Task.source），用 source_message_id 在已加载消息里回查 */
  const withSource = (t: Task): Task => {
    if (t.source || !t.msgId) return t
    const m = (msgsByConv[t.convId] ?? []).find((x) => x.id === t.msgId)
    return m ? { ...t, source: m.text } : t
  }

  const convTasks = useMemo(
    () => tasks.filter((t) => t.convId === active?.id),
    [tasks, active?.id]
  )

  const lists = useMemo((): Record<PanelTab, Task[]> => {
    const open = (t: Task) => t.status === 'confirmed' || t.status === 'doing' || t.status === 'waiting'
    return {
      conv: convTasks.map(withSource),
      mine: tasks.filter((t) => t.ownerMe && (live ? open(t) : open(t) || t.status === 'done')),
      sent: tasks.filter((t) => (live ? t.readonly : t.creatorMe)),
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tasks, convTasks, live, msgsByConv])

  const msgs = msgsByConv[active?.id ?? ''] ?? []
  const picked = tasks.find((t) => t.id === pickedId) ?? null
  const convName = (id: string) => convs.find((c) => c.id === id)?.name ?? id

  const namesFor = (convId: string) => {
    const map: Record<string, string> = {}
    for (const m of stateRef.current.members[convId] ?? []) map[m.login] = m.name
    return map
  }

  // ── 消息合并 ─────────────────────────────────────────────────────

  /**
   * 已读游标：同一个 seq 只发一次。
   * 之前每条 WS 回放/补拉都各发一次 read，同一条消息能连发 7 次（api.log 实测）。
   */
  const markRead = (convId: string, seq: number) => {
    if (!convId || !seq) return
    if (seq <= (readSentRef.current[convId] ?? 0)) return
    readSentRef.current[convId] = seq
    window.clearTimeout(readTimerRef.current[convId])
    readTimerRef.current[convId] = window.setTimeout(() => {
      void chatApi.read(convId, seq).catch(() => {})
    }, 200)
  }

  const mergeMsgs = (convId: string, incoming: Msg[]) => {
    if (!incoming.length) return
    const known = new Set((stateRef.current.msgsByConv[convId] ?? []).map((m) => m.id))
    const fresh = incoming.filter((m) => !known.has(m.id))
    if (!fresh.length) return

    setMsgsByConv((prev) => {
      const list = prev[convId] ?? []
      const seen = new Set(list.map((m) => m.id))
      const add = fresh.filter((m) => !seen.has(m.id))
      if (!add.length) return prev
      return { ...prev, [convId]: [...list, ...add].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0)) }
    })

    const last = [...fresh].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0))[fresh.length - 1]
    const mine = !!me && last.who.id === me
    const brief = last.text.length > 24 ? `${last.text.slice(0, 24)}…` : last.text
    setConvs((prev) =>
      prev.map((c) =>
        c.id === convId
          ? {
              ...c,
              last: last.system ? brief : `${mine ? '我' : last.who.name}：${brief}`,
              time: last.time,
              unread: mine || convId === stateRef.current.activeId ? 0 : c.unread + 1,
            }
          : c
      )
    )

    if (convId === stateRef.current.activeId) {
      markRead(convId, Math.max(...fresh.map((m) => m.seq ?? 0)))
    }
  }

  // ── 加载 ─────────────────────────────────────────────────────────

  /** 「我的秘书」摘要；拿不到就让列表退回最后一条消息 */
  const loadBrief = async () => {
    try {
      setBrief(await chatApi.secretaryBrief())
    } catch {
      /* 摘要只是锦上添花 */
    }
  }

  const loadTodos = async () => {
    if (stateRef.current.mode !== 'live') return
    try {
      const [m, s] = await Promise.all([chatApi.myTodo(), chatApi.sentTodo()])
      setMineTasks(m.items ?? [])
      setSentTasks(s.items ?? [])
    } catch {
      /* 待办拉不到不影响聊天 */
    }
    void loadBrief()
  }

  const loadDrafts = async (convId: string) => {
    try {
      const r = await chatApi.drafts(convId)
      setDrafts((prev) => {
        // WS 刚回填的 advice 可能比这次轮询返回的新，别让旧响应把它覆盖掉
        const old = new Map(
          prev.filter((d) => String(d.conversation_id) === convId).map((d) => [d.id, d])
        )
        const incoming = (r.items ?? []).map((d) => {
          const adv = old.get(d.id)?.payload?.advice
          if (adv && !d.payload?.advice) return { ...d, payload: { ...d.payload, advice: adv } }
          return d
        })
        return [...prev.filter((d) => String(d.conversation_id) !== convId), ...incoming]
      })
    } catch {
      /* 同上 */
    }
  }

  /** 全部同事：按 offset 取一页（50 人），返回本页新增条数 */
  const loadPeopleAt = async (offset: number) => {
    const ref = peopleRef.current
    if (ref.busy) return 0
    ref.busy = true
    setPeopleLoading(true)
    try {
      const r = await employeeApi.list(50, offset)
      const items = r.items ?? []
      const seen = new Set(ref.list.map((p) => p.login))
      ref.list = [...ref.list, ...items.filter((p) => !seen.has(p.login))]
      ref.total = r.total ?? ref.total
      setPeople(ref.list)
      setPeopleTotal(ref.total)
      return items.length
    } catch {
      return 0
    } finally {
      ref.busy = false
      setPeopleLoading(false)
    }
  }

  /** 滚到底加载下一页 */
  const loadMorePeople = () => {
    const { list, total } = peopleRef.current
    if (total && list.length >= total) return
    void loadPeopleAt(list.length)
  }

  /** 搜索时一次把剩下的人拉完，本地过滤才能覆盖全量 128 人 */
  const ensureAllPeople = async () => {
    for (let i = 0; i < 10; i += 1) {
      const { list, total } = peopleRef.current
      if (total && list.length >= total) return
      const n = await loadPeopleAt(list.length)
      if (!n) return
    }
  }

  /** 点同事 → 开私聊（幂等：同一个人永远同一个会话） */
  const openDirect = async (login: string) => {
    const who = login.trim()
    if (!who) return
    if (me && who === me) {
      message.info('这是你自己，不用开私聊')
      return
    }
    try {
      const c = await chatApi.direct(who)
      const conv = toConv(c)
      setConvs((prev) => {
        const old = prev.find((x) => x.id === conv.id)
        const merged = { ...conv, last: old?.last ?? '', time: old?.time ?? '', unread: 0 }
        return [merged, ...prev.filter((x) => x.id !== conv.id)]
      })
      setKeyword('')
      setPickedId('')
      setMembers((prev) => ({ ...prev, [conv.id]: prev[conv.id] ?? [] }))
      void openLive(conv.id)
    } catch (e: any) {
      if (e?.code === 'BAD_TARGET') message.info('不能和自己开私聊')
      else message.error(e?.message || '打开会话失败')
    }
  }

  const syncAfter = async (convId: string) => {
    const known = (stateRef.current.msgsByConv[convId] ?? []).reduce(
      (n, m) => Math.max(n, m.seq ?? 0),
      0
    )
    try {
      const r = await chatApi.messages(convId, known ? { after_seq: known } : { limit: 30 })
      const add = (r.items ?? []).map((m) => toMsg(m, me, namesFor(convId)))
      if (add.length) mergeMsgs(convId, add)
    } catch {
      /* 下次再补 */
    }
  }

  const openLive = async (id: string) => {
    if (collabVariant && isSecretaryConvId(id)) {
      message.info('和秘书的对话在「对话」页；协作只显示同事和群聊')
      return
    }
    setActiveId(id)
    setPickedId('')
    setTab('conv')
    setHit(null)
    setConvs((prev) => prev.map((c) => (c.id === id ? { ...c, unread: 0 } : c)))
    try {
      const [r, mem, dr] = await Promise.all([
        chatApi.messages(id, { limit: 30 }),
        chatApi.members(id),
        chatApi.drafts(id),
      ])
      const names = Object.fromEntries(mem.items.map((m) => [m.login, m.name]))
      const list = (r.items ?? [])
        .map((m) => toMsg(m, me, names))
        .sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0))
      setMsgsByConv((prev) => {
        const cur = prev[id] ?? []
        // 换会话时以服务端为准；同一会话重开时保留已加载的更早消息
        const keep = cur.length ? [...cur] : []
        const seen = new Set(keep.map((m) => m.id))
        const add = list.filter((m) => !seen.has(m.id))
        return { ...prev, [id]: [...keep, ...add].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0)) }
      })
      setMembers((prev) => ({ ...prev, [id]: mem.items }))
      setHasMore((prev) => ({ ...prev, [id]: !!r.has_more }))
      setDrafts((prev) => [
        ...prev.filter((d) => String(d.conversation_id) !== id),
        ...(dr.items ?? []),
      ])
      if (list.length) {
        const last = list[list.length - 1]
        const brief = last.text.length > 24 ? `${last.text.slice(0, 24)}…` : last.text
        setConvs((prev) =>
          prev.map((c) =>
            c.id === id
              ? {
                  ...c,
                  last: last.system ? brief : `${last.who.me ? '我' : last.who.name}：${brief}`,
                  time: last.time,
                  unread: 0,
                }
              : c
          )
        )
        const seq = last.seq ?? 0
        // 已经读到的位置就不再发 /read：换号重登后同一条会话不会重复打游标
        const mine = mem.items.find((m) => m.login === me)
        if (seq > (mine?.last_read_seq ?? 0)) markRead(id, seq)
      }
    } catch {
      /* 打开失败时保留列表，下次再试 */
    }
  }

  /** 会话列表只回 unread/last_seq，最后一条要自己捞（limit=1） */
  const loadPreviews = async (list: Conv[]) => {
    for (const c of list) {
      try {
        const r = await chatApi.messages(c.id, { limit: 1 })
        const last = (r.items ?? [])[0]
        if (!last) continue
        const m = toMsg(last, me, {})
        const brief = m.text.length > 24 ? `${m.text.slice(0, 24)}…` : m.text
        const line = m.system ? brief : `${m.who.me ? '我' : m.who.name}：${brief}`
        setConvs((prev) =>
          prev.map((x) => (x.id === c.id && !x.last ? { ...x, last: line, time: m.time } : x))
        )
      } catch {
        /* 单条拉不到就算了 */
      }
    }
  }

  const catchUp = async () => {
    for (const c of stateRef.current.convs) {
      const known = (stateRef.current.msgsByConv[c.id] ?? []).reduce(
        (n, m) => Math.max(n, m.seq ?? 0),
        0
      )
      if (!known) continue
      await syncAfter(c.id)
    }
    await loadTodos()
  }

  // ── WebSocket ────────────────────────────────────────────────────

  const connectWs = async () => {
    if (!getToken()) return
    const gen = ++wsGenRef.current
    setWsState('connecting')
    let url = ''
    try {
      // SEC-01：每次连接/重连都先取一张一次性票据，JWT 不进 URL
      url = await wsUrl(0)
    } catch (e: any) {
      if (wsGenRef.current !== gen) return
      if (e?.status === 401) {
        setWsState('auth')
        return
      }
      setWsState('offline')
      retryRef.current = window.setTimeout(() => void connectWs(), 5000)
      return
    }
    if (wsGenRef.current !== gen) return
    const ws = new WebSocket(url)
    wsRef.current = ws
    ws.onopen = () => {
      if (wsGenRef.current !== gen) return
      authRetryRef.current = 0
      setWsState('online')
      void catchUp()
    }
    ws.onmessage = (ev) => {
      let data: any
      try {
        data = JSON.parse(String(ev.data))
      } catch {
        return
      }
      const type = data?.type
      if (type === 'ping') {
        ws.send(JSON.stringify({ type: 'pong' }))
        return
      }
      const convId = data?.conversation_id != null ? String(data.conversation_id) : ''
      if (type === 'message' && data.message) {
        mergeMsgs(convId, [toMsg(data.message as ApiMsg, me, namesFor(convId))])
        return
      }
      if (type === 'read') {
        const login = String(data.login ?? '')
        const seq = Number(data.seq ?? 0)
        if (convId && login) {
          setMembers((prev) => ({
            ...prev,
            [convId]: (prev[convId] ?? []).map((m) =>
              m.login === login ? { ...m, last_read_seq: Math.max(m.last_read_seq, seq) } : m
            ),
          }))
        }
        return
      }
      if (type === 'task_card') {
        // 草稿确认 / 新草稿：刷新草稿与待办
        if (convId) void loadDrafts(convId)
        void loadTodos()
        return
      }
      if (type === 'draft_update' && data.draft) {
        // 建议异步回填：按 draft_id 原地替换，确认条从占位变四段，不刷新页面
        const d = data.draft as ApiDraft
        setDrafts((prev) => {
          const rest = prev.filter((x) => x.id !== d.id)
          if (d.status !== 'pending') return rest
          return [...rest, d]
        })
        return
      }
      if (type === 'message_recall' && data.message_id) {
        // 别人撤回消息：实时把这条变灰，不用刷新
        const mid = String(data.message_id)
        setMsgsByConv((prev) => {
          const list = prev[convId]
          if (!list) return prev
          return {
            ...prev,
            [convId]: list.map((m) =>
              m.id === mid ? { ...m, recalled: true, text: '', attachment: undefined } : m
            ),
          }
        })
        return
      }
      if (type === 'task_update' || type === 'receipt') {
        void loadTodos()
        if (convId) void syncAfter(convId)
        return
      }
    }
    ws.onclose = (ev) => {
      if (wsGenRef.current !== gen) return
      if (ev.code === 4401) {
        // 票据过期/无效/已用：重新取一张票再连；连续被拒才认为登录态有问题
        authRetryRef.current += 1
        if (authRetryRef.current <= 2) {
          setWsState('connecting')
          retryRef.current = window.setTimeout(() => void connectWs(), 800)
          return
        }
        setWsState('auth')
        return
      }
      setWsState('offline')
      // JWT 过期时取票接口会回 401（统一 401 处理会清 token 并回登录页）；这里再做一次探活兜底。
      void chatApi
        .myTodo()
        .then(() => {
          if (wsGenRef.current !== gen) return
          retryRef.current = window.setTimeout(() => void connectWs(), 3000)
        })
        .catch((e: any) => {
          if (wsGenRef.current !== gen) return
          if (e?.status === 401) setWsState('auth')
          else retryRef.current = window.setTimeout(() => void connectWs(), 5000)
        })
    }
  }

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        // 先幂等拿到本人那条「我的秘书」，新账号第一次进来也能出现在列表里
        const sec = await chatApi.secretary().catch(() => null)
        const secId = sec?.id != null ? String(sec.id) : ''
        if (!cancelled && secId) setSecretaryId(secId)
        const r = await chatApi.list()
        if (cancelled) return
        const allList = (r.items ?? [])
          .map(toConv)
          .map((c) => (secId && c.id === secId ? { ...c, pinned: true, name: '我的秘书', short: '秘' } : c))
        // 协作页：不显示「我的秘书」，默认选第一个同事/群；旧深链分支（variant=legacy）仍保留秘书会话
        const list = collabVariant ? allList.filter((c) => !c.pinned && c.id !== secId) : allList
        setMode('live')
        setConvs(allList)
        // 用 unread 反推已读位置：重新登录后同一条消息不再重复打 /read
        for (const it of r.items ?? []) {
          readSentRef.current[String(it.id)] = Math.max(
            readSentRef.current[String(it.id)] ?? 0,
            Number(it.last_seq ?? 0) - Number(it.unread ?? 0)
          )
        }
        // 全部同事不依赖有没有会话：一进首页就拉第一页
        void loadPeopleAt(0)
        if (list.length) {
          // UI-02A：带 ?conv=<id> 进入时打开指定会话；没带或不在列表里才退回第一条
          const qConv = new URLSearchParams(window.location.search).get('conv') || ''
          const startId = qConv && list.some((c) => c.id === qConv) ? qConv : list[0].id
          setActiveId(startId)
          void openLive(startId)
          void loadPreviews(list.filter((c) => c.id !== startId))
        } else {
          setActiveId('')
        }
        void loadTodos()
        void connectWs()
      } catch {
        if (!cancelled) setMode('mock')
      }
    })()
    const timers = timersRef.current
    return () => {
      cancelled = true
      wsGenRef.current += 1
      window.clearTimeout(retryRef.current)
      for (const t of timers) window.clearTimeout(t)
      for (const t of Object.values(readTimerRef.current)) window.clearTimeout(t)
      wsRef.current?.close()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (!hit) return
    const timer = window.setTimeout(() => setHit(null), 2200)
    return () => window.clearTimeout(timer)
  }, [hit])

  // 转任务后确认条高亮 2.4 秒，跟「回到原消息」的提示时长一致
  useEffect(() => {
    if (!flashTask) return
    const timer = window.setTimeout(() => setFlashTask(''), 2400)
    return () => window.clearTimeout(timer)
  }, [flashTask])

  // 深链 ?draft=<id>：动作卡高亮 2.4 秒（定位由 ActionCards 在拿到草稿后自己做）
  useEffect(() => {
    if (!flashDraft) return
    const timer = window.setTimeout(() => setFlashDraft(''), 2400)
    return () => window.clearTimeout(timer)
  }, [flashDraft])

  // UI-02B：落库的助手消息到了就清掉临时气泡（避免重复气泡）
  useEffect(() => {
    if (!stream || stream.status === 'streaming' || stream.messageId == null) return
    const list = msgsByConv[stream.convId] ?? []
    if (list.some((m) => m.id === String(stream.messageId))) dismissStream()
  }, [stream, msgsByConv, dismissStream])

  // Ctrl+K / ⌘K 打开消息搜索（W137）
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setSearchOpen(true)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const shownConvs = useMemo(() => {
    const k = keyword.trim().toLowerCase()
    // 置顶（我的秘书）恒排第一：新建会话 prepend、换号刷新都不影响；协作页的 visibleConvs 已剔除秘书
    const sorted = [...visibleConvs].sort((a, b) => Number(!!b.pinned) - Number(!!a.pinned))
    return k ? sorted.filter((c) => c.name.toLowerCase().includes(k)) : sorted
  }, [visibleConvs, keyword])

  const shownPeople = useMemo(() => {
    const k = keyword.trim().toLowerCase()
    if (!k) return people
    return people.filter(
      (p) => (p.name || '').toLowerCase().includes(k) || p.login.toLowerCase().includes(k)
    )
  }, [people, keyword])

  // 本地过滤要覆盖全量：一搜索就把剩下的人拉完
  useEffect(() => {
    if (!keyword.trim()) return
    void ensureAllPeople()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [keyword])

  const clearUnread = (id: string) =>
    setConvs((prev) => prev.map((c) => (c.id === id ? { ...c, unread: 0 } : c)))

  const pick = (id: string) => {
    if (live) {
      void openLive(id)
      return
    }
    setActiveId(id)
    setPickedId('')
    setTab('conv')
    setHit(null)
    clearUnread(id)
  }

  // ── 任务动作（第二段） ────────────────────────────────────────────

  const setMockStatus = (id: string, status: TaskStatus) =>
    setMockTasks((prev) => prev.map((t) => (t.id === id ? { ...t, status } : t)))

  const confirmTask = async (t: Task) => {
    if (!live) {
      setMockStatus(t.id, 'confirmed')
      return
    }
    if (!t.draftId) {
      message.info('这条已经确认过了')
      return
    }
    setBusyId(t.id)
    try {
      const r = await chatApi.confirm(t.draftId, draftPatches[t.draftId] ?? {})
      setDrafts((prev) => prev.filter((d) => d.id !== t.draftId))
      setDraftPatches((prev) => {
        const next = { ...prev }
        delete next[t.draftId as number]
        return next
      })
      await loadTodos()
      message.success(`已确认：${r.task?.title ?? t.title}`)
    } catch (e: any) {
      if (e?.code === 'DRAFT_CLOSED') message.warning('这条草稿已经忽略，不能再确认')
      else if (e?.code === 'DRAFT_NOT_FOUND') message.error('草稿不存在了，刷新一下')
      else if (e?.code === 'TODO_CHAIN') message.error('派单层级不合法：后端拒绝了这条任务')
      else message.error(e?.message || '确认失败')
    } finally {
      setBusyId('')
    }
  }

  const dismissTask = async (t: Task) => {
    if (!live) {
      setMockStatus(t.id, 'ignored')
      return
    }
    if (!t.draftId) return
    setBusyId(t.id)
    try {
      await chatApi.dismiss(t.draftId)
      setDrafts((prev) => prev.filter((d) => d.id !== t.draftId))
      message.success('已忽略这条草稿')
    } catch (e: any) {
      if (e?.code === 'DRAFT_CLOSED') message.warning('已确认的草稿不能忽略')
      else message.error(e?.message || '忽略失败')
    } finally {
      setBusyId('')
    }
  }

  const submitReceipt = async (t: Task, text: string, files: Attachment[] = []) => {
    if (!live) {
      setMockStatus(t.id, 'done')
      setReceiptFor(null)
      return
    }
    if (!t.taskId) return
    setBusyId(t.id)
    try {
      const r = await chatApi.receipt(t.taskId, text, files)
      setReceiptFor(null)
      await loadTodos()
      if (r.message) void syncAfter(t.convId)
      message.success('回执已提交，任务关闭')
    } catch (e: any) {
      if (e?.code === 'TODO_FORBIDDEN') message.error('只有主责能交回执')
      else message.error(e?.message || '回执失败')
    } finally {
      setBusyId('')
    }
  }

  const urgeTask = async (t: Task) => {
    if (!live || !t.taskId) return
    setBusyId(t.id)
    try {
      const r = await chatApi.urge(t.taskId, '')
      await loadTodos()
      if (r.message) void syncAfter(t.convId)
      message.success('已催办')
    } catch (e: any) {
      if (e?.code === 'URGE_TOO_SOON') message.warning('同一个任务 24 小时内只能催一次')
      else message.error(e?.message || '催办失败')
    } finally {
      setBusyId('')
    }
  }

  const saveEdit = (wire: TaskEditPatch, dueText: string) => {
    const cur = editing
    setEditing(null)
    if (!cur) return
    if (live && cur.draftId) {
      setDraftPatches((prev) => ({
        ...prev,
        [cur.draftId as number]: { ...prev[cur.draftId as number], ...wire },
      }))
      return
    }
    setMockTasks((prev) =>
      prev.map((t) =>
        t.id === cur.id
          ? {
              ...t,
              title: wire.title?.trim() || t.title,
              priority: priorityOf(wire.priority),
              due: dueText.trim() || t.due,
              standard: wire.standard?.trim() || t.standard,
              method: wire.done_way?.trim() || t.method,
            }
          : t
      )
    )
  }

  /**
   * 跳到某条消息：切会话（跨会话也可）→ 拉 around_message_id 上下文窗口 → 高亮命中那条。
   * 任务溯源与搜索结果共用；跨会话时先把那边的成员名拉下来，气泡上才显示真名。
   */
  const jumpToMessage = async (convId: string, msgId: string) => {
    if (!convId || !msgId) return
    if (collabVariant && isSecretaryConvId(convId)) {
      // 协作页的任务溯源落到秘书会话时，走旧深链分支保留秘书历史/草稿能力，不把秘书塞进协作三栏
      window.location.assign(`/chat?conv=${encodeURIComponent(convId)}&msg=${encodeURIComponent(msgId)}`)
      return
    }
    setActiveId(convId)
    clearUnread(convId)
    setTab('conv')
    setPickedId('')
    if (!live) {
      setHit((prev) => ({ id: msgId, n: (prev?.n ?? 0) + 1 }))
      return
    }
    try {
      let names = namesFor(convId)
      if (!Object.keys(names).length) {
        const mem = await chatApi.members(convId).catch(() => null)
        if (mem?.items?.length) {
          setMembers((prev) => ({ ...prev, [convId]: mem.items }))
          names = Object.fromEntries(mem.items.map((x) => [x.login, x.name]))
        }
      }
      const r = await chatApi.messages(convId, { around_message_id: Number(msgId), limit: 20 })
      const list = (r.items ?? [])
        .map((m) => toMsg(m, me, names))
        .sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0))
      setMsgsByConv((prev) => ({ ...prev, [convId]: list }))
      setHasMore((prev) => ({ ...prev, [convId]: true }))
      const hitId = String(r.hit_message_id ?? msgId)
      setHit((prev) => ({ id: hitId, n: (prev?.n ?? 0) + 1 }))
    } catch (e: any) {
      if (e?.code === 'MSG_NOT_FOUND') {
        message.warning('原消息已删除，回不去了')
        return
      }
      message.error(e?.message || '回不到原消息')
    }
  }

  /** 溯源（T8）：按 source_message_id 拉上下文窗口，并高亮命中的那条 */
  const jump = async (t: Task) => {
    if (!t.convId) return
    if (collabVariant && isSecretaryConvId(t.convId)) {
      window.location.assign(
        `/chat?conv=${encodeURIComponent(t.convId)}${t.msgId ? `&msg=${encodeURIComponent(t.msgId)}` : ''}`
      )
      return
    }
    if (!t.msgId) {
      setActiveId(t.convId)
      clearUnread(t.convId)
      setTab('conv')
      return
    }
    await jumpToMessage(t.convId, t.msgId)
  }

  const openTask = (t: Task) => {
    setPickedId(t.id)
    setTab('conv')
    setHit(null)
  }

  /** 右栏列表点开任务：保持当前 tab（「我发出的」只读视图不能被打回本会话） */
  const openTaskFromPanel = (t: Task) => {
    setPickedId(t.id)
    setHit(null)
  }

  const openTasks = () => {
    setPickedId('')
    setTab('conv')
  }

  // ── 发消息 ───────────────────────────────────────────────────────

  const appendMsg = (convId: string, msg: Msg) => {
    setMsgsByConv((prev) => ({ ...prev, [convId]: [...(prev[convId] ?? []), msg] }))
  }

  const replyLater = (convId: string, text: string) => {
    window.setTimeout(() => appendMsg(convId, replyMsg(convId, text)), 700)
  }

  const sendMock = (raw: string) => {
    if (!active) return
    const convId = active.id
    const mine = makeMsg(convId, ME, raw)
    appendMsg(convId, mine)
    setConvs((prev) => prev.map((c) => (c.id === convId ? touchConv(c, ME, raw) : c)))
    setTab('conv')
    setPickedId('')
    setHit(null)

    if (isReceipt(raw)) {
      const target = findReceiptTarget(mockTasks, convId)
      if (!target) {
        replyLater(convId, NO_RECEIPT_TASK)
        return
      }
      setMockStatus(target.id, 'done')
      window.setTimeout(() => appendMsg(convId, receiptMsg(convId, target)), 700)
      return
    }

    const rec = recognize(raw)
    if (rec.task) {
      const task = makeTask({ convId, msgId: mine.id, text: raw, draft: rec.task })
      setMockTasks((prev) => [...prev, task])
    } else if (rec.reply) {
      replyLater(convId, rec.reply)
    }
  }

  const send = async (text: string, replyToId?: string) => {
    const raw = text.trim()
    if (!raw) return
    if (!live || !active) {
      sendMock(raw)
      return
    }
    if (active.pinned) {
      if (stream && stream.status === 'streaming' && stream.convId === active.id) {
        message.info('秘书还在回答，请稍等')
        return
      }
      setTab('conv')
      setPickedId('')
      setHit(null)
      void sendSecretary(raw, active.id)
      return
    }
    const convId = active.id
    try {
      const m = await chatApi.send(convId, raw, replyToId)
      mergeMsgs(convId, [toMsg(m, me, namesFor(convId))])
      // 草稿识别是发送后异步跑的，且后端不为新草稿推 WS：密一点探，保证 2 秒内能弹确认条
      for (const ms of [80, 250, 550, 1000, 1800, 3000, 5000]) {
        timersRef.current.push(
          window.setTimeout(() => {
            void loadDrafts(convId)
            void loadTodos()
          }, ms)
        )
      }
    } catch (e: any) {
      message.error(e?.message || '发送失败')
    }
  }

  /** 上传附件 → 按 mime 发 file/image 消息；503/504 等给人话提示，不白屏 */
  const uploadFile = async (file: File, replyToId?: string) => {
    if (!live || !active) {
      message.info('演示数据模式不能上传附件')
      return
    }
    const convId = active.id
    setUploading(true)
    try {
      const att = await chatApi.upload(file)
      // 随州回的是 "png"/"csv" 这种简写，按 mime 前缀或扩展名判断图片
      const mime = att.mime || file.type || ''
      const kind = /^image\//i.test(mime) || /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(att.file_name || file.name)
        ? 'image'
        : 'file'
      const m = await chatApi.sendRaw(convId, kind, att, replyToId)
      mergeMsgs(convId, [toMsg(m, me, namesFor(convId))])
    } catch (e: any) {
      message.error(attachmentErrorText(e))
    } finally {
      setUploading(false)
    }
  }

  /** 人工「转任务」：后端按这条消息生成草稿，确认条插在消息下方；重复点会高亮已有那条 */
  const convertToTask = async (m: Msg) => {
    if (!live) {
      message.info('演示数据模式不能转任务')
      return
    }
    if (convertingId) return
    setConvertingId(m.id)
    try {
      const r = await chatApi.messageToTask(m.id)
      const d = r.draft
      setDrafts((prev) => [...prev.filter((x) => x.id !== d.id), d])
      setFlashTask(`d${d.id}`)
      if (r.created) {
        message.success('已生成任务草稿，确认条在这条消息下方')
        for (const ms of [400, 1500, 4000]) {
          timersRef.current.push(
            window.setTimeout(() => {
              void loadDrafts(String(d.conversation_id))
            }, ms)
          )
        }
      } else {
        message.info('这条已经转过任务了，已高亮那条确认条')
      }
    } catch (e: any) {
      if (e?.code === 'NOT_A_TASK') message.warning('这条消息看起来不像任务')
      else if (e?.code === 'MSG_RECALLED') message.warning('这条消息已撤回，不能转任务')
      else if (e?.code === 'MSG_NOT_FOUND') message.warning('原消息已删除，转不了任务')
      else message.error(e?.message || '转任务失败')
    } finally {
      setConvertingId('')
    }
  }

  /** 撤回自己 2 分钟内的消息：失败按后端文案提示 */
  const recallMsg = async (m: Msg) => {
    if (!live) return
    try {
      await chatApi.recallMessage(m.id)
      setMsgsByConv((prev) => {
        const list = prev[m.convId]
        if (!list) return prev
        return {
          ...prev,
          [m.convId]: list.map((x) =>
            x.id === m.id ? { ...x, recalled: true, text: '', attachment: undefined } : x
          ),
        }
      })
      message.success('已撤回')
    } catch (e: any) {
      message.error(e?.message || '撤回失败')
    }
  }

  /** 撤回我发出的未关闭任务；原群会收到「任务已撤回」 */
  const cancelSentTask = async (t: Task) => {
    if (!live || !t.taskId) return
    setBusyId(t.id)
    try {
      await chatApi.cancelTask(t.taskId)
      await loadTodos()
      if (t.convId) void syncAfter(t.convId)
      message.success('任务已撤回，原群已收到提示')
    } catch (e: any) {
      message.error(e?.message || '任务撤回失败')
    } finally {
      setBusyId('')
    }
  }

  const loadEarlier = async () => {
    if (!live || !active) return
    const list = msgsByConv[active.id] ?? []
    const firstSeq = list.find((m) => m.seq)?.seq
    if (!firstSeq) return
    setLoadingEarlier(true)
    try {
      const r = await chatApi.messages(active.id, { before_seq: firstSeq, limit: 30 })
      const add = (r.items ?? []).map((m) => toMsg(m, me, namesFor(active.id)))
      setMsgsByConv((prev) => {
        const cur = prev[active.id] ?? []
        const seen = new Set(cur.map((m) => m.id))
        return { ...prev, [active.id]: [...add.filter((m) => !seen.has(m.id)), ...cur] }
      })
      setHasMore((prev) => ({ ...prev, [active.id]: !!r.has_more }))
    } catch {
      message.error('拉更早的消息失败')
    } finally {
      setLoadingEarlier(false)
    }
  }

  const createGroup = async (name: string, logins: string[]) => {
    const c = await chatApi.create(name, logins)
    const conv = toConv(c)
    setConvs((prev) => [conv, ...prev])
    setNewGroupOpen(false)
    void openLive(conv.id)
  }

  const addMembers = async (logins: string[]) => {
    if (!active) return
    const r = await chatApi.addMembers(active.id, logins)
    setMembers((prev) => ({ ...prev, [active.id]: r.items }))
    setConvs((prev) => prev.map((c) => (c.id === active.id ? { ...c, members: r.items.length } : c)))
  }

  const removeMember = async (login: string) => {
    if (!active) return
    await chatApi.removeMember(active.id, login)
    const r = await chatApi.members(active.id)
    setMembers((prev) => ({ ...prev, [active.id]: r.items }))
    setConvs((prev) => prev.map((c) => (c.id === active.id ? { ...c, members: r.items.length } : c)))
  }

  const statusText = live
    ? wsState === 'online'
      ? '已连接'
      : wsState === 'offline'
        ? '重连中'
        : wsState === 'auth'
          ? '登录失效'
          : '连接中'
    : mode === 'mock'
      ? '演示数据'
      : '连接中'

  const statusTone: 'ok' | 'warn' | 'bad' =
    live && wsState === 'online' ? 'ok' : wsState === 'auth' ? 'bad' : 'warn'

  const myRole = active ? (members[active.id] ?? []).find((m) => m.login === me)?.role : undefined
  const memberList = active ? (members[active.id] ?? []) : []

  const toggleSide = (open: boolean) => {
    setSideOpen(open)
    try {
      localStorage.setItem('wb_side_open', open ? '1' : '0')
    } catch {
      /* 本地设置失败不影响使用 */
    }
  }

  // ── URL 深链（UI-02A）：?conv=<id>&msg=<id>&task=<id>&draft=<id> ──
  useEffect(() => {
    if (!live) return
    const conv = sp.get('conv') || ''
    const msg = sp.get('msg') || ''
    const task = sp.get('task') || ''
    const draft = sp.get('draft') || ''
    if (!conv && !msg && !task && !draft) return
    const cur = stateRef.current.activeId
    // 只有 conv 且就是当前会话：没有要做的
    if (!msg && !task && !draft && (!conv || conv === cur)) return
    let alive = true
    void (async () => {
      let target = conv || cur
      if (conv && conv !== stateRef.current.activeId) {
        if (stateRef.current.convs.some((c) => c.id === conv)) {
          await openLive(conv)
          target = conv
        } else {
          message.warning('这个会话不存在，或你没有权限查看')
          target = stateRef.current.activeId
        }
      }
      if (!alive) return
      if (msg && target) await jumpToMessage(target, msg)
      if (!alive) return
      if (task) setDeepTask(task)
      if (draft) setFlashDraft(draft)
      // 一次性参数用完就从地址栏去掉（conv 保留，刷新仍打开同一会话）
      const next = new URLSearchParams(sp)
      let dirty = false
      for (const k of ['msg', 'task', 'draft']) {
        if (next.has(k)) {
          next.delete(k)
          dirty = true
        }
      }
      if (dirty) setSp(next, { replace: true })
    })()
    return () => {
      alive = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [live, sp, setSp])

  // 深链 ?task=<id>：等任务数据到了再选中（本群草稿随会话拉取，待办在进来时拉取，可能晚一拍）
  useEffect(() => {
    if (!deepTask || !live) return
    const t = tasks.find((x) => x.id === deepTask)
    if (!t) return
    setDeepTask('')
    if (!sideOpen) toggleSide(true)
    if (lists.sent.some((x) => x.id === t.id)) setTab('sent')
    else if (lists.mine.some((x) => x.id === t.id)) setTab('mine')
    else setTab('conv')
    setPickedId(t.id)
    setHit(null)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [deepTask, live, tasks, lists, sideOpen])

  /** 删除私聊：秘书会话前端不放入口，后端也会拒；其它错误按后端文案提示 */
  const removeConv = async (c: Conv) => {
    if (c.pinned) {
      message.error('「我的秘书」不能删除')
      return
    }
    try {
      await chatApi.removeConversation(c.id)
      const rest = stateRef.current.convs.filter((x) => x.id !== c.id)
      setConvs(rest)
      if (stateRef.current.activeId === c.id) {
        if (rest.length) void openLive(rest[0].id)
        else setActiveId('')
      }
      message.success('会话已删除')
    } catch (e: any) {
      message.error(e?.message || '删除失败')
    }
  }

  return (
    <div className={`wb${collabVariant ? ' collab' : ''}`} data-variant={variant}>
      <aside className="wb-col wb-list">
        {searchOpen ? (
          <MessageSearch
            activeConv={active ? { id: active.id, name: active.name } : null}
            members={active ? members[active.id] ?? [] : []}
            ready={wsState !== 'idle' && !!getToken()}
            onJump={(convId, msgId) => {
              setSearchOpen(false)
              void jumpToMessage(convId, msgId)
            }}
            onClose={() => setSearchOpen(false)}
            excludeConvIds={
              collabVariant
                ? Array.from(new Set([secretaryId, ...convs.filter((c) => c.pinned).map((c) => c.id)].filter(Boolean)))
                : []
            }
          />
        ) : (
          <ConversationList
            convs={shownConvs}
            people={shownPeople}
            peopleTotal={peopleTotal}
            peopleLoading={peopleLoading}
            activeId={active?.id ?? ''}
            keyword={keyword}
            statusText={statusText}
            statusTone={statusTone}
            onKeyword={setKeyword}
            onPick={pick}
            onPickPerson={(login) => void openDirect(login)}
            onNewGroup={live ? () => setNewGroupOpen(true) : undefined}
            onScrollBottom={loadMorePeople}
            secretaryBrief={brief ? `今天 ${brief.today} 件 · 逾期 ${brief.overdue} 件` : ''}
            onDelete={(c) => void removeConv(c)}
            onSearch={() => setSearchOpen(true)}
          />
        )}
      </aside>

      {active && (
        <section className="wb-col wb-main">
          <MessageStream
            conv={active}
            msgs={msgs}
            tasks={convTasks}
            members={memberList}
            hit={hit?.id ?? ''}
            live={live}
            memberCount={memberList.length || active.members}
            hasMore={!!hasMore[active.id]}
            loadingEarlier={loadingEarlier}
            busyId={busyId}
            sideOpen={sideOpen}
            uploading={uploading}
            flashTaskId={flashTask}
            flashDraftId={flashDraft}
            convertingId={convertingId}
            stream={stream}
            onStopStream={() => void stopStream()}
            onRetryStream={retryStream}
            onDismissStream={dismissStream}
            onSend={send}
            onUpload={uploadFile}
            onRecall={(m) => void recallMsg(m)}
            onToggleSide={toggleSide}
            onLoadEarlier={() => void loadEarlier()}
            onOpenMembers={() => setMemberOpen(true)}
            onOpenTask={openTask}
            onConvertToTask={(m) => void convertToTask(m)}
            onConfirm={confirmTask}
            onEdit={setEditing}
            onIgnore={dismissTask}
            onReceipt={setReceiptFor}
            onOpenTasks={() => openTasks()}
          />
        </section>
      )}

      {!active && collabVariant && (
        <section className="wb-col wb-main wb-collab-empty" data-testid="collab-empty">
          <div className="collab-empty-inner">
            <div className="empty-mark">事</div>
            <h3>和同事的对话在这里</h3>
            <p>从左侧选一位同事或一个群聊开始。和秘书的对话在「对话」页，不在这里重复显示。</p>
          </div>
        </section>
      )}

      {sideOpen && (
        <aside className="wb-col wb-side">
          <TaskPanel
            tab={tab}
            convKind={active?.kind ?? 'group'}
            onTab={(t) => {
              setTab(t)
              setPickedId('')
              if (live && t !== 'conv') void loadTodos()
            }}
            lists={lists}
            picked={picked ? withSource(picked) : null}
            onPick={openTaskFromPanel}
            onBack={() => setPickedId('')}
            onJump={(t) => void jump(t)}
            readonly={tab === 'sent'}
            live={live}
            busyId={busyId}
            convName={convName}
            onConfirm={confirmTask}
            onEdit={setEditing}
            onIgnore={dismissTask}
            onReceipt={setReceiptFor}
            onUrge={(t) => void urgeTask(t)}
            onDone={(t) => setMockStatus(t.id, 'done')}
            onCancel={(t) => void cancelSentTask(t)}
            onCollapse={() => toggleSide(false)}
          />
        </aside>
      )}

      <TaskEditModal
        task={editing}
        live={live}
        onCancel={() => setEditing(null)}
        onSave={saveEdit}
      />

      <ReceiptModal
        task={receiptFor}
        busy={!!busyId}
        onCancel={() => setReceiptFor(null)}
        onSubmit={(t, text, files) => void submitReceipt(t, text, files)}
      />

      <NewGroupModal
        open={newGroupOpen}
        onCancel={() => setNewGroupOpen(false)}
        onCreate={createGroup}
      />

      <MemberDrawer
        open={memberOpen}
        convName={active?.name ?? ''}
        members={memberList}
        me={me}
        canManage={myRole === 'owner'}
        onClose={() => setMemberOpen(false)}
        onAdd={addMembers}
        onRemove={removeMember}
      />
    </div>
  )
}

/** 回执：写一句说明 + 可选凭证（最多 5 个），提交后任务关闭、原群出系统消息 */
function ReceiptModal({
  task,
  busy,
  onCancel,
  onSubmit,
}: {
  task: Task | null
  busy: boolean
  onCancel: () => void
  onSubmit: (t: Task, text: string, files: Attachment[]) => void
}) {
  const { message } = App.useApp()
  const [text, setText] = useState('')
  const [files, setFiles] = useState<Attachment[]>([])
  const [uploading, setUploading] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    setText('')
    setFiles([])
    setUploading(false)
  }, [task?.id])

  const pick = async (file: File) => {
    if (files.length >= 5) {
      message.warning('最多上传 5 个凭证')
      return
    }
    setUploading(true)
    try {
      const att = await chatApi.upload(file)
      setFiles((prev) => (prev.length >= 5 ? prev : [...prev, att]))
    } catch (e: any) {
      message.error(attachmentErrorText(e))
    } finally {
      setUploading(false)
    }
  }

  const submit = () => {
    if (!task) return
    if (uploading) {
      message.info('凭证还在上传，等它传完再提交')
      return
    }
    onSubmit(task, text.trim(), files)
  }

  return (
    <Modal
      open={!!task}
      title={`交回执：${task?.title ?? ''}`}
      okText="提交回执"
      cancelText="取消"
      confirmLoading={busy}
      onCancel={onCancel}
      onOk={submit}
      width={480}
    >
      <div style={{ paddingTop: 4 }}>
        <Input.TextArea
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="如：分析已发群里"
          autoSize={{ minRows: 3, maxRows: 5 }}
        />
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 12 }}>
          <span className="kb-hint">回执凭证（可选，最多 5 个）</span>
          <input
            ref={inputRef}
            type="file"
            style={{ display: 'none' }}
            aria-label="选择回执凭证"
            onChange={(e) => {
              const f = e.target.files?.[0]
              if (f) void pick(f)
              e.target.value = ''
            }}
          />
          <Button
            size="small"
            icon={<PaperClipOutlined />}
            loading={uploading}
            disabled={files.length >= 5 || uploading}
            onClick={() => inputRef.current?.click()}
          >
            上传凭证{files.length ? `（${files.length}/5）` : ''}
          </Button>
        </div>
        {files.length > 0 && (
          <div className="wb-voucher-list">
            {files.map((f, i) => (
              <div className="wb-voucher" key={`${f.file_id || f.url}-${i}`}>
                <FileTextOutlined />
                <span className="wb-voucher-name">{f.file_name || '凭证'}</span>
                <span className="kb-hint">{voucherSize(f.file_size)}</span>
                <Button
                  size="small"
                  type="text"
                  danger
                  icon={<DeleteOutlined />}
                  aria-label={`删除凭证 ${f.file_name || i + 1}`}
                  onClick={() => setFiles((prev) => prev.filter((_, j) => j !== i))}
                />
              </div>
            ))}
          </div>
        )}
        {uploading && (
          <div className="kb-hint" style={{ marginTop: 6 }}>
            <Spin size="small" /> 凭证上传中…
          </div>
        )}
        <div className="kb-hint" style={{ marginTop: 8 }}>
          提交后任务关闭，原群会出现一条系统回执；凭证只留在任务详情里。
        </div>
      </div>
    </Modal>
  )
}

function voucherSize(n?: number) {
  if (!n || n <= 0) return ''
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}
