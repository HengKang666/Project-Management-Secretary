import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import {
  Alert,
  App,
  Button,
  Collapse,
  Descriptions,
  Empty,
  Grid,
  Popconfirm,
  Space,
  Spin,
  Table,
  Tabs,
  Tag,
  Typography,
} from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import SectionShell from './SectionShell'
import ToolConfigTable, { toolConfigsFromService } from './ToolConfigTable'
import {
  deleteMcpService,
  getMcpService,
  listMcpToolConfigs,
  readMcpResource,
  refreshMcpService,
  updateMcpService,
  type McpResource,
  type McpService,
  type McpToolConfig,
} from '../../api/admin/mcp'

const AUTH_LABELS: Record<string, string> = {
  user_delegated: '当前用户随州登录态',
  none: '无',
}

const SENSITIVE_KEY =
  /^(password|passwd|pwd|secret|token|access_token|refresh_token|authorization|api_key|apikey|client_secret|password_hash)$/i

function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

function fmtTime(iso?: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

function sanitize(v: any): any {
  if (Array.isArray(v)) return v.map(sanitize)
  if (v && typeof v === 'object') {
    const out: Record<string, unknown> = {}
    for (const [k, val] of Object.entries(v)) {
      if (SENSITIVE_KEY.test(k)) out[k] = '••••••'
      else out[k] = sanitize(val)
    }
    return out
  }
  return v
}

function packageRoot(d: any): any {
  if (!d || typeof d !== 'object') return {}
  if (d.package && typeof d.package === 'object' && (d.package.datasets || d.package.metrics || d.package.tables)) {
    return { ...d, ...d.package }
  }
  return d
}

function orgText(org: any): string {
  if (!org || typeof org !== 'object') return ''
  return Object.entries(org)
    .map(([k, v]) => `${k}=${String(v)}`)
    .join(' · ')
}

function fieldText(fields: any): string {
  if (!Array.isArray(fields)) return ''
  return fields
    .map((f) => {
      if (typeof f === 'string') return f
      if (!f || typeof f !== 'object') return ''
      const name = String(f.name || f.field || '')
      const cn = String(f.cn_name || f.label || f.title || '')
      const desc = String(f.description || f.desc || '')
      return `${name}${cn ? `（${cn}）` : ''}${desc ? `：${desc}` : ''}`
    })
    .filter(Boolean)
    .join('；')
}

function PackageData({
  pkg,
  onRetry,
}: {
  pkg: { loading: boolean; error: string; data: any | null }
  onRetry: () => void
}): ReactNode {
  if (pkg.loading) return <Spin style={{ display: 'block', padding: 24 }} />
  if (pkg.error) {
    return (
      <Alert
        type="error"
        showIcon
        message={`数据包读取失败：${pkg.error}`}
        action={
          <Button size="small" onClick={onRetry}>
            重试
          </Button>
        }
        data-testid="sys-pkg-error"
      />
    )
  }
  const p = packageRoot(pkg.data)
  const datasets: any[] = Array.isArray(p.datasets) ? p.datasets : Array.isArray(p.tables) ? p.tables : []
  const metrics: any[] = Array.isArray(p.metrics) ? p.metrics : []
  const connections: any[] = Array.isArray(p.connections) ? p.connections : []
  const rawText = typeof p.text === 'string' ? p.text : ''

  if (datasets.length === 0 && metrics.length === 0) {
    return (
      <>
        <Empty description="数据包里没有数据集和指标" />
        {rawText && (
          <Collapse
            items={[{ key: 'raw', label: '数据包原文', children: <pre style={{ whiteSpace: 'pre-wrap' }}>{rawText}</pre> }]}
          />
        )}
      </>
    )
  }

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }}>
      <div>
        <Typography.Title level={5}>数据集（{datasets.length}）</Typography.Title>
        <Table<any>
          rowKey={(d) => String(d?.name ?? d?.table ?? d?.object ?? JSON.stringify(d))}
          size="small"
          pagination={false}
          scroll={{ x: 720 }}
          dataSource={datasets}
          data-testid="sys-datasets"
          expandable={{
            expandedRowRender: (d) => (
              <Descriptions size="small" column={2} bordered>
                <Descriptions.Item label="技术标识">{String(d.name || d.table || '—')}</Descriptions.Item>
                <Descriptions.Item label="数据库对象">{String(d.object || '—')}</Descriptions.Item>
                <Descriptions.Item label="连接">{String(d.connection || '—')}</Descriptions.Item>
                <Descriptions.Item label="组织字段">{orgText(d.org_fields) || '—'}</Descriptions.Item>
                <Descriptions.Item label="字段" span={2}>
                  {fieldText(d.fields) || '—'}
                </Descriptions.Item>
              </Descriptions>
            ),
          }}
          columns={[
            {
              title: '数据集',
              render: (_, d) => (
                <span>
                  {String(d.cn_name || d.title || d.name || d.table || '—')}
                </span>
              ),
            },
            { title: '用途', render: (_, d) => String(d.description || '—') },
            { title: '时间字段', width: 160, render: (_, d) => String(d.time_field || '—') },
          ]}
        />
      </div>

      <div>
        <Typography.Title level={5}>指标口径（{metrics.length}）</Typography.Title>
        <Table<any>
          rowKey={(m) => String(m?.code ?? m?.name ?? JSON.stringify(m))}
          size="small"
          pagination={false}
          scroll={{ x: 720 }}
          dataSource={metrics}
          data-testid="sys-metrics"
          expandable={{
            expandedRowRender: (m) => {
              const dims: string[] = Array.isArray(m?.dimensions) ? m.dimensions.map(String) : []
              const filters: any[] = Array.isArray(m?.filters) ? m.filters : []
              return (
                <Descriptions size="small" column={2} bordered>
                  <Descriptions.Item label="指标编码">{String(m.code || '—')}</Descriptions.Item>
                  <Descriptions.Item label="来源表">{String(m.table || '—')}</Descriptions.Item>
                  <Descriptions.Item label="口径公式" span={2}>
                    {String(m.formula || '—')}
                  </Descriptions.Item>
                  <Descriptions.Item label="时间字段">{String(m.time_field || '—')}</Descriptions.Item>
                  <Descriptions.Item label="可分组维度">{dims.join('、') || '—'}</Descriptions.Item>
                  <Descriptions.Item label="过滤条件" span={2}>
                    {filters.length
                      ? filters
                          .map((f) => `${String(f?.field ?? '')} ${String(f?.op ?? '')} ${String(f?.value ?? '')}`)
                          .join('；')
                      : '—'}
                  </Descriptions.Item>
                </Descriptions>
              )
            },
          }}
          columns={[
            {
              title: '指标',
              render: (_, m) => (
                <Space size={4}>
                  <span>{String(m.name || m.title || m.code || '—')}</span>
                  {m.code && <code>{String(m.code)}</code>}
                </Space>
              ),
            },
            {
              title: '口径',
              render: (_, m) => String(m.definition || m.description || m.formula || '—'),
            },
            { title: '单位', width: 90, render: (_, m) => String(m.unit || '—') },
          ]}
        />
      </div>

      {connections.length > 0 && (
        <Collapse
          items={[
            {
              key: 'conn',
              label: `技术细节（连接 ${connections.length}）`,
              children: (
                <pre style={{ whiteSpace: 'pre-wrap', margin: 0 }} data-testid="sys-connections">
                  {JSON.stringify(sanitize(connections), null, 2)}
                </pre>
              ),
            },
          ]}
        />
      )}
    </Space>
  )
}

