import { useState } from 'react'
import { Input, Modal, Tag, Typography } from 'antd'
import type { ApiEmployee } from './chatApi'
import EmployeePicker from './EmployeePicker'

export default function NewGroupModal({
  open,
  onCancel,
  onCreate,
}: {
  open: boolean
  onCancel: () => void
  onCreate: (name: string, logins: string[]) => Promise<void>
}) {
  const [name, setName] = useState('')
  const [selected, setSelected] = useState<ApiEmployee[]>([])
  const [err, setErr] = useState('')
  const [saving, setSaving] = useState(false)

  const close = () => {
    setName('')
    setSelected([])
    setErr('')
    onCancel()
  }

  const addDirect = (login: string) => {
    const v = login.trim()
    if (!v) return
    setSelected((prev) =>
      prev.some((s) => s.login === v)
        ? prev
        : [...prev, { login: v, name: '', dept_id: null, employee_id: null }]
    )
    setErr('')
  }

  const toggle = (emp: ApiEmployee, on: boolean) => {
    setSelected((prev) => (on ? [...prev, emp] : prev.filter((s) => s.login !== emp.login)))
    setErr('')
  }

  const ok = async () => {
    const n = name.trim()
    if (!n) {
      setErr('群名不能为空')
      return
    }
    setSaving(true)
    setErr('')
    try {
      await onCreate(n, selected.map((s) => s.login))
      setName('')
      setSelected([])
    } catch (e: any) {
      setErr(e?.message || '建群失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal open={open} title="新建群" okText="建群" cancelText="取消" confirmLoading={saving} onOk={ok} onCancel={close} width={480}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 12, paddingTop: 4 }}>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            群名
          </Typography.Text>
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="如：预算执行推进会" />
        </div>
        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            成员（搜人名或登录名勾选，可多选）
          </Typography.Text>
          <EmployeePicker
            mode="multi"
            busy={saving}
            selected={selected.map((s) => s.login)}
            onToggle={toggle}
            onAddLogin={addDirect}
          />
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, minHeight: 24 }}>
          {selected.length === 0 && <span className="kb-hint">还没选人，群里只有你</span>}
          {selected.map((s) => (
            <Tag
              key={s.login}
              closable
              color="blue"
              onClose={(e) => {
                e.preventDefault()
                toggle(s, false)
              }}
            >
              {s.name || s.login}
            </Tag>
          ))}
        </div>
        {err && <div style={{ color: '#cf1322', fontSize: 12 }}>{err}</div>}
      </div>
    </Modal>
  )
}
