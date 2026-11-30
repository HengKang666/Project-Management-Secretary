import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Card, Drawer, Input, Space, Switch, Tabs, Typography, message } from 'antd'
import type { ApiError } from '../api/client'
import { flowApi } from '../api/flows'
import type { DocProblem, FlowDetail, WfSpec } from '../api/flows'
import SpecForm from './FlowSpecForm'

const { Text } = Typography

const asProblems = (e: unknown): DocProblem[] => {
  const err = e as ApiError
  const list = Array.isArray(err?.errors) ? (err.errors as DocProblem[]) : []
  return list.filter((x) => x && typeof x === 'object')
}

/**
 * 工作流编辑：文档与五段配置两个页签，改哪个都行，保存就生效。
 *
 * 文档改了 → 模型翻成五段，五段页签跟着变；五段改了 → 文档按配置重写。
 * 启用了才允许定时任务挂上它跑；运行由定时任务那边决定。
 */
export default function FlowEditor({ flowId, onClose, onSaved }: {
  flowId: number
  onClose: () => void
  onSaved: () => void
}) {
  const [name, setName] = useState('')
  const [enabled, setEnabled] = useState(false)
  const [doc, setDoc] = useState('')
  const [spec, setSpec] = useState<WfSpec | null>(null)
  const [problems, setProblems] = useState<DocProblem[]>([])
  const [warnings, setWarnings] = useState<DocProblem[]>([])
  const [tab, setTab] = useState('doc')
  const [busy, setBusy] = useState('')

  const apply = (d: FlowDetail) => {
    setName(d.name)
    setEnabled(d.enabled)
    setDoc(d.doc || '')
    setSpec(d.spec)
    setProblems([])
    setWarnings(d.warnings || [])
  }

  const load = useCallback(async () => {
    try {
      apply(await flowApi.get(flowId))
    } catch (e) { message.error((e as Error).message) }
  }, [flowId])

  useEffect(() => { void load() }, [load])

  const fail = (e: unknown) => {
    const list = asProblems(e)
    setProblems(list)
    message.error(list.length ? list[0].message : (e as Error).message)
  }

  const saveDoc = async () => {
    setBusy('doc')
    try {
      const d = await flowApi.saveDoc(flowId, doc)
      apply(d)
      message.success('文档已保存，五段配置同步好了')
      onSaved()
    } catch (e) { fail(e) } finally { setBusy('') }
  }

  const saveSpec = async () => {
    if (!spec) return
    setBusy('spec')
    try {
      const d = await flowApi.saveSpec(flowId, spec)
      apply(d)
      message.success('五段配置已保存，文档同步重写好了')
      onSaved()
    } catch (e) { fail(e) } finally { setBusy('') }
  }

  const toggle = async (v: boolean) => {
    setBusy('enable')
    try {
      const d = await flowApi.save(flowId, { enabled: v })
      apply(d)
      message.success(v ? '已启用，定时任务可以挂它了' : '已停用，定时任务不会再跑它')
      onSaved()
    } catch (e) {
      setEnabled(!v)
      fail(e)
    } finally { setBusy('') }
  }

  const rename = async () => {
    try {
      apply(await flowApi.save(flowId, { name }))
      onSaved()
    } catch (e) { message.error((e as Error).message) }
  }

  return (
    <Drawer open width={1240} onClose={onClose} destroyOnClose
      title={<Space wrap>
        <Input value={name} style={{ width: 300 }} onChange={(e) => setName(e.target.value)}
          onBlur={() => void rename()} />
        <Space size={4}>
          <Switch size="small" checked={enabled} loading={busy === 'enable'}
            onChange={(v) => void toggle(v)} />
          <Text type="secondary">{enabled ? '已启用' : '未启用'}</Text>
        </Space>
      </Space>}>
      <Problems list={problems} />
      <Problems list={warnings} warn />
      <Tabs activeKey={tab} onChange={setTab} destroyInactiveTabPane items={[
        {
          key: 'doc',
          label: '文档',
          children: (
            <Card size="small" title="用中文写清取数、计算、判断、回填" extra={
              <Button type="primary" loading={busy === 'doc'} onClick={() => void saveDoc()}>保存</Button>
            }>
              <Input.TextArea value={doc} onChange={(e) => setDoc(e.target.value)}
                autoSize={{ minRows: 30, maxRows: 46 }}
                style={{ fontSize: 13, lineHeight: 1.75 }} />
            </Card>
          ),
        },
        {
          key: 'spec',
          label: '五段配置',
          children: (
            <Card size="small" extra={
              <Button type="primary" loading={busy === 'spec'} onClick={() => void saveSpec()}>保存</Button>
            }>
              {spec
                ? <SpecForm spec={spec} errors={problems}
                  onChange={setSpec} />
                : null}
            </Card>
          ),
        },
      ]} />
    </Drawer>
  )
}

function Problems({ list, warn }: { list: DocProblem[]; warn?: boolean }) {
  if (!list.length) return null
  return (
    <Alert type={warn ? 'info' : 'warning'} showIcon style={{ marginBottom: 12 }}
      message={warn ? '这几个名字库里没有，已经按对得上的处理' : `还有 ${list.length} 处对不上，改完再存`}
      description={
        <Space direction="vertical" size={2}>
          {list.map((p, i) => (
            <Text key={i}>
              {p.section_label ? `${p.section_label}：` : ''}{p.message}
              {p.hint ? <Text type="secondary">（{p.hint}）</Text> : null}
            </Text>
          ))}
        </Space>
      } />
  )
}
