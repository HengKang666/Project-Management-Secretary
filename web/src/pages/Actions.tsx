import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert,
  Button,
  Empty,
  Input,
  Popconfirm,
  Select,
  Space,
  Spin,
  Switch,
  Table,
  Tabs,
  Tag,
  message,
} from 'antd'
import { ReloadOutlined, WarningOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import Page from '../components/ui/Page'
import { useTab } from '../components/ui/useTab'
import { useAuth } from '../store/auth'
import ActionCard, { raw } from '../workbench/ActionCard'
import { useActionDrafts } from '../workbench/ActionCards'
import {
  actionsApi,
  type ActionDefPublic,
  type ActionOrchestration,
  type ActionRunStep,
  type AuditItem,
  type UnreconciledItem,
} from '../workbench/actionsApi'

const fmtTime = (iso?: string | null) => (iso ? dayjs(iso).format('MM-DD HH:mm:ss') : '—')

// ── 草稿与确认 ────────────────────────────────────────────────
function DraftsTab() {
  const { drafts, refresh, err, loaded } = useActionDrafts()
  const [onlyOpen, setOnlyOpen] = useState(false)
  const list = useMemo(
    () => (onlyOpen ? drafts.filter((d) => ['pending', 'failed', 'unknown'].includes(d.status)) : drafts),
    [drafts, onlyOpen]
  )
  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <Space wrap>
        <Switch checked={onlyOpen} onChange={setOnlyOpen} size="small" />
        <span>只看待处理</span>
        <Button size="small" icon={<ReloadOutlined />} onClick={() => void refresh()}>
          刷新
        </Button>
        <span className="kb-hint">我发起的业务动作草稿（最新 100 条）</span>
      </Space>
      {!!err && <Alert type="error" showIcon message={err} />}
      {!loaded && <Spin size="small" />}
      {loaded && list.length === 0 && <Empty description="还没有业务动作草稿" />}
      {list.map((d) => (
        <ActionCard key={d.draft_id} draft={d} onChanged={refresh} />
      ))}
    </Space>
  )
}

// ── 编排 ──────────────────────────────────────────────────────
const STEP_META: Record<string, { text: string; color: string }> = {
  pending: { text: '待做', color: 'default' },
  running: { text: '进行中', color: 'processing' },
  done: { text: '完成', color: 'green' },
  failed: { text: '失败', color: 'red' },
  skipped: { text: '跳过', color: 'default' },
  cancelled: { text: '已取消', color: 'default' },
}

const RUN_META: Record<string, { text: string; color: string }> = {
  pending: { text: '待开始', color: 'default' },
  running: { text: '进行中', color: 'processing' },
  waiting_confirm: { text: '等你确认', color: 'gold' },
  completed: { text: '已完成', color: 'green' },
  failed: { text: '失败', color: 'red' },
  cancelled: { text: '已取消', color: 'default' },
}

const RUN_KIND: Record<string, string> = { alert_budget_adjustment: '预警转预算调剂' }

function StepRow({ step }: { step: ActionRunStep }) {
  const st = STEP_META[step.status] || { text: step.status, color: 'default' }
  return (
    <div className="wb-orch-step" data-step={step.no} data-status={step.status}>
      <span className="wb-orch-step-no">{step.no}</span>
      <span className="wb-orch-step-title">{step.title}</span>
      <Tag color={st.color} className="wb-orch-step-tag">
        {st.text}
      </Tag>
      {step.error ? (
        <span className="wb-orch-step-err">{step.error}</span>
      ) : (
        <span className="wb-orch-step-sum">{step.summary || ''}</span>
      )}
    </div>
  )
}

