import { useEffect, useRef, useState } from 'react'
import { App } from 'antd'
import {
  ArrowUpOutlined,
  AudioOutlined,
  CloseOutlined,
  PaperClipOutlined,
  StopOutlined,
} from '@ant-design/icons'
import { getToken } from '../../api/client'

export interface PendingAtt {
  key: string
  file_id: string
  file_name: string
  file_size: number
  mime?: string
  url?: string
  kind: 'file' | 'image'
}

const fmtSize = (n?: number) => {
  if (!n || n <= 0) return ''
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

/**
 * 首页入口（2026-12-25）：只负责把用户送进 /assistant（AI 助手长期会话），不在首页发 turns、不内联回答。
 * 点输入框直接进入；已输入的文字/附件以 ?q= / ?file_ids= 带过去。语音仍走 /api/asr。
 */
export default function HomeComposer({
  text,
  onText,
  files,
  uploading,
  onPickFiles,
  onRemoveFile,
  onEnter,
  onVoiceText,
}: {
  text: string
  onText: (v: string) => void
  files: PendingAtt[]
  uploading: boolean
  onPickFiles: (fs: FileList | File[]) => void
  onRemoveFile: (key: string) => void
  onEnter: () => void
  onVoiceText: (text: string) => void
}) {
  const { message } = App.useApp()
  const fileRef = useRef<HTMLInputElement>(null)
  const taRef = useRef<HTMLTextAreaElement>(null)
  const [rec, setRec] = useState<'idle' | 'recording' | 'transcribing'>('idle')
  const recRef = useRef<{ mr: MediaRecorder; stream: MediaStream; chunks: Blob[] } | null>(null)
  const aliveRef = useRef(true)

  useEffect(() => {
    aliveRef.current = true
    return () => {
      aliveRef.current = false
      const cur = recRef.current
      if (cur) {
        try {
          cur.mr.onstop = null
          if (cur.mr.state !== 'inactive') cur.mr.stop()
        } catch {
          /* ignore */
        }
        cur.stream.getTracks().forEach((t) => t.stop())
        recRef.current = null
      }
    }
  }, [])

  useEffect(() => {
    const el = taRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 132)}px`
  }, [text])

  const toggleVoice = async () => {
    if (rec === 'transcribing') return
    if (rec === 'recording') {
      try {
        recRef.current?.mr.stop()
      } catch {
        /* ignore */
      }
      return
    }
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      message.warning('当前浏览器不支持录音，请使用最新版 Chrome / Edge')
      return
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      const chunks: Blob[] = []
      const opts = MediaRecorder.isTypeSupported?.('audio/webm') ? { mimeType: 'audio/webm' } : undefined
      const mr = opts ? new MediaRecorder(stream, opts) : new MediaRecorder(stream)
      mr.ondataavailable = (e) => {
        if (e.data && e.data.size) chunks.push(e.data)
      }
      mr.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop())
        recRef.current = null
        if (!aliveRef.current) return
        const blob = new Blob(chunks, { type: mr.mimeType || 'audio/webm' })
        if (!blob.size) {
          setRec('idle')
          message.warning('没有录到声音，请再试一次')
          return
        }
        setRec('transcribing')
        try {
          const res = await fetch('/api/asr', {
            method: 'POST',
            headers: {
              Authorization: `Bearer ${getToken() || ''}`,
              'X-Filename': 'rec.webm',
            },
            body: blob,
          })
          const data: any = await res.json().catch(() => null)
          if (!res.ok) {
            const d = data?.detail
            const msg =
              (d && typeof d === 'object' && d.message) ||
              (typeof d === 'string' ? d : '') ||
              `语音识别失败（${res.status}）`
            throw new Error(msg)
          }
          const t = String(data?.text || '').trim()
          if (!t) throw new Error(String(data?.error || '没有识别到文字，请再说一次'))
          onVoiceText(t)
          message.success('已转成文字，可编辑后进入「AI 助手」')
        } catch (e: any) {
          message.error(e?.message || '语音识别失败，请再试一次')
        } finally {
          if (aliveRef.current) setRec('idle')
        }
      }
      recRef.current = { mr, stream, chunks }
      mr.start()
      setRec('recording')
    } catch (e: any) {
      message.error(`无法使用麦克风：${e?.message || '权限被拒绝'}`)
      setRec('idle')
    }
  }

  return (
    <form
      className="entry"
      data-testid="home-composer"
      aria-label="跟 AI 助手说件事，进入 AI 助手"
      onSubmit={(e) => {
        e.preventDefault()
        onEnter()
      }}
      onClick={(e) => {
        const el = e.target as HTMLElement
        // 首页只是入口：点输入框/空白就进 AI 助手；附件、语音、发送按钮各自处理
        if (el.closest('button, input, a')) return
        onEnter()
      }}
    >
      <div className="entry-input">
        <textarea
          ref={taRef}
          value={text}
          rows={1}
          onChange={(e) => onText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key !== 'Enter' || e.shiftKey) return
            if (e.nativeEvent.isComposing) return
            e.preventDefault()
            onEnter()
          }}
          placeholder="跟 AI 助手说件事，比如：今天有没有待审批的项目"
          aria-label="首页输入框"
        />
      </div>

      {files.length > 0 && (
        <div className="entry-files" data-testid="home-files">
          {files.map((f) => (
            <span className="entry-file" key={f.key}>
              <PaperClipOutlined />
              <span className="name" title={f.file_name}>
                {f.file_name}
              </span>
              <span className="size">{fmtSize(f.file_size)}</span>
              <button
                type="button"
                aria-label={`移除附件 ${f.file_name}`}
                onClick={() => onRemoveFile(f.key)}
              >
                <CloseOutlined />
              </button>
            </span>
          ))}
        </div>
      )}

      <div className="entry-foot">
        <input
          ref={fileRef}
          type="file"
          style={{ display: 'none' }}
          aria-label="首页选择附件"
          multiple
          accept=".pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.csv,.txt,.md,image/*"
          onChange={(e) => {
            const fs = e.target.files
            if (fs && fs.length) onPickFiles(Array.from(fs))
            e.target.value = ''
          }}
        />
        <button
          type="button"
          className="icon-btn"
          aria-label="上传附件"
          title="上传附件"
          disabled={uploading}
          onClick={() => fileRef.current?.click()}
        >
          <PaperClipOutlined />
        </button>
        <button
          type="button"
          className="icon-btn"
          aria-label={rec === 'recording' ? '停止录音' : '语音输入'}
          title={rec === 'recording' ? '停止录音' : '语音输入'}
          disabled={rec === 'transcribing'}
          onClick={() => void toggleVoice()}
        >
          {rec === 'recording' ? <StopOutlined /> : <AudioOutlined />}
        </button>
        <span className="entry-hint">{uploading ? '附件上传中…' : '首页只是入口 · 点一下进入对话'}</span>
        <button
          type="submit"
          className="send-btn"
          aria-label="进入 AI 助手"
          data-testid="home-send"
          disabled={uploading}
        >
          <ArrowUpOutlined />
        </button>
      </div>
    </form>
  )
}
