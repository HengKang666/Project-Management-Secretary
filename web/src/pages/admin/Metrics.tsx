import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  Alert,
  App,
  Button,
  Card,
  Descriptions,
  Drawer,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import Page from '../../components/ui/Page'
import PageState from '../../components/ui/PageState'
import { useAuth } from '../../store/auth'
import { datasetAdminApi, type DatasetField, type DatasetRow } from '../../api/admin/datasets'
import {
  ACCEPT_SCOPES,
  ACCEPT_SCOPE_LABEL,
  FILTER_OPS,
  METRIC_STATUSES,
  METRIC_STATUS_COLOR,
  METRIC_STATUS_LABEL,
  VERSION_STATUS_COLOR,
  VERSION_STATUS_LABEL,
  metricAdminApi,
  type AcceptanceCheck,
  type AcceptanceQuestion,
  type AcceptanceRun,
  type MetricDef,
  type MetricDetail,
  type MetricVersion,
  type MetricVersionInput,
} from '../../api/admin/metrics'

const { Text } = Typography
const PAGE_SIZE = 20
const METRIC_CODE_RE = /^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$/

const fmt = (v?: string | null) => {
  if (!v) return '—'
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return v
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
const errText = (e: any) => e?.message || '请稍后再试'
const short = (v: string, n = 8) => (v ? v.slice(0, n) : '—')

export default function Metrics() {
  const navigate = useNavigate()
  const [tab, setTab] = useState('metrics')
  return (
    <Page
      title="指标口径"
      extra={
        <Space>
          <Button onClick={() => navigate('/admin/sources')}>数据源</Button>
          <Button onClick={() => navigate('/admin/fields')}>数据集 / 字段</Button>
          <Button onClick={() => navigate('/admin/rules')}>规则</Button>
          <Button onClick={() => navigate('/admin/tools')}>工具登记</Button>
          <Button onClick={() => navigate('/admin/feedback')}>反馈队列</Button>
          <Button onClick={() => navigate('/admin/eval')}>评测</Button>
        </Space>
      }
    >
      <div data-testid="admin-metrics">
        <p className="page-sub">
          指标口径、版本与验收问题；口径改完先存草稿，确认并发布后才用于问数。秘书回答时会标注口径与来源系统。
        </p>
        <Tabs
          activeKey={tab}
          onChange={setTab}
          items={[
            { key: 'metrics', label: '指标口径', children: <MetricsTab /> },
            { key: 'acceptance', label: '验收问题', children: <AcceptanceTab /> },
          ]}
        />
      </div>
    </Page>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 指标列表
// ══════════════════════════════════════════════════════════════════════

function MetricsTab() {
  const { message } = App.useApp()
  const [rows, setRows] = useState<MetricDef[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [page, setPage] = useState(1)
  const [statusFilter, setStatusFilter] = useState('')
  const [q, setQ] = useState('')
  const [datasets, setDatasets] = useState<DatasetRow[]>([])
  const [datasetsErr, setDatasetsErr] = useState('')

  const [drawerId, setDrawerId] = useState<number | null>(null)
  const [drawerRefresh, setDrawerRefresh] = useState(0)
  const [formOpen, setFormOpen] = useState(false)
  const [formMetric, setFormMetric] = useState<MetricDef | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const params: { status?: string; q?: string; limit: number; offset: number } = {
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
      }
      if (statusFilter) params.status = statusFilter
      if (q.trim()) params.q = q.trim()
      const r = await metricAdminApi.list(params)
      setRows(r.items ?? [])
      setTotal(r.total ?? 0)
      setError(null)
    } catch (e: any) {
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [page, statusFilter, q])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    datasetAdminApi
      .list({ limit: 100 })
      .then((r) => setDatasets(r.items ?? []))
      .catch((e) => setDatasetsErr(errText(e)))
  }, [])

  const onChanged = useCallback(() => {
    void load()
    setDrawerRefresh((n) => n + 1)
  }, [load])

  const cols: ColumnsType<MetricDef> = [
    {
      title: '编码 / 名称',
      dataIndex: 'code',
      width: 230,
      render: (v: string, r) => (
        <Space direction="vertical" size={0}>
          <Text strong>{v}</Text>
          {r.name && (
            <Text type="secondary" style={{ fontSize: 12 }}>
              {r.name}
            </Text>
          )}
        </Space>
      ),
    },
    { title: '分类', dataIndex: 'category', width: 100, render: (v: string) => v || '—' },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (v: string) => <Tag color={METRIC_STATUS_COLOR[v] ?? 'default'}>{METRIC_STATUS_LABEL[v] ?? v}</Tag>,
    },
    { title: '负责人', dataIndex: 'owner_login', width: 110, render: (v: string) => v || '—' },
    {
      title: '当前版本',
      key: 'current',
      width: 100,
      render: (_: unknown, r) => (r.current_version_no ? `v${r.current_version_no}` : '—'),
    },
    { title: '单位', dataIndex: 'unit', width: 80, render: (v: string | null | undefined) => v || '—' },
    { title: '更新时间', dataIndex: 'updated_at', width: 140, render: (v: string | null) => fmt(v) },
    {
      title: '操作',
      key: 'action',
      width: 150,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Space size={4}>
          <Button
            size="small"
            onClick={(e) => {
              e.stopPropagation()
              setDrawerId(r.id)
            }}
          >
            详情 / 版本
          </Button>
          <Button
            size="small"
            onClick={(e) => {
              e.stopPropagation()
              setFormMetric(r)
              setFormOpen(true)
            }}
          >
            编辑
          </Button>
        </Space>
      ),
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = (
      <div data-testid="metrics-forbidden">
        <PageState kind="forbidden" text="没有权限访问指标口径" hint="需要功能码 office.admin.config；请联系管理员。" />
      </div>
    )
  } else if (error && rows.length === 0) {
    body = (
      <div data-testid="metrics-error">
        <PageState kind="error" text="指标没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="metrics-empty">
        <PageState
          kind="empty"
          text={statusFilter || q.trim() ? '没有符合条件的指标' : '还没有指标口径'}
          hint="新建指标后，在详情里创建版本 → 责任人确认 → 发布。"
          extra={
            <Button
              type="primary"
              onClick={() => {
                setFormMetric(null)
                setFormOpen(true)
              }}
            >
              新建指标
            </Button>
          }
        />
      </div>
    )
  } else {
    body = (
      <>
        {error && (
          <Alert
            type="error"
            showIcon
            style={{ marginBottom: 12 }}
            message={error.msg}
            action={
              <Button size="small" onClick={() => void load()}>
                重试
              </Button>
            }
          />
        )}
        <Table<MetricDef>
          size="small"
          rowKey="id"
          loading={loading}
          columns={cols}
          dataSource={rows}
          scroll={{ x: 1000 }}
          pagination={{
            current: page,
            pageSize: PAGE_SIZE,
            total,
            showSizeChanger: false,
            showTotal: (n) => `共 ${n} 条`,
            onChange: (p) => setPage(p),
          }}
          onRow={(r) => ({ onClick: () => setDrawerId(r.id), style: { cursor: 'pointer' } })}
        />
      </>
    )
  }

  return (
    <div data-testid="metrics-tab">
      <Card size="small" style={{ marginBottom: 12 }}>
        <Space wrap size={[10, 10]}>
          <Select
            allowClear
            placeholder="状态"
            style={{ width: 130 }}
            value={statusFilter || undefined}
            aria-label="指标按状态筛选"
            onChange={(v) => {
              setPage(1)
              setStatusFilter(v ?? '')
            }}
            options={METRIC_STATUSES.map((s) => ({ value: s, label: METRIC_STATUS_LABEL[s] }))}
          />
          <Input.Search
            allowClear
            placeholder="搜索编码 / 名称"
            style={{ width: 240 }}
            value={q}
            aria-label="搜索指标"
            onChange={(e) => {
              setPage(1)
              setQ(e.target.value)
            }}
          />
          <Button onClick={() => void load()} loading={loading}>
            刷新
          </Button>
          <Button
            type="primary"
            data-testid="metric-create"
            onClick={() => {
              setFormMetric(null)
              setFormOpen(true)
            }}
          >
            新建指标
          </Button>
          {datasetsErr && (
            <Text type="secondary" style={{ fontSize: 12 }}>
              数据集下拉加载失败：{datasetsErr}
            </Text>
          )}
        </Space>
      </Card>

      <Card size="small" title={`指标口径（共 ${total} 条）`}>
        {body}
      </Card>

      <MetricFormModal
        open={formOpen}
        metric={formMetric}
        onClose={() => setFormOpen(false)}
        onSaved={async () => {
          setFormOpen(false)
          message.success('指标已保存')
          onChanged()
        }}
      />

      <MetricDrawer
        metricId={drawerId}
        refreshKey={drawerRefresh}
        datasets={datasets}
        onClose={() => setDrawerId(null)}
        onChanged={onChanged}
        onEdit={(m) => {
          setFormMetric(m)
          setFormOpen(true)
        }}
      />
    </div>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 新建 / 编辑指标基础信息
// ══════════════════════════════════════════════════════════════════════

function MetricFormModal({
  open,
  metric,
  onClose,
  onSaved,
}: {
  open: boolean
  metric: MetricDef | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const { user } = useAuth()
  const isEdit = !!metric
  const [code, setCode] = useState('')
  const [name, setName] = useState('')
  const [category, setCategory] = useState('')
  const [definition, setDefinition] = useState('')
  const [owner, setOwner] = useState('')
  const [status, setStatus] = useState('draft')
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setErr('')
    setCode(metric?.code ?? '')
    setName(metric?.name ?? '')
    setCategory(metric?.category ?? '')
    setDefinition(metric?.definition ?? '')
    setOwner(metric?.owner_login ?? user?.username ?? '')
    setStatus(metric?.status ?? 'draft')
  }, [open, metric, user])

  const save = () => {
    setErr('')
    if (!isEdit && !METRIC_CODE_RE.test(code.trim())) {
      setErr('指标编码只能是字母/数字/下划线/点/短横线（1~64 位），以字母数字下划线开头')
      return
    }
    const summary = (
      <div style={{ lineHeight: 1.9 }} data-testid="metric-save-confirm">
        <div>编码：{code}</div>
        <div>名称：{name || '—'}</div>
        <div>分类：{category || '—'}</div>
        <div>状态：{METRIC_STATUS_LABEL[status] ?? status}</div>
        <div>负责人：{owner || '—'}</div>
        <div style={{ color: '#8c8c8c', fontSize: 12 }}>
          这里只改指标基础信息；公式/口径在「版本」里创建，确认后发布。
        </div>
      </div>
    )
    Modal.confirm({
      title: isEdit ? `确认保存指标 ${metric?.code}？` : '确认新建指标？',
      width: 520,
      content: summary,
      okText: '确认保存',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          if (isEdit && metric) {
            const patch: Record<string, any> = {}
            if (name.trim() !== metric.name) patch.name = name.trim()
            if (category.trim() !== metric.category) patch.category = category.trim()
            if (definition.trim() !== metric.definition) patch.definition = definition.trim()
            if (owner.trim() !== metric.owner_login) patch.owner_login = owner.trim()
            if (status !== metric.status) patch.status = status
            if (Object.keys(patch).length === 0) {
              message.info('没有改动')
              return
            }
            await metricAdminApi.update(metric.id, patch)
          } else {
            await metricAdminApi.create({
              code: code.trim(),
              name: name.trim(),
              category: category.trim(),
              definition: definition.trim(),
              owner_login: owner.trim(),
              status,
            })
          }
          await onSaved()
        } catch (e: any) {
          const text = errText(e)
          setErr(text)
          message.error(text)
        } finally {
          setSaving(false)
        }
      },
    })
  }

  return (
    <Modal className="ui07-modal-fit"
      open={open}
      title={isEdit ? `编辑指标 ${metric?.code}` : '新建指标'}
      width={620}
      onCancel={onClose}
      onOk={save}
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="metric-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>编码（code，创建后不可改）</Text>
            <Input value={code} disabled={isEdit} aria-label="指标编码" placeholder="如 wo_count" onChange={(e) => setCode(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>名称</Text>
            <Input value={name} aria-label="指标名称" onChange={(e) => setName(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>分类</Text>
            <Input value={category} aria-label="指标分类" placeholder="如 工单 / 预算" onChange={(e) => setCategory(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>状态</Text>
            <Select
              style={{ width: '100%' }}
              value={status}
              aria-label="指标状态"
              onChange={(v) => setStatus(v)}
              options={METRIC_STATUSES.map((s) => ({ value: s, label: METRIC_STATUS_LABEL[s] }))}
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>数据责任人（登录名）</Text>
            <Input value={owner} aria-label="指标负责人" onChange={(e) => setOwner(e.target.value)} />
          </div>
        </div>
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>定义 / 口径说明</Text>
          <Input.TextArea
            value={definition}
            aria-label="指标定义"
            autoSize={{ minRows: 3, maxRows: 6 }}
            onChange={(e) => setDefinition(e.target.value)}
          />
        </div>
        {err && <Alert type="error" showIcon message={err} data-testid="metric-form-error" />}
      </div>
    </Modal>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 指标详情抽屉：基础信息 + 版本
// ══════════════════════════════════════════════════════════════════════

function MetricDrawer({
  metricId,
  refreshKey,
  datasets,
  onClose,
  onChanged,
  onEdit,
}: {
  metricId: number | null
  refreshKey: number
  datasets: DatasetRow[]
  onClose: () => void
  onChanged: () => void
  onEdit: (m: MetricDef) => void
}) {
  const { message } = App.useApp()
  const [detail, setDetail] = useState<MetricDetail | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [opError, setOpError] = useState('')
  const [versionOpen, setVersionOpen] = useState(false)
  const [publishTarget, setPublishTarget] = useState<MetricVersion | null>(null)

  const load = useCallback(async (id: number) => {
    setLoading(true)
    try {
      const r = await metricAdminApi.get(id)
      setDetail(r)
      setError(null)
    } catch (e: any) {
      setError({ msg: errText(e), status: e?.status })
      setDetail(null)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    if (metricId == null) {
      setDetail(null)
      setError(null)
      setOpError('')
      return
    }
    void load(metricId)
  }, [metricId, refreshKey, load])

  const reload = async () => {
    if (metricId != null) {
      await load(metricId)
      onChanged()
    }
  }

  const confirmVersion = (v: MetricVersion) => {
    if (!detail) return
    setOpError('')
    Modal.confirm({
      title: `确认口径版本 v${v.version_no}？`,
      width: 560,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="version-confirm-dialog">
          <div>指标：{detail.code}（{detail.name}）</div>
          <div>公式：<Text code>{v.formula}</Text></div>
          <div>版本负责人：{v.owner_login || '—'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            只有数据责任人可确认；确认后版本状态变为「已确认」，还需要发布才会生效。
          </div>
        </div>
      ),
      okText: '确认',
      cancelText: '取消',
      onOk: async () => {
        try {
          await metricAdminApi.confirmVersion(detail.id, v.id)
          message.success(`v${v.version_no} 已确认`)
          await reload()
        } catch (e: any) {
          const text = errText(e)
          setOpError(text)
          message.error(text)
        }
      },
    })
  }

  return (
    <>
      <Drawer
        open={metricId != null}
        width={1180}
        title={
          metricId == null ? '指标详情' : (
            <Space size={8}>
              <span data-testid="metric-drawer-title">指标 #{metricId}</span>
              {detail && <Text code>{detail.code}</Text>}
              {detail && (
                <Tag color={METRIC_STATUS_COLOR[detail.status] ?? 'default'}>
                  {METRIC_STATUS_LABEL[detail.status] ?? detail.status}
                </Tag>
              )}
            </Space>
          )
        }
        onClose={onClose}
        destroyOnClose
      >
        {loading && !detail ? (
          <PageState kind="loading" text="加载指标…" />
        ) : error ? (
          <div data-testid="metric-detail-error">
            {error.status === 404 ? (
              <PageState kind="notfound" text="没有这个指标" hint={error.msg} />
            ) : (
              <PageState kind="error" text="指标没加载出来" hint={error.msg} onRetry={() => metricId != null && void load(metricId)} />
            )}
          </div>
        ) : detail ? (
          <div data-testid="metric-detail">
            <Descriptions
              size="small"
              bordered
              column={2}
              items={[
                { key: 'code', label: '编码', children: <Text code>{detail.code}</Text> },
                { key: 'name', label: '名称', children: detail.name || '—' },
                { key: 'category', label: '分类', children: detail.category || '—' },
                {
                  key: 'status',
                  label: '状态',
                  children: <Tag color={METRIC_STATUS_COLOR[detail.status] ?? 'default'}>{METRIC_STATUS_LABEL[detail.status] ?? detail.status}</Tag>,
                },
                { key: 'owner', label: '数据责任人', children: detail.owner_login || '—' },
                { key: 'current', label: '当前生效版本', children: detail.current_version_no ? `v${detail.current_version_no}` : '—' },
                { key: 'unit', label: '单位（当前版本）', children: detail.unit || '—' },
                { key: 'created', label: '创建时间', children: fmt(detail.created_at) },
                { key: 'definition', label: '定义 / 口径说明', span: 2, children: <span style={{ whiteSpace: 'pre-wrap' }}>{detail.definition || '—'}</span> },
              ]}
            />

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', margin: '16px 0 8px' }}>
              <Text strong style={{ fontSize: 15 }}>口径版本（{detail.versions?.length ?? 0}）</Text>
              <Space>
                <Button onClick={() => onEdit(detail)}>编辑基础信息</Button>
                <Button type="primary" data-testid="version-new" onClick={() => setVersionOpen(true)}>
                  新建版本
                </Button>
              </Space>
            </div>

            {opError && (
              <Alert type="error" showIcon message={opError} style={{ marginBottom: 10 }} data-testid="metric-op-error" closable onClose={() => setOpError('')} />
            )}

            {detail.versions?.length === 0 ? (
              <PageState kind="empty" text="还没有口径版本" hint="新建版本（公式 + 来源数据集 + 维度/时间/组织字段），确认后发布。" />
            ) : (
              <VersionTable
                detail={detail}
                onConfirm={confirmVersion}
                onPublish={(v) => setPublishTarget(v)}
              />
            )}
          </div>
        ) : null}
      </Drawer>

      <VersionFormModal
        open={versionOpen}
        metric={detail}
        datasets={datasets}
        onClose={() => setVersionOpen(false)}
        onSaved={async () => {
          setVersionOpen(false)
          message.success('版本已创建（草稿）')
          await reload()
        }}
      />

      <PublishModal
        metric={detail}
        version={publishTarget}
        onClose={() => setPublishTarget(null)}
        onDone={async () => {
          setPublishTarget(null)
          await reload()
        }}
      />
    </>
  )
}

const TL = ({ v, label }: { v: string | null | undefined; label: string }) =>
  v ? (
    <span>
      {v}
      <span style={{ color: '#8c8c8c', fontSize: 12 }}> · {fmt(label)}</span>
    </span>
  ) : (
    <span>—</span>
  )

function VersionTable({
  detail,
  onConfirm,
  onPublish,
}: {
  detail: MetricDetail
  onConfirm: (v: MetricVersion) => void
  onPublish: (v: MetricVersion) => void
}) {
  const cols: ColumnsType<MetricVersion> = [
    {
      title: '版本',
      dataIndex: 'version_no',
      width: 110,
      render: (v: number, r) => (
        <Space size={4}>
          <Text strong>v{v}</Text>
          {detail.current_version_id === r.id && <Tag color="green">当前</Tag>}
        </Space>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (v: string) => <Tag color={VERSION_STATUS_COLOR[v] ?? 'default'}>{VERSION_STATUS_LABEL[v] ?? v}</Tag>,
    },
    {
      title: '公式',
      dataIndex: 'formula',
      width: 190,
      render: (v: string) => (
        <Text code style={{ fontSize: 12 }}>
          {v}
        </Text>
      ),
    },
    {
      title: '单位 / 频率',
      key: 'unit',
      width: 110,
      render: (_: unknown, r) => `${r.unit || '—'} / ${r.frequency || '—'}`,
    },
    { title: '负责人', dataIndex: 'owner_login', width: 100, render: (v: string) => v || '—' },
    {
      title: '确认',
      key: 'confirmed',
      width: 170,
      render: (_: unknown, r) => <TL v={r.confirmed_by} label={r.confirmed_at || ''} />,
    },
    {
      title: '发布',
      key: 'published',
      width: 170,
      render: (_: unknown, r) => <TL v={r.published_by} label={r.published_at || ''} />,
    },
    {
      title: '变更说明',
      dataIndex: 'change_note',
      width: 200,
      ellipsis: true,
      render: (v: string) => v || '—',
    },
    {
      title: '操作',
      key: 'action',
      width: 110,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Space size={4}>
          {r.status === 'draft' && (
            <Button size="small" type="primary" data-testid={`version-confirm-${r.id}`} onClick={() => onConfirm(r)}>
              确认
            </Button>
          )}
          {r.status === 'confirmed' && (
            <Button size="small" type="primary" data-testid={`version-publish-${r.id}`} onClick={() => onPublish(r)}>
              发布
            </Button>
          )}
        </Space>
      ),
    },
  ]
  return (
    <Table<MetricVersion>
      data-testid="version-table"
      size="small"
      rowKey="id"
      columns={cols}
      dataSource={detail.versions}
      pagination={false}
      scroll={{ x: 1150 }}
      expandable={{
        expandedRowRender: (v) => (
          <Descriptions
            size="small"
            bordered
            column={2}
            items={[
              { key: 'refs', label: 'source_refs', span: 2, children: <Text code style={{ fontSize: 12 }}>{JSON.stringify(v.source_refs ?? [])}</Text> },
              { key: 'dims', label: 'dimensions', children: <Text code style={{ fontSize: 12 }}>{JSON.stringify(v.dimensions ?? [])}</Text> },
              { key: 'filters', label: 'filters', children: <Text code style={{ fontSize: 12 }}>{JSON.stringify(v.filters ?? [])}</Text> },
              { key: 'time', label: 'time_field', children: v.time_field || '—' },
              { key: 'org', label: 'org_field', children: v.org_field || '—' },
              { key: 'syn', label: 'synonyms', children: (v.synonyms ?? []).join('、') || '—' },
              { key: 'eff', label: 'effective_from', children: fmt(v.effective_from) },
              { key: 'note', label: 'change_note', span: 2, children: <span style={{ whiteSpace: 'pre-wrap' }}>{v.change_note || '—'}</span> },
              { key: 'created', label: '创建时间', children: fmt(v.created_at) },
              { key: 'updated', label: '更新时间', children: fmt(v.updated_at) },
            ]}
          />
        ),
      }}
    />
  )
}

// ══════════════════════════════════════════════════════════════════════
// 新建版本
// ══════════════════════════════════════════════════════════════════════

interface FilterRow {
  key: string
  field: string
  op: string
  value: string
}

function parseScalar(s: string): any {
  const t = s.trim()
  if (t === '') return ''
  if (/^-?\d+(\.\d+)?$/.test(t)) return Number(t)
  if (t === 'true') return true
  if (t === 'false') return false
  if (t === 'null') return null
  return t
}

function VersionFormModal({
  open,
  metric,
  datasets,
  onClose,
  onSaved,
}: {
  open: boolean
  metric: MetricDetail | null
  datasets: DatasetRow[]
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [formula, setFormula] = useState('')
  const [datasetId, setDatasetId] = useState<number | undefined>(undefined)
  const [fields, setFields] = useState<DatasetField[]>([])
  const [dims, setDims] = useState<string[]>([])
  const [filters, setFilters] = useState<FilterRow[]>([])
  const [timeField, setTimeField] = useState('')
  const [orgField, setOrgField] = useState('')
  const [unit, setUnit] = useState('')
  const [frequency, setFrequency] = useState('')
  const [synonyms, setSynonyms] = useState('')
  const [changeNote, setChangeNote] = useState('')
  const [owner, setOwner] = useState('')
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)
  const [filterSeq, setFilterSeq] = useState(1)

  useEffect(() => {
    if (!open) return
    setFormula('')
    setDatasetId(undefined)
    setFields([])
    setDims([])
    setFilters([])
    setTimeField('')
    setOrgField('')
    setUnit('')
    setFrequency('')
    setSynonyms('')
    setChangeNote('')
    setOwner(metric?.owner_login ?? '')
    setErr('')
  }, [open, metric])

  useEffect(() => {
    if (datasetId === undefined) {
      setFields([])
      return
    }
    let alive = true
    datasetAdminApi
      .detail(datasetId)
      .then((d) => {
        if (alive) setFields(d.fields ?? [])
      })
      .catch((e) => {
        if (alive) setErr(`读取数据集字段失败：${errText(e)}`)
      })
    return () => {
      alive = false
    }
  }, [datasetId])

  const fieldOptions = useMemo(
    () => fields.filter((f) => f.sensitive_level !== 'secret').map((f) => ({ value: f.source_name, label: f.source_name })),
    [fields]
  )
  const dimOptions = useMemo(
    () =>
      fields
        .filter((f) => f.sensitive_level !== 'secret' && ['dimension', 'key', 'time'].includes(String(f.semantic_role)))
        .map((f) => ({ value: f.source_name, label: f.source_name })),
    [fields]
  )

  const addFilter = () => {
    const key = `f-${filterSeq}`
    setFilterSeq((n) => n + 1)
    setFilters((prev) => [...prev, { key, field: fields[0]?.source_name ?? '', op: '=', value: '' }])
  }

  const changeDataset = (v: number | undefined) => {
    setDatasetId(v)
    setDims([])
    setTimeField('')
    setOrgField('')
    setFilters([])
    setFields([])
  }

  const buildBody = (): MetricVersionInput | null => {
    if (!formula.trim()) {
      setErr('公式不能为空')
      return null
    }
    if (datasetId === undefined) {
      setErr('请选择来源数据集')
      return null
    }
    const outFilters: { field: string; op: string; value?: any }[] = []
    for (const f of filters) {
      if (!f.field) {
        setErr('过滤条件缺少字段')
        return null
      }
      if (f.op === 'is_null' || f.op === 'is_not_null') {
        outFilters.push({ field: f.field, op: f.op })
        continue
      }
      const raw = f.value.trim()
      if (!raw) {
        setErr(`过滤条件 ${f.field} ${f.op} 缺少值`)
        return null
      }
      let value: any
      if (['in', 'not_in', 'between'].includes(f.op)) {
        value = raw.split(',').map((x) => parseScalar(x))
        if (f.op === 'between' && (value as any[]).length !== 2) {
          setErr('between 需要两个值（逗号分隔）')
          return null
        }
      } else {
        value = parseScalar(raw)
      }
      outFilters.push({ field: f.field, op: f.op, value })
    }
    return {
      formula: formula.trim(),
      source_refs: [{ dataset_id: Number(datasetId), role: 'fact' }],
      dimensions: dims,
      filters: outFilters,
      time_field: timeField,
      org_field: orgField,
      unit: unit.trim(),
      frequency: frequency.trim(),
      synonyms: synonyms
        .split(/[,，]/)
        .map((x) => x.trim())
        .filter(Boolean),
      owner_login: owner.trim(),
      change_note: changeNote.trim(),
    }
  }

  const save = () => {
    if (!metric) return
    setErr('')
    const body = buildBody()
    if (!body) return
    const ds = datasets.find((d) => d.id === datasetId)
    Modal.confirm({
      title: `确认新建口径版本（${metric.code}）？`,
      width: 560,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="version-save-confirm">
          <div>公式：<Text code>{body.formula}</Text></div>
          <div>来源数据集：{ds ? `${ds.code}（${ds.name}）` : `#${datasetId}`}</div>
          <div>维度：{body.dimensions.join('、') || '—'}</div>
          <div>时间 / 组织字段：{body.time_field || '—'} / {body.org_field || '—'}</div>
          <div>过滤：{body.filters.length} 条 · 单位：{body.unit || '—'} · 频率：{body.frequency || '—'}</div>
          <div>版本负责人：{body.owner_login || '—'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>新版本为草稿，需数据责任人确认后才能发布。</div>
        </div>
      ),
      okText: '确认保存',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          await metricAdminApi.createVersion(metric.id, body)
          await onSaved()
        } catch (e: any) {
          const text = errText(e)
          setErr(text)
          message.error(text)
        } finally {
          setSaving(false)
        }
      },
    })
  }

  return (
    <Modal className="ui07-modal-fit"
      open={open}
      title={`新建版本：${metric?.code ?? ''}`}
      width={820}
      onCancel={onClose}
      onOk={save}
      okText="创建草稿版本"
      cancelText="取消"
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="version-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>公式（聚合表达式；字段需在所选数据集字段白名单内）</Text>
          <Input.TextArea
            value={formula}
            aria-label="公式"
            autoSize={{ minRows: 2, maxRows: 4 }}
            placeholder="如 count(id) / sum(total_budget)"
            onChange={(e) => setFormula(e.target.value)}
          />
        </div>

        <div data-testid="version-dataset">
          <Text type="secondary" style={{ fontSize: 12 }}>来源数据集（source_refs，fact）</Text>
          <Select
            style={{ width: '100%' }}
            showSearch
            optionFilterProp="label"
            value={datasetId}
            aria-label="来源数据集"
            placeholder="选择数据集"
            onChange={(v) => changeDataset(v)}
            options={datasets.map((d) => ({ value: d.id, label: `${d.code}${d.name ? `（${d.name}）` : ''}` }))}
          />
          {datasetId !== undefined && fields.length === 0 && (
            <div style={{ color: '#8c8c8c', fontSize: 12, marginTop: 2 }}>
              正在读取字段…（若该数据集没有字段，公式字段会被后端拒绝）
            </div>
          )}
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <div data-testid="version-dims">
            <Text type="secondary" style={{ fontSize: 12 }}>维度（dimensions，可多选）</Text>
            <Select
              mode="multiple"
              showSearch
              optionFilterProp="label"
              style={{ width: '100%' }}
              value={dims}
              aria-label="维度"
              placeholder="从数据集字段里选（dimension/key/time）"
              onChange={(v) => setDims(v as string[])}
              options={dimOptions}
            />
          </div>
          <div data-testid="version-time-field">
            <Text type="secondary" style={{ fontSize: 12 }}>时间字段（time_field）</Text>
            <Select
              allowClear
              showSearch
              optionFilterProp="label"
              style={{ width: '100%' }}
              value={timeField || undefined}
              aria-label="时间字段"
              placeholder="选择时间字段"
              onChange={(v) => setTimeField(v ?? '')}
              options={fieldOptions}
            />
          </div>
          <div data-testid="version-org-field">
            <Text type="secondary" style={{ fontSize: 12 }}>组织字段（org_field）</Text>
            <Select
              allowClear
              showSearch
              optionFilterProp="label"
              style={{ width: '100%' }}
              value={orgField || undefined}
              aria-label="组织字段"
              placeholder="选择组织字段"
              onChange={(v) => setOrgField(v ?? '')}
              options={fieldOptions}
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>单位 / 频率</Text>
            <Space.Compact style={{ width: '100%' }}>
              <Input value={unit} aria-label="单位" placeholder="单位，如 条 / 元" onChange={(e) => setUnit(e.target.value)} />
              <Input value={frequency} aria-label="频率" placeholder="频率，如 year" onChange={(e) => setFrequency(e.target.value)} />
            </Space.Compact>
          </div>
        </div>

        <div>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <Text type="secondary" style={{ fontSize: 12 }}>过滤条件（filters）</Text>
            <Button size="small" data-testid="filter-add" onClick={addFilter} disabled={!fields.length}>
              添加过滤
            </Button>
          </div>
          {filters.length === 0 ? (
            <Text type="secondary" style={{ fontSize: 12 }}>没有固定过滤（可选）</Text>
          ) : (
            <Space direction="vertical" size={6} style={{ width: '100%', marginTop: 4 }}>
              {filters.map((f) => (
                <Space key={f.key} wrap data-testid="filter-row">
                  <Select
                    style={{ width: 190 }}
                    showSearch
                    optionFilterProp="label"
                    value={f.field || undefined}
                    placeholder="字段"
                    onChange={(v) => setFilters((prev) => prev.map((x) => (x.key === f.key ? { ...x, field: v } : x)))}
                    options={fieldOptions}
                  />
                  <Select
                    style={{ width: 110 }}
                    value={f.op}
                    onChange={(v) => setFilters((prev) => prev.map((x) => (x.key === f.key ? { ...x, op: v } : x)))}
                    options={FILTER_OPS.map((op) => ({ value: op, label: op }))}
                  />
                  <Input
                    style={{ width: 200 }}
                    value={f.value}
                    aria-label="过滤值"
                    disabled={f.op === 'is_null' || f.op === 'is_not_null'}
                    placeholder="值（in/between 用逗号分隔）"
                    onChange={(e) => setFilters((prev) => prev.map((x) => (x.key === f.key ? { ...x, value: e.target.value } : x)))}
                  />
                  <Button
                    size="small"
                    danger
                    onClick={() => setFilters((prev) => prev.filter((x) => x.key !== f.key))}
                  >
                    移除
                  </Button>
                </Space>
              ))}
            </Space>
          )}
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>同义词（synonyms，逗号分隔）</Text>
            <Input value={synonyms} aria-label="同义词" onChange={(e) => setSynonyms(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>版本负责人（owner_login）</Text>
            <Input value={owner} aria-label="版本负责人" onChange={(e) => setOwner(e.target.value)} />
          </div>
        </div>
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>变更说明（change_note）</Text>
          <Input.TextArea
            value={changeNote}
            aria-label="变更说明"
            autoSize={{ minRows: 2, maxRows: 4 }}
            onChange={(e) => setChangeNote(e.target.value)}
          />
        </div>
        {err && <Alert type="error" showIcon message={err} data-testid="version-form-error" />}
      </div>
    </Modal>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 发布
// ══════════════════════════════════════════════════════════════════════

function PublishModal({
  metric,
  version,
  onClose,
  onDone,
}: {
  metric: MetricDetail | null
  version: MetricVersion | null
  onClose: () => void
  onDone: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [note, setNote] = useState('')
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!version) return
    setNote('')
    setErr('')
  }, [version])

  const publish = async () => {
    if (!metric || !version) return
    setErr('')
    if (version.status !== 'confirmed' && version.status !== 'published') {
      setErr('只有已确认的版本可以发布')
      return
    }
    Modal.confirm({
      title: `确认发布 ${metric.code} v${version.version_no}？`,
      width: 560,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="publish-confirm-dialog">
          <div>指标：{metric.code}（{metric.name}）</div>
          <div>版本：v{version.version_no} · 公式：<Text code>{version.formula}</Text></div>
          <div>备注：{note || '—'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            发布会把该版本置为 published、旧 published 版本置为 retired，并生成新的 metrics / data_access 配置快照（可在「配置发布」页回滚）。
          </div>
        </div>
      ),
      okText: '确认发布',
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: async () => {
        setSaving(true)
        try {
          const r = await metricAdminApi.publish(metric.id, { version_id: version.id, note: note.trim() })
          message.success(`已发布 v${version.version_no}（批次 ${short(r.batch_id || '')}）`)
          await onDone()
        } catch (e: any) {
          const text = errText(e)
          setErr(text)
          message.error(text)
        } finally {
          setSaving(false)
        }
      },
    })
  }

  return (
    <Modal className="ui07-modal-fit"
      open={!!version}
      title={`发布口径版本：${metric?.code ?? ''} v${version?.version_no ?? ''}`}
      width={560}
      onCancel={onClose}
      onOk={() => void publish()}
      okText="发布"
      cancelText="取消"
      okButtonProps={{ danger: true }}
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="publish-modal" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div style={{ lineHeight: 1.9 }}>
          <div>公式：<Text code>{version?.formula}</Text></div>
          <div>版本负责人：{version?.owner_login || '—'}</div>
          <div>状态：{VERSION_STATUS_LABEL[version?.status ?? ''] ?? version?.status}</div>
        </div>
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>发布备注（可选）</Text>
          <Input value={note} aria-label="发布备注" placeholder="发布说明" onChange={(e) => setNote(e.target.value)} />
        </div>
        {err && <Alert type="error" showIcon message={err} data-testid="publish-error" />}
      </div>
    </Modal>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 验收问题
// ══════════════════════════════════════════════════════════════════════

function ValueCell({ v }: { v: any }) {
  if (v === null || v === undefined) return <Text type="secondary">—</Text>
  if (typeof v === 'object') {
    return (
      <Text code style={{ fontSize: 12, wordBreak: 'break-all' }}>
        {JSON.stringify(v)}
      </Text>
    )
  }
  return <span>{String(v)}</span>
}

function RunResultView({ run, compact = false }: { run: AcceptanceRun; compact?: boolean }) {
  const passed = !!run.passed
  const checks: AcceptanceCheck[] = run.checks ?? []
  return (
    <div data-testid={compact ? 'run-result-compact' : 'run-result-view'}>
      <Space size={8} wrap style={{ marginBottom: 8 }}>
        {passed ? <Tag color="green">通过</Tag> : <Tag color="red">失败</Tag>}
        {run.metric_code && <Tag color="blue">指标 {run.metric_code}</Tag>}
        {run.question && <Text style={{ fontSize: compact ? 12 : undefined }}>{run.question}</Text>}
      </Space>
      {run.error && (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 8 }}
          message={`错误：${run.error.code || 'ERROR'}`}
          description={run.error.message || '—'}
          data-testid="run-error"
        />
      )}
      {checks.length > 0 ? (
        <div data-testid="run-checks">
          <Table<AcceptanceCheck>
            size="small"
            rowKey={(r, i) => `${r.key}-${i}`}
            pagination={false}
            dataSource={checks}
            columns={[
              { title: '期望项', dataIndex: 'key', width: 90 },
              { title: '期望', dataIndex: 'expected', width: 150, render: (v: any) => <ValueCell v={v} /> },
              { title: '实际', dataIndex: 'actual', width: 150, render: (v: any) => <ValueCell v={v} /> },
              {
                title: '结果',
                dataIndex: 'passed',
                width: 80,
                render: (v: boolean) => (v ? <Tag color="green">通过</Tag> : <Tag color="red">失败</Tag>),
              },
              { title: '说明', dataIndex: 'message', render: (v?: string) => v || '—' },
            ]}
          />
        </div>
      ) : (
        !run.error && <Text type="secondary">没有比对项</Text>
      )}
      {!compact && run.result && (
        <div style={{ marginTop: 10 }}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            实际返回：{run.result.status || '—'} · 行数 {run.result.row_count ?? '—'} · 列 {(run.result.columns ?? []).join('、') || '—'}
          </Text>
          {Array.isArray(run.result.rows) && (
            <pre
              style={{
                margin: '6px 0 0',
                padding: '8px 10px',
                background: '#fafafa',
                border: '1px solid #f0f0f0',
                borderRadius: 6,
                fontSize: 12,
                maxHeight: 160,
                overflow: 'auto',
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-all',
              }}
            >
              {JSON.stringify(run.result.rows, null, 2)}
            </pre>
          )}
        </div>
      )}
    </div>
  )
}

function AcceptanceTab() {
  const { message } = App.useApp()
  const [qRows, setQRows] = useState<AcceptanceQuestion[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [page, setPage] = useState(1)
  const [metricFilter, setMetricFilter] = useState<number | undefined>(undefined)
  const [metrics, setMetrics] = useState<MetricDef[]>([])
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState<AcceptanceQuestion | null>(null)
  const [runModal, setRunModal] = useState<{ title: string; run: AcceptanceRun } | null>(null)
  const [runningId, setRunningId] = useState<number | null>(null)

  useEffect(() => {
    metricAdminApi
      .list({ limit: 100 })
      .then((r) => setMetrics(r.items ?? []))
      .catch(() => {
        /* 指标下拉失败不影响列表 */
      })
  }, [])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const params: { scope_type?: string; scope_id?: number; limit: number; offset: number } = {
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
      }
      if (metricFilter !== undefined) {
        params.scope_type = 'metric'
        params.scope_id = metricFilter
      }
      const r = await metricAdminApi.acceptanceList(params)
      setQRows(r.items ?? [])
      setTotal(r.total ?? 0)
      setError(null)
    } catch (e: any) {
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [page, metricFilter])

  useEffect(() => {
    void load()
  }, [load])

  const runQuestion = async (q: AcceptanceQuestion) => {
    setRunningId(q.id)
    try {
      const r = await metricAdminApi.runAcceptance(q.id)
      setRunModal({ title: `运行结果：${q.question}`, run: r })
      await load()
    } catch (e: any) {
      setRunModal({
        title: `运行失败：${q.question}`,
        run: { passed: false, ok: false, error: { code: e?.code, message: errText(e) } },
      })
    } finally {
      setRunningId(null)
    }
  }

  const removeQuestion = (q: AcceptanceQuestion) => {
    Modal.confirm({
      title: `确认删除验收问题 #${q.id}？`,
      content: (
        <div style={{ lineHeight: 1.9 }}>
          <div>{q.question}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>删除后不可恢复。</div>
        </div>
      ),
      okText: '确认删除',
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          await metricAdminApi.deleteAcceptance(q.id)
          message.success('验收问题已删除')
          await load()
        } catch (e: any) {
          message.error(errText(e))
          throw e
        }
      },
    })
  }

  const metricOf = (id: number | null) => (id == null ? null : metrics.find((m) => m.id === id) || null)

  const cols: ColumnsType<AcceptanceQuestion> = [
    { title: '#', dataIndex: 'id', width: 60 },
    {
      title: '关联指标',
      key: 'metric',
      width: 170,
      render: (_: unknown, r) => {
        const m = metricOf(r.scope_id)
        const code = m?.code || (r.expected?.query?.metric_code as string) || ''
        return (
          <Space direction="vertical" size={0}>
            <Text>{code || '—'}</Text>
            <Text type="secondary" style={{ fontSize: 12 }}>
              {ACCEPT_SCOPE_LABEL[r.scope_type] ?? r.scope_type}
              {r.scope_id != null ? ` #${r.scope_id}` : ''}
            </Text>
          </Space>
        )
      },
    },
    { title: '问题', dataIndex: 'question', ellipsis: true, render: (v: string) => v || '—' },
    {
      title: '启用',
      dataIndex: 'enabled',
      width: 70,
      render: (v: number | boolean) => (v ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>),
    },
    { title: '负责人', dataIndex: 'owner_login', width: 100, render: (v: string) => v || '—' },
    {
      title: '最近结果',
      key: 'last',
      width: 170,
      render: (_: unknown, r) =>
        r.last_run ? (
          <Space direction="vertical" size={0}>
            <Space size={4}>
              {r.last_run.passed ? <Tag color="green">通过</Tag> : <Tag color="red">失败</Tag>}
            </Space>
            <Text type="secondary" style={{ fontSize: 12 }}>
              {fmt(r.last_run_at)}
            </Text>
          </Space>
        ) : (
          <Text type="secondary">未运行</Text>
        ),
    },
    { title: '更新时间', dataIndex: 'updated_at', width: 140, render: (v: string | null) => fmt(v) },
    {
      title: '操作',
      key: 'action',
      width: 200,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Space size={4}>
          <Button
            size="small"
            type="primary"
            loading={runningId === r.id}
            data-testid={`acceptance-run-${r.id}`}
            onClick={() => void runQuestion(r)}
          >
            运行
          </Button>
          <Button
            size="small"
            data-testid={`acceptance-edit-${r.id}`}
            onClick={() => {
              setEditing(r)
              setFormOpen(true)
            }}
          >
            编辑
          </Button>
          <Button size="small" danger data-testid={`acceptance-delete-${r.id}`} onClick={() => removeQuestion(r)}>
            删除
          </Button>
        </Space>
      ),
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = (
      <div data-testid="acceptance-forbidden">
        <PageState kind="forbidden" text="没有权限访问验收问题" hint="需要功能码 office.admin.config；请联系管理员。" />
      </div>
    )
  } else if (error && qRows.length === 0) {
    body = (
      <div data-testid="acceptance-error">
        <PageState kind="error" text="验收问题没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && qRows.length === 0) {
    body = (
      <div data-testid="acceptance-empty">
        <PageState
          kind="empty"
          text={metricFilter !== undefined ? '该指标下还没有验收问题' : '还没有验收问题'}
          hint="验收问题是「期望值 + 实际运行」的对账；运行后显示通过/失败、期望/实际。"
          extra={
            <Button
              type="primary"
              onClick={() => {
                setEditing(null)
                setFormOpen(true)
              }}
            >
              新增验收问题
            </Button>
          }
        />
      </div>
    )
  } else {
    body = (
      <>
        {error && (
          <Alert
            type="error"
            showIcon
            style={{ marginBottom: 12 }}
            message={error.msg}
            action={
              <Button size="small" onClick={() => void load()}>
                重试
              </Button>
            }
          />
        )}
        <Table<AcceptanceQuestion>
          data-testid="acceptance-table"
          size="small"
          rowKey="id"
          loading={loading}
          columns={cols}
          dataSource={qRows}
          scroll={{ x: 1150 }}
          expandable={{
            expandedRowRender: (r) =>
              r.last_run ? (
                <div style={{ padding: '4px 0' }}>
                  <RunResultView run={r.last_run} compact />
                </div>
              ) : (
                <Text type="secondary">还没有运行过</Text>
              ),
          }}
          pagination={{
            current: page,
            pageSize: PAGE_SIZE,
            total,
            showSizeChanger: false,
            showTotal: (n) => `共 ${n} 条`,
            onChange: (p) => setPage(p),
          }}
        />
      </>
    )
  }

  return (
    <div data-testid="acceptance-tab">
      <Card size="small" style={{ marginBottom: 12 }}>
        <Space wrap size={[10, 10]}>
          <Select
            allowClear
            showSearch
            optionFilterProp="label"
            placeholder="按指标筛选（scope_id）"
            style={{ width: 260 }}
            value={metricFilter}
            aria-label="验收问题按指标筛选"
            onChange={(v) => {
              setPage(1)
              setMetricFilter(v)
            }}
            options={metrics.map((m) => ({ value: m.id, label: `${m.code}${m.name ? `（${m.name}）` : ''}` }))}
          />
          <Button onClick={() => void load()} loading={loading}>
            刷新
          </Button>
          <Button
            type="primary"
            data-testid="acceptance-create"
            onClick={() => {
              setEditing(null)
              setFormOpen(true)
            }}
          >
            新增验收问题
          </Button>
          <Text type="secondary" style={{ fontSize: 12 }}>
            运行会对指标做一次只读查询并比对期望；批量运行会同时改动多条问题的最近结果，本页只提供逐条运行。
          </Text>
        </Space>
      </Card>

      <Card size="small" title={`验收问题（共 ${total} 条）`}>
        {body}
      </Card>

      <AcceptanceFormModal
        open={formOpen}
        question={editing}
        metrics={metrics}
        onClose={() => setFormOpen(false)}
        onSaved={async () => {
          setFormOpen(false)
          await load()
        }}
      />

      <Modal className="ui07-modal-fit"
        open={!!runModal}
        title={runModal?.title || '运行结果'}
        width={720}
        footer={<Button onClick={() => setRunModal(null)}>关闭</Button>}
        onCancel={() => setRunModal(null)}
        data-testid="run-result-modal"
      >
        {runModal && (
          <div data-testid="run-result" data-passed={runModal.run.passed ? 'true' : 'false'}>
            <RunResultView run={runModal.run} />
          </div>
        )}
      </Modal>
    </div>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 验收问题表单
// ══════════════════════════════════════════════════════════════════════

function scalarText(v: any): string {
  if (v === null || v === undefined) return ''
  if (typeof v === 'string') return v
  return String(v)
}

function AcceptanceFormModal({
  open,
  question,
  metrics,
  onClose,
  onSaved,
}: {
  open: boolean
  question: AcceptanceQuestion | null
  metrics: MetricDef[]
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const { user } = useAuth()
  const isEdit = !!question
  const [scopeType, setScopeType] = useState('metric')
  const [scopeId, setScopeId] = useState<number | undefined>(undefined)
  const [questionText, setQuestionText] = useState('')
  const [enabled, setEnabled] = useState(true)
  const [owner, setOwner] = useState('')
  const [metricCode, setMetricCode] = useState('')
  const [period, setPeriod] = useState('')
  const [timeFrom, setTimeFrom] = useState('')
  const [timeTo, setTimeTo] = useState('')
  const [dimsText, setDimsText] = useState('')
  const [filtersText, setFiltersText] = useState('')
  const [limit, setLimit] = useState<number | null>(null)
  const [valueText, setValueText] = useState('')
  const [rowCount, setRowCount] = useState<number | null>(null)
  const [sumText, setSumText] = useState('')
  const [columnsText, setColumnsText] = useState('')
  const [rowsText, setRowsText] = useState('')
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setErr('')
    const q = question
    setScopeType(q?.scope_type || 'metric')
    setScopeId(q?.scope_id ?? undefined)
    setQuestionText(q?.question || '')
    setEnabled(q ? !!q.enabled : true)
    setOwner(q?.owner_login || user?.username || '')
    const expected = (q?.expected || {}) as Record<string, any>
    const query = (expected.query || {}) as Record<string, any>
    const exp = (expected.expect || {}) as Record<string, any>
    const topExp: Record<string, any> = expected.expect
      ? exp
      : Object.fromEntries(Object.entries(expected).filter(([k]) => ['value', 'equals', 'row_count', 'sum', 'columns', 'rows'].includes(k)))
    setMetricCode(scalarText(query.metric_code ?? expected.metric_code ?? ''))
    setPeriod(scalarText(query.period ?? expected.period ?? ''))
    setTimeFrom(scalarText(query.time_from ?? expected.time_from ?? ''))
    setTimeTo(scalarText(query.time_to ?? expected.time_to ?? ''))
    const dv = query.dims ?? expected.dims
    setDimsText(Array.isArray(dv) ? dv.join(', ') : scalarText(dv))
    const fl = query.filters ?? expected.filters
    setFiltersText(fl ? JSON.stringify(fl) : '')
    setLimit(query.limit ?? expected.limit ?? null)
    const vv = topExp.value ?? topExp.equals
    setValueText(vv === undefined ? '' : scalarText(vv))
    setRowCount(topExp.row_count ?? null)
    setSumText(topExp.sum === undefined ? '' : scalarText(topExp.sum))
    setColumnsText(Array.isArray(topExp.columns) ? topExp.columns.join(', ') : scalarText(topExp.columns))
    setRowsText(topExp.rows ? JSON.stringify(topExp.rows) : '')
  }, [open, question, user])

  const save = () => {
    setErr('')
    if (!questionText.trim()) {
      setErr('验收问题不能为空')
      return
    }
    const query: Record<string, any> = {}
    if (metricCode.trim()) query.metric_code = metricCode.trim()
    if (period.trim()) query.period = period.trim()
    if (timeFrom.trim()) query.time_from = timeFrom.trim()
    if (timeTo.trim()) query.time_to = timeTo.trim()
    if (dimsText.trim()) query.dims = dimsText.split(/[,，]/).map((x) => x.trim()).filter(Boolean)
    if (filtersText.trim()) {
      try {
        const parsed = JSON.parse(filtersText)
        if (!Array.isArray(parsed)) {
          setErr('查询过滤 filters 需要 JSON 数组')
          return
        }
        query.filters = parsed
      } catch {
        setErr('查询过滤 filters 不是合法 JSON')
        return
      }
    }
    if (limit !== null && limit !== undefined) query.limit = Number(limit)
    const exp: Record<string, any> = {}
    if (valueText.trim() !== '') exp.value = parseScalar(valueText)
    if (rowCount !== null && rowCount !== undefined) exp.row_count = Number(rowCount)
    if (sumText.trim() !== '') exp.sum = parseScalar(sumText)
    if (columnsText.trim()) exp.columns = columnsText.split(/[,，]/).map((x) => x.trim()).filter(Boolean)
    if (rowsText.trim()) {
      try {
        exp.rows = JSON.parse(rowsText)
      } catch {
        setErr('期望行 rows 不是合法 JSON')
        return
      }
    }
    const expected: Record<string, any> = { query, expect: exp }
    const body = {
      scope_type: scopeType,
      scope_id: scopeType === 'metric' ? (scopeId ?? null) : (scopeId ?? null),
      question: questionText.trim(),
      expected,
      enabled,
      owner_login: owner.trim(),
    }
    Modal.confirm({
      title: isEdit ? `确认保存验收问题 #${question?.id}？` : '确认新增验收问题？',
      width: 620,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="acceptance-save-confirm">
          <div>问题：{body.question}</div>
          <div>关联：{ACCEPT_SCOPE_LABEL[body.scope_type] ?? body.scope_type}{body.scope_id != null ? ` #${body.scope_id}` : ''}</div>
          <pre style={{ margin: '4px 0', fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all', maxHeight: 160, overflow: 'auto' }}>
            {JSON.stringify(expected, null, 2)}
          </pre>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>保存只登记期望；点「运行」才真正查数比对。</div>
        </div>
      ),
      okText: '确认保存',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          if (isEdit && question) {
            await metricAdminApi.updateAcceptance(question.id, body)
            message.success('验收问题已更新')
          } else {
            await metricAdminApi.createAcceptance(body)
            message.success('验收问题已新增')
          }
          await onSaved()
        } catch (e: any) {
          const text = errText(e)
          setErr(text)
          message.error(text)
        } finally {
          setSaving(false)
        }
      },
    })
  }

  return (
    <Modal className="ui07-modal-fit"
      open={open}
      title={isEdit ? `编辑验收问题 #${question?.id}` : '新增验收问题'}
      width={820}
      onCancel={onClose}
      onOk={save}
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="acceptance-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>关联类型（scope_type）</Text>
            <Select
              style={{ width: '100%' }}
              value={scopeType}
              aria-label="验收关联类型"
              onChange={(v) => {
                setScopeType(v)
                setScopeId(undefined)
              }}
              options={ACCEPT_SCOPES.map((s) => ({ value: s, label: `${ACCEPT_SCOPE_LABEL[s]}（${s}）` }))}
            />
          </div>
          <div data-testid="acceptance-scope-id">
            <Text type="secondary" style={{ fontSize: 12 }}>
              {scopeType === 'metric' ? '关联指标（scope_id）' : '关联对象 id（scope_id，可选）'}
            </Text>
            {scopeType === 'metric' ? (
              <Select
                allowClear
                showSearch
                optionFilterProp="label"
                style={{ width: '100%' }}
                value={scopeId}
                aria-label="验收关联指标"
                onChange={(v) => setScopeId(v)}
                options={metrics.map((m) => ({ value: m.id, label: `${m.code}${m.name ? `（${m.name}）` : ''}` }))}
              />
            ) : (
              <InputNumber
                style={{ width: '100%' }}
                value={scopeId ?? null}
                aria-label="验收关联对象 id"
                onChange={(v) => setScopeId(v === null || v === undefined ? undefined : Number(v))}
              />
            )}
          </div>
        </div>

        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>验收问题（question）</Text>
          <Input.TextArea
            value={questionText}
            aria-label="验收问题"
            autoSize={{ minRows: 2, maxRows: 4 }}
            placeholder="如：2026 年工单数（全量）应为 1178"
            onChange={(e) => setQuestionText(e.target.value)}
          />
        </div>

        <div style={{ display: 'flex', gap: 16, alignItems: 'center' }}>
          <Space size={6}>
            <Switch checked={enabled} onChange={setEnabled} aria-label="启用验收问题" />
            <Text>启用</Text>
          </Space>
          <div style={{ flex: 1, maxWidth: 240 }}>
            <Input value={owner} aria-label="验收问题负责人" placeholder="负责人登录名" onChange={(e) => setOwner(e.target.value)} />
          </div>
          {scopeType !== 'metric' && (
            <Text type="secondary" style={{ fontSize: 12 }}>
              非 metric 的试跑不在 DATA-01 范围（运行会返回 BAD_ACCEPTANCE）
            </Text>
          )}
        </div>

        <Card size="small" title="查询 query">
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 10 }}>
            <div data-testid="accept-metric-code">
              <Text type="secondary" style={{ fontSize: 12 }}>指标编码 metric_code</Text>
              <Select
                allowClear
                showSearch
                optionFilterProp="label"
                style={{ width: '100%' }}
                value={metricCode || undefined}
                aria-label="查询指标编码"
                onChange={(v) => setMetricCode(v ?? '')}
                options={metrics.map((m) => ({ value: m.code, label: `${m.code}${m.name ? `（${m.name}）` : ''}` }))}
              />
            </div>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>周期 period</Text>
              <Input value={period} aria-label="周期" placeholder="2026 / 2026-Q1 / 2026-01" onChange={(e) => setPeriod(e.target.value)} />
            </div>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>行数上限 limit</Text>
              <InputNumber style={{ width: '100%' }} value={limit} aria-label="行数上限" onChange={(v) => setLimit(v === null || v === undefined ? null : Number(v))} />
            </div>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>time_from（可选）</Text>
              <Input value={timeFrom} aria-label="起始时间" onChange={(e) => setTimeFrom(e.target.value)} />
            </div>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>time_to（可选）</Text>
              <Input value={timeTo} aria-label="结束时间" onChange={(e) => setTimeTo(e.target.value)} />
            </div>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>维度 dims（逗号分隔）</Text>
              <Input value={dimsText} aria-label="维度" onChange={(e) => setDimsText(e.target.value)} />
            </div>
          </div>
          <div style={{ marginTop: 10 }}>
            <Text type="secondary" style={{ fontSize: 12 }}>过滤 filters（JSON 数组，可选）</Text>
            <Input.TextArea
              value={filtersText}
              aria-label="查询过滤 JSON"
              autoSize={{ minRows: 2, maxRows: 4 }}
              placeholder='[{"field":"deleted_flag","op":"=","value":0}]'
              onChange={(e) => setFiltersText(e.target.value)}
            />
          </div>
        </Card>

        <Card size="small" title="期望 expect（至少填一项；运行后与结果比对）">
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 10 }}>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>首行首列值 value</Text>
              <Input value={valueText} aria-label="期望值 value" onChange={(e) => setValueText(e.target.value)} />
            </div>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>行数 row_count</Text>
              <InputNumber style={{ width: '100%' }} value={rowCount} aria-label="期望行数 row_count" onChange={(v) => setRowCount(v === null || v === undefined ? null : Number(v))} />
            </div>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>最后一列合计 sum</Text>
              <Input value={sumText} aria-label="期望合计 sum" onChange={(e) => setSumText(e.target.value)} />
            </div>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>列名 columns（逗号分隔）</Text>
              <Input value={columnsText} aria-label="期望列 columns" onChange={(e) => setColumnsText(e.target.value)} />
            </div>
          </div>
          <div style={{ marginTop: 10 }}>
            <Text type="secondary" style={{ fontSize: 12 }}>行 rows（JSON 数组或子集对象，可选）</Text>
            <Input.TextArea
              value={rowsText}
              aria-label="期望行 rows"
              autoSize={{ minRows: 2, maxRows: 4 }}
              placeholder='[{"wo_count": 1178}]'
              onChange={(e) => setRowsText(e.target.value)}
            />
          </div>
          <div style={{ color: '#8c8c8c', fontSize: 12, marginTop: 6 }}>
            当前后端支持 value / row_count / sum / columns / rows（value 也接受 equals 别名）；其它 key 会被判为「不支持的期望项」。
          </div>
        </Card>

        {err && <Alert type="error" showIcon message={err} data-testid="acceptance-form-error" />}
      </div>
    </Modal>
  )
}
