import { agentHttp } from '../client'
import { APP_BASE } from '../base'

/**
 * 管理后台 · 配置发布 / 回滚（CORE-01 已上线）：`/api/office/admin/releases*`。
 * 见 `office/config.py`：发布生成不可变 cfg_release、切 cfg_active；回滚把 active 指回该批次的 release。
 */

/** 同 permissions.ts：二级路径下把 baseURL 钉到根，避免相对地址解析到 /admin/api/... */
const CFG = { baseURL: APP_BASE || '/' }
const P = '/api/office/admin'

export const RELEASE_DOMAINS = ['data_access', 'metrics', 'rules', 'routes', 'tools', 'permissions'] as const
export type ReleaseDomain = (typeof RELEASE_DOMAINS)[number]

export const DOMAIN_LABEL: Record<string, string> = {
  data_access: '数据范围',
  metrics: '指标',
  rules: '规则',
  routes: '路由',
  tools: '工具',
  permissions: '权限',
}

export interface ActiveRelease {
  domain: string
  release_id: number
  version_no: number
  batch_id: string
  checksum: string
  note: string | null
  created_by?: string | null
  published_by?: string | null
  published_at?: string | null
  updated_by?: string | null
  updated_at?: string | null
}

export interface ReleaseRow {
  id: number
  batch_id: string
  domain: string
  version_no: number
  checksum: string
  note: string | null
  created_by?: string | null
  published_by?: string | null
  published_at?: string | null
  created_at?: string | null
  is_active: boolean
}

export interface ReleaseListResult {
  items: ReleaseRow[]
  total: number
  limit: number
  offset: number
}

export interface PublishReleaseResult {
  batch_id: string | null
  dry_run: boolean
  releases: { domain: string; release_id: number; version_no: number; checksum: string }[]
  active: ActiveRelease[]
}

export interface RollbackResult {
  batch_id: string
  changed: { domain: string; from_release_id: number | null; to_release_id: number; version_no: number; checksum: string }[]
  already_active: { domain: string; release_id: number; version_no: number }[]
  active: ActiveRelease[]
}

export const releaseAdminApi = {
  active: () => agentHttp.get<any, { items: ActiveRelease[] }>(`${P}/releases/active`, CFG),
  list: (params: { domain?: string; limit?: number; offset?: number }) =>
    agentHttp.get<any, ReleaseListResult>(`${P}/releases`, { ...CFG, params }),
  publish: (domains: string[], note = '', dryRun = false) =>
    agentHttp.post<any, PublishReleaseResult>(
      `${P}/releases`,
      { domains, note, dry_run: dryRun },
      CFG
    ),
  rollback: (batchId: string, note = '') =>
    agentHttp.post<any, RollbackResult>(
      `${P}/releases/${encodeURIComponent(batchId)}/rollback`,
      { note },
      CFG
    ),
}
