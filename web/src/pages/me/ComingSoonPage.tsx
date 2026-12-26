import { Link } from 'react-router-dom'

/**
 * 个人页占位（2026-12-25）：我的记忆 / 我的反馈本期只保留入口。
 * 下期再做真实内容；这里只说明去向，不放未完成的表单和列表。
 */
export default function ComingSoonPage({
  title,
  note,
}: {
  title: string
  note: string
}) {
  return (
    <div className="ws-page ws-coming" data-testid="coming-soon">
      <div className="ws-coming-card">
        <div className="ws-coming-ico" aria-hidden>
          {title.slice(-1)}
        </div>
        <h1>{title}</h1>
        <p>{note}</p>
        <p className="ws-coming-note">下期开放。本版先保留入口，不做半成品；你的对话和待办仍在首页与 AI 助手里。</p>
        <Link to="/" className="btn btn-secondary">
          回首页
        </Link>
      </div>
    </div>
  )
}
