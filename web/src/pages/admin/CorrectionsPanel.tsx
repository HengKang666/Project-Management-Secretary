import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Descriptions,
  Input,
  InputNumber,
  Modal,
  Radio,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import PageState from '../../components/ui/PageState'
import { useAuth } from '../../store/auth'
import { feedbackAdminApi } from '../../api/admin/feedback'
import type { FeedbackCase } from '../../api/feedback'
import {
  CORRECTION_KIND_LABEL,
  CORRECTION_KINDS,
  CORRECTION_STATUS_COLOR,
  CORRECTION_STATUS_LABEL,
  CORRECTION_TARGET_TYPES,
  correctionApi,
  type CorrectionInput,
  type CorrectionRow,
} from '../../api/admin/corrections'
import {
  EVAL_CASE_STATUS_COLOR,
  EVAL_CASE_STATUS_LABEL,
  type EvalCaseRow,
} from '../../api/admin/eval'

const { Text } = Typography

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
  maxHeight: 240,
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

export function CorrectionsPanel({
  caseId,
  onChanged,
}: {
  caseId: number
  onChanged?: () => void
}) {
  const { message } = App.useApp()
  const { roles } = useAuth()
  const isAdmin = roles.includes('admin')
  const [rows, setRows] = useState<CorrectionRow[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tick, setTick] = useState(0)
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState<CorrectionRow | null>(null)
  const [reviewing, setReviewing] = useState<CorrectionRow | null>(null)
  const [publishing, setPublishing] = useState<CorrectionRow | null>(null)
  const [detailId, setDetailId] = useState<number | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const r = await correctionApi.listByCase(caseId)
      setRows(r.items || [])
    } catch (e: any) {
      setRows([])
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [caseId])
  useEffect(() => {
    void load()
  }, [load, tick])

  const changed = () => {
    setTick((t) => t + 1)
    onChanged?.()
  }

  const submit = (r: CorrectionRow) => {
    Modal.confirm({
      title: `确认提交纠错候选 #${r.id} 进入审核？`,
      content: `target：${r.target_type} / ${r.target_code || '—'}；提交后状态 draft → submitted。`,
      okText: '确认提交',
      cancelText: '取消',
      onOk: async () => {
        try {
          await correctionApi.submit(r.id)
          message.success('已提交审核')
          changed()
        } catch (e: any) {
          message.error(errText(e))
        }
      },
    })
  }

  const cols: ColumnsType<CorrectionRow> = [
    { title: 'ID', dataIndex: 'id', width: 60, render: (v: number) => `#${v}` },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (v: string) => (
        <Tag color={CORRECTION_STATUS_COLOR[v] || 'default'}>
          {CORRECTION_STATUS_LABEL[v] || v || '—'}
        </Tag>
      ),
    },
    {
      title: 'target',
      width: 170,
      render: (_: unknown, r) => `${r.target_type || '—'} / ${r.target_code || '—'}`,
    },
    {
      title: 'kind',
      dataIndex: 'kind',
      width: 90,
      render: (v: string) => CORRECTION_KIND_LABEL[v ?? ''] ?? (v || '—'),
    },
    { title: 'base_version', dataIndex: 'base_version', width: 100, render: (v: string) => v || '—' },
    { title: 'proposed_by', dataIndex: 'proposed_by', width: 110, render: (v: string) => v || '—' },
    { title: 'reviewed_by', dataIndex: 'reviewed_by', width: 110, render: (v: string) => v || '—' },
    {
      title: 'config_change',
      dataIndex: 'config_change_id',
      width: 110,
      render: (v: number) => (v ? `#${v}` : '—'),
    },
    { title: '更新时间', dataIndex: 'updated_at', width: 140, render: (v: string) => fmt(v) },
    {
      title: '操作',
      width: 250,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Space size={4} wrap>
          <Button size="small" data-testid="corr-detail" onClick={() => setDetailId(r.id)}>
            详情
          </Button>
          {['draft', 'submitted'].includes(r.status || '') ? (
            <Button
              size="small"
              data-testid="corr-edit"
              onClick={() => {
                setEditing(r)
                setFormOpen(true)
              }}
            >
              编辑
            </Button>
          ) : null}
          {r.status === 'draft' ? (
            <Button size="small" data-testid="corr-submit" onClick={() => submit(r)}>
              提交
            </Button>
          ) : null}
          {isAdmin && ['submitted', 'reviewing'].includes(r.status || '') ? (
            <Button
              size="small"
              data-testid="corr-review"
              onClick={() => setReviewing(r)}
            >
              审核
            </Button>
          ) : null}
          {isAdmin && r.status === 'approved' ? (
            <Button
              size="small"
              data-testid="corr-publish"
              onClick={() => setPublishing(r)}
            >
              发布
            </Button>
          ) : null}
        </Space>
      ),
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = (
      <PageState
        kind="forbidden"
        text="没有权限查看纠错候选"
        hint={error.msg}
      />
    )
  } else if (error) {
    body = (
      <div data-testid="corrections-error">
        <PageState kind="error" text="纠错候选没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="corrections-empty">
        <PageState
          kind="empty"
          text="这条处理单还没有纠错候选"
          hint="纠错类反馈会自动生成 draft 候选；也可以手工新增。"
        />
      </div>
    )
  } else {
    body = (
      <Table<CorrectionRow>
        data-testid="corrections-table"
        size="small"
        rowKey="id"
        loading={loading}
        columns={cols}
        dataSource={rows}
        scroll={{ x: 1280 }}
        pagination={false}
      />
    )
  }

  return (
    <div data-testid="corrections-panel" style={{ marginTop: 16 }}>
      <Space style={{ marginBottom: 8 }} wrap>
        <Text strong style={{ fontSize: 15 }}>
          纠错候选（{rows.length}）
        </Text>
        <Button
          size="small"
          type="primary"
          data-testid="corr-create"
          onClick={() => {
            setEditing(null)
            setFormOpen(true)
          }}
        >
          新增候选
        </Button>
        <Button size="small" onClick={() => setTick((t) => t + 1)} loading={loading}>
          刷新
        </Button>
        <Text type="secondary" style={{ fontSize: 12 }}>
          四眼要求：提交人不能审核自己的候选；只有 approved 候选可以发布。
        </Text>
      </Space>
      {body}

      <CorrectionFormModal
        open={formOpen}
        caseId={caseId}
        row={editing}
        onClose={() => setFormOpen(false)}
        onSaved={async () => {
          setFormOpen(false)
          message.success('纠错候选已保存')
          changed()
        }}
      />
      <CorrectionReviewModal
        open={!!reviewing}
        row={reviewing}
        onClose={() => setReviewing(null)}
        onSaved={async () => {
          setReviewing(null)
          message.success('审核已提交')
          changed()
        }}
      />
      <CorrectionPublishModal
        open={!!publishing}
        row={publishing}
        onClose={() => setPublishing(null)}
        onSaved={async () => {
          setPublishing(null)
          message.success('纠错候选已发布')
          changed()
        }}
      />
      <CorrectionDetailModal correctionId={detailId} onClose={() => setDetailId(null)} />
    </div>
  )
}

