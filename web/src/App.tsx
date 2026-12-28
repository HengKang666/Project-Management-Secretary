import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import type { ReactNode } from 'react'
import AppShell from './layouts/AppShell'
import { useAuth } from './store/auth'
import { useSite } from './store/site'
import { runtimeBasename } from './api/base'
import { getToken } from './api/client'
import RequireAdmin from './components/ui/RequireAdmin'
import Login from './pages/Login'
import SiteConfig from './pages/SiteConfig'
import ScreenAsk from './pages/ScreenAsk'
import Skills from './pages/Skills'
import Prompts from './pages/Prompts'
import MySettings from './pages/MySettings'
import MyKb from './pages/MyKb'
import Home from './pages/Home'
import ConfirmPage from './pages/chat/ConfirmPage'
import TaskPage from './pages/tasks/TaskPage'
import CasePage from './pages/cases/CasePage'
import SecretaryRedirect from './pages/SecretaryRedirect'
import AssistantPage from './pages/assistant/AssistantPage'
import ChatPage from './pages/chat/ChatPage'
import WorkbenchHome from './pages/workbench/WorkbenchHome'
import SystemsSection from './pages/workbench/SystemsSection'
import SystemDetail from './pages/workbench/SystemDetail'
import SystemForm from './pages/workbench/SystemForm'
import AgentSection from './pages/workbench/AgentSection'
import PeopleSection from './pages/workbench/PeopleSection'
import RecordsSection from './pages/workbench/RecordsSection'
import ComingSoonPage from './pages/me/ComingSoonPage'
import { Spin } from 'antd'
import './styles/admin-modal-fit.css'
import './styles/workspace.css'
import './pages/secretary/secretary.css'
import './workbench/collab.css'

function RequireAuth({ children }: { children: ReactNode }) {
  const { user } = useAuth()
  // 本地缓存有 user 但 token 已没了（被清/过期）也算未登录，避免停在没有请求的页面
  if (!user || !getToken()) {
    return <Navigate to="/login" replace />
  }
  return <>{children}</>
}

