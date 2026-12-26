import axios, { AxiosError } from 'axios'
import { APP_BASE } from './base'

const TOKEN_KEY = 'kb_token'
const USER_KEY = 'kb_user'

export const getToken = () => localStorage.getItem(TOKEN_KEY)
export const setToken = (t: string) => localStorage.setItem(TOKEN_KEY, t)
export const clearToken = () => {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(USER_KEY)
}
export const getStoredUser = () => {
  const raw = localStorage.getItem(USER_KEY)
  try {
    return raw ? JSON.parse(raw) : null
  } catch {
    return null
  }
}
export const setStoredUser = (u: unknown) =>
  localStorage.setItem(USER_KEY, JSON.stringify(u))

export interface ApiError extends Error {
  code?: string
  status?: number
  required?: string[]
  errors?: unknown[]
  /** AUTH-01：403 写范围拒绝时的 data_scope（allowed/reason/org_ids…） */
  data_scope?: Record<string, unknown>
}

/**
 * 统一的 axios 工厂：请求自动带 JWT、响应自动解包 data、401 跳登录。
 *
 * ⚠️ 为什么需要两个实例：本项目接口是**分区**的 ——
 *    · 知识库 / 管理面：`/api/v1/*`
 *    · 问数（智能问答）：`/api/*`（**不带 v1**，见 docs/接口契约.md）
 *  而 axios 会拼接 baseURL 与 url（url 以 "/" 开头也会拼），
 *  若用 v1 实例调 `/api/sessions`，最终会变成 `/api/v1/api/sessions` → 404。
 *  故问数侧用 baseURL 为 `api` 的独立实例，url 直接写全路径。
 *
 * ★ 2026-11-19 单包化（FR-FE-001）：baseURL **不带前导斜杠**，拼出来就是相对路径
 *   （`api/v1/kb`）。站点挂在 `/` 还是 `/sandbox/` 由 nginx 剥前缀决定，包内不写死前缀 ——
 *   同一份产物可以同时喂给两个实例。
 */
function createClient(baseURL: string) {
  const inst = axios.create({ baseURL, timeout: 180000 })

  inst.interceptors.request.use((config) => {
    const token = getToken()
    if (token) {
      config.headers.Authorization = `Bearer ${token}`
    }
    // ★ 一律走**相对路径**：去掉 url 的前导斜杠，浏览器按当前页面 URL 解析。
    //   这样根路径站点是 /api/...，带前缀站点自动是 /sandbox/api/...（前缀由 nginx 剥）。
    //   调用方仍然照旧写 '/api/sessions'、'/kb'，不用改上百处。
    if (config.url && config.url.startsWith('/')) {
      config.url = config.url.slice(1)
    }
    return config
  })

  inst.interceptors.response.use(
    (res) => res.data,
    (error: AxiosError<any>) => {
      const status = error.response?.status
      const detail = error.response?.data?.detail
      let code = 'UNKNOWN'
      let msg = error.message

      if (typeof detail === 'string') {
        msg = detail
      } else if (detail && typeof detail === 'object') {
        code = detail.code ?? code
        msg = detail.message ?? msg
      } else if (!error.response) {
        msg = '无法连接后端服务，请确认服务已启动（默认 127.0.0.1:8200）'
      }

      // 现场没配好：不跳登录，交给现场配置页
      const needSetup = code === 'SITE_NOT_CONFIGURED'
      if (needSetup) {
        window.dispatchEvent(new Event('kb-site-down'))
      }

      // AUTH-01：缺本人随州登录态是 401 SUIZHOU_LOGIN_REQUIRED，平台登录仍有效；
      // 不能让拦截器清 token/跳登录，交给页面显示后端原因。
      if (status === 401 && !needSetup && code !== 'SUIZHOU_LOGIN_REQUIRED') {
        clearToken()
        if (!location.pathname.endsWith('/login')) {
          location.replace(APP_BASE + '/login')
        }
      }

      const err: ApiError = new Error(msg)
      err.code = code
      err.status = status
      if (detail && typeof detail === 'object' && detail.required) {
        err.required = detail.required
      }
      if (detail && typeof detail === 'object' && Array.isArray(detail.errors)) {
        err.errors = detail.errors
      }
      if (detail && typeof detail === 'object' && detail.data_scope) {
        err.data_scope = detail.data_scope
      }
      return Promise.reject(err)
    }
  )

  return inst
}

/** 知识库 / 管理面接口：绝对路径 `${前缀}/api/v1/*`（2026-12-03：深链接下相对路径会打到 /admin/api/...） */
export const http = createClient(APP_BASE + '/api/v1')

/**
 * 问数 / 智能体 / 工作流接口。
 * ⚠️ 调用方写的是完整路径（'/api/sessions'、'/api/workflows/docs'），前导斜杠由请求拦截器去掉，
 *    再与绝对 baseURL 拼成 `${前缀}/api/sessions` —— 不再按页面地址解析。
 * ⚠️ 根路径部署时 APP_BASE 是 ''，必须补成 '/'：否则 axios 会把相对 URL 按当前页面地址解析，
 *    多级路由（如 /chat/confirm/4）下会打到 /chat/confirm/api/...（UI-03A 实测撞到）。
 */
export const agentHttp = createClient(APP_BASE || '/')

/** 现场配置接口：`${前缀}/api/v1/site/*` */
export const siteHttp = createClient(APP_BASE + '/api/v1/site')
