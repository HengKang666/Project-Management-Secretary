import { Link } from 'react-router-dom'
import {
  CheckOutlined,
  ClockCircleOutlined,
  RightOutlined,
  WarningOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import ResultCard from '../../workbench/ResultCard'
import { formatDue } from '../../workbench/chatApi'

const cellText = (v: any): string => {
  if (v === null || v === undefined) return ''
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}

const sourceOf = (card: any): string => {
  const c = card?.source_system
  if (c?.name) return String(c.name)
  if (card?.system_name) return String(card.system_name)
  const ds = Array.isArray(card?.source?.datasets) ? card.source.datasets : []
  const names = ds.map((d: any) => (typeof d === 'string' ? d : d?.system_name || d?.system?.name || '')).filter(Boolean)
  return names.length ? names.join('、') : ''
}

const statusLabel = (s?: string) => {
  const map: Record<string, string> = {
    collecting: '收集中',
    checking: '核对中',
    await_confirm: '待确认',
    submitted: '已提交',
    done: '已完成',
    failed: '未完成',
    cancelled: '已取消',
  }
  return map[String(s || '')] || String(s || '')
}

const statusTone = (s?: string) => {
  const v = String(s || '')
  if (v === 'done' || v === 'submitted') return 'green'
  if (v === 'await_confirm') return 'amber'
  if (v === 'failed') return 'danger'
  if (v === 'cancelled') return 'line'
  return 'blue'
}

function CiteRow({ cites, onCite }: { cites: any[]; onCite: (cites: any[]) => void }) {
  if (!cites.length) return null
  return (
    <div className="sc-cites">
      <span className="sc-cites-title">引用</span>
      {cites.map((c, i) => (
        <button
          type="button"
          key={i}
          className="btn-link sc-cite"
          onClick={() => onCite(cites)}
          title={String(c?.snippet || '')}
        >
          [{c?.seq ?? i + 1}] {String(c?.title || c?.doc_name || '出处')}
        </button>
      ))}
    </div>
  )
}

/**
 * 我的秘书消息里的结果卡。
 * data_table / analysis / case / case_receipt / notification 用二轮设计样式；
 * 其他旧类型（task/confirm/doc/error/answer）沿用旧 ResultCard，旧 action 草稿的「去确认」不丢。
 */
export default function SecretaryCard({
  card,
  runId,
  messageId,
  onCite,
}: {
  card: any
  runId?: string
  messageId?: string
  onCite: (cites: any[]) => void
}) {
  const type = String(card?.type || '')
  const cites: any[] = Array.isArray(card?.citations) ? card.citations : []
  const rid = String(card?.run_id || runId || '')

  if (type === 'data_table' || type === 'data_chart' || type === 'analysis') {
    const isTable = type === 'data_table' || type === 'data_chart'
    const cols: any[] = Array.isArray(card?.columns) ? card.columns : []
    const rows: any[] = Array.isArray(card?.rows) ? card.rows : []
    const colKey = (c: any, i: number) =>
      typeof c === 'string' ? c : String(c?.key ?? c?.name ?? c?.code ?? c?.field ?? i)
    const colLabel = (c: any, i: number) =>
      typeof c === 'string'
        ? c
        : String(c?.label ?? c?.title ?? c?.name ?? c?.key ?? c?.code ?? `列${i + 1}`)
    const metric = card?.metric && typeof card.metric === 'object' ? card.metric : null
    const metricName =
      metric?.name || metric?.code || (Array.isArray(card?.metric_codes) ? card.metric_codes.join('、') : '')
    const src = sourceOf(card)
    const period = card?.time_range?.period || ''
    const dataTime = card?.data_time || card?.source?.data_time || ''
    const shown = rows.slice(0, 8)
    const findings: any[] = Array.isArray(card?.findings) ? card.findings : []
    const answerText = String(card?.answer || card?.summary || '')
    return (
      <div
        className={`result-card sc-card wb-rc-${type}`}
        data-testid="wb-result-card"
        data-card-type={type}
        data-run-id={rid}
        data-message-id={messageId || ''}
      >
        <div className="sc-head">
          <span className="tag blue">{isTable ? (type === 'data_chart' ? '图表数据' : '数据表') : '分析'}</span>
          {metricName && <span className="sc-title">口径《{String(metricName)}》</span>}
          {metric?.version_no ? <span className="mono sc-meta">v{String(metric.version_no)}</span> : null}
          {metric?.unit ? <span className="sc-meta">单位：{String(metric.unit)}</span> : null}
          {src ? <span className="sc-source">来源：{src}</span> : null}
        </div>
        {!isTable && answerText ? <div className="msg-text sc-answer">{answerText}</div> : null}
        {isTable ? (
          cols.length > 0 && rows.length > 0 ? (
            <div className="sc-table-wrap">
              <table className="table compact sc-table">
                <thead>
                  <tr>
                    {cols.map((c, i) => (
                      <th key={i}>{colLabel(c, i)}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {shown.map((r: any, ri: number) => (
                    <tr key={ri}>
                      {Array.isArray(r)
                        ? r.map((v: any, ci: number) => <td key={ci}>{cellText(v)}</td>)
                        : cols.map((c, i) => <td key={i}>{cellText(r?.[colKey(c, i)])}</td>)}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="sc-note">{type === 'data_chart' ? '这次没有可展示的图表数据。' : '这次没有查到数据行。'}</div>
          )
        ) : null}
        {findings.length > 0 && (
          <div className="sc-findings">
            {findings.map((f, i) => (
              <div className="sc-finding" key={i}>
                <div className="sc-finding-title">
                  {f?.title || f?.name || `发现 ${i + 1}`}
                  {f?.evidence?.system_name || f?.evidence?.system ? (
                    <span className="sc-meta"> · {f.evidence.system_name || f.evidence.system}</span>
                  ) : null}
                </div>
                <div className="sc-note">{f?.summary || f?.detail || f?.text || ''}</div>
              </div>
            ))}
          </div>
        )}
        {isTable && (
          <div className="sc-meta-line">
            {rows.length > 0 && <span>共 {rows.length} 行</span>}
            {rows.length > shown.length && <span>仅显示前 {shown.length} 行</span>}
            {period && <span>期间：{String(period)}</span>}
            {dataTime && <span>数据时间：{String(dataTime)}</span>}
          </div>
        )}
        {answerText && isTable && <div className="sc-note sc-answer">{answerText}</div>}
        <CiteRow cites={cites} onCite={onCite} />
      </div>
    )
  }

  if (type === 'case') {
    const steps: any[] = Array.isArray(card?.steps) ? card.steps : []
    let nowSeen = false
    return (
      <div
        className="sc-card sc-case"
        data-testid="wb-result-card"
        data-card-type="case"
        data-run-id={rid}
        data-message-id={messageId || ''}
      >
        <div className="sc-head">
          <span className={`tag ${statusTone(card?.status)}`}>{statusLabel(card?.status)}</span>
          <span className="sc-title">{String(card?.title || '事项')}</span>
        </div>
        {card?.ask && <div className="msg-text">{String(card.ask)}</div>}
        {steps.length > 0 && (
          <div className="case-steps">
            {steps.map((s: any, i: number) => {
              const done = s?.status === 'done'
              const now = !done && !nowSeen && (s?.status === 'pending' || s?.status === 'now' || s?.status === 'running')
              if (now) nowSeen = true
              return (
                <div className={`cs-row${done ? ' done' : ''}${now ? ' now' : ''}`} key={s?.key || i}>
                  <span className="cs-ic">{done ? <CheckOutlined /> : <ClockCircleOutlined />}</span>
                  <span className="cs-k">{String(s?.label || s?.key || '')}</span>
                  <span className="cs-v">{String(s?.detail || '')}</span>
                </div>
              )
            })}
          </div>
        )}
        {card?.status === 'await_confirm' && (
          <div className="sc-hint">
            <LockIcon /> 确认单在右侧，请核对后由你本人确认；不确认不会修改任何数据。
          </div>
        )}
        {card?.status === 'collecting' && card?.missing?.length > 0 && (
          <div className="sc-hint">还需要：{card.missing.join('、')}。</div>
        )}
      </div>
    )
  }

  if (type === 'case_receipt') {
    const r = card?.receipt && typeof card.receipt === 'object' ? card.receipt : card
    const result = r?.result
    const resultText =
      result === null || result === undefined
        ? ''
        : typeof result === 'object'
          ? String(result?.message || result?.status || JSON.stringify(result).slice(0, 180))
          : String(result)
    return (
      <div
        className="sc-card sc-receipt"
        data-testid="wb-result-card"
        data-card-type="case_receipt"
        data-run-id={rid}
        data-message-id={messageId || ''}
      >
        <div className="sc-head">
          <span className={`tag ${statusTone(r?.status || 'done')}`}>{statusLabel(r?.status || 'done')}</span>
          <span className="sc-title">{String(card?.title || '办理回执')}</span>
        </div>
        {card?.answer && <div className="msg-text">{String(card.answer)}</div>}
        <dl className="kv sc-kv">
          {r?.action_id && (
            <>
              <dt>动作</dt>
              <dd>{String(r.action_id)}</dd>
            </>
          )}
          {r?.request_id && (
            <>
              <dt>请求号</dt>
              <dd className="mono">{String(r.request_id)}</dd>
            </>
          )}
          {r?.receipt_id && (
            <>
              <dt>回执号</dt>
              <dd className="mono">{String(r.receipt_id)}</dd>
            </>
          )}
          {resultText && (
            <>
              <dt>结果</dt>
              <dd>{resultText}</dd>
            </>
          )}
        </dl>
        <CiteRow cites={cites} onCite={onCite} />
      </div>
    )
  }

  if (type === 'notification') {
    const target = card?.target_kind === 'task' && card?.target_id ? `/chat?task=${card.target_id}` : '/chat?tab=notice'
    return (
      <div
        className="sc-card sc-notice"
        data-testid="wb-result-card"
        data-card-type="notification"
        data-run-id={rid}
        data-message-id={messageId || ''}
      >
        <div className="sc-head">
          <span className="tag amber">{String(card?.type_label || '通知')}</span>
          <span className="sc-title">{String(card?.title || '通知')}</span>
          {card?.require_ack && <span className="tag line">需要回执</span>}
        </div>
        {card?.body && <div className="msg-text">{String(card.body)}</div>}
        <div className="sc-meta-line">
          {card?.due_at && <span>截止 {formatDue(card.due_at)}</span>}
          {card?.priority && <span>优先级：{String(card.priority)}</span>}
          {card?.created_at && <span>{dayjs(card.created_at).format('MM-DD HH:mm')}</span>}
        </div>
        <Link className="btn-link sc-notice-link" to={target}>
          去通知页查看 <RightOutlined />
        </Link>
      </div>
    )
  }

  // 旧七类（answer/data_table? 已处理/confirm/doc/task/error）+ 旧消息兼容
  return <ResultCard card={card} runId={runId} messageId={messageId} />
}

function LockIcon() {
  return <WarningOutlined />
}
