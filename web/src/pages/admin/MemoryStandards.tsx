import { useCallback, useEffect, useState } from 'react'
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
  Table,
  Tag,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import Page from '../../components/ui/Page'
import PageState from '../../components/ui/PageState'
import {
  ORG_MEMORY_KINDS,
  ORG_MEMORY_KIND_LABEL,
  ORG_MEMORY_STATUSES,
  ORG_MEMORY_STATUS_COLOR,
  ORG_MEMORY_STATUS_LABEL,
  memoryStandardsAdminApi,
  type OrgMemoryRow,
} from '../../api/admin/memoryStandards'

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
  maxHeight: 260,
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

export default function MemoryStandards() {
  const navigate = useNavigate()
  const { message } = App.useApp()
  const [draftStatus, setDraftStatus] = useState<string | undefined>()
  const [draftKind, setDraftKind] = useState<string | undefined>()
  const [applied, setApplied] = useState<{ status?: string; kind?: string }>({})
  const [page, setPage] = useState(1)
  const [rows, setRows] = useState<OrgMemoryRow[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  const [tick, setTick] = useState(0)
  const [detailId, setDetailId] = useState<number | null>(null)
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState<OrgMemoryRow | null>(null)
  const [publishing, setPublishing] = useState<OrgMemoryRow | null>(null)
  const [busyId, setBusyId] = useState<number | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const params: Record<string, any> = { limit: PAGE_SIZE, offset: (page - 1) * PAGE_SIZE }
      if (applied.status) params.status = applied.status
      if (applied.kind) params.kind = applied.kind
      const r = await memoryStandardsAdminApi.list(params)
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

  const changed = () => setTick((t) => t + 1)
  const query = () => {
    setApplied({ status: draftStatus, kind: draftKind })
    setPage(1)
  }
  const reset = () => {
    setDraftStatus(undefined)
    setDraftKind(undefined)
    setApplied({})
    setPage(1)
  }

  const approvePublish = (r: OrgMemoryRow) => {
    setPublishing(r)
  }

  const retire = (r: OrgMemoryRow) => {
    Modal.confirm({
      title: `确认停用组织标准 #${r.id}？`,
      content: `当前状态：${ORG_MEMORY_STATUS_LABEL[r.status] || r.status}；停用后不再注入（retired）。`,
      okText: '确认停用',
      cancelText: '取消',
      onOk: async () => {
        setBusyId(r.id)
        try {
          await memoryStandardsAdminApi.retire(r.id, {})
          message.success('已停用')
          changed()
        } catch (e: any) {
          message.error(errText(e))
        } finally {
          setBusyId(null)
        }
      },
    })
  }

  const rollback = (r: OrgMemoryRow) => {
    Modal.confirm({
      title: `确认回滚组织标准 #${r.id}？`,
      content:
        '仅 published 可回滚：会复制上一条被它取代的版本，新建一条 published 行（version_no+1），本行置 retired；没有上一版本时返回 409 ORG_MEMORY_NO_PREVIOUS。',
      okText: '确认回滚',
      cancelText: '取消',
      onOk: async () => {
        setBusyId(r.id)
        try {
          await memoryStandardsAdminApi.rollback(r.id, {})
          message.success('已回滚')
          changed()
        } catch (e: any) {
          message.error(errText(e))
        } finally {
          setBusyId(null)
        }
      },
    })
  }

  const cols: ColumnsType<OrgMemoryRow> = [
    { title: 'ID', dataIndex: 'id', width: 64, render: (v: number) => `#${v}` },
    {
      title: '状态',
      dataIndex: 'status',
      width: 90,
      render: (v: string) => (
        <Tag color={ORG_MEMORY_STATUS_COLOR[v] || 'default'}>
          {ORG_MEMORY_STATUS_LABEL[v] || v || '—'}
        </Tag>
      ),
    },
    { title: 'kind', dataIndex: 'kind', width: 90, render: (v: string) => ORG_MEMORY_KIND_LABEL[v] || v || '—' },
    { title: 'v', dataIndex: 'version_no', width: 50 },
    { title: '内容', dataIndex: 'text', ellipsis: true, render: (v: string) => v || '—' },
    {
      title: 'role_codes',
      dataIndex: 'role_codes',
      width: 150,
      render: (v: string[]) =>
        v && v.length ? (
          <Space size={2} wrap>
            {v.map((x) => (
              <Tag key={x}>{x}</Tag>
            ))}
          </Space>
        ) : (
          '—'
        ),
    },
    {
      title: 'org_scope',
      dataIndex: 'org_scope',
      width: 150,
      ellipsis: true,
      render: (v: Record<string, any>) => (v && Object.keys(v).length ? JSON.stringify(v) : '—'),
    },
    { title: 'created_by', dataIndex: 'created_by', width: 100, render: (v: string) => v || '—' },
    { title: 'published_by', dataIndex: 'published_by', width: 100, render: (v: string) => v || '—' },
    { title: 'superseded_by', dataIndex: 'superseded_by', width: 100, render: (v: number) => (v ? `#${v}` : '—') },
    { title: '更新时间', dataIndex: 'updated_at', width: 140, render: (v: string) => fmt(v) },
    {
      title: '操作',
      width: 230,
      fixed: 'right',
      render: (_: unknown, r) => (
        <Space size={4} wrap>
          <Button size="small" data-testid="ms-detail" onClick={() => setDetailId(r.id)}>
            详情
          </Button>
          {r.status === 'pending' ? (
            <Button
              size="small"
              data-testid="ms-edit"
              onClick={() => {
                setEditing(r)
                setFormOpen(true)
              }}
            >
              编辑
            </Button>
          ) : null}
          {r.status === 'pending' ? (
            <Button size="small" data-testid="ms-publish" onClick={() => approvePublish(r)}>
              发布
            </Button>
          ) : null}
          {['pending', 'published'].includes(r.status || '') ? (
            <Button size="small" danger data-testid="ms-retire" loading={busyId === r.id} onClick={() => retire(r)}>
              停用
            </Button>
          ) : null}
          {r.status === 'published' ? (
            <Button size="small" data-testid="ms-rollback" onClick={() => rollback(r)}>
              回滚
            </Button>
          ) : null}
        </Space>
      ),
    },
  ]

  let body: React.ReactNode
  if (error?.status === 403) {
    body = (
      <div data-testid="memory-standards-forbidden">
        <PageState
          kind="forbidden"
          text="没有权限管理组织标准"
          hint="需要功能码 office.admin.memory；请联系管理员。"
        />
      </div>
    )
  } else if (error) {
    body = (
      <div data-testid="memory-standards-error">
        <PageState kind="error" text="组织标准没加载出来" hint={error.msg} onRetry={() => void load()} />
      </div>
    )
  } else if (!loading && rows.length === 0) {
    body = (
      <div data-testid="memory-standards-empty">
        <PageState
          kind="empty"
          text={applied.status || applied.kind ? '没有符合筛选条件的组织标准' : '还没有组织标准'}
          hint="用户可以「建议为单位标准」（pending）；管理员在这里编辑、发布、停用、回滚。"
          extra={
            <Button
              type="primary"
              onClick={() => {
                setEditing(null)
                setFormOpen(true)
              }}
            >
              新建组织标准
            </Button>
          }
        />
      </div>
    )
  } else {
    body = (
      <Table<OrgMemoryRow>
        data-testid="ms-table"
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
    <Page
      title="组织标准"
      extra={
        <Space>
          <Button onClick={() => navigate('/admin/feedback')}>反馈队列</Button>
          <Button onClick={() => setTick((t) => t + 1)} loading={loading}>
            刷新
          </Button>
        </Space>
      }
    >
      <div data-testid="memory-standards">
        <Alert
          style={{ marginBottom: 12 }}
          type="info"
          showIcon
          message="只有 status=published 的组织标准会被注入（按 role_codes / org_scope 过滤）；pending/retired 绝不注入。个人记忆不会自动推给别人。"
        />
        <Card size="small" style={{ marginBottom: 12 }}>
          <Space wrap size={[10, 10]}>
            <span data-testid="ms-filter-status">
              <Select
                allowClear
                placeholder="状态"
                style={{ width: 130 }}
                aria-label="按状态筛选组织标准"
                value={draftStatus}
                onChange={(v) => setDraftStatus(v)}
                options={ORG_MEMORY_STATUSES.map((s) => ({
                  value: s,
                  label: ORG_MEMORY_STATUS_LABEL[s] || s,
                }))}
              />
            </span>
            <span data-testid="ms-filter-kind">
              <Select
                allowClear
                placeholder="kind"
                style={{ width: 120 }}
                aria-label="按 kind 筛选组织标准"
                value={draftKind}
                onChange={(v) => setDraftKind(v)}
                options={ORG_MEMORY_KINDS.map((k) => ({
                  value: k,
                  label: ORG_MEMORY_KIND_LABEL[k] || k,
                }))}
              />
            </span>
            <Button type="primary" onClick={query} loading={loading}>
              查询
            </Button>
            <Button onClick={reset}>重置</Button>
            <Button
              type="primary"
              data-testid="ms-create"
              onClick={() => {
                setEditing(null)
                setFormOpen(true)
              }}
            >
              新建组织标准
            </Button>
            <Text type="secondary" style={{ fontSize: 12 }}>
              共 {total} 条；状态 pending → published → retired；回滚会新建版本行。
            </Text>
          </Space>
        </Card>
        <Card size="small" title={`组织标准（office.org_memory）· ${rows.length}`}>
          {body}
        </Card>

        <StandardFormModal
          open={formOpen}
          row={editing}
          onClose={() => setFormOpen(false)}
          onSaved={async () => {
            setFormOpen(false)
            message.success('已保存')
            changed()
          }}
        />
        <PublishStandardModal
          open={!!publishing}
          row={publishing}
          onClose={() => setPublishing(null)}
          onSaved={async () => {
            setPublishing(null)
            message.success('已发布')
            changed()
          }}
        />
        <StandardDrawer standardId={detailId} onClose={() => setDetailId(null)} />
      </div>
    </Page>
  )
}

function StandardFormModal({
  open,
  row,
  onClose,
  onSaved,
}: {
  open: boolean
  row: OrgMemoryRow | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const isEdit = !!row
  const [kind, setKind] = useState('standard')
  const [text, setText] = useState('')
  const [rolesText, setRolesText] = useState('')
  const [scopeJson, setScopeJson] = useState('{}')
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setKind(row?.kind || 'standard')
    setText(row?.text || '')
    setRolesText((row?.role_codes || []).join(', '))
    setScopeJson(JSON.stringify(row?.org_scope || {}, null, 2))
    setErr('')
    setSaving(false)
  }, [open, row])

  const save = () => {
    const t = text.trim()
    if (!t) {
      setErr('标准内容不能为空')
      return
    }
    const scope = parseJson(scopeJson, 'org_scope')
    if (scope.error) {
      setErr(scope.error)
      return
    }
    const role_codes = rolesText
      .split(/[,，\n]+/)
      .map((x) => x.trim())
      .filter(Boolean)
    setErr('')
    const body = { kind, text: t, role_codes, org_scope: scope.value || {} }
    Modal.confirm({
      title: isEdit ? `确认保存组织标准 #${row?.id}？` : '确认新建组织标准？',
      width: 540,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="ms-save-confirm">
          <div>kind：{ORG_MEMORY_KIND_LABEL[kind] || kind}</div>
          <div>role_codes：{role_codes.join(', ') || '（空，所有角色）'}</div>
          <div>org_scope 键：{Object.keys(scope.value || {}).join(', ') || '（空）'}</div>
          <div>状态：{isEdit ? 'pending（保持）' : 'pending（待审核）'}</div>
        </div>
      ),
      okText: isEdit ? '确认保存' : '确认新建',
      cancelText: '取消',
      onOk: async () => {
        setSaving(true)
        try {
          if (isEdit && row) {
            await memoryStandardsAdminApi.update(row.id, body)
          } else {
            await memoryStandardsAdminApi.create(body)
          }
          await onSaved()
        } catch (e: any) {
          const msg = errText(e)
          setErr(msg)
          message.error(msg)
        } finally {
          setSaving(false)
        }
      },
    })
  }

  return (
    <Modal className="ui07-modal-fit"
      open={open}
      title={isEdit ? `编辑组织标准 #${row?.id}` : '新建组织标准'}
      width={720}
      onCancel={onClose}
      onOk={save}
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      destroyOnClose
    >
      <div data-testid="ms-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert
          type="info"
          showIcon
          message={
            isEdit
              ? '仅 pending 可以修改（PATCH kind/text/role_codes/org_scope）；已发布需用发布/停用/回滚。'
              : '新建为 pending；发布后才会注入。role_codes 为空表示所有角色。'
          }
        />
        <Space wrap size={[10, 10]}>
          <div>
            <Text strong>kind</Text>
            <Select
              style={{ width: 150, display: 'block' }}
              aria-label="组织标准 kind"
              value={kind}
              onChange={setKind}
              options={ORG_MEMORY_KINDS.map((k) => ({
                value: k,
                label: ORG_MEMORY_KIND_LABEL[k] || k,
              }))}
            />
          </div>
          <div>
            <Text strong>role_codes（逗号分隔，可空）</Text>
            <Input
              style={{ width: 280 }}
              aria-label="组织标准 role_codes"
              value={rolesText}
              onChange={(e) => setRolesText(e.target.value)}
              placeholder="例如 admin, user"
            />
          </div>
        </Space>
        <div>
          <Text strong>内容 text</Text>
          <Input.TextArea
            rows={4}
            aria-label="组织标准 text"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="例如：周报统一周五下午提交"
          />
        </div>
        <div>
          <Text strong>org_scope（JSON 对象，可空）</Text>
          <Input.TextArea
            rows={3}
            aria-label="组织标准 org_scope"
            value={scopeJson}
            onChange={(e) => setScopeJson(e.target.value)}
            placeholder='{"all":true} 或 {"logins":["admin"],"dept_ids":[1]}'
          />
        </div>
        {err ? <Alert type="error" showIcon message={err} data-testid="ms-form-error" /> : null}
      </div>
    </Modal>
  )
}

