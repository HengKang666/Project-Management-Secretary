import { useEffect, useMemo, useState } from 'react'
import { App, Button, Input, Select, Space, Switch, Table, Tag } from 'antd'
import {
  updateMcpToolConfig,
  type McpService,
  type McpTool,
  type McpToolConfig,
  type McpToolConfigPatch,
} from '../../api/admin/mcp'

/** 工具配置接口不可用时，用发现缓存里的工具字段拼出表格数据（只读展示/降级）。 */
export function toolConfigsFromService(svc: McpService): McpToolConfig[] {
  return (svc.tools || []).map((t: McpTool) => ({
    service_code: svc.code,
    tool_name: t.name,
    name: t.name,
    business_name: t.business_name || t.title || t.name,
    description: t.description || '',
    kind: t.kind === 'read' ? 'read' : 'write',
    enabled: !!t.enabled,
    confirm: (t.kind === 'read' ? 'read' : 'write') === 'write',
    readback_tool: t.readback_tool || '',
    readback_field: t.readback_field || '',
    last_called_at: t.last_called_at ?? null,
    discovered: true,
    title: t.title || '',
    mcp_description: t.mcp_description || '',
  }))
}

interface Draft {
  business_name: string
  description: string
  kind: 'read' | 'write'
  enabled: boolean
  readback_tool: string
  readback_field: string
}

interface Row {
  base: McpToolConfig
  draft: Draft
}

function toDraft(t: McpToolConfig): Draft {
  return {
    business_name: t.business_name || '',
    description: t.description || '',
    kind: t.kind === 'read' ? 'read' : 'write',
    enabled: !!t.enabled,
    readback_tool: t.readback_tool || '',
    readback_field: t.readback_field || '',
  }
}

function isDirty(r: Row): boolean {
  const a = r.base
  const b = r.draft
  return (
    (a.business_name || '') !== b.business_name ||
    (a.description || '') !== b.description ||
    (a.kind === 'read' ? 'read' : 'write') !== b.kind ||
    !!a.enabled !== b.enabled ||
    (a.readback_tool || '') !== b.readback_tool ||
    (a.readback_field || '') !== b.readback_field
  )
}

function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

