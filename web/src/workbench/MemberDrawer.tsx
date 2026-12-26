import { useState } from 'react'
import { Avatar, Button, Drawer, Tag } from 'antd'
import { UserOutlined } from '@ant-design/icons'
import type { ApiMember } from './chatApi'
import EmployeePicker from './EmployeePicker'

export default function MemberDrawer({
  open,
  convName,
  members,
  me,
  canManage,
  onClose,
  onAdd,
  onRemove,
}: {
  open: boolean
  convName: string
  members: ApiMember[]
  me: string
  canManage: boolean
  onClose: () => void
  onAdd: (logins: string[]) => Promise<void>
  onRemove: (login: string) => Promise<void>
}) {
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  const add = async (logins: string[]) => {
    const list = logins.map((s) => s.trim()).filter(Boolean)
    if (!list.length) return
    setBusy(true)
    setErr('')
    try {
      await onAdd(list)
    } catch (e: any) {
      setErr(e?.message || '加人失败')
    } finally {
      setBusy(false)
    }
  }

  const remove = async (who: string) => {
    setBusy(true)
    setErr('')
    try {
      await onRemove(who)
    } catch (e: any) {
      setErr(e?.message || '移除失败')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Drawer title={`${convName} · ${members.length} 人`} width={380} open={open} onClose={onClose}>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
        {members.map((m) => (
          <div key={m.login} className="wb-member">
            <Avatar size={28} icon={<UserOutlined />} style={{ background: m.role === 'owner' ? '#1677ff' : '#bfbfbf' }} />
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: 13 }}>
                {m.name || m.login}
                {m.role === 'owner' && (
                  <Tag color="blue" style={{ marginInlineStart: 6 }}>
                    群主
                  </Tag>
                )}
              </div>
              <div className="kb-hint">{m.login}</div>
            </div>
            {canManage && m.login !== me && (
              <Button size="small" type="text" danger loading={busy} onClick={() => void remove(m.login)}>
                移除
              </Button>
            )}
          </div>
        ))}
      </div>

      {canManage && (
        <div style={{ marginTop: 16 }}>
          <div className="kb-hint" style={{ marginBottom: 6 }}>
            加人：搜业务库员工，或手输登录名回车
          </div>
          <EmployeePicker
            mode="single"
            exclude={members.map((m) => m.login)}
            busy={busy}
            onAddLogin={(login) => void add([login])}
          />
        </div>
      )}
      {err && <div style={{ color: '#cf1322', fontSize: 12, marginTop: 8 }}>{err}</div>}
    </Drawer>
  )
}
