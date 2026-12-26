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
  Table,
  Tag,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import Page from '../../components/ui/Page'
import PageState from '../../components/ui/PageState'
import { useAuth } from '../../store/auth'
import { datasetAdminApi, type DatasetRow } from '../../api/admin/datasets'
import { metricAdminApi, type MetricDef } from '../../api/admin/metrics'
import {
  CONDITION_OPS,
  RULE_KINDS,
  RULE_KIND_COLOR,
  RULE_KIND_LABEL,
  RULE_SEVERITIES,
  RULE_SEVERITY_COLOR,
  RULE_SEVERITY_LABEL,
  RULE_STATUSES,
  RULE_STATUS_COLOR,
  RULE_STATUS_LABEL,
  RULE_VERSION_STATUS_COLOR,
  RULE_VERSION_STATUS_LABEL,
  ruleAdminApi,
  type AlertScanHit,
  type AlertScanResult,
  type RuleDef,
  type RuleDetail,
  type RuleVersion,
  type RuleVersionInput,
} from '../../api/admin/rules'

const { Text } = Typography
const PAGE_SIZE = 20
const RULE_CODE_RE = /^[A-Za-z0-9_-]{1,64}$/

const fmt = (v?: string | null) => {
  if (!v) return '—'
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return v
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
const errText = (e: any) => e?.message || '请稍后再试'
const short = (v: string, n = 8) => (v ? v.slice(0, n) : '—')
const stableJson = (v: any) => JSON.stringify(v ?? {})
const parseScalar = (s: string): any => {
  const t = s.trim()
  if (t === '') return ''
  if (/^-?\d+(\.\d+)?$/.test(t)) return Number(t)
  if (t === 'true') return true
  if (t === 'false') return false
  if (t === 'null') return null
  return t
}

export default function Rules() {
  const navigate = useNavigate()
  return (
    <Page
      title="规则"
      extra={
        <Space>
          <Button onClick={() => navigate('/admin/metrics')}>指标口径</Button>
          <Button onClick={() => navigate('/admin/fields')}>数据集 / 字段</Button>
          <Button onClick={() => navigate('/admin/sources')}>数据源</Button>
        </Space>
      }
    >
      <div data-testid="admin-rules">
        <RulesTab />
      </div>
    </Page>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 规则列表
// ══════════════════════════════════════════════════════════════════════

function RulesTab() {
  const { message } = App.useApp()
  const [rows, setRows] = useState<RuleDef[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [page, setPage] = useState(1)
  const [kindFilter, setKindFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [q, setQ] = useState('')
  const [metrics, setMetrics] = useState<MetricDef[]>([])
  const [datasets, setDatasets] = useState<DatasetRow[]>([])
  const [refErr, setRefErr] = useState('')

  const [drawerId, setDrawerId] = useState<number | null>(null)
  const [drawerRefresh, setDrawerRefresh] = useState(0)
  const [formOpen, setFormOpen] = useState(false)
  const [formRule, setFormRule] = useState<RuleDef | null>(null)
  const [scanning, setScanning] = useState<'all' | number | null>(null)
  const [scanResult, setScanResult] = useState<{ title: string; result: AlertScanResult } | null>(null)

  useEffect(() => {
    metricAdminApi
      .list({ limit: 100 })
      .then((r) => setMetrics(r.items ?? []))
      .catch((e) => setRefErr(`指标下拉加载失败：${errText(e)}`))
    datasetAdminApi
      .list({ limit: 100 })
      .then((r) => setDatasets(r.items ?? []))
      .catch((e) => setRefErr(`数据集下拉加载失败：${errText(e)}`))
  }, [])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const params: { kind?: string; status?: string; q?: string; limit: number; offset: number } = {
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
      }
      if (kindFilter) params.kind = kindFilter
      if (statusFilter) params.status = statusFilter
      if (q.trim()) params.q = q.trim()
      const r = await ruleAdminApi.list(params)
      setRows(r.items ?? [])
      setTotal(r.total ?? 0)
      setError(null)
    } catch (e: any) {
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [page, kindFilter, statusFilter, q])

  useEffect(() => {
    void load()
  }, [load])

  const onChanged = useCallback(() => {
    void load()
    setDrawerRefresh((n) => n + 1)
  }, [load])

  const scan = async (ruleCode?: string, rowId?: number) => {
    setScanning(rowId ?? 'all')
    try {
      const r = await ruleAdminApi.scan({ dry_run: true, rule_code: ruleCode || null })
      setScanResult({
        title: ruleCode ? `预警 dry-run 扫描：${ruleCode}` : '预警 dry-run 扫描（全部启用规则）',
        result: r,
      })
    } catch (e: any) {
      setScanResult({
        title: ruleCode ? `预警 dry-run 扫描：${ruleCode}` : '预警 dry-run 扫描（全部启用规则）',
        result: {
          status: 'error',
          message: errText(e),
          dry_run: true,
          scanned_rules: 0,
          evaluated: 0,
          hits: 0,
          created: 0,
          skipped: 0,
          items: [],
          errors: [],
        },
      })
    } finally {
      setScanning(null)
    }
  }

  const removeRule = (r: RuleDef) => {
    Modal.confirm({
      title: `确认删除规则 ${r.code}？`,
      width: 560,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="rule-delete-confirm">
          <div>名称：{r.name || '—'}</div>
          <div>会删除规则定义及全部版本，不能恢复。</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            若规则已生效，删除后会自动刷新 rules 快照（产生新的配置发布记录）；已产生的待办/通知不会撤回。
          </div>
        </div>
      ),
      okText: '确认删除',
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          await ruleAdminApi.remove(r.id)
          message.success(`已删除规则 ${r.code}`)
          await load()
        } catch (e: any) {
          message.error(errText(e))
          throw e
        }
      },
    })
  }

  const cols: ColumnsType<RuleDef> = [
    {
      title: '编码 / 名称',
      dataIndex: 'code',
      width: 250,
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
      width: 80,
      render: (v: string) => <Tag color={RULE_KIND_COLOR[v] ?? 'default'}>{RULE_KIND_LABEL[v] ?? v}</Tag>,
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 80,
      render: (v: string) => <Tag color={RULE_STATUS_COLOR[v] ?? 'default'}>{RULE_STATUS_LABEL[v] ?? v}</Tag>,
    },
    { title: '负责人', dataIndex: 'owner_login', width: 100, render: (v: string) => v || '—' },
    {
      title: '当前版本',
      key: 'current',
      width: 90,
      render: (_: unknown, r) => (r.current_version_no ? `v${r.current_version_no}` : '—'),
    },
    {
      title: '严重级',
      key: 'severity',
      width: 90,
      render: (_: unknown, r) =>
        r.current_severity ? (
          <Tag color={RULE_SEVERITY_COLOR[r.current_severity] ?? 'default'}>
            {RULE_SEVERITY_LABEL[r.current_severity] ?? r.current_severity}
          </Tag>
        ) : (
          '—'
        ),
    },
    { title: '更新时间', dataIndex: 'updated_at', width: 140, render: (v: string | null) => fmt(v) },
    {
      title: '操作',
      key: 'action',
      width: 300,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Space size={4} wrap>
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
              setFormRule(r)
              setFormOpen(true)
            }}
          >
            编辑
          </Button>
          {r.kind === 'alert' && (
            <Button
              size="small"
              data-testid={`rule-scan-${r.id}`}
              loading={scanning === r.id}
              onClick={(e) => {
                e.stopPropagation()
                void scan(r.code, r.id)
              }}
            >
              扫描
            </Button>
          )}
          <Button
            size="small"
            danger
            onClick={(e) => {
              e.stopPropagation()
              removeRule(r)
            }}
          >
            删除
          </Button>
        </Space>
      ),
    },
  ]

  const filtered = kindFilter || statusFilter || q.trim()

  let body: React.ReactNode
  if (error?.status === 403) {
    body = (
      <div data-testid="rules-forbidden">
        <PageState kind="forbidden" text="没有权限访问规则" hint="需要功能码 office.admin.config；请联系管理员。" />
      </div>
    )
  } else if (error && rows.length === 0) {
    body = (
      <div data-testid="rules-error">
        <PageState kind="error" text="规则没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="rules-empty">
        <PageState
          kind="empty"
          text={filtered ? '没有符合条件的规则' : '还没有规则'}
          hint="新建规则后，在详情里创建版本（条件 DSL）→ 责任人确认 → 发布；预警规则可做 dry-run 扫描。"
          extra={
            <Button
              type="primary"
              onClick={() => {
                setFormRule(null)
                setFormOpen(true)
              }}
            >
              新建规则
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
        <Table<RuleDef>
          size="small"
          rowKey="id"
          loading={loading}
          columns={cols}
          dataSource={rows}
          scroll={{ x: 1200 }}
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
    <>
      <Card size="small" style={{ marginBottom: 12 }} data-testid="rules-filters">
        <Space wrap size={[10, 10]}>
          <Select
            allowClear
            placeholder="类型"
            style={{ width: 140 }}
            value={kindFilter || undefined}
            aria-label="按类型筛选规则"
            onChange={(v) => {
              setPage(1)
              setKindFilter(v ?? '')
            }}
            options={RULE_KINDS.map((k) => ({ value: k, label: `${RULE_KIND_LABEL[k]}（${k}）` }))}
          />
          <Select
            allowClear
            placeholder="状态"
            style={{ width: 130 }}
            value={statusFilter || undefined}
            aria-label="按状态筛选规则"
            onChange={(v) => {
              setPage(1)
              setStatusFilter(v ?? '')
            }}
            options={RULE_STATUSES.map((s) => ({ value: s, label: RULE_STATUS_LABEL[s] }))}
          />
          <Input.Search
            allowClear
            placeholder="搜索编码 / 名称"
            style={{ width: 240 }}
            value={q}
            aria-label="搜索规则"
            onChange={(e) => {
              setPage(1)
              setQ(e.target.value)
            }}
          />
          <Button
            onClick={() => {
              setKindFilter('')
              setStatusFilter('')
              setQ('')
              setPage(1)
            }}
          >
            清空筛选
          </Button>
          <Button onClick={() => void load()} loading={loading}>
            刷新
          </Button>
          <Button
            type="primary"
            data-testid="rule-create"
            onClick={() => {
              setFormRule(null)
              setFormOpen(true)
            }}
          >
            新建规则
          </Button>
          <Button data-testid="scan-all" loading={scanning === 'all'} onClick={() => void scan()}>
            预警 dry-run 扫描
          </Button>
          {refErr && (
            <Text type="secondary" style={{ fontSize: 12 }}>
              {refErr}
            </Text>
          )}
        </Space>
      </Card>

      <Card size="small" title={`规则（共 ${total} 条）`}>
        {body}
      </Card>

      <RuleFormModal
        open={formOpen}
        rule={formRule}
        onClose={() => setFormOpen(false)}
        onSaved={async () => {
          setFormOpen(false)
          message.success('规则已保存')
          onChanged()
        }}
      />

      <RuleDrawer
        ruleId={drawerId}
        refreshKey={drawerRefresh}
        metrics={metrics}
        datasets={datasets}
        onClose={() => setDrawerId(null)}
        onChanged={onChanged}
        onEdit={(r) => {
          setFormRule(r)
          setFormOpen(true)
        }}
      />

      <ScanResultModal
        title={scanResult?.title || ''}
        result={scanResult?.result || null}
        onClose={() => setScanResult(null)}
      />
    </>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 新建 / 编辑规则定义
// ══════════════════════════════════════════════════════════════════════

function RuleFormModal({
  open,
  rule,
  onClose,
  onSaved,
}: {
  open: boolean
  rule: RuleDef | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const { user } = useAuth()
  const isEdit = !!rule
  const [code, setCode] = useState('')
  const [name, setName] = useState('')
  const [kind, setKind] = useState('prescreen')
  const [scopeText, setScopeText] = useState('{}')
  const [owner, setOwner] = useState('')
  const [status, setStatus] = useState('draft')
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setErr('')
    setCode(rule?.code ?? '')
    setName(rule?.name ?? '')
    setKind(rule?.kind ?? 'prescreen')
    setScopeText(rule ? JSON.stringify(rule.scope ?? {}, null, 2) : '{}')
    setOwner(rule?.owner_login ?? user?.username ?? '')
    setStatus(rule?.status ?? 'draft')
  }, [open, rule, user])

  const save = () => {
    setErr('')
    if (!isEdit && !RULE_CODE_RE.test(code.trim())) {
      setErr('规则编码只能是字母/数字/下划线/短横线（1~64 位，不能含冒号）')
      return
    }
    let scope: Record<string, any> = {}
    if (scopeText.trim()) {
      try {
        const parsed = JSON.parse(scopeText)
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          setErr('scope 必须是 JSON 对象')
          return
        }
        scope = parsed
      } catch {
        setErr('scope 不是合法 JSON')
        return
      }
    }
    Modal.confirm({
      title: isEdit ? `确认保存规则 ${rule?.code}？` : '确认新建规则？',
      width: 540,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="rule-save-confirm">
          <div>编码：{code}</div>
          <div>名称：{name || '—'}</div>
          <div>类型：{RULE_KIND_LABEL[kind] ?? kind}（{kind}）</div>
          <div>状态：{RULE_STATUS_LABEL[status] ?? status}</div>
          <div>负责人：{owner || '—'}</div>
          <div>scope：{JSON.stringify(scope)}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            这里只改规则定义；条件/阈值等由版本管理，确认并发布后才生效。
          </div>
        </div>
      ),
      okText: '确认保存',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          if (isEdit && rule) {
            const patch: Record<string, any> = {}
            if (name.trim() !== rule.name) patch.name = name.trim()
            if (kind !== rule.kind) patch.kind = kind
            if (stableJson(scope) !== stableJson(rule.scope ?? {})) patch.scope = scope
            if (owner.trim() !== rule.owner_login) patch.owner_login = owner.trim()
            if (status !== rule.status) patch.status = status
            if (Object.keys(patch).length === 0) {
              message.info('没有改动')
              return
            }
            await ruleAdminApi.update(rule.id, patch)
          } else {
            await ruleAdminApi.create({
              code: code.trim(),
              name: name.trim(),
              kind,
              scope,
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
      title={isEdit ? `编辑规则 ${rule?.code}` : '新建规则'}
      width={640}
      onCancel={onClose}
      onOk={save}
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="rule-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>编码（code，创建后不可改；字母/数字/下划线/短横线）</Text>
            <Input value={code} disabled={isEdit} aria-label="规则编码" placeholder="如 TEST-UI05E-1" onChange={(e) => setCode(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>名称</Text>
            <Input value={name} aria-label="规则名称" onChange={(e) => setName(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>类型（kind）</Text>
            <Select
              style={{ width: '100%' }}
              value={kind}
              aria-label="规则类型"
              onChange={(v) => setKind(v)}
              options={RULE_KINDS.map((k) => ({ value: k, label: `${RULE_KIND_LABEL[k]}（${k}）` }))}
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>状态</Text>
            <Select
              style={{ width: '100%' }}
              value={status}
              aria-label="规则状态"
              onChange={(v) => setStatus(v)}
              options={RULE_STATUSES.map((s) => ({ value: s, label: RULE_STATUS_LABEL[s] }))}
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>责任人（登录名）</Text>
            <Input value={owner} aria-label="规则负责人" onChange={(e) => setOwner(e.target.value)} />
          </div>
        </div>
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>scope（JSON 对象，可选）</Text>
          <Input.TextArea
            value={scopeText}
            aria-label="规则范围 scope"
            autoSize={{ minRows: 3, maxRows: 6 }}
            placeholder='{"object_type":"wo"}'
            onChange={(e) => setScopeText(e.target.value)}
          />
        </div>
        {err && <Alert type="error" showIcon message={err} data-testid="rule-form-error" />}
      </div>
    </Modal>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 规则详情抽屉：基础信息 + 版本
// ══════════════════════════════════════════════════════════════════════

const TL = ({ v, label }: { v: string | null | undefined; label: string }) =>
  v ? (
    <span>
      {v}
      <span style={{ color: '#8c8c8c', fontSize: 12 }}> · {fmt(label)}</span>
    </span>
  ) : (
    <span>—</span>
  )

function RuleDrawer({
  ruleId,
  refreshKey,
  metrics,
  datasets,
  onClose,
  onChanged,
  onEdit,
}: {
  ruleId: number | null
  refreshKey: number
  metrics: MetricDef[]
  datasets: DatasetRow[]
  onClose: () => void
  onChanged: () => void
  onEdit: (r: RuleDef) => void
}) {
  const { message } = App.useApp()
  const [detail, setDetail] = useState<RuleDetail | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [opError, setOpError] = useState('')
  const [versionOpen, setVersionOpen] = useState(false)
  const [publishTarget, setPublishTarget] = useState<RuleVersion | null>(null)

  const load = useCallback(async (id: number) => {
    setLoading(true)
    try {
      const r = await ruleAdminApi.get(id)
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
    if (ruleId == null) {
      setDetail(null)
      setError(null)
      setOpError('')
      return
    }
    void load(ruleId)
  }, [ruleId, refreshKey, load])

  const reload = async () => {
    if (ruleId != null) {
      await load(ruleId)
      onChanged()
    }
  }

  const confirmVersion = (v: RuleVersion) => {
    if (!detail) return
    setOpError('')
    Modal.confirm({
      title: `确认规则版本 v${v.version_no}？`,
      width: 580,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="rule-version-confirm-dialog">
          <div>规则：{detail.code}（{detail.name}）</div>
          <div>版本负责人：{v.owner_login || '—'}</div>
          <div>条件：<Text code>{JSON.stringify(v.condition)}</Text></div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            只有规则责任人可确认；确认后版本状态变为「已确认」，还需要发布才会生效。
          </div>
        </div>
      ),
      okText: '确认',
      cancelText: '取消',
      onOk: async () => {
        try {
          await ruleAdminApi.confirmVersion(detail.id, v.id)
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
        open={ruleId != null}
        width={1220}
        title={
          ruleId == null ? '规则详情' : (
            <Space size={8} wrap>
              <span data-testid="rule-drawer-title">规则 #{ruleId}</span>
              {detail && <Text code>{detail.code}</Text>}
              {detail && (
                <Tag color={RULE_KIND_COLOR[detail.kind] ?? 'default'}>{RULE_KIND_LABEL[detail.kind] ?? detail.kind}</Tag>
              )}
              {detail && (
                <Tag color={RULE_STATUS_COLOR[detail.status] ?? 'default'}>{RULE_STATUS_LABEL[detail.status] ?? detail.status}</Tag>
              )}
            </Space>
          )
        }
        onClose={onClose}
        destroyOnClose
      >
        {loading && !detail ? (
          <PageState kind="loading" text="加载规则…" />
        ) : error ? (
          <div data-testid="rule-detail-error">
            {error.status === 404 ? (
              <PageState kind="notfound" text="没有这个规则" hint={error.msg} />
            ) : (
              <PageState kind="error" text="规则没加载出来" hint={error.msg} onRetry={() => ruleId != null && void load(ruleId)} />
            )}
          </div>
        ) : detail ? (
          <div data-testid="rule-detail">
            <Descriptions
              size="small"
              bordered
              column={2}
              items={[
                { key: 'code', label: '编码', children: <Text code>{detail.code}</Text> },
                { key: 'name', label: '名称', children: detail.name || '—' },
                { key: 'kind', label: '类型', children: `${RULE_KIND_LABEL[detail.kind] ?? detail.kind}（${detail.kind}）` },
                {
                  key: 'status',
                  label: '状态',
                  children: <Tag color={RULE_STATUS_COLOR[detail.status] ?? 'default'}>{RULE_STATUS_LABEL[detail.status] ?? detail.status}</Tag>,
                },
                { key: 'owner', label: '责任人', children: detail.owner_login || '—' },
                { key: 'current', label: '当前生效版本', children: detail.current_version_no ? `v${detail.current_version_no}` : '—' },
                {
                  key: 'severity',
                  label: '当前严重级',
                  children: detail.current_severity ? (
                    <Tag color={RULE_SEVERITY_COLOR[detail.current_severity] ?? 'default'}>
                      {RULE_SEVERITY_LABEL[detail.current_severity] ?? detail.current_severity}
                    </Tag>
                  ) : (
                    '—'
                  ),
                },
                { key: 'created', label: '创建时间', children: fmt(detail.created_at) },
                {
                  key: 'scope',
                  label: 'scope（范围）',
                  span: 2,
                  children: (
                    <Text code style={{ fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>
                      {JSON.stringify(detail.scope ?? {})}
                    </Text>
                  ),
                },
              ]}
            />

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', margin: '16px 0 8px' }}>
              <Text strong style={{ fontSize: 15 }}>规则版本（{detail.versions?.length ?? 0}）</Text>
              <Space>
                <Button onClick={() => onEdit(detail)}>编辑基础信息</Button>
                <Button type="primary" data-testid="rule-version-new" onClick={() => setVersionOpen(true)}>
                  新建版本
                </Button>
              </Space>
            </div>

            {opError && (
              <Alert type="error" showIcon message={opError} style={{ marginBottom: 10 }} data-testid="rule-op-error" closable onClose={() => setOpError('')} />
            )}

            {detail.versions?.length === 0 ? (
              <PageState kind="empty" text="还没有规则版本" hint="新建版本（条件 DSL + 阈值/严重级/触发配置），责任人确认后发布。" />
            ) : (
              <RuleVersionTable
                detail={detail}
                onConfirm={confirmVersion}
                onPublish={(v) => setPublishTarget(v)}
              />
            )}
          </div>
        ) : null}
      </Drawer>

      <RuleVersionFormModal
        open={versionOpen}
        rule={detail}
        metrics={metrics}
        datasets={datasets}
        onClose={() => setVersionOpen(false)}
        onSaved={async () => {
          setVersionOpen(false)
          message.success('规则版本已创建（草稿）')
          await reload()
        }}
      />

      <RulePublishModal
        rule={detail}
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

function RuleVersionTable({
  detail,
  onConfirm,
  onPublish,
}: {
  detail: RuleDetail
  onConfirm: (v: RuleVersion) => void
  onPublish: (v: RuleVersion) => void
}) {
  const cols: ColumnsType<RuleVersion> = [
    {
      title: '版本',
      dataIndex: 'version_no',
      width: 100,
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
      render: (v: string) => <Tag color={RULE_VERSION_STATUS_COLOR[v] ?? 'default'}>{RULE_VERSION_STATUS_LABEL[v] ?? v}</Tag>,
    },
    {
      title: '严重级',
      dataIndex: 'severity',
      width: 80,
      render: (v: string) => <Tag color={RULE_SEVERITY_COLOR[v] ?? 'default'}>{RULE_SEVERITY_LABEL[v] ?? v}</Tag>,
    },
    {
      title: '条件（condition）',
      dataIndex: 'condition',
      width: 260,
      ellipsis: true,
      render: (v: Record<string, any>) => (
        <Text code style={{ fontSize: 12 }}>
          {JSON.stringify(v)}
        </Text>
      ),
    },
    { title: '负责人', dataIndex: 'owner_login', width: 100, render: (v: string) => v || '—' },
    {
      title: '确认',
      key: 'confirmed',
      width: 160,
      render: (_: unknown, r) => <TL v={r.confirmed_by} label={r.confirmed_at || ''} />,
    },
    {
      title: '发布',
      key: 'published',
      width: 160,
      render: (_: unknown, r) => <TL v={r.published_by} label={r.published_at || ''} />,
    },
    {
      title: '变更说明',
      dataIndex: 'change_note',
      width: 180,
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
            <Button size="small" type="primary" data-testid={`rule-version-confirm-${r.id}`} onClick={() => onConfirm(r)}>
              确认
            </Button>
          )}
          {r.status === 'confirmed' && (
            <Button size="small" type="primary" data-testid={`rule-version-publish-${r.id}`} onClick={() => onPublish(r)}>
              发布
            </Button>
          )}
        </Space>
      ),
    },
  ]
  return (
    <Table<RuleVersion>
      size="small"
      rowKey="id"
      columns={cols}
      dataSource={detail.versions}
      pagination={false}
      scroll={{ x: 1250 }}
      expandable={{
        expandedRowRender: (v) => (
          <Descriptions
            size="small"
            bordered
            column={2}
            items={[
              { key: 'cond', label: 'condition', span: 2, children: <pre style={{ margin: 0, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{JSON.stringify(v.condition, null, 2)}</pre> },
              { key: 'thr', label: 'threshold', span: 2, children: <pre style={{ margin: 0, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{JSON.stringify(v.threshold, null, 2)}</pre> },
              { key: 'trig', label: 'trigger', span: 2, children: <pre style={{ margin: 0, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{JSON.stringify(v.trigger ?? {}, null, 2)}</pre> },
              { key: 'mref', label: 'measure_refs', children: <Text code style={{ fontSize: 12 }}>{JSON.stringify(v.measure_refs ?? [])}</Text> },
              { key: 'basis', label: '依据', children: `doc_id=${v.basis_doc_id ?? '—'} / ${v.basis_clause || '—'}` },
              { key: 'msg', label: 'message_template', span: 2, children: <span style={{ whiteSpace: 'pre-wrap' }}>{v.message_template || '—'}</span> },
              { key: 'sug', label: 'suggestion', span: 2, children: <span style={{ whiteSpace: 'pre-wrap' }}>{v.suggestion || '—'}</span> },
              { key: 'eff', label: 'effective_from', children: fmt(v.effective_from) },
              { key: 'note', label: 'change_note', children: <span style={{ whiteSpace: 'pre-wrap' }}>{v.change_note || '—'}</span> },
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
// 条件 DSL 编辑器（all / any / not + 叶子 field / ref）
// ══════════════════════════════════════════════════════════════════════

let condSeq = 0
const newCondId = () => `c${++condSeq}`

type CondNode =
  | { id: string; type: 'all' | 'any'; children: CondNode[] }
  | { id: string; type: 'not'; child: CondNode }
  | {
      id: string
      type: 'leaf'
      leafKind: 'field' | 'ref'
      field: string
      metric: string
      op: string
      value: string
      query: string
    }

const newCondLeaf = (): CondNode => ({
  id: newCondId(),
  type: 'leaf',
  leafKind: 'field',
  field: '',
  metric: '',
  op: '=',
  value: '',
  query: '',
})

const newCondGroup = (type: 'all' | 'any', children: CondNode[]): CondNode => ({ id: newCondId(), type, children })
const newCondNot = (child: CondNode): CondNode => ({ id: newCondId(), type: 'not', child })

interface BuiltCond {
  ok: boolean
  value?: Record<string, any>
  error?: string
}

function buildCondition(node: CondNode): BuiltCond {
  if (node.type === 'all' || node.type === 'any') {
    if (!node.children.length) return { ok: false, error: `${node.type} 至少需要一个子条件` }
    const values: Record<string, any>[] = []
    for (const child of node.children) {
      const r = buildCondition(child)
      if (!r.ok) return r
      values.push(r.value as Record<string, any>)
    }
    return { ok: true, value: { [node.type]: values } }
  }
  if (node.type === 'not') {
    const r = buildCondition(node.child)
    if (!r.ok) return r
    return { ok: true, value: { not: r.value } }
  }
  if (node.type !== 'leaf') return { ok: false, error: '条件节点类型不支持' }
  const leaf: Record<string, any> = { op: node.op }
  if (node.leafKind === 'field') {
    const name = node.field.trim()
    if (!name) return { ok: false, error: '字段条件需要填写字段名' }
    leaf.field = name
  } else {
    const code = node.metric.trim()
    if (!code) return { ok: false, error: '指标引用需要选择指标' }
    leaf.ref = `metric:${code}`
  }
  if (node.op !== 'is_null') {
    const raw = node.value.trim()
    if (raw === '') return { ok: false, error: `${leaf.field || leaf.ref} 的条件缺少比较值` }
    if (node.op === 'in' || node.op === 'not_in') {
      const arr = raw.split(/[,，]/).map((x) => parseScalar(x)).filter((x) => x !== '')
      if (!arr.length) return { ok: false, error: `${node.op} 需要至少一个比较值` }
      leaf.value = arr
    } else if (node.op === 'between') {
      const arr = raw.split(/[,，]/).map((x) => parseScalar(x))
      if (arr.length !== 2) return { ok: false, error: 'between 需要两个值（逗号分隔）' }
      leaf.value = arr
    } else {
      leaf.value = parseScalar(raw)
    }
  }
  if (node.leafKind === 'ref' && node.query.trim()) {
    try {
      const q = JSON.parse(node.query)
      if (!q || typeof q !== 'object' || Array.isArray(q)) {
        return { ok: false, error: '指标引用的 query 必须是 JSON 对象' }
      }
      leaf.query = q
    } catch {
      return { ok: false, error: '指标引用的 query 不是合法 JSON' }
    }
  }
  return { ok: true, value: leaf }
}

function CondNodeEditor({
  node,
  onChange,
  onRemove,
  metrics,
}: {
  node: CondNode
  onChange: (n: CondNode) => void
  onRemove?: () => void
  metrics: MetricDef[]
}) {
  if (node.type === 'all' || node.type === 'any') {
    return (
      <div data-testid="cond-group" style={{ border: '1px solid #f0f0f0', borderRadius: 8, padding: 8, marginBottom: 8, background: '#fff' }}>
        <Space wrap size={6}>
          <span data-testid="group-type">
            <Select
              size="small"
              style={{ width: 170 }}
              value={node.type}
              options={[
                { value: 'all', label: '全部满足（all）' },
                { value: 'any', label: '任意满足（any）' },
              ]}
              onChange={(v) => onChange({ ...node, type: v as 'all' | 'any' })}
            />
          </span>
          <Button
            size="small"
            data-testid="cond-add-leaf"
            onClick={() => onChange({ ...node, children: [...node.children, newCondLeaf()] })}
          >
            添加条件
          </Button>
          <Button
            size="small"
            data-testid="cond-add-not"
            onClick={() => onChange({ ...node, children: [...node.children, newCondNot(newCondLeaf())] })}
          >
            添加取反
          </Button>
          <Button
            size="small"
            data-testid="cond-add-group"
            onClick={() =>
              onChange({
                ...node,
                children: [...node.children, newCondGroup('all', [newCondLeaf()])],
              })
            }
          >
            添加分组
          </Button>
          {onRemove && (
            <Button size="small" danger data-testid="cond-remove" onClick={onRemove}>
              移除
            </Button>
          )}
        </Space>
        <div style={{ marginTop: 8 }}>
          {node.children.length === 0 && <Text type="secondary">还没有子条件</Text>}
          {node.children.map((child, idx) => (
            <CondNodeEditor
              key={child.id}
              node={child}
              metrics={metrics}
              onChange={(n) =>
                onChange({ ...node, children: node.children.map((c, i) => (i === idx ? n : c)) })
              }
              onRemove={() =>
                onChange({ ...node, children: node.children.filter((_, i) => i !== idx) })
              }
            />
          ))}
        </div>
      </div>
    )
  }
  if (node.type === 'not') {
    return (
      <div data-testid="cond-not" style={{ border: '1px dashed #d9d9d9', borderRadius: 8, padding: 8, marginBottom: 8, background: '#fafafa' }}>
        <Space>
          <Tag color="purple">not 取反</Tag>
          {onRemove && (
            <Button size="small" danger data-testid="cond-remove" onClick={onRemove}>
              移除
            </Button>
          )}
        </Space>
        <div style={{ marginTop: 6 }}>
          <CondNodeEditor
            node={node.child}
            metrics={metrics}
            onChange={(child) => onChange({ ...node, child })}
          />
        </div>
      </div>
    )
  }
  if (node.type !== 'leaf') return null
  return (
    <div data-testid="cond-leaf" style={{ marginBottom: 6 }}>
      <Space wrap size={6}>
        <span data-testid="leaf-kind">
          <Select
            size="small"
            style={{ width: 110 }}
            value={node.leafKind}
            options={[
              { value: 'field', label: '字段' },
              { value: 'ref', label: '指标引用' },
            ]}
            onChange={(v) => onChange({ ...node, leafKind: v as 'field' | 'ref' })}
          />
        </span>
        {node.leafKind === 'field' ? (
          <Input
            size="small"
            style={{ width: 160 }}
            value={node.field}
            aria-label="字段名"
            placeholder="字段名，如 total_budget"
            onChange={(e) => onChange({ ...node, field: e.target.value })}
          />
        ) : (
          <>
            <span data-testid="leaf-ref">
              <Select
                size="small"
                showSearch
                optionFilterProp="label"
                style={{ width: 210 }}
                value={node.metric || undefined}
                placeholder="指标"
                options={metrics.map((m) => ({ value: m.code, label: `${m.code}${m.name ? `（${m.name}）` : ''}` }))}
                onChange={(v) => onChange({ ...node, metric: v ?? '' })}
              />
            </span>
            <Input
              size="small"
              style={{ width: 170 }}
              value={node.query}
              aria-label="查询参数 JSON"
              placeholder='query 可选，如 {"period":"2026"}'
              onChange={(e) => onChange({ ...node, query: e.target.value })}
            />
          </>
        )}
        <span data-testid="leaf-op">
          <Select
            size="small"
            style={{ width: 110 }}
            value={node.op}
            options={CONDITION_OPS.map((op) => ({ value: op, label: op }))}
            onChange={(v) => onChange({ ...node, op: v })}
          />
        </span>
        {node.op !== 'is_null' && (
          <Input
            size="small"
            style={{ width: 150 }}
            value={node.value}
            aria-label="比较值"
            placeholder={['in', 'not_in', 'between'].includes(node.op) ? '逗号分隔多个值' : '值'}
            onChange={(e) => onChange({ ...node, value: e.target.value })}
          />
        )}
        {onRemove && (
          <Button size="small" danger data-testid="cond-remove" onClick={onRemove}>
            移除
          </Button>
        )}
      </Space>
    </div>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 新建规则版本
// ══════════════════════════════════════════════════════════════════════

function RuleVersionFormModal({
  open,
  rule,
  metrics,
  datasets,
  onClose,
  onSaved,
}: {
  open: boolean
  rule: RuleDetail | null
  metrics: MetricDef[]
  datasets: DatasetRow[]
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [condition, setCondition] = useState<CondNode>(() => newCondGroup('all', [newCondLeaf()]))
  const [thresholdText, setThresholdText] = useState('')
  const [severity, setSeverity] = useState('warn')
  const [messageTemplate, setMessageTemplate] = useState('')
  const [suggestion, setSuggestion] = useState('')
  const [basisDocId, setBasisDocId] = useState<number | null>(null)
  const [basisClause, setBasisClause] = useState('')
  const [measureRefs, setMeasureRefs] = useState('')
  const [owner, setOwner] = useState('')
  const [effectiveFrom, setEffectiveFrom] = useState('')
  const [changeNote, setChangeNote] = useState('')
  // trigger
  const [trigMode, setTrigMode] = useState('')
  const [trigSchedule, setTrigSchedule] = useState('')
  const [trigOwners, setTrigOwners] = useState('')
  const [trigOwnerLogin, setTrigOwnerLogin] = useState('')
  const [trigObject, setTrigObject] = useState('')
  const [trigMetricParams, setTrigMetricParams] = useState('')
  const [trigDatasetCode, setTrigDatasetCode] = useState('')
  const [trigObjectField, setTrigObjectField] = useState('')
  const [trigOwnerField, setTrigOwnerField] = useState('')
  const [trigFields, setTrigFields] = useState('')
  const [trigFilters, setTrigFilters] = useState('')
  const [trigRowLimit, setTrigRowLimit] = useState<number | null>(null)
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setCondition(newCondGroup('all', [newCondLeaf()]))
    setThresholdText('')
    setSeverity('warn')
    setMessageTemplate('')
    setSuggestion('')
    setBasisDocId(null)
    setBasisClause('')
    setMeasureRefs('')
    setOwner(rule?.owner_login ?? '')
    setEffectiveFrom('')
    setChangeNote('')
    setTrigMode('')
    setTrigSchedule('')
    setTrigOwners('')
    setTrigOwnerLogin('')
    setTrigObject('')
    setTrigMetricParams('')
    setTrigDatasetCode('')
    setTrigObjectField('')
    setTrigOwnerField('')
    setTrigFields('')
    setTrigFilters('')
    setTrigRowLimit(null)
    setErr('')
  }, [open, rule])

  const condBuilt = useMemo(() => buildCondition(condition), [condition])

  const buildTrigger = (): { ok: boolean; value?: Record<string, any>; error?: string } => {
    const out: Record<string, any> = {}
    if (trigMode) out.mode = trigMode
    if (trigSchedule.trim()) out.schedule = trigSchedule.trim()
    const owners = trigOwners
      .split(/[,，]/)
      .map((x) => x.trim())
      .filter(Boolean)
    if (owners.length) out.owners = owners
    if (trigOwnerLogin.trim()) out.owner_login = trigOwnerLogin.trim()
    if (trigObject.trim()) out.object = trigObject.trim()
    if (trigMode === 'dataset') {
      const ds = trigDatasetCode.trim()
      if (!ds) return { ok: false, error: 'trigger 的 dataset 模式需要选择数据集（dataset_code）' }
      out.dataset_code = ds
      if (trigObjectField.trim()) out.object_field = trigObjectField.trim()
      if (trigOwnerField.trim()) out.owner_field = trigOwnerField.trim()
      const fields = trigFields
        .split(/[,，]/)
        .map((x) => x.trim())
        .filter(Boolean)
      if (fields.length) out.fields = fields
      if (trigFilters.trim()) {
        try {
          const f = JSON.parse(trigFilters)
          if (!Array.isArray(f)) return { ok: false, error: 'trigger.filters 需要 JSON 数组' }
          out.filters = f
        } catch {
          return { ok: false, error: 'trigger.filters 不是合法 JSON' }
        }
      }
      if (trigRowLimit !== null && trigRowLimit !== undefined) out.row_limit = Number(trigRowLimit)
    } else if (trigMetricParams.trim()) {
      try {
        const p = JSON.parse(trigMetricParams)
        if (!p || typeof p !== 'object' || Array.isArray(p)) {
          return { ok: false, error: 'trigger.metric_params 必须是 JSON 对象' }
        }
        out.metric_params = p
      } catch {
        return { ok: false, error: 'trigger.metric_params 不是合法 JSON' }
      }
    }
    return { ok: true, value: out }
  }

  const triggerBuilt = useMemo(
    () => buildTrigger(),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [trigMode, trigSchedule, trigOwners, trigOwnerLogin, trigObject, trigMetricParams, trigDatasetCode, trigObjectField, trigOwnerField, trigFields, trigFilters, trigRowLimit]
  )

  const save = () => {
    if (!rule) return
    setErr('')
    if (!condBuilt.ok) {
      setErr(condBuilt.error || '条件不合法')
      return
    }
    let threshold: any = {}
    if (thresholdText.trim()) {
      try {
        threshold = JSON.parse(thresholdText)
      } catch {
        setErr('threshold 不是合法 JSON')
        return
      }
    }
    if (!triggerBuilt.ok) {
      setErr(triggerBuilt.error || 'trigger 不合法')
      return
    }
    const body: RuleVersionInput = {
      condition: condBuilt.value || {},
      threshold,
      severity,
      message_template: messageTemplate.trim(),
      suggestion: suggestion.trim(),
      basis_doc_id: basisDocId ?? null,
      basis_clause: basisClause.trim(),
      trigger: triggerBuilt.value || {},
      measure_refs: measureRefs
        .split(/[,，]/)
        .map((x) => x.trim())
        .filter(Boolean),
      owner_login: owner.trim(),
      effective_from: effectiveFrom.trim() || null,
      change_note: changeNote.trim(),
    }
    Modal.confirm({
      title: `确认新建规则版本（${rule.code}）？`,
      width: 640,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="rule-version-save-confirm">
          <div>条件：</div>
          <pre style={{ margin: '2px 0 6px', fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all', maxHeight: 140, overflow: 'auto' }}>
            {JSON.stringify(body.condition, null, 2)}
          </pre>
          <div>严重级：{RULE_SEVERITY_LABEL[body.severity] ?? body.severity} · 阈值：{JSON.stringify(body.threshold)}</div>
          <div>触发配置：{JSON.stringify(body.trigger)}</div>
          <div>版本负责人：{body.owner_login || '—'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>新版本为草稿，需责任人确认后才能发布。</div>
        </div>
      ),
      okText: '确认保存',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          await ruleAdminApi.createVersion(rule.id, body)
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
      title={`新建规则版本：${rule?.code ?? ''}`}
      width={900}
      onCancel={onClose}
      onOk={save}
      okText="创建草稿版本"
      cancelText="取消"
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="rule-version-form" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div>
          <Text strong style={{ fontSize: 13 }}>条件（condition DSL）</Text>
          <div className="kb-hint" style={{ lineHeight: 1.8, marginBottom: 6 }}>
            all / any / not 可嵌套；叶子是 <Text code>{'{field,op,value}'}</Text> 或{' '}
            <Text code>{'{ref:"metric:CODE",op,value,query?}'}</Text>；操作符：{CONDITION_OPS.join(' ')}
          </div>
          <div data-testid="cond-editor">
            <CondNodeEditor node={condition} onChange={setCondition} metrics={metrics} />
          </div>
          {!condBuilt.ok && (
            <Alert type="warning" showIcon style={{ marginBottom: 6 }} message={condBuilt.error || '条件不完整'} data-testid="cond-error" />
          )}
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>条件 JSON 预览</Text>
            <pre
              data-testid="cond-preview"
              style={{
                margin: '2px 0 0',
                padding: '6px 8px',
                background: '#fafafa',
                border: '1px solid #f0f0f0',
                borderRadius: 6,
                fontSize: 12,
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-all',
                maxHeight: 120,
                overflow: 'auto',
              }}
            >
              {JSON.stringify(condBuilt.value ?? {}, null, 2)}
            </pre>
          </div>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>阈值 threshold（JSON，可为对象/数字等；缺省 {'{}'}）</Text>
            <Input.TextArea
              value={thresholdText}
              aria-label="阈值 JSON"
              autoSize={{ minRows: 2, maxRows: 3 }}
              placeholder='如 {"total_budget": 0} 或 {"value": 1000000}'
              onChange={(e) => setThresholdText(e.target.value)}
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>严重级 severity</Text>
            <div data-testid="rule-severity">
              <Select
                style={{ width: '100%' }}
                value={severity}
                aria-label="严重级"
                onChange={(v) => setSeverity(v)}
                options={RULE_SEVERITIES.map((s) => ({ value: s, label: `${RULE_SEVERITY_LABEL[s]}（${s}）` }))}
              />
            </div>
            <div style={{ marginTop: 8 }}>
              <Text type="secondary" style={{ fontSize: 12 }}>版本负责人（owner_login）</Text>
              <Input value={owner} aria-label="版本负责人" onChange={(e) => setOwner(e.target.value)} />
            </div>
          </div>
        </div>

        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>消息模板 message_template（可用 {'{rule_code} {actual} {threshold} {field} {ref} {value}'} 等）</Text>
          <Input.TextArea
            value={messageTemplate}
            aria-label="消息模板"
            autoSize={{ minRows: 2, maxRows: 3 }}
            placeholder="如：{rule_code} 实际 {actual} 超过阈值 {threshold}"
            onChange={(e) => setMessageTemplate(e.target.value)}
          />
        </div>
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>处理建议 suggestion</Text>
          <Input.TextArea
            value={suggestion}
            aria-label="处理建议"
            autoSize={{ minRows: 2, maxRows: 3 }}
            onChange={(e) => setSuggestion(e.target.value)}
          />
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 12 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>依据文档 ID（basis_doc_id，可选）</Text>
            <InputNumber
              style={{ width: '100%' }}
              value={basisDocId}
              aria-label="依据文档 ID"
              onChange={(v) => setBasisDocId(v === null || v === undefined ? null : Number(v))}
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>依据条款（basis_clause，可选）</Text>
            <Input value={basisClause} aria-label="依据条款" onChange={(e) => setBasisClause(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>生效时间（effective_from，ISO，可选）</Text>
            <Input value={effectiveFrom} aria-label="生效时间" placeholder="2026-01-01T00:00:00+08:00" onChange={(e) => setEffectiveFrom(e.target.value)} />
          </div>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>关联度量 measure_refs（逗号分隔）</Text>
            <Input value={measureRefs} aria-label="关联度量" placeholder="如 wo.total_budget, metric:budget_result_amount" onChange={(e) => setMeasureRefs(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>变更说明 change_note</Text>
            <Input value={changeNote} aria-label="变更说明" onChange={(e) => setChangeNote(e.target.value)} />
          </div>
        </div>

        <Card size="small" title="触发配置 trigger（预警扫描用；预审/质量规则可留空）">
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 10 }}>
            <div data-testid="trigger-mode">
              <Text type="secondary" style={{ fontSize: 12 }}>模式 mode</Text>
              <Select
                allowClear
                style={{ width: '100%' }}
                value={trigMode || undefined}
                placeholder="未指定"
                options={[
                  { value: 'metric', label: '指标（metric）' },
                  { value: 'dataset', label: '数据集（dataset）' },
                ]}
                onChange={(v) => setTrigMode(v ?? '')}
              />
            </div>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>调度 schedule</Text>
              <Input value={trigSchedule} aria-label="调度" placeholder="manual / hourly / daily / 30m" onChange={(e) => setTrigSchedule(e.target.value)} />
            </div>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>负责人列表 owners（逗号分隔）</Text>
              <Input value={trigOwners} aria-label="负责人列表" placeholder="如 admin, gdzczy" onChange={(e) => setTrigOwners(e.target.value)} />
            </div>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>对象 object（可选）</Text>
              <Input value={trigObject} aria-label="触发对象" placeholder="metric 模式缺省为指标编码/规则编码" onChange={(e) => setTrigObject(e.target.value)} />
            </div>
            <div>
              <Text type="secondary" style={{ fontSize: 12 }}>单人负责人 owner_login（可选）</Text>
              <Input value={trigOwnerLogin} aria-label="触发单人负责人" onChange={(e) => setTrigOwnerLogin(e.target.value)} />
            </div>
          </div>
          {trigMode === 'dataset' ? (
            <div style={{ marginTop: 10 }}>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr 1fr', gap: 10 }}>
                <div data-testid="trigger-dataset">
                  <Text type="secondary" style={{ fontSize: 12 }}>数据集 dataset_code</Text>
                  <Select
                    allowClear
                    showSearch
                    optionFilterProp="label"
                    style={{ width: '100%' }}
                    value={trigDatasetCode || undefined}
                    options={datasets.map((d) => ({ value: d.code, label: `${d.code}${d.name ? `（${d.name}）` : ''}` }))}
                    onChange={(v) => setTrigDatasetCode(v ?? '')}
                  />
                </div>
                <div>
                  <Text type="secondary" style={{ fontSize: 12 }}>对象字段 object_field</Text>
                  <Input value={trigObjectField} aria-label="对象字段" placeholder="缺省 id" onChange={(e) => setTrigObjectField(e.target.value)} />
                </div>
                <div>
                  <Text type="secondary" style={{ fontSize: 12 }}>负责人字段 owner_field</Text>
                  <Input value={trigOwnerField} aria-label="负责人字段" onChange={(e) => setTrigOwnerField(e.target.value)} />
                </div>
                <div>
                  <Text type="secondary" style={{ fontSize: 12 }}>行数上限 row_limit</Text>
                  <InputNumber
                    style={{ width: '100%' }}
                    value={trigRowLimit}
                    aria-label="行数上限"
                    onChange={(v) => setTrigRowLimit(v === null || v === undefined ? null : Number(v))}
                  />
                </div>
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, marginTop: 8 }}>
                <div>
                  <Text type="secondary" style={{ fontSize: 12 }}>读取字段 fields（逗号分隔，可选）</Text>
                  <Input value={trigFields} aria-label="读取字段" onChange={(e) => setTrigFields(e.target.value)} />
                </div>
                <div>
                  <Text type="secondary" style={{ fontSize: 12 }}>过滤 filters（JSON 数组，可选）</Text>
                  <Input value={trigFilters} aria-label="触发过滤 JSON" placeholder='[{"field":"deleted_flag","op":"=","value":0}]' onChange={(e) => setTrigFilters(e.target.value)} />
                </div>
              </div>
            </div>
          ) : (
            <div style={{ marginTop: 10 }}>
              <Text type="secondary" style={{ fontSize: 12 }}>指标查询参数 metric_params（JSON 对象，可选）</Text>
              <Input
                value={trigMetricParams}
                aria-label="指标查询参数 JSON"
                placeholder='{"period":"2026"}'
                onChange={(e) => setTrigMetricParams(e.target.value)}
              />
            </div>
          )}
          <div style={{ marginTop: 8 }}>
            <Text type="secondary" style={{ fontSize: 12 }}>trigger JSON 预览</Text>
            <pre
              data-testid="trigger-preview"
              style={{
                margin: '2px 0 0',
                padding: '6px 8px',
                background: '#fafafa',
                border: '1px solid #f0f0f0',
                borderRadius: 6,
                fontSize: 12,
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-all',
                maxHeight: 90,
                overflow: 'auto',
              }}
            >
              {JSON.stringify(triggerBuilt.value ?? {}, null, 2)}
            </pre>
            {!triggerBuilt.ok && <Alert type="warning" showIcon style={{ marginTop: 6 }} message={triggerBuilt.error || 'trigger 不完整'} />}
          </div>
        </Card>

        {err && <Alert type="error" showIcon message={err} data-testid="rule-version-form-error" />}
      </div>
    </Modal>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 发布
// ══════════════════════════════════════════════════════════════════════

function RulePublishModal({
  rule,
  version,
  onClose,
  onDone,
}: {
  rule: RuleDetail | null
  version: RuleVersion | null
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
    if (!rule || !version) return
    setErr('')
    if (version.status !== 'confirmed' && version.status !== 'published') {
      setErr('只有已确认的版本可以发布')
      return
    }
    Modal.confirm({
      title: `确认发布 ${rule.code} v${version.version_no}？`,
      width: 560,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="rule-publish-confirm-dialog">
          <div>规则：{rule.code}（{rule.name}）</div>
          <div>版本：v{version.version_no} · 严重级：{RULE_SEVERITY_LABEL[version.severity] ?? version.severity}</div>
          <div>备注：{note || '—'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            发布会把该版本置为 published、旧 published 版本置为 retired，并生成新的 rules 配置快照（可在「配置发布」页回滚）。
          </div>
        </div>
      ),
      okText: '确认发布',
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: async () => {
        setSaving(true)
        try {
          const r = await ruleAdminApi.publish(rule.id, { version_id: version.id, note: note.trim() })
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
      title={`发布规则版本：${rule?.code ?? ''} v${version?.version_no ?? ''}`}
      width={560}
      onCancel={onClose}
      onOk={() => void publish()}
      okText="发布"
      cancelText="取消"
      okButtonProps={{ danger: true }}
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="rule-publish-modal" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div style={{ lineHeight: 1.9 }}>
          <div>条件：<Text code>{JSON.stringify(version?.condition ?? {})}</Text></div>
          <div>严重级：{RULE_SEVERITY_LABEL[version?.severity ?? ''] ?? version?.severity}</div>
          <div>版本负责人：{version?.owner_login || '—'}</div>
          <div>状态：{RULE_VERSION_STATUS_LABEL[version?.status ?? ''] ?? version?.status}</div>
        </div>
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>发布备注（可选）</Text>
          <Input value={note} aria-label="发布备注" placeholder="发布说明" onChange={(e) => setNote(e.target.value)} />
        </div>
        {err && <Alert type="error" showIcon message={err} data-testid="rule-publish-error" />}
      </div>
    </Modal>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 预警 dry-run 扫描结果
// ══════════════════════════════════════════════════════════════════════

function ScanResultModal({
  title,
  result,
  onClose,
}: {
  title: string
  result: AlertScanResult | null
  onClose: () => void
}) {
  const hitCols: ColumnsType<AlertScanHit> = [
    { title: '规则', dataIndex: 'rule_code', width: 200 },
    { title: '版本', dataIndex: 'rule_version', width: 60, render: (v: number) => `v${v}` },
    {
      title: '严重级',
      dataIndex: 'severity',
      width: 80,
      render: (v: string) => <Tag color={RULE_SEVERITY_COLOR[v] ?? 'default'}>{RULE_SEVERITY_LABEL[v] ?? v}</Tag>,
    },
    { title: '负责人', dataIndex: 'owner_login', width: 110 },
    { title: '对象', dataIndex: 'object', width: 110 },
    { title: '实际值', dataIndex: 'actual', width: 120, render: (v: any) => (typeof v === 'object' ? JSON.stringify(v) : String(v ?? '—')) },
    { title: '阈值', dataIndex: 'threshold', width: 110, render: (v: any) => (typeof v === 'object' ? JSON.stringify(v) : String(v ?? '—')) },
    { title: '消息', dataIndex: 'message', ellipsis: true },
    { title: 'dedupe_key', dataIndex: 'dedupe_key', width: 260, ellipsis: true },
  ]
  return (
    <Modal className="ui07-modal-fit"
      open={!!result}
      title={title || '预警 dry-run 扫描'}
      width={1180}
      footer={<Button onClick={onClose}>关闭</Button>}
      onCancel={onClose}
      destroyOnClose
    >
      {result && (
        <div data-testid="scan-result">
          <div style={{ marginBottom: 10 }} data-testid="scan-status">
            {result.status === 'ok' ? (
              <Tag color="green">扫描完成</Tag>
            ) : result.status === 'not_configured' ? (
              <Tag>未配置预警规则</Tag>
            ) : (
              <Tag color="red">扫描失败</Tag>
            )}
            {result.dry_run ? <Tag color="blue">dry-run（只评估，不落待办/不发通知）</Tag> : <Tag color="red">非 dry-run</Tag>}
          </div>
          {result.message && <Alert type={result.status === 'ok' ? 'info' : 'error'} showIcon style={{ marginBottom: 10 }} message={result.message} />}
          {result.dry_run && (
            <Alert
              type="info"
              showIcon
              style={{ marginBottom: 10 }}
              message={`dry-run 结果：评估 ${result.evaluated} 次、命中 ${result.hits} 条；新建待办 ${result.created}、通知发送 ${result.notify?.sent ?? 0}（未落通知）`}
            />
          )}
          <Descriptions
            size="small"
            bordered
            column={3}
            items={[
              { key: 'scanned', label: '扫描规则数', children: result.scanned_rules },
              { key: 'evaluated', label: '评估次数', children: result.evaluated },
              { key: 'hits', label: '命中', children: result.hits },
              { key: 'created', label: '新建待办', children: result.created },
              { key: 'skipped', label: '跳过（重复）', children: result.skipped },
              { key: 'notify', label: '通知发送 / 跳过 / 失败', children: `${result.notify?.sent ?? 0} / ${result.notify?.skipped ?? 0} / ${result.notify?.failed ?? 0}` },
              { key: 'date', label: '扫描日期', children: result.date || '—' },
              {
                key: 'run',
                label: 'run_id',
                span: 2,
                children: <Text data-testid="scan-run-id" code style={{ fontSize: 12 }}>{result.run_id || '—'}</Text>,
              },
            ]}
          />
          {(result.skipped_rules ?? []).length > 0 && (
            <div style={{ marginTop: 8 }}>
              <Text type="secondary">按调度跳过的规则：{(result.skipped_rules || []).join('、')}</Text>
            </div>
          )}
          <h4 style={{ margin: '14px 0 6px' }}>命中项（{result.items?.length ?? 0}）</h4>
          {result.items?.length ? (
            <div data-testid="scan-hits">
              <Table<AlertScanHit>
                size="small"
                rowKey={(r, i) => `${r.rule_code}-${r.owner_login}-${r.object}-${i}`}
                columns={hitCols}
                dataSource={result.items}
                pagination={false}
                scroll={{ x: 1150 }}
              />
            </div>
          ) : (
            <Text type="secondary">没有命中项</Text>
          )}
          {(result.errors ?? []).length > 0 && (
            <div style={{ marginTop: 12 }} data-testid="scan-errors">
              <Alert
                type="warning"
                showIcon
                message={`扫描错误（${(result.errors || []).length}）`}
                description={
                  <ul style={{ margin: 0, paddingLeft: 18 }}>
                    {(result.errors || []).map((e, i) => (
                      <li key={i}>
                        {e.rule_code || '—'}
                        {e.owner_login ? ` / ${e.owner_login}` : ''}
                        {e.object ? ` / 对象 ${e.object}` : ''}：{e.error?.code || 'ERROR'} {e.error?.message || ''}
                      </li>
                    ))}
                  </ul>
                }
              />
            </div>
          )}
        </div>
      )}
    </Modal>
  )
}