function PublishStandardModal({
  open,
  row,
  onClose,
  onSaved,
}: {
  open: boolean
  row: OrgMemoryRow | null
  onClose: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [note, setNote] = useState('')
  const [replacesId, setReplacesId] = useState<number | null>(null)
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!open) return
    setNote('')
    setReplacesId(null)
    setErr('')
    setBusy(false)
  }, [open, row])

  const submit = () => {
    if (!row) return
    setErr('')
    const body: { note?: string; replaces_id?: number } = { note: note.trim() }
    if (replacesId != null) body.replaces_id = replacesId
    Modal.confirm({
      title: `确认发布组织标准 #${row.id}？`,
      width: 580,
      content: (
        <div style={{ lineHeight: 1.9 }} data-testid="ms-publish-confirm">
          <div>pending → published，发布后进入注入范围。</div>
          <div>
            replaces_id：{replacesId != null ? `#${replacesId}（旧版本将 retired，version_no+1）` : '（不替换）'}
          </div>
          <div>note：{note.trim() || '（空）'}</div>
        </div>
      ),
      okText: '确认发布',
      cancelText: '取消',
      onOk: async () => {
        setBusy(true)
        try {
          await memoryStandardsAdminApi.publish(row.id, body)
          await onSaved()
        } catch (e: any) {
          const msg = errText(e)
          setErr(msg)
          message.error(msg)
        } finally {
          setBusy(false)
        }
      },
    })
  }

  return (
    <Modal className="ui07-modal-fit"
      open={open}
      title={`发布组织标准 #${row?.id ?? ''}`}
      width={620}
      onCancel={onClose}
      onOk={submit}
      okText="发布"
      cancelText="取消"
      confirmLoading={busy}
      destroyOnClose
    >
      <div data-testid="ms-publish-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert
          type="info"
          showIcon
          message="只有 pending 可以发布；如填写 replaces_id，旧版本置 retired 并把新版本 version_no 设为旧版本+1。"
        />
        <div>
          <Text strong>note（可选）</Text>
          <Input aria-label="组织标准发布 note" value={note} onChange={(e) => setNote(e.target.value)} />
        </div>
        <div>
          <Text strong>replaces_id（可选，替换的旧标准 ID）</Text>
          <InputNumber
            style={{ width: 160 }}
            aria-label="组织标准 replaces_id"
            value={replacesId}
            onChange={(v) => setReplacesId(v == null ? null : Number(v))}
          />
        </div>
        {err ? <Alert type="error" showIcon message={err} data-testid="ms-publish-error" /> : null}
      </div>
    </Modal>
  )
}

