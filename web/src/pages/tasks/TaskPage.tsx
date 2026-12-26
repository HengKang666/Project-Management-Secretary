import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { App, Button, Popconfirm, Skeleton } from 'antd'
import {
  CheckCircleOutlined,
  ClockCircleOutlined,
  MessageOutlined,
  ReloadOutlined,
  RightOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import PageState from '../../components/ui/PageState'
import {
  chatApi,
  formatDue,
  msgText,
  type ApiTask,
  type ApiTaskEvent,
} from '../../workbench/chatApi'
import { notificationsApi } from '../../api/office/notifications'
import { casesApi } from '../../api/office/cases'
import { useAuth } from '../../store/auth'
import '../../styles/ui03-detail.css'

type TaskDetail = ApiTask & {
  events?: ApiTaskEvent[]
  creator?: { id: string; name: string }
  receipt_at?: string | null
  closed_at?: string | null
  close_reason?: string | null
  source_kind?: string
}

const OPEN_STATUS = new Set(['pending', 'doing'])

const STATUS_META: Record<string, { label: string; cls: string }> = {
  pending: { label: '待确认', cls: 'amber' },
  doing: { label: '进行中', cls: 'blue' },
  closed: { label: '已关闭', cls: 'green' },
  cancelled: { label: '已撤回', cls: 'line' },
}

const PRIORITY_LABEL: Record<string, string> = { high: '高', mid: '中', low: '低' }

const ACTION_LABEL: Record<string, string> = {
  dispatch: '派单',
  accept: '接单',
  reassign: '改期',
  receipt: '回执',
  cancel: '撤回',
  urge: '催办',
  close: '关闭',
  confirm: '确认完成',
  decline: '拒接',
  reject: '打回',
  note: '变更',
}

const STATUS_ZH: Record<string, string> = {
  pending: '待确认',
  doing: '进行中',
  closed: '已关闭',
  cancelled: '已撤回',
}

const SOURCE_KIND: Record<string, string> = {
  chat: '我的秘书对话',
  alert: '预警',
  digest: '摘要',
  notification: '通知',
}

const CASE_STATUS: Record<string, string> = {
  collecting: '收集中',
  checking: '核对中',
  await_confirm: '待确认',
  submitted: '已提交',
  done: '已完成',
  failed: '未完成',
  cancelled: '已取消',
}

const fmt = (iso?: string | null, withDate = false) => {
  if (!iso) return ''
  const d = dayjs(iso)
  if (!d.isValid()) return ''
  if (withDate) return d.format('YYYY-MM-DD HH:mm')
  return d.isSame(dayjs(), 'day') ? d.format('HH:mm') : d.format('MM-DD HH:mm')
}

const evLabel = (e: ApiTaskEvent) => {
  const real = String(e.payload?.action || '')
  if (real && ACTION_LABEL[real]) return ACTION_LABEL[real]
  return ACTION_LABEL[e.action] || e.action
}

const evDesc = (e: ApiTaskEvent): string => {
  const p = (e.payload ?? {}) as Record<string, any>
  if (e.action === 'reassign') {
    const oldDue = p.old_due ? fmt(String(p.old_due)) : ''
    const newDue = p.new_due ? fmt(String(p.new_due)) : ''
    if (newDue) return `${oldDue || '未定'} → ${newDue}`
  }
  return e.content || ''
}

/** 事项进度（CASE-01 / 05-task）：任务号、状态、负责人、截止、来源原话、真实事件时间线、回执、催办/撤回。 */
export default function TaskPage() {
  const { id: idParam } = useParams()
  const id = Number(idParam)
  const valid = !!idParam && /^\d+$/.test(idParam) && Number.isInteger(id) && id > 0
  const { user, roles } = useAuth()
  const me = user?.username || ''
  const isAdmin = roles.includes('admin')
  const { message } = App.useApp()
  const navigate = useNavigate()

  const [task, setTask] = useState<TaskDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState<{ status?: number; message: string } | null>(null)
  const [busy, setBusy] = useState<'' | 'receipt' | 'urge' | 'cancel'>('')
  const [actionErr, setActionErr] = useState('')
  const [receiptText, setReceiptText] = useState('')
  const [askText, setAskText] = useState('')
  const [showAllEvents, setShowAllEvents] = useState(false)

  const [source, setSource] = useState<{ text: string; at?: string; who?: string } | null>(null)
  const [relNotices, setRelNotices] = useState<
    { key: string; title: string; label: string; at: string; read?: boolean }[] | null
  >(null)
  const [relCases, setRelCases] = useState<
    { id: number; title: string; status: string; at: string }[] | null
  >(null)

  const load = useCallback(
    async (silent = false) => {
      if (!valid) {
        setLoading(false)
        setErr({ status: 404, message: '没有这个任务' })
        return
      }
      if (!silent) setLoading(true)
      setErr(null)
      try {
        const d = await chatApi.taskDetail(id)
        setTask(d as TaskDetail)
      } catch (e: any) {
        if (!silent) {
          setTask(null)
          setErr({
            status: e?.status,
            message:
              e?.message ||
              (e?.status === 403
                ? '你不是这个任务的发起人或负责人'
                : e?.status === 404
                  ? '没有这个任务'
                  : '任务加载失败'),
          })
        } else {
          setActionErr(e?.message || '刷新任务失败')
        }
      } finally {
        if (!silent) setLoading(false)
      }
    },
    [id, valid]
  )

  useEffect(() => {
    setTask(null)
    setErr(null)
    setActionErr('')
    setReceiptText('')
    setAskText('')
    setShowAllEvents(false)
    setSource(null)
    setRelNotices(null)
    setRelCases(null)
    void load()
  }, [load])

  // 来源原话：按 source_message_id 从原会话回查（管理员/参与人可读；非成员时忽略，不编原话）
  useEffect(() => {
    let alive = true
    if (!task?.source_message_id || !task?.conversation_id) return
    ;(async () => {
      try {
        const r = await chatApi.messages(String(task.conversation_id), {
          around_message_id: Number(task.source_message_id),
          limit: 1,
        })
        if (!alive) return
        const hit = (r.items || []).find((m) => Number(m.id) === Number(task.source_message_id))
        if (hit) {
          setSource({
            text: msgText(hit),
            at: hit.created_at,
            who: hit.sender_name || hit.sender_login || '',
          })
        }
      } catch {
        /* 回查原话失败不影响任务页 */
      }
    })()
    return () => {
      alive = false
    }
  }, [task?.source_message_id, task?.conversation_id])

  // 相关通知：收件里 target_kind=task 且 target_id=本任务（含旧任务通知）
  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const [inbox, legacy] = await Promise.all([
          notificationsApi.inbox({ limit: 100 }).catch(() => ({ items: [] as any[] })),
          notificationsApi.legacy().catch(() => ({ items: [] as any[] })),
        ])
        if (!alive) return
        const out: { key: string; title: string; label: string; at: string; read?: boolean }[] = []
        for (const it of (inbox?.items || []) as any[]) {
          if (String(it?.target_kind || '') !== 'task') continue
          if (String(it?.target_id ?? '') !== String(id)) continue
          out.push({
            key: String(it?.id ?? ''),
            title: String(it?.title || ''),
            label: String(it?.type_label || it?.type || '通知'),
            at: String(it?.created_at || ''),
            read: !!it?.is_read,
          })
        }
        for (const it of (legacy?.items || []) as any[]) {
          const tid = it?.task_id ?? it?.target_id
          if (String(tid ?? '') !== String(id)) continue
          out.push({
            key: `legacy:${it?.legacy_id ?? it?.id ?? ''}`,
            title: String(it?.title || ''),
            label: String(it?.type_label || it?.type || '任务通知'),
            at: String(it?.created_at || ''),
            read: !!it?.is_read,
          })
        }
        out.sort((a, b) => dayjs(b.at).valueOf() - dayjs(a.at).valueOf())
        setRelNotices(out)
      } catch {
        if (alive) setRelNotices([])
      }
    })()
    return () => {
      alive = false
    }
  }, [id])

  // 相关事项：同会话里的事项运行（取不到就空态）
  useEffect(() => {
    let alive = true
    if (!task?.conversation_id) {
      setRelCases([])
      return
    }
    ;(async () => {
      try {
        const r = await casesApi.runs({ limit: 30 })
        if (!alive) return
        const list = ((r?.items || []) as any[])
          .filter((x) => Number(x?.conversation_id) === Number(task.conversation_id))
          .map((x) => ({
            id: Number(x.id),
            title: String(x?.confirm_sheet?.title || x?.case_code || `事项 #${x.id}`),
            status: String(x?.status || ''),
            at: String(x?.updated_at || ''),
          }))
        setRelCases(list)
      } catch {
        if (alive) setRelCases([])
      }
    })()
    return () => {
      alive = false
    }
  }, [task?.conversation_id])

  const events = useMemo(() => {
    const list = [...((task?.events || []) as ApiTaskEvent[])]
    list.sort((a, b) => dayjs(a.created_at).valueOf() - dayjs(b.created_at).valueOf())
    return list
  }, [task?.events])

  if (loading && !task) {
    return (
      <main className="page detail-page ui03-task-page" data-testid="task-page">
        <div className="ui03-state" data-testid="task-loading">
          <PageState kind="loading" text="正在读取任务…" />
        </div>
      </main>
    )
  }

  if (!task) {
    const kind =
      err?.status === 403 ? 'forbidden' : err?.status === 404 ? 'notfound' : 'error'
    return (
      <main className="page detail-page ui03-task-page" data-testid="task-page">
        <div className="ui03-state" data-testid="task-error">
          <PageState
            kind={kind}
            text={
              kind === 'forbidden'
                ? '没有权限查看这个任务'
                : kind === 'notfound'
                  ? '没有这个任务'
                  : '任务加载失败'
            }
            hint={
              kind === 'forbidden'
                ? err?.message || '只有任务的发起人、负责人或管理员能查看'
                : kind === 'notfound'
                  ? '任务可能已撤回/被清理，或链接有误；可以回「我的秘书」重新问起'
                  : err?.message
            }
            extra={
              <div className="ui03-state-actions">
                {kind === 'error' && (
                  <Button type="primary" onClick={() => void load()}>
                    重试
                  </Button>
                )}
                <Link className="btn btn-secondary" to="/chat">
                  回到我的秘书
                </Link>
                <Link className="btn btn-ghost" to="/">
                  回首页
                </Link>
              </div>
            }
          />
        </div>
      </main>
    )
  }

  const st = STATUS_META[String(task.status)] || { label: String(task.status), cls: 'line' }
  const isOpen = OPEN_STATUS.has(String(task.status))
  const ownerName = task.owner?.name || task.owner?.id || '未指派'
  const ownerMe = !!me && task.owner?.id === me
  const creatorId = task.creator?.id || ''
  const creatorName = task.creator?.name || creatorId || '—'
  const creatorMe = !!me && creatorId === me
  const dueLabel = task.due ? formatDue(task.due) : '未设置'
  const prio = PRIORITY_LABEL[String(task.priority || '')] || String(task.priority || '中')
  const sourceLabel = SOURCE_KIND[String(task.source_kind || '')] || '我的秘书对话'
  const receiptTextSaved = task.receipt_text || ''
  const receiptFiles = task.receipt_files || []
  const hasReceipt = !!(
    receiptTextSaved ||
    receiptFiles.length ||
    task.receipt_at ||
    task.voucher_count ||
    task.close_reason === 'receipt'
  )
  const canReceipt = ownerMe && isOpen
  const canUrge = creatorMe && isOpen
  const canCancel = creatorMe && isOpen

  const shownEvents = showAllEvents ? events : events.slice(-7)

  const doReceipt = async () => {
    if (busy || !canReceipt) return
    setBusy('receipt')
    setActionErr('')
    try {
      await chatApi.receipt(id, receiptText.trim(), [])
      setReceiptText('')
      message.success('已交回执，任务已关闭')
      window.dispatchEvent(new Event('kb-unread-changed'))
      await load(true)
    } catch (e: any) {
      const text = e?.message || '交回执失败'
      setActionErr(text)
      message.error(text)
    } finally {
      setBusy('')
    }
  }

  const doUrge = async () => {
    if (busy || !canUrge) return
    setBusy('urge')
    setActionErr('')
    try {
      await chatApi.urge(id, '')
      message.success('已催办负责人')
      window.dispatchEvent(new Event('kb-unread-changed'))
      await load(true)
    } catch (e: any) {
      const text = e?.message || '催办失败'
      setActionErr(text)
      message.error(text)
    } finally {
      setBusy('')
    }
  }

  const doCancel = async () => {
    if (busy || !canCancel) return
    setBusy('cancel')
    setActionErr('')
    try {
      await chatApi.cancelTask(id)
      message.success('已撤回，负责人不再需要处理')
      window.dispatchEvent(new Event('kb-unread-changed'))
      await load(true)
    } catch (e: any) {
      const text = e?.message || '撤回失败'
      setActionErr(text)
      message.error(text)
    } finally {
      setBusy('')
    }
  }

  const submitAsk = (e: FormEvent) => {
    e.preventDefault()
    const q = askText.trim()
    navigate(q ? `/chat?q=${encodeURIComponent(q)}` : '/chat')
  }

  return (
    <main className="page detail-page ui03-task-page" data-testid="task-page">
      <div className="crumbs">
        <Link to="/">首页</Link>
        <RightOutlined className="ui03-chev" />
        <Link to="/chat">我的秘书</Link>
        <RightOutlined className="ui03-chev" />
        <span className="here">任务</span>
      </div>

      <div className="detail-head">
        <div>
          <div className="detail-kicker">
            <span className="id">任务 #{task.id}</span>
            <span className={`tag ${st.cls}`} data-testid="task-status">
              {st.label}
            </span>
            {creatorName !== '—' && <span>发起人 {creatorName}</span>}
            {task.conversation_id != null && <span>来自我的秘书对话</span>}
          </div>
          <h1 data-testid="task-title">{task.title}</h1>
          <div className="detail-meta">
            <span>
              负责人 <b>{ownerName}</b>
            </span>
            <span>
              截止 <b>{dueLabel}</b>
            </span>
            <span>
              优先级 <b>{prio}</b>
            </span>
            <span>
              来源 <b>{sourceLabel}</b>
            </span>
          </div>
        </div>
        <div className="detail-actions">
          {canUrge && (
            <Popconfirm
              title="催办负责人？"
              description="同一任务 24 小时内只能催办一次。"
              okText="催办"
              cancelText="先不了"
              onConfirm={() => doUrge()}
            >
              <button
                type="button"
                className="btn btn-secondary"
                data-testid="task-urge"
                disabled={!!busy}
              >
                催办
              </button>
            </Popconfirm>
          )}
          {canCancel && (
            <Popconfirm
              title="撤回这个任务？"
              description="撤回后负责人不再需要处理；已接单的任务也会通知对方。"
              okText="撤回"
              cancelText="先不了"
              okButtonProps={{ danger: true }}
              onConfirm={() => doCancel()}
            >
              <button
                type="button"
                className="btn btn-ghost ui03-danger-text"
                data-testid="task-cancel"
                disabled={!!busy}
              >
                撤回
              </button>
            </Popconfirm>
          )}
          <Link className="btn btn-ghost" to="/chat">
            <MessageOutlined /> 回到我的秘书
          </Link>
        </div>
      </div>

      <div className="facts-strip" data-testid="task-facts">
        <div className="fact">
          <div className="k">当前状态</div>
          <div className="v">
            {st.label}
            {task.overdue ? ' · 已逾期' : ''}
          </div>
        </div>
        <div className="fact">
          <div className="k">负责人</div>
          <div className="v">{ownerName}</div>
        </div>
        <div className="fact">
          <div className="k">截止</div>
          <div className="v">{dueLabel}</div>
        </div>
        <div className="fact">
          <div className="k">来源</div>
          <div className="v">{sourceLabel}</div>
        </div>
      </div>

      <div className="detail-grid">
        <div className="stack">
          <section className="sheet">
            <div className="detail-section">
              <h3>
                进展
                <span className="count" data-testid="task-progress-count">
                  {events.length} 条事件
                </span>
              </h3>
              {events.length > 7 && (
                <button
                  type="button"
                  className="btn-link ui03-toggle"
                  onClick={() => setShowAllEvents((v) => !v)}
                >
                  {showAllEvents ? '只看最近 7 条' : `查看全部 ${events.length} 条`}
                </button>
              )}
              <div className="timeline" data-testid="task-timeline">
                {shownEvents.length === 0 && (
                  <div className="tl-item">
                    <span className="tl-mark">
                      <CheckCircleOutlined />
                    </span>
                    <div className="tl-body">
                      <div className="tl-top">
                        <span className="tl-title">任务已创建</span>
                      </div>
                      <div className="tl-desc">发起人：{creatorName}</div>
                    </div>
                  </div>
                )}
                {shownEvents.map((e) => {
                  const label = evLabel(e)
                  const desc = evDesc(e)
                  const transition =
                    e.from_status && e.to_status && e.from_status !== e.to_status
                      ? `${STATUS_ZH[e.from_status] || e.from_status} → ${STATUS_ZH[e.to_status] || e.to_status}`
                      : ''
                  return (
                    <div className="tl-item" key={e.id}>
                      <span className="tl-mark">
                        <CheckCircleOutlined />
                      </span>
                      <div className="tl-body">
                        <div className="tl-top">
                          <span className="tl-title">{label}</span>
                          <span className="tl-time">{fmt(e.created_at)}</span>
                        </div>
                        <div className="tl-desc">
                          {e.actor_name || e.actor_login || '系统'}
                          {desc ? ` · ${desc}` : ''}
                          {transition ? ` · ${transition}` : ''}
                        </div>
                      </div>
                    </div>
                  )
                })}
                {isOpen && (
                  <div className="tl-item">
                    <span className={`tl-mark ${task.status === 'pending' ? 'wait' : 'now'}`}>
                      <ClockCircleOutlined />
                    </span>
                    <div className="tl-body">
                      <div className="tl-top">
                        <span className="tl-title">
                          {task.status === 'pending' ? '等待负责人接单' : '负责人处理中'}
                        </span>
                        <span className="tl-time">当前</span>
                      </div>
                      <div className="tl-desc">
                        {task.status === 'pending'
                          ? `${ownerName} 还没有接单；截止 ${dueLabel}。`
                          : `${ownerName} 已接单，等待提交回执；截止 ${dueLabel}。`}
                      </div>
                    </div>
                  </div>
                )}
              </div>
              {canUrge && isOpen && (
                <div className="callout pine mt-3">
                  发起人可以催办或撤回；回执由负责人提交，提交后任务自动关闭。
                </div>
              )}
            </div>

            <div className="detail-section">
              <h3>
                回执
                <span className="count">{hasReceipt ? '1 条' : '0 条'}</span>
              </h3>
              {actionErr && (
                <div
                  className="callout danger"
                  role="alert"
                  data-testid="task-action-error"
                  style={{ marginBottom: 12 }}
                >
                  {actionErr}
                </div>
              )}
              {hasReceipt ? (
                <div className="quote-card" data-testid="task-receipt">
                  <div className="who">
                    {ownerName} · {fmt(task.receipt_at, true) || fmt(task.closed_at, true)}
                  </div>
                  {receiptTextSaved ? (
                    <div style={{ whiteSpace: 'pre-wrap' }}>{receiptTextSaved}</div>
                  ) : (
                    <div>负责人已提交回执。</div>
                  )}
                  {receiptFiles.length > 0 && (
                    <div className="ui03-files">
                      {receiptFiles.map((f: any, i: number) => (
                        <span className="tag line" key={i}>
                          {f?.file_name || f?.name || '附件'}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              ) : canReceipt ? (
                <div className="ui03-receipt-form" data-testid="task-receipt-form">
                  <label className="help" htmlFor="ui03-receipt-text">
                    回执说明（可写处理结果、完成情况）
                  </label>
                  <textarea
                    id="ui03-receipt-text"
                    className="input ui03-textarea"
                    rows={3}
                    placeholder="写一句回执，例如：已按要求发送验收材料。"
                    value={receiptText}
                    onChange={(e) => setReceiptText(e.target.value)}
                    data-testid="task-receipt-text"
                  />
                  <div className="ui03-form-actions">
                    <Button
                      type="primary"
                      loading={busy === 'receipt'}
                      disabled={!!busy && busy !== 'receipt'}
                      onClick={() => void doReceipt()}
                      data-testid="task-receipt-submit"
                    >
                      提交回执
                    </Button>
                    <span className="help">提交后任务会关闭，发起人会收到通知。</span>
                  </div>
                </div>
              ) : (
                <div className="callout pine" data-testid="task-receipt-empty">
                  {isOpen
                    ? `还没有回执。等负责人 ${ownerName} 提交回执后，这里会显示回执内容。`
                    : String(task.status) === 'cancelled'
                      ? '任务已撤回，没有回执。'
                      : '任务已结束，没有回执记录。'}
                </div>
              )}
            </div>
          </section>
        </div>

        <aside className="stack">
          <section className="sheet">
            <div className="detail-section">
              <h3>来源原话</h3>
              {source?.text ? (
                <div className="quote-card" data-testid="task-source">
                  <div className="who">
                    {source.at ? `${fmt(source.at)} · ` : ''}
                    {source.who || '对话原话'}
                  </div>
                  {source.text}
                </div>
              ) : (
                <div className="callout pine" data-testid="task-source-empty">
                  {task.basis
                    ? `没有回查原话；任务说明：${task.basis}`
                    : '没有回查原话（原消息可能已撤回或不在当前会话）。'}
                </div>
              )}
              <div className="mt-3">
                <Link className="btn-link" to="/chat">
                  回到对话上下文 <RightOutlined />
                </Link>
              </div>
            </div>
          </section>

          <section className="sheet">
            <div className="detail-section ui03-related">
              <h3>相关</h3>
              <div data-testid="task-related-cases">
                {relCases === null ? (
                  <Skeleton active title={false} paragraph={{ rows: 1 }} />
                ) : relCases.length === 0 ? (
                  <div className="related-row">
                    <span className="k">事项</span>
                    <span className="v ui03-muted">这件事还没有关联事项</span>
                  </div>
                ) : (
                  relCases.map((c) => (
                    <div className="related-row" key={c.id}>
                      <span className="k">事项</span>
                      <span className="v">
                        <Link className="btn-link" to={`/cases/${c.id}`}>
                          {c.title}
                        </Link>
                        <span className="tag line ui03-tag-inline">
                          {CASE_STATUS[c.status] || c.status}
                        </span>
                      </span>
                      <span className="tl-time">{fmt(c.at)}</span>
                    </div>
                  ))
                )}
              </div>
              <div data-testid="task-related-notices">
                {relNotices === null ? (
                  <Skeleton active title={false} paragraph={{ rows: 1 }} />
                ) : relNotices.length === 0 ? (
                  <div className="related-row">
                    <span className="k">通知</span>
                    <span className="v ui03-muted">这件事还没有相关通知</span>
                  </div>
                ) : (
                  relNotices.map((n) => (
                    <div className="related-row" key={n.key}>
                      <span className="k">{n.label}</span>
                      <span className="v">
                        {n.title}
                        {n.read === false && <span className="tag amber ui03-tag-inline">未读</span>}
                      </span>
                      <span className="tl-time">{fmt(n.at)}</span>
                    </div>
                  ))
                )}
              </div>
              <div className="related-row">
                <span className="k">发起人</span>
                <span className="v">{creatorName}</span>
              </div>
              <div className="related-row">
                <span className="k">负责人</span>
                <span className="v">{ownerName}</span>
              </div>
              {isAdmin && !creatorMe && !ownerMe && (
                <div className="help mt-3">你是管理员，可查看任务；催办、撤回、回执仍由发起人/负责人操作。</div>
              )}
            </div>
          </section>

          <section className="sheet">
            <div className="detail-section">
              <h3>继续和秘书说这件任务</h3>
              <form onSubmit={submitAsk} className="ui03-ask-form">
                <label className="ui03-sr-only" htmlFor="ui03-ask">
                  问秘书这件事的进展
                </label>
                <input
                  id="ui03-ask"
                  className="input"
                  placeholder="问秘书这件事的进展…"
                  value={askText}
                  onChange={(e) => setAskText(e.target.value)}
                  data-testid="task-ask-input"
                />
                <button
                  type="submit"
                  className="btn btn-primary btn-sm"
                  data-testid="task-continue-chat"
                >
                  继续和秘书说
                </button>
              </form>
              <p className="help mt-3">任务里的上下文只带这件事，不会串到别的事上。</p>
            </div>
          </section>
        </aside>
      </div>
    </main>
  )
}
