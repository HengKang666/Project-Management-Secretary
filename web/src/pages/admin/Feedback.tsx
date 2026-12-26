import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  Descriptions,
  Drawer,
  Input,
  Modal,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
  Timeline,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import Page from '../../components/ui/Page'
import PageState from '../../components/ui/PageState'
import { useAuth } from '../../store/auth'
import { feedbackAdminApi, type CaseDetailResult, type CaseListQuery } from '../../api/admin/feedback'
import {
  CaseEvalCasesPanel,
  CorrectionsPanel,
  CorrectionsTab,
} from './CorrectionsPanel'
import { FeedbackMetricsTab } from './FeedbackMetrics'
import {
  CASE_CATEGORIES,
  CASE_CATEGORY_LABEL,
  CASE_PRIORITIES,
  CASE_PRIORITY_LABEL,
  CASE_STATUSES,
  CASE_STATUS_COLOR,
  CASE_STATUS_LABEL,
  CASE_TARGETS,
  CASE_TARGET_LABEL,
  CASE_TRANSITIONS,
  FEEDBACK_TYPE_LABEL,
  FEEDBACK_TYPES,
  SIGNAL_LABEL,
  type CasePatchInput,
  type FeedbackCase,
  type FeedbackEvent,
} from '../../api/feedback'

const { Text, Paragraph } = Typography
const PAGE_SIZE = 20

