import { useEffect, useMemo, useState } from 'react'
import { Link, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { Alert, Avatar, Dropdown, Layout, Menu, Typography } from 'antd'
import {
  AlertOutlined,
  AppstoreOutlined,
  BookOutlined,
  CloudServerOutlined,
  ClusterOutlined,
  DatabaseOutlined,
  DesktopOutlined,
  LogoutOutlined,
  MessageOutlined,
  RobotOutlined,
  SettingOutlined,
  SlidersOutlined,
  TeamOutlined,
  ThunderboltOutlined,
  UserOutlined,
} from '@ant-design/icons'
import { useAuth } from '../store/auth'
import { uiPrefs } from '../components/ui/prefs'
import { useSite } from '../store/site'

const { Sider, Content } = Layout
const { Text } = Typography

/**
 * 菜单分三组（2026-12-03）：业务 / 我的 / 管理。
 * 「管理」组只对 admin 渲染 —— 系统配置、数据库连接这些普通员工看不见。
 * 页面藏起来只是第一道；后端每个写接口另有权限码闸口（见 rbac_config）。
 */
const BIZ = [
  { key: '/home', icon: <AppstoreOutlined />, label: '概览' },
  { key: '/chat', icon: <MessageOutlined />, label: '智能体' },
  { key: '/screen', icon: <DesktopOutlined />, label: '大屏问数' },
  { key: '/skills', icon: <ThunderboltOutlined />, label: '技能' },
  { key: '/kb', icon: <BookOutlined />, label: '知识库' },
  { key: '/alerts', icon: <AlertOutlined />, label: '工作流' },
]

const MINE = [
  { key: '/me/settings', icon: <SlidersOutlined />, label: '我的设置' },
  { key: '/me/skills', icon: <ThunderboltOutlined />, label: '我的技能' },
  { key: '/me/kb', icon: <BookOutlined />, label: '我的资料库' },
]

const ADMIN = [
  { key: '/admin/ask', icon: <ClusterOutlined />, label: '问数配置' },
  { key: '/admin/agent', icon: <RobotOutlined />, label: '智能体配置' },
  { key: '/admin/db', icon: <DatabaseOutlined />, label: '数据库连接' },
  { key: '/admin/users', icon: <TeamOutlined />, label: '账号与权限' },
  { key: '/admin/system', icon: <SettingOutlined />, label: '系统配置' },
]

const ALL = [...BIZ, ...MINE, ...ADMIN]

const menuItem = (n: { key: string; icon: React.ReactNode; label: string }) => ({
  key: n.key,
  icon: n.icon,
  label: <Link to={n.key}>{n.label}</Link>,
})

export default function MainLayout() {
  const { user, roles, logout } = useAuth()
  const { status } = useSite()
  const navigate = useNavigate()
  const location = useLocation()
  const [prefs, setPrefs] = useState(() => uiPrefs())

  useEffect(() => {
    const onPrefs = () => setPrefs(uiPrefs())
    window.addEventListener('kb-ui-prefs', onPrefs)
    return () => window.removeEventListener('kb-ui-prefs', onPrefs)
  }, [])

  const dark = prefs.sider === 'dark'
  const isAdmin = roles.includes('admin')

  const selectedKey = useMemo(() => {
    const hit = ALL.find(
      (n) => location.pathname === n.key || location.pathname.startsWith(n.key + '/')
    )
    return hit?.key ?? '/home'
  }, [location.pathname])

  const menuItems = useMemo(() => {
    const out: any[] = BIZ.map(menuItem)
    out.push({ type: 'group', label: '我的', children: MINE.map(menuItem) })
    if (isAdmin) out.push({ type: 'group', label: '管理', children: ADMIN.map(menuItem) })
    return out
  }, [isAdmin])

  return (
    <Layout style={{ minHeight: '100vh' }}>
      <Sider
        width={220}
        theme={dark ? 'dark' : 'light'}
        style={{
          position: 'fixed',
          left: 0,
          top: 0,
          bottom: 0,
          height: '100vh',
          background: dark ? '#001529' : '#fff',
          borderRight: dark ? undefined : '1px solid #f0f0f0',
        }}
      >
        <div style={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
          <div className="kb-logo" style={dark ? undefined : { background: '#fff', color: '#1677ff' }}>
            <ClusterOutlined style={{ fontSize: 18 }} />
            <span style={{ marginLeft: 8 }}>秘书智能体</span>
          </div>
          <Menu
            theme={dark ? 'dark' : 'light'}
            mode="inline"
            selectedKeys={[selectedKey]}
            items={menuItems}
            style={{ borderInlineEnd: 0 }}
          />
          <div
            style={{
              marginTop: 'auto',
              padding: 12,
              borderTop: `1px solid ${dark ? 'rgba(255,255,255,.12)' : '#f0f0f0'}`,
            }}
          >
            <Dropdown
              menu={{
                items: [
                  {
                    key: 'logout',
                    icon: <LogoutOutlined />,
                    label: '退出登录',
                    onClick: () => {
                      logout()
                      navigate('/login')
                    },
                  },
                ],
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer' }}>
                <Avatar size="small" icon={<UserOutlined />} />
                <Text
                  style={{ color: dark ? 'rgba(255,255,255,.85)' : undefined, fontSize: 13 }}
                  ellipsis
                >
                  {user?.display_name || user?.username}
                </Text>
              </div>
            </Dropdown>
          </div>
        </div>
      </Sider>

      <Layout style={{ marginLeft: 220 }}>
        <Content style={{ padding: 16, minHeight: '100vh', fontSize: prefs.font }}>
          {/* UI-004：业务配置为空的现场，先说清「还没配」，不显示任何现场内容 */}
          {status?.business_empty && (
            <Alert
              type="warning"
              showIcon
              style={{ marginBottom: 12 }}
              message="该现场尚未配置"
              description="这个库还没有写入业务配置。请先到「现场配置」或「提示词 / 知识库」把本现场的内容配进去。"
            />
          )}
          <Outlet />
        </Content>
      </Layout>
    </Layout>
  )
}
