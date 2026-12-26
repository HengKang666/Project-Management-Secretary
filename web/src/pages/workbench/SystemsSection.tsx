import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ReloadOutlined } from '@ant-design/icons'
import SectionShell from './SectionShell'
import {
  getMcpService,
  listMcpServices,
  readMcpResource,
  refreshMcpService,
  type McpService,
  type McpTool,
} from '../../api/admin/mcp'

/**
 * 工作台 → 业务系统：真实接入的 MCP 服务（当前只有随州）。
 * 工具/资源来自管理员 MCP API；数据包与文档正文来自资源读取接口（MCP-03，后端未就绪时给出提示）。
 * 旧的接入包列表、demo_ledger 示例不在这里出现；旧 /admin/systems 已退役并落到 /workbench。
 */

type TabKey = 'tools' | 'package' | 'docs'

interface DocItem {
  uri: string
  name: string
  description: string
}

interface ResChip {
  uri: string
  kind: 'package' | 'doc'
  label: string
}

interface PkgState {
  loading: boolean
  notReady: boolean
  error: string
  data: any | null
}

interface DocState {
  loading: boolean
  notReady: boolean
  error: string
  text: string
}

const EMPTY_PKG: PkgState = { loading: false, notReady: false, error: '', data: null }
const EMPTY_DOC: DocState = { loading: false, notReady: false, error: '', text: '' }

/** 随州 MCP 数据包里的三份文档（MCP-01 登记）；资源读取接口到达后以数据包返回的 docs 为准。 */
const SUZHOU_KNOWN_DOCS: DocItem[] = [
  {
    uri: 'suizhou://docs/33',
    name: '随州工单管理流程与状态规则（校正版）',
    description: '以 PowerWorkOrderController / WorkStatusEnum 为准的工单流程与状态说明。',
  },
  {
    uri: 'suizhou://docs/34',
    name: '随州工单接口说明（校正版）',
    description: '工单接口真实签名：workOrder/get 与 workOrder/updateStatus。',
  },
  {
    uri: 'suizhou://docs/35',
    name: '随州工单与预算统计口径（校正版）',
    description: 'dlj_data 业务表与 ai_data 镜像表的统计口径、预算执行口径。',
  },
]

const CONN_LABELS: Record<string, string> = {
  key: '标识',
  type: '类型',
  base_url: '服务地址',
  host: '主机',
  port: '端口',
  database: '数据库',
  readonly: '只读',
  credential_ref: '凭证引用',
  auth: '认证',
  auth_mode: '认证方式',
  timeout_s: '超时（秒）',
}
const CONN_ORDER = ['key', 'type', 'base_url', 'host', 'port', 'database', 'readonly', 'credential_ref', 'auth', 'timeout_s']
const SENSITIVE_KEY = /^(password|passwd|pwd|secret|token|access_token|refresh_token|authorization|api_key|apikey|client_secret|password_hash)$/i

function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

function isNotReady(e: any): boolean {
  return e?.status === 404 || e?.status === 405
}

