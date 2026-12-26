import { useCallback, useEffect, useState } from 'react'
import { Link, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { Alert, Dropdown } from 'antd'
import type { MenuProps } from 'antd'
import {
  BellOutlined,
  BookOutlined,
  BulbOutlined,
  CommentOutlined,
  DownOutlined,
  LogoutOutlined,
  SettingOutlined,
  SlidersOutlined,
} from '@ant-design/icons'
import { useAuth } from '../store/auth'
import { useSite } from '../store/site'
import ErrorBoundary from '../components/ui/ErrorBoundary'
import { agentHttp, getToken } from '../api/client'
import { ORG_NAME } from '../theme/tokens'

// 旧后端没有未读接口：本页生命周期内失败一次后就不再打，避免每次路由变化都留下 404 噪音。
let unreadUnavailable = false

/**
 * 三入口平台壳（2026-12-25 重构）：
 *   首页（含 AI 助手）/ 对话 / 工作台（仅管理员）
 * 不再有控制台侧栏和老导航分组；旧页面收进工作台，原地址仍可直达。
 */
export default function AppShell() {
  const { user, roles, logout } = useAuth()
  const { status } = useSite()
  const navigate = useNavigate()
  const location = useLocation()
  const isAdmin = roles.includes('admin')
  const [unread, setUnread] = useState(0)

  const loadUnread = useCallback(async () => {
    if (!getToken() || unreadUnavailable) return
    try {
      // 旧后端可能没有 /api/office/notifications/unread-count：404/失败一律静默，不显示徽标
      const r = await agentHttp.get<any, any>('/api/office/notifications/unread-count')
      const n = Number(r?.unread ?? r?.count ?? r?.unread_count ?? 0)
      setUnread(Number.isFinite(n) && n > 0 ? Math.floor(n) : 0)
    } catch {
      unreadUnavailable = true
      setUnread(0)
    }
  }, [])

  useEffect(() => {
    void loadUnread()
    const t = window.setInterval(() => {
      if (!document.hidden) void loadUnread()
    }, 30000)
    return () => window.clearInterval(t)
  }, [loadUnread, location.pathname])

  useEffect(() => {
    const refresh = () => {
      void loadUnread()
    }
    window.addEventListener('kb-unread-changed', refresh)
    return () => window.removeEventListener('kb-unread-changed', refresh)
  }, [loadUnread])

  const pathname = location.pathname
  const fill = pathname === '/assistant' || pathname.startsWith('/chat')
  // 首页 / AI 助手 / 对话 / 新工作台 / 占位个人页自带版心；旧页面继续沿用 console-content 的 18/24 边距
  const bare =
    pathname === '/' ||
    fill ||
    pathname.startsWith('/workbench') ||
    pathname.startsWith('/me/memory') ||
    pathname.startsWith('/me/feedback') ||
    pathname.startsWith('/tasks/') ||
    pathname.startsWith('/cases/') ||
    pathname === '/secretary'
  const onHome = pathname === '/' || pathname === '/assistant'
  const onChat = pathname === '/chat' || pathname.startsWith('/chat/')
  const onWorkbench = pathname.startsWith('/workbench') || pathname.startsWith('/admin')

  const platformMenuItems: NonNullable<MenuProps['items']> = isAdmin
    ? [{ type: 'divider' }, { key: '/admin/db', icon: <SettingOutlined />, label: '平台设置' }]
    : []
  const menuItems: MenuProps['items'] = [
    { key: '/me/settings', icon: <SlidersOutlined />, label: '我的设置' },
    { key: '/me/memory', icon: <BulbOutlined />, label: '我的记忆' },
    { key: '/me/feedback', icon: <CommentOutlined />, label: '我的反馈' },
    { key: '/me/kb', icon: <BookOutlined />, label: '我的资料库' },
    ...platformMenuItems,
    { type: 'divider' },
    { key: 'logout', icon: <LogoutOutlined />, label: '退出登录' },
  ]

  const name = user?.display_name || user?.username || ''
  const initial = name.trim().slice(0, 1) || '我'
  const unreadLabel = unread > 0 ? `通知，${unread} 条未读` : '通知'

  const content = (
    <ErrorBoundary key={pathname}>
      <Outlet />
    </ErrorBoundary>
  )

  return (
    <div className="app-shell" data-testid="app-shell" data-variant="focus">
      <header className="topbar office-topbar">
        <Link to="/" className="brand office-brand" aria-label="AI 办公平台 首页">
          <span className="brand-mark">秘</span>
          <span className="brand-name">AI 办公平台</span>
          <span className="brand-sep" />
          <span className="brand-org">{ORG_NAME}</span>
        </Link>
        <nav className="nav" aria-label="主导航">
          <Link
            to="/"
            className={`office-home-link${onHome ? ' active' : ''}`}
            aria-current={onHome ? 'page' : undefined}
          >
            首页
          </Link>
          <Link
            to="/chat"
            className={`office-chat-link${onChat ? ' active' : ''}`}
            aria-current={onChat ? 'page' : undefined}
          >
            对话
          </Link>
          {isAdmin && (
            <Link
              to="/workbench"
              className={`office-workbench-link${onWorkbench ? ' active' : ''}`}
              aria-current={onWorkbench ? 'page' : undefined}
            >
              工作台
            </Link>
          )}
        </nav>
        <div className="topbar-right">
          <button
            type="button"
            className="bell office-remind"
            aria-label={unreadLabel}
            onClick={() => navigate('/chat?tab=notice')}
          >
            <BellOutlined />
            {unread > 0 && (
              <span className="badge-count" data-testid="unread-badge">
                {unread > 99 ? '99+' : unread}
              </span>
            )}
          </button>
          <Dropdown
            trigger={['click']}
            menu={{
              items: menuItems,
              onClick: ({ key }) => {
                if (key === 'logout') {
                  logout()
                  navigate('/login')
                } else {
                  navigate(key)
                }
              },
            }}
          >
            <div className="user-chip office-user" role="button" tabIndex={0} aria-label="账号菜单">
              <span className="avatar user">{initial}</span>
              <span className="name">{name}</span>
              <DownOutlined />
            </div>
          </Dropdown>
        </div>
      </header>

      <div className={`app-body focus${fill ? ' fill' : ''}`}>
        <main className={`focus-main${fill ? ' fill' : ''}`}>
          {bare ? (
            content
          ) : (
            <div className="console-content">
              {status?.business_empty && (
                <Alert
                  type="warning"
                  showIcon
                  style={{ marginBottom: 12 }}
                  message="该现场尚未配置"
                  description="这个库还没有写入业务配置。请先到「工作台」里把随州接入配置好。"
                />
              )}
              {content}
            </div>
          )}
        </main>
      </div>
    </div>
  )
}
