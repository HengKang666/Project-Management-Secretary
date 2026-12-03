import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import type { ReactNode } from 'react'
import MainLayout from './layouts/MainLayout'
import { useAuth } from './store/auth'
import { useSite } from './store/site'
import { runtimeBasename } from './api/base'
import RequireAdmin from './components/ui/RequireAdmin'
import Login from './pages/Login'
import SiteConfig from './pages/SiteConfig'
import Overview from './pages/Overview'
import AgentChat from './pages/AgentChat'
import ScreenAsk from './pages/ScreenAsk'
import Agent from './pages/Agent'
import Skills from './pages/Skills'
import Kb from './pages/Kb'
import Prompts from './pages/Prompts'
import Flows from './pages/Flows'
import Settings from './pages/Settings'
import MySettings from './pages/MySettings'
import MyKb from './pages/MyKb'
import Users from './pages/Users'
import { Spin } from 'antd'

function RequireAuth({ children }: { children: ReactNode }) {
  const { user } = useAuth()
  if (!user) {
    return <Navigate to="/login" replace />
  }
  return <>{children}</>
}

/**
 * 部署前缀由**运行时**决定（FR-FE-001）：包内不写死，nginx 剥前缀。
 * 规则与接口 baseURL 共用一处：`src/api/base.ts`（2026-12-03 白屏根因修在这）。
 */


export default function App() {
  const { loading, ready } = useSite()

  if (loading) {
    return (
      <div style={{ display: 'flex', justifyContent: 'center', paddingTop: 120 }}>
        <Spin />
      </div>
    )
  }

  // UI-002：未配置 / 连不上时只呈现现场配置页，登录页与业务页都不出现。
  if (!ready) {
    return <SiteConfig />
  }

  return (
    <BrowserRouter basename={runtimeBasename()}>
      <Routes>
        <Route path="/login" element={<Login />} />
        <Route
          path="/"
          element={
            <RequireAuth>
              <MainLayout />
            </RequireAuth>
          }
        >
          <Route index element={<Navigate to="/chat" replace />} />

          {/* 业务 */}
          <Route path="home" element={<Overview />} />
          <Route path="chat" element={<AgentChat />} />
          <Route path="screen" element={<ScreenAsk />} />
          <Route path="skills" element={<Skills />} />
          <Route path="kb" element={<Kb />} />
          <Route path="alerts" element={<Flows />} />

          {/* 我的：只改自己那一份（2026-12-03） */}
          <Route path="me/settings" element={<MySettings />} />
          <Route path="me/prefs" element={<Navigate to="/me/settings" replace />} />
          <Route path="me/skills" element={<Skills mine />} />
          <Route path="me/kb" element={<MyKb />} />

          {/* 管理：仅管理员，地址直接敲也进不来 */}
          <Route
            path="admin/ask"
            element={
              <RequireAdmin>
                <Prompts title="问数配置" />
              </RequireAdmin>
            }
          />
          <Route
            path="admin/agent"
            element={
              <RequireAdmin>
                <Agent title="智能体配置" />
              </RequireAdmin>
            }
          />
          <Route
            path="admin/db"
            element={
              <RequireAdmin>
                <SiteConfig title="数据库连接" />
              </RequireAdmin>
            }
          />
          <Route
            path="admin/users"
            element={
              <RequireAdmin>
                <Users />
              </RequireAdmin>
            }
          />
          <Route
            path="admin/system"
            element={
              <RequireAdmin>
                <Settings title="系统配置" />
              </RequireAdmin>
            }
          />

          {/* 旧地址保底：书签 / 老链接仍能落到新的一级页（非管理员由守卫送回概览） */}
          <Route path="agent" element={<Navigate to="/admin/agent" replace />} />
          <Route path="prompts" element={<Navigate to="/admin/ask" replace />} />
          <Route path="site" element={<Navigate to="/admin/db" replace />} />
          <Route path="settings" element={<Navigate to="/admin/system" replace />} />
          <Route path="config" element={<Navigate to="/admin/db" replace />} />
          <Route path="runtime" element={<Navigate to="/admin/db" replace />} />
          <Route path="models" element={<Navigate to="/admin/db" replace />} />
          <Route path="permissions" element={<Navigate to="/admin/users" replace />} />
          <Route path="system" element={<Navigate to="/admin/system" replace />} />
          <Route path="tasks" element={<Navigate to="/alerts" replace />} />

          <Route path="overview" element={<Navigate to="/home" replace />} />
          <Route path="specs" element={<Navigate to="/kb" replace />} />
          <Route path="inject" element={<Navigate to="/admin/ask" replace />} />
          <Route path="records" element={<Navigate to="/chat?tab=records" replace />} />
          <Route path="schema" element={<Navigate to="/kb?tab=libs" replace />} />
          <Route path="workflows" element={<Navigate to="/alerts" replace />} />
          <Route path="conflicts" element={<Navigate to="/kb" replace />} />
          <Route path="tags" element={<Navigate to="/kb" replace />} />
          <Route path="search" element={<Navigate to="/kb?tab=search" replace />} />
          <Route path="history" element={<Navigate to="/chat?tab=records" replace />} />
          <Route path="audit" element={<Navigate to="/chat?tab=records" replace />} />
          <Route path="*" element={<Navigate to="/home" replace />} />
        </Route>
      </Routes>
    </BrowserRouter>
  )
}
