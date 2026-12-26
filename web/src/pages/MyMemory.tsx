import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  Alert,
  App,
  Button,
  Input,
  Modal,
  Popconfirm,
  Segmented,
  Select,
  Skeleton,
  Space,
  Table,
  Tag,
  Typography,
} from 'antd'
import { ArrowLeftOutlined, BulbOutlined, DeleteOutlined, EditOutlined, MessageOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import Page from '../components/ui/Page'
import PageState from '../components/ui/PageState'
import { MEMORY_KINDS, MEMORY_SLOTS, memoryApi, type ApiMemory } from '../workbench/memoryApi'
import {
  ORG_MEMORY_KINDS,
  ORG_MEMORY_KIND_LABEL,
  ORG_MEMORY_STATUS_COLOR,
  ORG_MEMORY_STATUS_LABEL,
  memoryStandardsMineApi,
  type OrgMemoryRow,
} from '../api/admin/memoryStandards'

const { Text } = Typography

const KIND_META: Record<string, { label: string; color: string }> = {
  preference: { label: '偏好', color: 'blue' },
  fact: { label: '事实', color: 'cyan' },
  artifact: { label: '产物', color: 'purple' },
}
const kindLabel = (t: string) => KIND_META[t]?.label ?? t
const kindColor = (t: string) => KIND_META[t]?.color ?? 'default'

const sourceLabel = (s: string) => {
  switch (s) {
    case 'user':
      return '你让记的'
    case 'tool':
      return '工具记的'
    case 'feedback':
      return '反馈里记的'
    case 'import':
      return '系统导入'
    case '':
      return '未标注来源'
    default:
      return s
  }
}

const fmt = (v: string | null | undefined) => (v ? dayjs(v).format('YYYY-MM-DD HH:mm') : '—')

/**
 * 我的记忆（UI-04A）：只读写本人记忆（接口按 JWT 定人）。
 * 看（生效中 / 含历史）、加、改（写新行、旧行进历史）、删单条、清空全部（二次确认）。
 */
export default function MyMemory() {
  const navigate = useNavigate()
  const { message } = App.useApp()

  const [includeHistory, setIncludeHistory] = useState(false)
  const [items, setItems] = useState<ApiMemory[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<{ message: string; status?: number } | null>(null)
  const [forbidden, setForbidden] = useState(false)
  const [busyId, setBusyId] = useState<number | null>(null)
  const [forgetting, setForgetting] = useState(false)
  const [addOpen, setAddOpen] = useState(false)
  const [editing, setEditing] = useState<ApiMemory | null>(null)
  const [stdOpen, setStdOpen] = useState(false)
  const seqRef = useRef(0)

  const load = useCallback(async (withHistory: boolean, opts?: { silent?: boolean }) => {
    const seq = ++seqRef.current
    if (!opts?.silent) setLoading(true)
    try {
      const r = await memoryApi.list(withHistory)
      if (seq !== seqRef.current) return
      setItems(r.items ?? [])
      setError(null)
      setForbidden(false)
    } catch (e: any) {
      if (seq !== seqRef.current) return
      if (e?.status === 403) {
        setForbidden(true)
        setError(null)
      } else {
        setError({ message: e?.message || '请稍后再试', status: e?.status })
      }
    } finally {
      if (seq === seqRef.current) setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load(includeHistory)
  }, [includeHistory, load])

  const removeOne = async (it: ApiMemory) => {
    setBusyId(it.id)
    try {
      await memoryApi.remove(it.id)
      message.success('已忘掉这条记忆')
      await load(includeHistory, { silent: true })
    } catch (e: any) {
      if (e?.status === 404) message.error('没有这条记忆，或者不是你自己的')
      else message.error(e?.message || '删除失败，请稍后再试')
    } finally {
      setBusyId(null)
    }
  }

  const forgetAll = async () => {
    setForgetting(true)
    try {
      const r = await memoryApi.forgetAll()
      const n = Number(r.deleted ?? 0)
      message.success(n > 0 ? `已清空 ${n} 条记忆` : '没有需要清空的记忆')
      await load(includeHistory, { silent: true })
    } catch (e: any) {
      message.error(e?.message || '清空失败，请稍后再试')
    } finally {
      setForgetting(false)
    }
  }

  const onSaved = async () => {
    setAddOpen(false)
    setEditing(null)
    await load(includeHistory, { silent: true })
  }

  const extra = (
    <>
      <Button icon={<MessageOutlined />} onClick={() => navigate('/me/feedback')}>
        我的反馈
      </Button>
      <Button icon={<BulbOutlined />} onClick={() => setStdOpen(true)}>
        建议为单位标准
      </Button>
      <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/')}>
        返回首页
      </Button>
      <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load(includeHistory)}>
        刷新
      </Button>
      <Popconfirm
        title="清空我的全部记忆？"
        description="会删掉你名下全部生效与历史记忆，别人不受影响；删了就找不回来。"
        okText="全部清空"
        cancelText="取消"
        okButtonProps={{ danger: true }}
        onConfirm={() => forgetAll()}
      >
        <Button danger icon={<DeleteOutlined />} loading={forgetting} disabled={loading || items.length === 0}>
          清空全部
        </Button>
      </Popconfirm>
      <Button type="primary" icon={<PlusOutlined />} onClick={() => setAddOpen(true)}>
        添加记忆
      </Button>
    </>
  )

  let body: React.ReactNode
  if (forbidden) {
    body = (
      <div data-testid="memory-forbidden">
        <PageState
          kind="forbidden"
          text="没有权限查看记忆"
          hint="记忆只对本人开放；请确认登录账号后重试。"
          extra={
            <Button onClick={() => navigate('/')}>返回首页</Button>
          }
        />
      </div>
    )
  } else if (loading && items.length === 0) {
    body = (
      <div data-testid="memory-loading" style={{ background: '#fff', borderRadius: 8, padding: 16 }}>
        <Skeleton active paragraph={{ rows: 4 }} />
      </div>
    )
  } else if (error && items.length === 0) {
    body = (
      <div data-testid="memory-error">
        <PageState
          kind="error"
          text="记忆没加载出来"
          hint={error.message}
          onRetry={() => void load(includeHistory)}
        />
      </div>
    )
  } else if (items.length === 0) {
    body = (
      <div data-testid="memory-empty">
        <PageState
          kind="empty"
          text={
            includeHistory
              ? '还没有记忆（含历史）。在我的秘书里说「记住…」就会出现在这里'
              : '还没有记忆。在我的秘书里说「记住…」就会出现在这里'
          }
          extra={
            <Space>
              <Button type="primary" icon={<PlusOutlined />} onClick={() => setAddOpen(true)}>
                添加记忆
              </Button>
              <Button onClick={() => navigate('/secretary')}>去我的秘书</Button>
            </Space>
          }
        />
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
            message={error.message || '请稍后再试'}
            action={
              <Button size="small" onClick={() => void load(includeHistory)}>
                重试
              </Button>
            }
          />
        )}
        <div data-testid="memory-list">
          {items.map((it) => {
            const superseded = it.status === 'superseded'
            return (
              <div
                key={it.id}
                data-testid="memory-item"
                data-memory-id={it.id}
                style={{
                  display: 'flex',
                  gap: 12,
                  padding: '12px 14px',
                  marginBottom: 10,
                  background: '#fff',
                  border: '1px solid #f0f0f0',
                  borderRadius: 10,
                  opacity: superseded ? 0.72 : 1,
                }}
              >
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 6, marginBottom: 6 }}>
                    <Tag color={kindColor(it.type)} style={{ marginInlineEnd: 0 }}>
                      {kindLabel(it.type)}
                    </Tag>
                    {it.slot && <Tag style={{ marginInlineEnd: 0 }}>{it.slot}</Tag>}
                    {superseded ? (
                      <Tag style={{ marginInlineEnd: 0 }}>
                        已被替代{it.superseded_by ? ` → #${it.superseded_by}` : ''}
                      </Tag>
                    ) : (
                      <Tag color="green" style={{ marginInlineEnd: 0 }}>
                        生效中
                      </Tag>
                    )}
                  </div>
                  <div
                    data-testid="memory-text"
                    style={{ fontSize: 14, lineHeight: 1.7, color: 'rgba(0,0,0,0.88)', wordBreak: 'break-word' }}
                  >
                    {it.text}
                  </div>
                  <div className="kb-hint" style={{ marginTop: 6, lineHeight: 1.8 }}>
                    <span data-testid="memory-source">
                      来源：{sourceLabel(it.source)}
                      {it.source_ref ? `（${it.source_ref}）` : ''}
                    </span>
                    {' · '}用过 {it.usage_count} 次
                    {' · '}最近使用 {fmt(it.last_used_at)}
                    {' · '}创建 {fmt(it.created_at)}
                    {' · '}更新 {fmt(it.updated_at)}
                  </div>
                </div>
                <Space direction="vertical" size={4} style={{ flex: '0 0 auto' }}>
                  {!superseded && (
                    <Button
                      size="small"
                      icon={<EditOutlined />}
                      aria-label={`修改记忆 ${it.id}`}
                      onClick={() => setEditing(it)}
                    >
                      修改
                    </Button>
                  )}
                  <Popconfirm
                    title="忘掉这条记忆？"
                    description="删了就找不回来。"
                    okText="删除"
                    cancelText="取消"
                    okButtonProps={{ danger: true }}
                    onConfirm={() => removeOne(it)}
                  >
                    <Button
                      size="small"
                      danger
                      icon={<DeleteOutlined />}
                      loading={busyId === it.id}
                      aria-label={`删除记忆 ${it.id}`}
                    >
                      删除
                    </Button>
                  </Popconfirm>
                </Space>
              </div>
            )
          })}
        </div>
      </>
    )
  }

  return (
    <div className="office-page" data-testid="my-memory">
      <Page title="我的记忆" extra={extra}>
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 12,
            flexWrap: 'wrap',
            marginBottom: 12,
          }}
        >
          <Segmented
            value={includeHistory ? 'history' : 'active'}
            onChange={(v) => setIncludeHistory(v === 'history')}
            options={[
              { label: '生效中', value: 'active' },
              { label: '含历史（含已替代）', value: 'history' },
            ]}
          />
          <Text type="secondary" style={{ fontSize: 12 }}>
            共 {items.length} 条 · 记忆只对你自己生效
          </Text>
        </div>
        <div className="kb-hint" style={{ marginBottom: 12, lineHeight: 1.8 }}>
          你想调整回答风格、格式偏好等，也可以到「我的设置」统一改；这里是你会话里让秘书记住的长期记忆，可随时修改或删除。
        </div>
        {body}
      </Page>

      <MemoryFormModal open={addOpen} mode="add" item={null} onCancel={() => setAddOpen(false)} onSaved={onSaved} />
      <MemoryFormModal
        open={!!editing}
        mode="edit"
        item={editing}
        onCancel={() => setEditing(null)}
        onSaved={onSaved}
      />
      <StandardSuggestModal open={stdOpen} onClose={() => setStdOpen(false)} />
    </div>
  )
}

