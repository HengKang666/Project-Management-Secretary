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
  Switch,
  Table,
  Tabs,
  Tag,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import Page from '../../components/ui/Page'
import PageState from '../../components/ui/PageState'
import { useAuth } from '../../store/auth'
import {
  POLICY_SUBJECT_LABEL,
  POLICY_SUBJECT_TYPES,
  TOOL_FUNCTION_CODES,
  TOOL_KINDS,
  TOOL_KIND_LABEL,
  TOOL_RISKS,
  TOOL_RISK_COLOR,
  TOOL_RISK_LABEL,
  TOOL_STATUSES,
  TOOL_STATUS_COLOR,
  TOOL_STATUS_LABEL,
  toolAdminApi,
  type PolicyInput,
  type ToolInput,
  type ToolPolicy,
  type ToolRow,
  type ToolTestResult,
} from '../../api/admin/tools'

const { Text } = Typography
const RISK_DERIVE: Record<string, { kind: string; need_confirm: boolean }> = {
  L0: { kind: 'read', need_confirm: false },
  L1: { kind: 'write', need_confirm: true },
  L2: { kind: 'write', need_confirm: true },
  L3: { kind: 'write', need_confirm: true },
}
const ACTION_ID_RE = /^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,4}$/

const fmt = (v?: string | null) => {
  if (!v) return '—'
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return v
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
const errText = (e: any) => e?.message || '请稍后再试'
const jsonText = (v: any) => {
  if (v === null || v === undefined) return '—'
  try {
    return JSON.stringify(v, null, 2)
  } catch {
    return String(v)
  }
}
const parseJson = (text: string, label: string, allowEmpty = false): { ok: boolean; value?: any; error?: string } => {
  const t = text.trim()
  if (!t) {
    if (allowEmpty) return { ok: true, value: null }
    return { ok: false, error: `${label} 不能为空` }
  }
  try {
    return { ok: true, value: JSON.parse(t) }
  } catch {
    return { ok: false, error: `${label} 不是合法 JSON` }
  }
}
const isObj = (v: any) => v !== null && typeof v === 'object' && !Array.isArray(v)

export default function Tools() {
  const navigate = useNavigate()
  return (
    <Page
      title="工具登记"
      extra={
        <Space>
          <Button onClick={() => navigate('/admin/rules')}>规则</Button>
          <Button onClick={() => navigate('/admin/metrics')}>指标口径</Button>
          <Button onClick={() => navigate('/admin/feedback')}>反馈队列</Button>
        </Space>
      }
    >
      <div data-testid="admin-tools">
        <ToolsTab />
      </div>
    </Page>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 工具列表
// ══════════════════════════════════════════════════════════════════════

function ToolsTab() {
  const { message } = App.useApp()
  const [rows, setRows] = useState<ToolRow[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [q, setQ] = useState('')
  const [kindFilter, setKindFilter] = useState('')
  const [riskFilter, setRiskFilter] = useState('')
  const [drawerId, setDrawerId] = useState<number | null>(null)
  const [drawerRefresh, setDrawerRefresh] = useState(0)
  const [formOpen, setFormOpen] = useState(false)
  const [formTool, setFormTool] = useState<ToolRow | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await toolAdminApi.list()
      setRows(r.items ?? [])
      setError(null)
    } catch (e: any) {
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const onChanged = useCallback(() => {
    void load()
    setDrawerRefresh((n) => n + 1)
  }, [load])

  const shown = useMemo(() => {
    const kw = q.trim().toLowerCase()
    return rows.filter((r) => {
      if (kindFilter && r.kind !== kindFilter) return false
      if (riskFilter && r.risk !== riskFilter) return false
      if (kw && !(`${r.action_id} ${r.title} ${r.function_code}`.toLowerCase().includes(kw))) return false
      return true
    })
  }, [rows, q, kindFilter, riskFilter])

  const cols: ColumnsType<ToolRow> = [
    {
      title: '工具（action_id / 标题）',
      dataIndex: 'action_id',
      width: 300,
      render: (v: string, r) => (
        <Space direction="vertical" size={0}>
          <Space size={4} wrap>
            <Text strong>{v}</Text>
            {r.builtin ? <Tag color="cyan">内置</Tag> : <Tag>自定义</Tag>}
          </Space>
          {r.title && (
            <Text type="secondary" style={{ fontSize: 12 }}>
              {r.title}
            </Text>
          )}
        </Space>
      ),
    },
    {
      title: '类型',
      dataIndex: 'kind',
      width: 80,
      render: (v: string) => <Tag color={v === 'read' ? 'blue' : 'orange'}>{TOOL_KIND_LABEL[v] ?? v}</Tag>,
    },
    {
      title: '风险',
      dataIndex: 'risk',
      width: 110,
      render: (v: string) => <Tag color={TOOL_RISK_COLOR[v] ?? 'default'}>{TOOL_RISK_LABEL[v] ?? v}</Tag>,
    },
    {
      title: '需确认',
      dataIndex: 'need_confirm',
      width: 80,
      render: (v: boolean) => (v ? <Tag color="orange">需确认</Tag> : <Tag>免确认</Tag>),
    },
    {
      title: '状态',
      key: 'status',
      width: 130,
      render: (_: unknown, r) => (
        <Space size={4} wrap>
          <Tag color={TOOL_STATUS_COLOR[r.status] ?? 'default'}>{TOOL_STATUS_LABEL[r.status] ?? r.status}</Tag>
          {r.enabled ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>}
        </Space>
      ),
    },
    { title: '版本', dataIndex: 'version_no', width: 70, render: (v: number) => `v${v}` },
    {
      title: '功能码',
      dataIndex: 'function_code',
      width: 190,
      render: (v: string) => (
        <Text code style={{ fontSize: 12 }}>
          {v || '—'}
        </Text>
      ),
    },
    {
      title: '策略',
      key: 'policies',
      width: 70,
      render: (_: unknown, r) => (r.policies ?? []).length,
    },
    {
      title: '操作',
      key: 'action',
      width: 90,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Button
          size="small"
          onClick={(e) => {
            e.stopPropagation()
            setDrawerId(r.id)
          }}
        >
          详情
        </Button>
      ),
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = (
      <div data-testid="tools-forbidden">
        <PageState kind="forbidden" text="没有权限访问工具登记" hint="需要功能码 office.admin.config；请联系管理员。" />
      </div>
    )
  } else if (error) {
    body = (
      <div data-testid="tools-error">
        <PageState kind="error" text="工具没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="tools-empty">
        <PageState
          kind="empty"
          text="还没有登记工具"
          hint="登记工具（默认 draft）→ 编辑声明 → 测试 → 发布后由注册表加载；内置工具由系统 seed。"
          extra={
            <Button
              type="primary"
              onClick={() => {
                setFormTool(null)
                setFormOpen(true)
              }}
            >
              新建工具
            </Button>
          }
        />
      </div>
    )
  } else if (!loading && shown.length === 0) {
    body = (
      <div data-testid="tools-filtered-empty">
        <PageState kind="empty" text="没有符合筛选条件的工具" />
      </div>
    )
  } else {
    body = (
      <Table<ToolRow>
        size="small"
        rowKey="id"
        loading={loading}
        columns={cols}
        dataSource={shown}
        scroll={{ x: 1200 }}
        pagination={false}
        onRow={(r) => ({ onClick: () => setDrawerId(r.id), style: { cursor: 'pointer' } })}
      />
    )
  }

  return (
    <>
      <Card size="small" style={{ marginBottom: 12 }} data-testid="tools-filters">
        <Space wrap size={[10, 10]}>
          <Input.Search
            allowClear
            placeholder="搜索 action_id / 标题 / 功能码"
            style={{ width: 280 }}
            value={q}
            aria-label="搜索工具"
            onChange={(e) => setQ(e.target.value)}
          />
          <Select
            allowClear
            placeholder="类型"
            style={{ width: 120 }}
            value={kindFilter || undefined}
            aria-label="按类型筛选工具"
            onChange={(v) => setKindFilter(v ?? '')}
            options={TOOL_KINDS.map((k) => ({ value: k, label: TOOL_KIND_LABEL[k] }))}
          />
          <Select
            allowClear
            placeholder="风险"
            style={{ width: 140 }}
            value={riskFilter || undefined}
            aria-label="按风险筛选工具"
            onChange={(v) => setRiskFilter(v ?? '')}
            options={TOOL_RISKS.map((r) => ({ value: r, label: TOOL_RISK_LABEL[r] }))}
          />
          <Button onClick={() => void load()} loading={loading}>
            刷新
          </Button>
          <Button
            type="primary"
            data-testid="tool-create"
            onClick={() => {
              setFormTool(null)
              setFormOpen(true)
            }}
          >
            新建工具
          </Button>
          <Text type="secondary" style={{ fontSize: 12 }}>
            共 {rows.length} 个工具，当前显示 {shown.length} 个（内置工具由系统 seed，本页按接口只读展示其声明）
          </Text>
        </Space>
      </Card>

      <Card size="small" title={`工具登记（${rows.length}）`}>
        {body}
      </Card>

      <ToolFormModal
        open={formOpen}
        tool={formTool}
        onClose={() => setFormOpen(false)}
        onSaved={async () => {
          setFormOpen(false)
          message.success('工具已保存')
          onChanged()
        }}
      />

      <ToolDrawer
        toolId={drawerId}
        refreshKey={drawerRefresh}
        onClose={() => setDrawerId(null)}
        onChanged={onChanged}
      />
    </>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 新建 / 编辑工具登记
// ══════════════════════════════════════════════════════════════════════

function ToolFormModal({
  open,
  tool,
  onClose,
  onSaved,
}: {
  open: boolean
  tool: ToolRow | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const { user } = useAuth()
  const isEdit = !!tool
  const [actionId, setActionId] = useState('')
  const [title, setTitle] = useState('')
  const [system, setSystem] = useState('suizhou')
  const [risk, setRisk] = useState('L0')
  const [httpText, setHttpText] = useState('{"method":"GET","path":"/api/ai/test/ui05f"}')
  const [paramsText, setParamsText] = useState('{"type":"object","properties":{}}')
  const [responseText, setResponseText] = useState('{}')
  const [reconcileText, setReconcileText] = useState('')
  const [timeoutS, setTimeoutS] = useState<number | null>(10)
  const [idempotency, setIdempotency] = useState('idempotency_key')
  const [permissionCode, setPermissionCode] = useState('search:query')
  const [functionCode, setFunctionCode] = useState('office.module.action')
  const [auditCode, setAuditCode] = useState('')
  const [objectType, setObjectType] = useState('')
  const [objectIdField, setObjectIdField] = useState('')
  const [readToolCode, setReadToolCode] = useState('')
  const [readParamsText, setReadParamsText] = useState('{}')
  const [undoToolCode, setUndoToolCode] = useState('')
  const [reversible, setReversible] = useState(false)
  const [secondConfirmText, setSecondConfirmText] = useState('{}')
  const [status, setStatus] = useState('draft')
  const [enabled, setEnabled] = useState(true)
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setErr('')
    if (tool) {
      setActionId(tool.action_id)
      setTitle(tool.title)
      setSystem(tool.system || 'suizhou')
      setRisk(tool.risk || 'L0')
      setHttpText(JSON.stringify(tool.http ?? {}, null, 2))
      setParamsText(JSON.stringify(tool.params_schema ?? {}, null, 2))
      setResponseText(JSON.stringify(tool.response_schema ?? {}, null, 2))
      setReconcileText(tool.reconcile ? JSON.stringify(tool.reconcile, null, 2) : '')
      setTimeoutS(tool.timeout_s ?? 10)
      setIdempotency(tool.idempotency || 'idempotency_key')
      setPermissionCode(tool.permission_code || '')
      setFunctionCode(tool.function_code || 'office.module.action')
      setAuditCode(tool.audit_code || '')
      setObjectType(tool.object_type || '')
      setObjectIdField(tool.object_id_field || '')
      setReadToolCode(tool.read_tool_code || '')
      setReadParamsText(JSON.stringify(tool.read_params ?? {}, null, 2))
      setUndoToolCode(tool.undo_tool_code || '')
      setReversible(!!tool.reversible)
      setSecondConfirmText(JSON.stringify(tool.second_confirm_rule ?? {}, null, 2))
      setStatus(tool.status || 'draft')
      setEnabled(!!tool.enabled)
    } else {
      setActionId('')
      setTitle('')
      setSystem('suizhou')
      setRisk('L0')
      setHttpText('{"method":"GET","path":"/api/ai/test/ui05f"}')
      setParamsText('{"type":"object","properties":{}}')
      setResponseText('{}')
      setReconcileText('')
      setTimeoutS(10)
      setIdempotency('idempotency_key')
      setPermissionCode('search:query')
      setFunctionCode('office.module.action')
      setAuditCode('')
      setObjectType('')
      setObjectIdField('')
      setReadToolCode('')
      setReadParamsText('{}')
      setUndoToolCode('')
      setReversible(false)
      setSecondConfirmText('{}')
      setStatus('draft')
      setEnabled(true)
    }
  }, [open, tool])

  const derived = RISK_DERIVE[risk] ?? RISK_DERIVE.L0

  const save = () => {
    setErr('')
    const aid = actionId.trim()
    if (!isEdit && !ACTION_ID_RE.test(aid)) {
      setErr('action_id 格式不合法：小写字母开头，点分 2~5 段（如 workorder.update、test.ui05f）')
      return
    }
    if (!title.trim()) {
      setErr('标题不能为空')
      return
    }
    const http = parseJson(httpText, 'http')
    const paramsSchema = parseJson(paramsText, 'params_schema')
    const responseSchema = parseJson(responseText, 'response_schema')
    if (!http.ok || !paramsSchema.ok || !responseSchema.ok) {
      setErr(http.error || paramsSchema.error || responseSchema.error || 'JSON 不合法')
      return
    }
    if (!isObj(http.value)) {
      setErr('http 必须是对象 {method, path}')
      return
    }
    if (!isObj(paramsSchema.value)) {
      setErr('params_schema 必须是 JSON 对象')
      return
    }
    if (!isObj(responseSchema.value)) {
      setErr('response_schema 必须是 JSON 对象')
      return
    }
    const reconcile = parseJson(reconcileText, 'reconcile', true)
    if (!reconcile.ok) {
      setErr(reconcile.error || 'reconcile 不合法')
      return
    }
    if (reconcile.value !== null && !isObj(reconcile.value)) {
      setErr('reconcile 必须是 JSON 对象或留空')
      return
    }
    const readParams = parseJson(readParamsText, 'read_params', true)
    if (!readParams.ok || (readParams.value !== null && !isObj(readParams.value))) {
      setErr(readParams.error || 'read_params 必须是 JSON 对象或留空')
      return
    }
    const secondRule = parseJson(secondConfirmText, 'second_confirm_rule', true)
    if (!secondRule.ok || (secondRule.value !== null && !isObj(secondRule.value))) {
      setErr(secondRule.error || 'second_confirm_rule 必须是 JSON 对象或留空')
      return
    }
    if (timeoutS === null || timeoutS === undefined || timeoutS <= 0) {
      setErr('timeout_s 必须大于 0')
      return
    }
    const body: ToolInput = {
      title: title.trim(),
      system: system.trim(),
      kind: derived.kind,
      risk,
      need_confirm: derived.need_confirm,
      http: http.value,
      params_schema: paramsSchema.value,
      response_schema: responseSchema.value,
      timeout_s: Number(timeoutS),
      idempotency: idempotency.trim(),
      permission_code: permissionCode.trim(),
      function_code: functionCode,
      audit_code: auditCode.trim(),
      reconcile: reconcile.value,
      object_type: objectType.trim(),
      object_id_field: objectIdField.trim(),
      read_tool_code: readToolCode.trim(),
      read_params: readParams.value ?? {},
      undo_tool_code: undoToolCode.trim(),
      reversible,
      second_confirm_rule: secondRule.value ?? {},
      status,
      enabled,
    }
    if (!isEdit) body.action_id = aid
    Modal.confirm({
      title: isEdit ? `确认保存工具 ${tool?.action_id}？` : '确认登记工具？',
      width: 620,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="tool-save-confirm">
          <div>action_id：{aid}</div>
          <div>标题：{body.title}</div>
          <div>风险 / 类型 / 需确认：{risk} / {TOOL_KIND_LABEL[derived.kind]} / {derived.need_confirm ? '是' : '否'}</div>
          <div>功能码：{functionCode} · 权限码：{body.permission_code}</div>
          <div>状态 / 启用：{TOOL_STATUS_LABEL[status] ?? status} / {enabled ? '启用' : '停用'}</div>
          <div>超时 / 幂等键：{body.timeout_s}s / {body.idempotency}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            action_id 与 builtin 不可修改；保存不会发布；发布/启用后 registry 才加载本工具。
          </div>
        </div>
      ),
      okText: '确认保存',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          if (isEdit && tool) {
            await toolAdminApi.update(tool.id, body)
          } else {
            await toolAdminApi.create(body)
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
      title={isEdit ? `编辑工具 ${tool?.action_id}` : '新建工具'}
      width={920}
      onCancel={onClose}
      onOk={save}
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="tool-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert
          type="info"
          showIcon
          message={
            isEdit
              ? 'action_id / builtin 只读；PATCH 可改其余字段。内置工具是示例环境基线，测试请用 TEST 前缀工具。'
              : 'action_id 仅创建时填写（小写点分段，如 test.ui05f）；登记后为 draft，发布/启用才会进入 registry。'
          }
        />
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 12 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>action_id（只读于编辑）</Text>
            <Input value={actionId} disabled={isEdit} aria-label="工具 action_id" placeholder="如 workorder.update" onChange={(e) => setActionId(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>标题（title）</Text>
            <Input value={title} aria-label="工具标题" onChange={(e) => setTitle(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>系统（system）</Text>
            <Input value={system} aria-label="工具系统" onChange={(e) => setSystem(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>风险级别（risk；kind / need_confirm 随之确定）</Text>
            <span data-testid="tool-form-risk">
              <Select
                style={{ width: '100%' }}
                value={risk}
                options={TOOL_RISKS.map((r) => ({ value: r, label: TOOL_RISK_LABEL[r] }))}
                onChange={(v) => setRisk(v)}
              />
            </span>
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>派生：kind / need_confirm</Text>
            <Space size={6}>
              <Tag color={derived.kind === 'read' ? 'blue' : 'orange'}>{TOOL_KIND_LABEL[derived.kind]}</Tag>
              {derived.need_confirm ? <Tag color="orange">需确认</Tag> : <Tag>免确认</Tag>}
            </Space>
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>状态</Text>
            <span data-testid="tool-form-status">
              <Select
                style={{ width: '100%' }}
                value={status}
                options={TOOL_STATUSES.map((s) => ({ value: s, label: TOOL_STATUS_LABEL[s] }))}
                onChange={(v) => setStatus(v)}
              />
            </span>
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>功能码（function_code）</Text>
            <span data-testid="tool-form-function">
              <Select
                style={{ width: '100%' }}
                showSearch
                optionFilterProp="label"
                value={functionCode}
                options={TOOL_FUNCTION_CODES.map((c) => ({ value: c, label: c }))}
                onChange={(v) => setFunctionCode(v)}
              />
            </span>
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>权限码（permission_code）</Text>
            <Input value={permissionCode} aria-label="工具权限码" onChange={(e) => setPermissionCode(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>审计码（audit_code；空=action.&lt;action_id&gt;）</Text>
            <Input value={auditCode} aria-label="工具审计码" onChange={(e) => setAuditCode(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>超时（timeout_s，秒）</Text>
            <InputNumber style={{ width: '100%' }} value={timeoutS} min={0.1} step={1} aria-label="工具超时秒数" onChange={(v) => setTimeoutS(v === null || v === undefined ? null : Number(v))} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>幂等键（idempotency）</Text>
            <Input value={idempotency} aria-label="工具幂等键" onChange={(e) => setIdempotency(e.target.value)} />
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, paddingTop: 18 }}>
            <Switch checked={enabled} onChange={setEnabled} aria-label="工具启用" />
            <Text>启用（enabled）</Text>
          </div>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 12 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>http（{'{method, path}'} JSON）</Text>
            <Input.TextArea
              value={httpText}
              aria-label="工具 http JSON"
              autoSize={{ minRows: 3, maxRows: 5 }}
              onChange={(e) => setHttpText(e.target.value)}
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>params_schema（JSON 对象）</Text>
            <Input.TextArea
              value={paramsText}
              aria-label="工具 params_schema JSON"
              autoSize={{ minRows: 3, maxRows: 5 }}
              onChange={(e) => setParamsText(e.target.value)}
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>response_schema（JSON 对象）</Text>
            <Input.TextArea
              value={responseText}
              aria-label="工具 response_schema JSON"
              autoSize={{ minRows: 3, maxRows: 5 }}
              onChange={(e) => setResponseText(e.target.value)}
            />
          </div>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 12 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>对象类型（object_type）</Text>
            <Input value={objectType} aria-label="工具对象类型" onChange={(e) => setObjectType(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>对象字段（object_id_field）</Text>
            <Input value={objectIdField} aria-label="工具对象字段" onChange={(e) => setObjectIdField(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>回读工具码（read_tool_code）</Text>
            <Input value={readToolCode} aria-label="工具回读工具码" onChange={(e) => setReadToolCode(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>撤回工具码（undo_tool_code）</Text>
            <Input value={undoToolCode} aria-label="工具撤回工具码" onChange={(e) => setUndoToolCode(e.target.value)} />
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, paddingTop: 18 }}>
            <Switch checked={reversible} onChange={setReversible} aria-label="工具可撤回" />
            <Text>可撤回（reversible）</Text>
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>reconcile（JSON 对象，留空=null）</Text>
            <Input value={reconcileText} aria-label="工具 reconcile JSON" placeholder="留空=null；如 {method,path}" onChange={(e) => setReconcileText(e.target.value)} />
          </div>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>read_params（JSON 对象，可选）</Text>
            <Input.TextArea
              value={readParamsText}
              aria-label="工具 read_params JSON"
              autoSize={{ minRows: 2, maxRows: 4 }}
              onChange={(e) => setReadParamsText(e.target.value)}
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>second_confirm_rule（JSON 对象，可选）</Text>
            <Input.TextArea
              value={secondConfirmText}
              aria-label="工具 second_confirm_rule JSON"
              autoSize={{ minRows: 2, maxRows: 4 }}
              placeholder='如 {"irreversible": true} 或 {"amount_field":"amount","amount_gt":10000}'
              onChange={(e) => setSecondConfirmText(e.target.value)}
            />
          </div>
        </div>

        {err && <Alert type="error" showIcon message={err} data-testid="tool-form-error" />}
      </div>
    </Modal>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 工具详情抽屉
// ══════════════════════════════════════════════════════════════════════

function ToolDrawer({
  toolId,
  refreshKey,
  onClose,
  onChanged,
}: {
  toolId: number | null
  refreshKey: number
  onClose: () => void
  onChanged: () => void
}) {
  const { message } = App.useApp()
  const [detail, setDetail] = useState<ToolRow | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tab, setTab] = useState('basic')
  const [opError, setOpError] = useState('')
  const [editOpen, setEditOpen] = useState(false)
  const [testOpen, setTestOpen] = useState(false)
  const [busy, setBusy] = useState('')

  const load = useCallback(async (id: number) => {
    setLoading(true)
    try {
      const r = await toolAdminApi.get(id)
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
    if (toolId == null) {
      setDetail(null)
      setError(null)
      setOpError('')
      setTab('basic')
      return
    }
    void load(toolId)
  }, [toolId, refreshKey, load])

  const reload = async () => {
    if (toolId != null) {
      await load(toolId)
      onChanged()
    }
  }

  const publish = () => {
    if (!detail) return
    setOpError('')
    Modal.confirm({
      title: `确认发布工具 ${detail.action_id}？`,
      width: 580,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="tool-publish-confirm">
          <div>发布会把状态置为 active、enabled=true、version_no+1，并重载工具注册表（registry）。</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            发布后该工具可被模型/动作调用；写工具仍需人确认与令牌。
          </div>
        </div>
      ),
      okText: '确认发布',
      cancelText: '取消',
      onOk: async () => {
        setBusy('publish')
        try {
          const r = await toolAdminApi.publish(detail.id)
          message.success(`已发布，版本 v${r.version_no}`)
          await reload()
        } catch (e: any) {
          const text = errText(e)
          setOpError(text)
          message.error(text)
        } finally {
          setBusy('')
        }
      },
    })
  }

  const toggle = () => {
    if (!detail) return
    const next = !detail.enabled
    setOpError('')
    Modal.confirm({
      title: `${next ? '确认启用' : '确认停用'}工具 ${detail.action_id}？`,
      width: 580,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="tool-toggle-confirm">
          {next
            ? '启用会把 enabled 置 1；若当前为 draft/testing/disabled，同时置为 active，并重载 registry。'
            : '停用会把 enabled 置 0，并重载 registry（工具不再参与调用）；不会删除登记与策略。'}
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>写工具仍受策略/令牌/二次确认约束。</div>
        </div>
      ),
      okText: next ? '确认启用' : '确认停用',
      cancelText: '取消',
      okButtonProps: next ? undefined : { danger: true },
      onOk: async () => {
        setBusy('toggle')
        try {
          const r = next ? await toolAdminApi.enable(detail.id) : await toolAdminApi.disable(detail.id)
          message.success(next ? '已启用并重载' : '已停用并重载')
          await reload()
          return r
        } catch (e: any) {
          const text = errText(e)
          setOpError(text)
          message.error(text)
        } finally {
          setBusy('')
        }
      },
    })
  }

  return (
    <>
      <Drawer
        open={toolId != null}
        width={1220}
        title={
          toolId == null ? '工具详情' : (
            <Space size={8} wrap>
              <span data-testid="tool-drawer-title">工具 #{toolId}</span>
              {detail && <Text code>{detail.action_id}</Text>}
              {detail && <Tag color={detail.kind === 'read' ? 'blue' : 'orange'}>{TOOL_KIND_LABEL[detail.kind] ?? detail.kind}</Tag>}
              {detail && <Tag color={TOOL_RISK_COLOR[detail.risk] ?? 'default'}>{TOOL_RISK_LABEL[detail.risk] ?? detail.risk}</Tag>}
              {detail && (
                <Tag color={TOOL_STATUS_COLOR[detail.status] ?? 'default'}>{TOOL_STATUS_LABEL[detail.status] ?? detail.status}</Tag>
              )}
              {detail?.builtin && <Tag color="cyan">内置</Tag>}
            </Space>
          )
        }
        extra={
          detail ? (
            <Space wrap>
              <Button size="small" data-testid="tool-edit" onClick={() => setEditOpen(true)}>
                编辑
              </Button>
              <Button size="small" data-testid="tool-test" onClick={() => setTestOpen(true)}>
                测试
              </Button>
              <Button size="small" type="primary" loading={busy === 'publish'} data-testid="tool-publish" onClick={publish}>
                发布
              </Button>
              <Button size="small" danger={detail.enabled} loading={busy === 'toggle'} data-testid="tool-toggle" onClick={toggle}>
                {detail.enabled ? '停用' : '启用'}
              </Button>
              <Button size="small" onClick={() => void load(detail.id)} loading={loading}>
                刷新
              </Button>
            </Space>
          ) : null
        }
        onClose={onClose}
        destroyOnClose
      >
        {loading && !detail ? (
          <PageState kind="loading" text="加载工具…" />
        ) : error ? (
          <div data-testid="tool-detail-error">
            {error.status === 404 ? (
              <PageState kind="notfound" text="没有这个工具" hint={error.msg} />
            ) : (
              <PageState kind="error" text="工具没加载出来" hint={error.msg} onRetry={() => toolId != null && void load(toolId)} />
            )}
          </div>
        ) : detail ? (
          <div data-testid="tool-detail">
            {opError && (
              <Alert type="error" showIcon message={opError} style={{ marginBottom: 10 }} data-testid="tool-op-error" closable onClose={() => setOpError('')} />
            )}
            <Tabs
              activeKey={tab}
              onChange={setTab}
              items={[
                {
                  key: 'basic',
                  label: '基本信息',
                  children: (
                    <Descriptions
                      size="small"
                      bordered
                      column={2}
                      items={[
                        { key: 'action_id', label: 'action_id', children: <Text code>{detail.action_id}</Text> },
                        { key: 'title', label: '标题', children: detail.title || '—' },
                        { key: 'system', label: 'system', children: detail.system || '—' },
                        { key: 'builtin', label: 'builtin', children: detail.builtin ? '是（内置）' : '否' },
                        { key: 'kind', label: 'kind', children: `${TOOL_KIND_LABEL[detail.kind] ?? detail.kind}（${detail.kind}）` },
                        { key: 'risk', label: 'risk', children: `${TOOL_RISK_LABEL[detail.risk] ?? detail.risk}（${detail.risk}）` },
                        { key: 'need_confirm', label: 'need_confirm', children: detail.need_confirm ? '是' : '否' },
                        {
                          key: 'status',
                          label: 'status / enabled',
                          children: `${TOOL_STATUS_LABEL[detail.status] ?? detail.status} / ${detail.enabled ? '启用' : '停用'}`,
                        },
                        { key: 'version', label: 'version_no', children: `v${detail.version_no}` },
                        { key: 'function_code', label: 'function_code', children: <Text code>{detail.function_code || '—'}</Text> },
                        { key: 'permission_code', label: 'permission_code', children: detail.permission_code || '—' },
                        { key: 'audit_code', label: 'audit_code', children: <Text code>{detail.audit_code || '—'}</Text> },
                        { key: 'timeout', label: 'timeout_s', children: `${detail.timeout_s} 秒` },
                        { key: 'idempotency', label: 'idempotency', children: detail.idempotency || '—' },
                        { key: 'owner', label: 'owner_login', children: detail.owner_login || '—' },
                        { key: 'created_by', label: 'created_by', children: detail.created_by || '—' },
                        { key: 'object_type', label: 'object_type', children: detail.object_type || '—' },
                        { key: 'object_id_field', label: 'object_id_field', children: detail.object_id_field || '—' },
                        { key: 'read_tool_code', label: 'read_tool_code', children: detail.read_tool_code || '—' },
                        { key: 'undo_tool_code', label: 'undo_tool_code', children: detail.undo_tool_code || '—' },
                        { key: 'reversible', label: 'reversible', children: detail.reversible ? '是' : '否' },
                        { key: 'second_confirm_rule', label: 'second_confirm_rule', children: <Text code style={{ fontSize: 12 }}>{JSON.stringify(detail.second_confirm_rule ?? {})}</Text> },
                        { key: 'http', label: 'http', span: 2, children: <pre style={{ margin: 0, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{jsonText(detail.http)}</pre> },
                        { key: 'params', label: 'params_schema', span: 2, children: <pre style={{ margin: 0, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{jsonText(detail.params_schema)}</pre> },
                        { key: 'response', label: 'response_schema', span: 2, children: <pre style={{ margin: 0, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{jsonText(detail.response_schema)}</pre> },
                        { key: 'reconcile', label: 'reconcile', span: 2, children: <pre style={{ margin: 0, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{jsonText(detail.reconcile)}</pre> },
                        { key: 'read_params', label: 'read_params', span: 2, children: <pre style={{ margin: 0, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{jsonText(detail.read_params)}</pre> },
                        { key: 'created', label: '创建时间', children: fmt(detail.created_at) },
                        { key: 'updated', label: '更新时间', children: fmt(detail.updated_at) },
                      ]}
                    />
                  ),
                },
                {
                  key: 'policies',
                  label: `策略（${(detail.policies ?? []).length}）`,
                  children: <PoliciesPane tool={detail} onChanged={reload} />,
                },
              ]}
            />
          </div>
        ) : null}
      </Drawer>

      <ToolFormModal
        open={editOpen}
        tool={detail}
        onClose={() => setEditOpen(false)}
        onSaved={async () => {
          setEditOpen(false)
          message.success('工具已保存')
          await reload()
        }}
      />

      {detail && <ToolTestModal tool={detail} open={testOpen} onClose={() => setTestOpen(false)} />}
    </>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 工具测试
// ══════════════════════════════════════════════════════════════════════

function ToolTestModal({ tool, open, onClose }: { tool: ToolRow; open: boolean; onClose: () => void }) {
  const [paramsText, setParamsText] = useState('{}')
  const [execute, setExecute] = useState(false)
  const [running, setRunning] = useState(false)
  const [result, setResult] = useState<ToolTestResult | null>(null)
  const [err, setErr] = useState('')

  useEffect(() => {
    if (!open) return
    setParamsText('{}')
    setExecute(false)
    setResult(null)
    setErr('')
  }, [open, tool.id])

  const run = async () => {
    setErr('')
    setResult(null)
    let params: any
    try {
      params = JSON.parse(paramsText || '{}')
      if (!isObj(params)) {
        setErr('params 必须是 JSON 对象')
        return
      }
    } catch {
      setErr('params 不是合法 JSON')
      return
    }
    setRunning(true)
    try {
      const r = await toolAdminApi.test(tool.id, { params, execute: tool.kind === 'read' ? execute : false })
      setResult(r)
    } catch (e: any) {
      setErr(errText(e))
    } finally {
      setRunning(false)
    }
  }

  return (
    <Modal className="ui07-modal-fit"
      open={open}
      title={`测试工具：${tool.action_id}`}
      width={720}
      footer={<Button onClick={onClose}>关闭</Button>}
      onCancel={onClose}
      destroyOnClose
    >
      <div data-testid="tool-test-modal" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert
          type="info"
          showIcon
          message={
            tool.kind === 'read'
              ? '只读工具：执行一次真实只读调用会使用当前登录态；未发布/未加载到 registry 时会返回错误。'
              : '写工具只做静态声明校验，不会发起业务调用（即使勾选 execute 也不会执行写）。'
          }
        />
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>参数 params（JSON 对象）</Text>
          <Input.TextArea
            value={paramsText}
            aria-label="测试参数 JSON"
            autoSize={{ minRows: 3, maxRows: 6 }}
            onChange={(e) => setParamsText(e.target.value)}
          />
        </div>
        <Space>
          <Switch
            checked={execute}
            disabled={tool.kind !== 'read'}
            aria-label="测试执行真实调用"
            onChange={setExecute}
          />
          <Text>
            execute（真实调用只读工具）{tool.kind !== 'read' ? ' — 写工具不可执行，仅静态校验' : ''}
          </Text>
          <Button type="primary" loading={running} data-testid="tool-test-run" onClick={() => void run()}>
            执行测试
          </Button>
        </Space>
        {err && <Alert type="error" showIcon message={err} data-testid="tool-test-http-error" />}
        {result && (
          <div data-testid="tool-test-result">
            {result.ok ? (
              <Alert type="success" showIcon message="校验通过" style={{ marginBottom: 8 }} />
            ) : (
              <Alert
                type="error"
                showIcon
                style={{ marginBottom: 8 }}
                message={result.called ? '真实调用失败' : '校验未通过'}
                description={result.message || result.error?.message || '没有返回原因'}
              />
            )}
            <Descriptions
              size="small"
              bordered
              column={2}
              items={[
                { key: 'action_id', label: 'action_id', children: <Text code>{result.action_id}</Text> },
                { key: 'ok', label: 'ok', children: result.ok ? 'true' : 'false' },
                { key: 'validated', label: 'validated', children: result.validated ? 'true' : 'false' },
                { key: 'called', label: 'called', children: result.called ? 'true' : 'false' },
                { key: 'message', label: 'message', span: 2, children: result.message || '—' },
                { key: 'error', label: 'error', span: 2, children: result.error ? `${result.error.code || 'ERROR'}：${result.error.message || ''}` : '—' },
              ]}
            />
            {result.result && (
              <div style={{ marginTop: 8 }}>
                <Text type="secondary" style={{ fontSize: 12 }}>执行结果（executor 返回）</Text>
                <pre style={{ margin: '4px 0 0', padding: '6px 8px', background: '#fafafa', border: '1px solid #f0f0f0', borderRadius: 6, fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all', maxHeight: 180, overflow: 'auto' }}>
                  {jsonText(result.result)}
                </pre>
              </div>
            )}
          </div>
        )}
      </div>
    </Modal>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 工具策略
// ══════════════════════════════════════════════════════════════════════

function PoliciesPane({ tool, onChanged }: { tool: ToolRow; onChanged: () => Promise<void> | void }) {
  const { message } = App.useApp()
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState<ToolPolicy | null>(null)
  const rows = tool.policies ?? []

  const cols: ColumnsType<ToolPolicy> = [
    { title: '#', dataIndex: 'id', width: 60 },
    {
      title: '主体',
      key: 'subject',
      width: 200,
      render: (_: unknown, r) => (
        <span>
          <Tag color="blue">{POLICY_SUBJECT_LABEL[r.subject_type] ?? r.subject_type}</Tag>
          <Text code>{r.subject_value || '—'}</Text>
        </span>
      ),
    },
    {
      title: '允许',
      dataIndex: 'allow',
      width: 80,
      render: (v: boolean) => (v ? <Tag color="green">允许</Tag> : <Tag color="red">拒绝</Tag>),
    },
    { title: 'max_batch', dataIndex: 'max_batch', width: 95 },
    {
      title: '二次确认',
      dataIndex: 'require_second_confirm',
      width: 90,
      render: (v: boolean) => (v ? <Tag color="orange">要求</Tag> : <Tag>不要求</Tag>),
    },
    {
      title: '限流 rate_limit',
      dataIndex: 'rate_limit',
      width: 150,
      render: (v: Record<string, any>) => <Text code style={{ fontSize: 12 }}>{JSON.stringify(v ?? {})}</Text>,
    },
    { title: '生效起', dataIndex: 'effective_from', width: 160, render: (v: string | null) => fmt(v) },
    { title: '生效止', dataIndex: 'effective_to', width: 160, render: (v: string | null) => fmt(v) },
    {
      title: '启用',
      dataIndex: 'enabled',
      width: 70,
      render: (v: number | boolean) => (v ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>),
    },
    { title: '更新人', dataIndex: 'updated_by', width: 90, render: (v?: string) => v || '—' },
    {
      title: '操作',
      key: 'action',
      width: 80,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Button
          size="small"
          data-testid={`policy-edit-${r.id}`}
          onClick={() => {
            setEditing(r)
            setFormOpen(true)
          }}
        >
          编辑
        </Button>
      ),
    },
  ]

  return (
    <div data-testid="tool-policies">
      <div style={{ marginBottom: 10, display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
        <Text type="secondary" style={{ fontSize: 12 }}>
          优先级 user &gt; role &gt; function &gt; all；同主体未结束的策略再次保存会更新；max_batch 1..20（硬上限 20）。
        </Text>
        <Button
          type="primary"
          data-testid="policy-create"
          onClick={() => {
            setEditing(null)
            setFormOpen(true)
          }}
        >
          新增策略
        </Button>
      </div>
      {rows.length === 0 ? (
        <PageState kind="empty" text="还没有策略" hint="登记工具时会自动补一条 all 允许策略；也可以新增角色/用户/功能码策略。" />
      ) : (
        <Table<ToolPolicy>
          size="small"
          rowKey="id"
          dataSource={rows}
          columns={cols}
          pagination={false}
          scroll={{ x: 1250 }}
        />
      )}
      <PolicyFormModal
        open={formOpen}
        toolId={tool.id}
        policy={editing}
        onClose={() => setFormOpen(false)}
        onSaved={async () => {
          setFormOpen(false)
          message.success('策略已保存')
          await onChanged()
        }}
      />
    </div>
  )
}

function PolicyFormModal({
  open,
  toolId,
  policy,
  onClose,
  onSaved,
}: {
  open: boolean
  toolId: number
  policy: ToolPolicy | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const isEdit = !!policy
  const [subjectType, setSubjectType] = useState('all')
  const [subjectValue, setSubjectValue] = useState('')
  const [allow, setAllow] = useState(true)
  const [maxBatch, setMaxBatch] = useState<number | null>(20)
  const [requireSecond, setRequireSecond] = useState(false)
  const [rateLimitText, setRateLimitText] = useState('{}')
  const [effectiveFrom, setEffectiveFrom] = useState('')
  const [effectiveTo, setEffectiveTo] = useState('')
  const [enabled, setEnabled] = useState(true)
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setErr('')
    if (policy) {
      setSubjectType(policy.subject_type || 'all')
      setSubjectValue(policy.subject_value || '')
      setAllow(!!policy.allow)
      setMaxBatch(policy.max_batch ?? 20)
      setRequireSecond(!!policy.require_second_confirm)
      setRateLimitText(JSON.stringify(policy.rate_limit ?? {}, null, 2))
      setEffectiveFrom(policy.effective_from || '')
      setEffectiveTo(policy.effective_to || '')
      setEnabled(!!policy.enabled)
    } else {
      setSubjectType('all')
      setSubjectValue('')
      setAllow(true)
      setMaxBatch(20)
      setRequireSecond(false)
      setRateLimitText('{}')
      setEffectiveFrom('')
      setEffectiveTo('')
      setEnabled(true)
    }
  }, [open, policy])

  const save = () => {
    setErr('')
    if (subjectType !== 'all' && !subjectValue.trim()) {
      setErr('非 all 策略必须填写 subject_value')
      return
    }
    if (subjectType === 'all' && subjectValue.trim()) {
      setErr('all 策略的 subject_value 必须为空')
      return
    }
    if (maxBatch === null || maxBatch === undefined || maxBatch < 1 || maxBatch > 20) {
      setErr('max_batch 只能是 1..20 的整数')
      return
    }
    const rl = parseJson(rateLimitText, 'rate_limit', true)
    if (!rl.ok || (rl.value !== null && !isObj(rl.value))) {
      setErr(rl.error || 'rate_limit 必须是 JSON 对象')
      return
    }
    const body: PolicyInput = {
      subject_type: subjectType,
      subject_value: subjectType === 'all' ? '' : subjectValue.trim(),
      allow,
      max_batch: Number(maxBatch),
      require_second_confirm: requireSecond,
      rate_limit: rl.value ?? {},
      effective_from: effectiveFrom.trim() || null,
      effective_to: effectiveTo.trim() || null,
      enabled,
    }
    Modal.confirm({
      title: isEdit ? `确认保存策略 #${policy?.id}？` : '确认新增策略？',
      width: 560,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="policy-save-confirm">
          <div>主体：{POLICY_SUBJECT_LABEL[subjectType] ?? subjectType} {body.subject_value || ''}</div>
          <div>允许：{allow ? '是' : '否'} · max_batch：{body.max_batch} · 二次确认：{requireSecond ? '要求' : '不要求'}</div>
          <div>限流：{JSON.stringify(body.rate_limit)}</div>
          <div>生效：{body.effective_from || '—'} ~ {body.effective_to || '—'}</div>
          <div>启用：{enabled ? '是' : '否'}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>策略保存后立即生效（按主体优先级匹配）。</div>
        </div>
      ),
      okText: '确认保存',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          if (isEdit && policy) await toolAdminApi.updatePolicy(toolId, policy.id, body)
          else await toolAdminApi.createPolicy(toolId, body)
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
      title={isEdit ? `编辑策略 #${policy?.id}` : '新增策略'}
      width={680}
      onCancel={onClose}
      onOk={save}
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="policy-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 12 }}>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>主体类型 subject_type</Text>
            <span data-testid="policy-subject-type">
              <Select
                style={{ width: '100%' }}
                value={subjectType}
                options={POLICY_SUBJECT_TYPES.map((s) => ({ value: s, label: POLICY_SUBJECT_LABEL[s] }))}
                onChange={(v) => setSubjectType(v)}
              />
            </span>
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>主体值 subject_value（all 留空）</Text>
            <Input
              value={subjectValue}
              disabled={subjectType === 'all'}
              aria-label="策略主体值"
              placeholder={subjectType === 'role' ? '角色码，如 user' : subjectType === 'user' ? '登录名' : subjectType === 'function' ? '功能码' : ''}
              onChange={(e) => setSubjectValue(e.target.value)}
            />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>最大批量 max_batch（1..20）</Text>
            <InputNumber
              style={{ width: '100%' }}
              value={maxBatch}
              min={1}
              max={20}
              aria-label="策略最大批量"
              onChange={(v) => setMaxBatch(v === null || v === undefined ? null : Number(v))}
            />
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, paddingTop: 18 }}>
            <Switch checked={allow} onChange={setAllow} aria-label="策略允许" />
            <Text>允许（allow）</Text>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, paddingTop: 18 }}>
            <Switch checked={requireSecond} onChange={setRequireSecond} aria-label="策略需二次确认" />
            <Text>要求二次确认</Text>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, paddingTop: 18 }}>
            <Switch checked={enabled} onChange={setEnabled} aria-label="策略启用" />
            <Text>启用</Text>
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>生效起 effective_from（ISO，可留空）</Text>
            <Input value={effectiveFrom} aria-label="策略生效起" placeholder="2026-12-23T00:00:00+08:00" onChange={(e) => setEffectiveFrom(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>生效止 effective_to（ISO，可留空）</Text>
            <Input value={effectiveTo} aria-label="策略生效止" placeholder="2026-12-31T00:00:00+08:00" onChange={(e) => setEffectiveTo(e.target.value)} />
          </div>
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>限流 rate_limit（JSON 对象）</Text>
            <Input value={rateLimitText} aria-label="策略限流 JSON" placeholder='{"count":10,"window_s":60}' onChange={(e) => setRateLimitText(e.target.value)} />
          </div>
        </div>
        {err && <Alert type="error" showIcon message={err} data-testid="policy-form-error" />}
      </div>
    </Modal>
  )
}
