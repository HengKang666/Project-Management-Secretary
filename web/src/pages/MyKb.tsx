import { useCallback, useEffect, useState } from 'react'
import { Button, Popconfirm, Space, Table, Tag, Tooltip, Typography, Upload, message } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { InboxOutlined } from '@ant-design/icons'
import Page from '../components/ui/Page'
import { docApi, meApi } from '../api'

const { Text } = Typography

type Doc = {
  id: number
  filename: string
  ext?: string
  size?: number
  parse_status?: string
  chunks?: number
  type?: string
  created_at?: string
}

/**
 * 我的资料库（2026-12-03）：本人上传的资料与规则。
 * 规则（rule）每轮注入，资料（doc）只在检索时出现；两份都只对本人可见。
 */
export default function MyKb() {
  const [kb, setKb] = useState<any>(null)
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(0)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      setKb(await meApi.personalKb())
    } catch (e) {
      message.error((e as Error).message || '资料库读不出来')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const upload = async (file: File) => {
    if (!kb?.kb_id) return
    try {
      const r = await docApi.uploadAndWait(kb.kb_id, file, false, [])
      if (r.status === 'failed') message.error(r.error_msg || '上传失败')
      else message.success('已入库')
      await load()
    } catch (e) {
      message.error((e as Error).message || '上传失败')
    }
  }

  const setType = async (row: Doc, type: 'rule' | 'doc') => {
    setBusy(row.id)
    try {
      const r = await meApi.setDocType(row.id, type)
      if (r?.error) message.error(r.error)
      else message.success(type === 'rule' ? '已设为规则，下一轮注入' : '已设为资料')
      await load()
    } catch (e) {
      message.error((e as Error).message || '改不了类型')
    } finally {
      setBusy(0)
    }
  }

  const remove = async (row: Doc) => {
    setBusy(row.id)
    try {
      await docApi.remove(row.id)
      message.success('已删除')
      await load()
    } catch (e) {
      message.error((e as Error).message || '删不掉')
    } finally {
      setBusy(0)
    }
  }

  const columns: ColumnsType<Doc> = [
    {
      title: '文件名',
      dataIndex: 'filename',
      ellipsis: { showTitle: false },
      render: (v: string) => (
        <Tooltip title={v} placement="topLeft">
          <Text>{v}</Text>
        </Tooltip>
      ),
    },
    {
      title: '用途',
      dataIndex: 'type',
      width: 90,
      render: (v?: string) =>
        v === 'rule' ? <Tag color="blue">规则</Tag> : <Tag>资料</Tag>,
    },
    {
      title: '解析',
      dataIndex: 'parse_status',
      width: 90,
      render: (v?: string) =>
        v === 'success' ? <Tag color="green">成功</Tag> : <Tag color="gold">{v || '待解析'}</Tag>,
    },
    {
      title: '切片',
      dataIndex: 'chunks',
      width: 80,
      render: (v?: number) => <span style={{ fontVariantNumeric: 'tabular-nums' }}>{v ?? 0}</span>,
    },
    {
      title: '上传时间',
      dataIndex: 'created_at',
      width: 160,
      render: (v?: string) => (
        <span style={{ fontVariantNumeric: 'tabular-nums' }}>{v ? String(v).slice(0, 16) : '—'}</span>
      ),
    },
    {
      title: '操作',
      width: 200,
      render: (_: unknown, row) => (
        <Space size={4}>
          {row.type === 'rule' ? (
            <Button type="link" size="small" loading={busy === row.id} onClick={() => void setType(row, 'doc')}>
              设为资料
            </Button>
          ) : (
            <Button type="link" size="small" loading={busy === row.id} onClick={() => void setType(row, 'rule')}>
              设为规则
            </Button>
          )}
          <Popconfirm
            title="删掉这份文件？"
            okText="删除"
            cancelText="不删"
            okButtonProps={{ danger: true }}
            onConfirm={() => void remove(row)}
          >
            <Button type="link" size="small" danger aria-label={`删除 ${row.filename}`}>
              删除
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ]

  return (
    <Page title="我的资料库">
      <Space direction="vertical" size={12} style={{ width: '100%' }}>
        <Upload.Dragger
          multiple={false}
          showUploadList={false}
          beforeUpload={(file) => {
            void upload(file as File)
            return false
          }}
          aria-label="上传到我的资料库"
        >
          <p className="ant-upload-drag-icon">
            <InboxOutlined />
          </p>
          <p className="ant-upload-text">拖一份文件进来，或点击选择</p>
          <p className="ant-upload-hint">
            {kb ? `共 ${kb.files ?? 0} 份 · ${kb.chunks ?? 0} 个切片` : '只对你自己可见'}
          </p>
        </Upload.Dragger>

        <Table<Doc>
          size="small"
          rowKey="id"
          loading={loading}
          columns={columns}
          dataSource={(kb?.documents ?? []) as Doc[]}
          pagination={false}
          locale={{ emptyText: <Text type="secondary">还没有文件</Text> }}
        />
      </Space>
    </Page>
  )
}
