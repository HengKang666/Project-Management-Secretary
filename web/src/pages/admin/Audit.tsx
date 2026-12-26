import { useCallback, useEffect, useState } from 'react'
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
  Tabs,
  Tag,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import Page from '../../components/ui/Page'
import PageState from '../../components/ui/PageState'
import {
  ANOMALY_CATEGORIES,
  ANOMALY_CATEGORY_LABEL,
  AUDIT_SOURCES,
  AUDIT_SOURCE_LABEL,
  AUDIT_STATUSES,
  GAP_KINDS,
  GAP_STATUSES,
  GAP_STATUS_COLOR,
  GAP_STATUS_LABEL,
  RUN_STATUSES,
  auditAdminApi,
  type AdminRunItem,
  type AdminSummary,
  type AnomaliesResult,
  type AuditItem,
  type AuditQuery,
  type ConfigGapRow,
  type GapPatchInput,
  type ReplayResult,
} from '../../api/admin/audit'
import { INTENT_CODE_LABEL, INTENT_CODES, INTENT_MODULES } from './intentMeta'

const { Text } = Typography
const PAGE_SIZE = 20

const fmt = (v?: string | null) => {
  if (!v) return '—'
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return v
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
const errText = (e: any) => {
  const msg = e?.message || ''
  if (e?.status === 422 && (!msg || /status code 422/.test(msg))) {
    return '提交内容格式不正确（422），请检查字段格式'
  }
  return msg || '请稍后再试'
}
const jsonText = (v: any) => {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'string') {
    try {
      return JSON.stringify(JSON.parse(v), null, 2)
    } catch {
      return v
    }
  }
  try {
    return JSON.stringify(v, null, 2)
  } catch {
    return String(v)
  }
}
const preStyle: React.CSSProperties = {
  margin: 0,
  padding: 8,
  background: '#fafafa',
  border: '1px solid #f0f0f0',
  borderRadius: 4,
  fontSize: 12,
  whiteSpace: 'pre-wrap',
  wordBreak: 'break-word',
  maxHeight: 280,
  overflow: 'auto',
}
const shortId = (v?: string | null) => (v ? `${v.slice(0, 8)}…` : '—')

const STATUS_COLOR: Record<string, string> = {
  success: 'green',
  done: 'green',
  failed: 'red',
  denied: 'red',
  cancelled: 'default',
  running: 'blue',
  stopped: 'default',
}

const COUNT_LABELS: [string, string][] = [
  ['sources', '数据源'],
  ['datasets', '数据集'],
  ['fields', '字段'],
  ['object_maps', '对象映射'],
  ['dataset_rels', '数据集关系'],
  ['metrics', '指标口径'],
  ['rules', '规则'],
  ['intent_rules', '意图路由'],
  ['tools', '工具登记'],
  ['tool_policies', '工具策略'],
  ['function_grants', '功能授权'],
  ['data_policies', '数据策略'],
  ['doc_policies', '文档策略'],
  ['releases', '配置发布'],
  ['acceptance_questions', '验收问题'],
  ['config_gaps', '配置缺口'],
  ['eval_cases', '评测题'],
  ['org_memory', '组织标准'],
  ['feedback', '反馈'],
  ['config_changes', '配置变更'],
]
const countLine = (v: any) => {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'object') {
    const parts = Object.entries(v).map(([k, x]) => `${k}=${x === null || x === undefined ? '—' : x}`)
    return parts.join(' · ') || '—'
  }
  return String(v)
}

export default function Audit() {
  const [tab, setTab] = useState('summary')
  return (
    <Page title="审计">
      <div data-testid="admin-audit">
        <p className="page-sub">写操作、确认和配置变更都有记录，可按人、按对象回查。</p>
        <Tabs
          activeKey={tab}
          onChange={setTab}
          items={[
            { key: 'summary', label: '汇总', children: <SummaryTab /> },
            { key: 'audit', label: '审计', children: <AuditTab /> },
            { key: 'runs', label: '运行', children: <RunsTab /> },
            { key: 'gaps', label: '配置缺口', children: <GapsTab /> },
            { key: 'anomalies', label: '异常', children: <AnomaliesTab /> },
          ]}
        />
      </div>
    </Page>
  )
}

// ───────────────────────────── 汇总 ─────────────────────────────

