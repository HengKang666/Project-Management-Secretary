import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  Alert,
  Button,
  Card,
  Pagination,
  Skeleton,
  Space,
  Steps,
  Table,
  Tabs,
  Tag,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ArrowLeftOutlined, BulbOutlined, ControlOutlined, ReloadOutlined } from '@ant-design/icons'
import Page from '../components/ui/Page'
import PageState from '../components/ui/PageState'
import { useAuth } from '../store/auth'
import { feedbackAdminApi } from '../api/admin/feedback'
import {
  CASE_CATEGORY_LABEL,
  CASE_STATUS_COLOR,
  CASE_STATUS_LABEL,
  FEEDBACK_TYPE_LABEL,
  SIGNAL_LABEL,
  myFeedbackApi,
  type FeedbackCase,
  type FeedbackEvent,
} from '../api/feedback'

const { Text } = Typography
const PAGE_SIZE = 20

const fmt = (v?: string | null) => {
  if (!v) return '—'
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return v
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

const typeLabel = (v: string) => FEEDBACK_TYPE_LABEL[v] ?? v ?? '—'
const signalLabel = (v: string) => SIGNAL_LABEL[v] ?? v ?? '—'
const statusLabel = (v: string) => CASE_STATUS_LABEL[v] ?? v ?? '—'
const categoryLabel = (v: string) => CASE_CATEGORY_LABEL[v] ?? v ?? '—'

const STATUS_STEPS: { key: string; label: string; at: (c: FeedbackCase) => string | null }[] = [
  { key: 'new', label: '已收到', at: (c) => c.created_at },
  { key: 'triaged', label: '已分诊', at: (c) => c.first_triaged_at },
  { key: 'assigned', label: '已指派', at: (c) => c.assigned_at },
  { key: 'fixing', label: '修复中', at: (c) => c.fixing_at },
  { key: 'verified', label: '已验证', at: (c) => c.verified_at },
  { key: 'published', label: '已发布', at: (c) => c.published_at },
]

/**
 * 我的反馈（UI-05B）：只读本人 `GET /api/office/feedback/mine` 的事件与处理进度。
 * 接口按 JWT 定人，页面不传也不展示别人的数据；进度时间点全部来自后端字段。
 */
export default function MyFeedback() {
  const navigate = useNavigate()
  const { roles } = useAuth()
  const isAdmin = roles.includes('admin')
  const [tab, setTab] = useState('events')
  const [refreshKey, setRefreshKey] = useState(0)
  /** 处理入口：管理员可见；非管理员只有当名下有处理单（后端列表 200 且非空）才显示 */
  const [ownerEntry, setOwnerEntry] = useState(isAdmin)

  useEffect(() => {
    if (isAdmin) {
      setOwnerEntry(true)
      return
    }
    let alive = true
    feedbackAdminApi
      .list({ limit: 1 })
      .then((r) => {
        if (!alive) return
        setOwnerEntry((r.items?.length ?? 0) > 0 || (r.total ?? 0) > 0)
      })
      .catch(() => {
        if (alive) setOwnerEntry(false)
      })
    return () => {
      alive = false
    }
  }, [isAdmin])

  return (
    <div className="office-page" data-testid="my-feedback">
      <Page
        title="我的反馈"
        extra={
          <>
            {ownerEntry && (
              <Button
                icon={<ControlOutlined />}
                data-testid="owner-feedback-entry"
                onClick={() => navigate('/admin/feedback')}
              >
                处理我负责的反馈
              </Button>
            )}
            <Button icon={<BulbOutlined />} onClick={() => navigate('/me/memory')}>
              我的记忆
            </Button>
            <Button icon={<ReloadOutlined />} onClick={() => setRefreshKey((k) => k + 1)}>
              刷新
            </Button>
            <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/')}>
              返回首页
            </Button>
          </>
        }
      >
        <div className="kb-hint" style={{ marginBottom: 12, lineHeight: 1.8 }}>
          这里只有你自己提交过的反馈和处理进度；其他用户看不到，你也看不到别人的。
        </div>
        <Tabs
          activeKey={tab}
          onChange={setTab}
          items={[
            {
              key: 'events',
              label: '我提交的反馈',
              children: <MyEventsTab refreshKey={refreshKey} active={tab === 'events'} />,
            },
            {
              key: 'cases',
              label: '处理单进度',
              children: <MyCasesTab refreshKey={refreshKey} active={tab === 'cases'} />,
            },
          ]}
        />
      </Page>
    </div>
  )
}

function StatePanel({
  forbidden,
  error,
  loading,
  retry,
  testid,
  children,
}: {
  forbidden: { msg: string } | null
  error: { msg: string } | null
  loading: boolean
  retry: () => void
  testid: string
  children: React.ReactNode
}) {
  if (forbidden) {
    return (
      <div data-testid={`${testid}-forbidden`}>
        <PageState kind="forbidden" text="没有权限查看我的反馈" hint={forbidden.msg} />
      </div>
    )
  }
  if (loading) {
    return (
      <div data-testid={`${testid}-loading`} style={{ background: '#fff', borderRadius: 8, padding: 16 }}>
        <Skeleton active paragraph={{ rows: 4 }} />
      </div>
    )
  }
  if (error) {
    return (
      <div data-testid={`${testid}-error`}>
        <PageState kind="error" text="反馈没加载出来" hint={error.msg} onRetry={retry} />
      </div>
    )
  }
  return <>{children}</>
}

function MyEventsTab({ refreshKey, active }: { refreshKey: number; active: boolean }) {
  const [items, setItems] = useState<FeedbackEvent[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string } | null>(null)
  const [forbidden, setForbidden] = useState<{ msg: string } | null>(null)

  const load = useCallback(async (p: number) => {
    setLoading(true)
    try {
      const r = await myFeedbackApi.mine({ limit: PAGE_SIZE, offset: (p - 1) * PAGE_SIZE })
      setItems(r.events ?? [])
      setTotal(r.total ?? 0)
      setError(null)
      setForbidden(null)
    } catch (e: any) {
      if (e?.status === 403) setForbidden({ msg: e?.message || '没有权限' })
      else setError({ msg: e?.message || '请稍后再试' })
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    if (active) void load(page)
  }, [active, page, refreshKey, load])

  const cols: ColumnsType<FeedbackEvent> = [
    {
      title: '时间',
      dataIndex: 'created_at',
      width: 140,
      render: (v: string | null) => fmt(v),
    },
    {
      title: '类型',
      dataIndex: 'type',
      width: 110,
      render: (v: string, r) => (
        <Space size={4}>
          <Tag>{typeLabel(v)}</Tag>
          {r.signal_type && r.signal_type !== v && <Text type="secondary" style={{ fontSize: 12 }}>{signalLabel(r.signal_type)}</Text>}
        </Space>
      ),
    },
    {
      title: '反馈内容',
      key: 'content',
      render: (_: unknown, r) => (
        <div style={{ maxWidth: 420 }}>
          <div style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>{r.content || '—'}</div>
          {r.query_text && (
            <Text type="secondary" style={{ fontSize: 12 }}>
              原话：{r.query_text}
            </Text>
          )}
        </div>
      ),
    },
    {
      title: '处理进度',
      key: 'case',
      width: 190,
      render: (_: unknown, r) =>
        r.case_id != null ? (
          <Space size={4} wrap>
            <Tag color={CASE_STATUS_COLOR[r.case_status ?? ''] ?? 'default'}>
              {statusLabel(r.case_status ?? '')}
            </Tag>
            <Text>处理单 #{r.case_id}</Text>
          </Space>
        ) : (
          <Tag>仅记录</Tag>
        ),
    },
    {
      title: '处理单标题',
      dataIndex: 'case_title',
      width: 180,
      render: (v: string | undefined) => v || '—',
    },
    {
      title: '负责人',
      dataIndex: 'case_owner_login',
      width: 110,
      render: (v: string | undefined) => v || '—',
    },
    {
      title: '预计完成',
      dataIndex: 'case_due_at',
      width: 140,
      render: (v: string | null | undefined) => fmt(v),
    },
  ]

  return (
    <div data-testid="my-feedback-events">
      <StatePanel
        forbidden={forbidden}
        error={error}
        loading={loading && items.length === 0}
        retry={() => void load(page)}
        testid="my-feedback-events"
      >
        {items.length === 0 ? (
          <PageState kind="empty" text="还没有提交过反馈" hint="在回答卡片上点有用/没用/纠错/没查到，提交后会出现在这里。" />
        ) : (
          <>
            <Table<FeedbackEvent>
              size="small"
              rowKey="id"
              loading={loading}
              columns={cols}
              dataSource={items}
              pagination={false}
              scroll={{ x: 1000 }}
              rowClassName={() => 'my-feedback-event'}
            />
            <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 12 }}>
              <Pagination
                current={page}
                pageSize={PAGE_SIZE}
                total={total}
                showSizeChanger={false}
                showTotal={(n) => `共 ${n} 条`}
                onChange={(p) => setPage(p)}
              />
            </div>
          </>
        )}
      </StatePanel>
    </div>
  )
}

