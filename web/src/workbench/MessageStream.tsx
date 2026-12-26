import { useEffect, useMemo, useRef, useState, type ChangeEvent } from 'react'
import { App, Avatar, Button, Empty, Input, Popconfirm, Tag } from 'antd'
import {
  ExpandAltOutlined,
  FileOutlined,
  MessageOutlined,
  PaperClipOutlined,
  RobotOutlined,
  SendOutlined,
  StopOutlined,
  SwapOutlined,
  TeamOutlined,
} from '@ant-design/icons'
import type { Msg, Task } from './model'
import type { ApiMember } from './chatApi'
import type { SecretaryStreamState } from './secretaryTurns'
import TaskBar from './TaskBar'
import AttachmentPreview, { fmtSize, type PreviewItem } from './AttachmentPreview'
import ActionCards from './ActionCards'
import FeedbackBar from './FeedbackBar'
import ResultCard, { isResultCard } from './ResultCard'

const QUOTE_LEN = 20
const RECALL_WINDOW_MS = 2 * 60 * 1000

function DayDivider({ text }: { text: string }) {
  return <div className="wb-day">{text}</div>
}

const clip = (text: string) =>
  `${text.slice(0, QUOTE_LEN)}${text.length > QUOTE_LEN ? '…' : ''}`