function OrchestrationTab() {
  const [runs, setRuns] = useState<ActionOrchestration[]>([])
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState('')
  const [err, setErr] = useState('')

  const refresh = useCallback(async () => {
    setLoading(true)
    try {
      const r = await actionsApi.listOrchestrations()
      setRuns(r.items ?? [])
      setErr('')
    } catch (e: any) {
      setErr(e?.message || '编排列表拉取失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const confirmNext = async (run: ActionOrchestration) => {
    setBusy(`c-${run.run_id}`)
    try {
      const r = await actionsApi.confirmOrchestration(run.run_id)
      if (r.status === 'completed') message.success('编排已全部完成')
      else if (r.status === 'failed') message.error(r.error || '这一步执行失败')
      else if (r.status === 'waiting_confirm') message.success('这一步完成，等你确认下一步')
      else message.info('已推进')
      await refresh()
    } catch (e: any) {
      message.error(e?.message || '推进失败')
      await refresh()
    } finally {
      setBusy('')
    }
  }

  const cancelRun = async (run: ActionOrchestration) => {
    setBusy(`x-${run.run_id}`)
    try {
      await actionsApi.cancelOrchestration(run.run_id)
      message.success('编排已取消，后续步骤不会执行')
      await refresh()
    } catch (e: any) {
      message.error(e?.message || '取消失败')
      await refresh()
    } finally {
      setBusy('')
    }
  }

  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <Space>
        <Button size="small" icon={<ReloadOutlined />} loading={loading} onClick={() => void refresh()}>
          刷新
        </Button>
        <span className="kb-hint">一次只推进一步：取数 → 草稿预览 → 确认提交；提交前业务库不会变</span>
      </Space>
      {!!err && <Alert type="error" showIcon message={err} />}
      {!loading && runs.length === 0 && <Empty description="还没有编排运行" />}
      {runs.map((run) => {
        const st = RUN_META[run.status] || { text: run.status, color: 'default' }
        const canConfirm = run.status === 'waiting_confirm' || run.status === 'pending' || run.status === 'running'
        const canCancel = !['completed', 'cancelled', 'failed'].includes(run.status)
        return (
          <div className="wb-orch" key={run.run_id} data-run-id={run.run_id} data-status={run.status}>
            <div className="wb-orch-head">
              <span className="wb-orch-kind">编排 #{run.run_id}</span>
              <span className="wb-orch-sub">{RUN_KIND[run.kind] || run.kind}</span>
              <span className="kb-hint">{fmtTime(run.created_at)}</span>
              <Tag color={st.color} className="wb-orch-tag">
                {st.text}
              </Tag>
              <span className="wb-orch-progress">
                第 {run.current_step || 0} / {run.steps?.length || 0} 步
              </span>
            </div>
            {run.alert_id && (
              <div className="wb-orch-alert">
                预警 <span className="kb-hint">{run.alert_id}</span>
                {run.alert?.reason ? ` · ${run.alert.reason}` : ''}
              </div>
            )}
            <div className="wb-orch-steps">
              {(run.steps || []).map((s) => (
                <StepRow key={s.no} step={s} />
              ))}
            </div>
            {run.error && (
              <div className="wb-orch-err">
                {run.status === 'cancelled' ? '取消说明' : '失败原因'}：{run.error}
              </div>
            )}
            {run.result?.receipt_id && (
              <div className="wb-orch-receipt">业务回执单号：{raw(run.result.receipt_id)}</div>
            )}
            {run.result?.draft_id && (
              <div className="kb-hint">关联草稿 #{raw(run.result.draft_id)}</div>
            )}
            <div className="wb-orch-actions">
              {canConfirm && (
                <Popconfirm
                  title="确认推进下一步？"
                  description="每点一次只执行一步；第 3 步会真实提交业务系统且不可撤销。"
                  okText="推进下一步"
                  cancelText="取消"
                  onConfirm={() => void confirmNext(run)}
                >
                  <Button
                    type="primary"
                    size="small"
                    loading={busy === `c-${run.run_id}`}
                    className="wb-orch-confirm"
                  >
                    {run.status === 'waiting_confirm' ? '确认推进下一步' : '开始/继续'}
                  </Button>
                </Popconfirm>
              )}
              {canCancel && (
                <Popconfirm
                  title="取消这个编排？"
                  description="后续步骤不会执行；已生成的草稿会一并取消。"
                  okText="取消编排"
                  cancelText="不取消"
                  onConfirm={() => void cancelRun(run)}
                >
                  <Button
                    size="small"
                    danger
                    loading={busy === `x-${run.run_id}`}
                    className="wb-orch-cancel"
                  >
                    取消编排
                  </Button>
                </Popconfirm>
              )}
              {!canConfirm && !canCancel && (
                <span className="kb-hint">编排已结束</span>
              )}
            </div>
          </div>
        )
      })}
    </Space>
  )
}

// ── 审计 ──────────────────────────────────────────────────────
const AUDIT_STATUS: Record<string, { text: string; color: string }> = {
  success: { text: '成功', color: 'green' },
  failed: { text: '失败', color: 'red' },
  unknown: { text: '结果未知', color: 'orange' },
  running: { text: '进行中', color: 'processing' },
}

function AuditTab() {
  const { roles } = useAuth()
  const isAdmin = roles.includes('admin')
  const [actions, setActions] = useState<ActionDefPublic[]>([])
  const [login, setLogin] = useState('')
  const [actionId, setActionId] = useState('')
  const [status, setStatus] = useState('')
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const [page, setPage] = useState(1)
  const [items, setItems] = useState<AuditItem[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')
  const LIMIT = 20

  const load = useCallback(
    async (p: number, f: { login: string; actionId: string; status: string; from: string; to: string }) => {
      setLoading(true)
      try {
        const r = await actionsApi.audit({
          login: isAdmin ? f.login.trim() || undefined : undefined,
          action_id: f.actionId || undefined,
          status: f.status || undefined,
          from: f.from || undefined,
          to: f.to || undefined,
          limit: LIMIT,
          offset: (p - 1) * LIMIT,
        })
        setItems(r.items ?? [])
        setTotal(r.total ?? 0)
        setErr('')
      } catch (e: any) {
        setErr(e?.message || '审计记录拉取失败')
      } finally {
        setLoading(false)
      }
    },
    [isAdmin]
  )

  useEffect(() => {
    void load(1, { login: '', actionId: '', status: '', from: '', to: '' })
    actionsApi
      .actions()
      .then((r) => setActions(r.items ?? []))
      .catch(() => setActions([]))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const query = () => {
    setPage(1)
    void load(1, { login, actionId, status, from, to })
  }
  const reset = () => {
    setLogin('')
    setActionId('')
    setStatus('')
    setFrom('')
    setTo('')
    setPage(1)
    void load(1, { login: '', actionId: '', status: '', from: '', to: '' })
  }

  const columns = [
    {
      title: '时间',
      dataIndex: 'created_at',
      width: 150,
      render: (v: string) => fmtTime(v),
    },
    { title: '操作人', dataIndex: 'actor_login', width: 120 },
    {
      title: '动作',
      dataIndex: 'action_id',
      width: 220,
      render: (v: string) => <span title={v}>{v}</span>,
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (v: string) => {
        const m = AUDIT_STATUS[v] || { text: v, color: 'default' }
        return <Tag color={m.color}>{m.text}</Tag>
      },
    },
    {
      title: '结果 / 错误',
      dataIndex: 'result_summary',
      render: (v: string, r: AuditItem) => (
        <span className="wb-audit-sum" title={v || r.error}>
          {v || r.error || '—'}
        </span>
      ),
    },
    { title: '耗时', dataIndex: 'elapsed_ms', width: 80, render: (v: number) => `${v} ms` },
    {
      title: '对账时间',
      dataIndex: 'reconciled_at',
      width: 150,
      render: (v: string | null) => (v ? fmtTime(v) : '—'),
    },
  ]

  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <div className="wb-audit-filters">
        {isAdmin ? (
          <Input
            size="small"
            allowClear
            placeholder="操作人登录名（留空=全部）"
            aria-label="按操作人筛选"
            value={login}
            onChange={(e) => setLogin(e.target.value)}
            style={{ width: 190 }}
          />
        ) : (
          <span className="kb-hint">普通用户只能看到自己的动作记录</span>
        )}
        <Select
          size="small"
          allowClear
          placeholder="动作（全部）"
          aria-label="按动作筛选"
          style={{ width: 230 }}
          value={actionId || undefined}
          onChange={(v) => setActionId(v || '')}
          options={actions.map((a) => ({ value: a.action_id, label: a.title || a.action_id }))}
        />
        <Select
          size="small"
          allowClear
          placeholder="状态（全部）"
          aria-label="按状态筛选"
          style={{ width: 130 }}
          value={status || undefined}
          onChange={(v) => setStatus(v || '')}
          options={Object.entries(AUDIT_STATUS).map(([value, m]) => ({ value, label: m.text }))}
        />
        <span className="kb-hint">从</span>
        <Input
          size="small"
          type="date"
          aria-label="开始日期"
          value={from}
          onChange={(e) => setFrom(e.target.value)}
          style={{ width: 140 }}
        />
        <span className="kb-hint">到</span>
        <Input
          size="small"
          type="date"
          aria-label="结束日期"
          value={to}
          onChange={(e) => setTo(e.target.value)}
          style={{ width: 140 }}
        />
        <Button size="small" type="primary" loading={loading} onClick={query} className="wb-audit-query">
          查询
        </Button>
        <Button size="small" onClick={reset}>
          重置
        </Button>
        <span className="kb-hint">共 {total} 条</span>
      </div>
      {!!err && <Alert type="error" showIcon message={err} />}
      <Table
        size="small"
        rowKey="id"
        loading={loading}
        columns={columns as any}
        dataSource={items}
        locale={{ emptyText: <Empty description="没有符合条件的动作记录" /> }}
        pagination={{
          current: page,
          pageSize: LIMIT,
          total,
          size: 'small',
          showSizeChanger: false,
          onChange: (p) => {
            setPage(p)
            void load(p, { login, actionId, status, from, to })
          },
        }}
      />
    </Space>
  )
}

// ── 未对账 ────────────────────────────────────────────────────
function UnreconciledTab() {
  const { roles } = useAuth()
  const isAdmin = roles.includes('admin')
  const [items, setItems] = useState<UnreconciledItem[]>([])
  const [hours, setHours] = useState(2)
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')

  const refresh = useCallback(async () => {
    setLoading(true)
    try {
      const r = await actionsApi.unreconciled()
      setItems(r.items ?? [])
      setHours(r.threshold_hours ?? 2)
      setErr('')
    } catch (e: any) {
      setErr(e?.message || '未对账列表拉取失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      <Space wrap>
        <Button size="small" icon={<ReloadOutlined />} loading={loading} onClick={() => void refresh()}>
          刷新
        </Button>
        <span className="kb-hint">
          {isAdmin ? '管理员看全部' : '普通用户只看自己的'} · 超过 {hours} 小时仍未对账会告警 · 共 {items.length} 条
        </span>
      </Space>
      {!!err && <Alert type="error" showIcon message={err} />}
      {!loading && items.length === 0 && (
        <Empty description="没有未对账的动作" image={Empty.PRESENTED_IMAGE_SIMPLE} />
      )}
      {items.map((it) => (
        <div className={`wb-unrec${it.over_threshold ? ' over' : ''}`} key={it.id} data-run-id={it.id}>
          <div className="wb-unrec-head">
            <WarningOutlined className="wb-unrec-icon" />
            <span className="wb-unrec-action">{it.action_id}</span>
            <Tag color={it.over_threshold ? 'red' : 'orange'}>
              {it.over_threshold ? `超阈值 ${it.overdue_hours} 小时` : `已等待 ${it.overdue_hours} 小时`}
            </Tag>
            <span className="kb-hint">
              run #{it.id} · 操作人 {it.actor_login} · {fmtTime(it.created_at)}
            </span>
          </div>
          <div className="wb-unrec-body">
            {it.error ? <div>错误：{it.error}</div> : null}
            {it.result_summary ? (
              <div title={it.result_summary}>结果：{it.result_summary}</div>
            ) : null}
            {it.params_summary ? (
              <div className="kb-hint" title={it.params_summary}>
                参数：{it.params_summary}
              </div>
            ) : null}
            {it.idempotency_key ? (
              <div className="kb-hint">幂等键：{it.idempotency_key}</div>
            ) : null}
          </div>
        </div>
      ))}
    </Space>
  )
}

export default function Actions() {
  const [tab, setTab] = useTab('drafts', ['drafts', 'orchestrations', 'audit', 'unreconciled'])
  return (
    <Page title="业务动作">
      <Tabs
        activeKey={tab}
        onChange={setTab}
        items={[
          { key: 'drafts', label: '草稿与确认', children: <DraftsTab /> },
          { key: 'orchestrations', label: '编排', children: <OrchestrationTab /> },
          { key: 'audit', label: '审计', children: <AuditTab /> },
          { key: 'unreconciled', label: '未对账', children: <UnreconciledTab /> },
        ]}
      />
    </Page>
  )
}
