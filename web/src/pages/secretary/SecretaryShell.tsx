import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'

export type SecretaryTab = 'chat' | 'notice' | 'collab'

/** 「我的秘书」页头（设计 §10.2）：标题 + 对话/通知(未读)/协作页签 + 右侧操作。 */
export default function SecretaryShell({
  tab,
  unread = 0,
  right,
}: {
  tab: SecretaryTab
  unread?: number
  right?: ReactNode
}) {
  return (
    <div className="secretary-head">
      <span className="secretary-title">我的秘书</span>
      <nav className="secretary-tabs" aria-label="我的秘书" data-testid="secretary-tabs">
        <Link
          to="/chat?tab=chat"
          className={`secretary-tab${tab === 'chat' ? ' active' : ''}`}
          aria-current={tab === 'chat' ? 'page' : undefined}
          data-testid="secretary-tab-chat"
        >
          对话
        </Link>
        <Link
          to="/chat?tab=notice"
          className={`secretary-tab${tab === 'notice' ? ' active' : ''}`}
          aria-current={tab === 'notice' ? 'page' : undefined}
          data-testid="secretary-tab-notice"
        >
          通知
          {unread > 0 && (
            <span className="cnt" data-testid="secretary-unread-count">
              {unread > 99 ? '99+' : unread}
            </span>
          )}
        </Link>
        <Link
          to="/chat?tab=collab"
          className={`secretary-tab${tab === 'collab' ? ' active' : ''}`}
          aria-current={tab === 'collab' ? 'page' : undefined}
          data-testid="secretary-tab-collab"
        >
          协作
        </Link>
      </nav>
      <div className="secretary-head-right">{right}</div>
    </div>
  )
}
