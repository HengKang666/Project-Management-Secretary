/**
 * 工作台 → 业务系统：MCP 服务（MCP-02 管理 API）。
 * 只做展示与只读刷新；调用工具/写确认不在页面里做（由智能体运行时负责）。
 */
import { agentHttp } from '../client'

export interface McpTool {
  name: string
  title?: string
  description?: string
  inputSchema?: Record<string, unknown>
  annotations?: Record<string, unknown>
  safety?: string
  read_only?: boolean
  read_only_hint?: boolean
  business_name?: string
  enabled?: boolean
  kind?: string
  confirm?: boolean
  configured?: boolean
  mcp_description?: string
  readback_tool?: string
  readback_field?: string
  readback_args?: Record<string, string>
  readback_expect_arg?: string
  last_called_at?: string | null
}

export interface McpResource {
  uri: string
  name?: string
  title?: string
  description?: string
  mimeType?: string
  size?: number | null
}

export interface McpService {
  id?: number
  code: string
  name: string
  description?: string
  owner?: string
  endpoint: string
  auth_mode?: string
  enabled: boolean
  tools: McpTool[]
  resources: McpResource[]
  tool_count: number
  enabled_tool_count?: number
  resource_count: number
  last_discovery_at?: string | null
  last_error?: string
}

export interface McpRefreshResult {
  service: McpService
  tools: McpTool[]
  resources: McpResource[]
  server?: { name?: string; version?: string } | null
  resources_error?: string
  diff?: { added?: string[]; changed?: string[]; removed?: string[] }
}

export interface McpServiceInput {
  code: string
  name: string
  description?: string
  owner?: string
  endpoint: string
  auth_mode: 'user_delegated' | 'none'
  enabled?: boolean
}

export interface McpToolConfig {
  service_code?: string
  tool_name: string
  name: string
  business_name: string
  description: string
  kind: 'read' | 'write'
  enabled: boolean
  confirm: boolean
  readback_tool: string
  readback_field: string
  readback_args?: Record<string, string>
  readback_expect_arg?: string
  last_called_at?: string | null
  discovered?: boolean
  title?: string
  mcp_description?: string
  inputSchema?: Record<string, unknown>
  read_only_hint?: boolean | null
}

export interface McpToolConfigPatch {
  business_name?: string
  description?: string
  kind?: 'read' | 'write'
  enabled?: boolean
  readback_tool?: string
  readback_field?: string
}

export interface McpResourceRead {
  uri: string
  mimeType?: string
  text: string
  json: unknown
}

const BASE = '/api/office/admin/mcp'

function asArray<T>(v: unknown): T[] {
  return Array.isArray(v) ? (v as T[]) : []
}

function normalizeService(src: any): McpService {
  const tools = asArray<McpTool>(src?.tools)
  const resources = asArray<McpResource>(src?.resources)
  return {
    id: src?.id,
    code: String(src?.code ?? ''),
    name: String(src?.name ?? src?.code ?? ''),
    description: String(src?.description ?? ''),
    owner: String(src?.owner ?? ''),
    endpoint: String(src?.endpoint ?? ''),
    auth_mode: String(src?.auth_mode ?? 'user_delegated'),
    enabled: !!src?.enabled,
    tools,
    resources,
    tool_count: Number(src?.tool_count ?? tools.length),
    enabled_tool_count: Number(src?.enabled_tool_count ?? tools.filter((t) => t.enabled).length),
    resource_count: Number(src?.resource_count ?? resources.length),
    last_discovery_at: src?.last_discovery_at ?? null,
    last_error: String(src?.last_error ?? ''),
  }
}

function normalizeToolConfig(src: any): McpToolConfig {
  const name = String(src?.tool_name ?? src?.name ?? '')
  const kind = src?.kind === 'read' ? 'read' : 'write'
  return {
    service_code: String(src?.service_code ?? ''),
    tool_name: name,
    name,
    business_name: String(src?.business_name ?? src?.title ?? name),
    description: String(src?.description ?? ''),
    kind,
    enabled: !!src?.enabled,
    confirm: kind === 'write',
    readback_tool: String(src?.readback_tool ?? ''),
    readback_field: String(src?.readback_field ?? ''),
    readback_args: src?.readback_args && typeof src.readback_args === 'object' ? src.readback_args : {},
    readback_expect_arg: String(src?.readback_expect_arg ?? ''),
    last_called_at: src?.last_called_at ?? null,
    discovered: src?.discovered !== false,
    title: String(src?.title ?? ''),
    mcp_description: String(src?.mcp_description ?? ''),
    inputSchema: src?.inputSchema && typeof src.inputSchema === 'object' ? src.inputSchema : {},
    read_only_hint: src?.read_only_hint ?? null,
  }
}

/** 登记的全部 MCP 服务（真实接入的系统，只来自 office.mcp_service）。 */
export async function listMcpServices(): Promise<McpService[]> {
  const r = await agentHttp.get<any, any>(`${BASE}/services`)
  const items = Array.isArray(r?.items) ? r.items : Array.isArray(r) ? r : []
  return items.map(normalizeService)
}

