import { useEffect, useMemo, useRef, useState } from 'react'
import { Alert, AutoComplete, Button, Empty, Input, Segmented, Spin } from 'antd'
import { CloseOutlined, FileOutlined, SearchOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { chatApi, type ApiFileSearchItem, type ApiMember, type ApiSearchItem } from './chatApi'
import { fmtSize } from './AttachmentPreview'

/**
 * 消息搜索（W137 + UI-02B 文件页签）。
 *
 * 左侧栏内的搜索面板：
 * - 消息：关键词防抖 300ms 调 GET /api/chat/search；把后端的 <em> 渲染成高亮（其余字符后端已转义）；
 * - 文件（RUN-01）：GET /api/chat/search/files?q=&conversation_id=，按文件名搜我所在会话的附件；
 * 点一条结果回调父组件去跳会话并定位消息。
 */

const PAGE = 20

type Scope = 'all' | 'conv'
type Mode = 'messages' | 'files'

const decodeEnt = (s: string) =>
  s.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&')

/** 后端 body 里只有 <em>…</em> 是标签，其余已 HTML 转义 */
const renderSnippet = (html: string) => {
  const out: React.ReactNode[] = []
  const re = /<em>([\s\S]*?)<\/em>/g
  let last = 0
  let m: RegExpExecArray | null
  let k = 0
  while ((m = re.exec(html)) !== null) {
    if (m.index > last) out.push(<span key={k++}>{decodeEnt(html.slice(last, m.index))}</span>)
    out.push(
      <mark key={k++} className="wb-srch-hl">
        {decodeEnt(m[1])}
      </mark>
    )
    last = m.index + m[0].length
  }
  if (last < html.length) out.push(<span key={k++}>{decodeEnt(html.slice(last))}</span>)
  return out
}

const fileErrorText = (e: any) => {
  if (e?.code === 'NOT_MEMBER' || e?.status === 403) return '只能搜索你所在会话的文件'
  if (e?.code === 'BAD_QUERY' || e?.status === 400) return '请输入要搜索的文件名关键词'
  return e?.message || '搜索失败，请稍后再试'
}

export default function MessageSearch({
  activeConv,
  members,
  onJump,
  onClose,
  ready,
  excludeConvIds,
}: {
  /** 当前会话（「仅当前会话」用） */
  activeConv: { id: string; name: string } | null
  /** 当前会话成员（发送人下拉的可选项） */
  members: ApiMember[]
  onJump: (convId: string, messageId: string) => void
  onClose: () => void
  /** 登录态就绪才允许搜 */
  ready: boolean
  /** 协作页隐藏的会话（如「我的秘书」）：搜索结果里也不出现 */
  excludeConvIds?: string[]
}) {
  const [mode, setMode] = useState<Mode>('messages')
  const [kw, setKw] = useState('')
  const [scope, setScope] = useState<Scope>('all')
  const [sender, setSender] = useState('')
  const [items, setItems] = useState<ApiSearchItem[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [searched, setSearched] = useState(false)
  const [err, setErr] = useState('')
  const [files, setFiles] = useState<ApiFileSearchItem[]>([])
  const [fileTotal, setFileTotal] = useState(0)
  const [fileHasMore, setFileHasMore] = useState(false)
  const [fileLoading, setFileLoading] = useState(false)
  const [fileLoadingMore, setFileLoadingMore] = useState(false)
  const [fileSearched, setFileSearched] = useState(false)
  const [fileErr, setFileErr] = useState('')
  const seqRef = useRef(0)
  const fileSeqRef = useRef(0)
  const timerRef = useRef(0)

  const run = async (text: string, offset: number, append: boolean) => {
    const id = ++seqRef.current
    if (append) setLoadingMore(true)
    else setLoading(true)
    setErr('')
    try {
      const r = await chatApi.searchMessages({
        q: text,
        conversation_id: scope === 'conv' && activeConv ? Number(activeConv.id) : undefined,
        sender: sender.trim() || undefined,
        limit: PAGE,
        offset,
      })
      if (id !== seqRef.current) return
      const excluded = new Set((excludeConvIds || []).map(String))
      const got = (r.items ?? []).filter((it) => !excluded.has(String(it.conversation_id)))
      setItems((prev) => (append ? [...prev, ...got] : got))
      setTotal(Number(r.total ?? got.length))
      setSearched(true)
    } catch (e: any) {
      if (id !== seqRef.current) return
      setErr(e?.message || '搜索失败，请稍后再试')
      if (!append) {
        setItems([])
        setTotal(0)
      }
      setSearched(true)
    } finally {
      if (id === seqRef.current) {
        setLoading(false)
        setLoadingMore(false)
      }
    }
  }

  const runFiles = async (text: string, offset: number, append: boolean) => {
    const id = ++fileSeqRef.current
    if (append) setFileLoadingMore(true)
    else setFileLoading(true)
    setFileErr('')
    try {
      const r = await chatApi.searchFiles({
        q: text,
        conversation_id: scope === 'conv' && activeConv ? Number(activeConv.id) : undefined,
        limit: PAGE,
        offset,
      })
      if (id !== fileSeqRef.current) return
      const excluded = new Set((excludeConvIds || []).map(String))
      const got = (r.items ?? []).filter((it) => !excluded.has(String(it.conversation_id)))
      setFiles((prev) => (append ? [...prev, ...got] : got))
      setFileTotal(Number(r.total ?? got.length))
      setFileHasMore(!!r.has_more)
      setFileSearched(true)
    } catch (e: any) {
      if (id !== fileSeqRef.current) return
      setFileErr(fileErrorText(e))
      if (!append) {
        setFiles([])
        setFileTotal(0)
        setFileHasMore(false)
      }
      setFileSearched(true)
    } finally {
      if (id === fileSeqRef.current) {
        setFileLoading(false)
        setFileLoadingMore(false)
      }
    }
  }

  // 关键词 / 范围 / 发送人 / 页签 任一变化：300ms 防抖后搜第一页
  useEffect(() => {
    const text = kw.trim()
    window.clearTimeout(timerRef.current)
    if (!ready) return
    if (mode === 'messages') {
      if (!text) {
        seqRef.current += 1
        setItems([])
        setTotal(0)
        setSearched(false)
        setErr('')
        setLoading(false)
        return
      }
      setLoading(true)
      timerRef.current = window.setTimeout(() => {
        void run(text, 0, false)
      }, 300)
    } else {
      if (!text) {
        fileSeqRef.current += 1
        setFiles([])
        setFileTotal(0)
        setFileHasMore(false)
        setFileSearched(false)
        setFileErr('')
        setFileLoading(false)
        return
      }
      setFileLoading(true)
      timerRef.current = window.setTimeout(() => {
        void runFiles(text, 0, false)
      }, 300)
    }
    return () => window.clearTimeout(timerRef.current)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [kw, scope, sender, ready, mode])

  const searchNow = () => {
    const text = kw.trim()
    if (!text || !ready) return
    window.clearTimeout(timerRef.current)
    if (mode === 'files') void runFiles(text, 0, false)
    else void run(text, 0, false)
  }
  const memberOpts = useMemo(
    () =>
      members.slice(0, 30).map((m) => ({
        value: m.login,
        label: `${m.name || m.login}（${m.login}）`,
      })),
    [members]
  )

  const hint =
    mode === 'files'
      ? kw.trim()
        ? ''
        : '输入文件名关键词搜索我所在会话的附件（如 pdf、方案）'
      : kw.trim()
        ? ''
        : '输入关键词搜索聊天记录'

  const scopeOptions = [
    { value: 'all', label: '全部会话' },
    { value: 'conv', label: '仅当前会话', disabled: !activeConv },
  ]

  return (
    <>
      <div className="wb-head">
        <span className="wb-title">搜索消息</span>
        <Button
          size="small"
          type="text"
          icon={<CloseOutlined />}
          onClick={onClose}
          aria-label="关闭搜索"
          style={{ marginLeft: 'auto' }}
        >
          返回
        </Button>
      </div>

      <div className="wb-srch-form">
        <Segmented
          block
          size="small"
          value={mode}
          onChange={(v) => setMode(v as Mode)}
          options={[
            { value: 'messages', label: '消息' },
            { value: 'files', label: '文件' },
          ]}
        />
        <Input
          autoFocus
          allowClear
          size="small"
          prefix={<SearchOutlined style={{ color: '#bfbfbf' }} />}
          placeholder={mode === 'files' ? '搜文件名，Ctrl+K 打开' : '搜消息内容，Ctrl+K 打开'}
          aria-label="搜索消息关键词"
          value={kw}
          onChange={(e) => setKw(e.target.value)}
          onPressEnter={searchNow}
        />
        <Segmented
          block
          size="small"
          value={scope}
          onChange={(v) => setScope(v as Scope)}
          options={scopeOptions}
        />
        {scope === 'conv' && activeConv && (
          <div className="kb-hint">当前会话：{activeConv.name}</div>
        )}
        {mode === 'messages' && (
          <AutoComplete
            allowClear
            value={sender}
            onChange={(v) => setSender((v as string) ?? '')}
            options={memberOpts}
            filterOption={false}
            placeholder="发送人（可选：从成员里选，或手输登录名）"
            aria-label="按发送人筛选"
            style={{ width: '100%' }}
          />
        )}
      </div>

      <div className="wb-scroll wb-srch-list">
        {hint && <div className="wb-srch-hint">{hint}</div>}

        {mode === 'messages' && (
          <>
            {!!err && (
              <Alert
                type="error"
                showIcon
                message={err}
                action={
                  <Button size="small" type="link" onClick={searchNow}>
                    重试
                  </Button>
                }
              />
            )}

            {loading && items.length === 0 && !err && (
              <div className="wb-srch-hint">
                <Spin size="small" /> 搜索中…
              </div>
            )}

            {!err && searched && !loading && items.length === 0 && kw.trim() && (
              <div className="wb-srch-empty">
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有找到相关消息" />
              </div>
            )}

            {items.length > 0 && (
              <div className="wb-srch-sum">
                共 {total} 条{loading ? ' · 搜索中…' : ''}
              </div>
            )}
            {items.map((it) => (
              <div
                key={it.message_id}
                className="wb-srch-item"
                role="button"
                tabIndex={0}
                onClick={() => onJump(String(it.conversation_id), String(it.message_id))}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') onJump(String(it.conversation_id), String(it.message_id))
                }}
              >
                <div className="wb-srch-top">
                  <span className="wb-srch-conv" title={it.conversation_name}>
                    {it.conversation_name || `会话 #${it.conversation_id}`}
                  </span>
                  <span className="wb-srch-time">
                    {it.created_at ? dayjs(it.created_at).format('MM-DD HH:mm') : ''}
                  </span>
                </div>
                <div className="wb-srch-who">{it.sender_name || it.sender_login || '系统'}</div>
                <div className="wb-srch-snippet">{renderSnippet(it.body || '')}</div>
              </div>
            ))}
            {items.length > 0 && items.length < total && (
              <div className="wb-srch-more">
                <Button
                  size="small"
                  type="link"
                  loading={loadingMore}
                  onClick={() => void run(kw.trim(), items.length, true)}
                >
                  加载更多（还有 {total - items.length} 条）
                </Button>
              </div>
            )}
          </>
        )}

        {mode === 'files' && (
          <>
            {!!fileErr && (
              <Alert
                type="error"
                showIcon
                message={fileErr}
                action={
                  <Button size="small" type="link" onClick={searchNow}>
                    重试
                  </Button>
                }
              />
            )}

            {fileLoading && files.length === 0 && !fileErr && (
              <div className="wb-srch-hint">
                <Spin size="small" /> 搜索中…
              </div>
            )}

            {!fileErr && fileSearched && !fileLoading && files.length === 0 && kw.trim() && (
              <div className="wb-srch-empty">
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有找到相关文件" />
              </div>
            )}

            {files.length > 0 && (
              <div className="wb-srch-sum">
                共 {fileTotal} 个文件{fileLoading ? ' · 搜索中…' : ''}
              </div>
            )}
            {files.map((it) => (
              <div
                key={it.message_id}
                className="wb-srch-item wb-srch-file"
                role="button"
                tabIndex={0}
                data-testid="wb-srch-file"
                onClick={() => onJump(String(it.conversation_id), String(it.message_id))}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') onJump(String(it.conversation_id), String(it.message_id))
                }}
              >
                <div className="wb-srch-top">
                  <span className="wb-srch-conv" title={it.conv_name}>
                    {it.conv_name || `会话 #${it.conversation_id}`}
                  </span>
                  <span className="wb-srch-time">
                    {it.created_at ? dayjs(it.created_at).format('MM-DD HH:mm') : ''}
                  </span>
                </div>
                <div className="wb-srch-file-row">
                  <FileOutlined className="wb-srch-file-icon" />
                  <span className="wb-srch-file-name" data-testid="wb-srch-file-name" title={it.file_name}>
                    {it.file_name || '附件'}
                  </span>
                  {it.kind === 'image' && <span className="wb-srch-tag">图片</span>}
                  {it.file_size ? <span className="wb-srch-file-size">{fmtSize(Number(it.file_size))}</span> : null}
                </div>
                <div className="wb-srch-who">
                  {it.sender_login || '系统'}
                  {it.mime ? ` · ${it.mime}` : ''}
                </div>
              </div>
            ))}
            {files.length > 0 && fileHasMore && (
              <div className="wb-srch-more">
                <Button
                  size="small"
                  type="link"
                  loading={fileLoadingMore}
                  onClick={() => void runFiles(kw.trim(), files.length, true)}
                >
                  加载更多
                </Button>
              </div>
            )}
          </>
        )}
      </div>
    </>
  )
}
