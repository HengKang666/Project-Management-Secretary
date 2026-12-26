import { Navigate } from 'react-router-dom'

/** 旧 /secretary 入口 → AI 助手长期会话（历史/输入/确认都在 /assistant）。 */
export default function SecretaryRedirect() {
  return <Navigate to="/assistant" replace />
}
