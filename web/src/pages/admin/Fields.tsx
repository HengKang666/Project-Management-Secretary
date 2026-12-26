import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import {
  Alert,
  App,
  Button,
  Card,
  Descriptions,
  Drawer,
  Input,
  Modal,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import Page from '../../components/ui/Page'
import PageState from '../../components/ui/PageState'
import {
  DATASET_KIND_LABEL,
  DATASET_STATUSES,
  DATASET_STATUS_COLOR,
  DATASET_STATUS_LABEL,
  datasetAdminApi,
  MASK_RULES,
  MASK_RULE_LABEL,
  SEMANTIC_ROLES,
  SEMANTIC_ROLE_LABEL,
  SENSITIVE_LEVELS,
  SENSITIVE_LEVEL_LABEL,
  type DatasetDetail,
  type DatasetField,
  type DatasetPatchInput,
  type DatasetRow,
  type FieldInput,
  type ObjectMapRow,
  type SampleResult,
} from '../../api/admin/datasets'
import { sourceAdminApi, type DataSource } from '../../api/admin/sources'

const { Text } = Typography
const PAGE_SIZE = 20
const FIELD_RE = /^[A-Za-z_][A-Za-z0-9_]*$/

const fmt = (v?: string | null) => {
  if (!v) return '—'
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return v
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

const errText = (e: any) => e?.message || '请稍后再试'
const datasetLabel = (d: DatasetRow) => `${d.code}${d.name ? `（${d.name}）` : ''}`

export default function Fields() {
  const navigate = useNavigate()
  const [tab, setTab] = useState('datasets')
  return (
    <Page
      title="数据集 / 字段"
      extra={
        <Space>
          <Button onClick={() => navigate('/admin/sources')}>数据源</Button>
          <Button onClick={() => navigate('/admin/metrics')}>指标口径</Button>
          <Button onClick={() => navigate('/admin/feedback')}>反馈队列</Button>
        </Space>
      }
    >
      <div data-testid="admin-fields">
        <Tabs
          activeKey={tab}
          onChange={setTab}
          items={[
            { key: 'datasets', label: '数据集', children: <DatasetsTab /> },
            { key: 'maps', label: '对象映射', children: <ObjectMapsTab /> },
          ]}
        />
      </div>
    </Page>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 数据集列表
// ══════════════════════════════════════════════════════════════════════

function DatasetsTab() {
  const navigate = useNavigate()
  const [sp] = useSearchParams()

  const [sources, setSources] = useState<DataSource[]>([])
  const [sourceId, setSourceId] = useState<number | ''>(() => {
    const s = sp.get('source')
    return s ? Number(s) : ''
  })
  const [q, setQ] = useState('')
  const [page, setPage] = useState(1)
  const [rows, setRows] = useState<DatasetRow[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [datasetId, setDatasetId] = useState<number | null>(() => {
    const d = sp.get('dataset')
    return d ? Number(d) : null
  })

  useEffect(() => {
    sourceAdminApi
      .list({ limit: 100 })
      .then((r) => setSources(r.items ?? []))
      .catch(() => {
        /* 来源下拉拉不到不影响列表 */
      })
  }, [])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const params: { source_id?: number; q?: string; limit: number; offset: number } = {
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
      }
      if (sourceId !== '') params.source_id = Number(sourceId)
      if (q.trim()) params.q = q.trim()
      const r = await datasetAdminApi.list(params)
      setRows(r.items ?? [])
      setTotal(r.total ?? 0)
      setError(null)
    } catch (e: any) {
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [sourceId, q, page])

  useEffect(() => {
    void load()
  }, [load])

  const cols: ColumnsType<DatasetRow> = [
    {
      title: '编码 / 名称',
      dataIndex: 'code',
      width: 240,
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
    {
      title: '类型',
      dataIndex: 'kind',
      width: 100,
      render: (v: string) => <Tag color="blue">{DATASET_KIND_LABEL[v] ?? v}</Tag>,
    },
    {
      title: '来源数据源',
      key: 'source',
      width: 190,
      render: (_: unknown, r) => (
        <Space direction="vertical" size={0}>
          <Text>{r.source_code || '—'}</Text>
          {r.source_name && (
            <Text type="secondary" style={{ fontSize: 12 }}>
              {r.source_name}
            </Text>
          )}
        </Space>
      ),
    },
    {
      title: 'locator',
      dataIndex: 'locator',
      width: 200,
      render: (v: Record<string, any>) => (
        <Tooltip title={<pre style={{ margin: 0, fontSize: 12 }}>{JSON.stringify(v ?? {}, null, 2)}</pre>}>
          <Text style={{ fontSize: 12 }} ellipsis>
            {Object.values(v ?? {}).filter((x) => x !== '' && x !== null).join(' / ') || '—'}
          </Text>
        </Tooltip>
      ),
    },
    {
      title: '状态',
      key: 'status',
      width: 130,
      render: (_: unknown, r) => (
        <Space size={4} wrap>
          <Tag color={DATASET_STATUS_COLOR[r.status] ?? 'default'}>{DATASET_STATUS_LABEL[r.status] ?? r.status}</Tag>
          {r.enabled ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>}
        </Space>
      ),
    },
    { title: '负责人', dataIndex: 'owner_login', width: 100, render: (v: string) => v || '—' },
    { title: '更新时间', dataIndex: 'updated_at', width: 140, render: (v: string | null) => fmt(v) },
    {
      title: '操作',
      key: 'action',
      width: 90,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Button size="small" onClick={() => setDatasetId(r.id)}>
          详情
        </Button>
      ),
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = (
      <div data-testid="datasets-forbidden">
        <PageState kind="forbidden" text="没有权限访问数据集" hint="需要功能码 office.admin.config；请联系管理员。" />
      </div>
    )
  } else if (error && rows.length === 0) {
    body = (
      <div data-testid="datasets-error">
        <PageState kind="error" text="数据集没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="datasets-empty">
        <PageState
          kind="empty"
          text={sourceId !== '' || q.trim() ? '没有符合条件的数据集' : '还没有数据集'}
          hint="到「数据源」页对数据源点「读结构」，会自动生成草稿数据集与字段。"
          extra={
            <Button type="primary" onClick={() => navigate('/admin/sources')}>
              去数据源页读结构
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
        <Table<DatasetRow>
          size="small"
          rowKey="id"
          loading={loading}
          columns={cols}
          dataSource={rows}
          scroll={{ x: 1100 }}
          pagination={{
            current: page,
            pageSize: PAGE_SIZE,
            total,
            showSizeChanger: false,
            showTotal: (n) => `共 ${n} 条`,
            onChange: (p) => setPage(p),
          }}
          onRow={(r) => ({ onClick: () => setDatasetId(r.id), style: { cursor: 'pointer' } })}
        />
      </>
    )
  }

  return (
    <div data-testid="datasets-tab">
      <Card size="small" style={{ marginBottom: 12 }}>
        <Space wrap size={[10, 10]}>
          <Select
            allowClear
            showSearch
            optionFilterProp="label"
            placeholder="按数据源筛选"
            style={{ width: 260 }}
            value={sourceId === '' ? undefined : Number(sourceId)}
            aria-label="按数据源筛选"
            onChange={(v) => {
              setPage(1)
              setSourceId(v === undefined ? '' : Number(v))
            }}
            options={sources.map((s) => ({ value: s.id, label: `${s.code}${s.name ? `（${s.name}）` : ''}` }))}
          />
          <Input.Search
            allowClear
            placeholder="搜索数据集编码 / 名称"
            style={{ width: 260 }}
            value={q}
            aria-label="搜索数据集"
            onChange={(e) => {
              setPage(1)
              setQ(e.target.value)
            }}
          />
          <Button onClick={() => void load()} loading={loading}>
            刷新
          </Button>
        </Space>
      </Card>

      <Card size="small" title={`数据集（共 ${total} 条）`}>
        {body}
      </Card>

      <DatasetDrawer
        datasetId={datasetId}
        onClose={() => setDatasetId(null)}
        onChanged={() => void load()}
      />
    </div>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 数据集详情抽屉：基本信息 / 字段 / 样例
// ══════════════════════════════════════════════════════════════════════

function DatasetDrawer({
  datasetId,
  onClose,
  onChanged,
}: {
  datasetId: number | null
  onClose: () => void
  onChanged: () => void
}) {
  const [detail, setDetail] = useState<DatasetDetail | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tab, setTab] = useState('basic')

  const load = useCallback(async (id: number) => {
    setLoading(true)
    try {
      const r = await datasetAdminApi.detail(id)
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
    if (datasetId == null) {
      setDetail(null)
      setError(null)
      setTab('basic')
      return
    }
    void load(datasetId)
  }, [datasetId, load])

  const reload = async () => {
    if (datasetId != null) {
      await load(datasetId)
      onChanged()
    }
  }

  return (
    <Drawer
      open={datasetId != null}
      width={1180}
      title={
        datasetId == null ? '数据集' : (
          <Space size={8}>
            <span data-testid="dataset-drawer-title">数据集 #{datasetId}</span>
            {detail && <Text code>{detail.code}</Text>}
            {detail && (
              <Tag color={DATASET_STATUS_COLOR[detail.status] ?? 'default'}>
                {DATASET_STATUS_LABEL[detail.status] ?? detail.status}
              </Tag>
            )}
          </Space>
        )
      }
      onClose={onClose}
      destroyOnClose
    >
      {loading && !detail ? (
        <PageState kind="loading" text="加载数据集…" />
      ) : error ? (
        <div data-testid="dataset-detail-error">
          {error.status === 404 ? (
            <PageState kind="notfound" text="没有这个数据集" hint={error.msg} />
          ) : (
            <PageState kind="error" text="数据集没加载出来" hint={error.msg} onRetry={() => datasetId != null && void load(datasetId)} />
          )}
        </div>
      ) : detail ? (
        <div data-testid="dataset-detail">
          <Tabs
            activeKey={tab}
            onChange={setTab}
            items={[
              {
                key: 'basic',
                label: '基本信息',
                children: <DatasetBasic detail={detail} onSaved={reload} />,
              },
              {
                key: 'fields',
                label: `字段（${detail.fields?.length ?? 0}）`,
                children: <DatasetFields detail={detail} onSaved={reload} />,
              },
              {
                key: 'sample',
                label: '样例',
                children: <DatasetSample datasetId={detail.id} />,
              },
            ]}
          />
        </div>
      ) : null}
    </Drawer>
  )
}

function DatasetBasic({
  detail,
  onSaved,
}: {
  detail: DatasetDetail
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [name, setName] = useState(detail.name)
  const [status, setStatus] = useState(detail.status)
  const [enabled, setEnabled] = useState(!!detail.enabled)
  const [owner, setOwner] = useState(detail.owner_login)
  const [scopeText, setScopeText] = useState(detail.default_scope ? JSON.stringify(detail.default_scope, null, 2) : '')
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    setName(detail.name)
    setStatus(detail.status)
    setEnabled(!!detail.enabled)
    setOwner(detail.owner_login)
    setScopeText(detail.default_scope ? JSON.stringify(detail.default_scope, null, 2) : '')
    setErr('')
  }, [detail])

  const save = async () => {
    setErr('')
    let scope: Record<string, any> | null = null
    if (scopeText.trim()) {
      try {
        const parsed = JSON.parse(scopeText)
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          setErr('default_scope 必须是 JSON 对象（或留空）')
          return
        }
        scope = parsed
      } catch {
        setErr('default_scope 不是合法 JSON')
        return
      }
    }
    const patch: DatasetPatchInput = {}
    if (name.trim() !== detail.name) patch.name = name.trim()
    if (status !== detail.status) patch.status = status
    if (enabled !== !!detail.enabled) patch.enabled = enabled
    if (owner.trim() !== detail.owner_login) patch.owner_login = owner.trim()
    const origScope = detail.default_scope ? JSON.stringify(detail.default_scope) : ''
    const nowScope = scope ? JSON.stringify(scope) : ''
    if (origScope !== nowScope) patch.default_scope = scope
    if (Object.keys(patch).length === 0) {
      message.info('没有改动')
      return
    }
    setSaving(true)
    try {
      await datasetAdminApi.update(detail.id, patch)
      message.success('数据集已更新')
      await onSaved()
    } catch (e: any) {
      setErr(errText(e))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div data-testid="dataset-basic" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <Descriptions
        size="small"
        bordered
        column={2}
        items={[
          { key: 'code', label: '编码', children: <Text code>{detail.code}</Text> },
          { key: 'kind', label: '类型', children: DATASET_KIND_LABEL[detail.kind] ?? detail.kind },
          {
            key: 'source',
            label: '来源数据源',
            children: detail.source
              ? `${detail.source.code}（${DATASET_KIND_LABEL[detail.source.kind] ?? detail.source.kind} / ${detail.source.status}）`
              : detail.source_code || '—',
          },
          { key: 'id', label: 'ID', children: detail.id },
          {
            key: 'locator',
            label: 'locator（只读）',
            span: 2,
            children: (
              <span style={{ fontFamily: 'monospace', fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>
                {JSON.stringify(detail.locator ?? {}, null, 2)}
              </span>
            ),
          },
          { key: 'created', label: '创建时间', children: fmt(detail.created_at) },
          { key: 'updated', label: '更新时间', children: fmt(detail.updated_at) },
        ]}
      />

      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>名称</Text>
          <Input value={name} aria-label="数据集名称" onChange={(e) => setName(e.target.value)} />
        </div>
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>状态</Text>
          <Select
            style={{ width: '100%' }}
            value={status}
            aria-label="数据集状态"
            onChange={(v) => setStatus(v)}
            options={DATASET_STATUSES.map((s) => ({ value: s, label: DATASET_STATUS_LABEL[s] }))}
          />
        </div>
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>负责人（登录名）</Text>
          <Input value={owner} aria-label="数据集负责人" onChange={(e) => setOwner(e.target.value)} />
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, paddingTop: 18 }}>
          <Switch checked={enabled} onChange={setEnabled} aria-label="启用数据集" />
          <Text>启用（停用后不能被口径/查询使用）</Text>
        </div>
      </div>

      <div>
        <Text type="secondary" style={{ fontSize: 12 }}>
          default_scope（默认数据范围，JSON；留空=未设置）
        </Text>
        <Input.TextArea
          value={scopeText}
          aria-label="默认数据范围"
          autoSize={{ minRows: 4, maxRows: 10 }}
          placeholder='{"org_field":"power_station_id","unit_field":"county_company_id","filters":[{"field":"status","op":"=","value":1}]}'
          onChange={(e) => setScopeText(e.target.value)}
        />
        <div style={{ color: '#8c8c8c', fontSize: 12, marginTop: 2 }}>
          只编辑接口允许的字段：name / status / enabled / owner_login / default_scope；编码、来源、locator 只读展示。
        </div>
      </div>

      {err && <Alert type="error" showIcon message={err} data-testid="dataset-basic-error" />}
      <Space>
        <Button type="primary" loading={saving} onClick={() => void save()} data-testid="dataset-save-basic">
          保存基本信息
        </Button>
      </Space>
    </div>
  )
}

// ── 字段编辑（批量保存） ──────────────────────────────────────────────

type EditableField = FieldInput & {
  _key: string
  dtype?: string
  nullable?: boolean
  pk?: boolean
  watermark?: boolean
  _new?: boolean
}

function toEditable(f: DatasetField | FieldInput, key: string, isNew = false): EditableField {
  return {
    _key: key,
    _new: isNew,
    source_name: f.source_name ?? '',
    display_name: f.display_name ?? '',
    dtype: f.dtype ?? '',
    semantic_role: f.semantic_role ?? 'text',
    unit: f.unit ?? '',
    nullable: f.nullable ?? true,
    pk: f.pk ?? false,
    watermark: f.watermark ?? false,
    mapped_object_type: f.mapped_object_type ?? '',
    mapped_object_field: f.mapped_object_field ?? '',
    sensitive_level: f.sensitive_level ?? 'none',
    mask_rule: f.mask_rule ?? 'none',
    description: f.description ?? '',
    sort_no: f.sort_no,
  }
}

function DatasetFields({
  detail,
  onSaved,
}: {
  detail: DatasetDetail
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [rows, setRows] = useState<EditableField[]>([])
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)
  const [newSeq, setNewSeq] = useState(1)

  useEffect(() => {
    setRows((detail.fields ?? []).map((f, i) => toEditable(f, f.id ? `f${f.id}` : `f_${f.source_name}_${i}`)))
    setErr('')
  }, [detail])

  const patchRow = (key: string, patch: Partial<EditableField>) => {
    setRows((prev) => prev.map((r) => (r._key === key ? { ...r, ...patch } : r)))
  }

  const addRow = () => {
    const key = `new-${newSeq}`
    setNewSeq((n) => n + 1)
    setRows((prev) => [
      ...prev,
      { ...toEditable({ source_name: '', display_name: '', semantic_role: 'text' }, key, true) },
    ])
  }

  const save = async () => {
    setErr('')
    const seen = new Set<string>()
    for (const r of rows) {
      const sn = r.source_name.trim()
      if (!sn || !FIELD_RE.test(sn)) {
        setErr(`字段名只能是字母/数字/下划线：${sn || '（空）'}`)
        return
      }
      if (seen.has(sn)) {
        setErr(`字段名重复：${sn}`)
        return
      }
      seen.add(sn)
    }
    setSaving(true)
    try {
      const payload: FieldInput[] = rows.map((r, i) => ({
        source_name: r.source_name.trim(),
        display_name: r.display_name ?? '',
        dtype: r.dtype ?? '',
        semantic_role: r.semantic_role ?? 'text',
        unit: r.unit ?? '',
        nullable: r.nullable ?? true,
        pk: r.pk ?? false,
        watermark: r.watermark ?? false,
        mapped_object_type: r.mapped_object_type ?? '',
        mapped_object_field: r.mapped_object_field ?? '',
        sensitive_level: r.sensitive_level ?? 'none',
        mask_rule: r.mask_rule ?? 'none',
        description: r.description ?? '',
        sort_no: i,
      }))
      const r = await datasetAdminApi.saveFields(detail.id, payload)
      message.success(`已保存 ${r.saved ?? payload.length} 个字段`)
      await onSaved()
    } catch (e: any) {
      setErr(errText(e))
    } finally {
      setSaving(false)
    }
  }

  const cols: ColumnsType<EditableField> = [
    {
      title: '源字段',
      dataIndex: 'source_name',
      width: 190,
      fixed: 'left',
      render: (v: string, r) => (
        <div>
          {r._new ? (
            <Input
              size="small"
              value={v}
              aria-label="新字段源字段名"
              placeholder="source_name"
              onChange={(e) => patchRow(r._key, { source_name: e.target.value })}
            />
          ) : (
            <Text code style={{ fontSize: 12 }}>
              {v}
            </Text>
          )}
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>
              {r.dtype || '—'}
            </Text>
            {r.pk ? <Tag style={{ marginInlineStart: 4 }}>主键</Tag> : null}
            {r.watermark ? <Tag color="cyan" style={{ marginInlineStart: 4 }}>水位</Tag> : null}
            {r.nullable === false ? <Tag style={{ marginInlineStart: 4 }}>非空</Tag> : null}
          </div>
        </div>
      ),
    },
    {
      title: '中文名',
      dataIndex: 'display_name',
      width: 150,
      render: (v: string, r) => (
        <Input
          size="small"
          value={v}
          aria-label={`字段中文名 ${r.source_name || r._key}`}
          onChange={(e) => patchRow(r._key, { display_name: e.target.value })}
        />
      ),
    },
    {
      title: '语义角色',
      dataIndex: 'semantic_role',
      width: 130,
      render: (v: string, r) => (
        <Select
          size="small"
          style={{ width: '100%' }}
          value={v}
          aria-label={`字段语义角色 ${r.source_name || r._key}`}
          onChange={(x) => patchRow(r._key, { semantic_role: x })}
          options={SEMANTIC_ROLES.map((x) => ({ value: x, label: SEMANTIC_ROLE_LABEL[x] }))}
        />
      ),
    },
    {
      title: '单位',
      dataIndex: 'unit',
      width: 90,
      render: (v: string, r) => (
        <Input
          size="small"
          value={v}
          aria-label={`字段单位 ${r.source_name || r._key}`}
          onChange={(e) => patchRow(r._key, { unit: e.target.value })}
        />
      ),
    },
    {
      title: '映射对象类型',
      dataIndex: 'mapped_object_type',
      width: 140,
      render: (v: string, r) => (
        <Input
          size="small"
          value={v}
          aria-label={`映射对象类型 ${r.source_name || r._key}`}
          onChange={(e) => patchRow(r._key, { mapped_object_type: e.target.value })}
        />
      ),
    },
    {
      title: '映射对象字段',
      dataIndex: 'mapped_object_field',
      width: 150,
      render: (v: string, r) => (
        <Input
          size="small"
          value={v}
          aria-label={`映射对象字段 ${r.source_name || r._key}`}
          onChange={(e) => patchRow(r._key, { mapped_object_field: e.target.value })}
        />
      ),
    },
    {
      title: '敏感级别',
      dataIndex: 'sensitive_level',
      width: 120,
      render: (v: string, r) => (
        <Select
          size="small"
          style={{ width: '100%' }}
          value={v}
          aria-label={`字段敏感级别 ${r.source_name || r._key}`}
          onChange={(x) => patchRow(r._key, { sensitive_level: x })}
          options={SENSITIVE_LEVELS.map((x) => ({ value: x, label: SENSITIVE_LEVEL_LABEL[x] }))}
        />
      ),
    },
    {
      title: '脱敏规则',
      dataIndex: 'mask_rule',
      width: 150,
      render: (v: string, r) => (
        <Select
          size="small"
          style={{ width: '100%' }}
          value={v}
          aria-label={`字段脱敏规则 ${r.source_name || r._key}`}
          onChange={(x) => patchRow(r._key, { mask_rule: x })}
          options={MASK_RULES.map((x) => ({ value: x, label: MASK_RULE_LABEL[x] }))}
        />
      ),
    },
    {
      title: '说明',
      dataIndex: 'description',
      width: 180,
      render: (v: string, r) => (
        <Input
          size="small"
          value={v}
          aria-label={`字段说明 ${r.source_name || r._key}`}
          onChange={(e) => patchRow(r._key, { description: e.target.value })}
        />
      ),
    },
  ]

  return (
    <div data-testid="dataset-fields">
      <Space style={{ marginBottom: 10 }} wrap>
        <Button onClick={addRow} data-testid="fields-add">
          添加字段
        </Button>
        <Button type="primary" loading={saving} onClick={() => void save()} data-testid="fields-save">
          批量保存字段
        </Button>
        <Text type="secondary" style={{ fontSize: 12 }}>
          保存会提交整张表（同一接口字段有则改、无则增）；源字段名不可改，新增行可填。
        </Text>
      </Space>
      {err && <Alert type="error" showIcon message={err} style={{ marginBottom: 10 }} data-testid="fields-error" />}
      <Table<EditableField>
        size="small"
        rowKey="_key"
        dataSource={rows}
        columns={cols}
        pagination={false}
        scroll={{ x: 1500 }}
        locale={{ emptyText: '没有字段：可先到数据源页读结构，或点「添加字段」' }}
      />
    </div>
  )
}

// ── 样例 ──────────────────────────────────────────────────────────────

function DatasetSample({ datasetId }: { datasetId: number }) {
  const [sample, setSample] = useState<SampleResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setErr('')
    try {
      const r = await datasetAdminApi.sample(datasetId, 20)
      setSample(r)
    } catch (e: any) {
      setErr(errText(e))
      setSample(null)
    } finally {
      setLoading(false)
    }
  }, [datasetId])

  useEffect(() => {
    void load()
  }, [load])

  const cols = useMemo(
    () =>
      (sample?.columns ?? []).map((c) => ({
        title: c,
        dataIndex: c,
        key: c,
        ellipsis: true,
        render: (v: any) =>
          v === null || v === undefined ? (
            <Text type="secondary">—</Text>
          ) : typeof v === 'object' ? (
            <Text code style={{ fontSize: 12 }}>
              {JSON.stringify(v)}
            </Text>
          ) : (
            String(v)
          ),
      })),
    [sample]
  )

  return (
    <div data-testid="dataset-sample">
      <Space style={{ marginBottom: 10 }}>
        <Button onClick={() => void load()} loading={loading} data-testid="sample-load">
          重新读取样例
        </Button>
        <Text type="secondary" style={{ fontSize: 12 }}>
          样例最多 20 行，已按字段脱敏规则处理。
        </Text>
      </Space>
      {err && <Alert type="error" showIcon message="样例读取失败" description={err} style={{ marginBottom: 10 }} data-testid="sample-error" />}
      {sample?.warning && <Alert type="warning" showIcon message={sample.warning} style={{ marginBottom: 10 }} />}
      {sample && (
        <>
          <div style={{ marginBottom: 8 }}>
            <Text type="secondary">共 {sample.row_count} 行</Text>
          </div>
          <Table
            size="small"
            rowKey={(_, i) => String(i)}
            columns={cols}
            dataSource={sample.rows ?? []}
            pagination={false}
            scroll={{ x: Math.max(600, (sample.columns?.length ?? 1) * 150) }}
            locale={{ emptyText: '没有样例数据' }}
          />
        </>
      )}
      {!sample && !err && loading && <PageState kind="loading" text="读取样例…" />}
    </div>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 对象映射
// ══════════════════════════════════════════════════════════════════════

function ObjectMapsTab() {
  const { message } = App.useApp()
  const [rows, setRows] = useState<ObjectMapRow[]>([])
  const [datasets, setDatasets] = useState<DatasetRow[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [objectType, setObjectType] = useState('')
  const [datasetId, setDatasetId] = useState<number | ''>('')
  const [addOpen, setAddOpen] = useState(false)
  const [busyId, setBusyId] = useState<number | null>(null)

  useEffect(() => {
    datasetAdminApi
      .list({ limit: 100 })
      .then((r) => setDatasets(r.items ?? []))
      .catch(() => {
        /* ignore */
      })
  }, [])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const params: { object_type?: string; source_dataset_id?: number; limit: number; offset: number } = {
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
      }
      if (objectType.trim()) params.object_type = objectType.trim()
      if (datasetId !== '') params.source_dataset_id = Number(datasetId)
      const r = await datasetAdminApi.objectMaps(params)
      setRows(r.items ?? [])
      setTotal(r.total ?? 0)
      setError(null)
    } catch (e: any) {
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [objectType, datasetId, page])

  useEffect(() => {
    void load()
  }, [load])

  const remove = (m: ObjectMapRow) => {
    Modal.confirm({
      title: `确认删除对象映射 #${m.id}？`,
      content: (
        <div style={{ lineHeight: 1.9 }}>
          <div>
            对象：{m.object_type} · {m.source_value} → {m.canonical_name || m.canonical_key || '—'}
          </div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>删除后不可恢复。</div>
        </div>
      ),
      okText: '确认删除',
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: async () => {
        setBusyId(m.id)
        try {
          await datasetAdminApi.deleteObjectMap(m.id)
          message.success('对象映射已删除')
          await load()
        } catch (e: any) {
          message.error(errText(e))
          throw e
        } finally {
          setBusyId(null)
        }
      },
    })
  }

  const dsCode = (id: number | null) => {
    if (id === null || id === undefined) return '—'
    const d = datasets.find((x) => x.id === id)
    return d ? d.code : `#${id}`
  }

  const cols: ColumnsType<ObjectMapRow> = [
    { title: '#', dataIndex: 'id', width: 60 },
    { title: '对象类型', dataIndex: 'object_type', width: 120 },
    { title: '数据集', dataIndex: 'source_dataset_id', width: 200, render: (v: number | null) => dsCode(v) },
    { title: '源字段', dataIndex: 'source_field', width: 140, render: (v: string) => v || '—' },
    { title: '源值', dataIndex: 'source_value', width: 160, render: (v: string) => v || '—' },
    { title: '标准键', dataIndex: 'canonical_key', width: 120, render: (v: string) => v || '—' },
    { title: '标准名', dataIndex: 'canonical_name', width: 160, render: (v: string) => v || '—' },
    { title: '负责人', dataIndex: 'owner_login', width: 100, render: (v: string) => v || '—' },
    { title: '生效时间', dataIndex: 'effective_from', width: 140, render: (v: string | null) => fmt(v) },
    { title: '说明', dataIndex: 'note', width: 150, render: (v: string) => v || '—' },
    {
      title: '操作',
      key: 'action',
      width: 90,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Button size="small" danger loading={busyId === r.id} onClick={() => remove(r)}>
          删除
        </Button>
      ),
    },
  ]

  return (
    <div data-testid="object-maps-tab">
      <Card size="small" style={{ marginBottom: 12 }}>
        <Space wrap size={[10, 10]}>
          <Input
            allowClear
            placeholder="对象类型，如 station"
            style={{ width: 200 }}
            value={objectType}
            aria-label="按对象类型筛选"
            onChange={(e) => {
              setPage(1)
              setObjectType(e.target.value)
            }}
          />
          <Select
            allowClear
            showSearch
            optionFilterProp="label"
            placeholder="按数据集筛选"
            style={{ width: 260 }}
            value={datasetId === '' ? undefined : Number(datasetId)}
            aria-label="映射按数据集筛选"
            onChange={(v) => {
              setPage(1)
              setDatasetId(v === undefined ? '' : Number(v))
            }}
            options={datasets.map((d) => ({ value: d.id, label: datasetLabel(d) }))}
          />
          <Button onClick={() => void load()} loading={loading}>
            刷新
          </Button>
          <Button type="primary" onClick={() => setAddOpen(true)}>
            新增映射
          </Button>
        </Space>
      </Card>

      <Card size="small" title={`对象映射（共 ${total} 条）`}>
        {error?.status === 403 ? (
          <PageState kind="forbidden" text="没有权限访问对象映射" hint="需要功能码 office.admin.config；请联系管理员。" />
        ) : error ? (
          <PageState kind="error" text="对象映射没加载出来" hint={error.msg} onRetry={() => void load()} />
        ) : !loading && rows.length === 0 ? (
          <PageState kind="empty" text="还没有对象映射" hint="可把源字段/源值登记到标准对象键与名称。" />
        ) : (
          <Table<ObjectMapRow>
            size="small"
            rowKey="id"
            loading={loading}
            columns={cols}
            dataSource={rows}
            scroll={{ x: 1300 }}
            pagination={{
              current: page,
              pageSize: PAGE_SIZE,
              total,
              showSizeChanger: false,
              showTotal: (n) => `共 ${n} 条`,
              onChange: (p) => setPage(p),
            }}
          />
        )}
      </Card>

      <AddObjectMapModal
        open={addOpen}
        datasets={datasets}
        onClose={() => setAddOpen(false)}
        onSaved={async () => {
          setAddOpen(false)
          await load()
        }}
      />
    </div>
  )
}

function AddObjectMapModal({
  open,
  datasets,
  onClose,
  onSaved,
}: {
  open: boolean
  datasets: DatasetRow[]
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [objectType, setObjectType] = useState('')
  const [datasetId, setDatasetId] = useState<number | undefined>(undefined)
  const [sourceField, setSourceField] = useState('')
  const [sourceValue, setSourceValue] = useState('')
  const [canonicalKey, setCanonicalKey] = useState('')
  const [canonicalName, setCanonicalName] = useState('')
  const [note, setNote] = useState('')
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setObjectType('')
    setDatasetId(undefined)
    setSourceField('')
    setSourceValue('')
    setCanonicalKey('')
    setCanonicalName('')
    setNote('')
    setErr('')
  }, [open])

  const save = async () => {
    setErr('')
    if (!objectType.trim()) {
      setErr('请填写对象类型')
      return
    }
    setSaving(true)
    try {
      await datasetAdminApi.createObjectMap({
        object_type: objectType.trim(),
        source_dataset_id: datasetId ?? null,
        source_field: sourceField.trim(),
        source_value: sourceValue.trim(),
        canonical_key: canonicalKey.trim(),
        canonical_name: canonicalName.trim(),
        note: note.trim(),
      })
      message.success('对象映射已新增')
      await onSaved()
    } catch (e: any) {
      setErr(errText(e))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal className="ui07-modal-fit"
      open={open}
      title="新增对象映射"
      width={560}
      onCancel={onClose}
      onOk={() => void save()}
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="object-map-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>对象类型（如 station / employee）</Text>
          <Input value={objectType} aria-label="对象类型" onChange={(e) => setObjectType(e.target.value)} />
        </div>
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>来源数据集（可选）</Text>
          <Select
            allowClear
            showSearch
            optionFilterProp="label"
            style={{ width: '100%' }}
            value={datasetId}
            aria-label="对象映射来源数据集"
            onChange={(v) => setDatasetId(v)}
            options={datasets.map((d) => ({ value: d.id, label: datasetLabel(d) }))}
          />
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>源字段</Text>
            <Input value={sourceField} aria-label="源字段" onChange={(e) => setSourceField(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>源值</Text>
            <Input value={sourceValue} aria-label="源值" onChange={(e) => setSourceValue(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>标准键</Text>
            <Input value={canonicalKey} aria-label="标准键" onChange={(e) => setCanonicalKey(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>标准名</Text>
            <Input value={canonicalName} aria-label="标准名" onChange={(e) => setCanonicalName(e.target.value)} />
          </div>
        </div>
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>说明</Text>
          <Input value={note} aria-label="对象映射说明" onChange={(e) => setNote(e.target.value)} />
        </div>
        {err && <Alert type="error" showIcon message={err} data-testid="object-map-error" />}
      </div>
    </Modal>
  )
}
