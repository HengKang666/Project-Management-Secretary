import { useEffect, useRef, useState } from 'react'
import { DatePicker, Input, Modal, Select, Typography } from 'antd'
import dayjs, { type Dayjs } from 'dayjs'
import type { Task, TaskEditPatch, TaskPriority } from './model'
import { employeeApi, priorityWire } from './chatApi'

const PRIORITIES: { value: TaskPriority; label: string }[] = [
  { value: '高', label: '高' },
  { value: '中', label: '中' },
  { value: '低', label: '低' },
]

type OwnerOpt = { value: string; label: string; name: string }

/**
 * 「改一下」任务：接真实接口时弹窗吐的是后端 patch（due 走 RFC3339、priority 走 high/mid/low），
 * 演示模式下退回成自由文本，行为与原来一致。
 */
export default function TaskEditModal({
  task,
  live,
  onCancel,
  onSave,
}: {
  task: Task | null
  live: boolean
  onCancel: () => void
  onSave: (wire: TaskEditPatch, dueText: string) => void
}) {
  const [title, setTitle] = useState('')
  const [priority, setPriority] = useState<TaskPriority>('中')
  const [due, setDue] = useState('')
  const [dueAt, setDueAt] = useState<Dayjs | null>(null)
  const [standard, setStandard] = useState('')
  const [method, setMethod] = useState('')
  /** 改派：搜业务库员工 */
  const [owner, setOwner] = useState<{ id: string; name: string } | null>(null)
  const [ownerOpts, setOwnerOpts] = useState<OwnerOpt[]>([])
  const [ownerSearching, setOwnerSearching] = useState(false)
  const ownerSeq = useRef(0)
  const ownerTimer = useRef<number>(0)

  useEffect(() => {
    if (!task) return
    setTitle(task.title)
    setPriority(task.priority)
    setDue(task.due)
    setDueAt(task.dueRaw ? dayjs(task.dueRaw) : null)
    setStandard(task.standard)
    setMethod(task.method)
    setOwner(task.ownerId ? { id: task.ownerId, name: task.owner } : null)
    setOwnerOpts(
      task.ownerId ? [{ value: task.ownerId, label: `${task.owner}（${task.ownerId}）`, name: task.owner }] : []
    )
  }, [task])

  /** 输入姓名/工号搜人（300ms 防抖），选中后改派 */
  const searchOwner = (kw: string) => {
    window.clearTimeout(ownerTimer.current)
    const q = kw.trim()
    if (!q) return
    setOwnerSearching(true)
    ownerTimer.current = window.setTimeout(() => {
      const id = ++ownerSeq.current
      employeeApi
        .search(q, 10)
        .then((r) => {
          if (id !== ownerSeq.current) return
          setOwnerOpts(
            (r.items ?? []).map((e) => ({
              value: e.login,
              label: `${e.name || e.login}（${e.login}）`,
              name: e.name || e.login,
            }))
          )
        })
        .catch(() => setOwnerOpts([]))
        .finally(() => setOwnerSearching(false))
    }, 300)
  }

  const save = () => {
    if (!task) return
    const wire: TaskEditPatch = {
      title: title.trim() || task.title,
      priority: priorityWire(priority),
      standard: standard.trim() || task.standard,
      done_way: method.trim() || task.method,
    }
    if (live) wire.due = dueAt ? dueAt.format('YYYY-MM-DDTHH:mm:ssZ') : null
    if (owner && owner.id) wire.owner = { id: owner.id, name: owner.name }
    onSave(wire, due)
  }

  return (
    <Modal open={!!task} title="改一下任务" okText="保存" cancelText="取消" onOk={save} onCancel={onCancel} width={460}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 12, paddingTop: 4 }}>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            标题
          </Typography.Text>
          <Input value={title} onChange={(e) => setTitle(e.target.value)} />
        </div>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            派给谁
          </Typography.Text>
          <Select
            showSearch
            allowClear
            value={owner?.id}
            placeholder="搜姓名或工号改派，如：张三 / GD20260418001"
            filterOption={false}
            onSearch={searchOwner}
            onChange={(v?: string) => {
              if (!v) {
                setOwner(null)
                return
              }
              const hit = ownerOpts.find((o) => o.value === v)
              if (hit) setOwner({ id: hit.value, name: hit.name })
            }}
            options={ownerOpts}
            notFoundContent={ownerSearching ? '搜索中…' : '输入姓名或工号搜索'}
            style={{ width: '100%' }}
          />
        </div>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            优先级
          </Typography.Text>
          <Select<TaskPriority>
            value={priority}
            onChange={(v) => setPriority(v)}
            style={{ width: '100%' }}
            options={PRIORITIES}
          />
        </div>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            完成时间
          </Typography.Text>
          {live ? (
            <DatePicker
              showTime={{ format: 'HH:mm' }}
              format="YYYY-MM-DD HH:mm"
              style={{ width: '100%' }}
              value={dueAt}
              onChange={(v) => setDueAt(v)}
              placeholder="选一个截止时间，清空 = 未定"
              allowClear
            />
          ) : (
            <Input value={due} onChange={(e) => setDue(e.target.value)} placeholder="如：明天 18:00" />
          )}
        </div>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            完成标准
          </Typography.Text>
          <Input.TextArea value={standard} onChange={(e) => setStandard(e.target.value)} autoSize={{ minRows: 2, maxRows: 3 }} />
        </div>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            完成方式
          </Typography.Text>
          <Input.TextArea value={method} onChange={(e) => setMethod(e.target.value)} autoSize={{ minRows: 2, maxRows: 3 }} />
        </div>
      </div>
    </Modal>
  )
}
