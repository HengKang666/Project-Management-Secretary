import { useEffect, useState } from 'react'
import { App, Button, Spin } from 'antd'
import {
  CloseOutlined,
  DownloadOutlined,
  ExclamationCircleOutlined,
  FileTextOutlined,
  LeftOutlined,
  RightOutlined,
} from '@ant-design/icons'
import type { Attachment } from './model'

/**
 * 附件预览浮层（W133）。
 *
 * 能内联的：图片 / PDF / 文本（txt、csv）；其余（Office、压缩包、音视频）走文件卡片 + 下载，
 * 不假装能预览。同一会话里的附件可以左右切换；Esc、点遮罩都能关。
 *
 * 文件 URL 是对象存储的公网地址（CORS 已放开），文本走 fetch 后按 UTF-8 解码，
 * 解出替换符再退回 GBK —— 中文 csv 因此不会花屏。
 */

export type PreviewItem = { id: string; att: Attachment }
export type PvKind = 'image' | 'pdf' | 'text' | 'office' | 'other'

const IMG_EXT = ['.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.svg']
const TEXT_EXT = ['.txt', '.csv', '.tsv', '.md', '.json', '.log']
const OFFICE_EXT = ['.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx']

export const extOf = (name: string) => {
  const t = (name || '').toLowerCase()
  const i = t.lastIndexOf('.')
  return i >= 0 ? t.slice(i) : ''
}

/** 后端回的 mime 是简写（png / pdf / docx / csv），所以先看扩展名，再看 mime */
export const pvKindOf = (a: Attachment): PvKind => {
  const mime = (a.mime || '').toLowerCase()
  const ext = extOf(a.file_name)
  if (mime.startsWith('image/') || IMG_EXT.includes(ext)) return 'image'
  if (mime === 'application/pdf' || ext === '.pdf') return 'pdf'
  if (mime.startsWith('text/') || TEXT_EXT.includes(ext)) return 'text'
  if (
    OFFICE_EXT.includes(ext) ||
    mime.includes('officedocument') ||
    mime.includes('msword') ||
    mime.includes('ms-excel') ||
    mime.includes('ms-powerpoint')
  ) {
    return 'office'
  }
  return 'other'
}