function docListOf(service: McpService | null, pkgData: any): McpResource[] {
  if (!service) return []
  const map = new Map<string, McpResource>()
  for (const r of service.resources || []) {
    if (/\/docs\//.test(r.uri)) map.set(r.uri, r)
  }
  const p = packageRoot(pkgData)
  if (Array.isArray(p?.docs)) {
    const scheme = (service.resources || []).find((r) => /package/i.test(r.uri))?.uri.split('://')[0] || service.code
    for (const d of p.docs) {
      if (d?.id == null) continue
      const uri = `${scheme}://docs/${d.id}`
      if (!map.has(uri)) {
        map.set(uri, {
          uri,
          name: String(d.name || d.title || uri),
          title: String(d.title || d.name || uri),
          description: String(d.description || ''),
        })
      }
    }
  }
  return [...map.values()]
}

export default function SystemDetail() {
  const { code = '' } = useParams()
  const navigate = useNavigate()
  const { message } = App.useApp()
  const screens = Grid.useBreakpoint()
  const span2 = screens.md ? 2 : 1

  const [service, setService] = useState<McpService | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [tools, setTools] = useState<McpToolConfig[]>([])
  const [toolsError, setToolsError] = useState('')
  const [refreshing, setRefreshing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [refreshNote, setRefreshNote] = useState('')
  const [refreshError, setRefreshError] = useState('')
  const [pkg, setPkg] = useState<{ loading: boolean; error: string; data: any | null }>({
    loading: false,
    error: '',
    data: null,
  })
  const [pkgTick, setPkgTick] = useState(0)
  const [tab, setTab] = useState('overview')
  const [docUri, setDocUri] = useState('')
  const [doc, setDoc] = useState<{ loading: boolean; error: string; text: string }>({
    loading: false,
    error: '',
    text: '',
  })

  const load = useCallback(async () => {
    setLoading(true)
    setLoadError('')
    try {
      const svc = await getMcpService(code)
      setService(svc)
      try {
        const list = await listMcpToolConfigs(code)
        setTools(list)
        setToolsError('')
      } catch (e) {
        setTools(toolConfigsFromService(svc))
        setToolsError(errMsg(e))
      }
    } catch (e) {
      setLoadError(errMsg(e))
    } finally {
      setLoading(false)
    }
  }, [code])

  useEffect(() => {
    void load()
  }, [load])

  // 读取数据包（资源接口；失败时在页面上显示原因）。
  useEffect(() => {
    if (!service) return
    let cancelled = false
    const uri = (service.resources || []).find((r) => /package/i.test(r.uri))?.uri || `${service.code}://package`
    setPkg({ loading: true, error: '', data: null })
    void readMcpResource(service.code, uri)
      .then((r) => {
        if (!cancelled) setPkg({ loading: false, error: '', data: r.json ?? { text: r.text } })
      })
      .catch((e) => {
        if (!cancelled) setPkg({ loading: false, error: errMsg(e), data: null })
      })
    return () => {
      cancelled = true
    }
  }, [service, pkgTick])

  const docs = useMemo(() => docListOf(service, pkg.data), [service, pkg.data])

  const openDoc = useCallback(
    async (uri: string) => {
      setDocUri(uri)
      setDoc({ loading: true, error: '', text: '' })
      try {
        const r = await readMcpResource(code, uri)
        setDoc({ loading: false, error: '', text: r.text || (r.json ? JSON.stringify(r.json, null, 2) : '') })
      } catch (e) {
        setDoc({ loading: false, error: errMsg(e), text: '' })
      }
    },
    [code]
  )

  useEffect(() => {
    if (tab === 'docs' && !docUri && docs.length > 0) void openDoc(docs[0].uri)
  }, [tab, docs, docUri, openDoc])

  const onRefresh = async () => {
    if (refreshing) return
    setRefreshing(true)
    setRefreshNote('')
    setRefreshError('')
    try {
      const r = await refreshMcpService(code)
      const merged: McpService = {
        ...(service as McpService),
        ...r.service,
        tools: r.tools,
        resources: r.resources,
      }
      setService(merged)
      const added = r.diff?.added?.length || 0
      const changed = r.diff?.changed?.length || 0
      const removed = r.diff?.removed?.length || 0
      setRefreshNote(
        `发现 ${r.tools.length} 个工具、${r.resources.length} 个资源` +
          (added || changed || removed ? `（新增 ${added} / 变更 ${changed} / 消失 ${removed}）` : '')
      )
      if (r.resources_error) setRefreshError(`资源列表有错误：${r.resources_error}`)
      await load()
    } catch (e) {
      setRefreshError(errMsg(e))
    } finally {
      setRefreshing(false)
    }
  }

  const toggleEnabled = async () => {
    if (!service) return
    setBusy(true)
    try {
      await updateMcpService(service.code, { enabled: !service.enabled })
      message.success(service.enabled ? '已停用' : '已启用')
      await load()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setBusy(false)
    }
  }

  const remove = async () => {
    if (!service) return
    setBusy(true)
    try {
      await deleteMcpService(service.code)
      message.success('已删除')
      navigate('/workbench/systems')
    } catch (e) {
      message.error(errMsg(e))
      setBusy(false)
    }
  }

  if (loading) {
    return (
      <SectionShell title={code} testid="workbench-systems">
        <Spin />
      </SectionShell>
    )
  }

  if (loadError || !service) {
    return (
      <SectionShell title={code} testid="workbench-systems">
        <Alert
          type="error"
          showIcon
          message={`业务系统加载失败：${loadError || '没有找到这个业务系统'}`}
          action={
            <Button size="small" onClick={() => void load()}>
              重试
            </Button>
          }
          data-testid="sys-detail-error"
        />
      </SectionShell>
    )
  }

  return (
    <SectionShell
      title={service.name}
      testid="workbench-systems"
      right={
        <Space wrap>
          <Button
            icon={<ReloadOutlined />}
            loading={refreshing}
            onClick={() => void onRefresh()}
            data-testid="sys-refresh"
          >
            刷新发现
          </Button>
          <Button loading={busy} onClick={() => void toggleEnabled()} data-testid="sys-detail-toggle">
            {service.enabled ? '停用' : '启用'}
          </Button>
          <Popconfirm
            title={`删除「${service.name}」？工具配置会一并删除。`}
            okText="删除"
            cancelText="取消"
            okButtonProps={{ danger: true }}
            onConfirm={() => void remove()}
          >
            <Button danger loading={busy} data-testid="sys-detail-delete">
              删除
            </Button>
          </Popconfirm>
        </Space>
      }
    >
      <div style={{ marginBottom: 12 }}>
        <Link to="/workbench/systems" data-testid="sys-back-list">
          业务系统
        </Link>
      </div>

      {refreshNote && (
        <Alert type="success" showIcon message={refreshNote} style={{ marginBottom: 12 }} data-testid="sys-refresh-note" />
      )}
      {refreshError && (
        <Alert type="error" showIcon message={`刷新发现失败：${refreshError}`} style={{ marginBottom: 12 }} data-testid="sys-refresh-error" />
      )}
      {toolsError && (
        <Alert
          type="warning"
          showIcon
          message={`工具配置接口不可用，下面显示的是发现缓存：${toolsError}`}
          style={{ marginBottom: 12 }}
          data-testid="sys-tools-error"
        />
      )}

      <Tabs
        activeKey={tab}
        onChange={setTab}
        items={[
          {
            key: 'overview',
            label: <span data-testid="sys-tab-overview">概览</span>,
            children: (
              <Descriptions bordered size="small" column={span2} data-testid="sys-overview">
                <Descriptions.Item label="名称">{service.name}</Descriptions.Item>
                <Descriptions.Item label="系统标识">
                  <code>{service.code}</code>
                </Descriptions.Item>
                <Descriptions.Item label="说明" span={span2}>
                  {service.description || '—'}
                </Descriptions.Item>
                <Descriptions.Item label="负责人">{service.owner || '—'}</Descriptions.Item>
                <Descriptions.Item label="认证方式">
                  {AUTH_LABELS[service.auth_mode || ''] || service.auth_mode || '—'}
                </Descriptions.Item>
                <Descriptions.Item label="MCP 地址" span={span2}>
                  <code>{service.endpoint}</code>
                </Descriptions.Item>
                <Descriptions.Item label="状态">
                  <Tag color={service.enabled ? 'green' : 'default'}>{service.enabled ? '已启用' : '已停用'}</Tag>
                </Descriptions.Item>
                <Descriptions.Item label="最近发现">{fmtTime(service.last_discovery_at)}</Descriptions.Item>
                <Descriptions.Item label="工具">
                  {service.enabled_tool_count ?? 0} 个已启用 / {service.tools.length} 个已发现
                </Descriptions.Item>
                <Descriptions.Item label="文档">{pkg.loading ? '加载中…' : `${docs.length} 篇`}</Descriptions.Item>
                {service.last_error && (
                  <Descriptions.Item label="上次发现报错" span={span2}>
                    <Typography.Text type="danger">{service.last_error}</Typography.Text>
                  </Descriptions.Item>
                )}
              </Descriptions>
            ),
          },
          {
            key: 'tools',
            label: <span data-testid="sys-tab-tools">工具（{tools.length}）</span>,
            children: <ToolConfigTable serviceCode={service.code} items={tools} onSaved={setTools} />,
          },
          {
            key: 'data',
            label: <span data-testid="sys-tab-data">数据与口径</span>,
            children: <PackageData pkg={pkg} onRetry={() => setPkgTick((n) => n + 1)} />,
          },
          {
            key: 'docs',
            label: <span data-testid="sys-tab-docs">文档（{docs.length}）</span>,
            children: (
              <Space direction="vertical" size={12} style={{ width: '100%' }}>
                {docs.length === 0 ? (
                  <Empty description="没有发现文档资源" />
                ) : (
                  <Space wrap>
                    {docs.map((d) => (
                      <Button
                        key={d.uri}
                        type={docUri === d.uri ? 'primary' : 'default'}
                        onClick={() => void openDoc(d.uri)}
                        data-testid={`sys-doc-${d.uri.split('/').pop()}`}
                      >
                        {d.title || d.name || d.uri}
                      </Button>
                    ))}
                  </Space>
                )}
                {docUri && (
                  <div>
                    <Typography.Text strong>{docs.find((d) => d.uri === docUri)?.title || docUri}</Typography.Text>
                    {doc.loading ? (
                      <Spin style={{ display: 'block', padding: 16 }} />
                    ) : doc.error ? (
                      <Alert type="error" showIcon message={`文档读取失败：${doc.error}`} style={{ marginTop: 8 }} />
                    ) : (
                      <pre style={{ whiteSpace: 'pre-wrap', marginTop: 8 }} data-testid="sys-doc-text">
                        {doc.text || '（文档内容为空）'}
                      </pre>
                    )}
                  </div>
                )}
              </Space>
            ),
          },
        ]}
      />
    </SectionShell>
  )
}
