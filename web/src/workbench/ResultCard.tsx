import { useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { App, Button, Tag } from 'antd'
import { DownloadOutlined, ExportOutlined, FileTextOutlined } from '@ant-design/icons'
import DocReader from '../components/agent/DocReader'
import type { Citation } from '../components/agent/citations'
import { APP_BASE } from '../api/base'
import { fmtSize } from './AttachmentPreview'
import { formatDue } from './chatApi'
import { officeApi, officeFileApi } from './secretaryTurns'

export const CARD_TYPES = ['answer', 'data_table', 'data_chart', 'doc', 'task', 'confirm', 'error']

/** RUN-01 的七类 card.type；老消息（card_json 无 type）不走结果卡 */
export const isResultCard = (card: any): boolean =>
  !!card && typeof card === 'object' && CARD_TYPES.includes(String(card.type))

const ACTION_NAME: Record<string, string> = {
  'budget.adjustment.submit': '预算调剂',
  'workorder.update': '修改工单状态',
}

const cellText = (v: any): string => {
  if (v === null || v === undefined) return ''
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}

function DataTable({ columns, rows }: { columns: any[]; rows: any[] }) {
  const colKey = (c: any, i: number) =>
    typeof c === 'string' ? c : String(c?.key ?? c?.name ?? c?.code ?? c?.field ?? i)
  const colLabel = (c: any, i: number) =>
    typeof c === 'string'
      ? c
      : String(c?.label ?? c?.title ?? c?.name ?? c?.key ?? c?.code ?? `列${i + 1}`)
  const shown = rows.slice(0, 8)
  return (
    <>
      <div className="wb-rc-table-wrap">
        <table className="wb-rc-table">
          <thead>
            <tr>
              {columns.map((c, i) => (
                <th key={i}>{colLabel(c, i)}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((r: any, ri: number) => (
              <tr key={ri}>
                {Array.isArray(r)
                  ? r.map((v: any, ci: number) => <td key={ci}>{cellText(v)}</td>)
                  : columns.map((c, i) => <td key={i}>{cellText(r?.[colKey(c, i)])}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > shown.length && (
        <div className="wb-rc-note">仅显示前 {shown.length} 行，共 {rows.length} 行</div>
      )}
    </>
  )
}

/**
 * 会话里的结果卡（UI-02B / RUN-01）。
 * 七类：answer / data_table / data_chart / doc / task / confirm / error。
 * 只渲染后端 card_json 给的字段；数字、口径、来源、数据时间原样展示，不补不改。
 * 引用：点「打开原文」时用 run_id 取运行详情里的 doc_id/chunk_id，再开 DocReader（卡片 citations 只带 seq/title/snippet）。
 */
export default function ResultCard({
  card,
  runId,
  messageId,
  onLocateTaskDraft,
}: {
  card: any
  runId?: string
  messageId?: string
  /** task 卡带 draft_id 时定位到本会话的确认条（TaskBar） */
  onLocateTaskDraft?: (draftId: number | string) => void
}) {
  const navigate = useNavigate()
  const { message } = App.useApp()
  const [cite, setCite] = useState<Citation | null>(null)
  const [opening, setOpening] = useState<number | null>(null)
  const runCache = useRef<Record<string, any>>({})

  const type = String(card?.type || 'answer')
  const rid = String(card?.run_id || runId || '')
  const cites: any[] = Array.isArray(card?.citations) ? card.citations : []

  const openCitation = async (c: any) => {
    const seq = Number(c?.seq || 0)
    if (!rid) {
      message.info('这条引用没有可打开的原文')
      return
    }
    setOpening(seq)
    try {
      let detail = runCache.current[rid]
      if (!detail) {
        detail = await officeApi.getRun(rid)
        runCache.current[rid] = detail
      }
      const rows: any[] = Array.isArray(detail?.citations) ? detail.citations : []
      const hit =
        rows.find((x) => Number(x?.seq) === seq) ||
        rows.find((x) => c?.title && String(x?.title || '') === String(c.title))
      const docId = Number(hit?.doc_id || c?.doc_id || 0)
      if (!docId) {
        message.info('这条引用没有可打开的原文')
        return
      }
      let heading = ''
      const loc = hit?.locator
      if (loc && typeof loc === 'object') heading = String((loc as any).heading_path || '')
      else if (typeof loc === 'string') {
        try {
          heading = String(JSON.parse(loc)?.heading_path || '')
        } catch {
          /* locator 不是 JSON */
        }
      }
      setCite({
        n: seq || 1,
        doc_id: docId,
        chunk_id: Number(hit?.chunk_id || c?.chunk_id || 0),
        doc_name: String(hit?.title || c?.title || '原文'),
        version_no: Number(hit?.version_no || c?.version_no || 1) || 1,
        heading_path: heading,
        snippet: String(hit?.snippet || c?.snippet || ''),
      })
    } catch (e: any) {
      if (e?.status === 403 || e?.code === 'NOT_RUN_OWNER')
        message.warning('这条出处的原文只有提问人本人可查看')
      else if (e?.code === 'RUN_NOT_FOUND') message.warning('这条运行记录已不存在，打不开原文')
      else message.error(e?.message || '出处原文暂时打不开')
    } finally {
      setOpening(null)
    }
  }

  let body: any = null

  if (type === 'data_table' || type === 'data_chart') {
    const cols: any[] = Array.isArray(card?.columns) ? card.columns : []
    const rows: any[] = Array.isArray(card?.rows) ? card.rows : []
    const metric = card?.metric && typeof card.metric === 'object' ? card.metric : null
    const metricName =
      metric?.name || metric?.code || (Array.isArray(card?.metric_codes) ? card.metric_codes.join('、') : '')
    const period = card?.time_range?.period || ''
    const ds = Array.isArray(card?.source?.datasets)
      ? card.source.datasets
          .map((d: any) => (typeof d === 'string' ? d : d?.name || d?.code || ''))
          .filter(Boolean)
      : []
    const dataTime = card?.data_time || card?.source?.data_time || ''
    body = (
      <>
        <div className="wb-rc-head">
          <Tag color="blue">{type === 'data_chart' ? '图表数据' : '数据表'}</Tag>
          {metricName && <span className="wb-rc-title">口径《{String(metricName)}》</span>}
          {metric?.version_no ? <span className="wb-rc-meta">v{String(metric.version_no)}</span> : null}
          {metric?.unit ? <span className="wb-rc-meta">单位：{String(metric.unit)}</span> : null}
        </div>
        {cols.length > 0 && rows.length > 0 ? (
          <DataTable columns={cols} rows={rows} />
        ) : (
          <div className="wb-rc-note">{type === 'data_chart' ? '这次没有可展示的图表数据。' : '这次没有查到数据行。'}</div>
        )}
        <div className="wb-rc-meta-line">
          {rows.length > 0 && <span>共 {rows.length} 行</span>}
          {period && <span>期间：{String(period)}</span>}
          {dataTime && <span>数据时间：{String(dataTime)}</span>}
          {ds.length > 0 && <span>来源数据集：{ds.join('、')}</span>}
        </div>
      </>
    )
  } else if (type === 'doc') {
    const draft = card?.draft && typeof card.draft === 'object' ? card.draft : {}
    const rawUrl = String(draft.url || (draft.file_id ? `/api/files/${draft.file_id}/download` : ''))
    const url = rawUrl.startsWith('/api/') ? `${APP_BASE}${rawUrl}` : rawUrl
    const name = String(draft.name || `${card?.title || '草稿'}`)
    body = (
      <>
        <div className="wb-rc-head">
          <Tag color="purple">文档草稿</Tag>
          <span className="wb-rc-title">{String(card?.title || name)}</span>
        </div>
        <div className="wb-rc-file">
          <FileTextOutlined />
          <span className="wb-rc-file-name" title={name}>
            {name}
          </span>
          <span className="wb-rc-meta">{fmtSize(Number(draft.size || 0))}</span>
          {url && (
            <>
              <Button
                size="small"
                type="link"
                icon={<ExportOutlined />}
                onClick={() => void officeFileApi.open(url).catch((e: any) => message.error(e?.message || '打开失败'))}
              >
                新窗口查看
              </Button>
              <Button
                size="small"
                type="link"
                icon={<DownloadOutlined />}
                data-testid="wb-doc-download"
                onClick={() =>
                  void officeFileApi
                    .download(url, name)
                    .catch((e: any) => message.error(e?.message || '下载失败'))
                }
              >
                下载
              </Button>
            </>
          )}
        </div>
        {!url && <div className="wb-rc-note">没有拿到草稿文件链接。</div>}
      </>
    )
  } else if (type === 'task') {
    const items: any[] = Array.isArray(card?.items) ? card.items : []
    const draftId = card?.draft_id
    body = (
      <>
        <div className="wb-rc-head">
          <Tag color="blue">待办</Tag>
          <span className="wb-rc-title">{String(card?.title || '待办')}</span>
          {draftId !== undefined && draftId !== null && <Tag color="gold">待确认任务草稿</Tag>}
        </div>
        {items.length > 0 && (
          <ul className="wb-rc-tasklist">
            {items.slice(0, 8).map((it: any, i: number) => (
              <li key={it?.id ?? i}>
                <span className="wb-rc-task-title">{it?.title || `任务 ${it?.id ?? ''}`}</span>
                {it?.due_at && <span className="wb-rc-meta"> 截止 {formatDue(it.due_at)}</span>}
                {it?.overdue && <Tag color="red">已逾期</Tag>}
                {it?.status && !it?.overdue && <Tag>{String(it.status)}</Tag>}
              </li>
            ))}
          </ul>
        )}
        {items.length > 8 && <div className="wb-rc-note">还有 {items.length - 8} 条，去「我的待办」查看</div>}
        {draftId !== undefined && draftId !== null && (
          <div className="wb-rc-actions">
            {onLocateTaskDraft && (
              <Button
                size="small"
                onClick={() => onLocateTaskDraft(draftId)}
                data-testid="wb-locate-task-draft"
              >
                定位到确认条
              </Button>
            )}
            <span className="wb-rc-note">确认后才会真正派发；原话下方有确认条。</span>
          </div>
        )}
      </>
    )
  } else if (type === 'confirm') {
    const draftId = card?.draft_id
    const title =
      card?.title || ACTION_NAME[String(card?.action_id || '')] || card?.action_id || '待确认动作'
    body = (
      <>
        <div className="wb-rc-head">
          <Tag color="gold">待确认</Tag>
          <span className="wb-rc-title">{String(title)}</span>
          {card?.risk_level && <Tag color="orange">风险 {String(card.risk_level)}</Tag>}
          {card?.need_second_confirm && <Tag color="red">需二次确认</Tag>}
        </div>
        {card?.transfer_amount !== undefined && card?.transfer_amount !== null && card?.transfer_amount !== '' && (
          <div className="wb-rc-kv">
            <span>影响金额</span>
            <b>{String(card.transfer_amount)}</b>
          </div>
        )}
        {card?.reversible === false && (
          <div className="wb-rc-warn">
            不可撤销：{String(card?.reversible_text || '提交后业务系统没有撤回接口')}
          </div>
        )}
        {card?.confirm_hint && <div className="wb-rc-note">{String(card.confirm_hint)}</div>}
        {draftId !== undefined && draftId !== null ? (
          <div className="wb-rc-actions">
            <Button
              type="primary"
              size="small"
              onClick={() => navigate(`/chat/confirm/${draftId}`)}
              data-testid="wb-open-confirm"
            >
              去确认草稿 #{String(draftId)}
            </Button>
            <span className="wb-rc-note">写操作只走业务系统接口，本人确认后才执行。</span>
          </div>
        ) : (
          <div className="wb-rc-note">这张确认卡没有草稿编号，无法提交。</div>
        )}
      </>
    )
  } else if (type === 'error') {
    body = (
      <div className="wb-rc-head">
        <Tag color="red">未完成</Tag>
        <span className="wb-rc-meta">这一轮没有生成可用结果，可以换个说法再试。</span>
      </div>
    )
  } else if (type === 'answer') {
    body = null
  }

  const canRender = type !== 'answer' || cites.length > 0
  if (!canRender) return null

  return (
    <div
      className={`wb-result-card wb-rc-${type}`}
      data-testid="wb-result-card"
      data-card-type={type}
      data-run-id={rid}
      data-message-id={messageId || ''}
    >
      {body}
      {cites.length > 0 && (
        <div className="wb-rc-cites" data-testid="wb-result-citations">
          <div className="wb-rc-cites-title">出处</div>
          {cites.map((c, i) => {
            const seq = Number(c?.seq || i + 1)
            const canOpen = c?.citation_type !== 'metric' && !!rid
            return (
              <div className="wb-rc-cite" key={i} data-testid="wb-cite">
                <span className="wb-rc-cite-seq">[{seq}]</span>
                <div className="wb-rc-cite-main">
                  <div className="wb-rc-cite-title">
                    <span>{String(c?.title || c?.doc_name || '出处')}</span>
                    {c?.version_no ? <span className="wb-rc-meta"> · v{c.version_no}</span> : null}
                    {c?.citation_type === 'metric' && <Tag style={{ marginInlineStart: 6 }}>口径</Tag>}
                    {canOpen && (
                      <Button
                        size="small"
                        type="link"
                        loading={opening === seq}
                        onClick={() => void openCitation(c)}
                        data-testid="wb-cite-open"
                        aria-label={`打开出处 ${seq}`}
                      >
                        打开原文
                      </Button>
                    )}
                  </div>
                  {c?.snippet && (
                    <div className="wb-rc-cite-snip">{String(c.snippet).slice(0, 220)}</div>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      )}
      <DocReader cite={cite} onClose={() => setCite(null)} />
    </div>
  )
}
