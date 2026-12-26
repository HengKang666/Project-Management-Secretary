import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Checkbox,
  Drawer,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import Page from '../../components/ui/Page'
import PageState from '../../components/ui/PageState'
import {
  CUSTOM_OPS,
  DATA_SCOPE_KINDS,
  DATA_SUBJECT_TYPES,
  DOC_EFFECTS,
  DOC_SENSITIVE_LEVELS,
  DOC_SUBJECT_TYPES,
  MASK_RULES,
  VALUE_FROMS,
  permissionAdminApi,
  type DataPolicy,
  type DataPolicyInput,
  type DataPolicyQuery,
  type DocPolicy,
  type DocPolicyInput,
  type DocPolicyQuery,
  type FunctionGrant,
  type GrantInput,
  type ScopeExprItem,
} from '../../api/admin/permissions'

const { Text } = Typography

const fmt = (v?: string | null) => {
  if (!v) return '—'
  const d = new Date(v)
  if (Number.isNaN(d.getTime())) return v
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

const errText = (e: any) => e?.message || '请稍后再试'

function ForbiddenOrError({
  error,
  onRetry,
}: {
  error: { msg: string; status?: number } | null
  onRetry: () => void
}) {
  if (!error) return null
  if (error.status === 403) {
    return (
      <div data-testid="perm-forbidden">
        <PageState kind="forbidden" text="没有权限访问权限管理" hint="需要功能码 office.admin.config；请联系管理员。" />
      </div>
    )
  }
  return (
    <div data-testid="perm-error">
      <PageState kind="error" text="没加载出来" hint={error.msg} onRetry={onRetry} />
    </div>
  )
}

export default function Permissions() {
  const [tab, setTab] = useState('function')
  return (
    <Page title="权限">
      <div data-testid="admin-permissions">
        <Tabs
          activeKey={tab}
          onChange={setTab}
          items={[
            { key: 'function', label: '功能权限', children: <FunctionGrantsTab /> },
            { key: 'data', label: '数据权限', children: <DataPoliciesTab /> },
            { key: 'doc', label: '文档权限', children: <DocPoliciesTab /> },
          ]}
        />
      </div>
    </Page>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 1) 功能权限：角色 → 功能码矩阵（office.function_grant）
// ══════════════════════════════════════════════════════════════════════

function FunctionGrantsTab() {
  const { message } = App.useApp()
  const [codes, setCodes] = useState<string[]>([])
  const [rows, setRows] = useState<FunctionGrant[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [draft, setDraft] = useState<Record<string, boolean>>({})
  const [extraRoles, setExtraRoles] = useState<string[]>([])
  const [newRole, setNewRole] = useState('')
  const [roleFilter, setRoleFilter] = useState<string>('')
  const [codeFilter, setCodeFilter] = useState<string>('')
  const [saving, setSaving] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await permissionAdminApi.grants()
      setCodes(r.codes ?? [])
      setRows(r.items ?? [])
      setDraft({})
      setExtraRoles([])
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

  const serverMap = useMemo(() => {
    const m: Record<string, FunctionGrant> = {}
    for (const g of rows) m[`${g.role_code}::${g.function_code}`] = g
    return m
  }, [rows])

  const allRoles = useMemo(() => {
    const s = new Set<string>(rows.map((r) => r.role_code))
    extraRoles.forEach((r) => s.add(r))
    return [...s].sort()
  }, [rows, extraRoles])

  const shownRoles = roleFilter ? allRoles.filter((r) => r === roleFilter) : allRoles
  const shownCodes = codeFilter ? codes.filter((c) => c === codeFilter) : codes

  const allowedOf = (role: string, code: string) => {
    const k = `${role}::${code}`
    if (k in draft) return draft[k]
    return serverMap[k]?.allowed ?? false
  }

  const changes: GrantInput[] = useMemo(() => {
    const out: GrantInput[] = []
    for (const role of allRoles) {
      for (const code of codes) {
        const k = `${role}::${code}`
        const cur = k in draft ? draft[k] : serverMap[k]?.allowed ?? false
        const base = serverMap[k]?.allowed ?? false
        if (cur !== base) out.push({ role_code: role, function_code: code, allowed: cur })
      }
    }
    return out
  }, [allRoles, codes, draft, serverMap])

  const addRole = () => {
    const r = newRole.trim()
    if (!r) return
    if (allRoles.includes(r)) {
      message.info(`角色「${r}」已经在列表里`)
      return
    }
    setExtraRoles((prev) => [...prev, r])
    setNewRole('')
  }

  const save = () => {
    if (!changes.length) return
    Modal.confirm({
      title: `保存功能权限（${changes.length} 项变更）`,
      width: 560,
      content: (
        <div style={{ maxHeight: 280, overflow: 'auto' }} data-testid="grant-confirm-list">
          {changes.map((c) => (
            <div key={`${c.role_code}::${c.function_code}`} style={{ lineHeight: 1.9 }}>
              <Text code>{c.role_code}</Text> · {c.function_code} →{' '}
              <Tag color={c.allowed ? 'green' : 'default'}>{c.allowed ? '允许' : '禁止'}</Tag>
            </div>
          ))}
        </div>
      ),
      okText: '确认保存',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          const r = await permissionAdminApi.saveGrants(changes)
          message.success(`已保存 ${r.updated ?? changes.length} 项`)
          await load()
        } catch (e: any) {
          message.error(errText(e) === '请稍后再试' ? '保存失败，请稍后再试' : errText(e))
          throw e
        } finally {
          setSaving(false)
        }
      },
    })
  }

  if (error && (error.status === 403 || rows.length === 0)) {
    return <ForbiddenOrError error={error} onRetry={() => void load()} />
  }
  if (loading && rows.length === 0) {
    return <PageState kind="loading" text="正在加载功能权限…" />
  }

  const columns: ColumnsType<string> = [
    {
      title: '角色',
      dataIndex: 'role',
      fixed: 'left',
      width: 120,
      render: (_: unknown, role: string) => <Text code>{role}</Text>,
    },
    ...shownCodes.map((code) => ({
      title: (
        <Tooltip title={code}>
          <span style={{ fontSize: 12 }}>{code.replace('office.', '')}</span>
        </Tooltip>
      ),
      key: code,
      width: 96,
      align: 'center' as const,
      render: (_: unknown, role: string) => {
        const k = `${role}::${code}`
        const configured = !!serverMap[k]
        return (
          <Tooltip title={configured ? '已配置（勾选=允许）' : '未配置（未勾选时按后端继承规则判定）'}>
            <Checkbox
              checked={allowedOf(role, code)}
              aria-label={`${role} ${code}`}
              data-testid="grant-cell"
              data-role={role}
              data-code={code}
              onChange={(e) => setDraft((prev) => ({ ...prev, [k]: e.target.checked }))}
            />
          </Tooltip>
        )
      },
    })),
  ]

  return (
    <div data-testid="tab-function">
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
      <Card
        size="small"
        title={`角色 → 功能码（${allRoles.length} 个角色 / ${codes.length} 个功能码）`}
        extra={
          <Space>
            <Button onClick={() => void load()} loading={loading}>
              刷新
            </Button>
            <Button
              type="primary"
              data-testid="grant-save"
              disabled={!changes.length}
              loading={saving}
              onClick={save}
            >
              保存{changes.length ? `（${changes.length}）` : ''}
            </Button>
          </Space>
        }
      >
        <Space wrap style={{ marginBottom: 12 }}>
          <Select
            allowClear
            placeholder="按角色筛选"
            style={{ width: 160 }}
            value={roleFilter || undefined}
            onChange={(v) => setRoleFilter(v ?? '')}
            options={allRoles.map((r) => ({ value: r, label: r }))}
          />
          <Select
            allowClear
            placeholder="按功能码筛选"
            style={{ width: 260 }}
            value={codeFilter || undefined}
            onChange={(v) => setCodeFilter(v ?? '')}
            options={codes.map((c) => ({ value: c, label: c }))}
          />
          <Input
            placeholder="新增角色编码，如 sz"
            style={{ width: 180 }}
            value={newRole}
            onChange={(e) => setNewRole(e.target.value)}
            onPressEnter={addRole}
            aria-label="新增角色编码"
          />
          <Button onClick={addRole}>添加角色行</Button>
        </Space>
        {allRoles.length === 0 ? (
          <PageState kind="empty" text="还没有功能权限配置" />
        ) : (
          <Table<string>
            size="small"
            bordered
            rowKey={(r) => r}
            loading={loading}
            columns={columns}
            dataSource={shownRoles}
            pagination={false}
            scroll={{ x: Math.max(600, 120 + shownCodes.length * 96) }}
          />
        )}
        <div style={{ marginTop: 8 }} className="kb-hint">
          勾选 = 允许；改动需点「保存」并确认。同一角色的某个功能码若有显式行，任一角色命中禁止即拒（后端规则，页面不重算）。
        </div>
      </Card>
    </div>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 2) 数据权限（office.data_policy）
// ══════════════════════════════════════════════════════════════════════

type ExprRow = { field: string; op: string; value_from: string; value: string }
type MaskRow = { field: string; rule: string }

const splitValues = (raw: string): unknown[] => {
  const parts = raw
    .split(/[,，]/)
    .map((s) => s.trim())
    .filter(Boolean)
  return parts.map((p) => (/^-?\d+(\.\d+)?$/.test(p) ? Number(p) : p))
}

const exprToRow = (x: ScopeExprItem): ExprRow => ({
  field: x.field || '',
  op: x.op || '=',
  value_from: x.value_from || 'literal',
  value:
    x.value === undefined || x.value === null
      ? ''
      : Array.isArray(x.value)
        ? x.value.map((v) => String(v)).join(', ')
        : String(x.value),
})

const buildExprs = (rows: ExprRow[]): { ok: true; list: ScopeExprItem[] } | { ok: false; msg: string } => {
  const list: ScopeExprItem[] = []
  for (let i = 0; i < rows.length; i += 1) {
    const r = rows[i]
    const field = r.field.trim()
    if (!field) return { ok: false, msg: `第 ${i + 1} 条条件缺「字段」` }
    const item: ScopeExprItem = { field, op: r.op, value_from: r.value_from }
    if (r.value_from === 'literal' && r.op !== 'is_null') {
      if (!r.value.trim()) return { ok: false, msg: `第 ${i + 1} 条条件缺「值」` }
      if (r.op === 'in' || r.op === 'not_in') {
        const vals = splitValues(r.value)
        if (!vals.length) return { ok: false, msg: `第 ${i + 1} 条条件「in/not_in」至少填一个值` }
        item.value = vals
      } else if (r.op === 'between') {
        const vals = splitValues(r.value)
        if (vals.length !== 2) return { ok: false, msg: `第 ${i + 1} 条条件「between」要填两个值（逗号分开）` }
        item.value = vals
      } else {
        const one = splitValues(r.value)
        item.value = one.length === 1 ? one[0] : r.value.trim()
      }
    }
    list.push(item)
  }
  return { ok: true, list }
}

function DataPoliciesTab() {
  const { message } = App.useApp()
  const [items, setItems] = useState<DataPolicy[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [filters, setFilters] = useState<DataPolicyQuery>({})
  const [editing, setEditing] = useState<DataPolicy | null>(null)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [busyId, setBusyId] = useState<number | null>(null)

  const load = useCallback(async (q: DataPolicyQuery = {}) => {
    setLoading(true)
    try {
      const params: Record<string, unknown> = {}
      if (q.subject_type) params.subject_type = q.subject_type
      if (q.subject_value) params.subject_value = q.subject_value
      if (q.dataset_id != null) params.dataset_id = q.dataset_id
      if (q.metric_code) params.metric_code = q.metric_code
      if (q.scope_kind) params.scope_kind = q.scope_kind
      if (q.enabled !== undefined) params.enabled = q.enabled
      const r = await permissionAdminApi.dataPolicies(params as DataPolicyQuery)
      setItems(r.items ?? [])
      setError(null)
    } catch (e: any) {
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load({})
  }, [load])

  const toggle = (row: DataPolicy) => {
    const next = !(row.enabled === true || Number(row.enabled) === 1)
    Modal.confirm({
      title: next ? '启用这条数据权限策略？' : '停用这条数据权限策略？',
      content: `#${row.id} · ${row.subject_type}${row.subject_value ? '：' + row.subject_value : ''} · ${row.scope_kind}`,
      okText: next ? '启用' : '停用',
      cancelText: '取消',
      okButtonProps: { danger: !next },
      onOk: async () => {
        setBusyId(row.id)
        try {
          await permissionAdminApi.enableDataPolicy(row.id, next)
          message.success(next ? '已启用' : '已停用')
          await load(filters)
        } catch (e: any) {
          message.error(e?.status === 404 ? '没有这条数据权限策略' : errText(e))
          throw e
        } finally {
          setBusyId(null)
        }
      },
    })
  }

  if (error && error.status === 403) {
    return <ForbiddenOrError error={error} onRetry={() => void load(filters)} />
  }

  const columns: ColumnsType<DataPolicy> = [
    { title: 'ID', dataIndex: 'id', width: 64 },
    {
      title: '主体',
      key: 'subject',
      width: 150,
      render: (_: unknown, r) => (
        <span>
          <Tag>{r.subject_type}</Tag>
          {r.subject_type === 'all' ? '' : r.subject_value || '—'}
        </span>
      ),
    },
    {
      title: '数据集',
      dataIndex: 'dataset_id',
      width: 80,
      render: (v: number | null) => (v == null ? '—' : `#${v}`),
    },
    { title: '指标', dataIndex: 'metric_code', width: 110, render: (v: string | null) => v || '—' },
    {
      title: '范围',
      dataIndex: 'scope_kind',
      width: 170,
      render: (v: string, r) => (
        <span>
          <Tag color={v === 'all' ? 'green' : 'blue'}>{v}</Tag>
          {v === 'custom' && (r.scope_expr ?? []).length > 0 && (
            <Tooltip title={JSON.stringify(r.scope_expr)}>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {r.scope_expr.length} 条条件
              </Text>
            </Tooltip>
          )}
        </span>
      ),
    },
    {
      title: '脱敏',
      dataIndex: 'field_masks',
      width: 150,
      render: (v: Record<string, string>) => {
        const list = Object.entries(v ?? {})
        if (!list.length) return '—'
        return (
          <Tooltip title={list.map(([k, r]) => `${k} → ${r}`).join('\n')}>
            <span style={{ fontSize: 12 }}>
              {list.slice(0, 2).map(([k, r]) => `${k}:${r}`).join('；')}
              {list.length > 2 ? ` 等 ${list.length} 项` : ''}
            </span>
          </Tooltip>
        )
      },
    },
    { title: '行数上限', dataIndex: 'row_limit', width: 90 },
    {
      title: '状态',
      dataIndex: 'enabled',
      width: 110,
      render: (_: unknown, r) => {
        const on = r.enabled === true || Number(r.enabled) === 1
        return (
          <Space size={6}>
            <Switch
              size="small"
              checked={on}
              loading={busyId === r.id}
              aria-label={`启停数据权限策略 ${r.id}`}
              onChange={() => toggle(r)}
            />
            <Tag color={on ? 'green' : 'default'}>{on ? '启用' : '停用'}</Tag>
          </Space>
        )
      },
    },
    {
      title: '更新',
      key: 'updated',
      width: 150,
      render: (_: unknown, r) => (
        <span style={{ fontSize: 12 }}>
          {r.updated_by || '—'}
          <br />
          {fmt(r.updated_at)}
        </span>
      ),
    },
    {
      title: '操作',
      key: 'action',
      width: 80,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Button
          size="small"
          aria-label={`编辑数据权限策略 ${r.id}`}
          onClick={() => {
            setEditing(r)
            setDrawerOpen(true)
          }}
        >
          编辑
        </Button>
      ),
    },
  ]

  return (
    <div data-testid="tab-data">
      {error && (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message={error.msg}
          action={
            <Button size="small" onClick={() => void load(filters)}>
              重试
            </Button>
          }
        />
      )}
      <Card
        size="small"
        title={`数据权限策略（${items.length} 条）`}
        extra={
          <Space>
            <Button onClick={() => void load(filters)} loading={loading}>
              刷新
            </Button>
            <Button
              type="primary"
              data-testid="data-policy-add"
              onClick={() => {
                setEditing(null)
                setDrawerOpen(true)
              }}
            >
              新增数据权限
            </Button>
          </Space>
        }
      >
        <Space wrap style={{ marginBottom: 12 }}>
          <Select
            allowClear
            placeholder="主体类型"
            style={{ width: 120 }}
            value={filters.subject_type}
            onChange={(v) => setFilters((p) => ({ ...p, subject_type: v ?? undefined }))}
            options={DATA_SUBJECT_TYPES.map((t) => ({ value: t, label: t }))}
          />
          <Input
            placeholder="主体值"
            style={{ width: 130 }}
            value={filters.subject_value ?? ''}
            onChange={(e) => setFilters((p) => ({ ...p, subject_value: e.target.value || undefined }))}
          />
          <InputNumber
            placeholder="数据集 id"
            style={{ width: 110 }}
            min={1}
            value={filters.dataset_id ?? null}
            onChange={(v) => setFilters((p) => ({ ...p, dataset_id: v == null ? undefined : Number(v) }))}
          />
          <Input
            placeholder="指标编码"
            style={{ width: 130 }}
            value={filters.metric_code ?? ''}
            onChange={(e) => setFilters((p) => ({ ...p, metric_code: e.target.value || undefined }))}
          />
          <Select
            allowClear
            placeholder="范围类型"
            style={{ width: 130 }}
            value={filters.scope_kind}
            onChange={(v) => setFilters((p) => ({ ...p, scope_kind: v ?? undefined }))}
            options={DATA_SCOPE_KINDS.map((t) => ({ value: t, label: t }))}
          />
          <Select
            allowClear
            placeholder="状态"
            style={{ width: 100 }}
            value={filters.enabled === undefined ? undefined : String(filters.enabled)}
            onChange={(v) =>
              setFilters((p) => ({ ...p, enabled: v === undefined ? undefined : v === 'true' }))
            }
            options={[
              { value: 'true', label: '启用' },
              { value: 'false', label: '停用' },
            ]}
          />
          <Button type="primary" onClick={() => void load(filters)} loading={loading}>
            查询
          </Button>
          <Button
            onClick={() => {
              setFilters({})
              void load({})
            }}
          >
            重置
          </Button>
        </Space>
        {!loading && !error && items.length === 0 ? (
          <PageState
            kind="empty"
            text="还没有数据权限策略"
            extra={
              <Button
                type="primary"
                onClick={() => {
                  setEditing(null)
                  setDrawerOpen(true)
                }}
              >
                新增数据权限
              </Button>
            }
          />
        ) : (
          <Table<DataPolicy>
            size="small"
            rowKey="id"
            loading={loading}
            columns={columns}
            dataSource={items}
            pagination={false}
            scroll={{ x: 1150 }}
          />
        )}
      </Card>
      <DataPolicyDrawer
        open={drawerOpen}
        editing={editing}
        onClose={() => setDrawerOpen(false)}
        onSaved={async () => {
          setDrawerOpen(false)
          await load(filters)
        }}
      />
    </div>
  )
}

function DataPolicyDrawer({
  open,
  editing,
  onClose,
  onSaved,
}: {
  open: boolean
  editing: DataPolicy | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm()
  const [exprRows, setExprRows] = useState<ExprRow[]>([])
  const [maskRows, setMaskRows] = useState<MaskRow[]>([])
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)
  const subjectType = Form.useWatch('subject_type', form)
  const scopeKind = Form.useWatch('scope_kind', form)

  useEffect(() => {
    if (!open) return
    setErr('')
    if (editing) {
      form.setFieldsValue({
        subject_type: editing.subject_type,
        subject_value: editing.subject_value,
        dataset_id: editing.dataset_id ?? undefined,
        metric_code: editing.metric_code ?? undefined,
        scope_kind: editing.scope_kind,
        row_limit: editing.row_limit ?? 2000,
        enabled: editing.enabled === true || Number(editing.enabled) === 1,
      })
      setExprRows((editing.scope_expr ?? []).map(exprToRow))
      setMaskRows(
        Object.entries(editing.field_masks ?? {}).map(([field, rule]) => ({ field, rule: String(rule) }))
      )
    } else {
      form.resetFields()
      form.setFieldsValue({
        subject_type: 'all',
        subject_value: '',
        scope_kind: 'all',
        row_limit: 2000,
        enabled: true,
      })
      setExprRows([])
      setMaskRows([])
    }
  }, [open, editing, form])

  const buildBody = async (): Promise<DataPolicyInput> => {
    const v = await form.validateFields()
    const st = v.subject_type as string
    const sk = v.scope_kind as string
    let scope_expr: ScopeExprItem[] | null = null
    if (sk === 'custom') {
      const built = buildExprs(exprRows)
      if (!built.ok) throw new Error(built.msg)
      if (!built.list.length) throw new Error('custom 范围至少要配置一条条件')
      scope_expr = built.list
    }
    const masks: Record<string, string> = {}
    for (const m of maskRows) {
      if (!m.field.trim()) continue
      masks[m.field.trim()] = m.rule
    }
    return {
      subject_type: st,
      subject_value: st === 'all' ? '' : String(v.subject_value || '').trim(),
      dataset_id: v.dataset_id == null ? null : Number(v.dataset_id),
      metric_code: v.metric_code ? String(v.metric_code).trim() : null,
      scope_kind: sk,
      scope_expr,
      field_masks: masks,
      row_limit: v.row_limit == null ? 2000 : Number(v.row_limit),
      enabled: !!v.enabled,
    }
  }

  const submit = async () => {
    setErr('')
    let body: DataPolicyInput
    try {
      body = await buildBody()
    } catch (e: any) {
      if (e?.errorFields) return // 表单校验已在字段上提示
      setErr(e?.message || '请检查填写内容')
      return
    }
    Modal.confirm({
      title: editing ? `确认保存数据权限策略 #${editing.id}？` : '确认新增数据权限策略？',
      width: 520,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="data-policy-confirm">
          <div>主体：{body.subject_type}{body.subject_type === 'all' ? '' : ' / ' + body.subject_value}</div>
          <div>范围：{body.scope_kind} · 行数上限 {body.row_limit}</div>
          <div>数据集：{body.dataset_id == null ? '—' : '#' + body.dataset_id} · 指标：{body.metric_code || '—'}</div>
          <div>脱敏字段：{Object.keys(body.field_masks ?? {}).length} 个 · 条件：{(body.scope_expr ?? []).length} 条</div>
        </div>
      ),
      okText: '确认保存',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          if (editing) await permissionAdminApi.patchDataPolicy(editing.id, body)
          else await permissionAdminApi.createDataPolicy(body)
          message.success('已保存')
          await onSaved()
        } catch (e: any) {
          setErr(e?.message || '保存失败，请稍后再试')
          message.error(e?.message || '保存失败')
          throw e
        } finally {
          setSaving(false)
        }
      },
    })
  }

  return (
    <Drawer
      title={editing ? `编辑数据权限策略 #${editing.id}` : '新增数据权限策略'}
      width={620}
      open={open}
      onClose={onClose}
      destroyOnClose
      extra={
        <Space>
          <Button onClick={onClose}>取消</Button>
          <Button type="primary" loading={saving} onClick={() => void submit()} data-testid="data-policy-save">
            保存
          </Button>
        </Space>
      }
    >
      <Form form={form} layout="vertical" size="small">
        {err && <Alert type="error" showIcon message={err} style={{ marginBottom: 12 }} />}
        <Space size={12} style={{ display: 'flex' }}>
          <Form.Item name="subject_type" label="主体类型" rules={[{ required: true, message: '请选择主体类型' }]} style={{ flex: 1 }}>
            <Select options={DATA_SUBJECT_TYPES.map((t) => ({ value: t, label: t }))} />
          </Form.Item>
          <Form.Item
            name="subject_value"
            label="主体值"
            rules={[{ required: subjectType !== 'all', message: '该主体类型必须填主体值' }]}
            style={{ flex: 1 }}
          >
            <Input disabled={subjectType === 'all'} placeholder={subjectType === 'all' ? 'all 不需要填' : '登录名 / 角色码 / 部门 id'} />
          </Form.Item>
        </Space>
        <Space size={12} style={{ display: 'flex' }}>
          <Form.Item name="dataset_id" label="数据集 id（可空；后端校验存在）" style={{ flex: 1 }}>
            <InputNumber min={1} style={{ width: '100%' }} placeholder="office.ds_dataset.id" />
          </Form.Item>
          <Form.Item name="metric_code" label="指标编码（可空）" style={{ flex: 1 }}>
            <Input placeholder="metric_code" />
          </Form.Item>
        </Space>
        <Space size={12} style={{ display: 'flex' }}>
          <Form.Item name="scope_kind" label="范围类型" rules={[{ required: true, message: '请选择范围类型' }]} style={{ flex: 1 }}>
            <Select options={DATA_SCOPE_KINDS.map((t) => ({ value: t, label: t }))} />
          </Form.Item>
          <Form.Item name="row_limit" label="行数上限（1~5000）" style={{ flex: 1 }} rules={[{ required: true, message: '请填行数上限' }]}>
            <InputNumber min={1} max={5000} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="enabled" label="启用" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Space>

        {scopeKind === 'custom' && (
          <div style={{ marginBottom: 12 }}>
            <Text strong style={{ fontSize: 12 }}>
              custom 条件（scope_expr）
            </Text>
            {exprRows.map((row, i) => (
              <Space key={i} size={4} style={{ display: 'flex', marginTop: 6 }} wrap>
                <Input
                  size="small"
                  style={{ width: 130 }}
                  placeholder="字段"
                  value={row.field}
                  aria-label={`条件${i + 1}字段`}
                  onChange={(e) =>
                    setExprRows((prev) => prev.map((r, j) => (j === i ? { ...r, field: e.target.value } : r)))
                  }
                />
                <Select
                  size="small"
                  style={{ width: 90 }}
                  value={row.op}
                  onChange={(v) => setExprRows((prev) => prev.map((r, j) => (j === i ? { ...r, op: v } : r)))}
                  options={CUSTOM_OPS.map((o) => ({ value: o, label: o }))}
                />
                <Select
                  size="small"
                  style={{ width: 150 }}
                  value={row.value_from}
                  onChange={(v) =>
                    setExprRows((prev) => prev.map((r, j) => (j === i ? { ...r, value_from: v } : r)))
                  }
                  options={VALUE_FROMS.map((o) => ({ value: o, label: o }))}
                />
                <Input
                  size="small"
                  style={{ width: 150 }}
                  placeholder={
                    row.op === 'is_null'
                      ? '不需要值'
                      : row.op === 'between'
                        ? '两个值，逗号分开'
                        : row.op === 'in' || row.op === 'not_in'
                          ? '多个值，逗号分开'
                          : '值'
                  }
                  disabled={row.op === 'is_null' || row.value_from !== 'literal'}
                  value={row.value}
                  aria-label={`条件${i + 1}值`}
                  onChange={(e) =>
                    setExprRows((prev) => prev.map((r, j) => (j === i ? { ...r, value: e.target.value } : r)))
                  }
                />
                <Button
                  size="small"
                  danger
                  type="text"
                  onClick={() => setExprRows((prev) => prev.filter((_, j) => j !== i))}
                >
                  删除条件
                </Button>
              </Space>
            ))}
            <Button
              size="small"
              style={{ marginTop: 6 }}
              onClick={() => setExprRows((prev) => [...prev, { field: '', op: '=', value_from: 'literal', value: '' }])}
            >
              添加条件
            </Button>
          </div>
        )}

        <div style={{ marginBottom: 12 }}>
          <Text strong style={{ fontSize: 12 }}>
            字段脱敏（field_masks）
          </Text>
          {maskRows.map((row, i) => (
            <Space key={i} size={4} style={{ display: 'flex', marginTop: 6 }}>
              <Input
                size="small"
                style={{ width: 180 }}
                placeholder="字段名"
                value={row.field}
                aria-label={`脱敏字段${i + 1}`}
                onChange={(e) =>
                  setMaskRows((prev) => prev.map((r, j) => (j === i ? { ...r, field: e.target.value } : r)))
                }
              />
              <Select
                size="small"
                style={{ width: 140 }}
                value={row.rule}
                onChange={(v) => setMaskRows((prev) => prev.map((r, j) => (j === i ? { ...r, rule: v } : r)))}
                options={MASK_RULES.map((r) => ({ value: r, label: r }))}
              />
              <Button size="small" danger type="text" onClick={() => setMaskRows((prev) => prev.filter((_, j) => j !== i))}>
                删除
              </Button>
            </Space>
          ))}
          <Button size="small" style={{ marginTop: 6 }} onClick={() => setMaskRows((prev) => [...prev, { field: '', rule: 'mask_middle' }])}>
            添加脱敏字段
          </Button>
        </div>
        <Text type="secondary" style={{ fontSize: 12 }}>
          范围 self 后端不支持（业务表无本人范围）；保存前会再确认一次。数据按后端生效，页面只做配置。
        </Text>
      </Form>
    </Drawer>
  )
}