function SummaryTab() {
  const [data, setData] = useState<AdminSummary | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tick, setTick] = useState(0)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const r = await auditAdminApi.summary()
      setData(r)
    } catch (e: any) {
      setData(null)
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [])
  useEffect(() => {
    void load()
  }, [load, tick])

  if (error?.status === 403) {
    return (
      <div data-testid="summary-forbidden">
        <PageState
          kind="forbidden"
          text="没有权限查看管理汇总"
          hint="需要功能码 office.admin.config；请联系管理员。"
        />
      </div>
    )
  }
  if (error) {
    return (
      <div data-testid="summary-error">
        <PageState kind="error" text="汇总没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  }
  if (loading && !data) {
    return (
      <div data-testid="summary-loading">
        <PageState kind="loading" text="加载管理汇总…" />
      </div>
    )
  }
  if (!data) return null

  const h = data.health || {}
  const counts = data.counts || {}
  const active = data.releases?.active || []
  const recent = data.releases?.recent || []
  const anom = data.anomalies?.counts || {}

  return (
    <div data-testid="summary" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <Space wrap>
        <Button onClick={() => setTick((t) => t + 1)} loading={loading}>
          刷新
        </Button>
        <Text type="secondary" style={{ fontSize: 12 }}>
          generated_at：{fmt(data.generated_at)}（每次请求实算，不写库）
        </Text>
      </Space>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(260px, 1fr))', gap: 10 }}>
        <Card size="small" title="健康 health" data-testid="summary-health">
          <div style={{ fontSize: 22, fontWeight: 600 }}>{h.ok ? '正常' : '异常'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12, marginTop: 4 }}>
            schema={h.schema || '—'} · tables={h.tables ?? '—'}/{h.expected ?? '—'} · function_grants={h.function_grants ?? '—'}
          </div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            missing={Array.isArray(h.missing) && h.missing.length ? h.missing.join(', ') : '无'}
          </div>
        </Card>
        <Card size="small" title="运行 runs" data-testid="summary-runs">
          <div style={{ fontSize: 22, fontWeight: 600 }}>total {data.runs?.total ?? '—'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            last_24h={data.runs?.last_24h ?? '—'} · failed_last_24h={data.runs?.failed_last_24h ?? '—'}
          </div>
        </Card>
        <Card size="small" title="未对账 / 告警" data-testid="summary-alerts">
          <div style={{ fontSize: 22, fontWeight: 600 }}>未对账 {data.unreconciled?.count ?? '—'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            action_alert total={data.alerts?.total ?? '—'} · unread={data.alerts?.unread ?? '—'}
          </div>
        </Card>
        <Card size="small" title="配置缺口" data-testid="summary-gaps">
          <div style={{ fontSize: 22, fontWeight: 600 }}>open {data.gaps?.open ?? '—'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            by_kind：{countLine(data.gaps?.by_kind || {})}
          </div>
        </Card>
        <Card size="small" title={`异常（${data.anomalies?.window_hours ?? 24}h，阈值 ${data.anomalies?.fail_threshold ?? 3}）`} data-testid="summary-anomalies">
          <div style={{ color: '#8c8c8c', fontSize: 12, lineHeight: 1.8 }}>{countLine(anom)}</div>
        </Card>
      </div>

      <Card size="small" title="配置计数 counts（实算）" data-testid="summary-counts">
        <Descriptions
          size="small"
          column={2}
          bordered
          items={COUNT_LABELS.map(([key, label]) => ({
            key,
            label,
            children: <span style={{ wordBreak: 'break-all' }}>{countLine(counts[key])}</span>,
          }))}
        />
      </Card>

      <Card size="small" title={`当前生效快照 active（${active.length}）`} data-testid="summary-active">
        {active.length === 0 ? (
          <Text type="secondary">没有生效快照</Text>
        ) : (
          <Table
            size="small"
            rowKey={(r: any) => `${r.domain}-${r.release_id}`}
            pagination={false}
            dataSource={active}
            scroll={{ x: 900 }}
            columns={[
              { title: 'domain', dataIndex: 'domain', width: 120 },
              { title: 'release_id', dataIndex: 'release_id', width: 90 },
              { title: 'version_no', dataIndex: 'version_no', width: 90 },
              { title: 'batch_id', dataIndex: 'batch_id', width: 220, ellipsis: true, render: (v: string) => v || '—' },
              { title: 'note', dataIndex: 'note', ellipsis: true, render: (v: string) => v || '—' },
              { title: 'published_at', dataIndex: 'published_at', width: 150, render: (v: string) => fmt(v) },
            ]}
          />
        )}
      </Card>

      <Card size="small" title={`最近发布 recent（${recent.length}）`} data-testid="summary-recent">
        {recent.length === 0 ? (
          <Text type="secondary">没有最近发布</Text>
        ) : (
          <Table
            size="small"
            rowKey={(r: any) => `${r.id ?? r.release_id ?? r.batch_id}-${r.domain}`}
            pagination={false}
            dataSource={recent}
            scroll={{ x: 900 }}
            columns={[
              { title: 'domain', dataIndex: 'domain', width: 120 },
              { title: 'version_no', dataIndex: 'version_no', width: 90 },
              { title: 'batch_id', dataIndex: 'batch_id', width: 220, ellipsis: true, render: (v: string) => v || '—' },
              { title: 'note', dataIndex: 'note', ellipsis: true, render: (v: string) => v || '—' },
              { title: 'published_by', dataIndex: 'published_by', width: 100, render: (v: string) => v || '—' },
              { title: 'published_at', dataIndex: 'published_at', width: 150, render: (v: string) => fmt(v) },
            ]}
          />
        )}
      </Card>
    </div>
  )
}

// ───────────────────────────── 审计 ─────────────────────────────

interface AuditFilters {
  login: string
  action: string
  object: string
  status?: string
  source: string
  from: string
  to: string
}
const EMPTY_AUDIT: AuditFilters = { login: '', action: '', object: '', source: 'all', from: '', to: '' }

function AuditTab() {
  const [draft, setDraft] = useState<AuditFilters>({ ...EMPTY_AUDIT })
  const [applied, setApplied] = useState<AuditFilters>({ ...EMPTY_AUDIT })
  const [page, setPage] = useState(1)
  const [rows, setRows] = useState<AuditItem[]>([])
  const [total, setTotal] = useState(0)
  const [counts, setCounts] = useState<{ action_run: number; audit_log: number }>({ action_run: 0, audit_log: 0 })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tick, setTick] = useState(0)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const params: AuditQuery = { limit: PAGE_SIZE, offset: (page - 1) * PAGE_SIZE, source: applied.source }
      if (applied.login.trim()) params.login = applied.login.trim()
      if (applied.action.trim()) params.action = applied.action.trim()
      if (applied.object.trim()) params.object = applied.object.trim()
      if (applied.status) params.status = applied.status
      if (applied.from) params.from = applied.from
      if (applied.to) params.to = applied.to
      const r = await auditAdminApi.audit(params)
      setRows(r.items || [])
      setTotal(r.total || 0)
      setCounts(r.counts || { action_run: 0, audit_log: 0 })
    } catch (e: any) {
      setRows([])
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [applied, page])
  useEffect(() => {
    void load()
  }, [load, tick])

  const query = () => {
    setApplied({ ...draft })
    setPage(1)
  }
  const reset = () => {
    setDraft({ ...EMPTY_AUDIT })
    setApplied({ ...EMPTY_AUDIT })
    setPage(1)
  }

  const cols: ColumnsType<AuditItem> = [
    { title: '时间', dataIndex: 'at', width: 150, render: (v: string) => fmt(v) },
    {
      title: '来源',
      dataIndex: 'source',
      width: 90,
      render: (v: string) => (
        <Tag color={v === 'action_run' ? 'blue' : 'default'}>{v === 'action_run' ? '动作' : '审计'}</Tag>
      ),
    },
    { title: 'actor', dataIndex: 'actor', width: 120, render: (v: string) => v || '—' },
    { title: 'action', dataIndex: 'action', width: 200, render: (v: string) => <code>{v || '—'}</code> },
    {
      title: '对象',
      width: 200,
      render: (_: unknown, r) => (
        <span>
          {r.object_type || '—'}
          {r.object_id !== undefined && r.object_id !== null && r.object_id !== '' ? ` #${r.object_id}` : ''}
          {r.object_name ? ` · ${r.object_name}` : ''}
        </span>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 100,
      render: (v: string) => <Tag color={STATUS_COLOR[v] || 'default'}>{v || '—'}</Tag>,
    },
    {
      title: 'run_id',
      dataIndex: 'run_id',
      width: 120,
      render: (v: string | null) => (v ? <span title={v}>{shortId(v)}</span> : '—'),
    },
    {
      title: 'gates',
      width: 80,
      render: (_: unknown, r) => (r.source === 'action_run' ? `${(r.gates || []).length} 关` : '—'),
    },
  ]

  const expanded = (r: AuditItem) => {
    if (r.source === 'action_run') {
      const gates = r.gates || []
      return (
        <div data-testid="audit-expand">
          <Text strong>action_gate 七关（{gates.length}）</Text>
          {gates.length === 0 ? (
            <div style={{ margin: '6px 0' }}>
              <Text type="secondary">没有 gate 记录</Text>
            </div>
          ) : (
            <Table
              style={{ margin: '6px 0' }}
              size="small"
              rowKey={(g: any) => g.gate_no}
              pagination={false}
              dataSource={gates}
              columns={[
                { title: 'gate_no', dataIndex: 'gate_no', width: 80 },
                { title: 'gate_code', dataIndex: 'gate_code', width: 180 },
                {
                  title: 'status',
                  dataIndex: 'status',
                  width: 100,
                  render: (v: string) => <Tag color={STATUS_COLOR[v] || 'default'}>{v || '—'}</Tag>,
                },
                { title: 'detail', dataIndex: 'detail', render: (v: any) => <pre style={preStyle}>{jsonText(v)}</pre> },
                { title: 'created_at', dataIndex: 'created_at', width: 140, render: (v: string) => fmt(v) },
              ]}
            />
          )}
          <Descriptions
            size="small"
            column={3}
            bordered
            items={[
              { key: 'draft_id', label: 'draft_id', children: r.draft_id ?? '—' },
              { key: 'token_id', label: 'token_id', children: r.token_id ?? '—' },
              { key: 'batch_id', label: 'batch_id', children: r.batch_id || '—' },
              { key: 'http_status', label: 'http_status', children: r.http_status ?? '—' },
              { key: 'elapsed_ms', label: 'elapsed_ms', children: r.elapsed_ms ?? '—' },
              { key: 'idem', label: 'idempotency_key', children: r.idempotency_key || '—' },
              { key: 'reconciled_at', label: 'reconciled_at', children: fmt(r.reconciled_at) },
              { key: 'run_id', label: 'run_id', children: r.run_id || '—' },
            ]}
          />
          <div style={{ marginTop: 8 }}>
            <Text strong>params_summary</Text>
            <pre style={preStyle}>{jsonText(r.params_summary)}</pre>
          </div>
          <div style={{ marginTop: 8 }}>
            <Text strong>result_summary</Text>
            <pre style={preStyle}>{jsonText(r.result_summary)}</pre>
          </div>
          {r.error ? (
            <div style={{ marginTop: 8 }}>
              <Text strong>error</Text>
              <pre style={preStyle}>{r.error}</pre>
            </div>
          ) : null}
          <div style={{ marginTop: 8 }}>
            <Text strong>before_snapshot / after_snapshot</Text>
            <pre style={preStyle}>
              {jsonText({ before: r.before_snapshot ?? null, after: r.after_snapshot ?? null, reconcile: r.reconcile ?? null })}
            </pre>
          </div>
        </div>
      )
    }
    return (
      <div data-testid="audit-expand">
        <Text strong>detail（脱敏/截断）</Text>
        <pre style={preStyle}>{jsonText(r.detail)}</pre>
      </div>
    )
  }

  let body: React.ReactNode
  if (error?.status === 403) {
    body = (
      <div data-testid="audit-forbidden">
        <PageState
          kind="forbidden"
          text="没有权限查看管理审计"
          hint="需要功能码 office.admin.audit；请联系管理员。"
        />
      </div>
    )
  } else if (error) {
    body = (
      <div data-testid="audit-error">
        <PageState kind="error" text="审计没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="audit-empty">
        <PageState kind="empty" text="没有符合条件的审计记录" />
      </div>
    )
  } else {
    body = (
      <Table<AuditItem>
        data-testid="audit-table"
        size="small"
        rowKey={(r) => `${r.source}-${r.id}-${r.at || ''}`}
        loading={loading}
        columns={cols}
        dataSource={rows}
        scroll={{ x: 1200 }}
        expandable={{ expandedRowRender: expanded }}
        pagination={{
          current: page,
          pageSize: PAGE_SIZE,
          total,
          showSizeChanger: false,
          showTotal: (t) => `共 ${t} 条`,
          onChange: (p) => setPage(p),
        }}
      />
    )
  }

  return (
    <div data-testid="audit-tab">
      <Card size="small" style={{ marginBottom: 12 }} data-testid="audit-filters">
        <Space wrap size={[10, 10]}>
          <Input
            allowClear
            placeholder="操作人 login"
            style={{ width: 150 }}
            aria-label="审计按操作人筛选"
            value={draft.login}
            onChange={(e) => setDraft({ ...draft, login: e.target.value })}
            onPressEnter={query}
          />
          <Input
            allowClear
            placeholder="action（包含匹配）"
            style={{ width: 190 }}
            aria-label="审计按 action 筛选"
            value={draft.action}
            onChange={(e) => setDraft({ ...draft, action: e.target.value })}
            onPressEnter={query}
          />
          <Input
            allowClear
            placeholder="object（类型/id/名称）"
            style={{ width: 190 }}
            aria-label="审计按 object 筛选"
            value={draft.object}
            onChange={(e) => setDraft({ ...draft, object: e.target.value })}
            onPressEnter={query}
          />
          <span data-testid="audit-filter-status">
            <Select
              allowClear
              placeholder="状态"
              style={{ width: 120 }}
              aria-label="审计按状态筛选"
              value={draft.status}
              onChange={(v) => setDraft({ ...draft, status: v })}
              options={AUDIT_STATUSES.map((s) => ({ value: s, label: s }))}
            />
          </span>
          <span data-testid="audit-filter-source">
            <Select
              style={{ width: 200 }}
              aria-label="审计来源"
              value={draft.source}
              onChange={(v) => setDraft({ ...draft, source: v })}
              options={AUDIT_SOURCES.map((s) => ({
                value: s,
                label: AUDIT_SOURCE_LABEL[s] || s,
              }))}
            />
          </span>
          <Input
            type="date"
            style={{ width: 160 }}
            aria-label="审计开始日期 from"
            value={draft.from}
            onChange={(e) => setDraft({ ...draft, from: e.target.value })}
          />
          <Input
            type="date"
            style={{ width: 160 }}
            aria-label="审计结束日期 to"
            value={draft.to}
            onChange={(e) => setDraft({ ...draft, to: e.target.value })}
          />
          <Button type="primary" data-testid="audit-query" onClick={query} loading={loading}>
            查询
          </Button>
          <Button data-testid="audit-reset" onClick={reset}>
            重置
          </Button>
          <Button data-testid="audit-refresh" onClick={() => setTick((t) => t + 1)} loading={loading}>
            刷新
          </Button>
          <Text type="secondary" style={{ fontSize: 12 }}>
            共 {total} 条 · 动作 {counts.action_run} · 审计 {counts.audit_log}；展开行看 gates / 快照 / detail
          </Text>
        </Space>
      </Card>
      <Card size="small" title="审计（action_run + audit_log 联合，按时间倒序）">
        {body}
      </Card>
    </div>
  )
}

// ───────────────────────────── 运行 + 回放 ─────────────────────────────

interface RunFilters {
  login: string
  intent_code?: string
  module?: string
  status?: string
  q: string
  from: string
  to: string
}
const EMPTY_RUN: RunFilters = { login: '', q: '', from: '', to: '' }

function RunsTab() {
  const [draft, setDraft] = useState<RunFilters>({ ...EMPTY_RUN })
  const [applied, setApplied] = useState<RunFilters>({ ...EMPTY_RUN })
  const [page, setPage] = useState(1)
  const [rows, setRows] = useState<AdminRunItem[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tick, setTick] = useState(0)
  const [replayRun, setReplayRun] = useState<AdminRunItem | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const params: Record<string, any> = { limit: PAGE_SIZE, offset: (page - 1) * PAGE_SIZE }
      if (applied.login.trim()) params.login = applied.login.trim()
      if (applied.intent_code) params.intent_code = applied.intent_code
      if (applied.module) params.module = applied.module
      if (applied.status) params.status = applied.status
      if (applied.q.trim()) params.q = applied.q.trim()
      if (applied.from) params.from = applied.from
      if (applied.to) params.to = applied.to
      const r = await auditAdminApi.runs(params)
      setRows(r.items || [])
      setTotal(r.total || 0)
    } catch (e: any) {
      setRows([])
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [applied, page])
  useEffect(() => {
    void load()
  }, [load, tick])

  const query = () => {
    setApplied({ ...draft })
    setPage(1)
  }
  const reset = () => {
    setDraft({ ...EMPTY_RUN })
    setApplied({ ...EMPTY_RUN })
    setPage(1)
  }

  const cols: ColumnsType<AdminRunItem> = [
    { title: '时间', dataIndex: 'created_at', width: 150, render: (v: string) => fmt(v) },
    {
      title: 'run_id',
      dataIndex: 'id',
      width: 120,
      render: (v: string) => (
        <span title={v}>
          <code>{shortId(v)}</code>
        </span>
      ),
    },
    { title: '用户', dataIndex: 'user_login', width: 120, render: (v: string) => v || '—' },
    { title: 'intent_code', dataIndex: 'intent_code', width: 130, render: (v: string) => v || '—' },
    { title: 'module', dataIndex: 'module', width: 90, render: (_: unknown, r) => r.route?.module || '—' },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (v: string) => <Tag color={STATUS_COLOR[v] || 'default'}>{v || '—'}</Tag>,
    },
    { title: 'ms', dataIndex: 'ms', width: 70, render: (v: number) => v ?? '—' },
    { title: 'citations', dataIndex: 'citations_count', width: 80, render: (v: number) => v ?? 0 },
    {
      title: 'guard / unsure',
      width: 110,
      render: (_: unknown, r) => `${r.guard || '—'} / ${r.unsure ? '是' : '否'}`,
    },
    {
      title: 'route',
      width: 190,
      render: (_: unknown, r) => (
        <span>
          {r.route?.intent_rule_code || '—'} · {r.route?.status || '—'} · {r.route?.confidence ?? '—'}
        </span>
      ),
    },
    {
      title: '回答摘要',
      dataIndex: 'answer_text',
      ellipsis: true,
      render: (v: string) => v || '—',
    },
    {
      title: '操作',
      width: 80,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Button
          size="small"
          data-testid="run-replay-btn"
          onClick={(e) => {
            e.stopPropagation()
            setReplayRun(r)
          }}
        >
          回放
        </Button>
      ),
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = (
      <div data-testid="runs-forbidden">
        <PageState
          kind="forbidden"
          text="没有权限查看管理运行"
          hint="需要功能码 office.admin.audit；请联系管理员。"
        />
      </div>
    )
  } else if (error) {
    body = (
      <div data-testid="runs-error">
        <PageState kind="error" text="运行列表没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="runs-empty">
        <PageState kind="empty" text="没有符合条件的运行记录" />
      </div>
    )
  } else {
    body = (
      <Table<AdminRunItem>
        data-testid="runs-table"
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
          showTotal: (t) => `共 ${t} 条`,
          onChange: (p) => setPage(p),
        }}
        onRow={(r) => ({
          onClick: () => setReplayRun(r),
          style: { cursor: 'pointer' },
        })}
      />
    )
  }

  return (
    <div data-testid="runs-tab">
      <Card size="small" style={{ marginBottom: 12 }} data-testid="runs-filters">
        <Space wrap size={[10, 10]}>
          <Input
            allowClear
            placeholder="用户 login"
            style={{ width: 140 }}
            aria-label="运行按用户筛选"
            value={draft.login}
            onChange={(e) => setDraft({ ...draft, login: e.target.value })}
            onPressEnter={query}
          />
          <span data-testid="runs-filter-intent">
            <Select
              allowClear
              showSearch
              placeholder="intent_code"
              style={{ width: 170 }}
              aria-label="运行按 intent_code 筛选"
              value={draft.intent_code}
              onChange={(v) => setDraft({ ...draft, intent_code: v })}
              options={INTENT_CODES.map((c) => ({ value: c, label: INTENT_CODE_LABEL[c] || c }))}
            />
          </span>
          <span data-testid="runs-filter-module">
            <Select
              allowClear
              placeholder="module"
              style={{ width: 130 }}
              aria-label="运行按 module 筛选"
              value={draft.module}
              onChange={(v) => setDraft({ ...draft, module: v })}
              options={INTENT_MODULES.map((m) => ({ value: m, label: m }))}
            />
          </span>
          <span data-testid="runs-filter-status">
            <Select
              allowClear
              placeholder="状态"
              style={{ width: 110 }}
              aria-label="运行按状态筛选"
              value={draft.status}
              onChange={(v) => setDraft({ ...draft, status: v })}
              options={RUN_STATUSES.map((s) => ({ value: s, label: s }))}
            />
          </span>
          <Input
            allowClear
            placeholder="q（问题/回答包含）"
            style={{ width: 200 }}
            aria-label="运行按 q 搜索"
            value={draft.q}
            onChange={(e) => setDraft({ ...draft, q: e.target.value })}
            onPressEnter={query}
          />
          <Input
            type="date"
            style={{ width: 160 }}
            aria-label="运行开始日期 from"
            value={draft.from}
            onChange={(e) => setDraft({ ...draft, from: e.target.value })}
          />
          <Input
            type="date"
            style={{ width: 160 }}
            aria-label="运行结束日期 to"
            value={draft.to}
            onChange={(e) => setDraft({ ...draft, to: e.target.value })}
          />
          <Button type="primary" data-testid="runs-query" onClick={query} loading={loading}>
            查询
          </Button>
          <Button data-testid="runs-reset" onClick={reset}>
            重置
          </Button>
          <Button data-testid="runs-refresh" onClick={() => setTick((t) => t + 1)} loading={loading}>
            刷新
          </Button>
          <Text type="secondary" style={{ fontSize: 12 }}>
            共 {total} 条；点行或「回放」看谁问/谁确认/改前改后/版本/引用/结果
          </Text>
        </Space>
      </Card>
      <Card size="small" title="运行列表（管理员）">
        {body}
      </Card>
      <ReplayDrawer run={replayRun} onClose={() => setReplayRun(null)} />
    </div>
  )
}