function CorrectionFormModal({
  open,
  caseId,
  row,
  onClose,
  onSaved,
}: {
  open: boolean
  caseId: number
  row: CorrectionRow | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const isEdit = !!row
  const [targetType, setTargetType] = useState('metric')
  const [targetCode, setTargetCode] = useState('')
  const [targetId, setTargetId] = useState<number | null>(null)
  const [kind, setKind] = useState('')
  const [baseVersion, setBaseVersion] = useState('')
  const [afterJson, setAfterJson] = useState('{}')
  const [evidenceJson, setEvidenceJson] = useState('')
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setErr('')
    setSaving(false)
    setTargetType(row?.target_type || 'metric')
    setTargetCode(row?.target_code || '')
    setTargetId(row?.target_id ?? null)
    setKind(row?.kind || '')
    setBaseVersion(row?.base_version || '')
    setAfterJson(JSON.stringify(row?.after_snapshot || {}, null, 2))
    setEvidenceJson(row?.evidence ? JSON.stringify(row.evidence, null, 2) : '')
  }, [open, row])

  const save = () => {
    if (!targetType) {
      setErr('target_type 不能为空')
      return
    }
    const after = parseJson(afterJson, 'after_snapshot')
    if (after.error) {
      setErr(after.error)
      return
    }
    const ev = parseJson(evidenceJson, 'evidence')
    if (ev.error) {
      setErr(ev.error)
      return
    }
    setErr('')
    const body: CorrectionInput = {
      target_code: targetCode.trim(),
      kind,
      after_snapshot: after.value || {},
    }
    if (targetId != null) body.target_id = targetId
    if (baseVersion.trim()) body.base_version = baseVersion.trim()
    if (ev.value) body.evidence = ev.value
    if (!isEdit) body.target_type = targetType
    Modal.confirm({
      title: isEdit ? `确认保存纠错候选 #${row?.id}？` : '确认新增纠错候选？',
      width: 560,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="corr-save-confirm">
          <div>target：{isEdit ? row?.target_type : targetType} / {body.target_code || '—'}</div>
          <div>kind：{CORRECTION_KIND_LABEL[kind] ?? kind}</div>
          <div>after 键：{Object.keys(after.value || {}).join(', ') || '（空）'}</div>
          <div>状态：{isEdit ? row?.status : 'draft（新候选）'}</div>
        </div>
      ),
      okText: isEdit ? '确认保存' : '确认新增',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          if (isEdit && row) {
            await correctionApi.update(row.id, body as any)
          } else {
            await correctionApi.create(caseId, body)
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
      title={isEdit ? `编辑纠错候选 #${row?.id}` : '新增纠错候选'}
      width={760}
      onCancel={onClose}
      onOk={save}
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="correction-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert
          type="info"
          showIcon
          message={
            isEdit
              ? 'PATCH 可改 target_code/target_id/kind/base_version/after_snapshot/evidence（仅 draft/submitted）。'
              : '新建为 draft；可留空 base_version/before，由后端抓取当前值。'
          }
        />
        <Space wrap size={[10, 10]}>
          <div data-testid="corr-form-target-type">
            <Text strong>target_type</Text>
            <Select
              style={{ width: 160, display: 'block' }}
              disabled={isEdit}
              aria-label="纠错候选 target_type"
              value={targetType}
              onChange={setTargetType}
              options={CORRECTION_TARGET_TYPES.map((t) => ({ value: t, label: t }))}
            />
          </div>
          <div>
            <Text strong>target_code</Text>
            <Input
              style={{ width: 220 }}
              aria-label="纠错候选 target_code"
              value={targetCode}
              onChange={(e) => setTargetCode(e.target.value)}
              placeholder="例如 wo_count"
            />
          </div>
          <div>
            <Text strong>target_id</Text>
            <InputNumber
              style={{ width: 120 }}
              aria-label="纠错候选 target_id"
              value={targetId}
              onChange={(v) => setTargetId(v == null ? null : Number(v))}
            />
          </div>
          <div data-testid="corr-form-kind">
            <Text strong>kind</Text>
            <Select
              style={{ width: 140, display: 'block' }}
              aria-label="纠错候选 kind"
              value={kind}
              onChange={setKind}
              options={CORRECTION_KINDS.map((k) => ({
                value: k,
                label: CORRECTION_KIND_LABEL[k] || k,
              }))}
            />
          </div>
          <div>
            <Text strong>base_version</Text>
            <Input
              style={{ width: 120 }}
              aria-label="纠错候选 base_version"
              value={baseVersion}
              onChange={(e) => setBaseVersion(e.target.value)}
              placeholder="自动抓取"
            />
          </div>
        </Space>
        <div>
          <Text strong>after_snapshot（JSON 对象）</Text>
          <Input.TextArea
            rows={5}
            aria-label="纠错候选 after_snapshot"
            value={afterJson}
            onChange={(e) => setAfterJson(e.target.value)}
          />
        </div>
        <div>
          <Text strong>evidence（JSON 对象，可选）</Text>
          <Input.TextArea
            rows={3}
            aria-label="纠错候选 evidence"
            value={evidenceJson}
            onChange={(e) => setEvidenceJson(e.target.value)}
          />
        </div>
        {err ? <Alert type="error" showIcon message={err} data-testid="correction-form-error" /> : null}
      </div>
    </Modal>
  )
}

function CorrectionReviewModal({
  open,
  row,
  onClose,
  onSaved,
}: {
  open: boolean
  row: CorrectionRow | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [decision, setDecision] = useState<'approve' | 'reject'>('approve')
  const [note, setNote] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!open) return
    setDecision('approve')
    setNote('')
    setErr('')
    setBusy(false)
  }, [open, row])

  const submit = () => {
    if (!row) return
    setErr('')
    Modal.confirm({
      title: `确认${decision === 'approve' ? '通过' : '驳回'}纠错候选 #${row.id}？`,
      width: 560,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="corr-review-confirm">
          <div>target：{row.target_type} / {row.target_code || '—'}（based on {row.base_version || '—'}）</div>
          <div>决定：{decision === 'approve' ? '通过（approved）' : '驳回（rejected）'}</div>
          <div>说明：{note.trim() || '（空）'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            审核人不能是提交人（四眼要求，否则 403 CORRECTION_FOUR_EYES）。
          </div>
        </div>
      ),
      okText: '确认审核',
      cancelText: '取消',
      onOk: async () => {
        setBusy(true)
        try {
          await correctionApi.review(row.id, { decision, note: note.trim() })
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
      title={`审核纠错候选 #${row?.id ?? ''}`}
      width={600}
      onCancel={onClose}
      onOk={submit}
      okText="提交审核"
      cancelText="取消"
      confirmLoading={busy}
      destroyOnClose
    >
      <div data-testid="correction-review-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert
          type="info"
          showIcon
          message={`提交人：${row?.proposed_by || '—'}；只有 submitted 可以审核；通过后可发布。`}
        />
        <Radio.Group
          value={decision}
          onChange={(e) => setDecision(e.target.value)}
          options={[
            { value: 'approve', label: '通过（approve → approved）' },
            { value: 'reject', label: '驳回（reject → rejected）' },
          ]}
        />
        <Input.TextArea
          rows={3}
          aria-label="纠错审核 note"
          placeholder="审核说明（可选）"
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
        {err ? <Alert type="error" showIcon message={err} data-testid="correction-review-error" /> : null}
      </div>
    </Modal>
  )
}

function CorrectionPublishModal({
  open,
  row,
  onClose,
  onSaved,
}: {
  open: boolean
  row: CorrectionRow | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [summary, setSummary] = useState('')
  const [reason, setReason] = useState('')
  const [effective, setEffective] = useState('next_request')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!open) return
    setSummary('')
    setReason('')
    setEffective('next_request')
    setErr('')
    setBusy(false)
  }, [open, row])

  const submit = () => {
    if (!row) return
    setErr('')
    Modal.confirm({
      title: `确认发布纠错候选 #${row.id}？`,
      width: 600,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="corr-publish-confirm">
          <div>target：{row.target_type} / {row.target_code || '—'}</div>
          <div>生效：next_request / next_deploy 由所选值决定</div>
          <div style={{ color: '#b45309', fontSize: 12 }}>
            发布会创建 config_change 并真实合并版本、切换 cfg_release/cfg_active；请确认目标是 TEST 数据或测试时使用拦截。
          </div>
        </div>
      ),
      okText: '确认发布',
      cancelText: '取消',
      onOk: async () => {
        setBusy(true)
        try {
          await correctionApi.publish(row.id, {
            summary: summary.trim(),
            reason: reason.trim(),
            effective,
          })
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
      title={`发布纠错候选 #${row?.id ?? ''}`}
      width={620}
      onCancel={onClose}
      onOk={submit}
      okText="发布"
      cancelText="取消"
      confirmLoading={busy}
      destroyOnClose
    >
      <div data-testid="correction-publish-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert
          type="warning"
          showIcon
          message="发布将创建 config_change（draft→evaluated→approved→published），并真实合并目标版本/写 cfg 快照。"
        />
        <div>
          <Text strong>summary</Text>
          <Input
            aria-label="纠错发布 summary"
            value={summary}
            onChange={(e) => setSummary(e.target.value)}
            placeholder={`发布纠错候选 #${row?.id ?? ''}`}
          />
        </div>
        <div>
          <Text strong>reason</Text>
          <Input aria-label="纠错发布 reason" value={reason} onChange={(e) => setReason(e.target.value)} />
        </div>
        <div data-testid="corr-publish-effective">
          <Text strong>effective</Text>
          <Select
            style={{ width: 240, display: 'block' }}
            aria-label="纠错发布 effective"
            value={effective}
            onChange={setEffective}
            options={[
              { value: 'next_request', label: 'next_request（下次请求）' },
              { value: 'next_deploy', label: 'next_deploy（下次部署）' },
            ]}
          />
        </div>
        {err ? <Alert type="error" showIcon message={err} data-testid="correction-publish-error" /> : null}
      </div>
    </Modal>
  )
}

function CorrectionDetailModal({
  correctionId,
  onClose,
}: {
  correctionId: number | null
  onClose: () => void
}) {
  const [row, setRow] = useState<CorrectionRow | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  useEffect(() => {
    if (correctionId == null) return
    let alive = true
    setLoading(true)
    setError(null)
    setRow(null)
    correctionApi
      .get(correctionId)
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
  }, [correctionId])
  return (
    <Modal className="ui07-modal-fit"
      open={correctionId != null}
      title={`纠错候选详情 #${correctionId ?? ''}`}
      width={860}
      onCancel={onClose}
      footer={null}
      destroyOnClose
    >
      {loading ? (
        <PageState kind="loading" text="加载纠错候选…" />
      ) : error ? (
        <div data-testid="correction-detail-error">
          {error.status === 404 ? (
            <PageState kind="notfound" text="没有这条纠错候选" hint={error.msg} />
          ) : error.status === 403 ? (
            <PageState kind="forbidden" text="没有权限查看这条纠错候选" hint={error.msg} />
          ) : (
            <PageState kind="error" text="纠错候选没加载出来" hint={error.msg} />
          )}
        </div>
      ) : row ? (
        <div data-testid="correction-detail">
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
                  <Tag color={CORRECTION_STATUS_COLOR[row.status] || 'default'}>
                    {CORRECTION_STATUS_LABEL[row.status] || row.status}
                  </Tag>
                ),
              },
              { key: 'target', label: 'target', children: `${row.target_type} / ${row.target_code || '—'}` },
              { key: 'kind', label: 'kind', children: CORRECTION_KIND_LABEL[row.kind ?? ''] ?? (row.kind || '—') },
              { key: 'base', label: 'base_version', children: row.base_version || '—' },
              { key: 'proposed_by', label: 'proposed_by', children: row.proposed_by || '—' },
              { key: 'reviewed_by', label: 'reviewed_by', children: row.reviewed_by || '—' },
              { key: 'reviewed_at', label: 'reviewed_at', children: fmt(row.reviewed_at) },
              { key: 'review_note', label: 'review_note', children: row.review_note || '—' },
              { key: 'config_change', label: 'config_change_id', children: row.config_change_id ? `#${row.config_change_id}` : '—' },
              { key: 'release', label: 'merged_release_id', children: row.merged_release_id ? `#${row.merged_release_id}` : '—' },
              { key: 'hash', label: 'diff_hash', children: row.diff_hash || '—' },
              { key: 'created', label: 'created_at', children: fmt(row.created_at) },
              { key: 'updated', label: 'updated_at', children: fmt(row.updated_at) },
            ]}
          />
          <div style={{ marginTop: 10 }}>
            <Text strong>before_snapshot</Text>
            <pre style={preStyle}>{jsonText(row.before_snapshot)}</pre>
          </div>
          <div style={{ marginTop: 10 }}>
            <Text strong>after_snapshot</Text>
            <pre style={preStyle}>{jsonText(row.after_snapshot)}</pre>
          </div>
          <div style={{ marginTop: 10 }}>
            <Text strong>evidence</Text>
            <pre style={preStyle}>{jsonText(row.evidence)}</pre>
          </div>
          <div style={{ marginTop: 10 }}>
            <Text strong>publish_ref</Text>
            <pre style={preStyle}>{jsonText(row.publish_ref)}</pre>
          </div>
        </div>
      ) : null}
    </Modal>
  )
}

