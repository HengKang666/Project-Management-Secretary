import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { App, Select, Spin, Switch } from 'antd'
import {
  BellOutlined,
  CheckOutlined,
  EditOutlined,
  FileTextOutlined,
  LeftOutlined,
  ReloadOutlined,
  SendOutlined,
  WarningOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import { employeeApi, type ApiEmployee } from '../../workbench/chatApi'
import { notificationsApi } from '../../api/office/notifications'

type NoticeView = 'inbox' | 'sent' | 'compose'

const errText = (e: any, fallback: string) => {
  const msg = e?.message || fallback
  return e?.code ? `${msg}（${e.code}）` : msg
}

const fmtWhen = (iso?: string | null) => {
  if (!iso) return ''
  const d = dayjs(iso)
  if (!d.isValid()) return ''
  if (d.isSame(dayjs(), 'day')) return d.format('HH:mm')
  if (d.isSame(dayjs().subtract(1, 'day'), 'day')) return '昨天 ' + d.format('HH:mm')
  return d.format('MM-DD HH:mm')
}

const typeTone = (t?: string) => {
  if (t === 'task') return 'amber'
  if (t === 'approval' || t === 'case') return 'amber'
  if (t === 'urge' || t === 'result') return 'green'
  if (t === 'alert') return 'danger'
  if (t === 'notice') return 'pine'
  return 'line'
}

const typeName = (it: any) => String(it?.type_label || it?.type || '通知')

const targetPath = (it: any): string => {
  const k = String(it?.target_kind || '')
  if (it?.legacy) {
    const tid = it.task_id ?? it.target_id
    return tid ? `/tasks/${tid}` : '/chat'
  }
  if (k === 'task') return it.target_id ? `/tasks/${it.target_id}` : '/chat'
  if (k === 'action') return it.target_id ? `/chat/confirm/${it.target_id}` : '/workbench/records?tab=actions'
  if (k === 'case') {
    // CASE-01 的 target_id 是 case_run id（UI-03 的 /cases/:id）；没有则退回原会话消息
    const runId = it.target_id
    if (runId) return `/cases/${runId}`
    if (it.chat_conversation_id != null) {
      return `/chat?conv=${it.chat_conversation_id}${it.chat_message_id != null ? `&msg=${it.chat_message_id}` : ''}`
    }
    return '/chat'
  }
  if (k === 'run') return '/workbench/records?tab=audit'
  if (k === 'notice') return '/chat?tab=notice'
  return '/chat'
}

const targetLabel = (it: any) => {
  const k = String(it?.target_kind || '')
  if (k === 'task' || it?.legacy) return '查看任务'
  if (k === 'action') return '去确认'
  if (k === 'case') return '查看事项'
  if (k === 'run') return '查看运行'
  return '查看通知'
}

const newDedupeKey = () => `ui01b-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`

export default function SecretaryNotice({ composeSignal = 0 }: { composeSignal?: number }) {
  const { message } = App.useApp()
  const [view, setView] = useState<NoticeView>('inbox')
  const [inboxItems, setInboxItems] = useState<any[]>([])
  const [inboxLoading, setInboxLoading] = useState(true)
  const [inboxErr, setInboxErr] = useState('')
  const [statusFilter, setStatusFilter] = useState<'all' | 'unread' | 'unacked'>('all')
  const [typeFilter, setTypeFilter] = useState<'all' | 'task' | 'notice' | 'other'>('all')
  const [selectedId, setSelectedId] = useState<string>('')
  const [ackNote, setAckNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [noticeErr, setNoticeErr] = useState('')

  const [sent, setSent] = useState<any[]>([])
  const [sentLoading, setSentLoading] = useState(false)
  const [sentErr, setSentErr] = useState('')
  const [batchId, setBatchId] = useState('')
  const [detail, setDetail] = useState<any | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [urgeBusy, setUrgeBusy] = useState(false)
  const [urgeNote, setUrgeNote] = useState('')
  const [urgeErr, setUrgeErr] = useState('')

  const [mode, setMode] = useState<'notice' | 'task'>('notice')
  const [audKind, setAudKind] = useState<'people' | 'role' | 'dept'>('people')
  const [people, setPeople] = useState<string[]>([])
  const [roles, setRoles] = useState<string[]>([])
  const [depts, setDepts] = useState<number[]>([])
  const [title, setTitle] = useState('')
  const [body, setBody] = useState('')
  const [dueAt, setDueAt] = useState('')
  const [requireAck, setRequireAck] = useState(true)
  const [remindOn, setRemindOn] = useState(true)
  const [priority, setPriority] = useState('normal')
  const [audience, setAudience] = useState<any | null>(null)
  const [audErr, setAudErr] = useState('')
  const [employeeOpts, setEmployeeOpts] = useState<ApiEmployee[]>([])
  const [preview, setPreview] = useState<any | null>(null)
  const [previewBusy, setPreviewBusy] = useState(false)
  const [sending, setSending] = useState(false)
  const [composeErr, setComposeErr] = useState('')
  const [result, setResult] = useState<any | null>(null)
  const [dedupeKey, setDedupeKey] = useState(newDedupeKey)
  const audFetchedRef = useRef(false)
  const employeeFetchedRef = useRef(false)

  const loadInbox = useCallback(async () => {
    setInboxLoading(true)
    setInboxErr('')
    const [a, b] = await Promise.allSettled([
      notificationsApi.inbox({ limit: 200, status: 'all' }),
      notificationsApi.legacy(),
    ])
    if (a.status === 'rejected' && b.status === 'rejected') {
      setInboxErr(errText(a.reason, '通知加载失败'))
      setInboxLoading(false)
      return
    }
    const fresh: any[] = a.status === 'fulfilled' ? a.value.items || [] : []
    const legacy: any[] = b.status === 'fulfilled' ? b.value.items || [] : []
    const merged = [...fresh, ...legacy].sort((x, y) =>
      String(y.created_at || '').localeCompare(String(x.created_at || ''))
    )
    setInboxItems(merged)
    setInboxLoading(false)
  }, [])

  const loadSent = useCallback(async () => {
    setSentLoading(true)
    setSentErr('')
    try {
      const r = await notificationsApi.sent({ limit: 50 })
      setSent(r.items || [])
    } catch (e: any) {
      setSentErr(errText(e, '我发出的加载失败'))
    } finally {
      setSentLoading(false)
    }
  }, [])

  const openBatch = useCallback(async (id: string, keepNote = false) => {
    setBatchId(id)
    setDetail(null)
    if (!keepNote) {
      setUrgeNote('')
      setUrgeErr('')
    }
    setDetailLoading(true)
    try {
      const d = await notificationsApi.sentDetail(id)
      setDetail(d)
    } catch (e: any) {
      setUrgeErr(errText(e, '批次详情加载失败'))
    } finally {
      setDetailLoading(false)
    }
  }, [])

  useEffect(() => {
    if (view === 'inbox') void loadInbox()
  }, [view, loadInbox])

  useEffect(() => {
    if (view === 'sent' && !sent.length && !sentLoading) void loadSent()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view])

  useEffect(() => {
    if (!inboxLoading && !selectedId && inboxItems.length) setSelectedId(String(inboxItems[0].id))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [inboxLoading, inboxItems])

  // 页头「写通知 / 下发任务」按钮：每次点击信号 +1
  const lastSignalRef = useRef(composeSignal)
  useEffect(() => {
    if (composeSignal === lastSignalRef.current) return
    lastSignalRef.current = composeSignal
    setMode('notice')
    setAudKind('people')
    setPeople([])
    setRoles([])
    setDepts([])
    setTitle('')
    setBody('')
    setDueAt('')
    setRequireAck(true)
    setRemindOn(true)
    setPriority('normal')
    setPreview(null)
    setComposeErr('')
    setResult(null)
    setDedupeKey(newDedupeKey())
    setView('compose')
  }, [composeSignal])

  useEffect(() => {
    if (view !== 'compose') return
    if (!audFetchedRef.current) {
      audFetchedRef.current = true
      notificationsApi
        .audienceOptions()
        .then((r) => {
          setAudience(r)
          setAudErr('')
        })
        .catch((e: any) => {
          setAudience(null)
          setAudErr(errText(e, '范围选项加载失败'))
        })
    }
    if (!employeeFetchedRef.current) {
      employeeFetchedRef.current = true
      employeeApi
        .list(50, 0)
        .then((r) => setEmployeeOpts((prev) => mergeEmployees(prev, r.items || [])))
        .catch(() => {})
    }
  }, [view])

  const unreadShown = inboxItems.filter((x) => !x.is_read).length
  const shown = useMemo(() => {
    return inboxItems.filter((it) => {
      if (statusFilter === 'unread' && it.is_read) return false
      if (statusFilter === 'unacked' && !(it.need_ack && !it.is_acked && !it.legacy)) return false
      if (typeFilter === 'task' && it.type !== 'task') return false
      if (typeFilter === 'notice' && it.type !== 'notice') return false
      if (typeFilter === 'other' && ['task', 'notice'].includes(it.type)) return false
      return true
    })
  }, [inboxItems, statusFilter, typeFilter])

  const selected = inboxItems.find((x) => String(x.id) === selectedId) || null

  const markRead = async (it: any) => {
    if (it.is_read) return
    setNoticeErr('')
    try {
      if (it.legacy) {
        await notificationsApi.legacyRead(Number(it.legacy_id))
      } else {
        await notificationsApi.read(Number(it.id))
      }
      setInboxItems((prev) =>
        prev.map((x) => (x.id === it.id ? { ...x, is_read: true, read_at: it.read_at || new Date().toISOString() } : x))
      )
      window.dispatchEvent(new Event('kb-unread-changed'))
    } catch (e: any) {
      setNoticeErr(errText(e, '标记已读失败'))
    }
  }

  const readAll = async () => {
    setBusy(true)
    setNoticeErr('')
    try {
      await notificationsApi.readAll()
      const legacyUnread = inboxItems.filter((x) => x.legacy && !x.is_read)
      for (const it of legacyUnread) {
        try {
          await notificationsApi.legacyRead(Number(it.legacy_id))
        } catch {
          /* 旧任务通知已读失败不影响其它 */
        }
      }
      setInboxItems((prev) => prev.map((x) => ({ ...x, is_read: true })))
      window.dispatchEvent(new Event('kb-unread-changed'))
      message.success('已全部标为已读')
    } catch (e: any) {
      setNoticeErr(errText(e, '全部标为已读失败'))
    } finally {
      setBusy(false)
    }
  }

  const ack = async (it: any) => {
    if (it.legacy || !it.need_ack || it.is_acked) return
    setBusy(true)
    setNoticeErr('')
    try {
      const r = await notificationsApi.ack(Number(it.id), ackNote.trim())
      const updated = r?.notification || {}
      setInboxItems((prev) =>
        prev.map((x) => (x.id === it.id ? { ...x, ...updated, is_read: true, is_acked: true } : x))
      )
      setAckNote('')
      window.dispatchEvent(new Event('kb-unread-changed'))
      message.success(r?.deduped ? '之前已经确认收到' : '已确认收到，回执已发回发起人')
    } catch (e: any) {
      setNoticeErr(errText(e, '确认收到失败'))
    } finally {
      setBusy(false)
    }
  }

  const urge = async () => {
    if (!detail?.batch) return
    const b = detail.batch
    const scope = b.require_ack ? 'unacked' : 'unread'
    setUrgeBusy(true)
    setUrgeErr('')
    setUrgeNote('')
    try {
      const r = await notificationsApi.urge(b.batch_id, scope, '')
      const skipped = (r?.skipped_recipients || []).filter((x: any) => x?.reason === 'rate_limited')
      const failedCount = Array.isArray(r?.failed) ? r.failed.length : Number(r?.failed || 0)
      const parts: string[] = []
      if (r?.sent != null) parts.push(`已催办 ${Number(r.sent) || 0} 人`)
      if (skipped.length) parts.push(`今日已催办过：${skipped.map((x: any) => x.login || x.recipient_login || '').filter(Boolean).join('、') || `${skipped.length} 人`}`)
      if (failedCount > 0) parts.push(`失败 ${failedCount} 人`)
      setUrgeNote(parts.join('；') || '催办完成')
      message.success('催办已发出')
      void openBatch(b.batch_id, true)
      void loadSent()
      window.dispatchEvent(new Event('kb-unread-changed'))
    } catch (e: any) {
      const code = String(e?.code || '')
      setUrgeErr(code === 'RATE_LIMITED' || /催办/.test(e?.message || '') ? errText(e, '今日已经催办过') : errText(e, '催办失败'))
    } finally {
      setUrgeBusy(false)
    }
  }

  const resetCompose = () => {
    setMode('notice')
    setAudKind('people')
    setPeople([])
    setRoles([])
    setDepts([])
    setTitle('')
    setBody('')
    setDueAt('')
    setRequireAck(true)
    setRemindOn(true)
    setPriority('normal')
    setPreview(null)
    setComposeErr('')
    setResult(null)
    setDedupeKey(newDedupeKey())
  }

  const buildAudience = () => {
    if (audKind === 'people') return { audience: undefined, recipients: people }
    if (audKind === 'role') return { audience: { kind: 'role', roles }, recipients: undefined }
    return { audience: { kind: 'dept', dept_ids: depts, include_subtree: true }, recipients: undefined }
  }

  const audienceOk = () => {
    if (audKind === 'people') return people.length > 0
    if (audKind === 'role') return roles.length > 0
    return depts.length > 0
  }

  const dueIso = () => {
    if (!dueAt) return ''
    const d = dayjs(dueAt)
    return d.isValid() ? d.format() : ''
  }

  const validateForm = (needBody = true) => {
    if (!title.trim()) return '请填写标题'
    if (needBody && !body.trim()) return mode === 'task' ? '请填写任务要求' : '请填写通知内容'
    if (!audienceOk()) return '请选择发送对象'
    if (dueAt && !dayjs(dueAt).isValid()) return '截止时间格式不对'
    return ''
  }

  const doPreview = async () => {
    const bad = validateForm(false)
    if (bad) {
      setComposeErr(bad)
      return
    }
    setPreviewBusy(true)
    setComposeErr('')
    setPreview(null)
    try {
      const { audience: aud, recipients } = buildAudience()
      const p = await notificationsApi.preview({
        ...(aud ? { audience: aud } : {}),
        ...(recipients ? { recipients } : {}),
      })
      setPreview(p)
      if (!p?.total) setComposeErr('没有解析到有效收件人，请检查对象')
    } catch (e: any) {
      setComposeErr(errText(e, '预览受众失败'))
    } finally {
      setPreviewBusy(false)
    }
  }

  const doSend = async () => {
    if (!preview || !preview.total) {
      setComposeErr('请先预览并确认受众')
      return
    }
    if (mode === 'task' && !body.trim()) {
      setComposeErr('请填写任务要求')
      return
    }
    setSending(true)
    setComposeErr('')
    try {
      const { audience: aud, recipients } = buildAudience()
      const base = {
        title: title.trim(),
        ...(aud ? { audience: aud } : {}),
        ...(recipients ? { recipients } : {}),
        ...(dueIso() ? { due_at: dueIso() } : {}),
        priority,
        require_ack: requireAck,
        ...(remindOn ? { remind: { enabled: true, before_days: 1, due_hour: 9 } } : {}),
        dedupe_key: dedupeKey,
      }
      const r =
        mode === 'task'
          ? await notificationsApi.dispatch({ ...base, requirement: body.trim() })
          : await notificationsApi.send({ ...base, type: 'notice', body: body.trim() })
      setResult(r)
      setDedupeKey(newDedupeKey())
      window.dispatchEvent(new Event('kb-unread-changed'))
      const invalid = r?.invalid || []
      if (invalid.length) message.warning(`有 ${invalid.length} 个账号无效：${invalid.join('、')}`)
      message.success(mode === 'task' ? '任务已下发' : '通知已发送')
      void loadSent()
    } catch (e: any) {
      setComposeErr(errText(e, mode === 'task' ? '下发任务失败' : '发送失败'))
    } finally {
      setSending(false)
    }
  }

  const onSearchEmployee = (q: string) => {
    employeeApi
      .search(q, 20)
      .then((r) => setEmployeeOpts((prev) => mergeEmployees(prev, r.items || [])))
      .catch(() => {})
  }

  const targetIsUrl = selected && !selected.legacy && selected.target_kind === 'url' && /^https?:\/\//i.test(String(selected.target_id || ''))

  // ── 渲染：收件 / 我发出的 / 写通知 ──

  const renderInbox = () => (
    <div className="notice-panel" data-testid="notice-inbox">
      <div className="notice-head">
        <div>
          <h1>通知</h1>
          <p className="page-sub">
            {unreadShown} 条未读 · 共 {inboxItems.length} 条。通知会归到你正在办的任务或事项上。
          </p>
        </div>
      </div>
      <div className="notice-bar">
        <div className="seg" data-testid="notice-seg">
          <button type="button" className="active" onClick={() => setView('inbox')}>
            收件 <span className="n">{unreadShown}</span>
          </button>
          <button
            type="button"
            onClick={() => {
              setView('sent')
              void loadSent()
            }}
          >
            我发出的 <span className="n">{sent.length || ''}</span>
          </button>
        </div>
        <div className="filter-chips" role="group" aria-label="筛选通知">
          {(
            [
              ['all', '全部'],
              ['unread', '未读'],
              ['unacked', '待回执'],
            ] as const
          ).map(([k, label]) => (
            <button
              key={k}
              type="button"
              className={`chip${statusFilter === k ? ' active' : ''}`}
              onClick={() => setStatusFilter(k)}
            >
              {label}
            </button>
          ))}
          <span style={{ width: 1, height: 20, background: 'var(--line)', margin: '0 4px' }} />
          {(
            [
              ['all', '全部类型'],
              ['task', '任务'],
              ['notice', '通知'],
              ['other', '其他'],
            ] as const
          ).map(([k, label]) => (
            <button
              key={k}
              type="button"
              className={`chip${typeFilter === k ? ' active' : ''}`}
              onClick={() => setTypeFilter(k)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      {inboxErr && (
        <div className="callout danger" role="alert" style={{ margin: '0 24px 12px' }}>
          <div style={{ flex: 1 }}>通知加载失败：{inboxErr}</div>
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => void loadInbox()}>
            <ReloadOutlined /> 重试
          </button>
        </div>
      )}
      {inboxLoading ? (
        <div style={{ textAlign: 'center', padding: 60 }}>
          <Spin />
        </div>
      ) : shown.length === 0 && !inboxErr ? (
        <div className="empty" data-testid="notice-empty">
          <div className="empty-mark">
            <BellOutlined />
          </div>
          <h3>这里还没有通知</h3>
          <p>当有人给你发通知、派任务，或工单需要你确认时，会出现在这里。</p>
        </div>
      ) : (
        <div className="notice-body">
          <div className="notice-list" aria-label="收件">
            {shown.map((it) => {
              const key = String(it.id)
              const due = it.due_at ? dayjs(it.due_at) : null
              const overdue = !!due && !it.is_acked && due.isBefore(dayjs())
              return (
                <button
                  type="button"
                  key={key}
                  className={`notice-item${selectedId === key ? ' active' : ''}${it.is_read ? ' read' : ''}`}
                  onClick={() => {
                    setSelectedId(key)
                    setNoticeErr('')
                    setAckNote('')
                  }}
                  data-testid="notice-item"
                  data-kind={it.legacy ? 'legacy' : String(it.type || '')}
                  data-notice-id={key}
                >
                  <div className="ni-top">
                    {!it.is_read && <span className="ni-dot" />}
                    <span className={`tag ${typeTone(it.type)}`}>{typeName(it)}</span>
                    {it.need_ack && !it.is_acked && !it.legacy && <span className="tag amber">待回执</span>}
                    {overdue && <span className="tag danger">已逾期</span>}
                    <span className="ni-time">{fmtWhen(it.created_at)}</span>
                  </div>
                  <div className="ni-title">{String(it.title || '（无标题通知）')}</div>
                  <div className="ni-desc">
                    {String(it.body || '').replace(/\s+/g, ' ').slice(0, 90) ||
                      (it.legacy ? '旧任务通知' : '')}
                  </div>
                </button>
              )
            })}
            <div className="ledger-foot">
              <span>共 {shown.length} 条</span>
              <button type="button" className="btn-link" onClick={() => void readAll()} disabled={busy}>
                全部标为已读
              </button>
            </div>
          </div>
          <div className="notice-detail" data-testid="notice-detail">
            {!selected ? (
              <div className="notice-detail-empty">选择左侧一条通知查看详情。</div>
            ) : (
              <>
                <div className="nd-top">
                  <span className={`tag ${typeTone(selected.type)}`}>{typeName(selected)}</span>
                  {selected.legacy && <span className="tag line">旧任务通知</span>}
                  {selected.need_ack && !selected.legacy && (
                    <span className={`tag ${selected.is_acked ? 'green' : 'amber'}`}>
                      {selected.is_acked ? '已回执' : '需要回执'}
                    </span>
                  )}
                  {selected.priority && selected.priority !== 'normal' && (
                    <span className="tag line">优先级 {String(selected.priority)}</span>
                  )}
                </div>
                <h2 className="nd-title">{String(selected.title || '（无标题通知）')}</h2>
                <div className="nd-meta">
                  <span>{selected.sender_name || selected.sender_login || (selected.legacy ? '旧任务' : '秘书')}</span>
                  <span>· {dayjs(selected.created_at).format('YYYY-MM-DD HH:mm')}</span>
                  {selected.due_at && (
                    <span>
                      {' '}
                      · 截止 {dayjs(selected.due_at).format('MM-DD HH:mm')}
                      {!selected.is_acked && dayjs(selected.due_at).isBefore(dayjs()) ? '（已逾期）' : ''}
                    </span>
                  )}
                </div>
                <div className="nd-body">
                  {(String(selected.body || '')
                    .split(/\n+/)
                    .filter(Boolean)
                    .length
                    ? String(selected.body).split(/\n+/)
                    : ['（没有正文）']
                  ).map((p, i) => (
                    <p key={i}>{p}</p>
                  ))}
                </div>
                {selected.need_ack && !selected.legacy && !selected.is_acked && (
                  <div className="field" style={{ marginBottom: 12 }}>
                    <span className="label">回执说明（可选）</span>
                    <textarea
                      className="textarea"
                      rows={2}
                      value={ackNote}
                      onChange={(e) => setAckNote(e.target.value)}
                      aria-label="回执说明"
                      placeholder="比如：已收到，正在办理…"
                    />
                  </div>
                )}
                {noticeErr && (
                  <div className="callout danger" role="alert" style={{ marginBottom: 10 }}>
                    {noticeErr}
                  </div>
                )}
                {urgeNote && (
                  <div className="callout green" style={{ marginBottom: 10 }}>
                    {urgeNote}
                  </div>
                )}
                <div className="nd-actions">
                  {!selected.legacy && selected.need_ack && !selected.is_acked && (
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={() => void ack(selected)}
                      disabled={busy}
                      data-testid="notice-ack"
                    >
                      <CheckOutlined /> 确认收到
                    </button>
                  )}
                  {!selected.is_read && (
                    <button
                      type="button"
                      className="btn btn-secondary"
                      onClick={() => void markRead(selected)}
                      disabled={busy}
                      data-testid="notice-read"
                    >
                      标为已读
                    </button>
                  )}
                  {targetIsUrl ? (
                    <button
                      type="button"
                      className="btn btn-secondary"
                      onClick={() => window.open(String(selected.target_id), '_blank', 'noopener')}
                    >
                      {targetLabel(selected)}
                    </button>
                  ) : (
                    <Link className="btn btn-secondary" to={targetPath(selected)} data-testid="notice-target">
                      {targetLabel(selected)}
                    </Link>
                  )}
                </div>
                <div className="nd-sep" />
                <div className="nd-foot">
                  {selected.legacy
                    ? '旧任务通知来自任务提醒；标记已读后，同步回旧任务通知。'
                    : '确认收到后会把回执发回发起人，并在「我发出的」里计入回执率。'}
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  )

  const renderSent = () => {
    const b = detail?.batch
    const recipients: any[] = detail?.recipients || []
    const stats = detail?.stats || b?.stats || {}
    const needAck = !!b?.require_ack
    const unacked = Number(stats.unacked ?? 0)
    const unread = Number(stats.unread ?? 0)
    const urgeCount = needAck ? unacked : unread
    return (
      <div className="notice-panel" data-testid="notice-sent">
        <div className="notice-head">
          <div>
            <h1>通知</h1>
            <p className="page-sub">我发出的：共 {sent.length} 条。点开可看已读、回执和未回执名单。</p>
          </div>
        </div>
        <div className="notice-bar">
          <div className="seg">
            <button
              type="button"
              onClick={() => {
                setView('inbox')
                void loadInbox()
              }}
            >
              收件 <span className="n">{unreadShown}</span>
            </button>
            <button type="button" className="active" onClick={() => setView('sent')}>
              我发出的 <span className="n">{sent.length || ''}</span>
            </button>
          </div>
        </div>
        {sentErr && (
          <div className="callout danger" role="alert" style={{ margin: '0 24px 12px' }}>
            <div style={{ flex: 1 }}>加载失败：{sentErr}</div>
            <button type="button" className="btn btn-secondary btn-sm" onClick={() => void loadSent()}>
              <ReloadOutlined /> 重试
            </button>
          </div>
        )}
        {sentLoading && !sent.length ? (
          <div style={{ textAlign: 'center', padding: 60 }}>
            <Spin />
          </div>
        ) : sent.length === 0 && !sentErr ? (
          <div className="empty" data-testid="sent-empty">
            <div className="empty-mark">
              <SendOutlined />
            </div>
            <h3>你还没有发过通知或任务</h3>
            <p>写一条通知或下发一个任务，收件人的已读、回执和催办都会在这里。</p>
            <div className="empty-actions">
              <button type="button" className="btn btn-primary" onClick={() => setView('compose')}>
                <EditOutlined /> 写通知 / 下发任务
              </button>
            </div>
          </div>
        ) : (
          <div className="notice-body">
            <div className="notice-list" aria-label="我发出的">
              {sent.map((x: any) => {
                const st = x.stats || {}
                const total = Number(st.total ?? 0)
                const read = Number(st.read ?? 0)
                const acked = Number(st.acked ?? 0)
                const done = total > 0 && (x.require_ack ? acked >= total : read >= total)
                return (
                  <button
                    type="button"
                    key={x.batch_id}
                    className={`notice-item${batchId === x.batch_id ? ' active' : ''}`}
                    onClick={() => void openBatch(x.batch_id)}
                    data-testid="sent-item"
                    data-batch-id={x.batch_id}
                  >
                    <div className="ni-top">
                      <span className={`tag ${typeTone(x.type)}`}>{String(x.type_label || x.type || '通知')}</span>
                      <span className={`tag ${done ? 'green' : 'amber'}`}>{done ? '已完成' : '进行中'}</span>
                      <span className="ni-time">{fmtWhen(x.created_at)}</span>
                    </div>
                    <div className="ni-title">{String(x.title || '（无标题）')}</div>
                    <div className="ni-desc">
                      {total} 人 · 已读 {read}/{total} · {x.require_ack ? `已回执 ${acked}/${total}` : '无需回执'}
                    </div>
                  </button>
                )
              })}
            </div>
            <div className="notice-detail" data-testid="sent-detail">
              {!batchId ? (
                <div className="notice-detail-empty">选择左侧一个批次查看已读、回执与催办。</div>
              ) : detailLoading ? (
                <div style={{ textAlign: 'center', padding: 40 }}>
                  <Spin />
                </div>
              ) : !detail || !b ? (
                <div className="notice-detail-empty">{urgeErr || '批次详情加载失败'}</div>
              ) : (
                <>
                  <div className="nd-top">
                    <span className={`tag ${typeTone(b.type)}`}>{String(b.type_label || b.type || '通知')}</span>
                    <span className="tag line">发给 {stats.total ?? b.recipients?.length ?? recipients.length} 人</span>
                    {b.require_ack ? <span className="tag amber">需要回执</span> : <span className="tag line">无需回执</span>}
                  </div>
                  <h2 className="nd-title">{String(b.title || '')}</h2>
                  <div className="nd-meta">
                    {dayjs(b.created_at).format('YYYY-MM-DD HH:mm')}
                    {b.due_at ? <> · 截止 {dayjs(b.due_at).format('MM-DD HH:mm')}</> : null}
                  </div>
                  <div className="nd-body">
                    {(String(b.body || '').split(/\n+/).filter(Boolean).length
                      ? String(b.body).split(/\n+/)
                      : ['（没有正文）']
                    ).map((p: string, i: number) => (
                      <p key={i}>{p}</p>
                    ))}
                  </div>
                  <div className="sent-stats">
                    <div className="sent-stat">
                      <div className="lab">已读</div>
                      <div className="v">
                        {Number(stats.read ?? 0)}
                        <small>/{Number(stats.total ?? 0)}</small>
                      </div>
                    </div>
                    <div className="sent-stat">
                      <div className="lab">已回执</div>
                      <div className="v">
                        {Number(stats.acked ?? 0)}
                        <small>/{Number(stats.total ?? 0)}</small>
                      </div>
                    </div>
                    <div className="sent-stat">
                      <div className="lab">{b.require_ack ? '未回执' : '未读'}</div>
                      <div className="v" style={{ color: urgeCount > 0 ? 'var(--cinnabar-ink)' : undefined }}>
                        {urgeCount}
                        <small>人</small>
                      </div>
                    </div>
                  </div>
                  {urgeNote && (
                    <div className="callout green" style={{ margin: '10px 0' }} data-testid="urge-note">
                      {urgeNote}
                    </div>
                  )}
                  {urgeErr && (
                    <div className="callout danger" role="alert" style={{ margin: '10px 0' }}>
                      {urgeErr}
                    </div>
                  )}
                  <div className="section-title-sm">
                    收件人 <span className="hint">同一任务同一个人一天最多催办一次</span>
                  </div>
                  <div className="people-list">
                    {recipients.map((r: any) => {
                      const name = String(r.recipient_name || r.recipient_login || r.login || '')
                      const read = !!r.is_read
                      const acked = !!r.is_acked
                      return (
                        <div className="person-row" key={String(r.id ?? r.recipient_login ?? r.login)}>
                          <span className="avatar">{name.slice(0, 1)}</span>
                          <span className="person-name">{name}</span>
                          <span className="person-dept">{String(r.recipient_login || r.login || '')}</span>
                          <span className={`status ${acked ? 'green' : read ? 'amber' : 'danger'}`}>
                            <span className="dot" />
                            {acked ? '已回执' : read ? (b.require_ack ? '已读 · 未回执' : '已读') : '未读'}
                          </span>
                        </div>
                      )
                    })}
                    {recipients.length === 0 && <div className="notice-detail-empty">没有收件人记录。</div>}
                  </div>
                  <div className="nd-actions">
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={() => void urge()}
                      disabled={urgeBusy || urgeCount <= 0}
                      data-testid="urge-btn"
                    >
                      <BellOutlined /> {urgeBusy ? '正在催办…' : `${b.require_ack ? '催办未回执' : '催办未读'} ${urgeCount} 人`}
                    </button>
                  </div>
                  <div className="nd-foot">
                    <span>催办会通过秘书私聊发给本人，同一任务同一人一天只提醒一次。</span>
                  </div>
                </>
              )}
            </div>
          </div>
        )}
      </div>
    )
  }

  const renderCompose = () => {
    if (result) {
      const tasks: any[] = result.tasks || []
      const batch = result.batch || {}
      const stats = batch.stats || {}
      return (
        <div className="notice-panel" data-testid="notice-compose-result">
          <div className="notice-head">
            <div>
              <button type="button" className="back-link" onClick={() => setView('inbox')}>
                <LeftOutlined /> 通知
              </button>
              <h1>{mode === 'task' ? '任务已下发' : '通知已发送'}</h1>
              <p className="page-sub">已写入通知与任务台账；可在「我发出的」查看已读、回执和催办。</p>
            </div>
            <span className="tag green">已完成</span>
          </div>
          <div className="compose-wrap">
            <div className="sheet sheet-pad" style={{ maxWidth: 760, margin: '0 auto' }}>
              <div className="section-head">
                <div>
                  <div className="section-title">{String(batch.title || title)}</div>
                  <div className="section-sub">
                    {batch.type === 'task' ? '任务' : '通知'} · {Number(stats.total ?? tasks.length ?? 0)} 人
                    {result.reused ? ' · 幂等重放（同一批次）' : ''}
                  </div>
                </div>
              </div>
              {result.invalid?.length > 0 && (
                <div className="callout amber" style={{ marginBottom: 10 }}>
                  无效账号：{result.invalid.join('、')}
                </div>
              )}
              {tasks.length > 0 && (
                <div className="people-list" style={{ marginBottom: 12 }}>
                  {tasks.map((t: any) => (
                    <div className="person-row" key={t.id}>
                      <span className="avatar">{(String(t.owner_name || t.owner_login || '任')).slice(0, 1)}</span>
                      <span className="person-name">{String(t.title || t.task_no || '')}</span>
                      <span className="person-dept">
                        {String(t.task_no || '')} · {String(t.owner_name || t.owner_login || '')}
                        {t.due_at ? ` · 截止 ${dayjs(t.due_at).format('MM-DD HH:mm')}` : ''}
                      </span>
                      <Link className="btn-link" to={`/chat?task=${t.id}`} data-testid="dispatch-task-link">
                        查看任务
                      </Link>
                    </div>
                  ))}
                </div>
              )}
              <div className="callout pine" style={{ marginBottom: 12 }}>
                {mode === 'task'
                  ? `已为 ${tasks.length} 人创建真实任务并发送通知。`
                  : `已为 ${Number(stats.total ?? 0)} 人生成通知；已读 ${Number(stats.read ?? 0)}，已回执 ${Number(stats.acked ?? 0)}。`}
              </div>
              <div className="cc-actions">
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => {
                    resetCompose()
                    setView('inbox')
                  }}
                >
                  返回通知
                </button>
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => {
                    resetCompose()
                  }}
                >
                  <EditOutlined /> 再写一条
                </button>
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => {
                    setView('sent')
                    void loadSent()
                    if (batch.batch_id) {
                      setDetail(null)
                      setBatchId(batch.batch_id)
                      void openBatch(batch.batch_id)
                    }
                  }}
                >
                  查看我发出的
                </button>
              </div>
            </div>
          </div>
        </div>
      )
    }
    const personOptions = employeeOpts.map((e) => ({
      value: e.login,
      label: `${e.name || e.login}（${e.login}${e.dept_name ? ` · ${e.dept_name}` : ''}）`,
    }))
    const showResults = !!preview
    return (
      <div className="notice-panel" data-testid="notice-compose">
        <div className="notice-head">
          <div>
            <button type="button" className="back-link" onClick={() => setView('inbox')}>
              <LeftOutlined /> 通知
            </button>
            <h1>写通知 / 下发任务</h1>
            <p className="page-sub">先出确认单，确认后才发送。对象、标题、截止和回执要求都可以改。</p>
          </div>
          <span className="tag line">草稿</span>
        </div>
        <div className="compose-wrap">
          <div className="compose-grid">
            <div className="compose-form">
              <div className="form-grid">
                <div className="field span-2">
                  <span className="label">类型</span>
                  <div className="seg">
                    <button
                      type="button"
                      className={mode === 'notice' ? 'active' : ''}
                      onClick={() => {
                        setMode('notice')
                        setPreview(null)
                        setComposeErr('')
                      }}
                    >
                      通知
                    </button>
                    <button
                      type="button"
                      className={mode === 'task' ? 'active' : ''}
                      onClick={() => {
                        setMode('task')
                        setPreview(null)
                        setComposeErr('')
                      }}
                    >
                      下发任务
                    </button>
                  </div>
                  <span className="help">
                    {mode === 'task' ? '会为每个收件人创建真实任务并同时发通知。' : '只发通知，不创建任务。'}
                  </span>
                </div>
                <div className="field span-2">
                  <span className="label">发送对象</span>
                  <div className="seg" style={{ marginBottom: 8 }}>
                    {(
                      [
                        ['people', '按人员'],
                        ['role', '按角色'],
                        ['dept', '按部门'],
                      ] as const
                    ).map(([k, label]) => (
                      <button
                        key={k}
                        type="button"
                        className={audKind === k ? 'active' : ''}
                        onClick={() => {
                          setAudKind(k)
                          setPreview(null)
                          setComposeErr('')
                        }}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                  {audKind === 'people' && (
                    <Select
                      mode="tags"
                      value={people}
                      onChange={(v) => {
                        setPeople(v as string[])
                        setPreview(null)
                      }}
                      options={personOptions}
                      onSearch={onSearchEmployee}
                      tokenSeparators={[',', ' ', '，']}
                      placeholder="输入姓名/工号搜索，或输入登录名后回车（可多选）"
                      style={{ width: '100%' }}
                      aria-label="选择人员"
                    />
                  )}
                  {audKind === 'role' && (
                    <>
                      <Select
                        mode="multiple"
                        value={roles}
                        onChange={(v) => {
                          setRoles(v as string[])
                          setPreview(null)
                        }}
                        options={(audience?.roles || []).map((r: any) => ({
                          value: String(r.code),
                          label: `${r.name || r.code}（${r.count ?? 0} 人）`,
                        }))}
                        placeholder={audErr ? '范围选项不可用，请改用「按人员」' : '选择一个或多个角色'}
                        style={{ width: '100%' }}
                        aria-label="选择角色"
                        showSearch
                        optionFilterProp="label"
                      />
                      {audErr && <span className="help">{audErr}</span>}
                    </>
                  )}
                  {audKind === 'dept' && (
                    <>
                      <Select
                        mode="multiple"
                        value={depts}
                        onChange={(v) => {
                          setDepts(v as number[])
                          setPreview(null)
                        }}
                        options={(audience?.departments || []).map((d: any) => ({
                          value: Number(d.id),
                          label: `${d.name || d.id}（直属 ${d.count ?? 0} 人，含下级）`,
                        }))}
                        placeholder={audErr ? '范围选项不可用，请改用「按人员」' : '选择一个或多个部门（默认含下级）'}
                        style={{ width: '100%' }}
                        aria-label="选择部门"
                        showSearch
                        optionFilterProp="label"
                      />
                      {audErr && <span className="help">{audErr}</span>}
                    </>
                  )}
                  <span className="help">
                    按人员可输入工号/登录名搜索（数据来自员工库）；预览时会校验无效账号。
                  </span>
                </div>
                <div className="field span-2">
                  <span className="label">标题</span>
                  <input
                    className="input"
                    value={title}
                    onChange={(e) => {
                      setTitle(e.target.value)
                      setPreview(null)
                    }}
                    maxLength={300}
                    aria-label="通知标题"
                    placeholder={mode === 'task' ? '任务标题' : '通知标题'}
                  />
                </div>
                <div className="field span-2">
                  <span className="label">{mode === 'task' ? '任务要求' : '通知内容'}</span>
                  <textarea
                    className="textarea"
                    rows={4}
                    value={body}
                    onChange={(e) => {
                      setBody(e.target.value)
                      setPreview(null)
                    }}
                    maxLength={10000}
                    aria-label={mode === 'task' ? '任务要求' : '通知内容'}
                    placeholder={mode === 'task' ? '写清要做什么、什么算完成…' : '写清要通知什么…'}
                  />
                </div>
                <div className="field">
                  <span className="label">截止时间（可选）</span>
                  <input
                    className="input num"
                    type="datetime-local"
                    value={dueAt}
                    onChange={(e) => {
                      setDueAt(e.target.value)
                      setPreview(null)
                    }}
                    aria-label="截止时间"
                  />
                </div>
                <div className="field">
                  <span className="label">优先级</span>
                  <select
                    className="input"
                    value={priority}
                    onChange={(e) => setPriority(e.target.value)}
                    aria-label="优先级"
                  >
                    <option value="low">低</option>
                    <option value="normal">普通</option>
                    <option value="high">高</option>
                    <option value="urgent">紧急</option>
                  </select>
                </div>
                <div className="field span-2">
                  <div className="toggle-row">
                    <div>
                      <span>需要回执</span>
                      <span className="sub">收件人要在秘书里点「回执」，你才能看到进度</span>
                    </div>
                    <Switch
                      checked={requireAck}
                      onChange={(v) => {
                        setRequireAck(v)
                        setPreview(null)
                      }}
                      aria-label="需要回执"
                    />
                  </div>
                </div>
                <div className="field span-2">
                  <div className="toggle-row">
                    <div>
                      <span>到期提醒</span>
                      <span className="sub">到期前 1 天与到期当天 9:00 各提醒一次（不会半夜发）</span>
                    </div>
                    <Switch checked={remindOn} onChange={setRemindOn} aria-label="到期提醒" />
                  </div>
                </div>
              </div>
            </div>
            <aside className="compose-side" data-testid="compose-side">
              <h4 style={{ fontSize: 16, fontWeight: 600, marginBottom: 4 }}>发送前确认</h4>
              <p className="help" style={{ marginBottom: 8 }}>确认前不会发给任何人。</p>
              <div className="summary-list">
                <div className="summary-row">
                  <span className="k">类型</span>
                  <span className="v">{mode === 'task' ? '下发任务' : '通知'}</span>
                </div>
                <div className="summary-row">
                  <span className="k">对象</span>
                  <span className="v">
                    {audKind === 'people'
                      ? `按人员 · ${people.length} 人`
                      : audKind === 'role'
                        ? `按角色 · ${roles.length} 个`
                        : `按部门 · ${depts.length} 个`}
                    {preview ? <small>已解析 {preview.total ?? 0} 人</small> : <small>待预览</small>}
                  </span>
                </div>
                <div className="summary-row">
                  <span className="k">截止</span>
                  <span className="v num">{dueAt ? dayjs(dueAt).format('MM-DD HH:mm') : '未设置'}</span>
                </div>
                <div className="summary-row">
                  <span className="k">回执</span>
                  <span className="v">{requireAck ? '需要' : '不需要'}</span>
                </div>
                <div className="summary-row">
                  <span className="k">提醒</span>
                  <span className="v">{remindOn ? '到期前 1 天 / 到期当天 9:00' : '不提醒'}</span>
                </div>
                <div className="summary-row">
                  <span className="k">送达</span>
                  <span className="v">秘书私聊 + 通知页 + 待办</span>
                </div>
              </div>
              {showResults && (
                <div className="summary-list" style={{ marginTop: 10 }} data-testid="preview-result">
                  <div className="summary-row">
                    <span className="k">预览</span>
                    <span className="v">解析到 {preview.total ?? 0} 人</span>
                  </div>
                  {preview.invalid?.length > 0 && (
                    <div className="summary-row">
                      <span className="k">无效</span>
                      <span className="v" style={{ color: 'var(--cinnabar-ink)' }}>{preview.invalid.join('、')}</span>
                    </div>
                  )}
                  {preview.missing?.length > 0 && (
                    <div className="summary-row">
                      <span className="k">缺失</span>
                      <span className="v">{preview.missing.join('、')}</span>
                    </div>
                  )}
                </div>
              )}
              {composeErr && (
                <div className="callout danger" role="alert" style={{ margin: '10px 0' }} data-testid="compose-error">
                  {composeErr}
                </div>
              )}
              <div className="callout pine" style={{ margin: '10px 0 12px' }}>
                {mode === 'task'
                  ? '确认后会为每个收件人创建真实任务，并同时发送通知与秘书私聊。'
                  : '发出后可在「我发出的」查看已读、回执，并催办未回执的人。'}
              </div>
              <div className="cc-actions">
                <button type="button" className="btn btn-secondary" onClick={() => setView('inbox')} disabled={sending}>
                  取消
                </button>
                {!preview ? (
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => void doPreview()}
                    disabled={previewBusy}
                    data-testid="compose-preview"
                  >
                    {previewBusy ? '正在解析…' : '预览并确认对象'}
                  </button>
                ) : (
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => void doSend()}
                    disabled={sending || !preview.total}
                    data-testid="compose-send"
                  >
                    {sending ? '正在发送…' : mode === 'task' ? '确认下发' : '确认发送'}
                  </button>
                )}
              </div>
              {preview && (
                <button type="button" className="btn-link" style={{ marginTop: 8 }} onClick={() => setPreview(null)}>
                  修改内容后重新预览
                </button>
              )}
            </aside>
          </div>
        </div>
      </div>
    )
  }

  return view === 'compose' ? renderCompose() : view === 'sent' ? renderSent() : renderInbox()
}

const mergeEmployees = (prev: ApiEmployee[], add: ApiEmployee[]) => {
  const map = new Map<string, ApiEmployee>()
  for (const e of prev) map.set(e.login, e)
  for (const e of add) map.set(e.login, { ...(map.get(e.login) || {}), ...e })
  return [...map.values()]
}