function ReplayDrawer({
  run,
  onClose,
}: {
  run: AdminRunItem | null
  onClose: () => void
}) {
  const [detail, setDetail] = useState<ReplayResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)

  useEffect(() => {
    if (!run) {
      setDetail(null)
      setError(null)
      return
    }
    let alive = true
    setLoading(true)
    setError(null)
    setDetail(null)
    auditAdminApi
      .replay(run.id)
      .then((r) => {
        if (alive) setDetail(r)
      })
      .catch((e: any) => {
        if (alive) {
          setError({ msg: errText(e), status: e?.status })
        }
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [run])

  const runRow = detail?.run || {}
  const route = detail?.route_trace || detail?.route || {}
  const snap = detail?.answer_snapshot || runRow.answer_snapshot || {}
  const actions = detail?.actions || []
  const citations = detail?.citations || []
  const modules = detail?.module_runs || []
  const spans = detail?.spans || []
  const release = detail?.release || {}
  const ctxVersion = release.context_version || runRow.context_version || run?.context_version || {}
  const question = route.text || snap.query_text || '—'
  const answer = snap.answer_text || runRow.answer_snapshot?.answer_text || run?.answer_text || '—'
  const domains = release.domains || []

  const actionCards = actions.map((a: any, idx: number) => {
    const isDraft = a.kind === 'action_draft'
    const nested = isDraft && Array.isArray(a.action_runs) ? a.action_runs : []
    return (
      <Card
        key={`${a.kind}-${a.id}-${idx}`}
        size="small"
        style={{ marginBottom: 8 }}
        data-testid="replay-action"
        title={
          <Space size={6}>
            <Text strong>{isDraft ? `动作草稿 #${a.id}` : `动作执行 #${a.id}`}</Text>
            <Tag>{a.action_id || '—'}</Tag>
            <Tag color={STATUS_COLOR[a.status] || 'default'}>{a.status || '—'}</Tag>
          </Space>
        }
      >
        <Descriptions
          size="small"
          column={3}
          bordered
          items={[
            { key: 'actor', label: '谁确认/执行 actor_login', children: a.actor_login || '—' },
            { key: 'confirmed_at', label: 'confirmed_at', children: fmt(a.confirmed_at) },
            { key: 'submitted_at', label: 'submitted_at', children: fmt(a.submitted_at) },
            { key: 'object_type', label: 'object_type', children: a.object_type || '—' },
            { key: 'object_id', label: 'object_id', children: a.object_id ?? '—' },
            { key: 'http', label: 'http_status / elapsed_ms', children: `${a.http_status ?? '—'} / ${a.elapsed_ms ?? '—'}` },
            ...(isDraft
              ? [
                  { key: 'risk', label: 'risk_level', children: a.risk_level || '—' },
                  {
                    key: 'second',
                    label: 'need_second_confirm',
                    children: `${a.need_second_confirm ? '是' : '否'} / ${fmt(a.second_confirmed_at)}`,
                  },
                ]
              : []),
            { key: 'error', label: 'error', children: a.error || '—' },
          ]}
        />
        {isDraft ? (
          <>
            <div style={{ marginTop: 8 }}>
              <Text strong>payload（要改什么）</Text>
              <pre style={preStyle} data-testid="replay-action-payload">
                {jsonText(a.payload)}
              </pre>
            </div>
            <div style={{ marginTop: 8 }}>
              <Text strong>preview / result</Text>
              <pre style={preStyle}>
                {jsonText({ preview: a.preview, result: a.result, receipt_id: a.receipt_id ?? null })}
              </pre>
            </div>
            {nested.length ? (
              <div style={{ marginTop: 8 }}>
                <Text strong>草稿下的执行记录（{nested.length}）</Text>
                {nested.map((r: any) => (
                  <div key={r.id} style={{ marginTop: 6 }}>
                    <Text strong>执行 #{r.id}</Text> <Tag>{r.status || '—'}</Tag> actor={r.actor_login || '—'} · http={r.http_status ?? '—'} · {r.elapsed_ms ?? '—'}ms
                    {r.error ? <div style={{ color: '#cf1322' }}>{r.error}</div> : null}
                    <div style={{ marginTop: 4 }}>
                      <Text type="secondary">改前 before_snapshot</Text>
                      <pre style={preStyle} data-testid="replay-action-before">
                        {jsonText(r.before_snapshot)}
                      </pre>
                    </div>
                    <div style={{ marginTop: 4 }}>
                      <Text type="secondary">改后 after_snapshot</Text>
                      <pre style={preStyle} data-testid="replay-action-after">
                        {jsonText(r.after_snapshot)}
                      </pre>
                    </div>
                  </div>
                ))}
              </div>
            ) : null}
          </>
        ) : (
          <>
            <div style={{ marginTop: 8 }}>
              <Text strong>params</Text>
              <pre style={preStyle}>{jsonText(a.params)}</pre>
            </div>
            <div style={{ marginTop: 8 }}>
              <Text strong>改前 before_snapshot / 改后 after_snapshot</Text>
              <pre style={preStyle} data-testid="replay-action-before">
                {jsonText(a.before_snapshot)}
              </pre>
              <pre style={preStyle} data-testid="replay-action-after">
                {jsonText(a.after_snapshot)}
              </pre>
            </div>
            <div style={{ marginTop: 8 }}>
              <Text strong>result / reconcile</Text>
              <pre style={preStyle}>{jsonText({ result: a.result, reconcile: a.reconcile ?? null })}</pre>
            </div>
          </>
        )}
      </Card>
    )
  })

  return (
    <Drawer
      open={!!run}
      width={1080}
      title={
        <Space size={8}>
          <span data-testid="replay-title">运行回放 {run ? shortId(run.id) : ''}</span>
          {run?.status && <Tag color={STATUS_COLOR[run.status] || 'default'}>{run.status}</Tag>}
        </Space>
      }
      onClose={onClose}
      destroyOnClose
    >
      {loading ? (
        <PageState kind="loading" text="加载回放…" />
      ) : error ? (
        <div data-testid="replay-error">
          {error.status === 404 ? (
            <PageState kind="notfound" text="没有这条运行" hint={error.msg} />
          ) : error.status === 403 ? (
            <PageState kind="forbidden" text="没有权限查看回放" hint={error.msg} />
          ) : (
            <PageState kind="error" text="回放没加载出来" hint={error.msg} onRetry={() => run && void auditAdminApi.replay(run.id).then(setDetail).catch(() => {})} />
          )}
        </div>
      ) : detail && run ? (
        <div data-testid="replay-drawer">
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 10 }}
            message="只读回放快照：谁问 / 谁确认 / 改了哪条 / 改前改后 / 规则口径版本 / 引用 / 结果"
          />
          <Descriptions
            size="small"
            column={2}
            bordered
            items={[
              { key: 'run_id', label: 'run_id', span: 2, children: run.id },
              { key: 'user', label: '谁问（user_login）', children: run.user_login || runRow.user_id || '—' },
              { key: 'time', label: '时间', children: fmt(run.created_at) },
              { key: 'route_code', label: 'route_code / intent_code', children: `${route.route_code || '—'} / ${route.intent_code || run.intent_code || '—'}` },
              {
                key: 'rule',
                label: '命中规则',
                children: `${route.intent_rule_code || '—'} ${route.intent_rule_name ? `· ${route.intent_rule_name}` : ''}（v${route.rule_version ?? '—'}）`,
              },
              {
                key: 'conf',
                label: 'confidence / matched_by / status',
                children: `${route.confidence ?? '—'} / ${route.matched_by || '—'} / ${route.status || '—'}`,
              },
              { key: 'missing', label: 'missing_slots', children: (route.missing_slots || []).join(', ') || '无' },
              { key: 'guard', label: 'guard / unsure', children: `${run.guard || '—'} / ${run.unsure ? '是' : '否'}` },
              { key: 'model', label: 'model', children: run.model || '—' },
              { key: 'mss', label: 'ms / tokens', children: `${run.ms ?? '—'} / ${run.tokens ?? '—'}` },
            ]}
          />

          <div style={{ marginTop: 12 }}>
            <Text strong>问题（route_trace.text）</Text>
            <pre style={preStyle} data-testid="replay-question">
              {question}
            </pre>
          </div>
          <div style={{ marginTop: 12 }}>
            <Text strong>回答（answer_snapshot.answer_text）</Text>
            <pre style={preStyle} data-testid="replay-answer">
              {answer}
            </pre>
          </div>

          <div style={{ marginTop: 16 }} data-testid="replay-actions">
            <Text strong style={{ fontSize: 15 }}>
              谁确认 / 改了哪条 / 改前改后（actions：{actions.length}）
            </Text>
            <div style={{ marginTop: 8 }}>
              {actionCards.length === 0 ? (
                <Alert
                  type="info"
                  showIcon
                  message="本次运行没有动作草稿/执行记录：没有需要确认或修改的业务对象。"
                />
              ) : (
                actionCards
              )}
            </div>
          </div>

          <div style={{ marginTop: 16 }} data-testid="replay-release">
            <Text strong style={{ fontSize: 15 }}>
              规则 / 口径版本（release）
            </Text>
            <pre style={preStyle}>
              {jsonText({
                release_batch_id: release.release_batch_id ?? run.release_batch_id ?? null,
                context_version: ctxVersion,
                route_guard: route.guard ?? null,
              })}
            </pre>
            {domains.length === 0 ? (
              <Text type="secondary">这次运行没有 release 域快照</Text>
            ) : (
              <Table
                style={{ marginTop: 6 }}
                size="small"
                rowKey={(r: any) => `${r.domain}-${r.id ?? r.version_no}`}
                pagination={false}
                dataSource={domains}
                columns={[
                  { title: 'domain', dataIndex: 'domain', width: 130 },
                  { title: 'version_no', dataIndex: 'version_no', width: 90 },
                  { title: 'checksum', dataIndex: 'checksum', width: 180, ellipsis: true, render: (v: string) => v || '—' },
                  { title: 'note', dataIndex: 'note', ellipsis: true, render: (v: string) => v || '—' },
                  { title: 'published_at', dataIndex: 'published_at', width: 150, render: (v: string) => fmt(v) },
                ]}
              />
            )}
          </div>

          <div style={{ marginTop: 16 }} data-testid="replay-citations">
            <Text strong style={{ fontSize: 15 }}>
              引用（citations：{citations.length}）
            </Text>
            {citations.length === 0 ? (
              <div style={{ marginTop: 6 }}>
                <Text type="secondary">没有引用</Text>
              </div>
            ) : (
              <Table
                style={{ marginTop: 6 }}
                size="small"
                rowKey={(r: any) => r.id ?? r.seq}
                pagination={false}
                dataSource={citations}
                scroll={{ x: 900 }}
                columns={[
                  { title: 'seq', dataIndex: 'seq', width: 50 },
                  { title: 'type', dataIndex: 'citation_type', width: 100 },
                  { title: 'title', dataIndex: 'title', ellipsis: true, render: (v: string) => v || '—' },
                  { title: 'doc_id', dataIndex: 'doc_id', width: 70, render: (v: any) => v ?? '—' },
                  { title: 'chunk_id', dataIndex: 'chunk_id', width: 80, render: (v: any) => v ?? '—' },
                  { title: 'snippet', dataIndex: 'snippet', ellipsis: true, render: (v: string) => v || '—' },
                  { title: 'locator', dataIndex: 'locator', width: 140, ellipsis: true, render: (v: any) => (v ? jsonText(v) : '—') },
                ]}
              />
            )}
          </div>

          <div style={{ marginTop: 16 }} data-testid="replay-modules">
            <Text strong style={{ fontSize: 15 }}>
              模块执行（module_runs：{modules.length}）
            </Text>
            {modules.length === 0 ? (
              <div style={{ marginTop: 6 }}>
                <Text type="secondary">没有模块执行记录</Text>
              </div>
            ) : (
              <Table
                style={{ marginTop: 6 }}
                size="small"
                rowKey="id"
                pagination={false}
                dataSource={modules}
                expandable={{
                  expandedRowRender: (r: any) => (
                    <div>
                      <Text strong>input</Text>
                      <pre style={preStyle}>{jsonText(r.input)}</pre>
                      <div style={{ marginTop: 6 }}>
                        <Text strong>output</Text>
                        <pre style={preStyle}>{jsonText(r.output)}</pre>
                      </div>
                    </div>
                  ),
                }}
                columns={[
                  { title: 'id', dataIndex: 'id', width: 60 },
                  { title: 'module', dataIndex: 'module', width: 100 },
                  { title: 'status', dataIndex: 'status', width: 90 },
                  { title: 'error', dataIndex: 'error', ellipsis: true, render: (v: string) => v || '—' },
                  { title: 'elapsed_ms', dataIndex: 'elapsed_ms', width: 90 },
                  { title: 'created_at', dataIndex: 'created_at', width: 150, render: (v: string) => fmt(v) },
                ]}
              />
            )}
          </div>

          <div style={{ marginTop: 16 }} data-testid="replay-spans">
            <Text strong style={{ fontSize: 15 }}>
              spans（{spans.length}）
            </Text>
            <pre style={preStyle}>{jsonText(spans)}</pre>
          </div>
        </div>
      ) : null}
    </Drawer>
  )
}