export const fmtSize = (n?: number) => {
  if (!n || n <= 0) return ''
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

const KIND_HINT: Record<PvKind, string> = {
  image: '点两侧切换同会话里的其它附件',
  pdf: 'PDF 直接在浮层里翻页；空白时下载后用本地阅读器打开',
  text: '文本按 UTF-8 解码，GBK 自动回退',
  office: '',
  other: '',
}

const decodeText = (buf: ArrayBuffer) => {
  let text = new TextDecoder('utf-8').decode(buf)
  if (text.includes('\uFFFD')) {
    try {
      text = new TextDecoder('gbk').decode(buf)
    } catch {
      /* 浏览器不支持 gbk 时保留 UTF-8 结果 */
    }
  }
  return text
}

export default function AttachmentPreview({
  items,
  index,
  onIndex,
  onClose,
}: {
  items: PreviewItem[]
  /** -1 = 关闭 */
  index: number
  onIndex: (i: number) => void
  onClose: () => void
}) {
  const item = index >= 0 && index < items.length ? items[index] : null
  const url = item?.att.url ?? ''
  const name = item?.att.file_name ?? ''
  const kind = item ? pvKindOf(item.att) : 'other'
  const total = items.length
  const [phase, setPhase] = useState<'loading' | 'ok' | 'err'>('loading')
  const [text, setText] = useState('')
  const [tick, setTick] = useState(0)
  const { message } = App.useApp()

  const prev = () => {
    if (total > 1) onIndex((index - 1 + total) % total)
  }
  const next = () => {
    if (total > 1) onIndex((index + 1) % total)
  }

  // 文本 / PDF 先探一次；Office 之类直接进卡片
  useEffect(() => {
    if (!item) return
    const k = pvKindOf(item.att)
    setText('')
    if (k === 'office' || k === 'other') {
      setPhase('ok')
      return
    }
    if (k === 'image') {
      setPhase('loading')
      return
    }
    let alive = true
    setPhase('loading')
    if (k === 'text') {
      fetch(item.att.url)
        .then(async (r) => {
          if (!r.ok) throw new Error(`HTTP ${r.status}`)
          return decodeText(await r.arrayBuffer())
        })
        .then((s) => {
          if (!alive) return
          setText(s)
          setPhase('ok')
        })
        .catch(() => alive && setPhase('err'))
    } else {
      // PDF：HEAD 探活（跨域 GET 全量太重，HEAD 是简单请求不触发预检）
      fetch(item.att.url, { method: 'HEAD' })
        .then((r) => alive && setPhase(r.ok ? 'ok' : 'err'))
        .catch(() => alive && setPhase('err'))
    }
    return () => {
      alive = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item?.id, tick])

  // Esc 关闭、← → 切换
  useEffect(() => {
    if (!item) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        onClose()
      } else if (e.key === 'ArrowLeft') {
        e.preventDefault()
        prev()
      } else if (e.key === 'ArrowRight') {
        e.preventDefault()
        next()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item?.id, total])

  // 浮层打开时锁住页面滚动
  useEffect(() => {
    if (!item) return
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = prevOverflow
    }
  }, [!!item])

  const download = async () => {
    if (!item) return
    try {
      const r = await fetch(item.att.url)
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      const blob = await r.blob()
      const href = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = href
      a.download = item.att.file_name || 'download'
      document.body.appendChild(a)
      a.click()
      a.remove()
      window.setTimeout(() => URL.revokeObjectURL(href), 4000)
    } catch {
      message.error('文件已失效或无权访问，下载失败')
    }
  }

  const fail = (
    <div className="wb-pv-fail">
      <ExclamationCircleOutlined className="wb-pv-fail-icon" />
      <div className="wb-pv-fail-t">文件已失效或无权访问</div>
      <div className="kb-hint">可能是链接过期、文件被删，或当前账号没有权限。</div>
      <div className="wb-pv-fail-acts">
        <Button size="small" onClick={() => setTick((n) => n + 1)}>
          重试
        </Button>
        <Button size="small" type="link" onClick={() => void download()}>
          下载试试
        </Button>
      </div>
    </div>
  )

  if (!item) return null

  return (
    <div
      className="wb-pv"
      role="dialog"
      aria-modal="true"
      aria-label={`附件预览：${name}`}
      onClick={onClose}
    >
      <div className="wb-pv-inner" onClick={(e) => e.stopPropagation()}>
        <div className="wb-pv-head">
          <FileTextOutlined className="wb-pv-head-icon" />
          <span className="wb-pv-name" title={name}>
            {name}
          </span>
          <span className="wb-pv-size">{fmtSize(item.att.file_size)}</span>
          {total > 1 && (
            <span className="wb-pv-count">
              {index + 1} / {total}
            </span>
          )}
          <span className="wb-pv-hint">{KIND_HINT[kind]}</span>
          <Button
            size="small"
            type="text"
            icon={<DownloadOutlined />}
            onClick={() => void download()}
            aria-label="下载文件"
          >
            下载
          </Button>
          <Button
            size="small"
            type="text"
            icon={<CloseOutlined />}
            onClick={onClose}
            aria-label="关闭预览"
          />
        </div>

        <div className="wb-pv-body">
          {kind === 'image' ? (
            <>
              {phase !== 'err' && (
                <img
                  key={item.id}
                  className="wb-pv-img"
                  src={url}
                  alt={name}
                  style={{ display: phase === 'ok' ? 'block' : 'none' }}
                  onLoad={() => setPhase('ok')}
                  onError={() => setPhase('err')}
                />
              )}
              {phase === 'loading' && (
                <div className="wb-pv-loading">
                  <Spin />
                  <span>正在加载图片…</span>
                </div>
              )}
              {phase === 'err' && fail}
            </>
          ) : kind === 'pdf' ? (
            <>
              {phase === 'loading' && (
                <div className="wb-pv-loading">
                  <Spin />
                  <span>正在加载 PDF…</span>
                </div>
              )}
              {phase === 'ok' && <iframe className="wb-pv-frame" src={url} title={name} />}
              {phase === 'err' && fail}
            </>
          ) : kind === 'text' ? (
            <>
              {phase === 'loading' && (
                <div className="wb-pv-loading">
                  <Spin />
                  <span>正在读取文件…</span>
                </div>
              )}
              {phase === 'ok' && (
                <div className="wb-pv-text-wrap">
                  <pre className="wb-pv-text">{text}</pre>
                </div>
              )}
              {phase === 'err' && fail}
            </>
          ) : (
            <div className="wb-pv-card">
              <FileTextOutlined className="wb-pv-card-icon" />
              <div className="wb-pv-card-name">{name}</div>
              <div className="wb-pv-card-meta">{fmtSize(item.att.file_size)}</div>
              <div className="wb-pv-card-tip">
                {kind === 'office'
                  ? '浏览器不能内联预览 Word / Excel / PPT 文件，请下载后用本地应用（Word、Excel、PowerPoint 或 WPS）打开。'
                  : '这类文件不能在浏览器里预览，请下载后用本地应用打开。'}
              </div>
              <Button type="primary" icon={<DownloadOutlined />} onClick={() => void download()}>
                下载文件
              </Button>
            </div>
          )}

          {total > 1 && (
            <>
              <button
                type="button"
                className="wb-pv-arrow left"
                onClick={(e) => {
                  e.stopPropagation()
                  prev()
                }}
                aria-label="上一个附件"
              >
                <LeftOutlined />
              </button>
              <button
                type="button"
                className="wb-pv-arrow right"
                onClick={(e) => {
                  e.stopPropagation()
                  next()
                }}
                aria-label="下一个附件"
              >
                <RightOutlined />
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  )
}
