/**
 * 应用前缀（FR-FE-001）：包内不写死，nginx 剥前缀。
 *
 * 根路径部署 → ''；挂在 /sandbox/ 下 → '/sandbox'。
 *
 * ⚠️ 不能再用「取路径第一段」猜前缀（2026-12-03 白屏根因）：
 *    /admin/users 的第一段是 admin，会被当成前缀 → basename='/admin'
 *    → 路由匹配不上、接口打到 /admin/api/... → 页面变成现场配置。
 *    判据改成「首段是已知路由就当没有前缀」。
 *
 * ⚠️ 接口 baseURL 必须是**绝对路径**：axios 的相对 URL 按当前页面地址解析，
 *    访问 /admin/users 时 'api/v1/...' 会变成 /admin/api/v1/... → 404。
 */
const ROUTE_ROOTS = new Set([
  'login', 'home', 'chat', 'agent-chat', 'screen', 'skills', 'kb', 'alerts', 'me', 'admin',
  // FND-02 新增/补齐的一级路由：直接打开（整页刷新）时不能被当成部署前缀
  'actions', 'rules', 'secretary', 'cases',
  // 2026-12-25 重构新增一级路由：/assistant（AI 助手）与 /workbench（管理员工作台）
  'assistant', 'workbench',
  // 旧地址（重定向用），同样不能被当前缀
  'agent', 'prompts', 'site', 'settings', 'config', 'runtime', 'models', 'system',
  'permissions', 'tasks', 'overview', 'specs', 'inject', 'records', 'schema',
  'workflows', 'conflicts', 'tags', 'search', 'history', 'audit',
])

export function runtimeBasename(): string | undefined {
  const segs = window.location.pathname.split('/').filter(Boolean)
  if (!segs.length || ROUTE_ROOTS.has(segs[0])) return undefined
  return '/' + segs[0]
}

/** 部署前缀，不带结尾斜杠；根路径部署时是空串。 */
export const APP_BASE = runtimeBasename() ?? ''
