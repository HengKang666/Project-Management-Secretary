import { useEffect, useMemo, useRef, useState } from 'react'
import { App, Button, Spin } from 'antd'
import MessageStream from './MessageStream'
import TaskEditModal from './TaskEditModal'
import {
  chatApi,
  toConv,
  toDraftTask,
  toMsg,
  wsUrl,
  type ApiDraft,
  type ApiDraftPayload,
  type ApiMember,
  type ApiMsg,
} from './chatApi'
import type { Conv, Msg, Task, TaskEditPatch } from './model'
import { attachmentErrorText } from './uploadError'
import { getToken } from '../api/client'
import { useAuth } from '../store/auth'
import { useSecretaryTurns } from './useSecretaryTurns'

/**
 * 确认子页左侧的「继续聊天」（UI-03A）。
 * 复用 MessageStream 的精简模式：只显示一个会话的消息与输入框，不显示左会话列表与右任务栏。
 * 会话优先用草稿 task_id 对应任务的会话；定位不到就用「我的秘书」会话。
 */
export default function ConfirmChatPane({ taskId }: { taskId?: number | null }) {
  const { user } = useAuth()
  const me = user?.username ?? ''
  const { message } = App.useApp()

  const [conv, setConv] = useState<Conv | null>(null)
  const [msgs, setMsgs] = useState<Msg[]>([])
  const [members, setMembers] = useState<ApiMember[]>([])
  const [drafts, setDrafts] = useState<ApiDraft[]>([])
  const [patches, setPatches] = useState<Record<number, Partial<ApiDraftPayload>>>({})
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState('')
  const [reloadKey, setReloadKey] = useState(0)
  const [uploading, setUploading] = useState(false)
  const [convertingId, setConvertingId] = useState('')
  const [busyId, setBusyId] = useState('')
  const [editing, setEditing] = useState<Task | null>(null)
  const [hasMore, setHasMore] = useState(false)
  const [loadingEarlier, setLoadingEarlier] = useState(false)
  const [flashTask, setFlashTask] = useState('')

  const membersRef = useRef<ApiMember[]>([])
  membersRef.current = members
  const convRef = useRef<Conv | null>(null)
  convRef.current = conv
  const msgsRef = useRef<Msg[]>([])
  msgsRef.current = msgs

  const namesOf = () => {
    const map: Record<string, string> = {}
    for (const m of membersRef.current) map[m.login] = m.name
    return map
  }

  const mergeMsgs = (incoming: Msg[]) => {
    if (!incoming.length) return
    setMsgs((prev) => {
      const seen = new Set(prev.map((m) => m.id))
      const add = incoming.filter((m) => !seen.has(m.id))
      if (!add.length) return prev
      return [...prev, ...add].sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0))
    })
  }

  const loadDrafts = async (convId: string) => {
    try {
      const r = await chatApi.drafts(convId)
      setDrafts(r.items ?? [])
    } catch {
      /* 任务确认条拉不到不影响聊天 */
    }
  }

  /** 补拉当前会话的新消息（按 message_id 去重）；turns 的 run/finish 后调用 */
  const syncAfter = async (convId?: string) => {
    const id = convId || convRef.current?.id
    if (!id) return
    if (convRef.current && String(convRef.current.id) !== String(id)) return
    const known = msgsRef.current.reduce((n, m) => Math.max(n, m.seq ?? 0), 0)
    try {
      const r = await chatApi.messages(id, known ? { after_seq: known } : { limit: 30 })
      mergeMsgs((r.items ?? []).map((m) => toMsg(m, me, namesOf())))
    } catch {
      /* 下次再补 */
    }
  }

  /**
   * QA-FIX-04：左侧「继续聊」与 /chat 的「我的秘书」共用 useSecretaryTurns。
   * 走 `/api/office/secretary/turns`（SSE）→ 服务端落库用户/助手消息并推 WS；失败可重试、停止接 /stop。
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
      for (const ms of [200, 800, 2500]) {
        window.setTimeout(() => void loadDrafts(convId), ms)
      }
    },
  })

  // 落库的助手消息到了就清掉流式临时气泡（避免重复气泡）
  useEffect(() => {
    if (!stream || stream.status === 'streaming' || stream.messageId == null) return
    if (msgs.some((m) => m.id === String(stream.messageId))) dismissStream()
  }, [stream, msgs, dismissStream])

  const loadEarlier = async () => {
    const c = convRef.current
    if (!c) return
    const firstSeq = msgs.find((m) => m.seq)?.seq
    if (!firstSeq) return
    setLoadingEarlier(true)
    try {
      const r = await chatApi.messages(c.id, { before_seq: firstSeq, limit: 30 })
      const add = (r.items ?? []).map((m) => toMsg(m, me, namesOf()))
      setMsgs((prev) => {
        const seen = new Set(prev.map((m) => m.id))
        return [...add.filter((m) => !seen.has(m.id)), ...prev]
      })
      setHasMore(!!r.has_more)
    } catch {
      message.error('拉更早的消息失败')
    } finally {
      setLoadingEarlier(false)
    }
  }

  // ── 定位会话并加载消息 ─────────────────────────────────────────────
  useEffect(() => {
    let cancelled = false
    void (async () => {
      setLoading(true)
      setErr('')
      try {
        const list = (await chatApi.list()).items ?? []
        let convId = ''
        if (taskId) {
          try {
            const t = await chatApi.taskDetail(taskId)
            if (t?.conversation_id != null) convId = String(t.conversation_id)
          } catch {
            /* 任务看不到就退回我的秘书 */
          }
        }
        let c = convId ? list.find((x) => String(x.id) === convId) ?? null : null
        if (!c) {
          const s = await chatApi.secretary().catch(() => null)
          if (s) c = list.find((x) => String(x.id) === String(s.id)) ?? s
          if (!c) c = list.find((x) => x.pinned) ?? list[0] ?? null
        }
        if (!c) {
          if (!cancelled) {
            setErr('没有可用的会话')
            setLoading(false)
          }
          return
        }
        const cv = toConv(c)
        const [mr, mem, dr] = await Promise.all([
          chatApi.messages(cv.id, { limit: 30 }),
          chatApi.members(cv.id),
          chatApi.drafts(cv.id).catch(() => ({ items: [] as ApiDraft[] })),
        ])
        if (cancelled) return
        const names = Object.fromEntries((mem.items ?? []).map((m) => [m.login, m.name]))
        const listMsgs = (mr.items ?? [])
          .map((m) => toMsg(m, me, names))
          .sort((a, b) => (a.seq ?? 0) - (b.seq ?? 0))
        setConv(cv)
        setMembers(mem.items ?? [])
        setMsgs(listMsgs)
        setDrafts(dr.items ?? [])
        setHasMore(!!mr.has_more)
        setLoading(false)
      } catch (e: any) {
        if (!cancelled) {
          setErr(e?.message || '加载会话失败')
          setLoading(false)
        }
      }
    })()
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [taskId, me, reloadKey])

  // ── 实时消息（WS）：只关心当前会话；断线 3 秒后重连 ────────────────
  useEffect(() => {
    const c = conv
    if (!c || !getToken()) return
    let closed = false
    let ws: WebSocket | null = null
    let timer = 0
    /** 连续 4401（票据过期/无效/已用）次数；重新取票重试，连续被拒就停，避免死循环 */
    let authTries = 0
    const connect = async () => {
      if (closed) return
      let url = ''
      try {
        // SEC-01：每次连接/重连都先取一张一次性票据，JWT 不进 URL
        url = await wsUrl(0)
      } catch (e: any) {
        if (closed) return
        if (e?.status === 401) return
        timer = window.setTimeout(() => void connect(), 5000)
        return
      }
      if (closed) return
      ws = new WebSocket(url)
      ws.onopen = () => {
        authTries = 0
        void syncAfter(c.id)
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
          ws?.send(JSON.stringify({ type: 'pong' }))
          return
        }
        const cid = data?.conversation_id != null ? String(data.conversation_id) : ''
        if (cid && cid !== c.id) return
        if (type === 'message' && data.message) {
          mergeMsgs([toMsg(data.message as ApiMsg, me, namesOf())])
          return
        }
        if (type === 'message_recall' && data.message_id) {
          const mid = String(data.message_id)
          setMsgs((prev) =>
            prev.map((m) => (m.id === mid ? { ...m, recalled: true, text: '', attachment: undefined } : m))
          )
          return
        }
        if (type === 'task_card' || type === 'draft_update') {
          void loadDrafts(c.id)
        }
      }
      ws.onclose = (ev) => {
        if (closed) return
        if (ev.code === 4401) {
          authTries += 1
          if (authTries > 2) return
          timer = window.setTimeout(() => void connect(), 800)
          return
        }
        timer = window.setTimeout(() => void connect(), 3000)
      }
    }
    void connect()
    return () => {
      closed = true
      window.clearTimeout(timer)
      ws?.close()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conv?.id])

  useEffect(() => {
    if (!flashTask) return
    const t = window.setTimeout(() => setFlashTask(''), 2400)
    return () => window.clearTimeout(t)
  }, [flashTask])

  const tasks = useMemo(
    () => drafts.map((d) => toDraftTask(d, me, patches[d.id])),
    [drafts, patches, me]
  )

  // ── 聊天动作 ───────────────────────────────────────────────────────
  const send = async (text: string) => {
    const c = convRef.current
    const raw = text.trim()
    if (!c || !raw) return
    // QA-FIX-04：不再直接 POST /messages；走 turns SSE，由服务端落库用户/助手消息（WS/补拉按 message_id 去重）
    await sendSecretary(raw, c.id)
  }

  const uploadFile = async (file: File, replyToId?: string) => {
    const c = convRef.current
    if (!c) return
    setUploading(true)
    try {
      const att = await chatApi.upload(file)
      const mime = att.mime || file.type || ''
      const kind =
        /^image\//i.test(mime) || /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(att.file_name || file.name)
          ? 'image'
          : 'file'
      const m = await chatApi.sendRaw(c.id, kind, att, replyToId)
      mergeMsgs([toMsg(m, me, namesOf())])
    } catch (e: any) {
      message.error(attachmentErrorText(e))
    } finally {
      setUploading(false)
    }
  }

  const recallMsg = async (m: Msg) => {
    try {
      await chatApi.recallMessage(m.id)
      setMsgs((prev) =>
        prev.map((x) => (x.id === m.id ? { ...x, recalled: true, text: '', attachment: undefined } : x))
      )
      message.success('已撤回')
    } catch (e: any) {
      message.error(e?.message || '撤回失败')
    }
  }

  const convertToTask = async (m: Msg) => {
    if (convertingId) return
    setConvertingId(m.id)
    try {
      const r = await chatApi.messageToTask(m.id)
      const d = r.draft
      setDrafts((prev) => [...prev.filter((x) => x.id !== d.id), d])
      setFlashTask(`d${d.id}`)
      if (r.created) message.success('已生成任务草稿，确认条在这条消息下方')
      else message.info('这条已经转过任务了，已高亮那条确认条')
    } catch (e: any) {
      if (e?.code === 'NOT_A_TASK') message.warning('这条消息看起来不像任务')
      else if (e?.code === 'MSG_RECALLED') message.warning('这条消息已撤回，不能转任务')
      else if (e?.code === 'MSG_NOT_FOUND') message.warning('原消息已删除，转不了任务')
      else message.error(e?.message || '转任务失败')
    } finally {
      setConvertingId('')
    }
  }

  const confirmTask = async (t: Task) => {
    const c = convRef.current
    if (!c || !t.draftId) return
    setBusyId(t.id)
    try {
      await chatApi.confirm(t.draftId, patches[t.draftId] ?? {})
      setDrafts((prev) => prev.filter((d) => d.id !== t.draftId))
      message.success('已确认任务')
      for (const ms of [600, 1800]) {
        window.setTimeout(() => void loadDrafts(c.id), ms)
      }
    } catch (e: any) {
      message.error(e?.message || '确认任务失败')
      void loadDrafts(c.id)
    } finally {
      setBusyId('')
    }
  }

  const dismissTask = async (t: Task) => {
    const c = convRef.current
    if (!c || !t.draftId) return
    setBusyId(t.id)
    try {
      await chatApi.dismiss(t.draftId)
      setDrafts((prev) => prev.filter((d) => d.id !== t.draftId))
    } catch (e: any) {
      message.error(e?.message || '忽略失败')
      void loadDrafts(c.id)
    } finally {
      setBusyId('')
    }
  }

  const saveEdit = (wire: TaskEditPatch, _dueText: string) => {
    const cur = editing
    setEditing(null)
    if (!cur?.draftId) return
    setPatches((prev) => ({
      ...prev,
      [cur.draftId as number]: { ...prev[cur.draftId as number], ...wire },
    }))
  }

  if (loading) {
    return (
      <div className="wb-col office-confirm-chat-main office-confirm-chat-state">
        <Spin />
        <span className="kb-hint">正在打开会话…</span>
      </div>
    )
  }

  if (err || !conv) {
    return (
      <div className="wb-col office-confirm-chat-main office-confirm-chat-state">
        <span className="kb-hint">{err || '没有可用的会话'}</span>
        <Button size="small" onClick={() => setReloadKey((k) => k + 1)}>
          重试
        </Button>
      </div>
    )
  }

  return (
    <div className="wb-col office-confirm-chat-main" data-testid="confirm-chat">
      <MessageStream
        conv={conv}
        msgs={msgs}
        tasks={tasks}
        members={members}
        hit=""
        live
        memberCount={members.length || conv.members}
        hasMore={hasMore}
        loadingEarlier={loadingEarlier}
        busyId={busyId}
        sideOpen
        uploading={uploading}
        flashTaskId={flashTask}
        flashDraftId=""
        convertingId={convertingId}
        compact
        stream={stream}
        onStopStream={() => void stopStream()}
        onRetryStream={retryStream}
        onDismissStream={dismissStream}
        onSend={(text) => void send(text)}
        onUpload={(file, replyToId) => void uploadFile(file, replyToId)}
        onRecall={(m) => void recallMsg(m)}
        onToggleSide={() => {}}
        onLoadEarlier={() => void loadEarlier()}
        onOpenMembers={() => {}}
        onOpenTask={() => message.info('查看任务详情请回完整聊天页')}
        onConvertToTask={(m) => void convertToTask(m)}
        onConfirm={(t) => void confirmTask(t)}
        onEdit={setEditing}
        onIgnore={(t) => void dismissTask(t)}
        onReceipt={() => {}}
        onOpenTasks={() => {}}
      />
      <TaskEditModal
        task={editing}
        live
        onCancel={() => setEditing(null)}
        onSave={saveEdit}
      />
    </div>
  )
}
