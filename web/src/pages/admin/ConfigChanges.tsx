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
  Tag,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import PageState from '../../components/ui/PageState'
import {
  CONFIG_CHANGE_KINDS,
  CONFIG_CHANGE_STATUSES,
  CONFIG_CHANGE_STATUS_COLOR,
  CONFIG_CHANGE_STATUS_LABEL,
  CONFIG_EFFECTIVE_LABEL,
  configChangeApi,
  type ConfigChangeQuery,
  type ConfigChangeRow,
  type ConfigEvaluateInput,
} from '../../api/admin/configChanges'

const { Text } = Typography
const PAGE_SIZE = 20

const errText = (e: any) => {
  const msg = e?.message || ''
  if (e?.status === 422 && (!msg || /status code 422/.test(msg))) {
    return '提交内容格式不正确（422），请检查字段格式'
  }
  return msg || '请稍后再试'
}
const fmt = (v?: string | null) => {
  if (!v) return '—'
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return v
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
const jsonText = (v: any) => {
  if (v === null || v === undefined) return '—'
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
  maxHeight: 320,
  overflow: 'auto',
}
const parseJson = (text: string, label: string): { value?: Record<string, any>; error?: string } => {
  if (!text.trim()) return {}
  try {
    const v = JSON.parse(text)
    if (v === null || typeof v !== 'object' || Array.isArray(v)) {
      return { error: `${label} 须为 JSON 对象` }
    }
    return { value: v }
  } catch (e: any) {
    return { error: `${label} JSON 解析失败：${e?.message || '格式不对'}` }
  }
}

interface Filters {
  status?: string
  change_kind?: string
  target_type?: string
  case_id: number | null
  correction_id: number | null
}
const EMPTY: Filters = { case_id: null, correction_id: null }

export function ConfigChangesTab() {
  const [draft, setDraft] = useState<Filters>({ ...EMPTY })
  const [applied, setApplied] = useState<Filters>({ ...EMPTY })
  const [page, setPage] = useState(1)
  const [rows, setRows] = useState<ConfigChangeRow[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tick, setTick] = useState(0)
  const [detailId, setDetailId] = useState<number | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const params: ConfigChangeQuery = {
        limit: PAGE_SIZE,
        offset: (page - 1) * PAGE_SIZE,
      }
      if (applied.status) params.status = applied.status
      if (applied.change_kind) params.change_kind = applied.change_kind
      if (applied.target_type) params.target_type = applied.target_type
      if (applied.case_id != null) params.case_id = applied.case_id
      if (applied.correction_id != null) params.correction_id = applied.correction_id
      const r = await configChangeApi.list(params)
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
    setDraft({ ...EMPTY })
    setApplied({ ...EMPTY })
    setPage(1)
  }

  const cols: ColumnsType<ConfigChangeRow> = [
    { title: 'ID', dataIndex: 'id', width: 64, render: (v: number) => `#${v}` },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (v: string) => (
        <Tag color={CONFIG_CHANGE_STATUS_COLOR[v] || 'default'}>
          {CONFIG_CHANGE_STATUS_LABEL[v] || v || '—'}
        </Tag>
      ),
    },
    { title: 'change_kind', dataIndex: 'change_kind', width: 110 },
    {
      title: 'target',
      width: 170,
      render: (_: unknown, r) => `${r.target_type || '—'} / ${r.target_code || '—'}`,
    },
    {
      title: 'version',
      width: 110,
      render: (_: unknown, r) => `${r.from_version || '—'} → ${r.to_version || '—'}`,
    },
    { title: 'summary', dataIndex: 'summary', ellipsis: true, render: (v: string) => v || '—' },
    {
      title: 'case / correction',
      width: 130,
      render: (_: unknown, r) =>
        `${r.case_id != null ? `#${r.case_id}` : '—'} / ${r.correction_id != null ? `#${r.correction_id}` : '—'}`,
    },
    { title: 'requested_by', dataIndex: 'requested_by', width: 110, render: (v: string) => v || '—' },
    { title: '创建时间', dataIndex: 'created_at', width: 140, render: (v: string) => fmt(v) },
    {
      title: '操作',
      width: 80,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Button size="small" data-testid="config-change-detail-btn" onClick={() => setDetailId(r.id)}>
          详情
        </Button>
      ),
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = (
      <div data-testid="config-changes-forbidden">
        <PageState
          kind="forbidden"
          text="没有权限查看配置变更"
          hint="需要功能码 office.admin.feedback；请联系管理员。"
        />
      </div>
    )
  } else if (error) {
    body = (
      <div data-testid="config-changes-error">
        <PageState kind="error" text="配置变更没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="config-changes-empty">
        <PageState
          kind="empty"
          text={
            applied.status || applied.change_kind || applied.target_type || applied.case_id != null || applied.correction_id != null
              ? '没有符合筛选条件的配置变更'
              : '还没有配置变更'
          }
          hint="纠错候选发布 / 手工创建配置变更后会出现在这里。"
        />
      </div>
    )
  } else {
    body = (
      <Table<ConfigChangeRow>
        data-testid="config-changes-table"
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
          showTotal: (t) => `共 ${t} 条`,
          onChange: (p) => setPage(p),
        }}
      />
    )
  }

  return (
    <div data-testid="config-changes-tab">
      <Card size="small" style={{ marginBottom: 12 }}>
        <Space wrap size={[10, 10]}>
          <span data-testid="config-filter-status">
            <Select
              allowClear
              placeholder="状态"
              style={{ width: 130 }}
              aria-label="按状态筛选配置变更"
              value={draft.status}
              onChange={(v) => setDraft({ ...draft, status: v })}
              options={CONFIG_CHANGE_STATUSES.map((s) => ({
                value: s,
                label: CONFIG_CHANGE_STATUS_LABEL[s] || s,
              }))}
            />
          </span>
          <span data-testid="config-filter-kind">
            <Select
              allowClear
              placeholder="change_kind"
              style={{ width: 150 }}
              aria-label="按 change_kind 筛选配置变更"
              value={draft.change_kind}
              onChange={(v) => setDraft({ ...draft, change_kind: v })}
              options={CONFIG_CHANGE_KINDS.map((k) => ({ value: k, label: k }))}
            />
          </span>
          <span data-testid="config-filter-target">
            <Select
              allowClear
              placeholder="target_type"
              style={{ width: 150 }}
              aria-label="按 target_type 筛选配置变更"
              value={draft.target_type}
              onChange={(v) => setDraft({ ...draft, target_type: v })}
              options={CONFIG_CHANGE_KINDS.map((k) => ({ value: k, label: k }))}
            />
          </span>
          <InputNumber
            placeholder="case_id"
            style={{ width: 110 }}
            value={draft.case_id}
            aria-label="按 case_id 筛选配置变更"
            onChange={(v) => setDraft({ ...draft, case_id: v == null ? null : Number(v) })}
          />
          <InputNumber
            placeholder="correction_id"
            style={{ width: 130 }}
            value={draft.correction_id}
            aria-label="按 correction_id 筛选配置变更"
            onChange={(v) => setDraft({ ...draft, correction_id: v == null ? null : Number(v) })}
          />
          <Button type="primary" onClick={query} loading={loading}>
            查询
          </Button>
          <Button onClick={reset}>重置</Button>
          <Button onClick={() => setTick((t) => t + 1)} loading={loading}>
            刷新
          </Button>
          <Text type="secondary" style={{ fontSize: 12 }}>
            共 {total} 条；状态机 draft → evaluated → approved → published → rolled_back / rejected
          </Text>
        </Space>
      </Card>
      <Card size="small" title="配置变更（office.config_change）">
        {body}
      </Card>
      <ConfigChangeDrawer
        changeId={detailId}
        onClose={() => setDetailId(null)}
        onChanged={() => setTick((t) => t + 1)}
      />
    </div>
  )
}

