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
  Switch,
  Table,
  Tag,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import Page from '../../components/ui/Page'
import PageState from '../../components/ui/PageState'
import {
  INTENT_CODE_LABEL,
  INTENT_CODES,
  INTENT_MODULE_LABEL,
  INTENT_MODULES,
  INTENT_SLOTS,
  intentRuleAdminApi,
  type IntentRuleInput,
  type IntentRulePatchInput,
  type IntentRuleRow,
} from '../../api/admin/intentRules'

const { Text } = Typography
const PAGE_SIZE = 20
const MODULE_BY_INTENT: Record<string, string> = {
  'data.query': 'data',
  'data.analysis': 'analysis',
  prescreen: 'prescreen',
  'alert.manage': 'alert',
  writing: 'writing',
  'action.write': 'action',
  'task.dispatch': 'task',
  'kb.ask': 'kb',
  'chat.smalltalk': 'chat',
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
const fmtKeywords = (list: any[]) =>
  (list || []).map((k: any) => (k?.weight === undefined ? String(k?.word ?? '') : `${k.word},${k.weight}`)).join('\n')
const fmtList = (list: any[]) => (list || []).join(', ')

function parseJsonObj(text: string, label: string): { value?: Record<string, any>; error?: string } {
  if (!text.trim()) return { value: {} }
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

export default function IntentRules() {
  const { message } = App.useApp()
  const [draft, setDraft] = useState<{ enabled?: string; module?: string; intent_code?: string; q: string }>({ q: '' })
  const [applied, setApplied] = useState<{ enabled?: string; module?: string; intent_code?: string; q: string }>({ q: '' })
  const [page, setPage] = useState(1)
  const [rows, setRows] = useState<IntentRuleRow[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tick, setTick] = useState(0)
  const [detailId, setDetailId] = useState<number | null>(null)
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState<IntentRuleRow | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const params: Record<string, any> = { limit: PAGE_SIZE, offset: (page - 1) * PAGE_SIZE }
      if (applied.enabled) params.enabled = applied.enabled === 'true'
      if (applied.module) params.module = applied.module
      if (applied.intent_code) params.intent_code = applied.intent_code
      if (applied.q.trim()) params.q = applied.q.trim()
      const r = await intentRuleAdminApi.list(params)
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
    setDraft({ q: '' })
    setApplied({ q: '' })
    setPage(1)
  }

  const remove = (r: IntentRuleRow) => {
    Modal.confirm({
      title: `确认删除意图路由 ${r.code}？`,
      width: 600,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="rule-delete-confirm">
          <div>{r.name || '—'} · {r.intent_code} / {r.module || '—'} · priority {r.priority}</div>
          <div style={{ color: '#b45309', fontSize: 12 }}>
            删除会立即发布 routes 域（生成不可变 cfg_release 并切 cfg_active）并写审计；硬删除不可恢复。只想停用请用「编辑」把 enabled 关掉。
          </div>
        </div>
      ),
      okText: '确认删除',
      cancelText: '取消',
      onOk: async () => {
        try {
          const res = await intentRuleAdminApi.remove(r.id)
          const batch = res?.release?.batch_id
          message.success(batch ? `已删除并发布 routes（batch ${batch}）` : '已删除并发布 routes')
          setTick((t) => t + 1)
        } catch (e: any) {
          message.error(errText(e))
        }
      },
    })
  }

  const cols: ColumnsType<IntentRuleRow> = [
    { title: 'ID', dataIndex: 'id', width: 64, render: (v: number) => `#${v}` },
    {
      title: 'code',
      dataIndex: 'code',
      width: 170,
      render: (v: string, r) => (
        <Space size={4}>
          <code>{v}</code>
          {r.updated_by === 'seed' ? <Tag>默认</Tag> : null}
        </Space>
      ),
    },
    { title: 'name', dataIndex: 'name', width: 150, render: (v: string) => v || '—' },
    { title: 'intent_code', dataIndex: 'intent_code', width: 140, render: (v: string) => v || '—' },
    { title: 'module', dataIndex: 'module', width: 90, render: (v: string) => v || '—' },
    { title: 'priority', dataIndex: 'priority', width: 80 },
    {
      title: 'enabled',
      dataIndex: 'enabled',
      width: 80,
      render: (v: boolean) => (v ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>),
    },
    { title: 'v', dataIndex: 'version_no', width: 50 },
    { title: 'updated_by', dataIndex: 'updated_by', width: 110, render: (v: string) => v || '—' },
    {
      title: 'keywords / examples',
      width: 130,
      render: (_: unknown, r) => `${(r.keywords || []).length} / ${(r.examples || []).length}`,
    },
    {
      title: 'required_slots',
      width: 140,
      ellipsis: true,
      render: (v: string[]) => (v && v.length ? v.join(', ') : '—'),
    },
    { title: '更新时间', dataIndex: 'updated_at', width: 140, render: (v: string) => fmt(v) },
    {
      title: '操作',
      width: 190,
      fixed: 'right',
      render: (_: unknown, r) => {
        const seed = r.updated_by === 'seed'
        return (
          <Space size={4} wrap>
            <Button size="small" data-testid="rule-detail" onClick={() => setDetailId(r.id)}>
              详情
            </Button>
            <Button
              size="small"
              data-testid="rule-edit"
              disabled={seed}
              title={seed ? '默认种子只读' : undefined}
              onClick={() => {
                setEditing(r)
                setFormOpen(true)
              }}
            >
              编辑
            </Button>
            <Button
              size="small"
              danger
              data-testid="rule-delete"
              disabled={seed}
              title={seed ? '默认种子只读' : undefined}
              onClick={() => remove(r)}
            >
              删除
            </Button>
          </Space>
        )
      },
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = (
      <div data-testid="intent-rules-forbidden">
        <PageState
          kind="forbidden"
          text="没有权限配置意图路由"
          hint="需要功能码 office.admin.config；请联系管理员。"
        />
      </div>
    )
  } else if (error) {
    body = (
      <div data-testid="intent-rules-error">
        <PageState kind="error" text="意图路由没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="intent-rules-empty">
        <PageState kind="empty" text="没有符合条件的意图路由" />
      </div>
    )
  } else {
    body = (
      <Table<IntentRuleRow>
        data-testid="ir-table"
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
    <Page title="意图路由">
      <div data-testid="intent-rules">
        <Alert
          style={{ marginBottom: 12 }}
          type="info"
          showIcon
          message="默认 10 条种子规则只读（updated_by=seed）。新建 / 编辑 / 删除后会立即发布 routes 域（生成不可变 cfg_release 并切 cfg_active）并写审计，意图路由实时生效；请用 TEST- 规则验证并在测试后清理。"
        />
        <Card size="small" style={{ marginBottom: 12 }} data-testid="ir-filters">
          <Space wrap size={[10, 10]}>
            <span data-testid="ir-filter-enabled">
              <Select
                allowClear
                placeholder="启用"
                style={{ width: 110 }}
                aria-label="按启用状态筛选意图路由"
                value={draft.enabled}
                onChange={(v) => setDraft({ ...draft, enabled: v })}
                options={[
                  { value: 'true', label: '启用' },
                  { value: 'false', label: '停用' },
                ]}
              />
            </span>
            <span data-testid="ir-filter-module">
              <Select
                allowClear
                placeholder="module"
                style={{ width: 140 }}
                aria-label="按 module 筛选意图路由"
                value={draft.module}
                onChange={(v) => setDraft({ ...draft, module: v })}
                options={INTENT_MODULES.map((m) => ({ value: m, label: INTENT_MODULE_LABEL[m] || m }))}
              />
            </span>
            <span data-testid="ir-filter-intent">
              <Select
                allowClear
                showSearch
                placeholder="intent_code"
                style={{ width: 210 }}
                aria-label="按 intent_code 筛选意图路由"
                value={draft.intent_code}
                onChange={(v) => setDraft({ ...draft, intent_code: v })}
                options={[...INTENT_CODES, 'followup'].map((c) => ({ value: c, label: INTENT_CODE_LABEL[c] || c }))}
              />
            </span>
            <Input
              allowClear
              placeholder="搜索 code / name / intent_code / 示例 / 关键词"
              style={{ width: 280 }}
              aria-label="搜索意图路由 q"
              value={draft.q}
              onChange={(e) => setDraft({ ...draft, q: e.target.value })}
              onPressEnter={query}
            />
            <Button type="primary" data-testid="ir-query" onClick={query} loading={loading}>
              查询
            </Button>
            <Button data-testid="ir-reset" onClick={reset}>
              重置
            </Button>
            <Button data-testid="ir-refresh" onClick={() => setTick((t) => t + 1)} loading={loading}>
              刷新
            </Button>
            <Button
              type="primary"
              data-testid="ir-create"
              onClick={() => {
                setEditing(null)
                setFormOpen(true)
              }}
            >
              新建规则
            </Button>
            <Text type="secondary" style={{ fontSize: 12 }}>
              共 {total} 条
            </Text>
          </Space>
        </Card>
        <Card size="small" title={`意图路由（office.intent_rule）`}>
          {body}
        </Card>

        <IntentRuleFormModal
          open={formOpen}
          row={editing}
          onClose={() => setFormOpen(false)}
          onSaved={async () => {
            setFormOpen(false)
            setTick((t) => t + 1)
          }}
        />
        <IntentRuleDrawer ruleId={detailId} onClose={() => setDetailId(null)} />
      </div>
    </Page>
  )
}

function IntentRuleFormModal({
  open,
  row,
  onClose,
  onSaved,
}: {
  open: boolean
  row: IntentRuleRow | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const isEdit = !!row
  const [code, setCode] = useState('')
  const [name, setName] = useState('')
  const [intentCode, setIntentCode] = useState('data.query')
  const [module, setModule] = useState('data')
  const [priority, setPriority] = useState<number | null>(100)
  const [enabled, setEnabled] = useState(true)
  const [examples, setExamples] = useState('')
  const [keywords, setKeywords] = useState('')
  const [slots, setSlots] = useState('')
  const [capabilities, setCapabilities] = useState('')
  const [slotSpec, setSlotSpec] = useState('{}')
  const [config, setConfig] = useState('{}')
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setErr('')
    setSaving(false)
    setCode(row?.code || '')
    setName(row?.name || '')
    setIntentCode(row?.intent_code || 'data.query')
    setModule(row?.module || 'data')
    setPriority(row?.priority ?? 100)
    setEnabled(row?.enabled !== false)
    setExamples(row ? (row.examples || []).join('\n') : '')
    setKeywords(row ? fmtKeywords(row.keywords || []) : '')
    setSlots(row ? (row.required_slots || []).join(', ') : '')
    setCapabilities(row ? (row.capabilities || []).join(', ') : '')
    setSlotSpec(row ? JSON.stringify(row.slot_spec || {}, null, 2) : '{}')
    setConfig(row ? JSON.stringify(row.config || {}, null, 2) : '{}')
  }, [open, row])

  const save = () => {
    const c = code.trim()
    if (!c) {
      setErr('code 不能为空')
      return
    }
    const ex = examples
      .split(/\n+/)
      .map((x) => x.trim())
      .filter(Boolean)
    const kws = keywords
      .split(/\n+/)
      .map((x) => x.trim())
      .filter(Boolean)
      .map((line) => {
        const parts = line.split(/[,，]/)
        const word = (parts[0] || '').trim()
        const weight = parts.length > 1 ? Number(parts[1].trim()) : 1
        return { word, weight }
      })
    const badKw = kws.find((k) => !k.word || !Number.isFinite(k.weight))
    if (badKw) {
      setErr('keywords 每行格式：词,权重（权重为数字；省略默认为 1）')
      return
    }
    const spec = parseJsonObj(slotSpec, 'slot_spec')
    if (spec.error) {
      setErr(spec.error)
      return
    }
    const cfg = parseJsonObj(config, 'config')
    if (cfg.error) {
      setErr(cfg.error)
      return
    }
    setErr('')
    const body: IntentRuleInput = {
      code: c,
      name: name.trim(),
      intent_code: intentCode,
      module,
      examples: ex,
      keywords: kws,
      required_slots: slots
        .split(/[,，\n]+/)
        .map((x) => x.trim())
        .filter(Boolean),
      slot_spec: spec.value || {},
      capabilities: capabilities
        .split(/[,，\n]+/)
        .map((x) => x.trim())
        .filter(Boolean),
      priority: priority ?? 100,
      enabled,
      config: cfg.value || {},
    }
    Modal.confirm({
      title: isEdit ? `确认保存意图路由 ${row?.code}？` : '确认新建意图路由？',
      width: 600,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="rule-save-confirm">
          <div>code：{body.code} · name：{body.name || '—'}</div>
          <div>intent_code / module：{body.intent_code} / {body.module}</div>
          <div>priority {body.priority} · enabled {body.enabled ? '是' : '否'} · examples {ex.length} · keywords {kws.length}</div>
          <div style={{ color: '#b45309', fontSize: 12 }}>
            保存后自动发布 routes 域：生成不可变 cfg_release 并切 cfg_active，意图路由实时生效（历史运行使用当时版本）。
          </div>
        </div>
      ),
      okText: isEdit ? '确认保存' : '确认新建',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          const res = isEdit && row
            ? await intentRuleAdminApi.update(row.id, body as IntentRulePatchInput)
            : await intentRuleAdminApi.create(body)
          const batch = res?.release?.batch_id
          const relErr = res?.release?.error
          if (relErr) {
            message.warning(`规则已保存，但 routes 发布失败：${relErr}`)
          } else {
            message.success(batch ? `已保存并发布 routes（batch ${batch}）` : '已保存并发布 routes')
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
      title={isEdit ? `编辑意图路由 ${row?.code}` : '新建意图路由'}
      width={820}
      onCancel={onClose}
      onOk={save}
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="ir-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert
          type="warning"
          showIcon
          message="保存即发布 routes：每次新建/编辑/删除都会生成一条 cfg_release 并切 cfg_active，routes 实时生效；请使用 TEST- 规则测试。"
        />
        <Space wrap size={[10, 10]}>
          <div>
            <Text strong>code</Text>
            <Input
              style={{ width: 200 }}
              aria-label="意图路由 code"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="例如 TEST-UI05I"
            />
          </div>
          <div>
            <Text strong>name</Text>
            <Input
              style={{ width: 180 }}
              aria-label="意图路由 name"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div data-testid="ir-form-intent">
            <Text strong>intent_code</Text>
            <Select
              style={{ width: 220, display: 'block' }}
              aria-label="意图路由 intent_code"
              value={intentCode}
              onChange={(v) => {
                setIntentCode(v)
                if (MODULE_BY_INTENT[v]) setModule(MODULE_BY_INTENT[v])
              }}
              options={INTENT_CODES.map((c) => ({ value: c, label: INTENT_CODE_LABEL[c] || c }))}
            />
          </div>
          <div data-testid="ir-form-module">
            <Text strong>module</Text>
            <Select
              style={{ width: 150, display: 'block' }}
              aria-label="意图路由 module"
              value={module}
              onChange={setModule}
              options={INTENT_MODULES.map((m) => ({ value: m, label: INTENT_MODULE_LABEL[m] || m }))}
            />
          </div>
          <div>
            <Text strong>priority</Text>
            <InputNumber
              style={{ width: 100 }}
              min={0}
              max={10000}
              aria-label="意图路由 priority"
              value={priority}
              onChange={(v) => setPriority(v == null ? null : Number(v))}
            />
          </div>
          <div>
            <Text strong>enabled</Text>
            <div>
              <Switch aria-label="意图路由 enabled" checked={enabled} onChange={setEnabled} />
            </div>
          </div>
        </Space>
        <div>
          <Text strong>examples（每行一条，≤50 条）</Text>
          <Input.TextArea
            rows={3}
            aria-label="意图路由 examples"
            value={examples}
            onChange={(e) => setExamples(e.target.value)}
            placeholder="例如：查一下三季度预算执行金额"
          />
        </div>
        <div>
          <Text strong>keywords（每行：词,权重；权重 0~100，省略默认 1）</Text>
          <Input.TextArea
            rows={3}
            aria-label="意图路由 keywords"
            value={keywords}
            onChange={(e) => setKeywords(e.target.value)}
            placeholder="预算,3"
          />
        </div>
        <Space wrap size={[10, 10]}>
          <div>
            <Text strong>required_slots（逗号分隔；可选：{INTENT_SLOTS.join(', ')}）</Text>
            <Input
              style={{ width: 520 }}
              aria-label="意图路由 required_slots"
              value={slots}
              onChange={(e) => setSlots(e.target.value)}
              placeholder="metric, time"
            />
          </div>
          <div>
            <Text strong>capabilities（逗号分隔）</Text>
            <Input
              style={{ width: 360 }}
              aria-label="意图路由 capabilities"
              value={capabilities}
              onChange={(e) => setCapabilities(e.target.value)}
            />
          </div>
        </Space>
        <div>
          <Text strong>slot_spec（JSON 对象）</Text>
          <Input.TextArea
            rows={3}
            aria-label="意图路由 slot_spec"
            value={slotSpec}
            onChange={(e) => setSlotSpec(e.target.value)}
            placeholder='{"action_map":{"工单":"workorder.update"}}'
          />
        </div>
        <div>
          <Text strong>config（JSON 对象）</Text>
          <Input.TextArea
            rows={2}
            aria-label="意图路由 config"
            value={config}
            onChange={(e) => setConfig(e.target.value)}
            placeholder='{"fallback":false,"followup":false,"ask_if_confidence_lt":0.5}'
          />
        </div>
        {err ? <Alert type="error" showIcon message={err} data-testid="ir-form-error" /> : null}
      </div>
    </Modal>
  )
}

function IntentRuleDrawer({ ruleId, onClose }: { ruleId: number | null; onClose: () => void }) {
  const [row, setRow] = useState<IntentRuleRow | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  useEffect(() => {
    if (ruleId == null) return
    let alive = true
    setLoading(true)
    setError(null)
    setRow(null)
    intentRuleAdminApi
      .get(ruleId)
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
  }, [ruleId])
  return (
    <Drawer
      open={ruleId != null}
      width={860}
      title={`意图路由详情 #${ruleId ?? ''}`}
      onClose={onClose}
      destroyOnClose
    >
      {loading ? (
        <PageState kind="loading" text="加载意图路由…" />
      ) : error ? (
        <div data-testid="ir-detail-error">
          {error.status === 404 ? (
            <PageState kind="notfound" text="没有这条意图路由" hint={error.msg} />
          ) : error.status === 403 ? (
            <PageState kind="forbidden" text="没有权限查看意图路由" hint={error.msg} />
          ) : (
            <PageState kind="error" text="意图路由没加载出来" hint={error.msg} />
          )}
        </div>
      ) : row ? (
        <div data-testid="ir-detail-drawer">
          <Descriptions
            size="small"
            column={2}
            bordered
            items={[
              { key: 'id', label: 'ID', children: `#${row.id}` },
              { key: 'code', label: 'code', children: row.code },
              { key: 'name', label: 'name', children: row.name || '—' },
              { key: 'intent', label: 'intent_code', children: row.intent_code || '—' },
              { key: 'module', label: 'module', children: row.module || '—' },
              { key: 'priority', label: 'priority', children: row.priority },
              { key: 'enabled', label: 'enabled', children: row.enabled ? '启用' : '停用' },
              { key: 'version', label: 'version_no', children: row.version_no },
              { key: 'updated_by', label: 'updated_by', children: row.updated_by || '—' },
              { key: 'slots', label: 'required_slots', children: fmtList(row.required_slots || []) || '—' },
              { key: 'caps', label: 'capabilities', children: fmtList(row.capabilities || []) || '—' },
              { key: 'created', label: 'created_at', children: fmt(row.created_at) },
              { key: 'updated', label: 'updated_at', children: fmt(row.updated_at) },
            ]}
          />
          <div style={{ marginTop: 10 }}>
            <Text strong>examples（{(row.examples || []).length}）</Text>
            <pre style={preStyle}>{jsonText(row.examples || [])}</pre>
          </div>
          <div style={{ marginTop: 10 }}>
            <Text strong>keywords（{(row.keywords || []).length}）</Text>
            <pre style={preStyle}>{jsonText(row.keywords || [])}</pre>
          </div>
          <div style={{ marginTop: 10 }}>
            <Text strong>slot_spec</Text>
            <pre style={preStyle}>{jsonText(row.slot_spec || {})}</pre>
          </div>
          <div style={{ marginTop: 10 }}>
            <Text strong>config</Text>
            <pre style={preStyle}>{jsonText(row.config || {})}</pre>
          </div>
        </div>
      ) : null}
    </Drawer>
  )
}
