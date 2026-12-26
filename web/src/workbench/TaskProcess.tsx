import { useEffect, useState } from 'react'
import { Button, Spin, Timeline, Typography } from 'antd'
import { DownOutlined, HistoryOutlined, RightOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { chatApi, type ApiTaskEvent } from './chatApi'
import type { Task } from './model'
import { sectionOf } from '../components/agent/citations'

/** 事件动作 → 人话（接单/拒接/打回后端都记成 note，真实动作在 payload.action） */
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
  waiting: '已回执',
  closed: '已关闭',
  cancelled: '已撤回',
}

const eventLabel = (e: ApiTaskEvent) => {
  const real = String(e.payload?.action || '')
  if (real && ACTION_LABEL[real]) return ACTION_LABEL[real]
  return ACTION_LABEL[e.action] || e.action
}

const fmt = (iso?: string) => (iso ? dayjs(iso).format('MM-DD HH:mm') : '')
const clip = (text: string, n = 40) => `${text.slice(0, n)}${text.length > n ? '…' : ''}`

/** 改期显示「旧期限 → 新期限」，其余事件显示事件里的关键文字 */
const eventDetail = (e: ApiTaskEvent): string => {
  const p = (e.payload ?? {}) as Record<string, any>
  if (e.action === 'reassign') {
    const oldDue = p.old_due ? fmt(String(p.old_due)) : ''
    const newDue = p.new_due ? fmt(String(p.new_due)) : ''
    if (newDue) return `${oldDue || '未定'} → ${newDue}`
  }
  return e.content ? clip(e.content) : ''
}

/**
 * 任务「过程」折叠区：识别依据 → 查了什么 → 为什么这么建议 → 谁改过。
 * 事件走 GET /api/chat/tasks/{id} 的 events（后端按时间升序返回）；知识库来源取 advice.sources。
 */
export default function TaskProcess({ task, defaultOpen = false }: { task: Task; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen)
  const [events, setEvents] = useState<ApiTaskEvent[] | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    setOpen(defaultOpen)
    setEvents(null)
    setLoaded(false)
    setErr('')
  }, [task.id, defaultOpen])

  const load = async () => {
    if (loaded || loading || !task.taskId) return
    setLoading(true)
    try {
      const d = await chatApi.taskDetail(task.taskId)
      setEvents(Array.isArray(d.events) ? d.events : [])
      setLoaded(true)
    } catch (e: any) {
      setErr(e?.message || '过程加载失败')
      setLoaded(true)
    } finally {
      setLoading(false)
    }
  }

  const toggle = () => {
    const next = !open
    setOpen(next)
    if (next) void load()
  }

  const sources = task.adviceSources ?? []
  const ordered = events ?? []

  const renderEvent = (e: ApiTaskEvent) => {
    const label = eventLabel(e)
    const detail = eventDetail(e)
    return (
      <div key={e.id} className="wb-process-event">
        <span className="wb-process-event-dot" />
        <span className="wb-process-event-who">{e.actor_name || e.actor_login || '系统'}</span>
        <span>{label}</span>
        {detail && detail !== label && <span className="kb-hint">{detail}</span>}
        {e.from_status && e.to_status && e.from_status !== e.to_status && (
          <span className="kb-hint">
            {STATUS_ZH[e.from_status] || e.from_status} → {STATUS_ZH[e.to_status] || e.to_status}
          </span>
        )}
        <span className="wb-process-event-time">{fmt(e.created_at)}</span>
      </div>
    )
  }

  const items = [
    {
      color: 'blue',
      children: (
        <div className="wb-process-sec">
          <div className="wb-process-k">识别依据</div>
          <div className="wb-process-v">
            原话：{task.source || task.basis || '—'}
            {task.basis && task.source ? `（依据片段：${task.basis}）` : ''}
          </div>
        </div>
      ),
    },
    {
      color: 'gray',
      children: (
        <div className="wb-process-sec">
          <div className="wb-process-k">查了什么</div>
          <div className="wb-process-v">
            {sources.length
              ? sources.map((s) => `${s.doc_name}${sectionOf(s.heading_path) ? ` · ${sectionOf(s.heading_path)}` : ''}`).join('；')
              : '没有调用知识库/工具'}
          </div>
        </div>
      ),
    },
    {
      color: 'green',
      children: (
        <div className="wb-process-sec">
          <div className="wb-process-k">为什么这么建议</div>
          <div className="wb-process-v" style={{ whiteSpace: 'pre-line' }}>
            {task.advice || '暂无执行建议'}
          </div>
        </div>
      ),
    },
    {
      color: 'orange',
      children: (
        <div className="wb-process-sec">
          <div className="wb-process-k">谁改过</div>
          {loading && <Spin size="small" />}
          {!loading && err && <Typography.Text type="danger">{err}</Typography.Text>}
          {!loading && !err && ordered.length === 0 && <div className="wb-process-v">暂无过程</div>}
          {!loading && !err && ordered.map(renderEvent)}
        </div>
      ),
    },
  ]

  return (
    <div className="wb-process">
      <Button
        size="small"
        type="text"
        icon={<HistoryOutlined />}
        onClick={toggle}
        aria-label="过程"
        className="wb-process-toggle"
      >
        过程 {open ? <DownOutlined /> : <RightOutlined />}
      </Button>
      {open && <Timeline className="wb-process-timeline" items={items} />}
    </div>
  )
}
