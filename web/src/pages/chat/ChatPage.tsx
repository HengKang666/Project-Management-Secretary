import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, Navigate, useLocation, useNavigationType, useSearchParams } from 'react-router-dom'
import { EditOutlined } from '@ant-design/icons'
import LegacyWorkbench from '../../workbench/LegacyWorkbench'
import SecretaryNotice from '../secretary/SecretaryNotice'
import { notificationsApi } from '../../api/office/notifications'

/**
 * /chat · 对话（2026-12-25 重构）
 *  - 同事与群聊：复用旧 Workbench 的 collab 分支（秘书 DM 隐藏；消息识别任务，任务进首页待办）。
 *  - 我的秘书（通知）：复用通知页（收件 / 我发出的 / 写通知）。
 *  - 旧深链 ?conv/?msg/?task/?draft 仍交给 legacy 分支；旧首页入口 ?q/?file_ids 转到 /assistant。
 */
export default function ChatPage() {
  const [sp] = useSearchParams()
  const location = useLocation()
  const navType = useNavigationType()
  const tabParam = sp.get('tab') || sp.get('view')
  const notice = tabParam === 'notice'
  const hasLegacy = ['conv', 'msg', 'task', 'draft'].some((k) => sp.has(k))
  const [legacyMode, setLegacyMode] = useState(hasLegacy)
  const navKeyRef = useRef('')
  const [noticeSignal, setNoticeSignal] = useState(0)
  const [unread, setUnread] = useState(0)

  // 旧 Workbench 处理完深链参数后会以 replace 清掉它们；用导航类型区分「清参数」和「用户显式回 /chat」
  useEffect(() => {
    if (navKeyRef.current === location.key) return
    navKeyRef.current = location.key
    if (hasLegacy) {
      setLegacyMode(true)
      return
    }
    if (tabParam === 'notice' || tabParam === 'collab' || tabParam === 'chat') {
      setLegacyMode(false)
      return
    }
    if (navType === 'PUSH' || navType === 'POP') setLegacyMode(false)
  }, [location.key, hasLegacy, tabParam, navType])

  const loadUnread = useCallback(async () => {
    try {
      const r = await notificationsApi.unreadCount()
      setUnread(Number(r?.unread || 0))
    } catch {
      setUnread(0)
    }
  }, [])
  useEffect(() => {
    void loadUnread()
    const onChanged = () => void loadUnread()
    window.addEventListener('kb-unread-changed', onChanged)
    return () => window.removeEventListener('kb-unread-changed', onChanged)
  }, [loadUnread])

  const legacy = hasLegacy || legacyMode
  const q = sp.get('q')
  const fileIds = sp.get('file_ids')

  if (legacy) {
    return (
      <div className="chat-page chat-page-legacy" data-testid="chat-page">
        <LegacyWorkbench key="legacy" variant="legacy" />
      </div>
    )
  }

  // 旧 /chat?q=（首页旧链接、旧 e2e）= AI 助手入口；空 q 也进入 AI 助手
  if (!notice && (q !== null || fileIds !== null)) {
    const next = new URLSearchParams()
    if (q) next.set('q', q)
    if (fileIds) next.set('file_ids', fileIds)
    const qs = next.toString()
    return <Navigate to={`/assistant${qs ? `?${qs}` : ''}`} replace />
  }

  return (
    <div className="chat-page" data-testid="chat-page">
      <div className="chat-page-head">
        <div>
          <h1>对话</h1>
          <p>和同事、群聊沟通。消息里识别到的任务会进入首页待办；要查数、办事，请回首页找 AI 助手。</p>
        </div>
        <span className="chat-page-tag">只识别任务，不代替 AI 助手</span>
      </div>
      <div className="chat-page-tabs" role="tablist" aria-label="对话类型">
        <Link to="/chat" className={`chat-tab${!notice ? ' active' : ''}`} data-testid="chat-tab-im">
          同事与群聊
        </Link>
        <Link
          to="/chat?tab=notice"
          className={`chat-tab${notice ? ' active' : ''}`}
          data-testid="chat-tab-notice"
        >
          我的秘书 <span className="chat-tab-badge">通知</span>
          {unread > 0 && <span className="cnt">{unread > 99 ? '99+' : unread}</span>}
        </Link>
        <div className="chat-page-tab-right">
          {notice && (
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => setNoticeSignal((n) => n + 1)}
              data-testid="notice-compose-btn"
            >
              <EditOutlined /> 写通知 / 下发任务
            </button>
          )}
        </div>
      </div>
      {notice ? (
        <div className="chat-page-notice" data-testid="chat-notice-view">
          <SecretaryNotice composeSignal={noticeSignal} />
        </div>
      ) : (
        <div className="chat-page-im" data-testid="chat-im-view">
          <LegacyWorkbench key="im" variant="collab" />
        </div>
      )}
    </div>
  )
}
