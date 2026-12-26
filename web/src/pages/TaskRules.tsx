import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Empty,
  Input,
  Modal,
  Popconfirm,
  Segmented,
  Select,
  Space,
  Spin,
  Switch,
  Table,
  Tag,
  Typography,
} from 'antd'
import { DeleteOutlined, EditOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import Page from '../components/ui/Page'
import { useAuth } from '../store/auth'
import { employeeApi } from '../workbench/chatApi'
import EmployeePicker from '../workbench/EmployeePicker'
import { ruleApi, type ApiTaskRule, type RuleInput } from '../workbench/ruleApi'

const WEEK = ['', '一', '二', '三', '四', '五', '六', '日']

/** 周期人话：每周五 09:00 / 每月 1 号 09:00 */
export const cycleText = (r: { cycle: string; day: number; time: string }) =>
  r.cycle === 'weekly' ? `每周${WEEK[r.day] ?? r.day} ${r.time}` : `每月 ${r.day} 号 ${r.time}`

function RuleModal({  rule,
  open,
  onCancel,
  onSaved,
}: {
  rule: ApiTaskRule | null
  open: boolean
  onCancel: () => void
  onSaved: () => void
}) {
  const { message } = App.useApp()
  const [title, setTitle] = useState('')
  const [owner, setOwner] = useState('')
  const [ownerName, setOwnerName] = useState('')
  const [cycle, setCycle] = useState<'weekly' | 'monthly'>('weekly')
  const [day, setDay] = useState(5)
  const [time, setTime] = useState('09:00')
  const [doneWay, setDoneWay] = useState('')
  const [standard, setStandard] = useState('')
  const [enabled, setEnabled] = useState(true)
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')

  useEffect(() => {
    if (!open) return
    setErr('')
    if (rule) {
      setTitle(rule.title)
      setOwner(rule.owner_login)
      setCycle(rule.cycle)
      setDay(rule.day)
      setTime(rule.time || '09:00')
      setDoneWay(rule.done_way || '')
      setStandard(rule.standard || '')
      setEnabled(rule.enabled)
    } else {
      setTitle('')
      setOwner('')
      setCycle('weekly')
      setDay(5)
      setTime('09:00')
      setDoneWay('')
      setStandard('')
      setEnabled(true)
    }
  }, [open, rule])

  // 负责人姓名：用员工库查一次（查不到就显示登录名）
  useEffect(() => {
    if (!owner) {
      setOwnerName('')
      return
    }
    if (rule && owner === rule.owner_login && ownerName) return
    let alive = true
    employeeApi
      .search(owner, 10)
      .then((r) => {
        if (!alive) return
        const hit = (r.items ?? []).find((e) => e.login === owner)
        setOwnerName(hit?.name || '')
      })
      .catch(() => alive && setOwnerName(''))
    return () => {
      alive = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [owner])

  const dayOpts =
    cycle === 'weekly'
      ? [1, 2, 3, 4, 5, 6, 7].map((d) => ({ value: d, label: `周${WEEK[d]}` }))
      : Array.from({ length: 31 }, (_, i) => ({ value: i + 1, label: `${i + 1} 号` }))

  const save = async () => {
    const t = title.trim()
    if (!t) {
      setErr('标题不能为空')
      return
    }
    if (!owner.trim()) {
      setErr('请选一个负责人')
      return
    }
    if (!/^([01]?\d|2[0-3]):[0-5]\d$/.test(time.trim())) {
      setErr('时间格式应为 HH:MM，例如 09:00')
      return
    }
    const body: RuleInput = {
      title: t,
      owner_login: owner.trim(),
      cycle,
      day,
      time: time.trim(),
      done_way: doneWay.trim(),
      standard: standard.trim(),
      enabled,
    }
    setSaving(true)
    setErr('')
    try {
      if (rule) {
        await ruleApi.patch(rule.id, body)
        message.success('规则已保存')
      } else {
        await ruleApi.create(body)
        message.success('规则已创建')
      }
      onSaved()
    } catch (e: any) {
      setErr(e?.message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open={open}
      title={rule ? '编辑周期任务规则' : '新建周期任务规则'}
      okText="保存"
      cancelText="取消"
      confirmLoading={saving}
      onOk={() => void save()}
      onCancel={onCancel}
      width={520}
      destroyOnClose
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 12, paddingTop: 4 }}>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            标题
          </Typography.Text>
          <Input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="如：写周报"
            aria-label="规则标题"
            maxLength={200}
          />
        </div>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            负责人
          </Typography.Text>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
            {owner ? (
              <Tag
                color="blue"
                closable
                onClose={(e) => {
                  e.preventDefault()
                  setOwner('')
                }}
              >
                {ownerName ? `${ownerName}（${owner}）` : owner}
              </Tag>
            ) : (
              <span className="kb-hint">还没选人，在下面搜姓名或工号后点「添加」</span>
            )}
          </div>
          <EmployeePicker
            mode="single"
            busy={saving}
            onAddLogin={(login) => setOwner(login.trim())}
          />
        </div>
        <div style={{ display: 'flex', gap: 12 }}>
          <div style={{ flex: '0 0 150px' }}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              周期
            </Typography.Text>
            <Segmented
              block
              value={cycle}
              onChange={(v) => {
                const c = v as 'weekly' | 'monthly'
                setCycle(c)
                setDay((d) => (c === 'weekly' ? Math.min(Math.max(d, 1), 7) : Math.max(1, Math.min(d, 31))))
              }}
              options={[
                { value: 'weekly', label: '每周' },
                { value: 'monthly', label: '每月' },
              ]}
            />
          </div>
          <div style={{ flex: 1, minWidth: 0 }}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {cycle === 'weekly' ? '周几' : '几号'}
            </Typography.Text>
            <Select
              style={{ width: '100%' }}
              value={day}
              onChange={(v) => setDay(v)}
              options={dayOpts}
              aria-label="规则日期"
            />
          </div>
          <div style={{ flex: '0 0 130px' }}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              时间（HH:MM）
            </Typography.Text>
            <Input
              type="time"
              value={time}
              onChange={(e) => setTime(e.target.value)}
              aria-label="规则时间"
            />
          </div>
        </div>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            完成方式
          </Typography.Text>
          <Input.TextArea
            value={doneWay}
            onChange={(e) => setDoneWay(e.target.value)}
            autoSize={{ minRows: 2, maxRows: 3 }}
            placeholder="怎么做（可留空）"
            aria-label="完成方式"
          />
        </div>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            完成标准
          </Typography.Text>
          <Input.TextArea
            value={standard}
            onChange={(e) => setStandard(e.target.value)}
            autoSize={{ minRows: 2, maxRows: 3 }}
            placeholder="什么算做完（可留空）"
            aria-label="完成标准"
          />
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <Switch checked={enabled} onChange={setEnabled} size="small" />
          <span>{enabled ? '创建后立即启用' : '先停用（不自动生成任务）'}</span>
        </div>
        {err && <Alert type="error" showIcon message={err} />}
      </div>
    </Modal>
  )
}

export default function TaskRules() {
  const { message } = App.useApp()
  const { roles } = useAuth()
  const isAdmin = roles.includes('admin')
  const [rules, setRules] = useState<ApiTaskRule[]>([])
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')
  const [showAll, setShowAll] = useState(false)
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState<ApiTaskRule | null>(null)
  const [names, setNames] = useState<Record<string, string>>({})
  const namesRef = useRef<Record<string, string>>({})

  const resolveNames = useCallback((list: ApiTaskRule[]) => {
    const missing = [...new Set(list.map((r) => r.owner_login))].filter(
      (l) => l && namesRef.current[l] === undefined
    )
    if (!missing.length) return
    missing.forEach((login) => {
      namesRef.current[login] = ''
    })
    void Promise.all(
      missing.map((login) =>
        employeeApi
          .search(login, 10)
          .then((r) => {
            const hit = (r.items ?? []).find((e) => e.login === login)
            namesRef.current[login] = hit?.name || ''
          })
          .catch(() => undefined)
      )
    ).then(() => setNames({ ...namesRef.current }))
  }, [])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await ruleApi.list(isAdmin && showAll)
      const list = r.items ?? []
      setRules(list)
      setErr('')
      resolveNames(list)
    } catch (e: any) {
      setErr(e?.message || '规则列表拉取失败')
    } finally {
      setLoading(false)
    }
  }, [isAdmin, showAll, resolveNames])

  useEffect(() => {
    void load()
  }, [load])

  const toggle = async (r: ApiTaskRule, next: boolean) => {
    try {
      await ruleApi.patch(r.id, { enabled: next })
      message.success(next ? '已启用' : '已停用')
      await load()
    } catch (e: any) {
      message.error(e?.message || (next ? '启用失败' : '停用失败'))
    }
  }

  const remove = async (r: ApiTaskRule) => {
    try {
      await ruleApi.remove(r.id)
      message.success('规则已删除')
      await load()
    } catch (e: any) {
      message.error(e?.message || '删除失败')
    }
  }

  const columns: any[] = [
    {
      title: '标题',
      dataIndex: 'title',
      render: (v: string, r: ApiTaskRule) => (
        <div>
          <div style={{ fontWeight: 500 }}>{v}</div>
          {r.done_way || r.standard ? (
            <div className="kb-hint" style={{ fontSize: 11 }}>
              {[r.done_way, r.standard].filter(Boolean).join(' · ')}
            </div>
          ) : null}
        </div>
      ),
    },
    {
      title: '负责人',
      dataIndex: 'owner_login',
      width: 170,
      render: (v: string) => (names[v] ? `${names[v]}（${v}）` : v),
    },
    {
      title: '周期',
      dataIndex: 'cycle',
      width: 150,
      render: (_v: string, r: ApiTaskRule) => <span className="wb-rule-cycle">{cycleText(r)}</span>,
    },
    {
      title: '下次生成',
      dataIndex: 'next_run_at',
      width: 140,
      render: (v: string | null) => (v ? dayjs(v).format('MM-DD HH:mm') : '—'),
    },
    ...(isAdmin && showAll
      ? [{ title: '创建人', dataIndex: 'creator_login', width: 110 }]
      : []),
    {
      title: '启用',
      dataIndex: 'enabled',
      width: 110,
      render: (v: boolean, r: ApiTaskRule) => (
        <Popconfirm
          title={v ? `停用「${r.title}」？` : `启用「${r.title}」？`}
          description={v ? '停用后不再自动生成任务，已生成的待办不受影响。' : '启用后按周期自动生成任务。'}
          okText={v ? '停用' : '启用'}
          cancelText="取消"
          onConfirm={() => void toggle(r, !v)}
        >
          <Switch checked={v} size="small" className="wb-rule-switch" aria-label={`启用开关 ${r.title}`} />
        </Popconfirm>
      ),
    },
    {
      title: '操作',
      width: 150,
      render: (_v: unknown, r: ApiTaskRule) => (
        <Space size={4}>
          <Button
            size="small"
            type="text"
            icon={<EditOutlined />}
            className="wb-rule-edit"
            onClick={() => {
              setEditing(r)
              setModalOpen(true)
            }}
          >
            编辑
          </Button>
          <Popconfirm
            title={`删除「${r.title}」？`}
            description="已生成的任务不受影响。"
            okText="删除"
            cancelText="取消"
            okButtonProps={{ danger: true }}
            onConfirm={() => void remove(r)}
          >
            <Button size="small" type="text" danger icon={<DeleteOutlined />} className="wb-rule-del">
              删除
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ]

  return (
    <Page
      title="周期任务"
      extra={
        <Space size={8}>
          {isAdmin && (
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <Switch
                size="small"
                checked={showAll}
                onChange={setShowAll}
                aria-label="查看全部规则"
                className="wb-rule-all"
              />
              <span>全部规则</span>
            </span>
          )}
          <Button
            size="small"
            icon={<ReloadOutlined />}
            loading={loading}
            onClick={() => void load()}
          >
            刷新
          </Button>
          <Button
            type="primary"
            icon={<PlusOutlined />}
            className="wb-rule-new"
            onClick={() => {
              setEditing(null)
              setModalOpen(true)
            }}
          >
            新建规则
          </Button>
        </Space>
      }
    >
      {!!err && <Alert type="error" showIcon message={err} style={{ marginBottom: 12 }} />}
      {!isAdmin && (
        <div className="kb-hint" style={{ marginBottom: 8 }}>
          普通用户只能看到自己创建或负责的规则
        </div>
      )}
      {isAdmin && (
        <div className="kb-hint" style={{ marginBottom: 8 }}>
          {showAll ? '当前显示全部用户的规则' : '当前只显示我创建或负责的规则；打开「全部规则」看全部'}
        </div>
      )}
      <Table
        size="small"
        rowKey="id"
        loading={loading}
        columns={columns}
        dataSource={rules}
        pagination={false}
        locale={{
          emptyText: (
            <div style={{ padding: '24px 0' }}>
              {loading ? <Spin size="small" /> : <Empty description="还没有周期任务规则" />}
            </div>
          ),
        }}
      />
      <RuleModal
        open={modalOpen}
        rule={editing}
        onCancel={() => setModalOpen(false)}
        onSaved={() => {
          setModalOpen(false)
          void load()
        }}
      />
    </Page>
  )
}