function MyCasesTab({ refreshKey, active }: { refreshKey: number; active: boolean }) {
  const [items, setItems] = useState<FeedbackCase[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string } | null>(null)
  const [forbidden, setForbidden] = useState<{ msg: string } | null>(null)

  const load = useCallback(async (p: number) => {
    setLoading(true)
    try {
      const r = await myFeedbackApi.mine({ limit: PAGE_SIZE, offset: (p - 1) * PAGE_SIZE })
      setItems(r.cases ?? [])
      setTotal(r.cases_total ?? 0)
      setError(null)
      setForbidden(null)
    } catch (e: any) {
      if (e?.status === 403) setForbidden({ msg: e?.message || '没有权限' })
      else setError({ msg: e?.message || '请稍后再试' })
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    if (active) void load(page)
  }, [active, page, refreshKey, load])

  return (
    <div data-testid="my-feedback-cases">
      <StatePanel
        forbidden={forbidden}
        error={error}
        loading={loading && items.length === 0}
        retry={() => void load(page)}
        testid="my-feedback-cases"
      >
        {items.length === 0 ? (
          <PageState kind="empty" text="还没有上报的处理单" hint="纠错、没查到等反馈会生成处理单，进度会显示在这里。" />
        ) : (
          <>
            {items.map((c) => (
              <CaseCard key={c.id} item={c} />
            ))}
            <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 12 }}>
              <Pagination
                current={page}
                pageSize={PAGE_SIZE}
                total={total}
                showSizeChanger={false}
                showTotal={(n) => `共 ${n} 个处理单`}
                onChange={(p) => setPage(p)}
              />
            </div>
          </>
        )}
      </StatePanel>
    </div>
  )
}