function fmtTime(iso?: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

/** 工具配置表格：启用开关、业务名、给助手的说明、查/办、写需本人确认（固定）、回读、最近调用。 */
export default function ToolConfigTable({
  serviceCode,
  items,
  onSaved,
}: {
  serviceCode: string
  items: McpToolConfig[]
  onSaved?: (items: McpToolConfig[]) => void
}) {
  const { message } = App.useApp()
  const [rows, setRows] = useState<Row[]>([])
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    setRows(items.map((t) => ({ base: t, draft: toDraft(t) })))
  }, [items])

  const dirtyNames = useMemo(() => rows.filter(isDirty).map((r) => r.base.tool_name), [rows])

  const patch = (name: string, p: Partial<Draft>) => {
    setRows((prev) =>
      prev.map((r) => (r.base.tool_name === name ? { ...r, draft: { ...r.draft, ...p } } : r))
    )
  }

  const reset = () => setRows(items.map((t) => ({ base: t, draft: toDraft(t) })))

  const save = async () => {
    const targets = rows.filter(isDirty)
    if (targets.length === 0) return
    setSaving(true)
    const okNames: string[] = []
    const errors: string[] = []
    const saved: McpToolConfig[] = []
    for (const r of targets) {
      const d = r.draft
      const payload: McpToolConfigPatch = {
        business_name: d.business_name,
        description: d.description,
        kind: d.kind,
        enabled: d.enabled,
        readback_tool: d.kind === 'write' ? d.readback_tool : '',
        readback_field: d.kind === 'write' ? d.readback_field : '',
      }
      try {
        const updated = await updateMcpToolConfig(serviceCode, r.base.tool_name, payload)
        saved.push(updated)
        okNames.push(r.base.tool_name)
      } catch (e) {
        errors.push(`${r.base.tool_name}：${errMsg(e)}`)
      }
    }
    if (okNames.length > 0) {
      const savedMap = new Map(saved.map((t) => [t.tool_name, t]))
      const nextRows = rows.map((r) => {
        const up = savedMap.get(r.base.tool_name)
        return up ? { base: up, draft: toDraft(up) } : r
      })
      setRows(nextRows)
      message.success(`已保存 ${okNames.length} 个工具`)
      onSaved?.(nextRows.map((r) => r.base))
    }
    if (errors.length > 0) {
      message.error(`保存失败：${errors[0]}`)
    }
    setSaving(false)
  }

  return (
    <Space direction="vertical" size={8} style={{ width: '100%' }}>
      <Space>
        <Button
          type="primary"
          onClick={() => void save()}
          loading={saving}
          disabled={dirtyNames.length === 0}
          data-testid="tool-save"
        >
          保存修改{dirtyNames.length > 0 ? `（${dirtyNames.length}）` : ''}
        </Button>
        <Button onClick={reset} disabled={dirtyNames.length === 0} data-testid="tool-reset">
          撤销修改
        </Button>
      </Space>
      <Table<Row>
        rowKey={(r) => r.base.tool_name}
        size="small"
        pagination={false}
        dataSource={rows}
        scroll={{ x: 1190 }}
        locale={{ emptyText: '没有工具。先点「刷新发现」。' }}
        data-testid="tool-table"
        columns={[
          {
            title: '启用',
            width: 70,
            render: (_, r) => (
              <Switch
                size="small"
                checked={r.draft.enabled}
                onChange={(v) => patch(r.base.tool_name, { enabled: v })}
                data-testid={`tool-enabled-${r.base.tool_name}`}
              />
            ),
          },
          {
            title: '工具',
            width: 170,
            render: (_, r) => (
              <Space size={4} wrap>
                <code>{r.base.tool_name}</code>
                {r.base.discovered === false && <Tag color="orange">未发现</Tag>}
                {isDirty(r) && <Tag color="blue">未保存</Tag>}
              </Space>
            ),
          },
          {
            title: '业务名',
            width: 140,
            render: (_, r) => (
              <Input
                size="small"
                value={r.draft.business_name}
                placeholder={r.base.title || r.base.tool_name}
                onChange={(e) => patch(r.base.tool_name, { business_name: e.target.value })}
                data-testid={`tool-business-${r.base.tool_name}`}
              />
            ),
          },
          {
            title: '给助手的说明',
            width: 200,
            render: (_, r) => (
              <Input
                size="small"
                value={r.draft.description}
                placeholder={r.base.mcp_description || '做什么、什么时候用'}
                onChange={(e) => patch(r.base.tool_name, { description: e.target.value })}
                data-testid={`tool-desc-${r.base.tool_name}`}
              />
            ),
          },
          {
            title: '查 / 办',
            width: 90,
            render: (_, r) => (
              <Select
                size="small"
                style={{ width: 84 }}
                value={r.draft.kind}
                options={[
                  { value: 'read', label: '查' },
                  { value: 'write', label: '办' },
                ]}
                onChange={(v: 'read' | 'write') => patch(r.base.tool_name, { kind: v })}
                data-testid={`tool-kind-${r.base.tool_name}`}
              />
            ),
          },
          {
            title: '写需本人确认',
            width: 110,
            render: (_, r) =>
              r.draft.kind === 'write' ? <Tag color="orange">需本人确认</Tag> : <span>—</span>,
          },
          {
            title: '回读工具',
            width: 140,
            render: (_, r) => (
              <Input
                size="small"
                value={r.draft.readback_tool}
                disabled={r.draft.kind !== 'write'}
                placeholder="写后回读用哪个工具"
                onChange={(e) => patch(r.base.tool_name, { readback_tool: e.target.value })}
                data-testid={`tool-readback-tool-${r.base.tool_name}`}
              />
            ),
          },
          {
            title: '回读字段',
            width: 140,
            render: (_, r) => (
              <Input
                size="small"
                value={r.draft.readback_field}
                disabled={r.draft.kind !== 'write'}
                placeholder="多个用逗号分隔"
                onChange={(e) => patch(r.base.tool_name, { readback_field: e.target.value })}
                data-testid={`tool-readback-field-${r.base.tool_name}`}
              />
            ),
          },
          {
            title: '最近调用',
            width: 130,
            render: (_, r) => fmtTime(r.base.last_called_at),
          },
        ]}
      />
    </Space>
  )
}