function StandardDrawer({
  standardId,
  onClose,
}: {
  standardId: number | null
  onClose: () => void
}) {
  const [row, setRow] = useState<OrgMemoryRow | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<{ msg: string; status?: number } | null>(null)
  useEffect(() => {
    if (standardId == null) return
    let alive = true
    setLoading(true)
    setError(null)
    setRow(null)
    memoryStandardsAdminApi
      .get(standardId)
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
  }, [standardId])
  return (
    <Drawer
      open={standardId != null}
      width={760}
      title={`组织标准详情 #${standardId ?? ''}`}
      onClose={onClose}
      destroyOnClose
    >
      {loading ? (
        <PageState kind="loading" text="加载组织标准…" />
      ) : error ? (
        <div data-testid="ms-detail-error">
          {error.status === 404 ? (
            <PageState kind="notfound" text="没有这条组织标准" hint={error.msg} />
          ) : error.status === 403 ? (
            <PageState kind="forbidden" text="没有权限查看组织标准" hint={error.msg} />
          ) : (
            <PageState kind="error" text="组织标准没加载出来" hint={error.msg} />
          )}
        </div>
      ) : row ? (
        <div data-testid="ms-detail-view">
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
                  <Tag color={ORG_MEMORY_STATUS_COLOR[row.status] || 'default'}>
                    {ORG_MEMORY_STATUS_LABEL[row.status] || row.status}
                  </Tag>
                ),
              },
              { key: 'kind', label: 'kind', children: ORG_MEMORY_KIND_LABEL[row.kind] || row.kind },
              { key: 'version', label: 'version_no', children: row.version_no },
              { key: 'roles', label: 'role_codes', span: 2, children: (row.role_codes || []).join(', ') || '—' },
              { key: 'source', label: 'source_memory_id', children: row.source_memory_id ?? '—' },
              { key: 'superseded', label: 'superseded_by', children: row.superseded_by ? `#${row.superseded_by}` : '—' },
              { key: 'created_by', label: 'created_by', children: row.created_by || '—' },
              { key: 'published_by', label: 'published_by', children: row.published_by || '—' },
              { key: 'published_at', label: 'published_at', children: fmt(row.published_at) },
              { key: 'created_at', label: 'created_at', children: fmt(row.created_at) },
              { key: 'updated_at', label: 'updated_at', children: fmt(row.updated_at) },
            ]}
          />
          <div style={{ marginTop: 12 }}>
            <Text strong>内容 text</Text>
            <pre style={preStyle}>{row.text || '—'}</pre>
          </div>
          <div style={{ marginTop: 12 }}>
            <Text strong>org_scope</Text>
            <pre style={preStyle}>{jsonText(row.org_scope)}</pre>
          </div>
        </div>
      ) : null}
    </Drawer>
  )
}