function CaseCard({ item: c }: { item: FeedbackCase }) {
  const rejected = c.status === 'rejected'
  const completed = STATUS_STEPS.filter((s) => !!s.at(c)).length
  const current = rejected
    ? Math.max(0, completed - 1)
    : completed >= STATUS_STEPS.length
      ? STATUS_STEPS.length
      : completed
  const resolutionText =
    c.resolution && typeof c.resolution.text === 'string' ? c.resolution.text : ''

  return (
    <Card
      size="small"
      data-testid="my-feedback-case"
      data-case-id={c.id}
      style={{ marginBottom: 12 }}
      title={
        <Space wrap size={[6, 4]}>
          <Text strong>处理单 #{c.id}</Text>
          <span>{c.title || '—'}</span>
          <Tag color={CASE_STATUS_COLOR[c.status] ?? 'default'}>{statusLabel(c.status)}</Tag>
          {c.overdue && !rejected && <Tag color="red">已超时</Tag>}
        </Space>
      }
    >
      <div className="kb-hint" style={{ lineHeight: 1.9, marginBottom: 10 }}>
        分类：{categoryLabel(c.category)}
        {' · '}负责人：{c.owner_login || '待指派'}
        {' · '}预计完成：{fmt(c.due_at)}
        {' · '}重复上报：{c.duplicate_count} 次
        {c.reopen_count > 0 ? ` · 重开：${c.reopen_count} 次` : ''}
      </div>

      <Steps
        size="small"
        labelPlacement="vertical"
        current={current}
        status={rejected ? 'error' : 'process'}
        items={STATUS_STEPS.map((s) => ({
          title: s.label,
          description: <span style={{ fontSize: 12 }}>{s.at(c) ? fmt(s.at(c)) : '—'}</span>,
        }))}
      />

      {rejected && (
        <Alert
          type="error"
          showIcon
          style={{ marginTop: 12 }}
          message={`未采纳（${fmt(c.rejected_at)}）`}
          description={c.reject_reason || '未填写驳回原因'}
        />
      )}
      {(c.resolution_note || resolutionText) && (
        <Alert
          type="info"
          showIcon
          style={{ marginTop: 12 }}
          message="处理说明"
          description={
            <div style={{ whiteSpace: 'pre-wrap' }}>
              {c.resolution_note || resolutionText}
            </div>
          }
        />
      )}
      <div className="kb-hint" style={{ marginTop: 10 }}>
        提交时间 {fmt(c.created_at)}
        {c.published_at ? ` · 发布时间 ${fmt(c.published_at)}` : ''}
      </div>
    </Card>
  )
}
