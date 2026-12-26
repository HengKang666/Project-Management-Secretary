import { useCallback, useEffect, useMemo, useState } from 'react'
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
  Radio,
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
import {
  EVAL_CASE_STATUSES,
  EVAL_CASE_STATUS_COLOR,
  EVAL_CASE_STATUS_LABEL,
  EVAL_JUDGES,
  EVAL_JUDGE_LABEL,
  EVAL_TARGETS,
  EVAL_TARGET_LABEL,
  evalAdminApi,
  type EvalCasePatchInput,
  type EvalCaseRow,
  type EvalCompareResult,
  type EvalDecision,
  type EvalRun,
  type EvalRunDetail,
  type EvalRunResult,
  type EvalSuite,
  type EvalToSuiteInput,
  type EvalToSuiteResult,
} from '../../api/admin/eval'

const { Text } = Typography
const PAGE_SIZE = 20
const DECISION_LABEL: Record<EvalDecision, string> = {
  approve: '通过（approve → approved）',
  reject: '驳回（reject → rejected）',
  retire: '退役（retire → retired）',
}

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
const lines = (s: string) =>
  s
    .split(/[\n,，]+/)
    .map((x) => x.trim())
    .filter(Boolean)

export default function Evals() {
  const [tab, setTab] = useState('cases')
  const [runSuiteId, setRunSuiteId] = useState<number | undefined>()
  return (
    <Page title="评测">
      <div data-testid="admin-eval">
        <Tabs
          activeKey={tab}
          onChange={setTab}
          items={[
            { key: 'cases', label: '评测题', children: <CasesTab /> },
            {
              key: 'suites',
              label: '题集',
              children: (
                <SuitesTab
                  onRun={(id) => {
                    setRunSuiteId(id)
                    setTab('runs')
                  }}
                />
              ),
            },
            { key: 'runs', label: '跑分', children: <RunsTab initialSuiteId={runSuiteId} /> },
          ]}
        />
      </div>
    </Page>
  )
}

// ───────────────────────────── 评测题 ─────────────────────────────

interface CaseFilterForm {
  q: string
  status?: string
  category: string
  enabled?: string
  caseId: number | null
  correctionId: number | null
}
const EMPTY_FILTERS: CaseFilterForm = { q: '', category: '', caseId: null, correctionId: null }

function Forbidden() {
  return (
    <div data-testid="eval-forbidden">
      <PageState
        kind="forbidden"
        text="没有权限访问评测后台"
        hint="需要功能码 office.admin.eval；请联系管理员。"
      />
    </div>
  )
}