// ── 处理单关联评测题（FB-02）──────────────────────────────────────────

export function CaseEvalCasesPanel({ caseId }: { caseId: number }) {
  const { message } = App.useApp()
  const [rows, setRows] = useState<EvalCaseRow[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tick, setTick] = useState(0)
  const [addOpen, setAddOpen] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const r = await correctionApi.caseEvalCases(caseId)
      setRows(r.items || [])
    } catch (e: any) {
      setRows([])
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [caseId])
  useEffect(() => {
    void load()
  }, [load, tick])

  const approve = (r: EvalCaseRow) => {
    Modal.confirm({
      title: `确认通过评测题 #${r.id}？`,
      content: `题干：${(r.question || '').slice(0, 80)}；审核后状态 new → approved。`,
      okText: '确认通过',
      cancelText: '取消',
      onOk: async () => {
        try {
          await correctionApi.approveEvalCase(r.id)
          message.success('评测题已通过')
          setTick((t) => t + 1)
        } catch (e: any) {
          message.error(errText(e))
        }
      },
    })
  }

  const cols: ColumnsType<EvalCaseRow> = [
    { title: 'ID', dataIndex: 'id', width: 60, render: (v: number) => `#${v}` },
    { title: '题干', dataIndex: 'question', ellipsis: true, render: (v: string) => v || '—' },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (v: string) => (
        <Tag color={EVAL_CASE_STATUS_COLOR[v] || 'default'}>
          {EVAL_CASE_STATUS_LABEL[v] || v || '—'}
        </Tag>
      ),
    },
    { title: 'category', dataIndex: 'category', width: 100, render: (v: string) => v || '—' },
    { title: 'cls', dataIndex: 'cls', width: 80, render: (v: string) => v || '—' },
    { title: 'correction_id', dataIndex: 'correction_id', width: 100, render: (v: number) => (v ? `#${v}` : '—') },
    { title: '更新时间', dataIndex: 'updated_at', width: 140, render: (v: string) => fmt(v) },
    {
      title: '操作',
      width: 90,
      render: (_: unknown, r) =>
        r.status === 'new' ? (
          <Button size="small" data-testid="case-eval-approve" onClick={() => approve(r)}>
            通过
          </Button>
        ) : (
          <Text type="secondary">—</Text>
        ),
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = <PageState kind="forbidden" text="没有权限查看关联评测题" hint={error.msg} />
  } else if (error) {
    body = (
      <div data-testid="case-eval-error">
        <PageState kind="error" text="关联评测题没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="case-eval-empty">
        <PageState
          kind="empty"
          text="这条处理单还没有关联评测题"
          hint="有用户原话的反馈会自动沉淀评测题；也可以手工补建。"
        />
      </div>
    )
  } else {
    body = (
      <Table<EvalCaseRow>
        data-testid="case-eval-table"
        size="small"
        rowKey="id"
        loading={loading}
        columns={cols}
        dataSource={rows}
        pagination={false}
        scroll={{ x: 900 }}
      />
    )
  }

  return (
    <div data-testid="case-eval-cases" style={{ marginTop: 16 }}>
      <Space style={{ marginBottom: 8 }} wrap>
        <Text strong style={{ fontSize: 15 }}>
          关联评测题（{rows.length}）
        </Text>
        <Button size="small" data-testid="case-eval-create" onClick={() => setAddOpen(true)}>
          补建评测题
        </Button>
        <Button size="small" onClick={() => setTick((t) => t + 1)} loading={loading}>
          刷新
        </Button>
        <Text type="secondary" style={{ fontSize: 12 }}>
          审核通过后可在「评测」页入题集跑回归。
        </Text>
      </Space>
      {body}
      <CaseEvalCaseForm
        open={addOpen}
        caseId={caseId}
        onClose={() => setAddOpen(false)}
        onSaved={async () => {
          setAddOpen(false)
          message.success('评测题已建立')
          setTick((t) => t + 1)
        }}
      />
    </div>
  )
}

