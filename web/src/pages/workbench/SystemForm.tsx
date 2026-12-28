import { useCallback, useEffect, useState } from 'react'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import { Alert, App, Button, Empty, Form, Input, Select, Space, Spin, Switch, Typography } from 'antd'
import SectionShell from './SectionShell'
import ToolConfigTable, { toolConfigsFromService } from './ToolConfigTable'
import {
  createMcpService,
  getMcpService,
  listMcpToolConfigs,
  refreshMcpService,
  updateMcpService,
  type McpService,
  type McpToolConfig,
} from '../../api/admin/mcp'

interface FormValues {
  code: string
  name: string
  description?: string
  owner?: string
  endpoint: string
  auth_mode: 'user_delegated' | 'none'
  enabled: boolean
}

function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

/** 工作台 → 业务系统：接入新系统 / 编辑（普通表单；保存后自动刷新发现并展示工具配置）。 */
export default function SystemForm() {
  const { code } = useParams()
  const isNew = !code
  const navigate = useNavigate()
  const location = useLocation()
  const { message } = App.useApp()
  const [form] = Form.useForm<FormValues>()

  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [saving, setSaving] = useState(false)
  const [service, setService] = useState<McpService | null>(null)
  const [tools, setTools] = useState<McpToolConfig[]>([])
  const [refreshNote, setRefreshNote] = useState(
    () => String((location.state as { refreshNote?: string } | null)?.refreshNote || '')
  )
  const [refreshError, setRefreshError] = useState('')

  const load = useCallback(async () => {
    if (!code) {
      setLoading(false)
      setLoadError('')
      setService(null)
      setTools([])
      form.setFieldsValue({
        code: '',
        name: '',
        description: '',
        owner: '',
        endpoint: '',
        auth_mode: 'user_delegated',
        enabled: true,
      })
      return
    }
    setLoading(true)
    setLoadError('')
    try {
      const svc = await getMcpService(code)
      setService(svc)
      form.setFieldsValue({
        code: svc.code,
        name: svc.name,
        description: svc.description || '',
        owner: svc.owner || '',
        endpoint: svc.endpoint,
        auth_mode: svc.auth_mode === 'none' ? 'none' : 'user_delegated',
        enabled: svc.enabled,
      })
      try {
        setTools(await listMcpToolConfigs(code))
      } catch {
        setTools(toolConfigsFromService(svc))
      }
    } catch (e) {
      setLoadError(errMsg(e))
    } finally {
      setLoading(false)
    }
  }, [code, form])

  useEffect(() => {
    void load()
  }, [load])

  const doRefresh = async (svcCode: string, svc: McpService): Promise<string> => {
    setRefreshNote('')
    setRefreshError('')
    try {
      const r = await refreshMcpService(svcCode)
      const added = r.diff?.added?.length || 0
      const changed = r.diff?.changed?.length || 0
      const removed = r.diff?.removed?.length || 0
      const note =
        `已刷新发现：${r.tools.length} 个工具、${r.resources.length} 个资源` +
        (added || changed || removed ? `（新增 ${added} / 变更 ${changed} / 消失 ${removed}）` : '')
      setRefreshNote(note)
      try {
        setTools(await listMcpToolConfigs(svcCode))
      } catch {
        setTools(toolConfigsFromService({ ...svc, ...r.service, tools: r.tools, resources: r.resources }))
      }
      return note
    } catch (e) {
      setRefreshError(errMsg(e))
      try {
        setTools(await listMcpToolConfigs(svcCode))
      } catch {
        /* 保持现有工具列表 */
      }
      return ''
    }
  }

  const handleSave = async (v: FormValues) => {
    setSaving(true)
    setRefreshNote('')
    setRefreshError('')
    try {
      if (isNew) {
        const svc = await createMcpService({
          code: v.code.trim(),
          name: v.name.trim(),
          description: v.description || '',
          owner: v.owner || '',
          endpoint: v.endpoint.trim(),
          auth_mode: v.auth_mode,
          enabled: v.enabled,
        })
        message.success('已保存')
        setService(svc)
        const note = await doRefresh(svc.code, svc)
        navigate(`/workbench/systems/${encodeURIComponent(svc.code)}/edit`, {
          replace: true,
          state: { refreshNote: note },
        })
      } else {
        const svc = await updateMcpService(code as string, {
          name: v.name.trim(),
          description: v.description || '',
          owner: v.owner || '',
          endpoint: v.endpoint.trim(),
          auth_mode: v.auth_mode,
          enabled: v.enabled,
        })
        setService(svc)
        message.success('已保存')
        await doRefresh(code as string, svc)
      }
    } catch (e) {
      message.error(errMsg(e))
    } finally {
      setSaving(false)
    }
  }

  const title = isNew ? '接入新系统' : '编辑业务系统'

  if (loading) {
    return (
      <SectionShell title={title} testid="workbench-systems">
        <Spin />
      </SectionShell>
    )
  }

  if (loadError) {
    return (
      <SectionShell title={title} testid="workbench-systems">
        <Alert
          type="error"
          showIcon
          message={`业务系统加载失败：${loadError}`}
          action={
            <Button size="small" onClick={() => void load()}>
              重试
            </Button>
          }
          data-testid="sys-form-error"
        />
      </SectionShell>
    )
  }

  return (
    <SectionShell
      title={title}
      testid="workbench-systems"
      right={
        <Link to="/workbench/systems" data-testid="sys-form-back">
          返回业务系统
        </Link>
      }
    >
      <Form
        form={form}
        layout="vertical"
        style={{ maxWidth: 760 }}
        initialValues={{ auth_mode: 'user_delegated', enabled: true }}
        onFinish={(v) => void handleSave(v)}
        data-testid="sys-form"
      >
        <Form.Item
          label="系统标识"
          name="code"
          rules={[
            { required: true, message: '请输入系统标识' },
            { pattern: /^[A-Za-z0-9_-]{1,64}$/, message: '只允许字母、数字、下划线和短横线，最长 64 位' },
          ]}
        >
          <Input disabled={!isNew} placeholder="例如 suizhou" data-testid="sys-form-code" />
        </Form.Item>
        <Form.Item label="名称" name="name" rules={[{ required: true, message: '请输入名称' }]}>
          <Input placeholder="例如 随州供电业务系统" data-testid="sys-form-name" />
        </Form.Item>
        <Form.Item label="说明" name="description">
          <Input.TextArea rows={2} data-testid="sys-form-description" />
        </Form.Item>
        <Form.Item label="负责人" name="owner">
          <Input data-testid="sys-form-owner" />
        </Form.Item>
        <Form.Item
          label="MCP 地址"
          name="endpoint"
          rules={[
            { required: true, message: '请输入 MCP 地址' },
            { pattern: /^https?:\/\/.+/, message: '请输入完整的 http(s) 地址' },
          ]}
        >
          <Input placeholder="http://127.0.0.1:8310/mcp" data-testid="sys-form-endpoint" />
        </Form.Item>
        <Form.Item label="认证方式" name="auth_mode" rules={[{ required: true, message: '请选择认证方式' }]}>
          <Select
            options={[
              { value: 'user_delegated', label: '当前用户随州登录态' },
              { value: 'none', label: '无' },
            ]}
            data-testid="sys-form-auth"
          />
        </Form.Item>
        <Form.Item label="启用" name="enabled" valuePropName="checked">
          <Switch data-testid="sys-form-enabled" />
        </Form.Item>
        <Space>
          <Button type="primary" htmlType="submit" loading={saving} data-testid="sys-form-save">
            保存并刷新发现
          </Button>
          <Button onClick={() => navigate('/workbench/systems')}>取消</Button>
        </Space>
      </Form>

      <div style={{ marginTop: 20 }}>
        {refreshNote && (
          <Alert type="success" showIcon message={refreshNote} style={{ marginBottom: 12 }} data-testid="sys-form-refresh-note" />
        )}
        {refreshError && (
          <Alert
            type="error"
            showIcon
            message={`刷新发现失败：${refreshError}`}
            style={{ marginBottom: 12 }}
            data-testid="sys-form-refresh-error"
          />
        )}
        {!isNew && (
          <>
            <Typography.Title level={5}>工具配置</Typography.Title>
            {tools.length === 0 ? (
              <Empty description="还没有发现工具。保存后会自动刷新发现。" />
            ) : (
              <ToolConfigTable serviceCode={code as string} items={tools} onSaved={setTools} />
            )}
          </>
        )}
      </div>
    </SectionShell>
  )
}
