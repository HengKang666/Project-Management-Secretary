import type { ReactNode } from 'react'
import { Navigate } from 'react-router-dom'
import { useAuth } from '../../store/auth'

/** 管理面路由守卫：非管理员一律回首页（工作台只管理员可见，地址直接敲也进不来）。 */
export default function RequireAdmin({ children }: { children: ReactNode }) {
  const { roles } = useAuth()
  if (!roles.includes('admin')) return <Navigate to="/" replace />
  return <>{children}</>
}
