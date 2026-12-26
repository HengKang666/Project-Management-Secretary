import { useEffect, useMemo, useState } from 'react'
import { Link, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { Alert, Avatar, Dropdown, Layout, Menu, Typography } from 'antd'
import {
  AlertOutlined,
  ApiOutlined,
  AppstoreOutlined,
  AuditOutlined,
  BookOutlined,
  BranchesOutlined,
  BulbOutlined,
  ClockCircleOutlined,
  CloudServerOutlined,
  ClusterOutlined,
  CommentOutlined,
  DatabaseOutlined,
  DeploymentUnitOutlined,
  DesktopOutlined,
  ExperimentOutlined,
  FileSearchOutlined,
  FundOutlined,
  HomeOutlined,
  LockOutlined,
  LogoutOutlined,
  MessageOutlined,
  PartitionOutlined,
  ReadOutlined,
  RobotOutlined,
  RocketOutlined,
  SafetyOutlined,
  SettingOutlined,
  SlidersOutlined,
  SwapOutlined,
  TableOutlined,
  TeamOutlined,
  ThunderboltOutlined,
  ToolOutlined,
  UserOutlined,
} from '@ant-design/icons'
import { useAuth } from '../store/auth'
import { uiPrefs } from '../components/ui/prefs'
import { useSite } from '../store/site'
import ErrorBoundary from '../components/ui/ErrorBoundary'

const { Sider, Content } = Layout
const { Text } = Typography

/**
 * 菜单分三组（2026-12-03）：业务 / 我的 / 管理。
 * 「管理」组只对 admin 渲染 —— 系统配置、数据库连接这些普通员工看不见。
 * 页面藏起来只是第一道；后端每个写接口另有权限码闸口（见 rbac_config）。
 */
const BIZ = [
  { key: '/home', icon: <AppstoreOutlined />, label: '概览' },
  { key: '/agent-chat', icon: <RobotOutlined />, label: '智能体对话' },
  { key: '/screen', icon: <DesktopOutlined />, label: '大屏问数' },
  { key: '/skills', icon: <ThunderboltOutlined />, label: '技能' },
  { key: '/kb', icon: <BookOutlined />, label: '知识库' },
  { key: '/alerts', icon: <AlertOutlined />, label: '工作流' },
]

const MINE = [
  { key: '/me/settings', icon: <SlidersOutlined />, label: '我的设置' },
  { key: '/me/skills', icon: <ThunderboltOutlined />, label: '我的技能' },
  { key: '/me/kb', icon: <BookOutlined />, label: '我的资料库' },
  { key: '/actions', icon: <SwapOutlined />, label: '业务动作' },
  { key: '/rules', icon: <ClockCircleOutlined />, label: '周期任务' },
  { key: '/me/memory', icon: <BulbOutlined />, label: '我的记忆' },
  { key: '/me/feedback', icon: <MessageOutlined />, label: '我的反馈' },
]

/** 管理 · 接入与配置（UI-05C/05D/05E/05F） */
const ADMIN_ACCESS = [
  { key: '/admin/sources', icon: <DatabaseOutlined />, label: '数据源' },
  { key: '/admin/fields', icon: <TableOutlined />, label: '数据集/字段' },
  { key: '/admin/metrics', icon: <FundOutlined />, label: '指标口径' },
  { key: '/admin/rules', icon: <PartitionOutlined />, label: '规则' },
  { key: '/admin/tools', icon: <ToolOutlined />, label: '工具登记' },
  { key: '/admin/intent-rules', icon: <BranchesOutlined />, label: '意图路由' },
]

/** 管理 · 运行与质量（UI-05G/05H） */
const ADMIN_QUALITY = [
  { key: '/admin/audit', icon: <FileSearchOutlined />, label: '审计' },
  { key: '/admin/eval', icon: <ExperimentOutlined />, label: '评测' },
  { key: '/admin/feedback', icon: <CommentOutlined />, label: '反馈与改进' },
  { key: '/admin/memory-standards', icon: <ReadOutlined />, label: '组织标准' },
]

/** 管理 · 权限与发布（UI-05A） */
const ADMIN_GOVERN = [
  { key: '/admin/permissions', icon: <LockOutlined />, label: '权限' },
  { key: '/admin/releases', icon: <RocketOutlined />, label: '配置发布' },
]

/** 管理 · 现有管理项（保留） */
const ADMIN_LEGACY = [
  { key: '/admin/ask', icon: <ClusterOutlined />, label: '问数配置' },
  { key: '/admin/agent', icon: <RobotOutlined />, label: '智能体配置' },
  { key: '/admin/db', icon: <DatabaseOutlined />, label: '数据库连接' },
  { key: '/admin/users', icon: <TeamOutlined />, label: '账号与权限' },
  { key: '/admin/system', icon: <SettingOutlined />, label: '系统配置' },
]

const ADMIN_ALL = [...ADMIN_ACCESS, ...ADMIN_QUALITY, ...ADMIN_GOVERN, ...ADMIN_LEGACY]

const ALL = [...BIZ, ...MINE, ...ADMIN_ALL]

/** 当前路由属于哪个菜单分支：用于自动展开对应子菜单，避免新入口藏在折叠里 */
const branchKey = (path: string): string => {
  const hit = (items: { key: string }[]) =>
    items.some((n) => path === n.key || path.startsWith(n.key + '/'))
  if (hit(ADMIN_ACCESS)) return 'admin-access'
  if (hit(ADMIN_QUALITY)) return 'admin-quality'
  if (hit(ADMIN_GOVERN)) return 'admin-govern'
  if (hit(ADMIN_LEGACY)) return 'admin-legacy'
  if (hit([...BIZ, ...MINE])) return 'workbench'
  return ''
}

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
  const [openKeys, setOpenKeys] = useState<string[]>(() => {
    const b = branchKey(location.pathname)
    const keys = ['workbench']
    if (b && b !== 'workbench') keys.push(b)
    return keys
  })

  useEffect(() => {
    const onPrefs = () => setPrefs(uiPrefs())
    window.addEventListener('kb-ui-prefs', onPrefs)
    return () => window.removeEventListener('kb-ui-prefs', onPrefs)
  }, [])

  useEffect(() => {
    const b = branchKey(location.pathname)
    setOpenKeys((prev) => {
      const next = [...prev]
      const inWorkbench = b === 'workbench' || b.startsWith('admin-')
      if (inWorkbench && !next.includes('workbench')) next.push('workbench')
      if (b && b !== 'workbench' && !next.includes(b)) next.push(b)
      return next.length === prev.length ? prev : next
    })
  }, [location.pathname])

  const dark = prefs.sider === 'dark'
  const isAdmin = roles.includes('admin')

  const focus = location.pathname === '/chat' || location.pathname.startsWith('/chat/')

  const selectedKey = useMemo(() => {
    if (focus) return '/chat'
    const hit = ALL.find(
      (n) => location.pathname === n.key || location.pathname.startsWith(n.key + '/')
    )
    return hit?.key ?? '/home'
  }, [location.pathname, focus])

  const menuItems = useMemo(() => {
    const wb: any[] = [
      { type: 'group', label: '业务', children: BIZ.map(menuItem) },
      { type: 'group', label: '我的', children: MINE.map(menuItem) },
    ]
    if (isAdmin) {
      wb.push({
        type: 'group',
        label: '管理',
        children: [
          {
            key: 'admin-access',
            icon: <ApiOutlined />,
            label: '接入与配置',
            children: ADMIN_ACCESS.map(menuItem),
          },
          {
            key: 'admin-quality',
            icon: <AuditOutlined />,
            label: '运行与质量',
            children: ADMIN_QUALITY.map(menuItem),
          },
          {
            key: 'admin-govern',
            icon: <SafetyOutlined />,
            label: '权限与发布',
            children: ADMIN_GOVERN.map(menuItem),
          },
          {
            key: 'admin-legacy',
            icon: <DeploymentUnitOutlined />,
            label: '现有管理',
            children: ADMIN_LEGACY.map(menuItem),
          },
        ],
      })
    }
    return [
      { key: '/', icon: <HomeOutlined />, label: <Link to="/">首页</Link> },
      { key: '/chat', icon: <MessageOutlined />, label: <Link to="/chat">聊天</Link> },
      { key: 'workbench', icon: <AppstoreOutlined />, label: '工作台', children: wb },
    ]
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
            openKeys={openKeys}
            onOpenChange={(keys) => setOpenKeys(keys as string[])}
            items={menuItems}
            style={{ flex: 1, overflowY: 'auto', borderInlineEnd: 0 }}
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
        <Content
          style={{
            padding: focus ? 0 : 16,
            minHeight: '100vh',
            fontSize: prefs.font,
            overflow: focus ? 'hidden' : undefined,
          }}
        >
          {/* UI-004：业务配置为空的现场，先说清「还没配」，不显示任何现场内容 */}
          {!focus && status?.business_empty && (
            <Alert
              type="warning"
              showIcon
              style={{ marginBottom: 12 }}
              message="该现场尚未配置"
              description="这个库还没有写入业务配置。请先到「现场配置」或「提示词 / 知识库」把本现场的内容配进去。"
            />
          )}
          <ErrorBoundary key={location.pathname}>
            <Outlet />
          </ErrorBoundary>
        </Content>
      </Layout>
    </Layout>
  )
}
