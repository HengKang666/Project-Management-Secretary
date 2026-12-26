import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { App, Button, Popconfirm } from 'antd'
import {
  CheckCircleOutlined,
  ClockCircleOutlined,
  CloseCircleOutlined,
  ExclamationCircleOutlined,
  LockOutlined,
  MessageOutlined,
  RightOutlined,
  WarningOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import PageState from '../../components/ui/PageState'
import { casesApi } from '../../api/office/cases'
import { agentHttp } from '../../api/client'
import { formatDue } from '../../workbench/chatApi'
import { useAuth } from '../../store/auth'
import '../../styles/ui03-detail.css'

interface SheetItem {
  label?: string
  value?: any
  text?: any
}

interface SheetSection {
  title?: string
  items?: SheetItem[]
}

interface ConfirmSheet {
  title?: string
  case_run_id?: number
  case_code?: string
  key_fields?: { key?: string; label?: string; value?: any }[]
  sections?: SheetSection[]
  warnings?: string[]
  basis?: { rules?: any[]; docs?: any[] }
  reversible?: boolean
  reversible_text?: string
  token_ttl_seconds?: number
  action_id?: string
  action_draft_id?: number
  draft_id?: number
  risk_level?: string
  need_second_confirm?: boolean
  expires_at?: string
  confirm_hint?: string
  identity?: { login?: string; name?: string }
}

interface CaseStep {
  key?: string
  label?: string
  status?: string
  detail?: string
}

interface CaseRun {
  id: number
  case_code?: string
  actor_login?: string
  status?: string
  slots?: Record<string, any>
  facts?: Record<string, any>
  missing?: string[]
  steps?: CaseStep[]
  confirm_sheet?: ConfirmSheet
  draft_id?: number | null
  receipt?: Record<string, any>
  error?: string
  created_at?: string
  updated_at?: string
  closed_at?: string | null
  conversation_id?: number | null
  message_id?: number | null
}

const STATUS_META: Record<string, { label: string; cls: string }> = {
  collecting: { label: '收集中', cls: 'amber' },
  checking: { label: '核对中', cls: 'amber' },
  await_confirm: { label: '待你确认', cls: 'amber' },
  submitted: { label: '已提交', cls: 'blue' },
  done: { label: '已完成', cls: 'green' },
  failed: { label: '未完成', cls: 'danger' },
  cancelled: { label: '已取消', cls: 'line' },
}

const fmt = (iso?: string | null, withDate = true) => {
  if (!iso) return ''
  const d = dayjs(iso)
  if (!d.isValid()) return ''
  return withDate ? d.format('YYYY-MM-DD HH:mm') : d.format('HH:mm')
}

const textOf = (it: SheetItem) => {
  const v = it?.value ?? it?.text
  return v === null || v === undefined || v === '' ? '—' : String(v)
}

const isDiffLabel = (label: string, after: boolean) =>
  after ? /改后|改为|提交后/.test(label) : /改前|当前状态/.test(label)

/** 事项/确认单独立页（CASE-01 / 06-case-confirm）：只调用事项接口确认/取消，不绕过本人确认。 */
export default function CasePage() {
  const { id: idParam } = useParams()
  const id = Number(idParam)
  const valid = !!idParam && /^\d+$/.test(idParam) && Number.isInteger(id) && id > 0
  const { user } = useAuth()
  const me = user?.username || ''
  const { message } = App.useApp()

  const [run, setRun] = useState<CaseRun | null>(null)
  const [loading, setLoading] = useState(true)
  const [err, setErr] = useState<{ status?: number; code?: string; message: string } | null>(null)
  const [stateHash, setStateHash] = useState('')
  const [stage, setStage] = useState<'idle' | 'second'>('idle')
  const [submitting, setSubmitting] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [actionErr, setActionErr] = useState('')
  const [notice, setNotice] = useState('')
  const [detailsOpen, setDetailsOpen] = useState(true)

  const load = useCallback(
    async (silent = false) => {
      if (!valid) {
        setLoading(false)
        setErr({ status: 404, message: '没有这个事项' })
        return
      }
      if (!silent) setLoading(true)
      try {
        const r = await casesApi.run(id)
        setRun(r as CaseRun)
        setErr(null)
        const did = Number(r?.draft_id ?? r?.confirm_sheet?.draft_id ?? 0)
        if (did) {
          try {
            const d = await agentHttp.get<any, any>(`/api/actions/drafts/${did}`)
            setStateHash(String(d?.state_hash || d?.draft?.state_hash || ''))
          } catch {
            setStateHash('')
          }
        } else {
          setStateHash('')
        }
      } catch (e: any) {
        if (!silent) {
          setRun(null)
          setErr({
            status: e?.status,
            code: e?.code,
            message:
              e?.message ||
              (e?.status === 403
                ? '只能查看自己的事项运行'
                : e?.status === 404
                  ? '没有这个事项'
                  : '事项加载失败'),
          })
        } else {
          setActionErr(e?.message || '刷新事项失败')
        }
      } finally {
        if (!silent) setLoading(false)
      }
    },
    [id, valid]
  )

  useEffect(() => {
    setRun(null)
    setErr(null)
    setStateHash('')
    setStage('idle')
    setActionErr('')
    setNotice('')
    setDetailsOpen(true)
    void load()
  }, [load])

  const doConfirm = async () => {
    if (!run || submitting || cancelling) return
    if (String(run.actor_login || '') !== me) return
    if (run.status !== 'await_confirm') return
    const sheet = run.confirm_sheet || {}
    if (sheet.need_second_confirm && stage !== 'second') {
      setStage('second')
      setActionErr('')
      return
    }
    setSubmitting(true)
    setActionErr('')
    setNotice('')
    try {
      const res = await casesApi.confirm(run.id, {
        second_ack: true,
        state_hash: stateHash || '',
      })
      const r2 = res?.run
      if (r2) setRun((prev) => ({ ...(prev || ({} as CaseRun)), ...r2 }))
      setNotice(String(res?.message || ''))
      setStage('idle')
      message.success(res?.message || '已提交')
      window.dispatchEvent(new Event('kb-unread-changed'))
      void load(true)
    } catch (e: any) {
      const code = String(e?.code || '')
      const msg = String(e?.message || '提交失败')
      const scope = e?.data_scope
      const scopeText = scope?.reason ? `（数据范围：${String(scope.reason)}）` : ''
      if (e?.status == null) {
        setStage('idle')
        setActionErr(
          '提交结果未知（可能是网络中断或超时）：请刷新查看结果，不要重复提交。本次提交不会自动重试。'
        )
      } else if (code === 'SECOND_CONFIRM_REQUIRED') {
        setStage('second')
        setActionErr(msg || '这笔事项需要再次确认，请核对后再次点击「确认提交」。')
      } else if (code === 'STATE_CHANGED') {
        setStage('idle')
        setActionErr(
          `${msg || '现状已变化'}；已重新读取事项，本次没有提交任何改动，请核对最新内容后再决定。`
        )
        await load(true)
      } else if (e?.status === 401) {
        setStage('idle')
        setActionErr(`${msg}${code ? `（${code}）` : ''}`)
      } else if (e?.status === 403) {
        setStage('idle')
        setActionErr(`${msg}${scopeText}`)
      } else {
        setStage('idle')
        setActionErr(msg)
      }
      message.error(msg)
    } finally {
      setSubmitting(false)
    }
  }

  const doCancel = async () => {
    if (!run || submitting || cancelling) return
    setCancelling(true)
    setActionErr('')
    setNotice('')
    try {
      const res = await casesApi.cancel(run.id)
      const r2 = res?.run
      if (r2) setRun((prev) => ({ ...(prev || ({} as CaseRun)), ...r2 }))
      setStage('idle')
      message.success('已取消，未提交业务系统')
      window.dispatchEvent(new Event('kb-unread-changed'))
      void load(true)
    } catch (e: any) {
      const scope = e?.data_scope
      const scopeText = scope?.reason ? `（数据范围：${String(scope.reason)}）` : ''
      const msg = `${String(e?.message || '取消失败')}${e?.status === 403 ? scopeText : ''}`
      setActionErr(msg)
      message.error(msg)
    } finally {
      setCancelling(false)
    }
  }

  const sheet: ConfirmSheet = run?.confirm_sheet || {}
  const sections = Array.isArray(sheet.sections) ? sheet.sections : []
  const keyFields = Array.isArray(sheet.key_fields) ? sheet.key_fields : []
  const warnings = Array.isArray(sheet.warnings) ? sheet.warnings.map(String) : []
  const basis = sheet.basis && typeof sheet.basis === 'object' ? sheet.basis : {}
  const basisRules = Array.isArray(basis.rules) ? basis.rules.map(String) : []
  const basisDocs = Array.isArray(basis.docs) ? basis.docs : []
  const steps = Array.isArray(run?.steps) ? run!.steps! : []

  const { beforeItem, afterItem } = useMemo(() => {
    for (const s of sections) {
      const items: SheetItem[] = Array.isArray(s?.items) ? s.items : []
      const b = items.find((it) => isDiffLabel(String(it?.label || ''), false))
      const a = items.find((it) => isDiffLabel(String(it?.label || ''), true))
      if (b && a) return { beforeItem: b, afterItem: a }
    }
    return { beforeItem: undefined, afterItem: undefined }
  }, [sections])

  if (loading && !run) {
    return (
      <main className="page detail-page confirm-page ui03-case-page" data-testid="case-page">
        <div className="ui03-state" data-testid="case-loading">
          <PageState kind="loading" text="正在读取事项…" />
        </div>
      </main>
    )
  }

  if (!run) {
    const kind = err?.status === 403 ? 'forbidden' : err?.status === 404 ? 'notfound' : 'error'
    return (
      <main className="page detail-page confirm-page ui03-case-page" data-testid="case-page">
        <div className="ui03-state" data-testid="case-load-error">
          <PageState
            kind={kind}
            text={
              kind === 'forbidden'
                ? '没有权限查看这个事项'
                : kind === 'notfound'
                  ? '没有这个事项'
                  : '事项加载失败'
            }
            hint={
              kind === 'forbidden'
                ? err?.message || '只能查看自己的事项运行'
                : kind === 'notfound'
                  ? '事项可能已被清理，或链接有误；可以回「我的秘书」重新发起'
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

  const st = STATUS_META[String(run.status)] || { label: String(run.status || ''), cls: 'line' }
  const mine = String(run.actor_login || '') === me
  const isAwait = run.status === 'await_confirm'
  const isDone = run.status === 'submitted' || run.status === 'done'
  const isFailed = run.status === 'failed'
  const isCancelled = run.status === 'cancelled'
  const busy = submitting || cancelling
  const expires = sheet.expires_at
  const initiator = sheet.identity?.name || sheet.identity?.login || run.actor_login || '—'
  const title = sheet.title || `${run.case_code || '事项'}确认单`
  const receipt = run.receipt && typeof run.receipt === 'object' ? run.receipt : {}
  const receiptKeys = ['action_id', 'request_id', 'receipt_id', 'status']
  const followUp = receipt.follow_up
  const hasFollowUp = followUp && typeof followUp === 'object'
  const resultText =
    receipt.result && typeof receipt.result === 'object'
      ? JSON.stringify(receipt.result, null, 2)
      : receipt.result
        ? String(receipt.result)
        : ''

  return (
    <main className="page detail-page confirm-page ui03-case-page" data-testid="case-page">
      <div className="crumbs">
        <Link to="/">首页</Link>
        <RightOutlined className="ui03-chev" />
        <Link to="/chat">我的秘书</Link>
        <RightOutlined className="ui03-chev" />
        <span className="here">事项</span>
      </div>

      <div className="detail-head">
        <div>
          <div className="detail-kicker">
            <span className="id">事项 #{run.id}</span>
            <span className={`tag ${st.cls}`} data-testid="case-status">
              {st.label}
            </span>
            <span>事项 · {run.case_code || sheet.case_code || '未知'}</span>
          </div>
          <h1 data-testid="case-title">{title}</h1>
          <div className="detail-meta">
            <span>
              发起人 <b>{initiator}</b>
            </span>
            {run.conversation_id != null && (
              <span>
                来源 <b>我的秘书对话</b>
              </span>
            )}
            {run.created_at && (
              <span>
                生成于 <b>{fmt(run.created_at)}</b>
              </span>
            )}
          </div>
        </div>
        <div className="detail-actions">
          <Link className="btn btn-ghost" to="/chat">
            <MessageOutlined /> 回到对话
          </Link>
        </div>
      </div>

      <div className="detail-grid">
        <section className="sheet" data-testid="case-sheet">
          <div className="detail-section">
            {isDone && (
              <div className="callout green" data-testid="case-success" style={{ marginBottom: 14 }}>
                <div>
                  <b>{String(run.status) === 'done' ? '已完成' : '已提交'}</b>
                  {notice ? `：${notice}` : '。回执与结果已写回对话和通知。'}
                </div>
              </div>
            )}
            {isCancelled && (
              <div className="callout pine" data-testid="case-cancelled" style={{ marginBottom: 14 }}>
                <div>已取消，没有提交业务系统；需要时可以回到对话重新发起。</div>
              </div>
            )}
            {isFailed && (
              <div className="callout danger" data-testid="case-failed" style={{ marginBottom: 14 }}>
                <div>
                  <b>未完成</b>：{run.error || '事项执行失败'}
                </div>
                <div className="help">本次没有提交成功；可以回到「我的秘书」核对后重新发起。</div>
              </div>
            )}
            {(run.status === 'collecting' || run.status === 'checking') && (
              <div className="callout amber" data-testid="case-collecting" style={{ marginBottom: 14 }}>
                <div>事项还在{st.label}，还没有生成确认单；可以在对话里补充缺少的信息。</div>
              </div>
            )}
            {isAwait && !mine && (
              <div className="callout amber" data-testid="case-not-mine" style={{ marginBottom: 14 }}>
                <div>只有发起人本人可以确认或取消；你当前是只读查看。</div>
              </div>
            )}

            {beforeItem && afterItem && (
              <div className="confirm-bigdiff" data-testid="case-bigdiff">
                <div className="diff-box">
                  <span className="lab">{String(beforeItem.label || '改前')}</span>
                  <span className="val">{textOf(beforeItem)}</span>
                </div>
                <span className="diff-arrow">
                  <RightOutlined />
                </span>
                <div className="diff-box to">
                  <span className="lab">{String(afterItem.label || '改后')}</span>
                  <span className="val">{textOf(afterItem)}</span>
                </div>
              </div>
            )}

            {keyFields.length > 0 && (
              <div className="kv-grid" data-testid="case-key-fields">
                {keyFields.map((f, i) => (
                  <div className="kv-item" key={f?.key || i}>
                    <div className="k">{String(f?.label || f?.key || '')}</div>
                    <div className="v">
                      {f?.value === null || f?.value === undefined ? '—' : String(f.value)}
                    </div>
                  </div>
                ))}
              </div>
            )}

            {sections.length > 0 && (
              <div className="ui03-sections-wrap">
                <button
                  type="button"
                  className="btn-link ui03-toggle"
                  onClick={() => setDetailsOpen((v) => !v)}
                  aria-expanded={detailsOpen}
                  data-testid="case-details-toggle"
                >
                  {detailsOpen
                    ? '收起详情、影响范围与办理说明'
                    : `展开详情、影响范围与办理说明（${sections.length} 项）`}
                  <RightOutlined style={{ transform: detailsOpen ? 'rotate(90deg)' : 'none' }} />
                </button>
                {detailsOpen && (
                  <div className="ui03-sections" data-testid="case-details">
                    {sections.map((s, i) => (
                      <div className="ui03-section" key={i}>
                        {s?.title && <div className="section-title-sm">{String(s.title)}</div>}
                        <div className="facts-grid">
                          {(Array.isArray(s?.items) ? s.items : []).map((it, j) => (
                            <div key={j}>
                              <div className="k">{String(it?.label || '')}</div>
                              <div className="v">{textOf(it)}</div>
                            </div>
                          ))}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            <div className="section-title-sm">
              依据
              <span className="hint">
                {basisRules.length + basisDocs.length > 0
                  ? `命中 ${basisRules.length + basisDocs.length} 条，可点开核对原文`
                  : '没有查到相关规定'}
              </span>
            </div>
            {basisRules.length + basisDocs.length > 0 ? (
              <div className="basis" data-testid="case-basis">
                {basisRules.map((r, i) => (
                  <div className="basis-row" key={`r-${i}`}>
                    {r}
                    <span className="src">规则 · {sheet.action_id || run.case_code || '确认单'}</span>
                  </div>
                ))}
                {basisDocs.map((d: any, i: number) => (
                  <div className="basis-row" key={`d-${i}`}>
                    <b>{String(d?.title || '出处')}</b>
                    {d?.snippet ? `：${String(d.snippet)}` : ''}
                    <span className="src">
                      知识库{d?.seq != null ? ` · 第 ${d.seq} 条` : ''}
                      {d?.doc_name ? ` · ${String(d.doc_name)}` : ''}
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <div className="callout pine" data-testid="case-basis-empty">
                没有查到相关规定；请核对关键信息后再决定。
              </div>
            )}

            {warnings.length > 0 && (
              <div className="callout amber" data-testid="case-warnings" style={{ marginBottom: 14 }}>
                <WarningOutlined />
                <div>
                  {warnings.map((w, i) => (
                    <div key={i}>{w}</div>
                  ))}
                </div>
              </div>
            )}

            {sheet.reversible === false && (
              <div className="warn-line" data-testid="case-irreversible">
                <WarningOutlined />
                <span>
                  不可撤销：{sheet.reversible_text || '提交后业务系统没有撤回接口。'}
                </span>
              </div>
            )}

            {sheet.need_second_confirm && isAwait && mine && (
              <div className="help" style={{ marginBottom: 12 }}>
                高风险操作：点击「确认提交」后还需再确认一次才会真正提交。
              </div>
            )}

            {isDone && (
              <div data-testid="case-receipt">
                <div className="section-title-sm">回执</div>
                <div className="kv-grid">
                  {receiptKeys
                    .filter((k) => receipt[k] !== undefined && receipt[k] !== null && receipt[k] !== '')
                    .map((k) => (
                      <div className="kv-item" key={k}>
                        <div className="k">
                          {k === 'action_id'
                            ? '动作'
                            : k === 'request_id'
                              ? '请求号'
                              : k === 'receipt_id'
                                ? '回执单号'
                                : '状态'}
                        </div>
                        <div className="v mono">{String(receipt[k])}</div>
                      </div>
                    ))}
                  {hasFollowUp && (
                    <div className="kv-item">
                      <div className="k">回读校验</div>
                      <div className="v">
                        {(followUp as any).ok === true
                          ? '已回读一致'
                          : (followUp as any).ok === false
                            ? `不一致（期望 ${String((followUp as any).expected ?? '—')}，实际 ${String((followUp as any).actual ?? '—')}）`
                            : JSON.stringify(followUp)}
                      </div>
                    </div>
                  )}
                </div>
                {resultText && (
                  <div className="ui03-receipt-result">
                    <div className="k">执行结果</div>
                    <pre className="mono">{resultText}</pre>
                  </div>
                )}
              </div>
            )}

            {actionErr && (
              <div
                className="callout danger"
                role="alert"
                data-testid="case-confirm-error"
                style={{ margin: '12px 0' }}
              >
                <div>{actionErr}</div>
              </div>
            )}
            {notice && !isDone && <div className="callout pine">{notice}</div>}

            {stage === 'second' && isAwait && mine && (
              <div className="callout amber" data-testid="case-second-confirm" style={{ margin: '12px 0' }}>
                <div>
                  <b>请再确认一次</b>：提交后将执行「
                  {String(sheet.action_id || run.case_code || '该事项')}」
                  {sheet.reversible === false ? '，提交后不可撤销' : ''}。确认令牌一次性有效。
                </div>
              </div>
            )}

            {submitting && (
              <div className="callout amber" data-testid="case-submitting" style={{ margin: '12px 0' }}>
                提交中，可能需 1–2 分钟，请勿关闭页面或重复提交。本次提交不会自动重试。
              </div>
            )}

            {sheet.confirm_hint && <div className="help">{String(sheet.confirm_hint)}</div>}

            {isAwait && mine ? (
              <div className="confirm-bar" data-testid="case-actions">
                <span className="note">
                  <LockOutlined /> 仅你本人可确认
                  {expires ? ` · ${formatDue(expires)}前有效` : ''}
                </span>
                {stage === 'second' ? (
                  <>
                    <button
                      type="button"
                      className="btn btn-ghost"
                      onClick={() => setStage('idle')}
                      disabled={busy}
                      data-testid="case-second-back"
                    >
                      再想想
                    </button>
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={() => void doConfirm()}
                      disabled={busy}
                      data-testid="case-confirm-submit"
                    >
                      {submitting ? '正在提交…' : '确认提交（二次确认）'}
                    </button>
                  </>
                ) : (
                  <>
                    <Link className="btn btn-ghost" to="/chat">
                      先不了
                    </Link>
                    <Popconfirm
                      title="取消这次事项？"
                      description="取消后不会提交业务系统；需要时可回到对话重新发起。"
                      okText="取消事项"
                      cancelText="先不了"
                      okButtonProps={{ danger: true }}
                      onConfirm={() => doCancel()}
                    >
                      <button
                        type="button"
                        className="btn btn-secondary"
                        disabled={busy}
                        data-testid="case-cancel"
                      >
                        {cancelling ? '正在取消…' : '取消'}
                      </button>
                    </Popconfirm>
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={() => void doConfirm()}
                      disabled={busy}
                      data-testid="case-confirm-submit"
                    >
                      {submitting ? '正在提交…' : '确认提交'}
                    </button>
                  </>
                )}
              </div>
            ) : (
              <div className="confirm-bar">
                <Link className="btn btn-secondary" to="/chat">
                  返回我的秘书 <RightOutlined />
                </Link>
              </div>
            )}
          </div>
        </section>

        <aside className="stack">
          <section className="sheet">
            <div className="detail-section">
              <h3>办理进度</h3>
              {steps.length === 0 ? (
                <div className="help" data-testid="case-steps-empty">
                  还没有办理步骤；状态：{st.label}。
                </div>
              ) : (
                <div className="timeline" data-testid="case-steps">
                  {steps.map((s, i) => {
                    const isPending = s.status === 'pending'
                    const isNow = isPending && run.status === 'await_confirm' && i === steps.findIndex((x) => x.status === 'pending')
                    const cls = isPending
                      ? isNow
                        ? 'now'
                        : 'wait'
                      : s.status === 'warn'
                        ? 'warn'
                        : s.status === 'failed'
                          ? 'danger'
                          : ''
                    return (
                      <div className="tl-item" key={s.key || i}>
                        <span className={`tl-mark ${cls}`}>
                          {isPending ? (
                            <ClockCircleOutlined />
                          ) : s.status === 'warn' ? (
                            <ExclamationCircleOutlined />
                          ) : s.status === 'failed' ? (
                            <CloseCircleOutlined />
                          ) : (
                            <CheckCircleOutlined />
                          )}
                        </span>
                        <div className="tl-body">
                          <div className="tl-top">
                            <span className="tl-title">{String(s.label || s.key || '')}</span>
                            {isNow && <span className="tl-time">当前</span>}
                          </div>
                          {s.detail && <div className="tl-desc">{String(s.detail)}</div>}
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}
            </div>
          </section>

          <section className="sheet">
            <div className="detail-section">
              <h3>事项信息</h3>
              <div className="related-row">
                <span className="k">事项编码</span>
                <span className="v mono">{run.case_code || '—'}</span>
              </div>
              <div className="related-row">
                <span className="k">发起人</span>
                <span className="v">{initiator}</span>
              </div>
              <div className="related-row">
                <span className="k">状态</span>
                <span className="v">{st.label}</span>
              </div>
              {run.created_at && (
                <div className="related-row">
                  <span className="k">创建时间</span>
                  <span className="v mono">{fmt(run.created_at)}</span>
                </div>
              )}
              {run.updated_at && (
                <div className="related-row">
                  <span className="k">更新时间</span>
                  <span className="v mono">{fmt(run.updated_at)}</span>
                </div>
              )}
              {run.closed_at && (
                <div className="related-row">
                  <span className="k">关闭时间</span>
                  <span className="v mono">{fmt(run.closed_at)}</span>
                </div>
              )}
              {run.draft_id != null && (
                <div className="related-row">
                  <span className="k">草稿号</span>
                  <span className="v mono">#{run.draft_id}</span>
                </div>
              )}
              {sheet.risk_level && (
                <div className="related-row">
                  <span className="k">风险级别</span>
                  <span className="v">{String(sheet.risk_level)}</span>
                </div>
              )}
              {sheet.action_id && (
                <div className="related-row">
                  <span className="k">写动作</span>
                  <span className="v mono">{String(sheet.action_id)}</span>
                </div>
              )}
            </div>
          </section>

          <section className="sheet">
            <div className="detail-section">
              <h3>继续和秘书说</h3>
              <p className="help">
                需要改参数或补充说明，可回到「我的秘书」对话里说；本页只负责核对与本人确认。
              </p>
              <div className="mt-3">
                <Link className="btn btn-secondary" to="/chat" data-testid="case-back-chat">
                  返回我的秘书
                </Link>
              </div>
            </div>
          </section>
        </aside>
      </div>
    </main>
  )
}

