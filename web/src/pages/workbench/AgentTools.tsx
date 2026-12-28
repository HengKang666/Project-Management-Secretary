import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Alert, Button, Table, Tag } from 'antd'
import { listMcpServices } from '../../api/admin/mcp'

interface ToolRow {
  key: string
  tool: string
  business_name: string
  kind: string
  service: string
  confirm: boolean
  last_called_at?: string | null
}

function fmtTime(iso?: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

/** 工作台 → 智能体 → 工具：助手当前可用（已启用）的工具，只读；改工具去业务系统。 */
export default function AgentTools() {
  const [rows, setRows] = useState<ToolRow[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const services = await listMcpServices()
      const out: ToolRow[] = []
      for (const s of services) {
        if (!s.enabled) continue
        for (const t of s.tools || []) {
          if (!t.enabled) continue
          out.push({
            key: `${s.code}:${t.name}`,
            tool: t.name,
            business_name: t.business_name || t.title || t.name,
            kind: t.kind === 'read' ? 'read' : 'write',
            service: s.name,
            confirm: t.kind !== 'read',
            last_called_at: t.last_called_at,
          })
        }
      }
      setRows(out)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  return (
    <div data-testid="agent-tools">
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 12 }}
        message={
          <span>
            工具由业务系统提供；启用、停用或修改请到 <Link to="/workbench/systems">业务系统</Link>。
          </span>
        }
      />
      {error && (
        <Alert
          type="error"
          showIcon
          message={`工具加载失败：${error}`}
          style={{ marginBottom: 12 }}
          action={
            <Button size="small" onClick={() => void load()}>
              重试
            </Button>
          }
          data-testid="agent-tools-error"
        />
      )}
      <Table<ToolRow>
        rowKey="key"
        size="middle"
        loading={loading}
        dataSource={rows}
        pagination={false}
        scroll={{ x: 760 }}
        locale={{ emptyText: '还没有启用的工具' }}
        columns={[
          {
            title: '业务名',
            dataIndex: 'business_name',
            render: (v: string) => v || '—',
          },
          {
            title: '查 / 办',
            dataIndex: 'kind',
            width: 100,
            render: (v: string) => (v === 'read' ? <Tag color="blue">查</Tag> : <Tag color="orange">办</Tag>),
          },
          { title: '所属系统', dataIndex: 'service', render: (v: string) => v || '—' },
          {
            title: '是否需本人确认',
            dataIndex: 'confirm',
            width: 150,
            render: (v: boolean) => (v ? <Tag color="orange">需本人确认</Tag> : <span>—</span>),
          },
          {
            title: '最近调用',
            dataIndex: 'last_called_at',
            width: 170,
            render: (v?: string | null) => fmtTime(v),
          },
        ]}
      />
    </div>
  )
}
