import { useEffect, useState } from 'react'
import { Button, Form, Input, Radio, Space, Tabs, Typography, message } from 'antd'
import Page from '../components/ui/Page'
import { useTab } from '../components/ui/useTab'
import { setUiPrefs, uiPrefs } from '../components/ui/prefs'
import type { UiPrefs } from '../components/ui/prefs'
import { useAuth } from '../store/auth'
import { meApi } from '../api'

const { Text } = Typography

const ROLE_LABEL: Record<string, string> = { admin: '管理员', user: '普通员工' }

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div style={{ display: 'flex', gap: 12, padding: '10px 0', borderBottom: '1px solid #f0f0f0' }}>
      <div style={{ width: 120, flex: '0 0 120px', textAlign: 'right', paddingTop: 2 }}>
        <Text strong>{label}</Text>
      </div>
      <div style={{ flex: 1, minWidth: 0 }}>
        {children}
        {hint ? (
          <div style={{ marginTop: 4 }}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              {hint}
            </Text>
          </div>
        ) : null}
      </div>
    </div>
  )
}

/** 账号资料：只读，权威在人力资源系统。 */
function AccountTab() {
  const { user, roles } = useAuth()
  return (
    <div>
      <Field label="姓名">{user?.display_name || '—'}</Field>
      <Field label="账号">{user?.username || '—'}</Field>
      <Field label="角色">
        {(roles ?? []).map((r) => (
          <Text key={r} style={{ marginRight: 8 }}>
            {ROLE_LABEL[r] ?? r}
          </Text>
        ))}
      </Field>
      <Field label="改密码" hint="账号与口令由人力资源系统维护，这里改不了">
        <Text type="secondary">—</Text>
      </Field>
    </div>
  )
}

/** 对话偏好：回答风格与身份补充，只对自己生效。 */
function ChatTab() {
  const [form] = Form.useForm()
  const [saving, setSaving] = useState(false)
  const [loaded, setLoaded] = useState(false)

  useEffect(() => {
    meApi
      .prefs()
      .then((r) => {
        form.setFieldsValue(r.prefs ?? {})
        setLoaded(true)
      })
      .catch((e) => message.error((e as Error).message || '偏好读不出来'))
  }, [form])

  const save = async () => {
    const v = await form.validateFields()
    setSaving(true)
    try {
      const r = await meApi.savePrefs(v)
      if (r?.error) message.error(r.error)
      else message.success('已保存，下一轮对话生效')
    } catch (e) {
      message.error((e as Error).message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Form form={form} layout="vertical">
      <Form.Item
        name="answer_style"
        label="回答风格"
        extra="留空就用全站默认。只对你自己的对话生效。"
      >
        <Input.TextArea
          maxLength={500}
          showCount
          autoSize={{ minRows: 3, maxRows: 8 }}
          placeholder="例：先说结论，再列要点，不超过五句。"
        />
      </Form.Item>
      <Form.Item name="persona" label="身份补充" extra="追加在全站身份之后，不替换它。留空就不加。">
        <Input.TextArea
          maxLength={800}
          showCount
          autoSize={{ minRows: 2, maxRows: 6 }}
          placeholder="例：回答时优先提醒风险，别只报喜。"
        />
      </Form.Item>
      <Space>
        <Button type="primary" loading={saving} disabled={!loaded} onClick={() => void save()}>
          保存
        </Button>
        <Text type="secondary" style={{ fontSize: 12 }}>
          公文格式、口径、模板属于公司规定，不放这里。
        </Text>
      </Space>
    </Form>
  )
}

function LookTab() {
  const [p, setP] = useState<UiPrefs>(uiPrefs())
  const apply = (next: UiPrefs) => {
    setP(next)
    setUiPrefs(next)
  }
  return (
    <div>
      <Field label="侧栏">
        <Radio.Group
          value={p.sider}
          onChange={(e) => apply({ ...p, sider: e.target.value })}
          options={[
            { label: '深色', value: 'dark' },
            { label: '浅色', value: 'light' },
          ]}
          optionType="button"
        />
      </Field>
      <Field label="字号">
        <Radio.Group
          value={p.font}
          onChange={(e) => apply({ ...p, font: e.target.value })}
          options={[
            { label: '小 13', value: 13 },
            { label: '中 14', value: 14 },
            { label: '大 15', value: 15 },
          ]}
          optionType="button"
        />
      </Field>
      <Text type="secondary" style={{ fontSize: 12 }}>
        外观只存在这台机器的浏览器里。
      </Text>
    </div>
  )
}

/** 我的设置（2026-12-03）：只放个人那一份 —— 账号、对话偏好、界面。 */
export default function MySettings() {
  const [tab, setTab] = useTab('chat', ['account', 'chat', 'look'])
  return (
    <Page title="我的设置">
      <div style={{ background: '#fff', borderRadius: 8, padding: 16, maxWidth: 860 }}>
        <Tabs
          activeKey={tab}
          onChange={setTab}
          items={[
            { key: 'account', label: '账号', children: <AccountTab /> },
            { key: 'chat', label: '对话偏好', children: <ChatTab /> },
            { key: 'look', label: '界面', children: <LookTab /> },
          ]}
        />
      </div>
    </Page>
  )
}