function ConfigChangeDrawer({
  changeId,
  onClose,
  onChanged,
}: {
  changeId: number | null
  onClose: () => void
  onChanged: () => void
}) {
  const { message } = App.useApp()
  const [row, setRow] = useState<ConfigChangeRow | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [busy, setBusy] = useState('')
  const [opErr, setOpErr] = useState('')
  const [evalOpen, setEvalOpen] = useState(false)
  const [rejectOpen, setRejectOpen] = useState(false)
  const [rollbackOpen, setRollbackOpen] = useState(false)

  const load = useCallback(async (id: number) => {
    setLoading(true)
    try {
      const r = await configChangeApi.get(id)
      setRow(r)
      setError(null)
    } catch (e: any) {
      setError({ msg: errText(e), status: e?.status })
      setRow(null)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    setOpErr('')
    if (changeId == null) {
      setRow(null)
      setError(null)
      return
    }
    void load(changeId)
  }, [changeId, load])

  const refresh = async () => {
    if (changeId != null) await load(changeId)
    onChanged()
  }

  const doAction = async (key: string, fn: () => Promise<any>, okText: string) => {
    setBusy(key)
    setOpErr('')
    try {
      await fn()
      message.success(okText)
      await refresh()
    } catch (e: any) {
      const text = errText(e)
      setOpErr(text)
      message.error(text)
    } finally {
      setBusy('')
    }
  }

  const approve = () => {
    if (!row) return
    Modal.confirm({
      title: `确认批准配置变更 #${row.id}？`,
      content: 'evaluated → approved；不会合并版本或切 cfg 快照，发布是下一步。',
      okText: '确认批准',
      cancelText: '取消',
      onOk: () => doAction('approve', () => configChangeApi.approve(row.id), '已批准'),
    })
  }

  const publish = () => {
    if (!row) return
    Modal.confirm({
      title: `确认发布配置变更 #${row.id}？`,
      width: 620,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="config-publish-confirm">
          <div>target：{row.target_type} / {row.target_code || '—'}</div>
          <div style={{ color: '#b45309', fontSize: 12 }}>
            发布将按 target 真实合并新版本，并调用 CORE-01 切换 cfg_release / cfg_active（role_template/prompt/doc 等不发 cfg）；请确认目标是 TEST 数据。
          </div>
        </div>
      ),
      okText: '确认发布',
      cancelText: '取消',
      onOk: () => doAction('publish', () => configChangeApi.publish(row.id), '已发布'),
    })
  }

  const st = row?.status || ''

  return (
    <>
      <Drawer
        open={changeId != null}
        width={920}
        title={
          changeId == null ? '配置变更详情' : (
            <Space size={8}>
              <span data-testid="config-change-title">配置变更 #{changeId}</span>
              {row && (
                <Tag color={CONFIG_CHANGE_STATUS_COLOR[row.status] || 'default'}>
                  {CONFIG_CHANGE_STATUS_LABEL[row.status] || row.status}
                </Tag>
              )}
            </Space>
          )
        }
        onClose={onClose}
        destroyOnClose
      >
        {loading && !row ? (
          <PageState kind="loading" text="加载配置变更…" />
        ) : error ? (
          <div data-testid="config-change-detail-error">
            {error.status === 404 ? (
              <PageState kind="notfound" text="没有这条配置变更" hint={error.msg} />
            ) : error.status === 403 ? (
              <PageState kind="forbidden" text="没有权限查看配置变更" hint={error.msg} />
            ) : (
              <PageState kind="error" text="配置变更没加载出来" hint={error.msg} onRetry={() => changeId != null && void load(changeId)} />
            )}
          </div>
        ) : row ? (
          <div data-testid="config-change-detail">
            <Space wrap size={[8, 8]} style={{ marginBottom: 12 }}>
              {st === 'draft' ? (
                <Button type="primary" data-testid="config-evaluate" onClick={() => setEvalOpen(true)}>
                  评测
                </Button>
              ) : null}
              {st === 'evaluated' ? (
                <Button
                  type="primary"
                  data-testid="config-approve"
                  loading={busy === 'approve'}
                  onClick={approve}
                >
                  通过
                </Button>
              ) : null}
              {st === 'approved' ? (
                <Button
                  type="primary"
                  data-testid="config-publish"
                  loading={busy === 'publish'}
                  onClick={publish}
                >
                  发布
                </Button>
              ) : null}
              {st === 'published' ? (
                <Button
                  danger
                  data-testid="config-rollback"
                  onClick={() => setRollbackOpen(true)}
                >
                  回滚
                </Button>
              ) : null}
              {['draft', 'evaluated', 'approved'].includes(st) ? (
                <Button danger data-testid="config-reject" onClick={() => setRejectOpen(true)}>
                  驳回
                </Button>
              ) : null}
              <Button onClick={() => void refresh()} loading={loading}>
                刷新
              </Button>
            </Space>
            {opErr ? (
              <Alert
                style={{ marginBottom: 10 }}
                type="error"
                showIcon
                message={opErr}
                data-testid="config-change-op-error"
              />
            ) : null}
            <Descriptions
              size="small"
              column={2}
              bordered
              items={[
                { key: 'id', label: 'ID', children: `#${row.id}` },
                {
                  key: 'status',
                  label: '状态',
                  children: (
                    <Tag color={CONFIG_CHANGE_STATUS_COLOR[row.status] || 'default'}>
                      {CONFIG_CHANGE_STATUS_LABEL[row.status] || row.status}
                    </Tag>
                  ),
                },
                { key: 'kind', label: 'change_kind', children: row.change_kind || '—' },
                { key: 'target', label: 'target', children: `${row.target_type} / ${row.target_code || '—'}` },
                { key: 'from', label: 'from_version', children: row.from_version || '—' },
                { key: 'to', label: 'to_version', children: row.to_version || '—' },
                { key: 'summary', label: 'summary', span: 2, children: row.summary || '—' },
                { key: 'reason', label: 'reason', span: 2, children: row.reason || '—' },
                { key: 'effective', label: 'effective', children: CONFIG_EFFECTIVE_LABEL[row.effective || ''] || row.effective || '—' },
                { key: 'case', label: 'case_id / correction_id', children: `${row.case_id != null ? `#${row.case_id}` : '—'} / ${row.correction_id != null ? `#${row.correction_id}` : '—'}` },
                { key: 'eval_run', label: 'eval_run_id', children: row.eval_run_id != null ? `#${row.eval_run_id}` : '—' },
                { key: 'rollback_of', label: 'rollback_of / rolled_back_by', children: `${row.rollback_of != null ? `#${row.rollback_of}` : '—'} / ${row.rolled_back_by != null ? `#${row.rolled_back_by}` : '—'}` },
                { key: 'requested_by', label: 'requested_by', children: row.requested_by || '—' },
                { key: 'approved_by', label: 'approved_by / at', children: `${row.approved_by || '—'} / ${fmt(row.approved_at)}` },
                { key: 'published_by', label: 'published_by / at', children: `${row.published_by || '—'} / ${fmt(row.published_at)}` },
                { key: 'created', label: 'created_at', children: fmt(row.created_at) },
                { key: 'updated', label: 'updated_at', children: fmt(row.updated_at) },
              ]}
            />
            <div style={{ marginTop: 12 }}>
              <Text strong>eval_result</Text>
              <pre style={preStyle} data-testid="config-change-eval-result">
                {jsonText(row.eval_result)}
              </pre>
            </div>
            <div style={{ marginTop: 12 }}>
              <Text strong>diff（before / after / applied / reject_reason / batch_id …）</Text>
              <pre style={preStyle} data-testid="config-change-diff">
                {jsonText(row.diff)}
              </pre>
            </div>
          </div>
        ) : null}
      </Drawer>

      <ConfigEvaluateModal
        open={evalOpen}
        row={row}
        onClose={() => setEvalOpen(false)}
        onDone={async () => {
          setEvalOpen(false)
          await refresh()
        }}
      />
      <ReasonModal
        open={rejectOpen}
        title={`驳回配置变更 #${row?.id ?? ''}`}
        okText="确认驳回"
        fieldLabel="驳回原因 reason"
        testId="config-reject-form"
        onClose={() => setRejectOpen(false)}
        onSubmit={async (reason, note) => {
          if (!row) return
          setRejectOpen(false)
          await doAction('reject', () => configChangeApi.reject(row.id, { reason, note }), '已驳回')
        }}
      />
      <ReasonModal
        open={rollbackOpen}
        title={`回滚配置变更 #${row?.id ?? ''}`}
        okText="确认回滚"
        fieldLabel="回滚原因 reason"
        testId="config-rollback-form"
        warning="回滚仅 published 可做：会还原目标版本、切回旧配置快照（如适用），并新建一条 rollback 记录；原单置 rolled_back。"
        onClose={() => setRollbackOpen(false)}
        onSubmit={async (reason, note) => {
          if (!row) return
          setRollbackOpen(false)
          await doAction('rollback', () => configChangeApi.rollback(row.id, { reason, note }), '已回滚')
        }}
      />
    </>
  )
}

function ConfigEvaluateModal({
  open,
  row,
  onClose,
  onDone,
}: {
  open: boolean
  row: ConfigChangeRow | null
  onClose: () => void
  onDone: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [runId, setRunId] = useState<number | null>(null)
  const [passed, setPassed] = useState<string | undefined>()
  const [resultJson, setResultJson] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!open) return
    setRunId(null)
    setPassed(undefined)
    setResultJson('')
    setErr('')
    setBusy(false)
  }, [open, row])

  const submit = () => {
    if (!row) return
    const res = parseJson(resultJson, 'eval_result')
    if (res.error) {
      setErr(res.error)
      return
    }
    setErr('')
    const body: ConfigEvaluateInput = {}
    if (runId != null) body.eval_run_id = runId
    if (passed === 'true') body.passed = true
    if (passed === 'false') body.passed = false
    if (res.value) body.eval_result = res.value
    Modal.confirm({
      title: `确认评测配置变更 #${row.id}？`,
      content:
        Object.keys(body).length === 0
          ? '不带回归结果：记 gate=not_run，转人工审核（不伪造通过）。'
          : `提交评测参数：${Object.keys(body).join(', ')}；passed=false 会阻止后续批准。`,
      okText: '确认评测',
      cancelText: '取消',
      onOk: async () => {
        setBusy(true)
        try {
          await configChangeApi.evaluate(row.id, body)
          message.success('已评测')
          await onDone()
        } catch (e: any) {
          const text = errText(e)
          setErr(text)
          message.error(text)
        } finally {
          setBusy(false)
        }
      },
    })
  }

  return (
    <Modal className="ui07-modal-fit"
      open={open}
      title={`评测配置变更 #${row?.id ?? ''}`}
      width={620}
      onCancel={onClose}
      onOk={submit}
      okText="评测"
      cancelText="取消"
      confirmLoading={busy}
      destroyOnClose
    >
      <div data-testid="config-eval-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert
          type="info"
          showIcon
          message="全部留空 → eval_result={gate:'not_run'}，允许人工审核；passed=false 时批准会被 409 CONFIG_EVAL_FAILED 拒绝。"
        />
        <div>
          <Text strong>eval_run_id（可选）</Text>
          <InputNumber
            style={{ width: 160 }}
            aria-label="评测 eval_run_id"
            value={runId}
            onChange={(v) => setRunId(v == null ? null : Number(v))}
          />
        </div>
        <div>
          <Text strong>passed（可选）</Text>
          <Select
            allowClear
            style={{ width: 180, display: 'block' }}
            aria-label="评测 passed"
            value={passed}
            onChange={(v) => setPassed(v)}
            options={[
              { value: 'true', label: 'true（通过）' },
              { value: 'false', label: 'false（未通过）' },
            ]}
          />
        </div>
        <div>
          <Text strong>eval_result（JSON 对象，可选）</Text>
          <Input.TextArea
            rows={3}
            aria-label="评测 eval_result"
            value={resultJson}
            onChange={(e) => setResultJson(e.target.value)}
          />
        </div>
        {err ? <Alert type="error" showIcon message={err} data-testid="config-eval-error" /> : null}
      </div>
    </Modal>
  )
}

