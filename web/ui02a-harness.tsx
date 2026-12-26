import React from 'react'
import ReactDOM from 'react-dom/client'
import { App as AntApp, ConfigProvider } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { HashRouter, Link, Navigate, Route, Routes, useLocation } from 'react-router-dom'
import {
  AppstoreOutlined,
  CommentOutlined,
  DatabaseOutlined,
  ExperimentOutlined,
  FileSearchOutlined,
  FolderOutlined,
  FundOutlined,
  PartitionOutlined,
  ReadOutlined,
  SafetyOutlined,
  SettingOutlined,
  TableOutlined,
} from '@ant-design/icons'
import { theme } from './src/theme/tokens'
import './src/styles/design-system.css'
import './src/styles/design-system-app.css'
import SystemsList from './src/pages/admin/systems/SystemsList'
import Onboarding from './src/pages/admin/systems/Onboarding'
import PackageEdit from './src/pages/admin/systems/PackageEdit'

// 仅用于 UI-02a 真实接口验证的临时壳：真实页面由 UI-02b 接进 AppShell/App 路由。
function Shell() {
  const loc = useLocation()
  const onSystems = loc.pathname.startsWith('/admin/systems')
  return (
    <div className="app-shell" data-variant="console">
      <header className="topbar office-topbar">
        <a className="brand" href="#/admin/systems">
          <span className="brand-mark">秘</span>
          <span className="brand-name">AI 办公平台</span>
          <span className="brand-sep" />
          <span className="brand-org">随州供电</span>
        </a>
        <nav className="nav" aria-label="主导航">
          <a href="#/admin/systems">首页</a>
          <a href="#/admin/systems">我的秘书</a>
          <a href="#/admin/systems" className="active" aria-current="page">
            工作台
          </a>
        </nav>
        <div className="topbar-right">
          <div className="user-chip">
            <span className="avatar user">管</span>
            <span className="name">admin</span>
          </div>
        </div>
      </header>
      <div className="console">
        <aside className="sidebar" aria-label="工作台导航">
          <div className="side-group">
            <div className="side-label">总览</div>
            <a className="side-item" href="#/admin/systems">
              <AppstoreOutlined />
              <span>仪表盘</span>
            </a>
          </div>
          <div className="side-group">
            <div className="side-label">业务</div>
            <Link
              className={`side-item${onSystems ? ' active' : ''}`}
              to="/admin/systems"
              aria-current={onSystems ? 'page' : undefined}
            >
              <FolderOutlined />
              <span>业务系统</span>
            </Link>
          </div>
          <div className="side-group">
            <div className="side-label">数据</div>
            <a className="side-item" href="#/admin/systems">
              <DatabaseOutlined />
              <span>数据源</span>
            </a>
            <a className="side-item" href="#/admin/systems">
              <TableOutlined />
              <span>数据集与字段</span>
            </a>
            <a className="side-item" href="#/admin/systems">
              <FundOutlined />
              <span>指标口径</span>
            </a>
          </div>
          <div className="side-group">
            <div className="side-label">规则</div>
            <a className="side-item" href="#/admin/systems">
              <PartitionOutlined />
              <span>业务规则</span>
            </a>
            <a className="side-item" href="#/admin/systems">
              <SafetyOutlined />
              <span>权限</span>
            </a>
          </div>
          <div className="side-group">
            <div className="side-label">运行</div>
            <a className="side-item" href="#/admin/systems">
              <FileSearchOutlined />
              <span>审计</span>
            </a>
            <a className="side-item" href="#/admin/systems">
              <ExperimentOutlined />
              <span>评测</span>
            </a>
            <a className="side-item" href="#/admin/systems">
              <CommentOutlined />
              <span>反馈与改进</span>
            </a>
          </div>
          <div className="side-group">
            <div className="side-label">系统</div>
            <a className="side-item" href="#/admin/systems">
              <ReadOutlined />
              <span>账号与权限</span>
            </a>
            <a className="side-item" href="#/admin/systems">
              <SettingOutlined />
              <span>系统设置</span>
            </a>
          </div>
          <div className="side-foot">
            配置只影响平台，不改业务数据。
            <br />
            UI-02a 验证壳（临时）
          </div>
        </aside>
        <main className="console-main">
          <Routes>
            <Route path="/admin/systems" element={<SystemsList />} />
            <Route path="/admin/systems/new" element={<Onboarding />} />
            <Route path="/admin/systems/:code/package" element={<PackageEdit />} />
            <Route path="*" element={<Navigate to="/admin/systems" replace />} />
          </Routes>
        </main>
      </div>
    </div>
  )
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ConfigProvider locale={zhCN} theme={theme}>
      <AntApp>
        <HashRouter>
          <Shell />
        </HashRouter>
      </AntApp>
    </ConfigProvider>
  </React.StrictMode>
)