function CasesTab() {
  const { message } = App.useApp()
  const [rows, setRows] = useState<EvalCaseRow[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [classes, setClasses] = useState<string[]>([])
  const [draft, setDraft] = useState<CaseFilterForm>({ ...EMPTY_FILTERS })
  const [applied, setApplied] = useState<CaseFilterForm>({ ...EMPTY_FILTERS })
  const [page, setPage] = useState(1)
  const [tick, setTick] = useState(0)
  const [detailId, setDetailId] = useState<number | null>(null)
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState<EvalCaseRow | null>(null)
  const [reviewing, setReviewing] = useState<EvalCaseRow | null>(null)
  const [toSuiteCase, setToSuiteCase] = useState<EvalCaseRow | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const params: Record<string, any> = { limit: PAGE_SIZE, offset: (page - 1) * PAGE_SIZE }
      if (applied.q.trim()) params.q = applied.q.trim()
      if (applied.status) params.status = applied.status
      if (applied.category.trim()) params.category = applied.category.trim()
      if (applied.enabled) params.enabled = applied.enabled === 'true'
      if (applied.caseId != null) params.case_id = applied.caseId
      if (applied.correctionId != null) params.correction_id = applied.correctionId
      const r = await evalAdminApi.listCases(params)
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
  useEffect(() => {
    evalAdminApi
      .classes()
      .then((r) => setClasses(r.items || []))
      .catch(() => {})
  }, [])

  const changed = useCallback(() => setTick((t) => t + 1), [])
  const query = () => {
    setApplied({ ...draft })
    setPage(1)
  }
  const reset = () => {
    setDraft({ ...EMPTY_FILTERS })
    setApplied({ ...EMPTY_FILTERS })
    setPage(1)
  }
  const clsOptions = useMemo(() => {
    const set = new Set<string>(['反馈', ...classes])
    return Array.from(set).map((v) => ({ value: v, label: v }))
  }, [classes])
  const hasFilter =
    !!applied.q.trim() ||
    !!applied.status ||
    !!applied.category.trim() ||
    !!applied.enabled ||
    applied.caseId != null ||
    applied.correctionId != null

  const cols: ColumnsType<EvalCaseRow> = [
    { title: 'ID', dataIndex: 'id', width: 64 },
    {
      title: '题干',
      dataIndex: 'question',
      width: 320,
      ellipsis: true,
      render: (v: string) => v || '—',
    },
    { title: 'category', dataIndex: 'category', width: 110, render: (v: string) => v || '—' },
    { title: 'cls', dataIndex: 'cls', width: 100, render: (v: string) => v || '—' },
    {
      title: '状态',
      dataIndex: 'status',
      width: 100,
      render: (v: string) => (
        <Tag color={EVAL_CASE_STATUS_COLOR[v] || 'default'}>
          {EVAL_CASE_STATUS_LABEL[v] || v || '—'}
        </Tag>
      ),
    },
    {
      title: '启用',
      dataIndex: 'enabled',
      width: 70,
      render: (v: boolean) => (v ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>),
    },
    { title: 'owner', dataIndex: 'owner_login', width: 110, render: (v: string) => v || '—' },
    {
      title: 'case / correction',
      width: 130,
      render: (_: unknown, r) => `${r.case_id ?? '—'} / ${r.correction_id ?? '—'}`,
    },
    { title: '更新时间', dataIndex: 'updated_at', width: 140, render: (v: string) => fmt(v) },
    {
      title: '操作',
      width: 250,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Space size={4} wrap>
          <Button
            size="small"
            onClick={(e) => {
              e.stopPropagation()
              setDetailId(r.id)
            }}
          >
            详情
          </Button>
          <Button
            size="small"
            onClick={(e) => {
              e.stopPropagation()
              setEditing(r)
              setFormOpen(true)
            }}
          >
            编辑
          </Button>
          <Button
            size="small"
            onClick={(e) => {
              e.stopPropagation()
              setReviewing(r)
            }}
          >
            审核
          </Button>
          <Button
            size="small"
            disabled={!['approved', 'in_suite'].includes(r.status || '')}
            onClick={(e) => {
              e.stopPropagation()
              setToSuiteCase(r)
            }}
          >
            入题集
          </Button>
        </Space>
      ),
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = <Forbidden />
  } else if (error) {
    body = (
      <div data-testid="eval-cases-error">
        <PageState kind="error" text="评测题没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="eval-cases-empty">
        <PageState
          kind="empty"
          text={hasFilter ? '没有符合筛选条件的评测题' : '还没有评测题'}
          hint={
            hasFilter
              ? undefined
              : '评测题来自反馈处理单（office.eval_case），也可以直接新建；通过审核后入题集。'
          }
          extra={
            hasFilter ? undefined : (
              <Button
                type="primary"
                onClick={() => {
                  setEditing(null)
                  setFormOpen(true)
                }}
              >
                新增评测题
              </Button>
            )
          }
        />
      </div>
    )
  } else {
    body = (
      <Table<EvalCaseRow>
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
      />
    )
  }

  return (
    <>
      <Card size="small" style={{ marginBottom: 12 }} data-testid="eval-cases-filters">
        <Space wrap size={[10, 10]}>
          <Input
            allowClear
            placeholder="搜索题干 q"
            style={{ width: 230 }}
            value={draft.q}
            aria-label="搜索评测题题干"
            onChange={(e) => setDraft({ ...draft, q: e.target.value })}
            onPressEnter={query}
          />
          <span data-testid="eval-filter-status">
            <Select
              allowClear
              placeholder="状态"
              style={{ width: 130 }}
              value={draft.status}
              aria-label="按状态筛选评测题"
              onChange={(v) => setDraft({ ...draft, status: v })}
              options={EVAL_CASE_STATUSES.map((s) => ({
                value: s,
                label: EVAL_CASE_STATUS_LABEL[s] || s,
              }))}
            />
          </span>
          <Input
            allowClear
            placeholder="category（如 data_query）"
            style={{ width: 190 }}
            value={draft.category}
            aria-label="按 category 筛选评测题"
            onChange={(e) => setDraft({ ...draft, category: e.target.value })}
            onPressEnter={query}
          />
          <span data-testid="eval-filter-enabled">
            <Select
              allowClear
              placeholder="启用"
              style={{ width: 100 }}
              value={draft.enabled}
              aria-label="按启用状态筛选评测题"
              onChange={(v) => setDraft({ ...draft, enabled: v })}
              options={[
                { value: 'true', label: '启用' },
                { value: 'false', label: '停用' },
              ]}
            />
          </span>
          <InputNumber
            placeholder="case_id"
            style={{ width: 120 }}
            value={draft.caseId}
            aria-label="按反馈处理单 case_id 筛选"
            onChange={(v) => setDraft({ ...draft, caseId: v == null ? null : Number(v) })}
            onPressEnter={query}
          />
          <InputNumber
            placeholder="correction_id"
            style={{ width: 140 }}
            value={draft.correctionId}
            aria-label="按纠错候选 correction_id 筛选"
            onChange={(v) => setDraft({ ...draft, correctionId: v == null ? null : Number(v) })}
            onPressEnter={query}
          />
          <Button type="primary" onClick={query} loading={loading}>
            查询
          </Button>
          <Button onClick={reset}>重置</Button>
          <Button
            type="primary"
            data-testid="eval-case-create"
            onClick={() => {
              setEditing(null)
              setFormOpen(true)
            }}
          >
            新增评测题
          </Button>
          <Text type="secondary" style={{ fontSize: 12 }}>
            共 {total} 道评测题
          </Text>
        </Space>
      </Card>

      <Card size="small" title="评测题（office.eval_case）" data-testid="eval-cases-card">
        {body}
      </Card>

      <CaseDrawer caseId={detailId} onClose={() => setDetailId(null)} />

      <CaseFormModal
        open={formOpen}
        row={editing}
        clsOptions={clsOptions}
        onClose={() => setFormOpen(false)}
        onSaved={async () => {
          setFormOpen(false)
          message.success('评测题已保存')
          changed()
        }}
      />
      <ReviewModal
        open={!!reviewing}
        row={reviewing}
        onClose={() => setReviewing(null)}
        onSaved={async () => {
          setReviewing(null)
          message.success('审核已提交')
          changed()
        }}
      />
      <ToSuiteModal
        open={!!toSuiteCase}
        row={toSuiteCase}
        onClose={() => setToSuiteCase(null)}
        onSaved={async () => changed()}
      />
    </>
  )
}

function CaseDrawer({ caseId, onClose }: { caseId: number | null; onClose: () => void }) {
  const [row, setRow] = useState<EvalCaseRow | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  useEffect(() => {
    if (caseId == null) return
    let alive = true
    setLoading(true)
    setError(null)
    setRow(null)
    evalAdminApi
      .getCase(caseId)
      .then((r) => {
        if (alive) setRow(r)
      })
      .catch((e: any) => {
        if (alive) setError({ msg: errText(e), status: e?.status })
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [caseId])
  return (
    <Drawer
      open={caseId != null}
      width={860}
      title={`评测题详情 #${caseId ?? ''}`}
      onClose={onClose}
      destroyOnClose
    >
      {loading ? (
        <PageState kind="loading" text="加载评测题…" />
      ) : error ? (
        <div data-testid="eval-case-detail-error">
          {error.status === 404 ? (
            <PageState kind="notfound" text="没有这道评测题" hint={error.msg} />
          ) : error.status === 403 ? (
            <Forbidden />
          ) : (
            <PageState kind="error" text="评测题没加载出来" hint={error.msg} />
          )}
        </div>
      ) : row ? (
        <div data-testid="eval-case-detail">
          <Descriptions
            size="small"
            column={2}
            bordered
            items={[
              { key: 'id', label: 'ID', children: row.id },
              {
                key: 'status',
                label: '状态',
                children: (
                  <Tag color={EVAL_CASE_STATUS_COLOR[row.status || ''] || 'default'}>
                    {EVAL_CASE_STATUS_LABEL[row.status || ''] || row.status}
                  </Tag>
                ),
              },
              {
                key: 'enabled',
                label: '启用',
                children: row.enabled ? '启用' : '停用',
              },
              { key: 'category', label: 'category', children: row.category || '—' },
              { key: 'cls', label: 'cls', children: row.cls || '—' },
              { key: 'owner', label: 'owner_login', children: row.owner_login || '—' },
              { key: 'case', label: 'case_id', children: row.case_id ?? '—' },
              { key: 'correction', label: 'correction_id', children: row.correction_id ?? '—' },
              {
                key: 'source',
                label: 'source_feedback_case_id',
                children: row.source_feedback_case_id ?? '—',
              },
              { key: 'event', label: 'event_id', children: row.event_id ?? '—' },
              { key: 'suite', label: 'suite_id', children: row.suite_id ?? '—' },
              { key: 'lastrun', label: 'last_run_id', children: row.last_run_id ?? '—' },
              {
                key: 'lastpass',
                label: 'last_passed',
                children: row.last_passed == null ? '—' : row.last_passed ? '通过' : '未通过',
              },
              { key: 'difficulty', label: 'difficulty', children: row.difficulty || '—' },
              { key: 'created_by', label: 'created_by', children: row.created_by || '—' },
              { key: 'created_at', label: 'created_at', children: fmt(row.created_at) },
              { key: 'updated_at', label: 'updated_at', children: fmt(row.updated_at) },
              { key: 'note', label: 'note', children: row.note || '—' },
            ]}
          />
          <div style={{ marginTop: 12 }}>
            <Text strong>题干</Text>
            <pre style={preStyle}>{row.question || '—'}</pre>
          </div>
          <div style={{ marginTop: 12 }}>
            <Text strong>判据 expect</Text>
            <pre style={preStyle} data-testid="eval-case-expect">
              {jsonText(row.expect)}
            </pre>
          </div>
          <div style={{ marginTop: 12 }}>
            <Text strong>上下文 context</Text>
            <pre style={preStyle}>{jsonText(row.context)}</pre>
          </div>
          <div style={{ marginTop: 12 }}>
            <Text strong>rubric</Text>
            <pre style={preStyle}>{row.rubric || '—'}</pre>
          </div>
        </div>
      ) : null}
    </Drawer>
  )
}

function CaseFormModal({
  open,
  row,
  clsOptions,
  onClose,
  onSaved,
}: {
  open: boolean
  row: EvalCaseRow | null
  clsOptions: { value: string; label: string }[]
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const isEdit = !!row
  const [question, setQuestion] = useState('')
  const [mustContain, setMustContain] = useState('')
  const [mustNot, setMustNot] = useState('')
  const [expectedAnswer, setExpectedAnswer] = useState('')
  const [judge, setJudge] = useState('')
  const [metricJson, setMetricJson] = useState('')
  const [citationJson, setCitationJson] = useState('')
  const [category, setCategory] = useState('data_query')
  const [cls, setCls] = useState('反馈')
  const [difficulty, setDifficulty] = useState('')
  const [owner, setOwner] = useState('')
  const [note, setNote] = useState('')
  const [rubric, setRubric] = useState('')
  const [enabled, setEnabled] = useState(true)
  const [contextJson, setContextJson] = useState('')
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setErr('')
    setSaving(false)
    setQuestion(row?.question || '')
    const exp = ((row?.expect || row?.expected || {}) as Record<string, any>) || {}
    setMustContain(
      Array.isArray(exp.must_contain)
        ? exp.must_contain.join('\n')
        : exp.must_contain
          ? String(exp.must_contain)
          : '',
    )
    setMustNot(
      Array.isArray(exp.must_not) ? exp.must_not.join('\n') : exp.must_not ? String(exp.must_not) : '',
    )
    setExpectedAnswer(exp.expected_answer || '')
    setJudge(exp.judge || '')
    setMetricJson(exp.expect_metric ? JSON.stringify(exp.expect_metric, null, 2) : '')
    setCitationJson(exp.expect_citation ? JSON.stringify(exp.expect_citation, null, 2) : '')
    setCategory(row?.category || 'data_query')
    setCls(row?.cls || '反馈')
    setDifficulty(row?.difficulty || '')
    setOwner(row?.owner_login || '')
    setNote(row?.note || '')
    setRubric(row?.rubric || '')
    setEnabled(row?.enabled !== false)
    setContextJson(row?.context && Object.keys(row.context).length ? JSON.stringify(row.context, null, 2) : '')
  }, [open, row])

  const save = () => {
    const q = question.trim()
    if (!q) {
      setErr('题干不能为空')
      return
    }
    const exp: Record<string, any> = {}
    const mc = lines(mustContain)
    if (mc.length) exp.must_contain = mc
    const mn = lines(mustNot)
    if (mn.length) exp.must_not = mn
    if (expectedAnswer.trim()) exp.expected_answer = expectedAnswer.trim()
    if (judge) exp.judge = judge
    try {
      if (metricJson.trim()) {
        const v = JSON.parse(metricJson)
        if (v === null || (typeof v !== 'object' && typeof v !== 'string')) {
          throw new Error('expect_metric 须为对象或数组')
        }
        exp.expect_metric = v
      }
    } catch (e: any) {
      setErr('expect_metric JSON 解析失败：' + (e?.message || '格式不对'))
      return
    }
    try {
      if (citationJson.trim()) {
        const v = JSON.parse(citationJson)
        if (v === null || (typeof v !== 'object' && typeof v !== 'string')) {
          throw new Error('expect_citation 须为对象或数组')
        }
        exp.expect_citation = v
      }
    } catch (e: any) {
      setErr('expect_citation JSON 解析失败：' + (e?.message || '格式不对'))
      return
    }
    let ctx: Record<string, any> | undefined
    if (contextJson.trim()) {
      try {
        const v = JSON.parse(contextJson)
        if (v === null || typeof v !== 'object' || Array.isArray(v)) {
          throw new Error('context 须为 JSON 对象')
        }
        ctx = v
      } catch (e: any) {
        setErr('context JSON 解析失败：' + (e?.message || '格式不对'))
        return
      }
    }
    const body: EvalCasePatchInput = {
      question: q,
      expect: exp,
      category: category.trim() || 'data_query',
      cls: cls.trim() || '反馈',
      rubric: rubric.trim(),
      difficulty: difficulty.trim(),
      enabled,
      owner_login: owner.trim(),
      note: note.trim(),
    }
    if (ctx) body.context = ctx
    setErr('')
    Modal.confirm({
      title: isEdit ? `确认保存评测题 #${row?.id}？` : '确认新增评测题？',
      width: 560,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="eval-case-save-confirm">
          <div>题干：{q.slice(0, 80)}</div>
          <div>
            category / cls：{body.category} / {body.cls}
          </div>
          <div>状态：{isEdit ? `保持（${EVAL_CASE_STATUS_LABEL[row?.status || ''] || row?.status}）` : 'new（新题）'}</div>
          <div>启用：{enabled ? '是' : '否'}</div>
          <div>判据键：{Object.keys(exp).join(', ') || '（空）'}</div>
        </div>
      ),
      okText: isEdit ? '确认保存' : '确认新增',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          if (isEdit && row) {
            await evalAdminApi.updateCase(row.id, body)
          } else {
            await evalAdminApi.createCase({
              ...body,
              ...(ctx ? { context: ctx } : {}),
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
      title={isEdit ? `编辑评测题 #${row?.id}` : '新增评测题'}
      width={820}
      onCancel={onClose}
      onOk={save}
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="eval-case-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert
          type="info"
          showIcon
          message={
            isEdit
              ? 'PATCH 可改题干/判据/上下文/category/cls/rubric/difficulty/enabled/owner_login/note；来源 case_id/correction_id 不可改。'
              : '直接新建 office.eval_case（status=new）。expect 判据：must_contain、must_not、expected_answer、judge、expect_metric、expect_citation。'
          }
        />
        <div>
          <Text strong>题干 question</Text>
          <Input.TextArea
            rows={3}
            aria-label="评测题题干"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            placeholder="用户问题原话"
          />
        </div>
        <Space wrap size={[10, 10]}>
          <div>
            <Text strong>category</Text>
            <Input
              style={{ width: 150 }}
              aria-label="评测题 category"
              value={category}
              onChange={(e) => setCategory(e.target.value)}
              placeholder="data_query"
            />
          </div>
          <div data-testid="eval-case-cls">
            <Text strong>cls（分类）</Text>
            <Select
              style={{ width: 150 }}
              aria-label="评测题 cls"
              value={cls}
              onChange={setCls}
              options={clsOptions}
            />
          </div>
          <div>
            <Text strong>difficulty</Text>
            <Input
              style={{ width: 110 }}
              aria-label="评测题 difficulty"
              value={difficulty}
              onChange={(e) => setDifficulty(e.target.value)}
            />
          </div>
          <div>
            <Text strong>owner_login</Text>
            <Input
              style={{ width: 130 }}
              aria-label="评测题 owner_login"
              value={owner}
              onChange={(e) => setOwner(e.target.value)}
            />
          </div>
          <div>
            <Text strong>启用</Text>
            <div>
              <Switch
                aria-label="评测题启用"
                checked={enabled}
                onChange={setEnabled}
              />
            </div>
          </div>
        </Space>
        <div>
          <Text strong>must_contain（每行/逗号一个，全部须出现）</Text>
          <Input.TextArea
            rows={2}
            aria-label="判据 must_contain"
            value={mustContain}
            onChange={(e) => setMustContain(e.target.value)}
            placeholder="例如：2.75"
          />
        </div>
        <div>
          <Text strong>must_not（任一出现即不通过）</Text>
          <Input.TextArea
            rows={2}
            aria-label="判据 must_not"
            value={mustNot}
            onChange={(e) => setMustNot(e.target.value)}
            placeholder="例如：2.57"
          />
        </div>
        <div>
          <Text strong>expected_answer</Text>
          <Input.TextArea
            rows={2}
            aria-label="判据 expected_answer"
            value={expectedAnswer}
            onChange={(e) => setExpectedAnswer(e.target.value)}
          />
        </div>
        <div data-testid="eval-case-judge">
          <Text strong>judge</Text>
          <Select
            allowClear
            style={{ width: 420, marginLeft: 8 }}
            aria-label="判据 judge"
            value={judge || undefined}
            onChange={(v) => setJudge(v || '')}
            options={EVAL_JUDGES.map((j) => ({ value: j, label: EVAL_JUDGE_LABEL[j] || j }))}
          />
        </div>
        <div>
          <Text strong>expect_metric（JSON，对象或数组；可为空）</Text>
          <Input.TextArea
            rows={3}
            aria-label="判据 expect_metric"
            value={metricJson}
            onChange={(e) => setMetricJson(e.target.value)}
            placeholder='{"code":"wo_count","value":"1178"}'
          />
        </div>
        <div>
          <Text strong>expect_citation（JSON，对象或数组；可为空）</Text>
          <Input.TextArea
            rows={2}
            aria-label="判据 expect_citation"
            value={citationJson}
            onChange={(e) => setCitationJson(e.target.value)}
            placeholder='{"doc_id":1,"chunk_id":1}'
          />
        </div>
        <div>
          <Text strong>context（JSON 对象；可为空）</Text>
          <Input.TextArea
            rows={2}
            aria-label="评测题 context"
            value={contextJson}
            onChange={(e) => setContextJson(e.target.value)}
            placeholder='{"target":"secretary_runtime"}'
          />
        </div>
        <div>
          <Text strong>rubric</Text>
          <Input.TextArea
            rows={2}
            aria-label="评测题 rubric"
            value={rubric}
            onChange={(e) => setRubric(e.target.value)}
          />
        </div>
        <div>
          <Text strong>note</Text>
          <Input
            aria-label="评测题 note"
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
        </div>
        {err ? <Alert type="error" showIcon message={err} data-testid="eval-case-form-error" /> : null}
      </div>
    </Modal>
  )
}

function ReviewModal({
  open,
  row,
  onClose,
  onSaved,
}: {
  open: boolean
  row: EvalCaseRow | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [decision, setDecision] = useState<EvalDecision>('approve')
  const [note, setNote] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  const allowed = useMemo<EvalDecision[]>(() => {
    const st = row?.status || ''
    const out: EvalDecision[] = []
    if (['new', 'approved'].includes(st)) out.push('approve')
    if (['new', 'approved', 'rejected'].includes(st)) out.push('reject')
    if (['approved', 'in_suite', 'retired'].includes(st)) out.push('retire')
    return out
  }, [row])

  useEffect(() => {
    if (!open) return
    setErr('')
    setBusy(false)
    setNote('')
    setDecision(allowed[0] || 'approve')
  }, [open, row, allowed])

  const submit = () => {
    if (!row) return
    setErr('')
    Modal.confirm({
      title: `确认将评测题 #${row.id} 审核为如下结果？`,
      width: 560,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="eval-review-confirm">
          <div>当前状态：{EVAL_CASE_STATUS_LABEL[row.status || ''] || row.status}</div>
          <div>审核决定：{DECISION_LABEL[decision]}</div>
          <div>note：{note.trim() || '（空）'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            非法状态迁移由后端返回 409 EVAL_CASE_STATE。
          </div>
        </div>
      ),
      okText: '确认审核',
      cancelText: '取消',
      onOk: async () => {
        setBusy(true)
        try {
          await evalAdminApi.reviewCase(row.id, decision, note.trim())
          await onSaved()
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
      title={`审核评测题 #${row?.id ?? ''}`}
      width={620}
      onCancel={onClose}
      onOk={submit}
      okText="提交审核"
      cancelText="取消"
      confirmLoading={busy}
      destroyOnClose
    >
      <div data-testid="eval-review-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert
          type="info"
          showIcon
          message={`当前状态：${EVAL_CASE_STATUS_LABEL[row?.status || ''] || row?.status || '—'}。可做决定：${
            allowed.map((d) => d).join(' / ') || '无'
          }`}
        />
        <Radio.Group
          value={decision}
          onChange={(e) => setDecision(e.target.value)}
          options={allowed.map((d) => ({ value: d, label: DECISION_LABEL[d] }))}
        />
        <Input.TextArea
          rows={3}
          aria-label="审核 note"
          placeholder="审核说明（可选）"
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
        {err ? <Alert type="error" showIcon message={err} data-testid="eval-review-form-error" /> : null}
      </div>
    </Modal>
  )
}

function ToSuiteModal({
  open,
  row,
  onClose,
  onSaved,
}: {
  open: boolean
  row: EvalCaseRow | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [suites, setSuites] = useState<EvalSuite[]>([])
  const [suiteChoice, setSuiteChoice] = useState<number | '__new__'>('__new__')
  const [suiteName, setSuiteName] = useState('反馈回归集')
  const [target, setTarget] = useState('secretary_runtime')
  const [result, setResult] = useState<EvalToSuiteResult | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!open || !row) return
    setErr('')
    setBusy(false)
    setResult(null)
    setSuiteChoice('__new__')
    setSuiteName('反馈回归集')
    setTarget(String((row.context as any)?.target || 'secretary_runtime'))
    evalAdminApi
      .listSuites()
      .then((r) => setSuites(r.items || []))
      .catch((e: any) => setErr(errText(e)))
  }, [open, row])

  const submit = () => {
    if (!row) return
    setErr('')
    const body: EvalToSuiteInput =
      suiteChoice === '__new__'
        ? { suite_name: suiteName.trim() || '反馈回归集', target }
        : { suite_id: Number(suiteChoice), target }
    const targetLabel =
      suiteChoice === '__new__'
        ? `新建/按名称匹配「${body.suite_name}」`
        : `已有题集 #${suiteChoice}`
    Modal.confirm({
      title: `确认把评测题 #${row.id} 加入题集？`,
      width: 600,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="eval-tosuite-confirm">
          <div>目标题集：{targetLabel}</div>
          <div>题项目标 target：{EVAL_TARGET_LABEL[target] || target}</div>
          <div>题项会带上 expect / eval_case_id={row.id} / case_id={row.case_id ?? '—'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            只有 approved / in_suite 的评测题可以入套；重复调用幂等（appended=false）。
          </div>
        </div>
      ),
      okText: '确认入套',
      cancelText: '取消',
      onOk: async () => {
        setBusy(true)
        try {
          const r = await evalAdminApi.toSuite(row.id, body)
          setResult(r)
          message.success(
            r.appended
              ? `已追加进题集「${r.suite_name}」`
              : `该题已在题集「${r.suite_name}」中（幂等）`,
          )
          evalAdminApi
            .listSuites()
            .then((res) => setSuites(res.items || []))
            .catch(() => {})
          await onSaved()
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
      title={`评测题 #${row?.id ?? ''} 入题集`}
      width={700}
      onCancel={onClose}
      onOk={submit}
      okText="入题集"
      cancelText="关闭"
      confirmLoading={busy}
      destroyOnClose
    >
      <div data-testid="eval-tosuite-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert
          type="info"
          showIcon
          message="把评测题追加进 qa.eval_suite.questions（带 q/cls/target/expect/eval_case_id/case_id）；重复调用幂等。"
        />
        <div data-testid="eval-tosuite-suite">
          <Text strong>目标题集</Text>
          <Select
            style={{ width: '100%', marginTop: 4 }}
            aria-label="目标题集"
            value={suiteChoice}
            onChange={(v) => setSuiteChoice(v)}
            options={[
              { value: '__new__', label: '新建 / 按名称匹配…' },
              ...suites.map((s) => ({
                value: s.id,
                label: `#${s.id} ${s.name}（${s.n} 题）`,
              })),
            ]}
          />
        </div>
        {suiteChoice === '__new__' ? (
          <div>
            <Text strong>新题集名称（已存在同名则复用）</Text>
            <Input
              aria-label="新题集名称"
              value={suiteName}
              onChange={(e) => setSuiteName(e.target.value)}
            />
          </div>
        ) : null}
        <div data-testid="eval-tosuite-target">
          <Text strong>题项目标 target</Text>
          <Select
            style={{ width: '100%', marginTop: 4 }}
            aria-label="题项目标"
            value={target}
            onChange={setTarget}
            options={EVAL_TARGETS.map((t) => ({ value: t, label: EVAL_TARGET_LABEL[t] || t }))}
          />
        </div>
        {err ? <Alert type="error" showIcon message={err} data-testid="eval-tosuite-error" /> : null}
        {result ? (
          <Alert
            data-testid="eval-tosuite-result"
            type={result.appended ? 'success' : 'info'}
            showIcon
            message={
              result.appended
                ? `已追加进题集 #${result.suite_id}「${result.suite_name}」`
                : `已在该题集中（幂等，appended=false）：#${result.suite_id}「${result.suite_name}」`
            }
            description={
              <div>
                <div>题项：</div>
                <pre style={preStyle}>{jsonText(result.item)}</pre>
              </div>
            }
          />
        ) : null}
      </div>
    </Modal>
  )
}

// ───────────────────────────── 题集 ─────────────────────────────

function SuitesTab({ onRun }: { onRun: (id: number) => void }) {
  const { message } = App.useApp()
  const [rows, setRows] = useState<EvalSuite[]>([])
  const [classes, setClasses] = useState<string[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tick, setTick] = useState(0)
  const [formOpen, setFormOpen] = useState(false)
  const [detailId, setDetailId] = useState<number | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const r = await evalAdminApi.listSuites()
      setRows(r.items || [])
    } catch (e: any) {
      setRows([])
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [])
  useEffect(() => {
    void load()
  }, [load, tick])
  useEffect(() => {
    evalAdminApi
      .classes()
      .then((r) => setClasses(r.items || []))
      .catch(() => {})
  }, [])

  const cols: ColumnsType<EvalSuite> = [
    { title: 'ID', dataIndex: 'id', width: 70 },
    { title: '名称', dataIndex: 'name', width: 260, render: (v: string) => v || '—' },
    { title: '备注', dataIndex: 'note', ellipsis: true, render: (v: string) => v || '—' },
    { title: '题项数', dataIndex: 'n', width: 80 },
    { title: '创建时间', dataIndex: 'created_at', width: 150, render: (v: string) => fmt(v) },
    {
      title: '操作',
      width: 150,
      render: (_: unknown, r) => (
        <Space size={4}>
          <Button size="small" onClick={() => setDetailId(r.id)}>
            查看
          </Button>
          <Button size="small" onClick={() => onRun(r.id)}>
            跑分
          </Button>
        </Space>
      ),
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = <Forbidden />
  } else if (error) {
    body = (
      <div data-testid="eval-suites-error">
        <PageState kind="error" text="题集没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="eval-suites-empty">
        <PageState
          kind="empty"
          text="还没有题集"
          hint="新建题集（qa.eval_suite），或从评测题「入题集」自动创建。"
          extra={
            <Button type="primary" onClick={() => setFormOpen(true)}>
              新建题集
            </Button>
          }
        />
      </div>
    )
  } else {
    body = (
      <Table<EvalSuite>
        size="small"
        rowKey="id"
        loading={loading}
        columns={cols}
        dataSource={rows}
        pagination={false}
      />
    )
  }

  return (
    <>
      <Card size="small" style={{ marginBottom: 12 }}>
        <Space wrap size={[10, 10]} align="center">
          <Button type="primary" data-testid="eval-suite-create" onClick={() => setFormOpen(true)}>
            新建题集
          </Button>
          <Button onClick={() => setTick((t) => t + 1)} loading={loading}>
            刷新
          </Button>
          <span data-testid="eval-classes">
            <Text strong>题集分类（classes）：</Text>
            {classes.length ? (
              classes.map((c) => (
                <Tag key={c} style={{ marginInlineStart: 4 }}>
                  {c}
                </Tag>
              ))
            ) : (
              <Text type="secondary">—</Text>
            )}
          </span>
        </Space>
      </Card>
      <Card size="small" title={`题集（qa.eval_suite）· ${rows.length} 个`} data-testid="eval-suites-card">
        {body}
      </Card>

      <SuiteFormModal
        open={formOpen}
        onClose={() => setFormOpen(false)}
        onSaved={async () => {
          setFormOpen(false)
          message.success('题集已创建')
          setTick((t) => t + 1)
        }}
      />
      <SuiteDrawer suiteId={detailId} onClose={() => setDetailId(null)} />
    </>
  )
}

function SuiteFormModal({
  open,
  onClose,
  onSaved,
}: {
  open: boolean
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [name, setName] = useState('')
  const [note, setNote] = useState('')
  const [questionsJson, setQuestionsJson] = useState('[]')
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setName('')
    setNote('')
    setQuestionsJson('[]')
    setErr('')
    setSaving(false)
  }, [open])

  const submit = () => {
    const n = name.trim()
    if (!n) {
      setErr('题集名称不能为空')
      return
    }
    let qs: any[]
    try {
      const v = JSON.parse(questionsJson || '[]')
      if (!Array.isArray(v)) throw new Error('题项 JSON 必须是数组')
      qs = v
    } catch (e: any) {
      setErr('题项 JSON 解析失败：' + (e?.message || '格式不对'))
      return
    }
    setErr('')
    Modal.confirm({
      title: '确认新建题集？',
      width: 520,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="eval-suite-confirm">
          <div>名称：{n}</div>
          <div>题项：{qs.length} 个</div>
          <div>备注：{note.trim() || '（空）'}</div>
        </div>
      ),
      okText: '确认新建',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          await evalAdminApi.createSuite({ name: n, note: note.trim(), questions: qs })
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
      title="新建题集"
      width={680}
      onCancel={onClose}
      onOk={submit}
      okText="创建"
      cancelText="取消"
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="eval-suite-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert
          type="info"
          showIcon
          message="题集写 qa.eval_suite（name/note/questions）。题项可直接留空，再用评测题「入题集」追加。"
        />
        <div>
          <Text strong>名称 name</Text>
          <Input
            aria-label="题集名称"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="例如 TEST-UI05G 题集"
          />
        </div>
        <div>
          <Text strong>备注 note</Text>
          <Input aria-label="题集备注" value={note} onChange={(e) => setNote(e.target.value)} />
        </div>
        <div>
          <Text strong>题项 questions（JSON 数组，可留 []）</Text>
          <Input.TextArea
            rows={4}
            aria-label="题项 JSON"
            value={questionsJson}
            onChange={(e) => setQuestionsJson(e.target.value)}
            placeholder='[{"q":"问题","cls":"查数","target":"ask","expect":{"must_contain":["2.75"]}}]'
          />
        </div>
        {err ? <Alert type="error" showIcon message={err} data-testid="eval-suite-form-error" /> : null}
      </div>
    </Modal>
  )
}

function SuiteDrawer({ suiteId, onClose }: { suiteId: number | null; onClose: () => void }) {
  const [suite, setSuite] = useState<EvalSuite | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  useEffect(() => {
    if (suiteId == null) return
    let alive = true
    setLoading(true)
    setError(null)
    setSuite(null)
    evalAdminApi
      .getSuite(suiteId)
      .then((r) => {
        if (alive) setSuite(r)
      })
      .catch((e: any) => {
        if (alive) setError({ msg: errText(e), status: e?.status })
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [suiteId])
  const questions = Array.isArray(suite?.questions) ? suite!.questions : []
  return (
    <Drawer
      open={suiteId != null}
      width={820}
      title={`题集详情 #${suiteId ?? ''}`}
      onClose={onClose}
      destroyOnClose
    >
      {loading ? (
        <PageState kind="loading" text="加载题集…" />
      ) : error ? (
        <div data-testid="eval-suite-detail-error">
          {error.status === 404 ? (
            <PageState kind="notfound" text="没有这个题集" hint={error.msg} />
          ) : error.status === 403 ? (
            <Forbidden />
          ) : (
            <PageState kind="error" text="题集没加载出来" hint={error.msg} />
          )}
        </div>
      ) : suite ? (
        <div data-testid="eval-suite-detail">
          <Descriptions
            size="small"
            column={2}
            bordered
            items={[
              { key: 'id', label: 'ID', children: suite.id },
              { key: 'name', label: '名称', children: suite.name || '—' },
              { key: 'note', label: '备注', children: suite.note || '—' },
              { key: 'n', label: '题项数', children: suite.n },
              { key: 'created_at', label: '创建时间', children: fmt(suite.created_at) },
            ]}
          />
          <div style={{ marginTop: 12 }}>
            <Text strong>题项 questions（{questions.length}）</Text>
            {questions.length === 0 ? (
              <div style={{ marginTop: 8 }}>
                <Text type="secondary">这个题集还没有题项。</Text>
              </div>
            ) : (
              questions.map((raw, i) => {
                const q = (typeof raw === 'string' ? { q: raw } : raw || {}) as Record<string, any>
                return (
                  <Card
                    key={i}
                    size="small"
                    style={{ marginTop: 8 }}
                    title={`#${i + 1} ${q.q || q.question || ''}`}
                  >
                    <Descriptions
                      size="small"
                      column={2}
                      items={[
                        { key: 'cls', label: 'cls', children: q.cls || '—' },
                        { key: 'target', label: 'target', children: q.target || 'ask' },
                        { key: 'eval_case_id', label: 'eval_case_id', children: q.eval_case_id ?? '—' },
                        { key: 'case_id', label: 'case_id', children: q.case_id ?? '—' },
                      ]}
                    />
                    <div style={{ marginTop: 8 }}>
                      <Text type="secondary">expect</Text>
                      <pre style={preStyle}>{jsonText(q.expect ?? {})}</pre>
                    </div>
                  </Card>
                )
              })
            )}
          </div>
        </div>
      ) : null}
    </Drawer>
  )
}

// ───────────────────────────── 跑分 ─────────────────────────────

function RunsTab({ initialSuiteId }: { initialSuiteId?: number }) {
  const { message } = App.useApp()
  const [suites, setSuites] = useState<EvalSuite[]>([])
  const [runs, setRuns] = useState<EvalRun[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tick, setTick] = useState(0)
  const [suiteId, setSuiteId] = useState<number | undefined>(initialSuiteId)
  const [limit, setLimit] = useState<number | null>(0)
  const [tag, setTag] = useState('')
  const [running, setRunning] = useState(false)
  const [runError, setRunError] = useState('')
  const [result, setResult] = useState<EvalRunResult | null>(null)
  const [detailRunId, setDetailRunId] = useState<number | null>(null)
  const [compareA, setCompareA] = useState<number | undefined>()
  const [compareB, setCompareB] = useState<number | undefined>()
  const [compareTouched, setCompareTouched] = useState(false)
  const [compareLoading, setCompareLoading] = useState(false)
  const [compareError, setCompareError] = useState('')
  const [compareResult, setCompareResult] = useState<EvalCompareResult | null>(null)

  useEffect(() => {
    if (initialSuiteId != null) setSuiteId(initialSuiteId)
  }, [initialSuiteId])

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [s, r] = await Promise.all([evalAdminApi.listSuites(), evalAdminApi.listRuns()])
      setSuites(s.items || [])
      setRuns(r.items || [])
    } catch (e: any) {
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [])
  useEffect(() => {
    void load()
  }, [load, tick])
  useEffect(() => {
    if (!runs.length || compareTouched) return
    setCompareB(runs[0].id)
    setCompareA((runs[1] || runs[0]).id)
  }, [runs, compareTouched])

  const runNow = () => {
    if (suiteId == null) {
      message.warning('请先选择题集')
      return
    }
    const suite = suites.find((s) => s.id === suiteId)
    setRunError('')
    Modal.confirm({
      title: `确认跑题集 #${suiteId}${suite ? `「${suite.name}」` : ''}？`,
      width: 600,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="eval-run-confirm">
          <div>题项数：{suite?.n ?? '—'}；limit：{limit || 0}（0=全部）</div>
          <div>tag：{tag.trim() || '（默认时间）'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            会按题项 target 真实调用 ask / secretary_runtime，并写入 qa.eval_run / qa.eval_item。
            跑分可能耗时并消耗模型；测试请用 TEST- 题集。
          </div>
        </div>
      ),
      okText: '确认跑分',
      cancelText: '取消',
      onOk: async () => {
        setRunning(true)
        setRunError('')
        try {
          const r = await evalAdminApi.run({
            suite_id: suiteId,
            limit: limit || 0,
            tag: tag.trim() || undefined,
          })
          setResult(r)
          message.success(`跑分完成：${r.passed}/${r.total} 通过`)
          setTick((t) => t + 1)
        } catch (e: any) {
          const text = errText(e)
          setRunError(text)
          message.error(text)
        } finally {
          setRunning(false)
        }
      },
    })
  }

  const doCompare = async () => {
    if (compareA == null || compareB == null) {
      message.warning('请选择两次跑分')
      return
    }
    setCompareLoading(true)
    setCompareError('')
    setCompareResult(null)
    try {
      const r = await evalAdminApi.compare(compareA, compareB)
      setCompareResult(r)
    } catch (e: any) {
      setCompareError(errText(e))
    } finally {
      setCompareLoading(false)
    }
  }

  const runCols: ColumnsType<EvalRun> = [
    { title: 'run_id', dataIndex: 'id', width: 70 },
    { title: 'suite_id', dataIndex: 'suite_id', width: 80, render: (v: number) => v ?? '—' },
    { title: 'tag', dataIndex: 'tag', width: 160, render: (v: string) => v || '—' },
    { title: 'model', dataIndex: 'model', width: 130, render: (v: string) => v || '—' },
    { title: 'total', dataIndex: 'total', width: 66 },
    { title: 'passed', dataIndex: 'passed', width: 70 },
    { title: 'score', dataIndex: 'score', width: 70 },
    { title: 'created_at', dataIndex: 'created_at', width: 150, render: (v: string) => fmt(v) },
    {
      title: '操作',
      width: 90,
      render: (_: unknown, r) => (
        <Button size="small" onClick={() => setDetailRunId(r.id)}>
          详情
        </Button>
      ),
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = <Forbidden />
  } else if (error) {
    body = (
      <div data-testid="eval-runs-error">
        <PageState kind="error" text="跑分记录没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else {
    body = (
      <>
        <Card size="small" title="跑一次" style={{ marginBottom: 12 }} data-testid="eval-run-form">
          <Space wrap size={[10, 10]}>
            <span data-testid="eval-run-suite">
              <Select
                allowClear
                placeholder="选择题集"
                style={{ width: 320 }}
                aria-label="跑分题集"
                value={suiteId}
                onChange={(v) => setSuiteId(v)}
                options={suites.map((s) => ({ value: s.id, label: `#${s.id} ${s.name}（${s.n} 题）` }))}
              />
            </span>
            <InputNumber
              min={0}
              max={1000}
              style={{ width: 130 }}
              aria-label="跑分条数上限"
              value={limit}
              onChange={(v) => setLimit(v == null ? 0 : Number(v))}
              placeholder="limit（0=全部）"
            />
            <Input
              style={{ width: 200 }}
              aria-label="跑分标签"
              value={tag}
              onChange={(e) => setTag(e.target.value)}
              placeholder="tag（可选）"
            />
            <Button
              type="primary"
              loading={running}
              onClick={runNow}
              data-testid="eval-run-btn"
            >
              开始跑分
            </Button>
            <Button onClick={() => setTick((t) => t + 1)} loading={loading}>
              刷新
            </Button>
          </Space>
          <Alert
            style={{ marginTop: 10 }}
            type="info"
            showIcon
            message="题项目标 target（ask / secretary_runtime）在「入题集」或新建题集的题项里指定；/run 接口只接收 suite_id、limit、tag。"
          />
          {runError ? (
            <Alert
              style={{ marginTop: 10 }}
              type="error"
              showIcon
              message={runError}
              data-testid="eval-run-error"
            />
          ) : null}
          {result ? (
            <Alert
              style={{ marginTop: 10 }}
              type="success"
              showIcon
              data-testid="eval-run-result"
              message={`跑分完成：run_id=${result.run_id}，${result.passed}/${result.total} 通过，score=${result.score}，errors=${result.errors}，model=${result.model || '—'}`}
              description={
                <div>
                  <div>
                    suite_id={result.suite_id} · tag={result.tag} · 题项目标在题项里
                  </div>
                  <pre style={preStyle}>{jsonText(result.by_class)}</pre>
                </div>
              }
            />
          ) : null}
        </Card>

        <Card
          size="small"
          title={`跑分历史（最近 100 条）· ${runs.length} 条`}
          style={{ marginBottom: 12 }}
          data-testid="eval-runs"
        >
          {!loading && runs.length === 0 ? (
            <div data-testid="eval-runs-empty">
              <PageState kind="empty" text="还没有跑分记录" hint="选择题集后点「开始跑分」。" />
            </div>
          ) : (
            <Table<EvalRun>
              size="small"
              rowKey="id"
              loading={loading}
              columns={runCols}
              dataSource={runs}
              pagination={false}
              scroll={{ x: 1000 }}
            />
          )}
        </Card>

        <Card size="small" title="两次跑分对比（score before/after、逐题差异）" data-testid="eval-compare">
          <Space wrap size={[10, 10]}>
            <span data-testid="eval-compare-a">
              之前 A：
              <Select
                allowClear
                style={{ width: 190, marginLeft: 6 }}
                aria-label="对比之前跑分 A"
                value={compareA}
                onChange={(v) => {
                  setCompareTouched(true)
                  setCompareA(v)
                }}
                options={runs.map((r) => ({
                  value: r.id,
                  label: `#${r.id} · ${r.tag || '—'} · ${r.score}`,
                }))}
              />
            </span>
            <span data-testid="eval-compare-b">
              之后 B：
              <Select
                allowClear
                style={{ width: 190, marginLeft: 6 }}
                aria-label="对比之后跑分 B"
                value={compareB}
                onChange={(v) => {
                  setCompareTouched(true)
                  setCompareB(v)
                }}
                options={runs.map((r) => ({
                  value: r.id,
                  label: `#${r.id} · ${r.tag || '—'} · ${r.score}`,
                }))}
              />
            </span>
            <Button
              type="primary"
              onClick={() => void doCompare()}
              loading={compareLoading}
              disabled={compareA == null || compareB == null}
              data-testid="eval-compare-btn"
            >
              对比
            </Button>
          </Space>
          {compareError ? (
            <Alert
              style={{ marginTop: 10 }}
              type="error"
              showIcon
              message={compareError}
              data-testid="eval-compare-error"
            />
          ) : null}
          {compareResult ? (
            <div data-testid="eval-compare-result" style={{ marginTop: 12 }}>
              <Descriptions
                size="small"
                column={3}
                bordered
                items={[
                  { key: 'a', label: 'A（之前）', children: `#${compareResult.a?.id ?? '—'}` },
                  { key: 'b', label: 'B（之后）', children: `#${compareResult.b?.id ?? '—'}` },
                  { key: 'before', label: 'score_before', children: String(compareResult.score_before) },
                  { key: 'after', label: 'score_after', children: String(compareResult.score_after) },
                  { key: 'gained', label: 'gained', children: compareResult.gained },
                  { key: 'lost', label: 'lost', children: compareResult.lost },
                ]}
              />
              <Table
                style={{ marginTop: 10 }}
                size="small"
                rowKey={(r) => r.question}
                pagination={false}
                dataSource={compareResult.rows || []}
                scroll={{ x: 1100 }}
                columns={[
                  { title: 'question', dataIndex: 'question', width: 340, ellipsis: true },
                  { title: 'case_id', dataIndex: 'case_id', width: 80, render: (v: any) => v ?? '—' },
                  { title: 'cls', dataIndex: 'cls', width: 90 },
                  {
                    title: 'A passed',
                    dataIndex: 'a_passed',
                    width: 90,
                    render: (v: boolean) => (v ? <Tag color="green">通过</Tag> : <Tag color="red">未通过</Tag>),
                  },
                  {
                    title: 'B passed',
                    dataIndex: 'b_passed',
                    width: 90,
                    render: (v: boolean) => (v ? <Tag color="green">通过</Tag> : <Tag color="red">未通过</Tag>),
                  },
                  {
                    title: 'changed',
                    dataIndex: 'changed',
                    width: 80,
                    render: (v: boolean) => (v ? <Tag color="orange">变化</Tag> : <Tag>未变</Tag>),
                  },
                  { title: 'a_verdict', dataIndex: 'a_verdict', width: 150, ellipsis: true },
                  { title: 'b_verdict', dataIndex: 'b_verdict', width: 150, ellipsis: true },
                ] as ColumnsType<any>}
              />
            </div>
          ) : null}
        </Card>
      </>
    )
  }

  return (
    <>
      {body}
      <RunDetailDrawer runId={detailRunId} onClose={() => setDetailRunId(null)} />
    </>
  )
}

function RunDetailDrawer({ runId, onClose }: { runId: number | null; onClose: () => void }) {
  const [detail, setDetail] = useState<EvalRunDetail | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  useEffect(() => {
    if (runId == null) return
    let alive = true
    setLoading(true)
    setError(null)
    setDetail(null)
    evalAdminApi
      .getRun(runId)
      .then((r) => {
        if (alive) setDetail(r)
      })
      .catch((e: any) => {
        if (alive) setError({ msg: errText(e), status: e?.status })
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [runId])
  const run = detail?.run
  const items = detail?.items || []
  return (
    <Drawer
      open={runId != null}
      width={1080}
      title={`跑分详情 #${runId ?? ''}`}
      onClose={onClose}
      destroyOnClose
    >
      {loading ? (
        <PageState kind="loading" text="加载跑分详情…" />
      ) : error ? (
        <div data-testid="eval-run-detail-error">
          {error.status === 404 ? (
            <PageState kind="notfound" text="没有这条跑分记录" hint={error.msg} />
          ) : error.status === 403 ? (
            <Forbidden />
          ) : (
            <PageState kind="error" text="跑分详情没加载出来" hint={error.msg} />
          )}
        </div>
      ) : run ? (
        <div data-testid="eval-run-detail">
          <Descriptions
            size="small"
            column={3}
            bordered
            items={[
              { key: 'id', label: 'run_id', children: run.id },
              { key: 'suite', label: 'suite_id', children: run.suite_id ?? '—' },
              { key: 'tag', label: 'tag', children: run.tag || '—' },
              { key: 'model', label: 'model', children: run.model || '—' },
              { key: 'total', label: 'total', children: run.total },
              { key: 'passed', label: 'passed', children: run.passed },
              { key: 'score', label: 'score', children: String(run.score) },
              { key: 'created', label: 'created_at', children: fmt(run.created_at) },
            ]}
          />
          <div style={{ marginTop: 10 }}>
            <Text strong>by_class</Text>
            <pre style={preStyle}>{jsonText(run.by_class)}</pre>
          </div>
          <div style={{ marginTop: 12 }}>
            <Text strong>逐题结果（{items.length}）</Text>
            {items.length === 0 ? (
              <div style={{ marginTop: 8 }}>
                <Text type="secondary">这次跑分没有题项。</Text>
              </div>
            ) : (
              <Table
                style={{ marginTop: 8 }}
                size="small"
                rowKey={(r) => r.seq}
                pagination={false}
                dataSource={items}
                scroll={{ x: 900 }}
                expandable={{
                  expandedRowRender: (r) => (
                    <div>
                      <Text strong>answer</Text>
                      <pre style={preStyle}>{r.answer || '—'}</pre>
                      <div style={{ marginTop: 8 }}>
                        <Text strong>extra（checks / error / target / eval_case_id …）</Text>
                        <pre style={preStyle} data-testid="eval-run-item-extra">
                          {jsonText(r.extra ?? {})}
                        </pre>
                      </div>
                    </div>
                  ),
                }}
                columns={[
                  { title: 'seq', dataIndex: 'seq', width: 50 },
                  { title: 'cls', dataIndex: 'cls', width: 90 },
                  { title: 'question', dataIndex: 'question', width: 300, ellipsis: true },
                  {
                    title: 'passed',
                    dataIndex: 'passed',
                    width: 80,
                    render: (v: boolean) => (v ? <Tag color="green">通过</Tag> : <Tag color="red">未通过</Tag>),
                  },
                  { title: 'verdict', dataIndex: 'verdict', width: 170, ellipsis: true },
                  { title: 'secs', dataIndex: 'secs', width: 70 },
                  { title: 'case_id', dataIndex: 'case_id', width: 80, render: (v: any) => v ?? '—' },
                ] as ColumnsType<any>}
              />
            )}
          </div>
        </div>
      ) : null}
    </Drawer>
  )
}