const fmt = (v?: string | null) => {
  if (!v) return '—'
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return v
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

const shortHash = (v: string, n = 12) => (v ? v.slice(0, n) : '—')

const typeLabel = (v: string) => FEEDBACK_TYPE_LABEL[v] ?? v ?? '—'
const signalLabel = (v: string) => SIGNAL_LABEL[v] ?? v ?? '—'
const statusLabel = (v: string) => CASE_STATUS_LABEL[v] ?? v ?? '—'
const categoryLabel = (v: string) => CASE_CATEGORY_LABEL[v] ?? v ?? '—'
const targetLabel = (v: string) => CASE_TARGET_LABEL[v] ?? v ?? '—'
const priorityLabel = (v: string) => CASE_PRIORITY_LABEL[v] ?? v ?? '—'

const PRIORITY_COLOR: Record<string, string> = { high: 'red', mid: 'orange', normal: 'default', low: 'default' }

const FIELD_LABEL: Record<string, string> = {
  owner_login: '负责人',
  category: '分类',
  target: '去向',
  priority: '优先级',
  status: '状态',
  resolution: '处理结果',
  resolution_note: '处理说明',
  reject_reason: '驳回原因',
}

/** 页面侧对 FB-01 错误码的中文提示（值域见 FB-01 回执） */
const errorText = (e: any): string => {
  const code = e?.code as string | undefined
  if (code === 'CASE_STATE') return `状态不能这样迁移：${e?.message || ''}`
  if (code === 'CASE_OWNER_REQUIRED') return '转「已分诊」前需要填写负责人'
  if (code === 'CASE_CLASSIFY_REQUIRED') return '转「已分诊」前需要先定分类和去向'
  if (code === 'CASE_REJECT_REASON_REQUIRED') return '驳回必须填写原因'
  if (code === 'CASE_FORBIDDEN') return '没有权限处理这条反馈（只有管理员或该单负责人可以处理）'
  if (code === 'CASE_NOT_FOUND') return '没有这条处理单（可能已被删除或编号不对）'
  return e?.message || '请稍后再试'
}

export default function FeedbackAdmin() {
  const [tab, setTab] = useState('queue')
  return (
    <Page title="反馈与改进">
      <div data-testid="admin-feedback">
        <Tabs
          activeKey={tab}
          onChange={setTab}
          items={[
            { key: 'queue', label: '处理队列', children: <QueueTab /> },
            { key: 'corrections', label: '纠错审核', children: <CorrectionsTab /> },
            { key: 'metrics', label: '度量', children: <FeedbackMetricsTab /> },
          ]}
        />
      </div>
    </Page>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 处理队列
// ══════════════════════════════════════════════════════════════════════

interface Filters {
  status: string
  category: string
  target: string
  type: string
  owner: string
  q: string
  from: string
  to: string
  overdue: boolean
}

const EMPTY_FILTERS: Filters = {
  status: '',
  category: '',
  target: '',
  type: '',
  owner: '',
  q: '',
  from: '',
  to: '',
  overdue: false,
}

function QueueTab() {
  const { roles } = useAuth()
  const isAdmin = roles.includes('admin')
  const [filters, setFilters] = useState<Filters>(EMPTY_FILTERS)
  const [page, setPage] = useState(1)
  const [rows, setRows] = useState<FeedbackCase[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number; code?: string } | null>(null)
  const [detailId, setDetailId] = useState<number | null>(null)

  const buildQuery = useCallback(
    (f: Filters, p: number): CaseListQuery => {
      const q: CaseListQuery = { limit: PAGE_SIZE, offset: (p - 1) * PAGE_SIZE }
      if (f.status) q.status = f.status
      if (f.category) q.category = f.category
      if (f.target) q.target = f.target
      if (f.type) q.type = f.type
      if (f.owner.trim()) q.owner = f.owner.trim()
      if (f.q.trim()) q.q = f.q.trim()
      if (f.from) q.from = f.from
      if (f.to) q.to = f.to
      if (f.overdue) q.overdue = '1'
      return q
    },
    []
  )

  const load = useCallback(
    async (f: Filters, p: number, opts?: { silent?: boolean }) => {
      if (!opts?.silent) setLoading(true)
      try {
        const r = await feedbackAdminApi.list(buildQuery(f, p))
        setRows(r.items ?? [])
        setTotal(r.total ?? 0)
        setError(null)
      } catch (e: any) {
        setError({ msg: errorText(e), status: e?.status, code: e?.code })
      } finally {
        setLoading(false)
      }
      // eslint-disable-next-line react-hooks/exhaustive-deps
    },
    [buildQuery]
  )

  useEffect(() => {
    void load(filters, page)
  }, [filters, page, load])

  const patchFilter = (patch: Partial<Filters>) => {
    setFilters((prev) => ({ ...prev, ...patch }))
    setPage(1)
  }

  const reload = () => void load(filters, page, { silent: rows.length > 0 })

  const cols: ColumnsType<FeedbackCase> = [
    {
      title: '单号',
      dataIndex: 'id',
      width: 70,
      render: (v: number) => <Text strong>#{v}</Text>,
    },
    {
      title: '标题',
      dataIndex: 'title',
      ellipsis: true,
      render: (v: string, r) => (
        <Space size={4} direction="vertical" style={{ lineHeight: 1.4 }}>
          <Text style={{ maxWidth: 280 }} ellipsis={{ tooltip: v }}>
            {v || '—'}
          </Text>
          {r.detail && (
            <Text type="secondary" style={{ fontSize: 12, maxWidth: 280 }} ellipsis={{ tooltip: r.detail }}>
              {r.detail}
            </Text>
          )}
        </Space>
      ),
    },
    {
      title: '分类',
      dataIndex: 'category',
      width: 130,
      render: (v: string) => <Tag>{categoryLabel(v)}</Tag>,
    },
    {
      title: '去向',
      dataIndex: 'target',
      width: 90,
      render: (v: string) => targetLabel(v),
    },
    {
      title: '优先级',
      dataIndex: 'priority',
      width: 80,
      render: (v: string) => <Tag color={PRIORITY_COLOR[v] ?? 'default'}>{priorityLabel(v)}</Tag>,
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (v: string) => <Tag color={CASE_STATUS_COLOR[v] ?? 'default'}>{statusLabel(v)}</Tag>,
    },
    {
      title: '负责人',
      dataIndex: 'owner_login',
      width: 110,
      render: (v: string) => v || '—',
    },
    {
      title: '报告人',
      dataIndex: 'reporter_login',
      width: 130,
      render: (v: string) => v || '—',
    },
    {
      title: '重复',
      dataIndex: 'duplicate_count',
      width: 64,
      render: (v: number) => v ?? 0,
    },
    {
      title: '截止',
      dataIndex: 'due_at',
      width: 150,
      render: (v: string | null, r) => (
        <span>
          {fmt(v)}
          {r.overdue && (
            <Tag color="red" style={{ marginInlineStart: 4 }}>
              超时
            </Tag>
          )}
        </span>
      ),
    },
    {
      title: '创建时间',
      dataIndex: 'created_at',
      width: 140,
      render: (v: string | null) => fmt(v),
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = (
      <div data-testid="feedback-forbidden">
        <PageState
          kind="forbidden"
          text="没有权限查看反馈处理单"
          hint="只有管理员或名下有处理单的数据责任人可以查看；请联系管理员。"
        />
      </div>
    )
  } else if (error && rows.length === 0) {
    body = (
      <div data-testid="feedback-error">
        <PageState kind="error" text="反馈处理单没加载出来" hint={error.msg} onRetry={reload} />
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
              <Button size="small" onClick={reload}>
                重试
              </Button>
            }
          />
        )}
        {!loading && rows.length === 0 ? (
          <div data-testid="feedback-empty">
            <PageState kind="empty" text="没有符合条件的反馈处理单" />
          </div>
        ) : (
          <Table<FeedbackCase>
            data-testid="feedback-table"
            size="small"
            rowKey="id"
            loading={loading}
            columns={cols}
            dataSource={rows}
            scroll={{ x: 1180 }}
            pagination={{
              current: page,
              pageSize: PAGE_SIZE,
              total,
              showSizeChanger: false,
              showTotal: (n) => `共 ${n} 条`,
              onChange: (p) => setPage(p),
            }}
            onRow={(r) => ({
              onClick: () => setDetailId(r.id),
              style: { cursor: 'pointer' },
            })}
          />
        )}
      </>
    )
  }

  return (
    <div data-testid="feedback-queue">
      <Card size="small" style={{ marginBottom: 12 }}>
        <Space wrap size={[10, 10]}>
          <Select
            allowClear
            placeholder="状态"
            style={{ width: 130 }}
            value={filters.status || undefined}
            aria-label="按状态筛选"
            onChange={(v) => patchFilter({ status: v ?? '' })}
            options={CASE_STATUSES.map((s) => ({ value: s, label: statusLabel(s) }))}
          />
          <Select
            allowClear
            placeholder="分类"
            style={{ width: 160 }}
            value={filters.category || undefined}
            aria-label="按分类筛选"
            onChange={(v) => patchFilter({ category: v ?? '' })}
            options={CASE_CATEGORIES.map((s) => ({ value: s, label: categoryLabel(s) }))}
          />
          <Select
            allowClear
            placeholder="去向"
            style={{ width: 130 }}
            value={filters.target || undefined}
            aria-label="按去向筛选"
            onChange={(v) => patchFilter({ target: v ?? '' })}
            options={CASE_TARGETS.map((s) => ({ value: s, label: targetLabel(s) }))}
          />
          <Select
            allowClear
            placeholder="类型"
            style={{ width: 120 }}
            value={filters.type || undefined}
            aria-label="按反馈类型筛选"
            onChange={(v) => patchFilter({ type: v ?? '' })}
            options={FEEDBACK_TYPES.map((s) => ({ value: s, label: typeLabel(s) }))}
          />
          <Input
            placeholder="负责人登录名"
            style={{ width: 180 }}
            value={filters.owner}
            aria-label="按负责人筛选"
            onChange={(e) => patchFilter({ owner: e.target.value })}
          />
          <Input.Search
            placeholder="搜索标题 / 内容 / 负责人 / 报告人"
            style={{ width: 260 }}
            allowClear
            value={filters.q}
            aria-label="搜索反馈"
            onChange={(e) => patchFilter({ q: e.target.value })}
          />
          <Input
            type="date"
            style={{ width: 150 }}
            value={filters.from}
            aria-label="创建时间起"
            onChange={(e) => patchFilter({ from: e.target.value })}
          />
          <Text type="secondary">至</Text>
          <Input
            type="date"
            style={{ width: 150 }}
            value={filters.to}
            aria-label="创建时间止"
            onChange={(e) => patchFilter({ to: e.target.value })}
          />
          <Checkbox
            checked={filters.overdue}
            onChange={(e) => patchFilter({ overdue: e.target.checked })}
          >
            只看超时
          </Checkbox>
          <Button
            onClick={() => {
              setFilters(EMPTY_FILTERS)
              setPage(1)
            }}
          >
            清空筛选
          </Button>
          <Button onClick={reload} loading={loading}>
            刷新
          </Button>
        </Space>
      </Card>

      <Card size="small" title={`处理队列（共 ${total} 条）`}>
        {body}
      </Card>

      <CaseDrawer
        caseId={detailId}
        isAdmin={isAdmin}
        onClose={() => setDetailId(null)}
        onChanged={reload}
      />
    </div>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 详情抽屉：case / events / timeline + 处理
// ══════════════════════════════════════════════════════════════════════

function CaseDrawer({
  caseId,
  isAdmin,
  onClose,
  onChanged,
}: {
  caseId: number | null
  isAdmin: boolean
  onClose: () => void
  onChanged: () => void
}) {
  const [detail, setDetail] = useState<CaseDetailResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<{ msg: string; status?: number; code?: string } | null>(null)

  const load = useCallback(async (id: number) => {
    setLoading(true)
    try {
      const r = await feedbackAdminApi.detail(id)
      setDetail(r)
      setError(null)
    } catch (e: any) {
      setError({ msg: errorText(e), status: e?.status, code: e?.code })
      setDetail(null)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    if (caseId == null) {
      setDetail(null)
      setError(null)
      return
    }
    void load(caseId)
  }, [caseId, load])

  const reload = () => {
    if (caseId != null) void load(caseId)
  }

  const c = detail?.case

  return (
    <Drawer
      open={caseId != null}
      width={860}
      title={
        caseId == null ? '反馈详情' : (
          <Space size={8}>
            <span data-testid="case-drawer-title">处理单 #{caseId}</span>
            {c && <Tag color={CASE_STATUS_COLOR[c.status] ?? 'default'}>{statusLabel(c.status)}</Tag>}
            {c && c.overdue && <Tag color="red">超时</Tag>}
          </Space>
        )
      }
      onClose={onClose}
      destroyOnClose
    >
      {loading && !detail ? (
        <PageState kind="loading" text="加载处理单…" />
      ) : error ? (
        <div data-testid="case-detail-error">
          {error.status === 404 ? (
            <PageState kind="notfound" text="没有这条处理单" hint={error.msg} extra={<Button onClick={reload}>重试</Button>} />
          ) : error.status === 403 ? (
            <PageState kind="forbidden" text="没有权限查看这条处理单" hint={error.msg} />
          ) : (
            <PageState kind="error" text="处理单没加载出来" hint={error.msg} onRetry={reload} />
          )}
        </div>
      ) : c && detail ? (
        <div data-testid="case-detail">
          <Descriptions
            size="small"
            bordered
            column={2}
            items={[
              { key: 'title', label: '标题', span: 2, children: c.title || '—' },
              { key: 'detail', label: '反馈内容', span: 2, children: <span style={{ whiteSpace: 'pre-wrap' }}>{c.detail || '—'}</span> },
              { key: 'category', label: '分类', children: categoryLabel(c.category) },
              { key: 'target', label: '去向', children: targetLabel(c.target) },
              { key: 'priority', label: '优先级', children: priorityLabel(c.priority) },
              { key: 'status', label: '状态', children: <Tag color={CASE_STATUS_COLOR[c.status] ?? 'default'}>{statusLabel(c.status)}</Tag> },
              { key: 'owner', label: '负责人', children: c.owner_login || '—' },
              { key: 'owner_kind', label: '负责人来源', children: c.owner_kind || '—' },
              { key: 'reporter', label: '报告人', children: c.reporter_login || '—' },
              { key: 'created', label: '创建时间', children: fmt(c.created_at) },
              { key: 'due', label: '截止时间', children: fmt(c.due_at) },
              { key: 'sla', label: 'SLA', children: c.sla_hours ? `${c.sla_hours} 小时` : '—' },
              { key: 'dup', label: '重复次数 / 合并事件', children: `${c.duplicate_count} / ${c.source_event_ids.length} 条` },
              { key: 'events', label: '来源事件', children: c.source_event_ids.length ? c.source_event_ids.map((x) => `#${x}`).join('、') : '—' },
              { key: 'reopen', label: '重开次数', children: c.reopen_count },
              { key: 'repeat', label: '重复上报自', children: c.repeat_of ? `#${c.repeat_of}` : '—' },
              { key: 'resolution', label: '处理结果', span: 2, children: <ResolutionView value={c.resolution} /> },
              { key: 'resolution_note', label: '处理说明', span: 2, children: c.resolution_note || '—' },
              ...(c.reject_reason
                ? [{ key: 'reject_reason', label: '驳回原因', span: 2, children: c.reject_reason }]
                : []),
            ]}
          />

          <CaseEditor
            key={`${c.id}:${c.status}:${c.owner_login}:${c.category}:${c.target}:${c.priority}:${c.updated_at}`}
            item={c}
            isAdmin={isAdmin}
            onSaved={async () => {
              reload()
              onChanged()
            }}
          />

          <CorrectionsPanel
            caseId={c.id}
            onChanged={() => {
              reload()
              onChanged()
            }}
          />

          <CaseEvalCasesPanel caseId={c.id} />

          <h4 style={{ margin: '20px 0 8px' }}>反馈事件（{detail.events.length}）</h4>
          {detail.events.length === 0 ? (
            <Text type="secondary">没有关联事件</Text>
          ) : (
            detail.events.map((e) => <EventCard key={e.id} ev={e} />)
          )}

          <h4 style={{ margin: '20px 0 8px' }}>处理时间线（{detail.timeline.length}）</h4>
          {detail.timeline.length === 0 ? (
            <Text type="secondary">还没有处理记录</Text>
          ) : (
            <div data-testid="case-timeline">
              <Timeline
                items={detail.timeline.map((t) => ({
                  color: t.detail?.to === 'rejected' ? 'red' : t.detail?.to === 'published' ? 'green' : 'blue',
                  children: (
                    <div>
                      <div>
                        <Text strong>{fmt(t.created_at)}</Text>
                        <Text type="secondary" style={{ marginInlineStart: 8 }}>
                          {t.actor_name || t.detail?.actor || '—'}
                        </Text>
                      </div>
                      <div style={{ marginTop: 2 }}>{timelineText(t.detail)}</div>
                      {t.detail?.note && (
                        <div style={{ color: '#8c8c8c', fontSize: 12 }}>备注：{t.detail.note}</div>
                      )}
                    </div>
                  ),
                }))}
              />
            </div>
          )}
        </div>
      ) : null}
    </Drawer>
  )
}

function ResolutionView({ value }: { value: Record<string, any> }) {
  if (!value || Object.keys(value).length === 0) return <>—</>
  if (typeof value.text === 'string' && Object.keys(value).length === 1) {
    return <span style={{ whiteSpace: 'pre-wrap' }}>{value.text}</span>
  }
  return (
    <Paragraph style={{ marginBottom: 0, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
      {JSON.stringify(value, null, 2)}
    </Paragraph>
  )
}

const TIMELINE_ACTION_LABEL: Record<string, string> = {
  create: '创建处理单',
  linked: '并入已有处理单（重复上报）',
  transition: '状态迁移',
  update: '更新处理单',
}

function timelineText(detail: Record<string, any> | undefined): string {
  const d = detail ?? {}
  const action = String(d.action ?? '')
  const head = TIMELINE_ACTION_LABEL[action] ?? (action || '处理')
  if (action === 'transition') {
    return `${head}：${statusLabel(String(d.from ?? ''))} → ${statusLabel(String(d.to ?? ''))}`
  }
  const changed = Array.isArray(d.changed) && d.changed.length
    ? `（${d.changed.map((k: string) => FIELD_LABEL[k] ?? k).join('、')}）`
    : ''
  return `${head}${changed}`
}

const EVENT_SOURCE_LABEL: Record<string, string> = { explicit: '显式反馈', implicit: '隐式信号' }

function EventCard({ ev }: { ev: FeedbackEvent }) {
  const implicit = ev.source === 'implicit'
  const snap = ev.answer_snapshot ?? {}
  const answerText = typeof snap.answer_text === 'string' ? snap.answer_text : ''
  const hasSnap = Object.keys(snap).length > 0
  return (
    <div
      data-testid="case-event"
      data-event-id={ev.id}
      style={{
        border: '1px solid #f0f0f0',
        borderRadius: 8,
        padding: '10px 12px',
        marginBottom: 10,
        background: implicit ? '#fafafa' : '#fff',
      }}
    >
      <Space wrap size={[6, 4]} style={{ marginBottom: 6 }}>
        <Text strong>事件 #{ev.id}</Text>
        <Tag color={implicit ? 'default' : 'blue'}>{EVENT_SOURCE_LABEL[ev.source] ?? ev.source}</Tag>
        {!implicit && <Tag>{typeLabel(ev.type)}</Tag>}
        <Tag color="purple">{signalLabel(ev.signal_type)}</Tag>
        {ev.case_id != null && <Tag>处理单 #{ev.case_id}</Tag>}
        <Text type="secondary" style={{ fontSize: 12 }}>
          {fmt(ev.created_at)}
        </Text>
      </Space>
      <div className="kb-hint" style={{ lineHeight: 1.9 }}>
        {implicit ? (
          <>用户：已去标识（{shortHash(ev.actor_ref, 16) || '—'}）</>
        ) : (
          <>用户：{ev.user_login || '—'} · 角色：{ev.role_code || '—'}</>
        )}
        {' · '}目标：{ev.target_type || '—'}
        {ev.target_id ? ` #${ev.target_id}` : ''}
        {' · '}路由：{ev.route_code || '—'}
        {' · '}模型：{ev.model || '—'}
        {ev.run_id ? ` · run_id：${ev.run_id}` : ''}
        {ev.chat_message_id ? ` · 消息 #${ev.chat_message_id}` : ''}
      </div>
      {ev.query_text && (
        <div style={{ marginTop: 6 }}>
          <Text type="secondary">用户原话：</Text>
          <Text>{ev.query_text}</Text>
        </div>
      )}
      {ev.content && (
        <div style={{ marginTop: 6 }}>
          <Text type="secondary">反馈内容：</Text>
          <span style={{ whiteSpace: 'pre-wrap' }}>{ev.content}</span>
        </div>
      )}
      {ev.payload && Object.keys(ev.payload).length > 0 && (
        <div style={{ marginTop: 6 }}>
          <Text type="secondary">附加信息：</Text>
          <Text code style={{ fontSize: 12, wordBreak: 'break-all' }}>
            {JSON.stringify(ev.payload)}
          </Text>
        </div>
      )}
      <div style={{ marginTop: 8 }}>
        {!hasSnap || (!answerText && !implicit) ? (
          <Text type="secondary" style={{ fontSize: 12 }}>
            无回答快照（不可复盘）
          </Text>
        ) : (
          <Card size="small" title="回答快照" data-testid="event-snapshot">
            {answerText ? (
              <div
                style={{
                  whiteSpace: 'pre-wrap',
                  wordBreak: 'break-word',
                  background: '#fafafa',
                  border: '1px solid #f0f0f0',
                  borderRadius: 6,
                  padding: '8px 10px',
                  lineHeight: 1.7,
                  maxHeight: 220,
                  overflow: 'auto',
                }}
              >
                {answerText}
              </div>
            ) : (
              <Text type="secondary">无回答快照（不可复盘）</Text>
            )}
            <div className="kb-hint" style={{ marginTop: 6, lineHeight: 1.8 }}>
              路由：{snap.route || '—'}
              {snap.module ? ` · 模块：${snap.module}` : ''}
              {' · '}模型：{snap.model || '—'}
              {' · '}配置版本：{snap.config_version || '—'}
              {' · '}版本口径：{snap.version_captured || '—'}
              {' · '}引用：{Array.isArray(snap.citations) ? snap.citations.length : 0} 条
              {Array.isArray(snap.tool_names) && snap.tool_names.length
                ? ` · 工具：${snap.tool_names.join('、')}`
                : ''}
              {Array.isArray(snap.tool_failures) && snap.tool_failures.length
                ? ` · 工具失败：${snap.tool_failures.length}`
                : ''}
            </div>
          </Card>
        )}
      </div>
    </div>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 处理表单（状态机 + 字段；保存前确认）
// ══════════════════════════════════════════════════════════════════════

function CaseEditor({
  item,
  isAdmin,
  onSaved,
}: {
  item: FeedbackCase
  isAdmin: boolean
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [statusTo, setStatusTo] = useState(item.status)
  const [owner, setOwner] = useState(item.owner_login)
  const [category, setCategory] = useState(item.category || 'unclassified')
  const [target, setTarget] = useState(item.target || '')
  const [priority, setPriority] = useState(item.priority || 'normal')
  const [resolutionNote, setResolutionNote] = useState(item.resolution_note)
  const [note, setNote] = useState('')
  const [rejectReason, setRejectReason] = useState(item.reject_reason)
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  /** 当前状态 + 状态机允许的下一状态；已结束的 published 可 reopen */
  const statusOptions = useMemo(() => {
    const next = CASE_TRANSITIONS[item.status] ?? []
    return [item.status, ...next].map((s) => ({ value: s, label: statusLabel(s) }))
  }, [item.status])

  const nextStates = CASE_TRANSITIONS[item.status] ?? []
  const statusChanged = statusTo !== item.status

  const buildPatch = (): CasePatchInput => {
    const body: CasePatchInput = {}
    if (statusChanged) body.status = statusTo
    if (isAdmin && owner.trim() !== item.owner_login) body.owner_login = owner.trim()
    if (category !== item.category) body.category = category
    if ((target || '') !== (item.target || '')) body.target = target
    if (priority !== item.priority) body.priority = priority
    if (resolutionNote.trim() !== item.resolution_note) body.resolution_note = resolutionNote.trim()
    if (rejectReason.trim() !== item.reject_reason && (statusTo === 'rejected' || item.reject_reason)) {
      body.reject_reason = rejectReason.trim()
    }
    if (note.trim()) body.note = note.trim()
    return body
  }

  const save = () => {
    setErr('')
    if (statusTo === 'rejected' && !rejectReason.trim()) {
      setErr('驳回必须填写原因')
      return
    }
    if (statusChanged && !nextStates.includes(statusTo)) {
      setErr(`状态不能从「${statusLabel(item.status)}」迁到「${statusLabel(statusTo)}」`)
      return
    }
    const body = buildPatch()
    if (Object.keys(body).length === 0) {
      message.info('没有改动')
      return
    }
    Modal.confirm({
      title: `确认更新处理单 #${item.id}？`,
      width: 560,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="case-save-confirm">
          {body.status && (
            <div>
              状态：{statusLabel(item.status)} → <Text strong>{statusLabel(body.status)}</Text>
            </div>
          )}
          {body.owner_login !== undefined && <div>负责人：{item.owner_login || '—'} → {body.owner_login || '—'}</div>}
          {body.category !== undefined && <div>分类：{categoryLabel(item.category)} → {categoryLabel(body.category)}</div>}
          {body.target !== undefined && <div>去向：{targetLabel(item.target)} → {targetLabel(body.target)}</div>}
          {body.priority !== undefined && <div>优先级：{priorityLabel(item.priority)} → {priorityLabel(body.priority)}</div>}
          {body.resolution_note !== undefined && <div>处理说明：{body.resolution_note || '（清空）'}</div>}
          {body.reject_reason !== undefined && <div>驳回原因：{body.reject_reason}</div>}
          {body.note && <div>处理备注：{body.note}</div>}
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            保存后立即生效，并写入处理时间线。
          </div>
        </div>
      ),
      okText: '确认保存',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          await feedbackAdminApi.patch(item.id, body)
          message.success('处理单已更新')
          setNote('')
          setErr('')
          await onSaved()
        } catch (e: any) {
          const text = errorText(e)
          setErr(text)
          message.error(text)
          throw e
        } finally {
          setSaving(false)
        }
      },
    })
  }

  return (
    <Card size="small" title="处理这条反馈" style={{ marginTop: 12 }} data-testid="case-editor">
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12 }}>
        <div style={{ width: 170 }}>
          <Text type="secondary" style={{ fontSize: 12 }}>状态</Text>
          <Select
            style={{ width: '100%' }}
            value={statusTo}
            aria-label="处理单状态"
            onChange={(v) => setStatusTo(v)}
            options={statusOptions}
          />
        </div>
        <div style={{ width: 200 }}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            负责人{isAdmin ? '（登录名）' : '（仅管理员可改）'}
          </Text>
          <Input
            value={owner}
            disabled={!isAdmin}
            aria-label="负责人"
            placeholder="负责人登录名"
            onChange={(e) => setOwner(e.target.value)}
          />
        </div>
        <div style={{ width: 180 }}>
          <Text type="secondary" style={{ fontSize: 12 }}>分类</Text>
          <Select
            style={{ width: '100%' }}
            value={category}
            aria-label="处理单分类"
            onChange={(v) => setCategory(v)}
            options={CASE_CATEGORIES.map((s) => ({ value: s, label: categoryLabel(s) }))}
          />
        </div>
        <div style={{ width: 130 }}>
          <Text type="secondary" style={{ fontSize: 12 }}>去向</Text>
          <Select
            style={{ width: '100%' }}
            value={target}
            aria-label="处理单去向"
            onChange={(v) => setTarget(v)}
            options={CASE_TARGETS.map((s) => ({ value: s, label: targetLabel(s) }))}
          />
        </div>
        <div style={{ width: 110 }}>
          <Text type="secondary" style={{ fontSize: 12 }}>优先级</Text>
          <Select
            style={{ width: '100%' }}
            value={priority}
            aria-label="处理单优先级"
            onChange={(v) => setPriority(v)}
            options={CASE_PRIORITIES.map((s) => ({ value: s, label: priorityLabel(s) }))}
          />
        </div>
      </div>

      {statusTo === 'rejected' && (
        <div style={{ marginTop: 12 }}>
          <Text type="secondary" style={{ fontSize: 12 }}>驳回原因（必填）</Text>
          <Input
            value={rejectReason}
            aria-label="驳回原因"
            placeholder="为什么不采纳这条反馈"
            onChange={(e) => setRejectReason(e.target.value)}
          />
        </div>
      )}

      <div style={{ marginTop: 12, display: 'flex', gap: 12, flexWrap: 'wrap' }}>
        <div style={{ flex: '1 1 280px' }}>
          <Text type="secondary" style={{ fontSize: 12 }}>处理说明（resolution_note）</Text>
          <Input.TextArea
            value={resolutionNote}
            aria-label="处理说明"
            autoSize={{ minRows: 2, maxRows: 4 }}
            onChange={(e) => setResolutionNote(e.target.value)}
          />
        </div>
        <div style={{ flex: '1 1 280px' }}>
          <Text type="secondary" style={{ fontSize: 12 }}>本次处理备注（写入时间线）</Text>
          <Input.TextArea
            value={note}
            aria-label="处理备注"
            autoSize={{ minRows: 2, maxRows: 4 }}
            placeholder="可选；写了才会出现在时间线里"
            onChange={(e) => setNote(e.target.value)}
          />
        </div>
      </div>

      {err && <Alert type="error" showIcon style={{ marginTop: 12 }} message={err} data-testid="case-editor-error" />}

      <Space style={{ marginTop: 12 }}>
        <Button type="primary" loading={saving} onClick={save} data-testid="case-save">
          保存处理
        </Button>
        <Text type="secondary" style={{ fontSize: 12 }}>
          状态只能按「{statusLabel(item.status)}
          {nextStates.length ? ` → ${nextStates.map(statusLabel).join(' / ')}` : '（已结束）'}」迁移；保存前会确认。
        </Text>
      </Space>
      {statusChanged && !nextStates.includes(statusTo) && (
        <Alert type="warning" showIcon style={{ marginTop: 10 }} message="这个状态不能从当前状态直接迁移" />
      )}
    </Card>
  )
}
