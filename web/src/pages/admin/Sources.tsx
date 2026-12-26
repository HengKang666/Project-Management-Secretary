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
  Modal,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import Page from '../../components/ui/Page'
import PageState from '../../components/ui/PageState'
import { DATASET_KIND_LABEL } from '../../api/admin/datasets'
import {
  SOURCE_KINDS,
  SOURCE_KIND_LABEL,
  SOURCE_STATUSES,
  SOURCE_STATUS_COLOR,
  SOURCE_STATUS_LABEL,
  sourceAdminApi,
  type AccessPackResult,
  type DataSource,
  type IntrospectResult,
  type SourceInput,
  type SourcePatch,
  type SourceTestResult,
} from '../../api/admin/sources'

const { Text } = Typography
const PAGE_SIZE = 20

const fmt = (v?: string | null) => {
  if (!v) return '—'
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return v
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

const CODE_RE = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/
const CRED_RE = /^[A-Za-z_][A-Za-z0-9_]*$/
const KIND_OPTIONS = SOURCE_KINDS.map((k) => ({ value: k, label: `${SOURCE_KIND_LABEL[k]}（${k}）` }))

const errText = (e: any) => e?.message || '请稍后再试'

const configSummary = (s: DataSource): string => {
  const c = s.config ?? {}
  if (s.kind === 'api') return [c.base_url, c.openapi_path].filter(Boolean).join(' · ') || '—'
  if (s.kind === 'db') {
    const objs = Array.isArray(c.objects) ? c.objects : []
    return [c.schema || '（默认库）', objs.length ? `${objs.length} 个对象` : '整 schema'].join(' · ')
  }
  if (s.kind === 'file') return c.subdir || '（默认目录）'
  return Object.keys(c).length ? JSON.stringify(c).slice(0, 60) : '—'
}

const PACK_CHANGE_LABEL: Record<string, string> = {
  display_name: '中文名',
  semantic_role: '语义角色',
  sensitive_level: '敏感级别',
  mask_rule: '脱敏规则',
  mapped_object_type: '映射对象类型',
  mapped_object_field: '映射对象字段',
}
const PACK_SKIP_REASON: Record<string, string> = {
  metric_exists: '指标已存在',
  acceptance_exists: '该指标已有验收问题',
  exists: '映射已存在',
  sample_failed: '样例读取失败',
  no_sample_values: '无样例值',
  secret_field: '密文字段跳过',
  bad_identifier: '编码/字段名不合法',
  metric_no_version: '指标没有版本',
}
const packChangesText = (changes: Record<string, string>) =>
  Object.entries(changes ?? {})
    .map(([k, v]) => `${PACK_CHANGE_LABEL[k] ?? k}：${v}`)
    .join('；') || '—'
const packSkipReason = (reason?: string) => (reason ? `${PACK_SKIP_REASON[reason] ?? reason}（${reason}）` : '—')
const packExpectedText = (a: AccessPackResult['created']['acceptance_questions'][number]) => {
  const e = a.expected
  if (!e) return '—'
  if (e.pending) {
    const note = e.note ?? ''
    if (note.startsWith('待管理员填写')) return note
    return `待管理员填写${note ? `：${note}` : ''}`
  }
  if (e.expect && e.expect.value !== undefined) {
    return `期望值 ${String(e.expect.value)}${e.computed_by ? `（${e.computed_by}）` : ''}`
  }
  return '—'
}

type PackSkipRow = { key: string; kind: string; target: string; reason: string; message: string }
const packSkippedRows = (r: AccessPackResult): PackSkipRow[] => {
  const out: PackSkipRow[] = []
  r.skipped.object_maps.forEach((x, i) =>
    out.push({
      key: `om-${i}`,
      kind: '对象映射',
      target: `[${x.object_type ?? '—'}] ${x.dataset_code ?? ''}.${x.source_field ?? ''}${
        x.source_value != null ? ` = ${x.source_value}` : ''
      }`,
      reason: packSkipReason(x.reason),
      message: x.message ?? '',
    })
  )
  r.skipped.metrics.forEach((x, i) =>
    out.push({
      key: `m-${i}`,
      kind: '指标口径',
      target: `${x.code ?? '—'}（${x.dataset_code ?? '—'}.${x.field ?? '—'}）`,
      reason: packSkipReason(x.reason),
      message: '',
    })
  )
  r.skipped.acceptance_questions.forEach((x, i) =>
    out.push({
      key: `q-${i}`,
      kind: '验收问题',
      target: `${x.metric_code ?? '—'}${x.metric_id ? ` #${x.metric_id}` : ''}${
        x.existing_question_id ? `（已有问题 #${x.existing_question_id}）` : ''
      }`,
      reason: packSkipReason(x.reason),
      message: '',
    })
  )
  return out
}

export default function Sources() {
  const navigate = useNavigate()
  const { message } = App.useApp()

  const [rows, setRows] = useState<DataSource[]>([])
  const [total, setTotal] = useState(0)
  const [warning, setWarning] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [page, setPage] = useState(1)

  const [kind, setKind] = useState<string>('')
  const [status, setStatus] = useState<string>('')
  const [enabled, setEnabled] = useState<string>('')
  const [q, setQ] = useState('')

  const [drawerOpen, setDrawerOpen] = useState(false)
  const [editing, setEditing] = useState<DataSource | null>(null)
  const [testResult, setTestResult] = useState<{ source: DataSource; result: SourceTestResult } | null>(null)
  const [introspectResult, setIntrospectResult] = useState<{ source: DataSource; result: IntrospectResult } | null>(null)
  const [busyId, setBusyId] = useState<number | null>(null)
  const [packBusyId, setPackBusyId] = useState<number | null>(null)
  const [accessPack, setAccessPack] = useState<{
    source: DataSource
    result?: AccessPackResult
    error?: string
    code?: string
  } | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const params: { kind?: string; status?: string; enabled?: boolean; q?: string; limit: number; offset: number } = {
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
      }
      if (kind) params.kind = kind
      if (status) params.status = status
      if (enabled) params.enabled = enabled === '1'
      if (q.trim()) params.q = q.trim()
      const r = await sourceAdminApi.list(params)
      setRows(r.items ?? [])
      setTotal(r.total ?? 0)
      setWarning(r.warning ?? '')
      setError(null)
    } catch (e: any) {
      if (e?.status === 403) setError({ msg: errText(e), status: 403 })
      else setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [page, kind, status, enabled, q])

  useEffect(() => {
    void load()
  }, [load])

  const runTest = async (s: DataSource) => {
    setBusyId(s.id)
    try {
      const r = await sourceAdminApi.test(s.id)
      setTestResult({ source: s, result: r })
      await load()
    } catch (e: any) {
      setTestResult({
        source: s,
        result: { ok: false, message: errText(e), elapsed_ms: 0, warning: '' },
      })
    } finally {
      setBusyId(null)
    }
  }

  const runIntrospect = async (s: DataSource) => {
    setBusyId(s.id)
    try {
      const r = await sourceAdminApi.introspect(s.id)
      setIntrospectResult({ source: s, result: r })
      await load()
    } catch (e: any) {
      message.error(errText(e))
      Modal.error({
        title: '读取结构失败',
        content: (
          <div style={{ lineHeight: 1.8 }}>
            <div>数据源：{s.code}</div>
            <div>错误：{errText(e)}</div>
            {e?.code ? <div>错误码：{e.code}</div> : null}
          </div>
        ),
      })
    } finally {
      setBusyId(null)
    }
  }

  const runAccessPack = async (s: DataSource) => {
    setPackBusyId(s.id)
    try {
      const result = await sourceAdminApi.draftAccessPack(s.id)
      setAccessPack({ source: s, result })
    } catch (e: any) {
      setAccessPack({
        source: s,
        error: errText(e),
        code: e?.code && e.code !== 'UNKNOWN' ? e.code : e?.status ? `HTTP ${e.status}` : '',
      })
      message.error(errText(e))
    } finally {
      setPackBusyId(null)
    }
  }

  const confirmAccessPack = (s: DataSource) => {
    Modal.confirm({
      title: `为数据源 ${s.code} 生成接入包草案？`,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="source-access-pack-confirm">
          <div>会读取已登记的数据集和字段，补全字段映射，并生成对象映射、指标口径、验收问题的草稿。</div>
          <div>只生成草稿，不会确认或发布，也不会改动已发布配置。</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>生成后请到「数据集 / 字段」「指标口径」继续编辑确认。</div>
        </div>
      ),
      okText: '生成草案',
      cancelText: '取消',
      onOk: async () => {
        await runAccessPack(s)
      },
    })
  }

  const toggleEnabled = async (s: DataSource) => {
    const next = !s.enabled
    setBusyId(s.id)
    try {
      await sourceAdminApi.update(s.id, { enabled: next })
      message.success(next ? `已启用 ${s.code}` : `已停用 ${s.code}`)
      await load()
    } catch (e: any) {
      message.error(errText(e))
    } finally {
      setBusyId(null)
    }
  }

  const removeSource = (s: DataSource) => {
    Modal.confirm({
      title: `确认删除数据源 ${s.code}？`,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="source-delete-confirm">
          {s.name && <div>名称：{s.name}</div>}
          <div>会同时删除它名下的数据集与字段（级联删除），不能恢复。</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>已配置的指标/数据范围不会自动调整。</div>
        </div>
      ),
      okText: '确认删除',
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          await sourceAdminApi.remove(s.id)
          message.success(`已删除数据源 ${s.code}`)
          await load()
        } catch (e: any) {
          message.error(errText(e))
          throw e
        }
      },
    })
  }

  const filtered = kind || status || enabled || q.trim()

  const cols: ColumnsType<DataSource> = [
    {
      title: '编码 / 名称',
      dataIndex: 'code',
      width: 210,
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
      width: 110,
      render: (v: string) => <Tag color="blue">{SOURCE_KIND_LABEL[v] ?? v}</Tag>,
    },
    {
      title: '连接配置',
      key: 'config',
      width: 230,
      render: (_: unknown, r) => (
        <Tooltip title={<pre style={{ margin: 0, fontSize: 12 }}>{JSON.stringify(r.config ?? {}, null, 2)}</pre>}>
          <Text style={{ fontSize: 12 }} ellipsis>
            {configSummary(r)}
          </Text>
        </Tooltip>
      ),
    },
    { title: '负责人', dataIndex: 'owner_login', width: 100, render: (v: string) => v || '—' },
    {
      title: '状态',
      key: 'status',
      width: 130,
      render: (_: unknown, r) => (
        <Space size={4} wrap>
          <Tag color={SOURCE_STATUS_COLOR[r.status] ?? 'default'}>{SOURCE_STATUS_LABEL[r.status] ?? r.status}</Tag>
          {r.enabled ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>}
        </Space>
      ),
    },
    {
      title: '最近测试',
      key: 'test',
      width: 190,
      render: (_: unknown, r) =>
        !r.last_test_at ? (
          <Text type="secondary">—</Text>
        ) : (
          <Space direction="vertical" size={0}>
            <Space size={4}>
              {r.last_test_ok ? <Tag color="green">成功</Tag> : <Tag color="red">失败</Tag>}
              <Text type="secondary" style={{ fontSize: 12 }}>
                {fmt(r.last_test_at)}
              </Text>
            </Space>
            {r.last_test_msg && (
              <Tooltip title={r.last_test_msg}>
                <Text type="secondary" style={{ fontSize: 12 }} ellipsis>
                  {r.last_test_msg}
                </Text>
              </Tooltip>
            )}
          </Space>
        ),
    },
    {
      title: '操作',
      key: 'action',
      width: 430,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Space size={4} wrap>
          <Button size="small" loading={busyId === r.id} onClick={() => void runTest(r)}>
            测试
          </Button>
          <Button size="small" loading={busyId === r.id} onClick={() => void runIntrospect(r)}>
            读结构
          </Button>
          <Button
            size="small"
            loading={packBusyId === r.id}
            disabled={packBusyId === r.id}
            data-testid={`source-access-pack-${r.code}`}
            onClick={() => confirmAccessPack(r)}
          >
            生成接入包草案
          </Button>
          <Button
            size="small"
            onClick={() => {
              setEditing(r)
              setDrawerOpen(true)
            }}
          >
            编辑
          </Button>
          <Button size="small" loading={busyId === r.id} onClick={() => void toggleEnabled(r)}>
            {r.enabled ? '停用' : '启用'}
          </Button>
          <Button size="small" danger onClick={() => removeSource(r)}>
            删除
          </Button>
        </Space>
      ),
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = (
      <div data-testid="sources-forbidden">
        <PageState kind="forbidden" text="没有权限访问数据源" hint="需要功能码 office.admin.config；请联系管理员。" />
      </div>
    )
  } else if (error && rows.length === 0) {
    body = (
      <div data-testid="sources-error">
        <PageState kind="error" text="数据源没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="sources-empty">
        <PageState
          kind="empty"
          text={filtered ? '没有符合条件的数据源' : '还没有数据源'}
          hint="新增数据源后可以测试连通、读结构生成数据集草稿。"
          extra={
            <Button
              type="primary"
              onClick={() => {
                setEditing(null)
                setDrawerOpen(true)
              }}
            >
              新增数据源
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
        <Table<DataSource>
          size="small"
          rowKey="id"
          loading={loading}
          columns={cols}
          dataSource={rows}
          scroll={{ x: 1400 }}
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
    <Page
      title="数据源"
      extra={
        <Space>
          <Button onClick={() => navigate('/admin/fields')}>数据集 / 字段</Button>
          <Button onClick={() => navigate('/admin/metrics')}>指标口径</Button>
          <Button onClick={() => navigate('/admin/feedback')}>反馈队列</Button>
          <Button onClick={() => void load()} loading={loading}>
            刷新
          </Button>
          <Button
            type="primary"
            onClick={() => {
              setEditing(null)
              setDrawerOpen(true)
            }}
          >
            新增数据源
          </Button>
        </Space>
      }
    >
      <div data-testid="admin-sources">
        {warning && (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 12 }}
            message={warning}
            data-testid="sources-warning"
          />
        )}
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 12 }}
          data-testid="access-pack-hint"
          message="「生成接入包草案」只生成/补全字段映射，以及对象映射、指标口径、验收问题的草稿，不会确认或发布。"
          description="生成后请到「数据集 / 字段」「指标口径」继续编辑确认；已发布配置不会改变。"
        />
        <Card size="small" style={{ marginBottom: 12 }}>
          <Space wrap size={[10, 10]}>
            <Select
              allowClear
              placeholder="类型"
              style={{ width: 150 }}
              value={kind || undefined}
              aria-label="按类型筛选"
              onChange={(v) => {
                setPage(1)
                setKind(v ?? '')
              }}
              options={KIND_OPTIONS}
            />
            <Select
              allowClear
              placeholder="状态"
              style={{ width: 130 }}
              value={status || undefined}
              aria-label="按状态筛选"
              onChange={(v) => {
                setPage(1)
                setStatus(v ?? '')
              }}
              options={SOURCE_STATUSES.map((s) => ({ value: s, label: SOURCE_STATUS_LABEL[s] }))}
            />
            <Select
              allowClear
              placeholder="启停"
              style={{ width: 110 }}
              value={enabled || undefined}
              aria-label="按启停筛选"
              onChange={(v) => {
                setPage(1)
                setEnabled(v ?? '')
              }}
              options={[
                { value: '1', label: '启用' },
                { value: '0', label: '停用' },
              ]}
            />
            <Input.Search
              allowClear
              placeholder="搜索编码 / 名称"
              style={{ width: 240 }}
              value={q}
              aria-label="搜索数据源"
              onChange={(e) => {
                setPage(1)
                setQ(e.target.value)
              }}
            />
          </Space>
        </Card>
        <Card size="small" title={`数据源（共 ${total} 条）`}>
          {body}
        </Card>

        <SourceDrawer
          open={drawerOpen}
          source={editing}
          onClose={() => setDrawerOpen(false)}
          onSaved={async () => {
            setDrawerOpen(false)
            await load()
          }}
        />

        <Modal className="ui07-modal-fit"
          open={!!testResult}
          title={testResult?.result.ok ? '连通测试成功' : '连通测试失败'}
          footer={<Button onClick={() => setTestResult(null)}>关闭</Button>}
          onCancel={() => setTestResult(null)}
          data-testid="source-test-modal"
        >
          {testResult && (
            <div data-testid="source-test-result">
              {!testResult.result.ok && (
                <Alert
                  type="error"
                  showIcon
                  style={{ marginBottom: 12 }}
                  message="连通测试未通过"
                  description={testResult.result.message || '没有返回原因'}
                />
              )}
              <Descriptions
                size="small"
                bordered
                column={1}
                items={[
                  { key: 'source', label: '数据源', children: `${testResult.source.code}（${testResult.source.kind}）` },
                  {
                    key: 'ok',
                    label: '结果',
                    children: testResult.result.ok ? <Tag color="green">成功</Tag> : <Tag color="red">失败</Tag>,
                  },
                  { key: 'message', label: '消息', children: testResult.result.message || '—' },
                  { key: 'elapsed', label: '耗时', children: `${testResult.result.elapsed_ms ?? 0} ms` },
                  { key: 'warning', label: '警告', children: testResult.result.warning || '无' },
                ]}
              />
            </div>
          )}
        </Modal>

        <Modal className="ui07-modal-fit"
          open={!!introspectResult}
          width={780}
          title="读取结构结果"
          footer={
            <Space>
              <Button
                onClick={() => {
                  if (!introspectResult) return
                  const sid = introspectResult.source.id
                  setIntrospectResult(null)
                  navigate(`/admin/fields?source=${sid}`)
                }}
              >
                去数据集 / 字段
              </Button>
              <Button type="primary" onClick={() => setIntrospectResult(null)}>
                关闭
              </Button>
            </Space>
          }
          onCancel={() => setIntrospectResult(null)}
          data-testid="source-introspect-modal"
        >
          {introspectResult && (
            <div data-testid="source-introspect-result">
              <Alert
                type={introspectResult.result.warning ? 'warning' : 'success'}
                showIcon
                style={{ marginBottom: 12 }}
                message={`读取 ${introspectResult.source.code} 的结构：新建 ${introspectResult.result.created} 个草稿数据集，已存在 ${introspectResult.result.existing} 个`}
                description={introspectResult.result.warning || undefined}
              />
              <Table
                size="small"
                rowKey="id"
                pagination={false}
                dataSource={introspectResult.result.datasets ?? []}
                columns={[
                  { title: '编码', dataIndex: 'code', width: 230 },
                  { title: '名称', dataIndex: 'name', width: 180, ellipsis: true },
                  {
                    title: '类型',
                    dataIndex: 'kind',
                    width: 100,
                    render: (v: string) => DATASET_KIND_LABEL[v] ?? v,
                  },
                  {
                    title: '状态',
                    dataIndex: 'created',
                    width: 100,
                    render: (v: boolean) => (v ? <Tag color="green">新建</Tag> : <Tag>已存在</Tag>),
                  },
                  {
                    title: '字段数',
                    key: 'fields',
                    width: 80,
                    render: (_: unknown, r: IntrospectResult['datasets'][number]) => (r.fields ?? []).length,
                  },
                ]}
              />
            </div>
          )}
        </Modal>

        <Modal
          className="ui07-modal-fit"
          open={!!accessPack}
          width={980}
          title={
            accessPack?.error !== undefined
              ? '生成接入包草案失败'
              : accessPack?.result && accessPack.result.datasets.length === 0
                ? '接入包草案：暂无数据集'
                : '接入包草案已生成'
          }
          footer={
            accessPack?.error !== undefined ? (
              <Button onClick={() => setAccessPack(null)}>关闭</Button>
            ) : (
              <Space>
                <Button
                  onClick={() => {
                    setAccessPack(null)
                    navigate('/admin/fields')
                  }}
                >
                  去数据集 / 字段
                </Button>
                <Button
                  onClick={() => {
                    setAccessPack(null)
                    navigate('/admin/metrics')
                  }}
                >
                  去指标口径
                </Button>
                <Button type="primary" onClick={() => setAccessPack(null)}>
                  关闭
                </Button>
              </Space>
            )
          }
          onCancel={() => setAccessPack(null)}
        >
          {accessPack?.error !== undefined ? (
            <div data-testid="source-access-pack-error">
              <Alert
                type="error"
                showIcon
                message="接入包草案没有生成"
                description={
                  <div style={{ lineHeight: 1.9 }}>
                    <div>数据源：{accessPack.source.code}</div>
                    <div>原因：{accessPack.error}</div>
                    {accessPack.code && <div>错误码：{accessPack.code}</div>}
                    <div>数据源列表没有清空，可排查后重试。</div>
                  </div>
                }
              />
            </div>
          ) : accessPack?.result ? (
            <div data-testid="source-access-pack-result">
              <Alert
                type={accessPack.result.datasets.length ? 'success' : 'warning'}
                showIcon
                style={{ marginBottom: 12 }}
                message={
                  accessPack.result.datasets.length
                    ? `已为 ${accessPack.source.code} 生成接入包草案`
                    : `${accessPack.source.code} 还没有已登记数据集`
                }
                description="以下全部是草稿：未确认、未发布，已发布配置没有变化。请到「指标口径」「数据集 / 字段」继续编辑确认。"
              />
              <Space wrap size={[8, 8]} style={{ marginBottom: 12 }} data-testid="access-pack-summary">
                <Tag color="blue">字段映射更新 {accessPack.result.fields.updated.length}</Tag>
                <Tag>字段无需补全 {accessPack.result.fields.unchanged}</Tag>
                <Tag color={accessPack.result.created.object_maps.length ? 'green' : 'default'}>
                  对象映射草案 {accessPack.result.created.object_maps.length}
                </Tag>
                <Tag color={accessPack.result.created.metrics.length ? 'green' : 'default'}>
                  指标口径草案 {accessPack.result.created.metrics.length}
                </Tag>
                <Tag color={accessPack.result.created.acceptance_questions.length ? 'green' : 'default'}>
                  验收问题草案 {accessPack.result.created.acceptance_questions.length}
                </Tag>
              </Space>
              {accessPack.result.datasets.length > 0 && (
                <div style={{ marginBottom: 12 }}>
                  <Text type="secondary">数据集：{accessPack.result.datasets.map((d) => d.code).join('、')}</Text>
                </div>
              )}
              {accessPack.result.notes.length > 0 && (
                <Alert
                  type="warning"
                  showIcon
                  style={{ marginBottom: 12 }}
                  data-testid="access-pack-notes"
                  message="说明"
                  description={
                    <ul style={{ margin: 0, paddingLeft: 18 }}>
                      {accessPack.result.notes.map((n, i) => (
                        <li key={i}>{n}</li>
                      ))}
                    </ul>
                  }
                />
              )}

              {(accessPack.result.fields.updated.length > 0 || accessPack.result.fields.unchanged > 0) && (
                <Card
                  size="small"
                  style={{ marginBottom: 12 }}
                  title={`字段映射（更新 ${accessPack.result.fields.updated.length}，无需补全 ${accessPack.result.fields.unchanged}）`}
                >
                  {accessPack.result.fields.updated.length > 0 ? (
                    <div data-testid="access-pack-fields">
                      <Table
                        size="small"
                        rowKey={(r) => `${r.dataset_id}-${r.source_name}`}
                        pagination={false}
                        dataSource={accessPack.result.fields.updated}
                        columns={[
                          { title: '数据集', dataIndex: 'dataset_code', width: 180, ellipsis: true },
                          { title: '字段', dataIndex: 'source_name', width: 140 },
                          {
                            title: '补全内容',
                            key: 'changes',
                            render: (_: unknown, r: AccessPackResult['fields']['updated'][number]) =>
                              packChangesText(r.changes),
                          },
                        ]}
                      />
                    </div>
                  ) : (
                    <Text type="secondary">没有需要补全的字段</Text>
                  )}
                </Card>
              )}

              {accessPack.result.created.object_maps.length > 0 && (
                <Card
                  size="small"
                  style={{ marginBottom: 12 }}
                  title={`对象映射草案（新建 ${accessPack.result.created.object_maps.length} 条）`}
                >
                  <div data-testid="access-pack-object-maps">
                    <Table
                      size="small"
                      rowKey={(r) =>
                        r.id != null ? `id-${r.id}` : `${r.object_type}-${r.source_field}-${r.source_value}`
                      }
                      pagination={{ pageSize: 5, size: 'small', hideOnSinglePage: true }}
                      dataSource={accessPack.result.created.object_maps}
                      columns={[
                        { title: '对象类型', dataIndex: 'object_type', width: 100 },
                        { title: '数据集', dataIndex: 'dataset_code', width: 170, ellipsis: true },
                        { title: '源字段', dataIndex: 'source_field', width: 150, ellipsis: true },
                        { title: '源值', dataIndex: 'source_value', width: 110, ellipsis: true },
                        { title: '标准名', dataIndex: 'canonical_name', ellipsis: true },
                      ]}
                    />
                  </div>
                </Card>
              )}

              {accessPack.result.created.metrics.length > 0 && (
                <Card
                  size="small"
                  style={{ marginBottom: 12 }}
                  title={`指标口径草案（新建 ${accessPack.result.created.metrics.length} 个，均未确认、未发布）`}
                >
                  <div data-testid="access-pack-metrics">
                    <Table
                      size="small"
                      rowKey={(r) => (r.id != null ? `id-${r.id}` : String(r.code ?? r.name))}
                      pagination={false}
                      dataSource={accessPack.result.created.metrics}
                      columns={[
                        { title: '编码', dataIndex: 'code', width: 260, ellipsis: true },
                        { title: '名称', dataIndex: 'name', width: 150, ellipsis: true },
                        { title: '公式', dataIndex: 'formula', width: 120, ellipsis: true },
                        {
                          title: '状态',
                          dataIndex: 'status',
                          width: 80,
                          render: (v: string) => <Tag>{v === 'draft' ? '草稿' : v}</Tag>,
                        },
                        { title: '版本', dataIndex: 'version_id', width: 70 },
                      ]}
                    />
                  </div>
                </Card>
              )}

              {accessPack.result.created.acceptance_questions.length > 0 && (
                <Card
                  size="small"
                  style={{ marginBottom: 12 }}
                  title={`验收问题草案（新建 ${accessPack.result.created.acceptance_questions.length} 条）`}
                >
                  <div data-testid="access-pack-acceptance">
                    <Table
                      size="small"
                      rowKey={(r) => (r.id != null ? `id-${r.id}` : String(r.metric_code))}
                      pagination={false}
                      dataSource={accessPack.result.created.acceptance_questions}
                      columns={[
                        { title: '编号', dataIndex: 'id', width: 70 },
                        { title: '指标', dataIndex: 'metric_code', width: 240, ellipsis: true },
                        { title: '问题', dataIndex: 'question', ellipsis: true },
                        {
                          title: '期望',
                          key: 'expected',
                          width: 240,
                          render: (_: unknown, r: AccessPackResult['created']['acceptance_questions'][number]) => (
                            <Text style={{ fontSize: 12 }}>{packExpectedText(r)}</Text>
                          ),
                        },
                      ]}
                    />
                  </div>
                </Card>
              )}

              {packSkippedRows(accessPack.result).length > 0 && (
                <Card
                  size="small"
                  style={{ marginBottom: 12 }}
                  title={`已跳过（${packSkippedRows(accessPack.result).length}）`}
                >
                  <div data-testid="access-pack-skipped">
                    <Table
                      size="small"
                      rowKey="key"
                      pagination={{ pageSize: 10, size: 'small', hideOnSinglePage: true }}
                      dataSource={packSkippedRows(accessPack.result)}
                      columns={[
                        { title: '类别', dataIndex: 'kind', width: 90 },
                        { title: '对象', dataIndex: 'target', width: 360, ellipsis: true },
                        { title: '原因', dataIndex: 'reason', width: 190 },
                        { title: '说明', dataIndex: 'message', ellipsis: true },
                      ]}
                    />
                  </div>
                </Card>
              )}
            </div>
          ) : null}
        </Modal>
      </div>
    </Page>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 新增 / 编辑数据源
// ══════════════════════════════════════════════════════════════════════

const CFG_FIELDS: Record<string, { key: string; label: string; placeholder?: string; help?: string }[]> = {
  api: [
    { key: 'base_url', label: 'base_url', placeholder: 'http://127.0.0.1:8202', help: '只支持 http(s)，只做 GET' },
    { key: 'openapi_path', label: 'openapi_path', placeholder: '/v3/api-docs' },
    { key: 'test_path', label: 'test_path', placeholder: '/api/v1/system/health', help: '测试连通时请求；缺省用 openapi_path' },
    { key: 'auth_header', label: 'auth_header', placeholder: 'Authorization' },
    { key: 'auth_scheme', label: 'auth_scheme', placeholder: 'Bearer' },
    { key: 'timeout_s', label: 'timeout_s', placeholder: '10' },
    { key: 'paths', label: 'paths（只读路径白名单）', placeholder: '/api/v1/system/health，逗号分隔；空=全部 GET' },
  ],
  db: [
    { key: 'schema', label: 'schema', placeholder: '数据库/模式名', help: '缺省用连接默认库' },
    { key: 'objects', label: 'objects（表/视图）', placeholder: 'table_a, schema.table_b；空=整 schema' },
    { key: 'max_objects', label: 'max_objects', placeholder: '200' },
  ],
  file: [
    { key: 'subdir', label: 'subdir', placeholder: '可选子目录（data/office_import/<code>/ 下）' },
    { key: 'files', label: 'files（文件名）', placeholder: 'a.csv, b.xlsx；空=目录内全部' },
  ],
}

function SourceDrawer({
  open,
  source,
  onClose,
  onSaved,
}: {
  open: boolean
  source: DataSource | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const isEdit = !!source
  const [code, setCode] = useState('')
  const [name, setName] = useState('')
  const [kind, setKind] = useState('api')
  const [cfgText, setCfgText] = useState<Record<string, string>>({})
  const [credentialRef, setCredentialRef] = useState('')
  const [networkZone, setNetworkZone] = useState('')
  const [owner, setOwner] = useState('')
  const [enabled, setEnabled] = useState(true)
  const [status, setStatus] = useState('draft')
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  const cfgToText = useCallback((c: Record<string, any>): Record<string, string> => {
    const out: Record<string, string> = {}
    for (const f of CFG_FIELDS.api.concat(CFG_FIELDS.db, CFG_FIELDS.file)) {
      const v = c?.[f.key]
      if (v === undefined || v === null) out[f.key] = ''
      else if (Array.isArray(v)) out[f.key] = v.join(', ')
      else out[f.key] = String(v)
    }
    return out
  }, [])

  useEffect(() => {
    if (!open) return
    setErr('')
    setCode(source?.code ?? '')
    setName(source?.name ?? '')
    setKind(source?.kind ?? 'api')
    setCfgText(cfgToText(source?.config ?? {}))
    setCredentialRef(source?.credential_ref ?? '')
    setNetworkZone(source?.network_zone ?? '')
    setOwner(source?.owner_login ?? '')
    setEnabled(source ? !!source.enabled : true)
    setStatus(source?.status ?? 'draft')
  }, [open, source, cfgToText])

  const baseConfig = useMemo(() => source?.config ?? {}, [source])

  const buildConfig = (kindValue: string): Record<string, any> => {
    const out: Record<string, any> = { ...baseConfig }
    const setText = (k: string) => {
      const v = (cfgText[k] ?? '').trim()
      if (v) out[k] = v
      else delete out[k]
    }
    const setNumber = (k: string) => {
      const v = (cfgText[k] ?? '').trim()
      if (v && Number.isFinite(Number(v))) out[k] = Number(v)
      else delete out[k]
    }
    const setList = (k: string) => {
      const arr = (cfgText[k] ?? '')
        .split(/[,，\n]/)
        .map((x) => x.trim())
        .filter(Boolean)
      if (arr.length) out[k] = arr
      else delete out[k]
    }
    if (kindValue === 'api') {
      ;['base_url', 'openapi_path', 'test_path', 'auth_header', 'auth_scheme'].forEach(setText)
      setNumber('timeout_s')
      setList('paths')
    } else if (kindValue === 'db') {
      setText('schema')
      setList('objects')
      setNumber('max_objects')
    } else if (kindValue === 'file') {
      setText('subdir')
      setList('files')
    }
    return out
  }

  const save = async () => {
    const c = code.trim()
    setErr('')
    if (!isEdit && !CODE_RE.test(c)) {
      setErr('数据源代码只能是字母/数字/下划线（1~64 位），且不能以数字开头')
      return
    }
    if (credentialRef.trim() && !CRED_RE.test(credentialRef.trim())) {
      setErr('credential_ref 只能是环境变量名/密钥引用名，不能填明文凭证')
      return
    }
    const config = buildConfig(kind)
    if (!isEdit && kind === 'api' && !String(config.base_url || '').trim()) {
      setErr('接口类型需要填写 base_url（http/https）')
      return
    }
    setSaving(true)
    try {
      if (!isEdit) {
        const body: SourceInput = {
          code: c,
          name: name.trim(),
          kind,
          config,
          credential_ref: credentialRef.trim(),
          network_zone: networkZone.trim(),
          owner_login: owner.trim(),
          enabled,
          status,
        }
        await sourceAdminApi.create(body)
        message.success('数据源已新增')
      } else if (source) {
        const patch: SourcePatch = {}
        if (name.trim() !== source.name) patch.name = name.trim()
        if (cfgTextChanged(source.config, cfgText, kind)) patch.config = config
        if (credentialRef.trim() !== source.credential_ref) patch.credential_ref = credentialRef.trim()
        if (networkZone.trim() !== source.network_zone) patch.network_zone = networkZone.trim()
        if (owner.trim() !== source.owner_login) patch.owner_login = owner.trim()
        if (enabled !== !!source.enabled) patch.enabled = enabled
        if (status !== source.status) patch.status = status
        if (Object.keys(patch).length === 0) {
          message.info('没有改动')
          setSaving(false)
          return
        }
        await sourceAdminApi.update(source.id, patch)
        message.success('数据源已更新')
      }
      await onSaved()
    } catch (e: any) {
      setErr(errText(e))
    } finally {
      setSaving(false)
    }
  }

  const fields = CFG_FIELDS[kind] ?? []

  return (
    <Drawer
      open={open}
      width={680}
      title={isEdit ? `编辑数据源 ${source?.code}` : '新增数据源'}
      onClose={onClose}
      destroyOnClose
      footer={
        <Space style={{ float: 'right' }}>
          <Button onClick={onClose}>取消</Button>
          <Button type="primary" loading={saving} onClick={() => void save()} data-testid="source-save">
            保存
          </Button>
        </Space>
      }
    >
      <div data-testid="source-form" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>编码（code，创建后不可改）</Text>
            <Input
              value={code}
              disabled={isEdit}
              placeholder="字母/数字/下划线，如 crm_api"
              aria-label="数据源编码"
              onChange={(e) => setCode(e.target.value)}
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>名称</Text>
            <Input value={name} placeholder="展示名称" aria-label="数据源名称" onChange={(e) => setName(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>类型</Text>
            <Select
              style={{ width: '100%' }}
              value={kind}
              disabled={isEdit}
              aria-label="数据源类型"
              onChange={(v) => setKind(v)}
              options={KIND_OPTIONS}
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>状态</Text>
            <Select
              style={{ width: '100%' }}
              value={status}
              aria-label="数据源状态"
              onChange={(v) => setStatus(v)}
              options={SOURCE_STATUSES.map((s) => ({ value: s, label: SOURCE_STATUS_LABEL[s] }))}
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>负责人（登录名）</Text>
            <Input value={owner} placeholder="留空默认当前登录人" aria-label="数据源负责人" onChange={(e) => setOwner(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>网络区域</Text>
            <Input value={networkZone} placeholder="如 内网 / 专线 / 互联网" aria-label="网络区域" onChange={(e) => setNetworkZone(e.target.value)} />
          </div>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <Switch checked={enabled} onChange={setEnabled} aria-label="启用数据源" />
          <Text>启用（停用后不能用于查询/测试）</Text>
        </div>

        <Card size="small" title={`连接配置（${SOURCE_KIND_LABEL[kind] ?? kind}）`}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            {kind === 'api' && (
              <Alert
                type="info"
                showIcon
                message="只做只读 GET：新增后先「测试」，再「读结构」（按 OpenAPI 生成草稿数据集/字段）。"
              />
            )}
            {kind === 'db' && (
              <Alert
                type="info"
                showIcon
                message="未配置 OFFICE_DB_READONLY_DSN 时会回落现有业务连接（只读事务）；正式上线前请配置只读账号，并在 credential_ref 填环境变量名。"
              />
            )}
            {kind === 'file' && (
              <Alert
                type="info"
                showIcon
                message="文件需放到 data/office_import/<数据源编码>/ 下（csv/xlsx）；读结构会按表头生成草稿字段。"
              />
            )}
            {fields.map((f) => (
              <div key={f.key}>
                <Text type="secondary" style={{ fontSize: 12 }}>{f.label}</Text>
                <Input
                  value={cfgText[f.key] ?? ''}
                  placeholder={f.placeholder}
                  onChange={(e) => setCfgText((prev) => ({ ...prev, [f.key]: e.target.value }))}
                />
                {f.help && (
                  <div style={{ color: '#8c8c8c', fontSize: 12, marginTop: 2 }}>{f.help}</div>
                )}
              </div>
            ))}
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>credential_ref（只填环境变量 / 密钥引用名）</Text>
              <Input
                value={credentialRef}
                placeholder="如 OFFICE_DB_READONLY_DSN；不要填明文口令/DSN/token"
                aria-label="凭证引用名"
                onChange={(e) => setCredentialRef(e.target.value)}
              />
              <div style={{ color: '#8c8c8c', fontSize: 12, marginTop: 2 }}>
                后端只按这个名字去读环境变量或 .env；明文 URL/口令会被拒绝（BAD_CREDENTIAL_REF）。
              </div>
            </div>
          </div>
        </Card>

        {err && <Alert type="error" showIcon message={err} data-testid="source-form-error" />}
      </div>
    </Drawer>
  )
}

/** 判断 config 是否有改动（编辑态） */
function cfgTextChanged(original: Record<string, any>, cfgText: Record<string, string>, kind: string): boolean {
  for (const f of CFG_FIELDS[kind] ?? []) {
    const v = original?.[f.key]
    let orig = ''
    if (v === undefined || v === null) orig = ''
    else if (Array.isArray(v)) orig = v.join(', ')
    else orig = String(v)
    const now = (cfgText[f.key] ?? '').trim()
    const o = orig.trim()
    if (f.key === 'paths' || f.key === 'objects' || f.key === 'files') {
      const a = o.split(/[,，\n]/).map((x) => x.trim()).filter(Boolean).join(',')
      const b = now.split(/[,，\n]/).map((x) => x.trim()).filter(Boolean).join(',')
      if (a !== b) return true
    } else if (o !== now) return true
  }
  return false
}