function fmtTime(iso?: string | null): string {
  if (!iso) return '尚未发现'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

function isReadOnly(t: McpTool): boolean {
  return t.read_only === true || t.safety === 'read_only'
}

function toolParams(t: McpTool): string[] {
  const schema: any = t.inputSchema
  const req: string[] = Array.isArray(schema?.required) ? schema.required.map(String) : []
  const props: string[] =
    schema?.properties && typeof schema.properties === 'object' ? Object.keys(schema.properties) : []
  if (props.length === 0) return req
  return props.map((p) => (req.includes(p) ? `${p}（必填）` : p))
}

/** 展示前再脱敏一层：密码/口令/令牌类字段一律遮掉，URL 里的账号口令也遮掉。 */
function sanitize(v: any): any {
  if (Array.isArray(v)) return v.map(sanitize)
  if (v && typeof v === 'object') {
    const out: Record<string, unknown> = {}
    for (const [k, val] of Object.entries(v)) {
      if (SENSITIVE_KEY.test(k)) out[k] = '••••••'
      else if ((k === 'base_url' || k === 'url') && typeof val === 'string') out[k] = val.replace(/\/\/[^/@\s]+@/, '//••••@')
      else out[k] = sanitize(val)
    }
    return out
  }
  return v
}

function fmtValue(v: unknown): string {
  if (v == null || v === '') return '—'
  if (typeof v === 'boolean') return v ? '是' : '否'
  if (typeof v === 'string' || typeof v === 'number') return String(v)
  if (Array.isArray(v)) return v.length ? v.map(fmtValue).join('、') : '—'
  if (typeof v === 'object') {
    const scalar = Object.entries(v as Record<string, unknown>)
      .filter(([, x]) => x != null && ['string', 'number', 'boolean'].includes(typeof x))
      .map(([k, x]) => `${k}=${String(x)}`)
    if (scalar.length) return scalar.join(' · ')
    try {
      return JSON.stringify(v)
    } catch {
      return String(v)
    }
  }
  return String(v)
}

function ToolCard({ tool }: { tool: McpTool }) {
  const ro = isReadOnly(tool)
  const params = toolParams(tool)
  return (
    <div className="mcp-tool" data-testid={`mcp-tool-${tool.name}`}>
      <div className="mcp-tool-head">
        <code className="mcp-tool-name">{tool.name}</code>
        <span className={`mcp-safety ${ro ? 'read' : 'write'}`} data-testid={`mcp-tool-${tool.name}-safety`}>
          {ro ? '只读' : '写 · 需确认'}
        </span>
        {tool.title && <span className="mcp-pill">{tool.title}</span>}
      </div>
      <p className="mcp-tool-desc">{tool.description || '（这个工具没有说明）'}</p>
      {params.length > 0 && (
        <div className="mcp-tool-params">
          参数：<code>{params.join('、')}</code>
        </div>
      )}
    </div>
  )
}

function ConnectionCard({ conn }: { conn: any }) {
  const clean = sanitize(conn) as Record<string, any>
  if (!clean || typeof clean !== 'object') return null
  const entries = Object.entries(clean).sort((a, b) => {
    const ia = CONN_ORDER.indexOf(a[0])
    const ib = CONN_ORDER.indexOf(b[0])
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib)
  })
  const key = String(clean.key || 'connection')
  return (
    <div className="mcp-conn" data-testid={`mcp-conn-${key}`}>
      <div className="mcp-card-head">
        <span className="mcp-tag">{String(clean.type || '连接')}</span>
        <strong>{String(clean.key || '未命名连接')}</strong>
        {clean.readonly === true && <span className="mcp-pill">只读</span>}
      </div>
      <dl className="mcp-kv">
        {entries.map(([k, v]) => (
          <Fragment key={k}>
            <dt>{CONN_LABELS[k] || k}</dt>
            <dd>{fmtValue(v)}</dd>
          </Fragment>
        ))}
      </dl>
    </div>
  )
}

