import { useEffect, useRef, useState } from 'react'
import { Button, Drawer, Empty, Spin, Tag, Typography } from 'antd'
import { DownloadOutlined, FileTextOutlined } from '@ant-design/icons'
import { docApi } from '../../api'
import { sectionOf, type Citation } from './citations'

type Chunk = { id: number; chunk_index: number; content: string; heading_path?: string | null }

/** 点出处卡的「打开原文」：抽屉里展示文档全文切片，并高亮命中的那一块 */
export default function DocReader({
  cite,
  onClose,
}: {
  cite: Citation | null
  onClose: () => void
}) {
  const [doc, setDoc] = useState<any>(null)
  const [chunks, setChunks] = useState<Chunk[]>([])
  const [loading, setLoading] = useState(false)
  const [err, setErr] = useState('')
  const hitRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!cite) return
    let alive = true
    setLoading(true)
    setErr('')
    setDoc(null)
    setChunks([])
    Promise.all([docApi.get(cite.doc_id), docApi.chunks(cite.doc_id, 200)])
      .then(([d, cs]) => {
        if (!alive) return
        setDoc(d)
        setChunks((cs || []) as Chunk[])
      })
      .catch((e: any) => {
        if (alive) setErr(e?.message || '原文加载失败')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [cite?.doc_id])

  useEffect(() => {
    if (hitRef.current) hitRef.current.scrollIntoView({ block: 'center' })
  }, [chunks, cite?.chunk_id])

  const section = sectionOf(cite?.heading_path)

  return (
    <Drawer
      open={!!cite}
      onClose={onClose}
      width={760}
      title={
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 }}>
          <FileTextOutlined />
          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {doc?.filename || cite?.doc_name || '原文'}
          </span>
        </div>
      }
      extra={
        doc ? (
          <Button
            size="small"
            icon={<DownloadOutlined />}
            onClick={() => void docApi.download(doc.id, doc.filename).catch(() => {})}
          >
            下载原文件
          </Button>
        ) : null
      }
    >
      {cite && (
        <div style={{ marginBottom: 12, fontSize: 12, color: '#8c8c8c' }}>
          {cite.heading_path || section || '正文'} · 第 {cite.version_no || 1} 版
          {cite.chunk_id ? ' · 已定位到引用切片' : ''}
        </div>
      )}
      {loading && (
        <div style={{ paddingTop: 60, textAlign: 'center' }}>
          <Spin />
        </div>
      )}
      {!loading && err && (
        <Typography.Text type="danger">{err}</Typography.Text>
      )}
      {!loading && !err && chunks.length === 0 && (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="这份文档没有可展示的切片" />
      )}
      {!loading && !err && chunks.map((ch) => {
        const hit = ch.id === cite?.chunk_id
        return (
          <div
            key={ch.id}
            ref={hit ? hitRef : undefined}
            style={{
              marginBottom: 10,
              padding: '8px 10px',
              borderRadius: 8,
              background: hit ? '#fffbe6' : '#fafafa',
              border: hit ? '1px solid #ffe58f' : '1px solid #f0f0f0',
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11, color: '#999', marginBottom: 4 }}>
              <span>{ch.heading_path || '正文'}</span>
              <span>· 第 {ch.chunk_index + 1} 片</span>
              {hit && <Tag color="gold">引用命中</Tag>}
            </div>
            <div style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontSize: 13, lineHeight: 1.75 }}>
              {ch.content}
            </div>
          </div>
        )
      })}
    </Drawer>
  )
}