// ───────────────────────────── 配置缺口 ─────────────────────────────

interface GapFilters {
  status?: string
  kind?: string
  q: string
}
const EMPTY_GAP: GapFilters = { q: '' }

function GapsTab() {
  const { message } = App.useApp()
  const [draft, setDraft] = useState<GapFilters>({ ...EMPTY_GAP })
  const [applied, setApplied] = useState<GapFilters>({ ...EMPTY_GAP })
  const [page, setPage] = useState(1)
  const [rows, setRows] = useState<ConfigGapRow[]>([])
  const [total, setTotal] = useState(0)
  const [counts, setCounts] = useState<{ open: number; resolved: number; ignored: number; by_kind: Record<string, number> }>({
    open: 0,
    resolved: 0,
    ignored: 0,
    by_kind: {},
  })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tick, setTick] = useState(0)
  const [busyId, setBusyId] = useState<number | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const params: Record<string, any> = { limit: PAGE_SIZE, offset: (page - 1) * PAGE_SIZE }
      if (applied.status) params.status = applied.status
      if (applied.kind) params.kind = applied.kind
      if (applied.q.trim()) params.q = applied.q.trim()
      const r = await auditAdminApi.gaps(params)
      setRows(r.items || [])
      setTotal(r.total || 0)
      setCounts(r.counts || { open: 0, resolved: 0, ignored: 0, by_kind: {} })
    } catch (e: any) {
      setRows([])
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [applied, page])
  useEffect(() => {
    void load()
  }, [load, tick])

  const query = () => {
    setApplied({ ...draft })
    setPage(1)
  }
  const reset = () => {
    setDraft({ ...EMPTY_GAP })
    setApplied({ ...EMPTY_GAP })
    setPage(1)
  }

  const act = (r: ConfigGapRow, body: GapPatchInput, title: string, okText: string) => {
    Modal.confirm({
      title,
      content: `配置缺口 #${r.id}（${r.missing_kind || '—'} / ${r.missing_ref || '—'}）；当前状态：${GAP_STATUS_LABEL[r.status] || r.status}`,
      okText,
      cancelText: '取消',
      onOk: async () => {
        setBusyId(r.id)
        try {
          await auditAdminApi.patchGap(r.id, body)
          message.success(`${okText}成功`)
          setTick((t) => t + 1)
        } catch (e: any) {
          message.error(errText(e))
        } finally {
          setBusyId(null)
        }
      },
    })
  }

  const cols: ColumnsType<ConfigGapRow> = [
    { title: 'ID', dataIndex: 'id', width: 64, render: (v: number) => `#${v}` },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (v: string, r) => (
        <span>
          <Tag color={GAP_STATUS_COLOR[v] || 'default'}>{GAP_STATUS_LABEL[v] || v}</Tag>
          {v === 'open' && (r.claimed_by || r.resolved_by) ? <Tag color="blue">已认领</Tag> : null}
        </span>
      ),
    },
    { title: 'kind', dataIndex: 'missing_kind', width: 90, render: (v: string) => v || '—' },
    { title: 'question', dataIndex: 'question', width: 220, ellipsis: true, render: (v: string) => v || '—' },
    { title: 'missing_ref', dataIndex: 'missing_ref', width: 150, render: (v: string) => v || '—' },
    {
      title: 'detail',
      dataIndex: 'detail',
      width: 180,
      ellipsis: true,
      render: (v: any) => (v ? JSON.stringify(v) : '—'),
    },
    { title: 'user_login', dataIndex: 'user_login', width: 110, render: (v: string) => v || '—' },
    {
      title: 'run_id',
      dataIndex: 'run_id',
      width: 100,
      render: (v: string | null) => (v ? <span title={v}>{shortId(v)}</span> : '—'),
    },
    { title: '认领/处理人', width: 110, render: (_: unknown, r) => (r.status === 'open' ? r.claimed_by || r.resolved_by || '—' : r.resolved_by || '—') },
    { title: 'resolved_at', dataIndex: 'resolved_at', width: 140, render: (v: string) => fmt(v) },
    { title: '创建时间', dataIndex: 'created_at', width: 140, render: (v: string) => fmt(v) },
    {
      title: '操作',
      width: 250,
      fixed: 'right',
      render: (_: unknown, r) => {
        const claimed = r.status === 'open' && !!(r.claimed_by || r.resolved_by)
        return (
          <Space size={4} wrap>
            {r.status === 'open' && !claimed ? (
              <Button
                size="small"
                data-testid="gap-claim"
                loading={busyId === r.id}
                onClick={() => act(r, { claim: true }, `确认认领配置缺口 #${r.id}？`, '认领')}
              >
                认领
              </Button>
            ) : null}
            {r.status === 'open' && claimed ? (
              <Button
                size="small"
                data-testid="gap-unclaim"
                loading={busyId === r.id}
                onClick={() => act(r, { status: 'open' }, `取消认领配置缺口 #${r.id}？`, '取消认领')}
              >
                取消认领
              </Button>
            ) : null}
            {r.status === 'open' ? (
              <>
                <Button
                  size="small"
                  data-testid="gap-resolve"
                  loading={busyId === r.id}
                  onClick={() => act(r, { status: 'resolved' }, `确认把配置缺口 #${r.id} 标记为已解决？`, '解决')}
                >
                  解决
                </Button>
                <Button
                  size="small"
                  data-testid="gap-ignore"
                  loading={busyId === r.id}
                  onClick={() => act(r, { status: 'ignored' }, `确认忽略配置缺口 #${r.id}？`, '忽略')}
                >
                  忽略
                </Button>
              </>
            ) : (
              <Button
                size="small"
                data-testid="gap-reopen"
                loading={busyId === r.id}
                onClick={() => act(r, { status: 'open' }, `确认重开配置缺口 #${r.id}？`, '重开')}
              >
                重开
              </Button>
            )}
          </Space>
        )
      },
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = (
      <div data-testid="gaps-forbidden">
        <PageState
          kind="forbidden"
          text="没有权限查看配置缺口"
          hint="需要功能码 office.admin.config；请联系管理员。"
        />
      </div>
    )
  } else if (error) {
    body = (
      <div data-testid="gaps-error">
        <PageState kind="error" text="配置缺口没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="gaps-empty">
        <PageState kind="empty" text="没有符合条件的配置缺口" hint="未配置的指标/路由/数据集等查询会在这里留下缺口。" />
      </div>
    )
  } else {
    body = (
      <Table<ConfigGapRow>
        data-testid="gaps-table"
        size="small"
        rowKey="id"
        loading={loading}
        columns={cols}
        dataSource={rows}
        scroll={{ x: 1500 }}
        pagination={{
          current: page,
          pageSize: PAGE_SIZE,
          total,
          showSizeChanger: false,
          showTotal: (t) => `共 ${t} 条`,
          onChange: (p) => setPage(p),
        }}
      />
    )
  }

  return (
    <div data-testid="gaps-tab">
      <Card size="small" style={{ marginBottom: 12 }} data-testid="gaps-filters">
        <Space wrap size={[10, 10]}>
          <span data-testid="gaps-filter-status">
            <Select
              allowClear
              placeholder="状态"
              style={{ width: 120 }}
              aria-label="配置缺口按状态筛选"
              value={draft.status}
              onChange={(v) => setDraft({ ...draft, status: v })}
              options={GAP_STATUSES.map((s) => ({ value: s, label: GAP_STATUS_LABEL[s] || s }))}
            />
          </span>
          <span data-testid="gaps-filter-kind">
            <Select
              allowClear
              placeholder="kind"
              style={{ width: 130 }}
              aria-label="配置缺口按 kind 筛选"
              value={draft.kind}
              onChange={(v) => setDraft({ ...draft, kind: v })}
              options={GAP_KINDS.map((k) => ({ value: k, label: k }))}
            />
          </span>
          <Input
            allowClear
            placeholder="q（问题 / missing_ref）"
            style={{ width: 220 }}
            aria-label="配置缺口按 q 搜索"
            value={draft.q}
            onChange={(e) => setDraft({ ...draft, q: e.target.value })}
            onPressEnter={query}
          />
          <Button type="primary" data-testid="gaps-query" onClick={query} loading={loading}>
            查询
          </Button>
          <Button data-testid="gaps-reset" onClick={reset}>
            重置
          </Button>
          <Button data-testid="gaps-refresh" onClick={() => setTick((t) => t + 1)} loading={loading}>
            刷新
          </Button>
          <span data-testid="gaps-counts">
            <Text type="secondary" style={{ fontSize: 12 }}>
              共 {total} 条 · open={counts.open} · resolved={counts.resolved} · ignored={counts.ignored} · by_kind=
              {JSON.stringify(counts.by_kind || {})}
            </Text>
          </span>
        </Space>
      </Card>
      <Card size="small" title="配置缺口（office.config_gap）">
        {body}
      </Card>
    </div>
  )
}