function PackageView({
  pkg,
  docs,
  tools,
  onOpenDoc,
  onRetry,
}: {
  pkg: PkgState
  docs: DocItem[]
  tools: McpTool[]
  onOpenDoc: (uri: string) => void
  onRetry: () => void
}) {
  if (pkg.loading) {
    return (
      <div className="mcp-panel mcp-state" data-testid="mcp-pkg-loading">
        正在读取数据包…
      </div>
    )
  }
  if (pkg.notReady) {
    return (
      <div className="mcp-callout" data-testid="mcp-pkg-not-ready">
        资源正文接口还没就绪（需要后端加载 MCP-03 的资源读取接口）。目前已发现的工具与资源列在上方；接口上线后，这里会分块展示连接（脱敏）、数据集与表、指标口径、工具和文档。
      </div>
    )
  }
  if (pkg.error) {
    return (
      <div className="mcp-panel">
        <div className="mcp-callout bad" data-testid="mcp-pkg-error">
          数据包没读取出来：{pkg.error}
        </div>
        <button type="button" className="mcp-retry" onClick={onRetry}>
          重试
        </button>
      </div>
    )
  }
  const p: any = pkg.data || {}
  const connections: any[] = Array.isArray(p.connections) ? p.connections : []
  const tables: any[] = Array.isArray(p.datasets) ? p.datasets : Array.isArray(p.tables) ? p.tables : []
  const metrics: any[] = Array.isArray(p.metrics) ? p.metrics : []
  const pkgToolNames: string[] = Array.isArray(p.tools)
    ? p.tools.map((t: any) => (typeof t === 'string' ? t : String(t?.name ?? ''))).filter(Boolean)
    : []
  const toolNames = pkgToolNames.length ? pkgToolNames : tools.map((t) => t.name)
  const hasBlocks = connections.length + tables.length + metrics.length + pkgToolNames.length > 0

  if (!hasBlocks && typeof p.text === 'string' && p.text) {
    return (
      <div className="mcp-panel" data-testid="mcp-pkg-raw">
        <pre className="mcp-doc-text">{p.text}</pre>
      </div>
    )
  }

  return (
    <div data-testid="mcp-pkg">
      {(p.system?.name || p.package_version != null) && (
        <div className="mcp-pkg-meta">
          {p.system?.name && <span>系统：{String(p.system.name)}</span>}
          {p.package_version != null && <span>数据包版本：{String(p.package_version)}</span>}
          {p.system?.env && <span>环境：{String(p.system.env)}</span>}
        </div>
      )}

      <section className="mcp-panel" data-testid="mcp-pkg-connections">
        <h3>
          连接 <span className="mcp-count">{connections.length}</span>
          <span className="mcp-panel-note">已脱敏，不含口令</span>
        </h3>
        {connections.length === 0 ? (
          <div className="mcp-state">数据包里没有连接。</div>
        ) : (
          <div className="mcp-grid-2">
            {connections.map((c, i) => (
              <ConnectionCard key={String(c?.key ?? i)} conn={c} />
            ))}
          </div>
        )}
      </section>

      <section className="mcp-panel" data-testid="mcp-pkg-tables">
        <h3>
          数据集与表 <span className="mcp-count">{tables.length}</span>
        </h3>
        {tables.length === 0 ? (
          <div className="mcp-state">数据包里没有登记数据表。</div>
        ) : (
          <div className="mcp-list">
            {tables.map((t, i) => {
              const org: any = t?.org_fields
              return (
                <div className="mcp-row" key={String(t?.name ?? i)} data-testid={`mcp-table-${t?.name ?? i}`}>
                  <div className="mcp-card-head">
                    <strong>{String(t?.name ?? '—')}</strong>
                    {t?.schema && <span className="mcp-pill">{String(t.schema)}</span>}
                    {t?.connection && <span className="mcp-pill">连接 {String(t.connection)}</span>}
                    {t?.object && <span className="mcp-pill">对象 {String(t.object)}</span>}
                  </div>
                  {t?.description && <p>{String(t.description)}</p>}
                  <div className="mcp-meta-line">
                    {t?.time_field && <span>时间字段：{String(t.time_field)}</span>}
                    {org && typeof org === 'object' && Object.keys(org).length > 0 && (
                      <span>
                        组织字段：
                        {Object.entries(org)
                          .map(([k, v]) => `${k}=${String(v)}`)
                          .join(' · ')}
                      </span>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </section>

      <section className="mcp-panel" data-testid="mcp-pkg-metrics">
        <h3>
          指标口径 <span className="mcp-count">{metrics.length}</span>
        </h3>
        {metrics.length === 0 ? (
          <div className="mcp-state">数据包里没有登记指标。</div>
        ) : (
          <div className="mcp-grid-2">
            {metrics.map((m, i) => {
              const dims: string[] = Array.isArray(m?.dimensions) ? m.dimensions.map(String) : []
              const filters: any[] = Array.isArray(m?.filters) ? m.filters : []
              return (
                <div className="mcp-metric" key={String(m?.code ?? i)} data-testid={`mcp-metric-${m?.code ?? i}`}>
                  <div className="mcp-card-head">
                    <strong>{String(m?.name ?? m?.code ?? '—')}</strong>
                    <code className="mcp-code">{String(m?.code ?? '')}</code>
                    {m?.unit && <span className="mcp-pill">单位 {String(m.unit)}</span>}
                  </div>
                  {m?.definition && <p>{String(m.definition)}</p>}
                  <div className="mcp-meta-line">
                    {m?.formula && <span>口径：{String(m.formula)}</span>}
                    {m?.table && <span>表：{String(m.table)}</span>}
                    {m?.time_field && <span>时间字段：{String(m.time_field)}</span>}
                  </div>
                  {dims.length > 0 && (
                    <div className="mcp-chips">
                      <span className="mcp-k">可分组维度</span>
                      {dims.map((d) => (
                        <span className="mcp-dim" key={d}>
                          {d}
                        </span>
                      ))}
                    </div>
                  )}
                  {filters.length > 0 && (
                    <div className="mcp-meta-line">
                      <span>
                        过滤：
                        {filters
                          .map((f) => `${String(f?.field ?? '')} ${String(f?.op ?? '')} ${String(f?.value ?? '')}`)
                          .join(' · ')}
                      </span>
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        )}
      </section>

      <section className="mcp-panel" data-testid="mcp-pkg-tools">
        <h3>
          工具 <span className="mcp-count">{toolNames.length}</span>
        </h3>
        {toolNames.length === 0 ? (
          <div className="mcp-state">还没有发现工具。</div>
        ) : (
          <div className="mcp-chips">
            {toolNames.map((n) => (
              <code className="mcp-dim" key={n}>
                {n}
              </code>
            ))}
          </div>
        )}
      </section>

      <section className="mcp-panel" data-testid="mcp-pkg-docs">
        <h3>
          文档 <span className="mcp-count">{docs.length}</span>
        </h3>
        {docs.length === 0 ? (
          <div className="mcp-state">数据包里没有登记文档。</div>
        ) : (
          <div className="mcp-list">
            {docs.map((d) => (
              <div className="mcp-row mcp-doc-row" key={d.uri}>
                <div className="mcp-card-head">
                  <code className="mcp-code">{d.uri}</code>
                  <strong>{d.name}</strong>
                </div>
                {d.description && <p>{d.description}</p>}
                <button type="button" className="mcp-read-btn" onClick={() => onOpenDoc(d.uri)}>
                  阅读正文
                </button>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  )
}

export default function SystemsSection() {
  const [services, setServices] = useState<McpService[]>([])
  const [code, setCode] = useState('')
  const [service, setService] = useState<McpService | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [tab, setTab] = useState<TabKey>('tools')
  const [refreshing, setRefreshing] = useState(false)
  const [refreshNote, setRefreshNote] = useState('')
  const [refreshError, setRefreshError] = useState('')
  const [pkg, setPkg] = useState<PkgState>(EMPTY_PKG)
  const [pkgTick, setPkgTick] = useState(0)
  const [docId, setDocId] = useState('')
  const [doc, setDoc] = useState<DocState>(EMPTY_DOC)
  const servicesRef = useRef<McpService[]>([])

  const loadList = useCallback(async () => {
    setLoading(true)
    setLoadError('')
    try {
      const items = await listMcpServices()
      setServices(items)
      servicesRef.current = items
      const first = items.find((s) => s.enabled) || items[0]
      setCode(first?.code || '')
    } catch (e) {
      setLoadError(errMsg(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadList()
  }, [loadList])

  // 选中服务变化：取详情，再取数据包（资源读取接口未就绪时只记录 notReady）。
  useEffect(() => {
    if (!code) return
    let cancelled = false
    setService(servicesRef.current.find((s) => s.code === code) || null)
    setPkg({ ...EMPTY_PKG, loading: true })
    setDoc(EMPTY_DOC)
    setDocId('')
    setRefreshNote('')
    setRefreshError('')
    setPkgTick(0)
    void (async () => {
      let svc = servicesRef.current.find((s) => s.code === code) || null
      try {
        const d = await getMcpService(code)
        if (!cancelled) {
          svc = d
          setService(d)
        }
      } catch {
        /* 列表已有缓存；详情失败不挡数据包读取 */
      }
      if (cancelled) return
      if (!svc) {
        setPkg(EMPTY_PKG)
        return
      }
      const uri = svc.resources.find((r) => /package/i.test(r.uri))?.uri || `${code}://package`
      try {
        const r = await readMcpResource(code, uri)
        if (!cancelled) setPkg({ loading: false, notReady: false, error: '', data: r.json ?? { text: r.text } })
      } catch (e) {
        if (!cancelled) setPkg({ loading: false, notReady: isNotReady(e), error: errMsg(e), data: null })
      }
    })()
    return () => {
      cancelled = true
    }
  }, [code, pkgTick])

  // 列表刷新（例如刷新发现后）同步到当前服务。
  useEffect(() => {
    const s = services.find((x) => x.code === code)
    if (s) setService(s)
  }, [services, code])

  const docs = useMemo<DocItem[]>(() => {
    const map = new Map<string, DocItem>()
    for (const r of service?.resources || []) {
      if (/\/docs\//.test(r.uri)) {
        map.set(r.uri, { uri: r.uri, name: r.title || r.name || r.uri, description: r.description || '' })
      }
    }
    const p: any = pkg.data
    if (Array.isArray(p?.docs)) {
      for (const d of p.docs) {
        if (d?.id == null) continue
        const uri = `suizhou://docs/${d.id}`
        map.set(uri, {
          uri,
          name: String(d.name || d.title || uri),
          description: String(d.description || ''),
        })
      }
    }
    if (map.size === 0 && code === 'suizhou') {
      for (const d of SUZHOU_KNOWN_DOCS) map.set(d.uri, d)
    }
    return [...map.values()]
  }, [service, pkg.data, code])

  const resources = useMemo<ResChip[]>(() => {
    const map = new Map<string, ResChip>()
    for (const r of service?.resources || []) {
      map.set(r.uri, {
        uri: r.uri,
        label: r.title || r.name || r.uri,
        kind: /package/i.test(r.uri) ? 'package' : 'doc',
      })
    }
    for (const d of docs) {
      if (!map.has(d.uri)) map.set(d.uri, { uri: d.uri, label: d.name, kind: 'doc' })
    }
    return [...map.values()]
  }, [service, docs])

  const openDoc = useCallback(
    async (uri: string) => {
      setTab('docs')
      setDocId(uri)
      setDoc({ ...EMPTY_DOC, loading: true })
      try {
        const r = await readMcpResource(code, uri)
        setDoc({ loading: false, notReady: false, error: '', text: r.text || (r.json ? JSON.stringify(r.json, null, 2) : '') })
      } catch (e) {
        setDoc({ loading: false, notReady: isNotReady(e), error: errMsg(e), text: '' })
      }
    },
    [code]
  )

  // 进入文档页且还没选文档时，默认打开第一篇。
  useEffect(() => {
    if (tab !== 'docs' || docs.length === 0) return
    if (docId && docs.some((d) => d.uri === docId)) return
    void openDoc(docs[0].uri)
  }, [tab, docs, docId, openDoc])

  const onRefresh = async () => {
    if (!code || refreshing) return
    setRefreshing(true)
    setRefreshNote('')
    setRefreshError('')
    try {
      const r = await refreshMcpService(code)
      const merged = { ...r.service, tools: r.tools, resources: r.resources }
      setServices((prev) => {
        const next = prev.map((s) => (s.code === code ? { ...s, ...merged } : s))
        servicesRef.current = next
        return next
      })
      setService((prev) => (prev && prev.code === code ? { ...prev, ...merged } : prev))
      setRefreshNote(
        `发现已刷新 · ${r.tools.length} 个工具 · ${r.resources.length} 个资源` +
          (r.server?.name ? ` · ${r.server.name}${r.server.version ? ' ' + r.server.version : ''}` : '')
      )
      if (r.resources_error) setRefreshError(`资源列表有错误：${r.resources_error}`)
    } catch (e) {
      setRefreshError(errMsg(e))
    } finally {
      setRefreshing(false)
    }
  }

  let body: ReactNode
  if (loading) {
    body = (
      <div className="mcp-panel mcp-state" data-testid="mcp-loading">
        正在读取业务系统…
      </div>
    )
  } else if (loadError) {
    body = (
      <div className="mcp-panel">
        <div className="mcp-callout bad" data-testid="mcp-error">
          业务系统没加载出来：{loadError}
        </div>
        <button type="button" className="mcp-retry" onClick={() => void loadList()}>
          重试
        </button>
      </div>
    )
  } else if (services.length === 0) {
    body = (
      <div className="mcp-panel mcp-state" data-testid="mcp-empty">
        还没有登记 MCP 服务。业务系统以 MCP 服务接入后，会在这里显示它的地址、工具、资源和数据包。
      </div>
    )
  } else if (!service) {
    body = <div className="mcp-panel mcp-state">正在读取业务系统…</div>
  } else {
    const resourceReady = pkg.loading ? 'loading' : pkg.notReady ? 'false' : 'true'
    const chipList = resources.map((r) => {
      const short = r.uri.replace(/^[a-z0-9+.-]+:\/\//i, '')
      const testid = `mcp-res-${short.replace(/[^a-zA-Z0-9]+/g, '-').replace(/^-+|-+$/g, '')}`
      return (
        <button
          key={r.uri}
          type="button"
          className="mcp-res-chip"
          title={r.label}
          data-testid={testid}
          onClick={() => {
            if (r.kind === 'package') setTab('package')
            else void openDoc(r.uri)
          }}
        >
          {r.uri}
        </button>
      )
    })
    body = (
      <div data-testid="mcp-systems" data-resource-ready={resourceReady}>
        {services.length > 1 && (
          <div className="ws-tabs mcp-tabs" role="tablist" aria-label="MCP 服务">
            {services.map((s) => (
              <button
                key={s.code}
                type="button"
                role="tab"
                aria-selected={s.code === code}
                className={s.code === code ? 'active' : ''}
                onClick={() => setCode(s.code)}
                data-testid={`mcp-service-${s.code}`}
              >
                {s.name}
              </button>
            ))}
          </div>
        )}

        <div className="mcp-hero">
          <div className="mcp-hero-main">
            <span className="mcp-hero-ico" aria-hidden>
              系
            </span>
            <div style={{ minWidth: 0 }}>
              <div className="mcp-hero-title">
                <h2 data-testid="mcp-service-name">{service.name}</h2>
                <span className={`mcp-status ${service.enabled ? 'on' : 'off'}`} data-testid="mcp-status">
                  {service.enabled ? '已启用' : '已停用'}
                </span>
                <span className="mcp-code">{service.code}</span>
              </div>
              <div className="mcp-hero-meta">
                <span className="mcp-k">MCP 地址</span>
                <code className="mcp-endpoint" data-testid="mcp-endpoint">
                  {service.endpoint || '—'}
                </code>
              </div>
              <div className="mcp-hero-meta">
                <span className="mcp-k">最近发现</span>
                <span data-testid="mcp-last-discovery">{fmtTime(service.last_discovery_at)}</span>
                <span className="mcp-k">工具</span>
                <span>{service.tools.length}</span>
                <span className="mcp-k">资源</span>
                <span>{resources.length}</span>
              </div>
              {service.last_error && (
                <div className="mcp-callout bad" data-testid="mcp-last-error" style={{ marginTop: 10 }}>
                  上次发现报错：{service.last_error}
                </div>
              )}
            </div>
          </div>
          <button
            type="button"
            className="mcp-refresh"
            onClick={() => void onRefresh()}
            disabled={refreshing}
            data-testid="mcp-refresh"
          >
            <ReloadOutlined spin={refreshing} /> {refreshing ? '正在发现…' : '刷新发现'}
          </button>
        </div>

        {refreshNote && (
          <div className="mcp-note ok" data-testid="mcp-refresh-note">
            {refreshNote}
          </div>
        )}
        {refreshError && (
          <div className="mcp-note bad" data-testid="mcp-refresh-error">
            {refreshError}
          </div>
        )}

        <div className="mcp-res-block" data-testid="mcp-resources">
          <div className="mcp-res-title">已发现的资源（点开查看）</div>
          <div className="mcp-res-list">
            {chipList.length > 0 ? chipList : <span className="mcp-res-empty">还没有发现资源；点右上角「刷新发现」。</span>}
          </div>
        </div>

        <div className="ws-tabs mcp-tabs" role="tablist" aria-label="业务系统">
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'tools'}
            className={tab === 'tools' ? 'active' : ''}
            onClick={() => setTab('tools')}
            data-testid="mcp-tab-tools"
          >
            工具 <span className="mcp-tab-count">{service.tools.length}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'package'}
            className={tab === 'package' ? 'active' : ''}
            onClick={() => setTab('package')}
            data-testid="mcp-tab-package"
          >
            数据包与连接
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'docs'}
            className={tab === 'docs' ? 'active' : ''}
            onClick={() => setTab('docs')}
            data-testid="mcp-tab-docs"
          >
            文档 <span className="mcp-tab-count">{docs.length}</span>
          </button>
        </div>

        {tab === 'tools' && (
          <div className="mcp-tools" data-testid="mcp-tools">
            {service.tools.length === 0 ? (
              <div className="mcp-panel mcp-state">还没有发现工具；点右上角「刷新发现」。</div>
            ) : (
              service.tools.map((t) => <ToolCard key={t.name} tool={t} />)
            )}
          </div>
        )}

        {tab === 'package' && (
          <PackageView
            pkg={pkg}
            docs={docs}
            tools={service.tools}
            onOpenDoc={(uri) => void openDoc(uri)}
            onRetry={() => setPkgTick((n) => n + 1)}
          />
        )}

        {tab === 'docs' && (
          <div className="mcp-docs" data-testid="mcp-docs">
            <div className="mcp-doc-list">
              {docs.length === 0 ? (
                <div className="mcp-panel mcp-state">没有发现文档资源。</div>
              ) : (
                docs.map((d) => {
                  const short = d.uri.split('/').pop() || d.uri
                  const testid = `mcp-doc-item-${short.replace(/[^a-zA-Z0-9]+/g, '-')}`
                  return (
                    <button
                      key={d.uri}
                      type="button"
                      className={`mcp-doc-item${docId === d.uri ? ' active' : ''}`}
                      onClick={() => void openDoc(d.uri)}
                      data-testid={testid}
                    >
                      <span className="mcp-doc-uri">{d.uri}</span>
                      <strong>{d.name}</strong>
                      {d.description && <span className="mcp-doc-desc">{d.description}</span>}
                    </button>
                  )
                })
              )}
            </div>
            <div className="mcp-doc-reader" data-testid="mcp-doc-reader">
              {!docId ? (
                <div className="mcp-state">点左边的文档开始阅读。</div>
              ) : doc.loading ? (
                <div className="mcp-state" data-testid="mcp-doc-loading">
                  正在读取文档…
                </div>
              ) : doc.notReady ? (
                <div className="mcp-callout" data-testid="mcp-doc-not-ready">
                  资源正文接口还没就绪，暂时读不到 {docId} 的正文；接口上线后这里会显示原文。
                </div>
              ) : doc.error ? (
                <div className="mcp-callout bad" data-testid="mcp-doc-error">
                  文档没读取出来：{doc.error}
                </div>
              ) : (
                <>
                  <div className="mcp-reader-head">
                    <span className="mcp-code">{docId}</span>
                    {docs.find((d) => d.uri === docId)?.name && <strong>{docs.find((d) => d.uri === docId)?.name}</strong>}
                  </div>
                  <pre className="mcp-doc-text" data-testid="mcp-doc-text">
                    {doc.text || '（文档内容为空）'}
                  </pre>
                </>
              )}
            </div>
          </div>
        )}
      </div>
    )
  }

  return (
    <SectionShell
      title="业务系统"
      subtitle="对外每个业务系统 = 一个 MCP 服务。MCP 地址、工具、资源、数据包和文档都在这一处查看；平台不再直连业务库。"
      testid="workbench-systems"
    >
      {body}
    </SectionShell>
  )
}