/** 单个 MCP 服务详情。 */
export async function getMcpService(code: string): Promise<McpService> {
  const r = await agentHttp.get<any, any>(`${BASE}/services/${encodeURIComponent(code)}`)
  return normalizeService(r?.service ?? r)
}

/** 用当前管理员本人的随州登录态做一次 discovery（只读，不调用业务工具）。 */
export async function refreshMcpService(code: string): Promise<McpRefreshResult> {
  const r = await agentHttp.post<any, any>(`${BASE}/services/${encodeURIComponent(code)}/refresh`)
  const service = normalizeService(r?.service ?? r)
  return {
    service: { ...service, tools: asArray(r?.tools ?? service.tools), resources: asArray(r?.resources ?? service.resources) },
    tools: asArray(r?.tools ?? service.tools),
    resources: asArray(r?.resources ?? service.resources),
    server: r?.server ?? null,
    resources_error: String(r?.resources_error ?? ''),
    diff: r?.diff && typeof r.diff === 'object' ? r.diff : undefined,
  }
}

/** 新增 MCP 服务（BE-01）。 */
export async function createMcpService(input: McpServiceInput): Promise<McpService> {
  const r = await agentHttp.post<any, any>(`${BASE}/services`, input)
  return normalizeService(r?.service ?? r)
}

/** 编辑 / 停用 / 启用 MCP 服务（BE-01）。 */
export async function updateMcpService(
  code: string,
  patch: Partial<Omit<McpServiceInput, 'code'>>
): Promise<McpService> {
  const r = await agentHttp.put<any, any>(`${BASE}/services/${encodeURIComponent(code)}`, patch)
  return normalizeService(r?.service ?? r)
}

/** 删除 MCP 服务及其工具配置（BE-01）。 */
export async function deleteMcpService(code: string): Promise<void> {
  await agentHttp.delete<any, any>(`${BASE}/services/${encodeURIComponent(code)}`)
}

/** 工具配置列表（含未启用、已消失的工具；BE-01）。 */
export async function listMcpToolConfigs(code: string): Promise<McpToolConfig[]> {
  const r = await agentHttp.get<any, any>(`${BASE}/services/${encodeURIComponent(code)}/tools`)
  const items = Array.isArray(r?.items) ? r.items : Array.isArray(r) ? r : []
  return items.map(normalizeToolConfig)
}

/** 编辑 / 启用一个工具配置（BE-01）；confirm 由 kind 决定，不传。 */
export async function updateMcpToolConfig(
  code: string,
  toolName: string,
  patch: McpToolConfigPatch
): Promise<McpToolConfig> {
  const r = await agentHttp.put<any, any>(
    `${BASE}/services/${encodeURIComponent(code)}/tools/${encodeURIComponent(toolName)}`,
    patch
  )
  return normalizeToolConfig(r?.tool ?? r)
}

function pickResource(raw: any, uri: string): McpResourceRead {
  let node = raw
  if (Array.isArray(raw?.contents) && raw.contents.length > 0) node = raw.contents[0]
  else if (raw?.content && typeof raw.content === 'object' && !raw?.text) node = raw.content

  let text = ''
  if (typeof node?.text === 'string') text = node.text
  else if (typeof node?.content === 'string') text = node.content
  else if (typeof node?.data === 'string') text = node.data
  else if (typeof raw?.text === 'string') text = raw.text

  let json: unknown = null
  if (node?.json && typeof node.json === 'object') json = node.json
  else if (node?.data && typeof node.data === 'object') json = node.data
  else if (raw?.json && typeof raw.json === 'object') json = raw.json
  if (!json && text) {
    try {
      const parsed = JSON.parse(text)
      if (parsed && typeof parsed === 'object') json = parsed
    } catch {
      /* 不是 JSON，按纯文本展示 */
    }
  }
  if (!text && json) text = JSON.stringify(json, null, 2)
  return {
    uri: String(node?.uri ?? raw?.uri ?? uri),
    mimeType: String(node?.mimeType ?? node?.mime_type ?? raw?.mimeType ?? raw?.mime_type ?? ''),
    text,
    json,
  }
}

/**
 * 读取一个 MCP 资源正文（MCP-03：GET/POST /services/{code}/resource?uri=...）。
 * 后端尚未加载该路由时抛 404/405，由页面显示“接口未就绪”，不影响其余内容。
 */
export async function readMcpResource(code: string, uri: string): Promise<McpResourceRead> {
  const path = `${BASE}/services/${encodeURIComponent(code)}/resource`
  let raw: unknown
  try {
    raw = await agentHttp.get<any, any>(path, { params: { uri } })
  } catch (e: any) {
    if (e?.status === 404 || e?.status === 405) {
      raw = await agentHttp.post<any, any>(path, { uri })
    } else {
      throw e
    }
  }
  return pickResource(raw, uri)
}