// ───────────────────────────── 异常 ─────────────────────────────

function AnomaliesTab() {
  const [hours, setHours] = useState<number | null>(24)
  const [threshold, setThreshold] = useState<number | null>(3)
  const [category, setCategory] = useState<string | undefined>()
  const [applied, setApplied] = useState<{ hours: number; fail_threshold: number; category?: string }>({
    hours: 24,
    fail_threshold: 3,
  })
  const [data, setData] = useState<AnomaliesResult | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tick, setTick] = useState(0)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const r = await auditAdminApi.anomalies({ ...applied, limit: 50 })
      setData(r)
    } catch (e: any) {
      setData(null)
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [applied])
  useEffect(() => {
    void load()
  }, [load, tick])

  const query = () => {
    setApplied({
      hours: hours ?? 24,
      fail_threshold: threshold ?? 3,
      ...(category ? { category } : {}),
    })
  }
  const reset = () => {
    setHours(24)
    setThreshold(3)
    setCategory(undefined)
    setApplied({ hours: 24, fail_threshold: 3 })
  }

  if (error?.status === 403) {
    return (
      <div data-testid="anomalies-forbidden">
        <PageState
          kind="forbidden"
          text="没有权限查看异常"
          hint="需要功能码 office.admin.audit；请联系管理员。"
        />
      </div>
    )
  }
  if (error) {
    return (
      <div data-testid="anomalies-error">
        <PageState kind="error" text="异常没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  }
  if (loading && !data) {
    return (
      <div data-testid="anomalies-loading">
        <PageState kind="loading" text="加载异常…" />
      </div>
    )
  }
  if (!data) return null

  const counts = data.counts || {}
  const COUNT_KEYS: [string, string][] = [
    ['token_replay', '令牌重放 token_replay'],
    ['token_invalid', '令牌无效 token_invalid'],
    ['batch', '批量调用 batch'],
    ['forbidden', '越权拒绝 forbidden'],
    ['action_failed', '动作失败 action_failed'],
    ['frequent_failed_groups', '频繁失败分组'],
    ['unreconciled', '未对账'],
    ['action_alerts', '异常告警 action_alerts'],
    ['action_alerts_unread', '告警未读'],
  ]

  return (
    <div data-testid="anomalies-tab">
      <Card size="small" style={{ marginBottom: 12 }} data-testid="anomalies-filters">
        <Space wrap size={[10, 10]}>
          <span>
            窗口小时{' '}
            <InputNumber
              style={{ width: 90 }}
              min={1}
              max={720}
              aria-label="异常窗口小时 hours"
              value={hours}
              onChange={(v) => setHours(v == null ? null : Number(v))}
            />
          </span>
          <span>
            失败阈值{' '}
            <InputNumber
              style={{ width: 90 }}
              min={1}
              max={100}
              aria-label="频繁失败阈值 fail_threshold"
              value={threshold}
              onChange={(v) => setThreshold(v == null ? null : Number(v))}
            />
          </span>
          <span data-testid="anomalies-filter-category">
            <Select
              allowClear
              placeholder="category"
              style={{ width: 160 }}
              aria-label="异常按 category 筛选"
              value={category}
              onChange={(v) => setCategory(v)}
              options={ANOMALY_CATEGORIES.map((c) => ({ value: c, label: ANOMALY_CATEGORY_LABEL[c] || c }))}
            />
          </span>
          <Button type="primary" data-testid="anomalies-query" onClick={query} loading={loading}>
            查询
          </Button>
          <Button data-testid="anomalies-reset" onClick={reset}>
            重置
          </Button>
          <Button data-testid="anomalies-refresh" onClick={() => setTick((t) => t + 1)} loading={loading}>
            刷新
          </Button>
          <Text type="secondary" style={{ fontSize: 12 }}>
            since={fmt(data.since)} · window={data.window_hours}h · fail_threshold={data.fail_threshold}
          </Text>
        </Space>
      </Card>

      <div
        data-testid="anomalies-counts"
        style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(200px, 1fr))', gap: 10, marginBottom: 12 }}
      >
        {COUNT_KEYS.map(([key, label]) => (
          <Card size="small" key={key} data-testid={`anomaly-count-${key}`}>
            <div style={{ color: '#8c8c8c', fontSize: 12 }}>{label}</div>
            <div style={{ fontSize: 22, fontWeight: 600 }}>{counts[key] === null || counts[key] === undefined ? '—' : String(counts[key])}</div>
          </Card>
        ))}
      </div>

      <Card
        size="small"
        title={`频繁失败分组（action_run failed ≥ 阈值；${data.frequent_failed?.length ?? 0} 组）`}
        style={{ marginBottom: 12 }}
        data-testid="anomalies-groups"
      >
        {!data.frequent_failed || data.frequent_failed.length === 0 ? (
          <Text type="secondary">没有达到阈值的频繁失败分组</Text>
        ) : (
          <Table
            size="small"
            rowKey={(r: any) => `${r.actor_login}-${r.action_id}`}
            pagination={false}
            dataSource={data.frequent_failed}
            columns={[
              { title: 'actor_login', dataIndex: 'actor_login', width: 160 },
              { title: 'action_id', dataIndex: 'action_id', width: 220 },
              { title: 'count', dataIndex: 'count', width: 80 },
              { title: 'last_at', dataIndex: 'last_at', render: (v: string) => fmt(v) },
            ]}
          />
        )}
      </Card>

      <Card
        size="small"
        title={`异常明细（items_total=${data.items_total}，当前显示 ${data.items?.length ?? 0}）`}
        style={{ marginBottom: 12 }}
        data-testid="anomalies-items"
      >
        {!data.items || data.items.length === 0 ? (
          <Text type="secondary">窗口内没有异常明细</Text>
        ) : (
          <Table
            size="small"
            rowKey={(r: any) => `${r.source}-${r.id}`}
            pagination={false}
            dataSource={data.items}
            scroll={{ x: 1100 }}
            expandable={{
              expandedRowRender: (r: any) => (
                <div data-testid="anomaly-detail">
                  <Text strong>detail（脱敏/截断）</Text>
                  <pre style={preStyle}>{jsonText(r.detail)}</pre>
                </div>
              ),
            }}
            columns={[
              {
                title: 'category',
                dataIndex: 'category',
                width: 120,
                render: (v: string) => <Tag color={v === 'forbidden' || v === 'token_replay' ? 'red' : 'orange'}>{ANOMALY_CATEGORY_LABEL[v] || v}</Tag>,
              },
              { title: '时间', dataIndex: 'at', width: 150, render: (v: string) => fmt(v) },
              { title: 'actor', dataIndex: 'actor', width: 130, render: (v: string) => v || '—' },
              { title: 'action', dataIndex: 'action', width: 200, render: (v: string) => v || '—' },
              { title: '状态', dataIndex: 'status', width: 90, render: (v: string) => <Tag color={STATUS_COLOR[v] || 'default'}>{v || '—'}</Tag> },
              {
                title: 'object',
                width: 180,
                render: (_: unknown, r: any) => `${r.object_type || '—'}${r.object_id ? ` #${r.object_id}` : ''}${r.object_name ? ` · ${r.object_name}` : ''}`,
              },
            ]}
          />
        )}
      </Card>

      <Card
        size="small"
        title={`异常告警 action_alert（total=${data.alerts?.total ?? '—'}，unread=${data.alerts?.unread ?? '—'}）`}
        data-testid="anomalies-alerts"
      >
        {!data.alerts?.items || data.alerts.items.length === 0 ? (
          <Text type="secondary">没有 action_alert 告警</Text>
        ) : (
          <Table
            size="small"
            rowKey="id"
            pagination={false}
            dataSource={data.alerts.items}
            scroll={{ x: 900 }}
            columns={[
              { title: 'id', dataIndex: 'id', width: 60 },
              { title: 'run_id', dataIndex: 'run_id', width: 70 },
              { title: 'recipient_login', dataIndex: 'recipient_login', width: 130 },
              { title: 'title', dataIndex: 'title', ellipsis: true, render: (v: string) => v || '—' },
              { title: 'content', dataIndex: 'content', ellipsis: true, render: (v: string) => v || '—' },
              { title: 'read_at', dataIndex: 'read_at', width: 140, render: (v: string) => fmt(v) },
              { title: 'created_at', dataIndex: 'created_at', width: 140, render: (v: string) => fmt(v) },
            ]}
          />
        )}
      </Card>
    </div>
  )
}
