import { useCallback, useEffect, useState } from 'react'
import { Link, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { Avatar, Dropdown, Tooltip } from 'antd'
import {
  AppstoreOutlined,
  BellOutlined,
  BulbOutlined,
  ClockCircleOutlined,
  ClusterOutlined,
  LogoutOutlined,
  RobotOutlined,
  SlidersOutlined,
  SwapOutlined,
  UserOutlined,
} from '@ant-design/icons'
import { useAuth } from '../store/auth'
import ErrorBoundary from '../components/ui/ErrorBoundary'
import { chatApi } from '../workbench/chatApi'
import { agentHttp, getToken } from '../api/client'

/**
 * AI 办公平台顶栏外壳（FND-02）：
 * 首页 `/`、会话 `/chat`、确认子页 `/chat/confirm/:draftId`、我的记忆 `/me/memory`、`/secretary` 共用。
 * 顶部 56px 栏、无 220px 左侧栏；工作台/管理后台仍用 MainLayout。
 */
export default function OfficeShell() {
  const { user, roles, logout } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const isAdmin = roles.includes('admin')
  const [unread, setUnread] = useState(0)
  const [alerts, setAlerts] = useState(0)

  const loadBadges = useCallback(async () => {
    if (!getToken()) return
    try {
      const r = await chatApi.list()
      const n = (r.items ?? []).reduce((sum, c) => sum + Number(c.unread ?? 0), 0)
      setUnread(n)
    } catch {
      /* 顶栏计数拉不到不报错、不影响页面 */
    }
    if (isAdmin) {
      try {
        const a = await agentHttp.get<any, { total?: number }>('/api/actions/alerts', {
          params: { limit: 1 },
        })
        setAlerts(Number(a?.total ?? 0))
      } catch {
        /* 同上 */
      }
    } else {
      setAlerts(0)
    }
  }, [isAdmin])

  useEffect(() => {
    void loadBadges()
    const t = window.setInterval(() => {
      if (!document.hidden) void loadBadges()
    }, 30000)
    return () => window.clearInterval(t)
  }, [loadBadges])

  const isHome = location.pathname === '/'
  const fill = location.pathname === '/chat' || location.pathname.startsWith('/chat/confirm/')
  const remindTotal = unread + alerts

  const menuItems = [
    { key: '/me/settings', icon: <SlidersOutlined />, label: '我的设置' },
    { key: '/me/memory', icon: <BulbOutlined />, label: '我的记忆' },
    { key: '/actions', icon: <SwapOutlined />, label: '业务动作' },
    { key: '/rules', icon: <ClockCircleOutlined />, label: '周期任务' },
    { key: '/home', icon: <AppstoreOutlined />, label: '工作台' },
    { type: 'divider' as const },
    { key: 'logout', icon: <LogoutOutlined />, label: '退出登录' },
  ]

  return (
    <div className="office-shell">
      <header className="office-topbar">
        <Link to="/" className="office-brand" aria-label="AI 办公平台 首页">
          <ClusterOutlined className="office-brand-icon" />
          <span className="office-brand-name">AI 办公平台</span>
          <span className="office-brand-sub">随州供电 · 内网</span>
        </Link>
        {!isHome && (
          <Link to="/" className="office-home-link" aria-label="返回首页">
            ← 首页
          </Link>
        )}
        <div className="office-topbar-right">
          <Tooltip title={remindTotal > 0 ? '有新的提醒' : '没有新提醒'}>
            <button
              type="button"
              className="office-remind"
              aria-label="提醒"
              onClick={() => navigate(unread > 0 ? '/chat' : alerts > 0 ? '/actions?tab=unreconciled' : '/chat')}
            >
              <BellOutlined />
              <span>{remindTotal > 0 ? `${remindTotal} 条提醒` : '没有新提醒'}</span>
            </button>
          </Tooltip>
          <Link to="/secretary" className="office-secretary-link">
            <RobotOutlined />
            <span>我的秘书</span>
          </Link>
          <Link to="/home" className="office-workbench-link">
            <AppstoreOutlined />
            <span>工作台</span>
          </Link>
          <Dropdown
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
            <div className="office-user" role="button" aria-label="账号菜单">
              <Avatar size="small" icon={<UserOutlined />} />
              <span className="office-user-name">{user?.display_name || user?.username}</span>
            </div>
          </Dropdown>
        </div>
      </header>
      <main className={`office-body${fill ? ' fill' : ''}`}>
        <ErrorBoundary key={location.pathname}>
          <Outlet />
        </ErrorBoundary>
      </main>
    </div>
  )
}