// ══════════════════════════════════════════════════════════════════════
// 3) 文档权限（office.doc_policy）
// ══════════════════════════════════════════════════════════════════════

function DocPoliciesTab() {
  const { message } = App.useApp()
  const [items, setItems] = useState<DocPolicy[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [filters, setFilters] = useState<DocPolicyQuery>({})
  const [editing, setEditing] = useState<DocPolicy | null>(null)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [busyId, setBusyId] = useState<number | null>(null)

  const load = useCallback(async (q: DocPolicyQuery = {}) => {
    setLoading(true)
    try {
      const params: Record<string, unknown> = {}
      if (q.doc_id != null) params.doc_id = q.doc_id
      if (q.kb_id != null) params.kb_id = q.kb_id
      if (q.subject_type) params.subject_type = q.subject_type
      if (q.subject_value) params.subject_value = q.subject_value
      if (q.effect) params.effect = q.effect
      if (q.enabled !== undefined) params.enabled = q.enabled
      const r = await permissionAdminApi.docPolicies(params as DocPolicyQuery)
      setItems(r.items ?? [])
      setError(null)
    } catch (e: any) {
      setError({ msg: errText(e), status: e?.status })
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load({})
  }, [load])

  const toggle = (row: DocPolicy) => {
    const next = !(row.enabled === true || Number(row.enabled) === 1)
    Modal.confirm({
      title: next ? '启用这条文档权限规则？' : '停用这条文档权限规则？',
      content: `#${row.id} · ${row.subject_type}：${row.subject_value} · ${row.effect} · ${row.doc_id != null ? 'doc#' + row.doc_id : 'kb#' + row.kb_id}`,
      okText: next ? '启用' : '停用',
      cancelText: '取消',
      okButtonProps: { danger: !next },
      onOk: async () => {
        setBusyId(row.id)
        try {
          await permissionAdminApi.enableDocPolicy(row.id, next)
          message.success(next ? '已启用' : '已停用')
          await load(filters)
        } catch (e: any) {
          message.error(e?.status === 404 ? '没有这条文档权限规则' : errText(e))
          throw e
        } finally {
          setBusyId(null)
        }
      },
    })
  }

  if (error && error.status === 403) {
    return <ForbiddenOrError error={error} onRetry={() => void load(filters)} />
  }

  const columns: ColumnsType<DocPolicy> = [
    { title: 'ID', dataIndex: 'id', width: 64 },
    {
      title: '目标',
      key: 'target',
      width: 120,
      render: (_: unknown, r) => (
        <span>
          {r.doc_id != null && <Tag color="blue">doc #{r.doc_id}</Tag>}
          {r.kb_id != null && <Tag color="purple">kb #{r.kb_id}</Tag>}
        </span>
      ),
    },
    {
      title: '主体',
      key: 'subject',
      width: 150,
      render: (_: unknown, r) => (
        <span>
          <Tag>{r.subject_type}</Tag>
          {r.subject_value}
        </span>
      ),
    },
    {
      title: '效果',
      dataIndex: 'effect',
      width: 90,
      render: (v: string) => <Tag color={v === 'deny' ? 'red' : 'green'}>{v === 'deny' ? 'deny（禁止）' : 'allow（放行）'}</Tag>,
    },
    { title: '敏感级别', dataIndex: 'sensitive_level', width: 100 },
    {
      title: '状态',
      dataIndex: 'enabled',
      width: 120,
      render: (_: unknown, r) => {
        const on = r.enabled === true || Number(r.enabled) === 1
        return (
          <Space size={6}>
            <Switch
              size="small"
              checked={on}
              loading={busyId === r.id}
              aria-label={`启停文档权限规则 ${r.id}`}
              onChange={() => toggle(r)}
            />
            <Tag color={on ? 'green' : 'default'}>{on ? '启用' : '停用'}</Tag>
          </Space>
        )
      },
    },
    {
      title: '更新',
      key: 'updated',
      width: 150,
      render: (_: unknown, r) => (
        <span style={{ fontSize: 12 }}>
          {r.updated_by || '—'}
          <br />
          {fmt(r.updated_at)}
        </span>
      ),
    },
    {
      title: '操作',
      key: 'action',
      width: 80,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Button
          size="small"
          aria-label={`编辑文档权限规则 ${r.id}`}
          onClick={() => {
            setEditing(r)
            setDrawerOpen(true)
          }}
        >
          编辑
        </Button>
      ),
    },
  ]

  return (
    <div data-testid="tab-doc">
      {error && (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message={error.msg}
          action={
            <Button size="small" onClick={() => void load(filters)}>
              重试
            </Button>
          }
        />
      )}
      <Card
        size="small"
        title={`文档权限规则（${items.length} 条）`}
        extra={
          <Space>
            <Button onClick={() => void load(filters)} loading={loading}>
              刷新
            </Button>
            <Button
              type="primary"
              data-testid="doc-policy-add"
              onClick={() => {
                setEditing(null)
                setDrawerOpen(true)
              }}
            >
              新增文档规则
            </Button>
          </Space>
        }
      >
        <Space wrap style={{ marginBottom: 12 }}>
          <InputNumber
            placeholder="doc_id"
            style={{ width: 110 }}
            value={filters.doc_id ?? null}
            onChange={(v) => setFilters((p) => ({ ...p, doc_id: v == null ? undefined : Number(v) }))}
          />
          <InputNumber
            placeholder="kb_id"
            style={{ width: 110 }}
            value={filters.kb_id ?? null}
            onChange={(v) => setFilters((p) => ({ ...p, kb_id: v == null ? undefined : Number(v) }))}
          />
          <Select
            allowClear
            placeholder="主体类型"
            style={{ width: 110 }}
            value={filters.subject_type}
            onChange={(v) => setFilters((p) => ({ ...p, subject_type: v ?? undefined }))}
            options={DOC_SUBJECT_TYPES.map((t) => ({ value: t, label: t }))}
          />
          <Input
            placeholder="主体值"
            style={{ width: 130 }}
            value={filters.subject_value ?? ''}
            onChange={(e) => setFilters((p) => ({ ...p, subject_value: e.target.value || undefined }))}
          />
          <Select
            allowClear
            placeholder="效果"
            style={{ width: 110 }}
            value={filters.effect}
            onChange={(v) => setFilters((p) => ({ ...p, effect: v ?? undefined }))}
            options={DOC_EFFECTS.map((t) => ({ value: t, label: t }))}
          />
          <Select
            allowClear
            placeholder="状态"
            style={{ width: 100 }}
            value={filters.enabled === undefined ? undefined : String(filters.enabled)}
            onChange={(v) => setFilters((p) => ({ ...p, enabled: v === undefined ? undefined : v === 'true' }))}
            options={[
              { value: 'true', label: '启用' },
              { value: 'false', label: '停用' },
            ]}
          />
          <Button type="primary" onClick={() => void load(filters)} loading={loading}>
            查询
          </Button>
          <Button
            onClick={() => {
              setFilters({})
              void load({})
            }}
          >
            重置
          </Button>
        </Space>
        {!loading && !error && items.length === 0 ? (
          <PageState
            kind="empty"
            text="还没有文档权限规则"
            extra={
              <Button
                type="primary"
                onClick={() => {
                  setEditing(null)
                  setDrawerOpen(true)
                }}
              >
                新增文档规则
              </Button>
            }
          />
        ) : (
          <Table<DocPolicy>
            size="small"
            rowKey="id"
            loading={loading}
            columns={columns}
            dataSource={items}
            pagination={false}
            scroll={{ x: 980 }}
          />
        )}
      </Card>
      <DocPolicyDrawer
        open={drawerOpen}
        editing={editing}
        onClose={() => setDrawerOpen(false)}
        onSaved={async () => {
          setDrawerOpen(false)
          await load(filters)
        }}
      />
    </div>
  )
}

function DocPolicyDrawer({
  open,
  editing,
  onClose,
  onSaved,
}: {
  open: boolean
  editing: DocPolicy | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [form] = Form.useForm()
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setErr('')
    if (editing) {
      form.setFieldsValue({
        doc_id: editing.doc_id ?? undefined,
        kb_id: editing.kb_id ?? undefined,
        subject_type: editing.subject_type,
        subject_value: editing.subject_value,
        effect: editing.effect,
        sensitive_level: editing.sensitive_level,
        enabled: editing.enabled === true || Number(editing.enabled) === 1,
      })
    } else {
      form.resetFields()
      form.setFieldsValue({ subject_type: 'role', effect: 'allow', sensitive_level: 'none', enabled: true })
    }
  }, [open, editing, form])

  const submit = async () => {
    setErr('')
    let v: any
    try {
      v = await form.validateFields()
    } catch {
      return
    }
    const docId = v.doc_id == null ? null : Number(v.doc_id)
    const kbId = v.kb_id == null ? null : Number(v.kb_id)
    if (docId == null && kbId == null) {
      setErr('doc_id 与 kb_id 至少填一个')
      return
    }
    const body: DocPolicyInput = {
      doc_id: docId,
      kb_id: kbId,
      subject_type: v.subject_type,
      subject_value: String(v.subject_value || '').trim(),
      effect: v.effect,
      sensitive_level: v.sensitive_level,
      enabled: !!v.enabled,
    }
    Modal.confirm({
      title: editing ? `确认保存文档权限规则 #${editing.id}？` : '确认新增文档权限规则？',
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="doc-policy-confirm">
          <div>目标：{docId != null ? `doc #${docId}` : ''}{docId != null && kbId != null ? ' / ' : ''}{kbId != null ? `kb #${kbId}` : ''}</div>
          <div>主体：{body.subject_type} / {body.subject_value}</div>
          <div>效果：{body.effect} · 敏感级别：{body.sensitive_level}</div>
        </div>
      ),
      okText: '确认保存',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          if (editing) await permissionAdminApi.patchDocPolicy(editing.id, body)
          else await permissionAdminApi.createDocPolicy(body)
          message.success('已保存')
          await onSaved()
        } catch (e: any) {
          setErr(e?.message || '保存失败，请稍后再试')
          message.error(e?.message || '保存失败')
          throw e
        } finally {
          setSaving(false)
        }
      },
    })
  }

  return (
    <Drawer
      title={editing ? `编辑文档权限规则 #${editing.id}` : '新增文档权限规则'}
      width={520}
      open={open}
      onClose={onClose}
      destroyOnClose
      extra={
        <Space>
          <Button onClick={onClose}>取消</Button>
          <Button type="primary" loading={saving} onClick={() => void submit()} data-testid="doc-policy-save">
            保存
          </Button>
        </Space>
      }
    >
      <Form form={form} layout="vertical" size="small">
        {err && <Alert type="error" showIcon message={err} style={{ marginBottom: 12 }} />}
        <Space size={12} style={{ display: 'flex' }}>
          <Form.Item name="doc_id" label="文档 id（doc_id 与 kb_id 至少一个）" style={{ flex: 1 }}>
            <InputNumber min={1} style={{ width: '100%' }} placeholder="doc_id" />
          </Form.Item>
          <Form.Item name="kb_id" label="知识库 id" style={{ flex: 1 }}>
            <InputNumber min={1} style={{ width: '100%' }} placeholder="kb_id" />
          </Form.Item>
        </Space>
        <Space size={12} style={{ display: 'flex' }}>
          <Form.Item name="subject_type" label="主体类型" rules={[{ required: true, message: '请选择主体类型' }]} style={{ flex: 1 }}>
            <Select options={DOC_SUBJECT_TYPES.map((t) => ({ value: t, label: t }))} />
          </Form.Item>
          <Form.Item name="subject_value" label="主体值" rules={[{ required: true, message: '请填主体值' }]} style={{ flex: 1 }}>
            <Input placeholder="角色码 / 登录名 / 部门 id" />
          </Form.Item>
        </Space>
        <Space size={12} style={{ display: 'flex' }}>
          <Form.Item name="effect" label="效果" rules={[{ required: true }]} style={{ flex: 1 }}>
            <Select options={DOC_EFFECTS.map((t) => ({ value: t, label: t === 'deny' ? 'deny（禁止，优先）' : 'allow（放行）' }))} />
          </Form.Item>
          <Form.Item name="sensitive_level" label="敏感级别" rules={[{ required: true }]} style={{ flex: 1 }}>
            <Select options={DOC_SENSITIVE_LEVELS.map((t) => ({ value: t, label: t }))} />
          </Form.Item>
          <Form.Item name="enabled" label="启用" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Space>
        <Text type="secondary" style={{ fontSize: 12 }}>
          deny 优先；没有命中规则时保持原有可见口径。保存前会再确认一次。
        </Text>
      </Form>
    </Drawer>
  )
}