function CaseEvalCaseForm({
  open,
  caseId,
  onClose,
  onSaved,
}: {
  open: boolean
  caseId: number
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [question, setQuestion] = useState('')
  const [category, setCategory] = useState('data_query')
  const [expectJson, setExpectJson] = useState('{"judge":"human"}')
  const [contextJson, setContextJson] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    if (!open) return
    setQuestion('')
    setCategory('data_query')
    setExpectJson('{"judge":"human"}')
    setContextJson('')
    setErr('')
    setBusy(false)
  }, [open])

  const save = () => {
    const q = question.trim()
    if (!q) {
      setErr('题干不能为空')
      return
    }
    const exp = parseJson(expectJson, 'expect')
    if (exp.error) {
      setErr(exp.error)
      return
    }
    const ctx = parseJson(contextJson, 'context')
    if (ctx.error) {
      setErr(ctx.error)
      return
    }
    setErr('')
    const body: Record<string, any> = { question: q, category: category.trim() || 'data_query', expect: exp.value || {} }
    if (ctx.value) body.context = ctx.value
    Modal.confirm({
      title: '确认补建评测题？',
      content: `题干：${q.slice(0, 80)}；category：${body.category}`,
      okText: '确认补建',
      cancelText: '取消',
      onOk: async () => {
        setBusy(true)
        try {
          await correctionApi.addCaseEvalCase(caseId, body)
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
      title="补建评测题"
      width={640}
      onCancel={onClose}
      onOk={save}
      okText="保存"
      cancelText="取消"
      confirmLoading={busy}
      destroyOnClose
    >
      <div data-testid="case-eval-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert type="info" showIcon message="POST /cases/{id}/eval-cases；同一处理单不会重复建题，已有题会补全。" />
        <div>
          <Text strong>question</Text>
          <Input.TextArea
            rows={2}
            aria-label="关联评测题题干"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
          />
        </div>
        <div>
          <Text strong>category</Text>
          <Input
            style={{ width: 180 }}
            aria-label="关联评测题 category"
            value={category}
            onChange={(e) => setCategory(e.target.value)}
          />
        </div>
        <div>
          <Text strong>expect（JSON 对象）</Text>
          <Input.TextArea
            rows={3}
            aria-label="关联评测题 expect"
            value={expectJson}
            onChange={(e) => setExpectJson(e.target.value)}
          />
        </div>
        <div>
          <Text strong>context（JSON 对象，可选）</Text>
          <Input.TextArea
            rows={2}
            aria-label="关联评测题 context"
            value={contextJson}
            onChange={(e) => setContextJson(e.target.value)}
          />
        </div>
        {err ? <Alert type="error" showIcon message={err} data-testid="case-eval-form-error" /> : null}
      </div>
    </Modal>
  )
}

// ── 纠错审核标签页：先选处理单，再审核其纠错候选 ──────────────────────

export function CorrectionsTab() {
  const [cases, setCases] = useState<FeedbackCase[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [caseId, setCaseId] = useState<number | undefined>()

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const r = await feedbackAdminApi.list({ limit: 200, offset: 0 })
      setCases(r.items || [])
    } catch (e: any) {
      setCases([])
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [])
  useEffect(() => {
    void load()
  }, [load])

  const options = useMemo(
    () =>
      cases.map((c) => ({
        value: c.id,
        label: `#${c.id} ${c.title || c.detail || '（无标题）'} · ${c.status}`,
      })),
    [cases],
  )

  if (error?.status === 403) {
    return (
      <div data-testid="corrections-tab">
        <PageState
          kind="forbidden"
          text="没有权限查看纠错候选"
          hint="只有管理员或名下有处理单的数据责任人可以查看；请联系管理员。"
        />
      </div>
    )
  }
  return (
    <div data-testid="corrections-tab">
      <Card size="small" style={{ marginBottom: 12 }}>
        <Space wrap size={[10, 10]}>
          <Text strong>处理单</Text>
          <Select
            allowClear
            showSearch
            optionFilterProp="label"
            placeholder="选择处理单（或去处理队列打开详情）"
            style={{ width: 520 }}
            aria-label="选择处理单查看纠错候选"
            loading={loading}
            value={caseId}
            onChange={(v) => setCaseId(v)}
            options={options}
            notFoundContent={loading ? '加载中…' : '没有处理单'}
          />
          <Button onClick={() => void load()} loading={loading}>
            刷新
          </Button>
          <Text type="secondary" style={{ fontSize: 12 }}>
            先选处理单，再查看/提交/审核/发布它的纠错候选；处理队列的详情里也有同样的面板。
          </Text>
        </Space>
        {error ? (
          <Alert
            style={{ marginTop: 10 }}
            type="error"
            showIcon
            message={error.msg}
            action={
              <Button size="small" onClick={() => void load()}>
                重试
              </Button>
            }
          />
        ) : null}
      </Card>
      {caseId != null ? (
        <CorrectionsPanel caseId={caseId} />
      ) : (
        <div data-testid="corrections-tab-empty">
          <PageState
            kind="empty"
            text="先选择一个处理单"
            hint={cases.length === 0 && !loading ? '当前没有可处理的处理单。' : '选好后会列出该处理单的纠错候选。'}
          />
        </div>
      )}
    </div>
  )
}
