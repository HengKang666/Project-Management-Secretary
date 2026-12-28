import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Alert, App, Button, Popconfirm, Space, Table, Tag } from 'antd'
import { PlusOutlined } from '@ant-design/icons'
import SectionShell from './SectionShell'
import {
  deleteMcpService,
  listMcpServices,
  readMcpResource,
  updateMcpService,
  type McpService,
} from '../../api/admin/mcp'

/** 工作台 → 业务系统：MCP 服务列表（普通管理表格）。 */
function fmtTime(iso?: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

function docCount(s: McpService): number {
  return (s.resources || []).filter((r) => /\/docs\//.test(r.uri)).length
}

export default function SystemsSection() {
  const { message } = App.useApp()
  const navigate = useNavigate()
  const [items, setItems] = useState<McpService[]>([])
  const [docCounts, setDocCounts] = useState<Record<string, number>>({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const list = await listMcpServices()
      setItems(list)
      // 文档可能只登记在数据包（suizhou://package）里，读一次数据包补文档数。
      void Promise.all(
        list.map(async (s) => {
          const base = docCount(s)
          const uri = (s.resources || []).find((r) => /package/i.test(r.uri))?.uri
          if (!uri) return [s.code, base] as const
          try {
            const r = await readMcpResource(s.code, uri)
            const p: any = r.json || {}
            const n = Array.isArray(p.docs) ? p.docs.length : Array.isArray(p.documents) ? p.documents.length : 0
            return [s.code, Math.max(base, n)] as const
          } catch {
            return [s.code, base] as const
          }
        })
      ).then((entries) => setDocCounts(Object.fromEntries(entries)))
    } catch (e) {
      setError(errMsg(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const toggle = async (s: McpService) => {
    setBusy(s.code)
    try {
      await updateMcpService(s.code, { enabled: !s.enabled })
      message.success(s.enabled ? `已停用「${s.name}」` : `已启用「${s.name}」`)
      await load()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setBusy('')
    }
  }

  const remove = async (s: McpService) => {
    setBusy(s.code)
    try {
      await deleteMcpService(s.code)
      message.success(`已删除「${s.name}」`)
      await load()
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setBusy('')
    }
  }

  return (
    <SectionShell
      title="业务系统"
      testid="workbench-systems"
      right={
        <Button
          type="primary"
          icon={<PlusOutlined />}
          onClick={() => navigate('/workbench/systems/new')}
          data-testid="sys-add"
        >
          接入新系统
        </Button>
      }
    >
      {error && (
        <Alert
          type="error"
          showIcon
          message={`业务系统加载失败：${error}`}
          action={
            <Button size="small" onClick={() => void load()}>
              重试
            </Button>
          }
          style={{ marginBottom: 12 }}
          data-testid="sys-list-error"
        />
      )}
      <Table<McpService>
        rowKey="code"
        size="middle"
        loading={loading}
        dataSource={items}
        pagination={false}
        scroll={{ x: 1000 }}
        locale={{ emptyText: '还没有接入业务系统' }}
        data-testid="sys-list"
        columns={[
          {
            title: '名称',
            dataIndex: 'name',
            render: (_, r) => (
              <Link to={`/workbench/systems/${encodeURIComponent(r.code)}`} data-testid={`sys-name-${r.code}`}>
                {r.name}
              </Link>
            ),
          },
          { title: '说明', dataIndex: 'description', render: (v) => v || '—' },
          { title: '负责人', dataIndex: 'owner', render: (v) => v || '—' },
          {
            title: '状态',
            dataIndex: 'enabled',
            width: 90,
            render: (v: boolean) => <Tag color={v ? 'green' : 'default'}>{v ? '已启用' : '已停用'}</Tag>,
          },
          { title: '工具数', dataIndex: 'tool_count', width: 80 },
          { title: '文档数', width: 80, render: (_, r) => docCounts[r.code] ?? docCount(r) },
          { title: '最近发现', dataIndex: 'last_discovery_at', width: 150, render: (v) => fmtTime(v) },
          {
            title: '操作',
            width: 220,
            render: (_, r) => (
              <Space size="small">
                <Link to={`/workbench/systems/${encodeURIComponent(r.code)}`} data-testid={`sys-view-${r.code}`}>
                  查看
                </Link>
                <Link to={`/workbench/systems/${encodeURIComponent(r.code)}/edit`} data-testid={`sys-edit-${r.code}`}>
                  编辑
                </Link>
                <Popconfirm
                  title={`${r.enabled ? '停用' : '启用'}「${r.name}」？`}
                  okText="确定"
                  cancelText="取消"
                  onConfirm={() => void toggle(r)}
                >
                  <Button type="link" size="small" style={{ padding: 0 }} loading={busy === r.code} data-testid={`sys-toggle-${r.code}`}>
                    {r.enabled ? '停用' : '启用'}
                  </Button>
                </Popconfirm>
                <Popconfirm
                  title={`删除「${r.name}」？工具配置会一并删除。`}
                  okText="删除"
                  cancelText="取消"
                  okButtonProps={{ danger: true }}
                  onConfirm={() => void remove(r)}
                >
                  <Button type="link" size="small" danger style={{ padding: 0 }} loading={busy === r.code} data-testid={`sys-delete-${r.code}`}>
                    删除
                  </Button>
                </Popconfirm>
              </Space>
            ),
          },
        ]}
      />
    </SectionShell>
  )
}