/** 建议为单位标准：提交到 office.org_memory（pending），并查看我提交过的建议。 */
function StandardSuggestModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { message } = App.useApp()
  const [kind, setKind] = useState('standard')
  const [text, setText] = useState('')
  const [err, setErr] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [mine, setMine] = useState<OrgMemoryRow[]>([])
  const [mineLoading, setMineLoading] = useState(false)
  const [mineError, setMineError] = useState('')

  const loadMine = useCallback(async () => {
    setMineLoading(true)
    setMineError('')
    try {
      const r = await memoryStandardsMineApi.mine({ limit: 100 })
      setMine(r.items || [])
    } catch (e: any) {
      setMine([])
      setMineError(e?.message || '请稍后再试')
    } finally {
      setMineLoading(false)
    }
  }, [])

  useEffect(() => {
    if (!open) return
    setErr('')
    void loadMine()
  }, [open, loadMine])

  const submit = () => {
    const t = text.trim()
    if (!t) {
      setErr('标准内容不能为空')
      return
    }
    setErr('')
    Modal.confirm({
      title: '确认提交单位标准建议？',
      width: 520,
      content: (
        <div style={{ lineHeight: 1.9 }}>
          <div>类型：{ORG_MEMORY_KIND_LABEL[kind] || kind}</div>
          <div>内容：{t.slice(0, 100)}</div>
          <div style={{ color: '#8c8c8c', fontSize: 12 }}>
            提交后进入 pending；管理员审核发布后才会作为单位标准注入，未发布前只有你自己在这里看到。
          </div>
        </div>
      ),
      okText: '确认提交',
      cancelText: '取消',
      onOk: async () => {
        setSubmitting(true)
        try {
          await memoryStandardsMineApi.submit({ kind, text: t })
          message.success('已提交，等待管理员审核')
          setText('')
          await loadMine()
        } catch (e: any) {
          const msg = e?.message || '提交失败，请稍后再试'
          setErr(msg)
          message.error(msg)
        } finally {
          setSubmitting(false)
        }
      },
    })
  }

  return (
    <Modal
      open={open}
      title="建议为单位标准"
      width={760}
      onCancel={onClose}
      onOk={submit}
      okText="提交建议"
      cancelText="关闭"
      confirmLoading={submitting}
      destroyOnClose
    >
      <div data-testid="standard-suggest-form" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <Alert
          type="info"
          showIcon
          message="提交的是「单位标准建议」（pending），不是个人记忆；管理员审核发布后才会对范围内的人生效，个人记忆不会自动推给别人。"
        />
        <Space wrap size={[10, 10]}>
          <div>
            <Text strong>类型</Text>
            <Select
              style={{ width: 150, display: 'block' }}
              aria-label="标准建议类型"
              value={kind}
              onChange={setKind}
              options={ORG_MEMORY_KINDS.map((k) => ({
                value: k,
                label: ORG_MEMORY_KIND_LABEL[k] || k,
              }))}
            />
          </div>
          <div style={{ flex: 1 }}>
            <Text strong>建议内容</Text>
            <Input.TextArea
              style={{ width: 520 }}
              rows={3}
              aria-label="标准建议内容"
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="例如：周报统一周五下午提交"
            />
          </div>
        </Space>
        {err ? <Alert type="error" showIcon message={err} data-testid="standard-suggest-error" /> : null}

        <div style={{ marginTop: 4 }}>
          <Text strong>我提交的建议（{mine.length}）</Text>
          {mineError ? (
            <Alert
              style={{ marginTop: 8 }}
              type="error"
              showIcon
              message={mineError}
              action={
                <Button size="small" onClick={() => void loadMine()}>
                  重试
                </Button>
              }
            />
          ) : !mineLoading && mine.length === 0 ? (
            <div data-testid="standard-mine-empty" style={{ marginTop: 8 }}>
              <Text type="secondary">还没有提交过建议。</Text>
            </div>
          ) : (
            <Table<OrgMemoryRow>
              data-testid="standard-mine-table"
              style={{ marginTop: 8 }}
              size="small"
              rowKey="id"
              loading={mineLoading}
              dataSource={mine}
              pagination={false}
              scroll={{ x: 560 }}
              columns={[
                { title: 'ID', dataIndex: 'id', width: 60, render: (v: number) => `#${v}` },
                {
                  title: '状态',
                  dataIndex: 'status',
                  width: 90,
                  render: (v: string) => (
                    <Tag color={ORG_MEMORY_STATUS_COLOR[v] || 'default'}>
                      {ORG_MEMORY_STATUS_LABEL[v] || v}
                    </Tag>
                  ),
                },
                { title: '内容', dataIndex: 'text', ellipsis: true, render: (v: string) => v || '—' },
                { title: 'v', dataIndex: 'version_no', width: 50 },
                {
                  title: '提交时间',
                  dataIndex: 'created_at',
                  width: 140,
                  render: (v: string | null) => fmt(v),
                },
              ]}
            />
          )}
        </div>
      </div>
    </Modal>
  )
}

