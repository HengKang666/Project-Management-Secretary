import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { App } from 'antd'
import { CalendarOutlined, LockOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { useAuth } from '../store/auth'
import { chatApi } from '../workbench/chatApi'
import { attachmentErrorText } from '../workbench/uploadError'
import HomeComposer, { type PendingAtt } from '../workbench/home/HomeComposer'
import TodayPanel from '../workbench/home/TodayPanel'
import { useTodayData } from '../workbench/home/todayApi'
import { ORG_NAME } from '../theme/tokens'

const hello = () => {
  const h = new Date().getHours()
  if (h < 6) return '夜深了'
  if (h < 9) return '早上好'
  if (h < 12) return '上午好'
  if (h < 14) return '中午好'
  if (h < 18) return '下午好'
  return '晚上好'
}

/**
 * 首页（UI-01a / 二轮设计 01-home）：
 * 问候 + 一个入口输入框 + 固定今日待办。首页不再发 turns、不内联回答；
 * 点输入框 / 输入回车后跳到 /assistant（AI 助手长期会话），有附件时附 &file_ids=…。
 */
export default function Home() {
  const { user } = useAuth()
  const { message } = App.useApp()
  const navigate = useNavigate()
  const name = user?.display_name || user?.username || ''
  const { data, loading, err, refresh, convName } = useTodayData(30000)

  const [text, setText] = useState('')
  const [files, setFiles] = useState<PendingAtt[]>([])
  const [uploading, setUploading] = useState(false)

  const pickFiles = async (fs: FileList | File[]) => {
    const arr = Array.from(fs as any) as File[]
    if (!arr.length) return
    setUploading(true)
    try {
      for (const f of arr) {
        try {
          const att = await chatApi.upload(f)
          const mime = att.mime || f.type || ''
          const kind: 'image' | 'file' =
            /^image\//i.test(mime) || /\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(att.file_name || f.name)
              ? 'image'
              : 'file'
          setFiles((prev) => [
            ...prev,
            {
              key: `${att.file_id || f.name}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
              file_id: String(att.file_id || ''),
              file_name: att.file_name || f.name,
              file_size: att.file_size || f.size,
              mime,
              url: att.url,
              kind,
            },
          ])
        } catch (e: any) {
          message.error(attachmentErrorText(e))
        }
      }
    } finally {
      setUploading(false)
    }
  }

  const go = () => {
    if (uploading) return
    const params = new URLSearchParams()
    const q = text.trim()
    if (q) params.set('q', q)
    const ids = files.map((f) => f.file_id).filter(Boolean)
    if (ids.length) params.set('file_ids', ids.join(','))
    const qs = params.toString()
    navigate(`/assistant${qs ? `?${qs}` : ''}`)
  }

  const onVoiceText = (t: string) => {
    setText((prev) => (prev.trim() ? `${prev.replace(/\s+$/, '')} ${t}` : t))
    window.setTimeout(() => {
      document.querySelector<HTMLTextAreaElement>('textarea[aria-label="首页输入框"]')?.focus()
    }, 0)
  }

  const focusEntry = () => {
    document.querySelector<HTMLTextAreaElement>('textarea[aria-label="首页输入框"]')?.focus()
  }

  const counts = data?.counts || null
  const total = counts ? counts.pending_confirm + counts.todo_today : 0
  const normalTodo = counts ? Math.max(0, counts.todo_today - counts.overdue) : 0
  const greeting = data?.greeting || `${hello()}${name ? `，${name}` : ''}`
  const dateStr = dayjs().format('YYYY年M月D日 dddd')

  return (
    <div className="page home office-home" data-testid="office-home">
      <header className="home-head">
        <div className="dateline">
          <CalendarOutlined aria-hidden /> {dateStr} · {ORG_NAME}
        </div>
        <h1 className="greet" data-testid="home-greeting">
          {greeting}
        </h1>
        <p className="home-sum" data-testid="home-subtitle">
          {counts ? (
            <>
              {'今天有 '}
              <b>{total}</b>
              {` 件事：${counts.pending_confirm} 件待确认、${normalTodo} 件待办、`}
              {counts.overdue > 0 ? (
                <span className="overdue">{`${counts.overdue} 件已逾期`}</span>
              ) : (
                `${counts.overdue} 件已逾期`
              )}
              {'。'}
            </>
          ) : (
            '正在统计今天的事…'
          )}
        </p>
      </header>

      <HomeComposer
        text={text}
        onText={setText}
        files={files}
        uploading={uploading}
        onPickFiles={(fs) => void pickFiles(fs)}
        onRemoveFile={(key) => setFiles((prev) => prev.filter((f) => f.key !== key))}
        onEnter={go}
        onVoiceText={onVoiceText}
      />
      <div className="entry-note">
        <LockOutlined aria-hidden /> 首页只是入口；要查数、办事，请进 AI 助手。识别到的任务会回到今日待办。
      </div>

      <TodayPanel
        todo={data?.todo || []}
        counts={counts}
        loading={loading}
        err={err}
        convName={convName}
        ownerName={name}
        onRetry={() => void refresh()}
        onAsk={go}
      />
    </div>
  )
}