/**
 * 部署前缀由**运行时**决定（FR-FE-001）：包内不写死，nginx 剥前缀。
 * 规则与接口 baseURL 共用一处：`src/api/base.ts`（2026-12-03 白屏根因修在这）。
 *
 * CLEAN-02：已退役的旧后台页从路由上撤掉，旧书签统一落到 `/workbench`；
 * 工作台四块、问数（/admin/ask、/screen）、平台设置（/admin/db）、个人 /me/*、
 * 旧任务/事项/确认子页继续直达。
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

        {/* 一个平台壳：顶栏 首页 / 对话 / 工作台；无侧栏 */}
        <Route
          element={
            <RequireAuth>
              <AppShell />
            </RequireAuth>
          }
        >
          <Route index element={<Home />} />
          <Route path="assistant" element={<AssistantPage />} />
          <Route path="chat" element={<ChatPage />} />
          <Route path="chat/confirm/:draftId" element={<ConfirmPage />} />
          <Route path="tasks/:id" element={<TaskPage />} />
          <Route path="cases/:id" element={<CasePage />} />
          <Route path="secretary" element={<SecretaryRedirect />} />

          {/* 个人：记忆 / 反馈本期占位；设置与资料库保留 */}
          <Route
            path="me/memory"
            element={
              <ComingSoonPage
                title="我的记忆"
                note="记忆里的偏好与事实，下期在这里查看、补充和删除。"
              />
            }
          />
          <Route
            path="me/feedback"
            element={
              <ComingSoonPage
                title="我的反馈"
                note="你点过「有用 / 没用 / 纠错」的反馈，下期在这里看到处理进度。"
              />
            }
          />
          <Route path="me/settings" element={<MySettings />} />
          <Route path="me/kb" element={<MyKb />} />
          <Route path="me/prefs" element={<Navigate to="/me/settings" replace />} />
          <Route path="me/skills" element={<Skills mine />} />

          {/* 工作台（仅管理员）：四块及其二级页 */}
          <Route
            path="workbench"
            element={
              <RequireAdmin>
                <WorkbenchHome />
              </RequireAdmin>
            }
          />
          <Route
            path="workbench/systems"
            element={
              <RequireAdmin>
                <SystemsSection />
              </RequireAdmin>
            }
          />
          <Route
            path="workbench/systems/new"
            element={
              <RequireAdmin>
                <SystemForm />
              </RequireAdmin>
            }
          />
          <Route
            path="workbench/systems/:code/edit"
            element={
              <RequireAdmin>
                <SystemForm />
              </RequireAdmin>
            }
          />
          <Route
            path="workbench/systems/:code"
            element={
              <RequireAdmin>
                <SystemDetail />
              </RequireAdmin>
            }
          />
          <Route
            path="workbench/agent"
            element={
              <RequireAdmin>
                <AgentSection />
              </RequireAdmin>
            }
          />
          <Route
            path="workbench/people"
            element={
              <RequireAdmin>
                <PeopleSection />
              </RequireAdmin>
            }
          />
          <Route
            path="workbench/records"
            element={
              <RequireAdmin>
                <RecordsSection />
              </RequireAdmin>
            }
          />

          {/* 单独保留：问数配置、大屏问数、平台设置（不再与平台导航混在一起） */}
          <Route
            path="admin/ask"
            element={
              <RequireAdmin>
                <Prompts title="问数配置" />
              </RequireAdmin>
            }
          />
          <Route path="screen" element={<ScreenAsk />} />
          <Route
            path="admin/db"
            element={
              <RequireAdmin>
                <SiteConfig title="平台设置" />
              </RequireAdmin>
            }
          />

          {/* 退役的旧后台页：旧书签统一落到 /workbench（非管理员再由 RequireAdmin 送回首页） */}
          <Route path="admin" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/systems" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/systems/*" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/sources" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/fields" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/metrics" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/rules" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/tools" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/intent-rules" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/releases" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/memory-standards" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/system" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/users" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/agent" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/permissions" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/feedback" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/audit" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/eval" element={<Navigate to="/workbench" replace />} />
          <Route path="admin/evals" element={<Navigate to="/workbench" replace />} />
          <Route path="home" element={<Navigate to="/workbench" replace />} />
          <Route path="overview" element={<Navigate to="/workbench" replace />} />
          <Route path="agent-chat" element={<Navigate to="/workbench" replace />} />
          <Route path="skills" element={<Navigate to="/workbench" replace />} />
          <Route path="kb" element={<Navigate to="/workbench" replace />} />
          <Route path="alerts" element={<Navigate to="/workbench" replace />} />
          <Route path="actions" element={<Navigate to="/workbench" replace />} />
          <Route path="rules" element={<Navigate to="/workbench" replace />} />

          {/* 旧地址保底：指向仍保留页面的别名继续用；其余旧别名也落到 /workbench */}
          <Route path="agent" element={<Navigate to="/workbench" replace />} />
          <Route path="prompts" element={<Navigate to="/admin/ask" replace />} />
          <Route path="site" element={<Navigate to="/admin/db" replace />} />
          <Route path="settings" element={<Navigate to="/workbench" replace />} />
          <Route path="config" element={<Navigate to="/admin/db" replace />} />
          <Route path="runtime" element={<Navigate to="/admin/db" replace />} />
          <Route path="models" element={<Navigate to="/admin/db" replace />} />
          <Route path="permissions" element={<Navigate to="/workbench" replace />} />
          <Route path="system" element={<Navigate to="/workbench" replace />} />
          <Route path="tasks" element={<Navigate to="/workbench" replace />} />
          <Route path="specs" element={<Navigate to="/workbench" replace />} />
          <Route path="inject" element={<Navigate to="/admin/ask" replace />} />
          <Route path="records" element={<Navigate to="/workbench" replace />} />
          <Route path="schema" element={<Navigate to="/workbench" replace />} />
          <Route path="workflows" element={<Navigate to="/workbench" replace />} />
          <Route path="conflicts" element={<Navigate to="/workbench" replace />} />
          <Route path="tags" element={<Navigate to="/workbench" replace />} />
          <Route path="search" element={<Navigate to="/workbench" replace />} />
          <Route path="history" element={<Navigate to="/workbench" replace />} />
          <Route path="audit" element={<Navigate to="/workbench" replace />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Routes>
    </BrowserRouter>
  )
}