/** 新增 / 修改弹窗：新增可选类型；修改只改正文与槽位（后端保持原 kind）。 */
function MemoryFormModal({
  open,
  mode,
  item,
  onCancel,
  onSaved,
}: {
  open: boolean
  mode: 'add' | 'edit'
  item: ApiMemory | null
  onCancel: () => void
  onSaved: () => Promise<void> | void
}) {
  const { message } = App.useApp()
  const [kind, setKind] = useState('fact')
  const [text, setText] = useState('')
  const [slot, setSlot] = useState<string | undefined>(undefined)
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (!open) return
    setErr('')
    if (mode === 'edit' && item) {
      setKind(item.type)
      setText(item.text)
      setSlot(item.slot ?? undefined)
    } else {
      setKind('fact')
      setText('')
      setSlot(undefined)
    }
  }, [open, mode, item])

  const isPref = mode === 'edit' ? item?.type === 'preference' : kind === 'preference'

  const submit = async () => {
    const body = text.trim()
    if (!body) {
      setErr('要记的内容不能为空')
      return
    }
    setSaving(true)
    setErr('')
    try {
      if (mode === 'add') {
        const r = await memoryApi.add({
          kind,
          text: body,
          slot: kind === 'preference' ? (slot ?? null) : null,
        })
        if (r.deduped) message.info('已经有相同的一条记忆，没有重复写入')
        else if ((r.superseded ?? []).length > 0) message.success(`已记住，替换了 ${r.superseded.length} 条旧记忆`)
        else message.success('已记住')
      } else if (item) {
        const r = await memoryApi.update(item.id, {
          text: body,
          slot: isPref ? (slot ?? null) : undefined,
        })
        if (r.new_id !== item.id) message.success('已更新，旧值保留在历史里')
        else message.success('已更新')
      }
      await onSaved()
    } catch (e: any) {
      if (e?.code === 'MEMORY_NOT_ACTIVE') setErr('这条记忆已被新值取代，只能改当前生效的')
      else if (e?.code === 'MEMORY_NOT_FOUND') setErr('没有这条记忆，或者不是你自己的')
      else setErr(e?.message || '保存失败，请稍后再试')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open={open}
      title={mode === 'add' ? '添加记忆' : '修改记忆'}
      okText={mode === 'add' ? '记住' : '保存'}
      cancelText="取消"
      confirmLoading={saving}
      onOk={() => void submit()}
      onCancel={onCancel}
      width={480}
      destroyOnClose
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 12, paddingTop: 4 }}>
        {mode === 'add' ? (
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>
              类型
            </Text>
            <Select
              value={kind}
              style={{ width: '100%' }}
              aria-label="记忆类型"
              onChange={(v) => setKind(v)}
              options={MEMORY_KINDS.map((k) => ({ value: k.value, label: k.label }))}
            />
          </div>
        ) : (
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>
              类型
            </Text>
            <div>
              <Tag color={kindColor(kind)}>{kindLabel(kind)}</Tag>
            </div>
          </div>
        )}

        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>
            内容
          </Text>
          <Input.TextArea
            value={text}
            onChange={(e) => setText(e.target.value)}
            maxLength={500}
            showCount
            autoSize={{ minRows: 3, maxRows: 6 }}
            aria-label="记忆内容"
            placeholder="例：以后周报都周五下午发"
          />
        </div>

        {isPref && (
          <div>
            <Text type="secondary" style={{ fontSize: 12 }}>
              槽位（偏好类可指定；不选就自动归类）
            </Text>
            <Select
              value={slot}
              allowClear={mode === 'add'}
              style={{ width: '100%' }}
              aria-label="记忆槽位"
              placeholder="自动归类"
              onChange={(v) => setSlot(v)}
              options={MEMORY_SLOTS.map((s) => ({ value: s, label: s }))}
            />
          </div>
        )}

        {err && <Alert type="error" showIcon message={err} />}
        <Text type="secondary" style={{ fontSize: 12 }}>
          记忆只对你自己生效；修改会写一条新值，旧值保留在「含历史」里。
        </Text>
      </div>
    </Modal>
  )
}
