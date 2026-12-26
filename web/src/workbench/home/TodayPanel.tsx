import { Link } from 'react-router-dom'
import { Skeleton } from 'antd'
import {
  CheckSquareOutlined,
  EditOutlined,
  FileTextOutlined,
  ReloadOutlined,
  RightOutlined,
  WarningOutlined,
} from '@ant-design/icons'
import dayjs from 'dayjs'
import { formatDue } from '../chatApi'
import type { HomeCounts, HomeTodo } from './todayApi'

const ACTION_TITLE: Record<string, string> = {
  'budget.adjustment.submit': '预算调剂',
  'workorder.update': '修改工单状态',
}

const SOURCE_FALLBACK: Record<string, string> = {
  action: 'AI 助手',
  task: 'AI 助手',
  chat: '会话',
  alert: '预警',
  manual: '手工',
}

const MAX_SHOWN = 8

const createdLabel = (iso?: string | null) => {
  if (!iso) return ''
  const d = dayjs(iso)
  if (!d.isValid()) return ''
  return d.isSame(dayjs(), 'day') ? d.format('HH:mm') : d.format('MM-DD HH:mm')
}

/** 首页「今日待办」台账（UI-01a）：完全按 /api/office/home 的 todo/counts 渲染，不写样稿假数据。 */
export default function TodayPanel({
  todo,
  counts,
  loading,
  err,
  convName,
  ownerName,
  onRetry,
  onAsk,
}: {
  todo: HomeTodo[]
  counts: HomeCounts | null
  loading: boolean
  err: string
  convName: (id: number | null | undefined) => string
  ownerName?: string
  onRetry: () => void
  onAsk: () => void
}) {
  const total = counts ? counts.pending_confirm + counts.todo_today : 0
  const shown = todo.slice(0, MAX_SHOWN)

  const titleOf = (it: HomeTodo) => {
    if (it.kind === 'action_draft') {
      return it.title || ACTION_TITLE[it.action_id || ''] || it.action_id || '待你确认的动作'
    }
    return it.title || '（无标题）'
  }

  const sourceOf = (it: HomeTodo) => {
    if (it.kind === 'action_draft') return 'AI 助手'
    const cn = convName(it.conversation_id)
    if (cn) return cn
    return SOURCE_FALLBACK[it.source_kind || it.source || ''] || 'AI 助手'
  }

  const metaOf = (it: HomeTodo) => {
    const parts: string[] = []
    if (it.kind === 'task') parts.push('任务')
    else if (it.kind === 'action_draft') parts.push('动作草稿')
    else if (it.kind === 'draft') parts.push('任务草稿')
    parts.push(sourceOf(it))
    if (it.kind === 'action_draft') {
      const a = ACTION_TITLE[it.action_id || '']
      if (a && !titleOf(it).includes(a)) parts.push(a)
    } else {
      const owner = it.owner_name || (it.kind === 'task' ? ownerName : '')
      if (owner) parts.push(`负责人 ${owner}`)
    }
    return parts.join(' · ')
  }

  const timeOf = (it: HomeTodo) => {
    if (it.kind === 'task' && it.due_at) {
      return { lab: '截止', val: formatDue(it.due_at), overdue: !!it.overdue }
    }
    if (it.kind === 'task') return { lab: '截止', val: '未设置', overdue: false }
    return { lab: '收到', val: createdLabel(it.created_at) || '—', overdue: false }
  }

  const toneOf = (it: HomeTodo) => {
    if (it.kind === 'task' && it.overdue) return { cls: 'danger', text: overdueText(it) }
    if (it.kind === 'action_draft') return { cls: 'amber', text: '待你确认' }
    if (it.kind === 'draft') return { cls: 'amber', text: '待确认' }
    if (it.kind === 'task') {
      return { cls: 'line', text: String(it.status || '') === 'doing' ? '跟进中' : '待办' }
    }
    return { cls: 'line', text: '待处理' }
  }

  const overdueText = (it: HomeTodo) => {
    if (!it.due_at) return '已逾期'
    const days = dayjs().startOf('day').diff(dayjs(it.due_at).startOf('day'), 'day')
    return days > 0 ? `已逾期 ${days} 天` : '已逾期'
  }

  const hrefOf = (it: HomeTodo) => {
    if (it.kind === 'action_draft') return `/chat/confirm/${it.draft_id ?? it.id}`
    if (it.kind === 'draft') {
      if (it.conversation_id != null && it.message_id != null) {
        return `/chat?conv=${it.conversation_id}&msg=${it.message_id}&draft=${it.draft_id ?? it.id}`
      }
      return it.href || '/chat'
    }
    // UI-03：任务行进独立任务页；草稿/动作草稿仍走原有跳转
    if (it.kind === 'task') return `/tasks/${it.id}`
    return it.conversation_id != null
      ? `/chat?conv=${it.conversation_id}&task=${it.id}`
      : `/chat?task=${it.id}`
  }

  const iconOf = (it: HomeTodo) => {
    if (it.kind === 'action_draft') return <EditOutlined />
    if (it.kind === 'draft') return <FileTextOutlined />
    return <CheckSquareOutlined />
  }

  const iconTone = (it: HomeTodo) => {
    if (it.kind === 'task' && it.overdue) return ' danger'
    if (it.kind === 'action_draft' || it.kind === 'draft') return ' amber'
    return ''
  }

  return (
    <section className="home-todo" data-testid="today-panel" aria-label="今日待办">
      <div className="todo-head">
        <h2>今日待办</h2>
        {counts && (
          <span className="todo-count" data-testid="today-total">
            {total}
          </span>
        )}
        <Link className="btn-link" to="/assistant">
          全部任务与事项 <RightOutlined />
        </Link>
      </div>

      {loading && !counts ? (
        <div className="ledger">
          <div className="ledger-skeleton" data-testid="today-loading">
            <Skeleton active paragraph={{ rows: 2 }} title={false} />
            <Skeleton active paragraph={{ rows: 2 }} title={false} />
          </div>
        </div>
      ) : err && !counts ? (
        <div className="ledger">
          <div className="callout danger ledger-error" role="alert" data-testid="today-error">
            <WarningOutlined />
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontWeight: 600 }}>待办加载失败</div>
              <div>{err}</div>
            </div>
            <button type="button" className="btn btn-secondary btn-sm retry" onClick={onRetry}>
              <ReloadOutlined /> 重试
            </button>
          </div>
        </div>
      ) : shown.length === 0 ? (
        <div className="ledger">
          <div className="empty" data-testid="today-empty">
            <div className="empty-mark">
              <CheckSquareOutlined />
            </div>
            <h3>今天没有待办</h3>
            <p>有新的工单、回执或提醒，会出现在这里。</p>
            <div className="empty-actions">
              <button type="button" className="btn btn-secondary" onClick={onAsk}>
                和 AI 助手说件事
              </button>
            </div>
          </div>
        </div>
      ) : (
        <div className="ledger">
          {shown.map((it) => {
            const t = timeOf(it)
            const tag = toneOf(it)
            return (
              <Link
                className={`ledger-row${it.overdue ? ' is-overdue' : ''}`}
                key={`${it.kind}-${it.id}`}
                to={hrefOf(it)}
                data-testid="todo-item"
                data-kind={it.kind}
                data-id={it.id}
                data-overdue={it.overdue ? '1' : '0'}
              >
                <div className="ledger-time">
                  <span className="lt-lab">{t.lab}</span>
                  <span className={`lt-val${t.overdue ? ' overdue' : ''}`}>{t.val}</span>
                </div>
                <div className={`ledger-ico${iconTone(it)}`}>{iconOf(it)}</div>
                <div className="ledger-body">
                  <div className="ledger-title">{titleOf(it)}</div>
                  <div className="ledger-meta">{metaOf(it)}</div>
                </div>
                <span className={`tag ${tag.cls}`}>{tag.text}</span>
                <RightOutlined className="chev" />
              </Link>
            )
          })}
          {err && (
            <div className="ledger-refresh-err" data-testid="today-refresh-err">
              刷新失败：{err}
              <button type="button" className="btn-link" onClick={onRetry}>
                重试
              </button>
            </div>
          )}
          <div className="ledger-foot">
            <span>共 {total} 件事，都记在「AI 助手」里，点进哪件就从哪件继续。</span>
            <Link className="btn-link" to="/chat?tab=notice">
              看看通知 <RightOutlined />
            </Link>
          </div>
        </div>
      )}
    </section>
  )
}