export default function MessageStream({
  conv,
  msgs,
  tasks,
  members,
  hit,
  live,
  memberCount,
  hasMore,
  loadingEarlier,
  busyId,
  sideOpen,
  uploading,
  flashTaskId,
  flashDraftId,
  convertingId,
  compact = false,
  stream,
  onStopStream,
  onRetryStream,
  onDismissStream,
  onSend,
  onUpload,
  onRecall,
  onToggleSide,
  onLoadEarlier,
  onOpenMembers,
  onOpenTask,
  onConvertToTask,
  onConfirm,
  onEdit,
  onIgnore,
  onReceipt,
  onOpenTasks,
}: {
  conv: { id: string; name: string; kind: 'group' | 'thread'; members: number; short: string; color: string }
  msgs: Msg[]
  tasks: Task[]
  /** 本会话成员（@ 人用；后端成员接口已排除退群的人） */
  members: ApiMember[]
  hit: string
  live: boolean
  memberCount: number
  hasMore: boolean
  loadingEarlier: boolean
  busyId: string
  /** 右侧任务栏是否展开 */
  sideOpen: boolean
  /** 附件上传中（按钮转圈） */
  uploading: boolean
  /** 需要高亮并滚到可见的确认条（转任务用）：任务 id */
  flashTaskId: string
  /** 需要高亮并滚到可见的业务动作卡：draft_id（深链 ?draft= 用） */
  flashDraftId: string
  /** 确认子页左侧的精简模式（UI-03A）：隐藏头部「任务/成员」按钮与底部动作卡 */
  compact?: boolean
  /** 我的秘书正在流式回答（UI-02B）：临时气泡；落库消息到达后由父组件清掉 */
  stream?: SecretaryStreamState | null
  /** 停止生成（POST /api/office/secretary/stop） */
  onStopStream?: () => void
  /** 失败重试（重发同一句） */
  onRetryStream?: () => void
  /** 收起临时气泡（失败/未落库时） */
  onDismissStream?: () => void
  /** 正在转任务的消息 id（按钮 loading） */
  convertingId: string
  onSend: (text: string, replyToId?: string) => void
  onUpload: (file: File, replyToId?: string) => void | Promise<void>
  onRecall: (msg: Msg) => void
  onToggleSide: (open: boolean) => void
  onLoadEarlier: () => void
  onOpenMembers: () => void
  onOpenTask: (task: Task) => void
  /** 人工转任务：把这条消息交给后端生成草稿 */
  onConvertToTask: (msg: Msg) => void
  onConfirm: (task: Task) => void
  onEdit: (task: Task) => void
  onIgnore: (task: Task) => void
  onReceipt: (task: Task) => void
  onOpenTasks: () => void
}) {
  const [draft, setDraft] = useState('')
  const [quote, setQuote] = useState<Msg | null>(null)
  const [mention, setMention] = useState<{ start: number; query: string } | null>(null)
  /** 附件预览：按消息 id 记，会话里的附件可左右切换 */
  const [pvId, setPvId] = useState('')
  const scrollRef = useRef<HTMLDivElement>(null)
  const msgRefs = useRef<Record<string, HTMLDivElement | null>>({})
  const taskRefs = useRef<Record<string, HTMLDivElement | null>>({})
  const taRef = useRef<any>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const { message } = App.useApp()
  /** 本会话的秘书正在回答：发送先禁用，避免同一轮并发 */
  const streaming = !!stream && stream.status === 'streaming' && stream.convId === conv.id
  /** 落库消息已到就不再显示临时气泡（避免重复气泡） */
  const showStream =
    !!stream &&
    stream.convId === conv.id &&
    !(stream.messageId != null && msgs.some((m) => m.id === String(stream.messageId)))

  /** 结果卡的 task 草稿：滚到本会话的确认条（TaskBar）并闪一下 */
  const locateTaskDraft = (draftId: number | string) => {
    const el = taskRefs.current[`d${draftId}`]
    if (!el) {
      message.info('确认条还没出现，稍后再试')
      return
    }
    el.scrollIntoView({ block: 'center', behavior: 'smooth' })
    el.classList.add('flash')
    window.setTimeout(() => el.classList.remove('flash'), 2400)
  }

  useEffect(() => {
    const el = scrollRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [msgs.length, conv.id])

  useEffect(() => {
    if (!hit) return
    const el = msgRefs.current[hit]
    if (el) el.scrollIntoView({ block: 'center', behavior: 'smooth' })
  }, [hit, msgs.length])

  // 转任务后：把新插入（或已存在）的确认条滚到可见
  useEffect(() => {
    if (!flashTaskId) return
    const el = taskRefs.current[flashTaskId]
    if (el) el.scrollIntoView({ block: 'center', behavior: 'smooth' })
  }, [flashTaskId, msgs.length])

  // 换会话时清掉引用、@ 候选和附件预览，避免把上一条会话的状态带过去
  useEffect(() => {
    setQuote(null)
    setMention(null)
    setPvId('')
  }, [conv.id])

  /** 本会话里所有可预览附件（图片 / PDF / 文本 / Office 卡片），按消息顺序 */
  const pvItems = useMemo<PreviewItem[]>(
    () =>
      msgs
        .filter((m) => m.attachment && !m.recalled)
        .map((m) => ({ id: m.id, att: m.attachment! })),
    [msgs]
  )
  const pvIndex = pvItems.findIndex((x) => x.id === pvId)

  const quotedOf = (m: Msg) => (m.replyToId ? msgs.find((x) => x.id === m.replyToId) ?? null : null)

  const candidates = mention
    ? members.filter((m) => {
        const q = mention.query.trim().toLowerCase()
        return !q || (m.name || '').toLowerCase().includes(q) || m.login.toLowerCase().includes(q)
      })
    : []

  const onDraftChange = (e: ChangeEvent<HTMLTextAreaElement>) => {
    const value = e.target.value
    const pos = e.target.selectionStart ?? value.length
    setDraft(value)
    const before = value.slice(0, pos)
    const at = before.lastIndexOf('@')
    if (at >= 0) {
      const seg = before.slice(at + 1)
      // @ 前必须是开头或空白，@ 后不能有空白，才算正在选人
      if (!/\s/.test(seg) && (at === 0 || /\s/.test(before[at - 1]))) {
        setMention({ start: at, query: seg })
        return
      }
    }
    setMention(null)
  }

  const insertMention = (m: ApiMember) => {
    if (!mention) return
    const name = m.name || m.login
    const head = draft.slice(0, mention.start)
    const tail = draft.slice(mention.start + 1 + mention.query.length)
    const next = `${head}@${name} ${tail}`
    setDraft(next)
    setMention(null)
    const el = taRef.current?.resizableTextArea?.textArea
    if (el) {
      const pos = head.length + name.length + 2
      requestAnimationFrame(() => {
        el.focus()
        el.setSelectionRange(pos, pos)
      })
    }
  }

  const submit = () => {
    const text = draft.trim()
    if (!text || streaming) return
    onSend(text, quote?.id)
    setDraft('')
    setQuote(null)
    setMention(null)
  }

  return (
    <>
      <div className="wb-head wb-chat-head">
        <Avatar size={30} shape={conv.kind === 'group' ? 'square' : 'circle'} style={{ background: conv.color, borderRadius: conv.kind === 'group' ? 8 : undefined }}>
          {conv.short}
        </Avatar>
        <div style={{ display: 'flex', flexDirection: 'column', lineHeight: 1.3 }}>
          <span className="wb-chat-name">{conv.name}</span>
          <span className="wb-head-note">{conv.kind === 'group' ? `${memberCount} 人` : '私聊'}</span>
        </div>
        {!compact && (
          <div style={{ marginLeft: 'auto', display: 'flex', gap: 4 }}>
            {!sideOpen && (
              <Button size="small" type="text" icon={<ExpandAltOutlined />} onClick={() => onToggleSide(true)} aria-label="展开任务栏">
                任务
              </Button>
            )}
            {live && (
              <Button size="small" type="text" icon={<TeamOutlined />} onClick={onOpenMembers}>
                成员
              </Button>
            )}
            {!live && (
              <Button size="small" type="text" onClick={onOpenTasks}>
                本群任务 {tasks.length}
              </Button>
            )}
          </div>
        )}
      </div>

      <div ref={scrollRef} className="wb-scroll wb-msgs">
        {hasMore && (
          <div style={{ textAlign: 'center', marginTop: 8 }}>
            <Button size="small" type="link" loading={loadingEarlier} onClick={onLoadEarlier}>
              加载更早
            </Button>
          </div>
        )}
        <DayDivider text="今天" />
        {msgs.map((m) => {
          const task = tasks.find((t) => t.msgId === m.id)
          if (m.system) {
            return (
              <div
                key={m.id}
                data-msg-id={m.id}
                ref={(el) => {
                  msgRefs.current[m.id] = el
                }}
                className={`wb-msg-wrap${hit === m.id ? ' hit' : ''}`}
              >
                <div className="wb-sys">{m.text}</div>
              </div>
            )
          }
          const quoted = quotedOf(m)
          const hasCard = !!m.card && isResultCard(m.card)
          return (
            <div
              key={m.id}
              data-msg-id={m.id}
              ref={(el) => {
                msgRefs.current[m.id] = el
              }}
              className={`wb-msg-wrap${hit === m.id ? ' hit' : ''}`}
            >
              <div className="wb-msg-actions">
                <Button
                  size="small"
                  type="text"
                  icon={<MessageOutlined />}
                  onClick={() => setQuote(m)}
                  aria-label="引用这条消息"
                >
                  引用
                </Button>
                {m.kind !== 'file' && m.kind !== 'image' && (
                  <Button
                    size="small"
                    type="text"
                    icon={<SwapOutlined />}
                    loading={convertingId === m.id}
                    onClick={() => onConvertToTask(m)}
                    aria-label="转任务"
                  >
                    转任务
                  </Button>
                )}
                {m.who.me && !m.recalled && m.atMs && Date.now() - m.atMs <= RECALL_WINDOW_MS && (
                  <Popconfirm
                    title="撤回这条消息？"
                    okText="撤回"
                    cancelText="不撤"
                    onConfirm={() => onRecall(m)}
                  >
                    <Button size="small" type="text" danger aria-label="撤回这条消息">
                      撤回
                    </Button>
                  </Popconfirm>
                )}
              </div>
              <div className={`wb-msg${m.who.me ? ' me' : ''}`}>
                <Avatar
                  size={32}
                  style={{ background: m.who.color, flex: '0 0 auto' }}
                  icon={m.who.bot ? <RobotOutlined /> : undefined}
                >
                  {!m.who.bot && m.who.short}
                </Avatar>
                <div className={`wb-msg-body${hasCard ? ' wb-msg-body-card' : ''}`}>
                  <div className="wb-meta">
                    {m.who.name}
                    {m.who.bot && (
                      <Tag color="blue" style={{ marginInline: 6, transform: 'scale(.9)' }}>
                        秘书
                      </Tag>
                    )}
                    <span className="wb-meta-time">{m.time}</span>
                  </div>
                  <div className={`wb-bubble${m.recalled ? ' wb-bubble-recalled' : ''}${m.attachment ? ' wb-bubble-att' : ''}`}>
                    {quoted && !m.recalled && m.kind !== 'system' && (
                      <div className="wb-quote-inline">
                        <span className="wb-quote-inline-name">{quoted.who.name}：</span>
                        {clip(quoted.text)}
                      </div>
                    )}
                    {m.recalled ? (
                      <span className="wb-recalled">已撤回</span>
                    ) : m.attachment ? (
                      m.kind === 'image' ? (
                        <button
                          type="button"
                          className="wb-img-btn"
                          onClick={() => setPvId(m.id)}
                          aria-label="查看大图"
                        >
                          <img className="wb-img" src={m.attachment.url} alt={m.attachment.file_name} loading="lazy" />
                          <span className="wb-img-mask">查看大图</span>
                        </button>
                      ) : (
                        <div className="wb-file">
                          <FileOutlined className="wb-file-icon" />
                          <div className="wb-file-main">
                            <div className="wb-file-name" title={m.attachment.file_name}>
                              {m.attachment.file_name}
                            </div>
                            <div className="wb-file-size">{fmtSize(m.attachment.file_size)}</div>
                          </div>
                          <button
                            type="button"
                            className="wb-file-pv"
                            onClick={() => setPvId(m.id)}
                            aria-label="预览附件"
                          >
                            预览
                          </button>
                          <a
                            className="wb-file-dl"
                            href={m.attachment.url}
                            download={m.attachment.file_name}
                            target="_blank"
                            rel="noreferrer"
                            onClick={(e) => e.stopPropagation()}
                          >
                            下载
                          </a>
                        </div>
                      )
                    ) : (
                      <div>{m.text}</div>
                    )}
                  </div>
                  {hasCard && (
                    <ResultCard
                      card={m.card}
                      runId={m.runId}
                      messageId={m.id}
                      onLocateTaskDraft={locateTaskDraft}
                    />
                  )}
                  {m.who.bot && !m.recalled && /^\d+$/.test(m.id) && (
                    <FeedbackBar messageId={Number(m.id)} runId={m.runId} text={m.text} />
                  )}
                </div>
              </div>
              {task && (
                <div
                  ref={(el) => {
                    taskRefs.current[task.id] = el
                  }}
                  className={`wb-task-slot${flashTaskId === task.id ? ' flash' : ''}`}
                >
                  <TaskBar
                    task={task}
                    live={live}
                    busy={busyId === task.id}
                    onOpen={onOpenTask}
                    onConfirm={onConfirm}
                    onEdit={onEdit}
                    onIgnore={onIgnore}
                    onReceipt={onReceipt}
                  />
                </div>
              )}
            </div>
          )
        })}
        {showStream && stream && (
          <div
            className="wb-msg-wrap wb-stream-wrap"
            data-testid="wb-stream"
            data-status={stream.status}
            data-run-id={stream.runId}
          >
            <div className="wb-msg">
              <Avatar size={32} style={{ background: '#2f54eb', flex: '0 0 auto' }} icon={<RobotOutlined />} />
              <div className="wb-msg-body wb-msg-body-card">
                <div className="wb-meta">
                  秘书
                  <Tag color="blue" style={{ marginInline: 6, transform: 'scale(.9)' }}>
                    秘书
                  </Tag>
                  <span className="wb-meta-time">
                    {stream.status === 'streaming'
                      ? stream.stopRequested
                        ? '停止中…'
                        : '正在回答…'
                      : stream.status === 'error'
                        ? '发送失败'
                        : '已结束'}
                  </span>
                </div>
                <div className="wb-bubble wb-stream-bubble">
                  {stream.text ? (
                    <div>{stream.text}</div>
                  ) : stream.status === 'streaming' ? (
                    <span className="wb-stream-wait">秘书正在整理…</span>
                  ) : null}
                </div>
                {stream.tools.length > 0 && (
                  <div className="wb-stream-tools" data-testid="wb-stream-tools">
                    过程：{stream.tools.map((t) => `${t.name}${t.error ? '（失败）' : t.done ? '' : '…'}`).join(' · ')}
                  </div>
                )}
                {stream.notices.map((n, i) => (
                  <div className="wb-stream-notice" key={i} data-testid="wb-stream-notice">
                    {n}
                  </div>
                ))}
                {stream.card && isResultCard(stream.card) && (
                  <ResultCard
                    card={stream.card}
                    runId={stream.runId}
                    messageId={stream.messageId != null ? String(stream.messageId) : undefined}
                    onLocateTaskDraft={locateTaskDraft}
                  />
                )}
                {stream.status === 'error' && (
                  <div className="wb-stream-error" role="alert" data-testid="wb-stream-error">
                    <span>发送失败：{stream.error}</span>
                    {onRetryStream && (
                      <Button size="small" onClick={onRetryStream} data-testid="wb-stream-retry">
                        重试
                      </Button>
                    )}
                    {onDismissStream && (
                      <Button size="small" type="text" onClick={onDismissStream}>
                        收起
                      </Button>
                    )}
                  </div>
                )}
                {stream.status === 'streaming' && onStopStream && (
                  <div className="wb-stream-foot">
                    <Button
                      size="small"
                      icon={<StopOutlined />}
                      disabled={!stream.runId || stream.stopRequested}
                      loading={stream.stopRequested}
                      onClick={onStopStream}
                      data-testid="wb-stream-stop"
                      aria-label="停止生成"
                    >
                      {stream.stopRequested ? '停止中…' : '停止生成'}
                    </Button>
                    <span className="kb-hint">回答会记入这个会话</span>
                  </div>
                )}
                {(stream.status === 'done' || stream.status === 'stopped') &&
                  stream.messageId == null &&
                  onDismissStream && (
                    <div className="wb-stream-foot">
                      <Button size="small" type="text" onClick={onDismissStream} data-testid="wb-stream-dismiss">
                        收起
                      </Button>
                    </div>
                  )}
              </div>
            </div>
          </div>
        )}
        {msgs.length === 0 && !showStream && (
          <div style={{ paddingTop: 80 }}>
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description={live ? '这个群还没有消息，说点什么' : '这个会话还没有消息，说一句话就能建任务'}
            />
          </div>
        )}
        {/* 业务动作确认卡：挂在消息流底部，不弹窗抢焦点 */}
        {!compact && <ActionCards flashDraftId={flashDraftId} />}
      </div>

      <div className="wb-compose">
        {mention && (
          <div className="wb-mention" role="listbox" aria-label="选择要 @ 的成员">
            {candidates.length === 0 && <div className="wb-mention-empty">没有匹配的成员</div>}
            {candidates.slice(0, 10).map((m) => (
              <button
                type="button"
                key={m.login}
                className="wb-mention-item"
                role="option"
                aria-selected={false}
                onMouseDown={(e) => {
                  e.preventDefault()
                  insertMention(m)
                }}
              >
                <span className="wb-mention-name">{m.name || m.login}</span>
                <span className="wb-mention-login">{m.login}</span>
              </button>
            ))}
          </div>
        )}
        {quote && (
          <div className="wb-quote-bar">
            <span className="wb-quote-bar-text">
              引用 {quote.who.name}：{clip(quote.text)}
            </span>
            <Button size="small" type="text" onClick={() => setQuote(null)}>
              取消
            </Button>
          </div>
        )}
        <Input.TextArea
          ref={taRef}
          value={draft}
          onChange={onDraftChange}
          onKeyDown={(e) => {
            if (e.key === 'Escape') setMention(null)
          }}
          placeholder={`发消息到「${conv.name}」，Enter 发送`}
          autoSize={{ minRows: 2, maxRows: 4 }}
          onPressEnter={(e) => {
            if (!e.shiftKey) {
              e.preventDefault()
              if (mention && candidates.length) {
                insertMention(candidates[0])
                return
              }
              submit()
            }
          }}
        />
        <div className="wb-compose-bar">
          <span className="kb-hint">
            {streaming ? '秘书正在回答，稍候再发…' : 'Enter 发送 · Shift + Enter 换行 · @ 提人'}
          </span>
          <div className="wb-compose-actions">
            <input
              ref={fileRef}
              type="file"
              style={{ display: 'none' }}
              aria-label="选择附件"
              onChange={(e) => {
                const f = e.target.files?.[0]
                if (f) void onUpload(f, quote?.id)
                e.target.value = ''
              }}
            />
            <Button
              size="small"
              type="text"
              icon={<PaperClipOutlined />}
              loading={uploading}
              onClick={() => fileRef.current?.click()}
              aria-label="上传附件"
            >
              附件
            </Button>
            <Button type="primary" size="small" icon={<SendOutlined />} disabled={streaming} onClick={submit}>
              发送
            </Button>
          </div>
        </div>
      </div>

      <AttachmentPreview
        items={pvItems}
        index={pvIndex}
        onIndex={(i) => setPvId(pvItems[i]?.id ?? '')}
        onClose={() => setPvId('')}
      />
    </>
  )
}