function ReasonModal({
  open,
  title,
  okText,
  fieldLabel,
  testId,
  warning,
  onClose,
  onSubmit,
}: {
  open: boolean
  title: string
  okText: string
  fieldLabel: string
  testId: string
  warning?: string
  onClose: () => void
  onSubmit: (reason: string, note: string) => Promise<void> | void
}) {
  const [reason, setReason] = useState('')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    if (!open) return
    setReason('')
    setNote('')
    setBusy(false)
  }, [open])
  return (
    <Modal className="ui07-modal-fit"
      open={open}
      title={title}
      width={560}
      onCancel={onClose}
      onOk={async () => {
        setBusy(true)
        try {
          await onSubmit(reason.trim(), note.trim())
        } finally {
          setBusy(false)
        }
      }}
      okText={okText}
      cancelText="取消"
      confirmLoading={busy}
      destroyOnClose
    >
      <div data-testid={testId} style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        {warning ? <Alert type="warning" showIcon message={warning} /> : null}
        <div>
          <Text strong>{fieldLabel}</Text>
          <Input.TextArea
            rows={3}
            aria-label={fieldLabel}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </div>
        <div>
          <Text strong>补充说明 note（可选）</Text>
          <Input aria-label="说明 note" value={note} onChange={(e) => setNote(e.target.value)} />
        </div>
      </div>
    </Modal>
  )
}
