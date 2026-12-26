import { useState } from 'react'
import { App, Button, Checkbox, Input, Modal } from 'antd'
import {
  CheckCircleOutlined,
  CopyOutlined,
  DislikeOutlined,
  EditOutlined,
  LikeOutlined,
  SearchOutlined,
} from '@ant-design/icons'
import {
  feedbackApi,
  feedbackErrorText,
  newFeedbackToken,
  type FeedbackPayload,
  type FeedbackType,
} from './feedbackApi'

type ModalKind = '' | 'useless' | 'correction' | 'not_found'
type CorrTab = 'answer' | 'metric' | 'doc'

const USELESS_TAGS = [
  { label: '数字不对', value: 'wrong_number' },
  { label: '引用不对', value: 'wrong_citation' },
  { label: '没答到', value: 'missed' },
  { label: '格式差', value: 'format' },
  { label: '其他', value: 'other' },
]

const CORR_TABS: { key: CorrTab; label: string }[] = [
  { key: 'answer', label: '给正确答案' },
  { key: 'metric', label: '换口径' },
  { key: 'doc', label: '补文档' },
]

/**
 * 回答反馈条（UI-02C / FB-01）：挂在 bot 消息气泡下方。
 * - 有用 / 没用（可附原因）/ 纠错（给正确答案 / 换口径 / 补文档）/ 没查到（可附原因）
 * - 复制 = 隐式 copy；采纳 = 隐式 adopt（失败静默）
 * - 提交带 client_token，失败保留原请求可重试（重试不会重复落事件）
 */
export default function FeedbackBar({
  messageId,
  runId,
  text,
}: {
  messageId: number
  runId?: string
  text?: string
}) {
  const { message } = App.useApp()
  const [busy, setBusy] = useState<'' | FeedbackType>('')
  const [sent, setSent] = useState<{ type: FeedbackType; label: string } | null>(null)
  const [err, setErr] = useState('')
  const [pending, setPending] = useState<{
    type: FeedbackType
    label: string
    body: FeedbackPayload
  } | null>(null)
  const [modal, setModal] = useState<ModalKind>('')
  const [adopted, setAdopted] = useState(false)
  const [copied, setCopied] = useState(false)

  const [tags, setTags] = useState<string[]>([])
  const [note, setNote] = useState('')
  const [nfNote, setNfNote] = useState('')
  const [corrTab, setCorrTab] = useState<CorrTab>('answer')
  const [answer, setAnswer] = useState('')
  const [basis, setBasis] = useState('')
  const [metricCode, setMetricCode] = useState('')
  const [metricText, setMetricText] = useState('')
  const [docName, setDocName] = useState('')
  const [docNote, setDocNote] = useState('')

  const doSubmit = async (type: FeedbackType, label: string, body: FeedbackPayload) => {
    if (busy) return
    setBusy(type)
    setErr('')
    setSent(null)
    const payload: FeedbackPayload = {
      ...body,
      client_token: body.client_token || newFeedbackToken(),
    }
    try {
      if (runId) await feedbackApi.submitRun(runId, payload)
      else await feedbackApi.submitMessage(messageId, payload)
      setSent({ type, label })
      setPending(null)
      setModal('')
      message.success('已收到，处理进度见「我的反馈」')
    } catch (e: any) {
      setErr(feedbackErrorText(e))
      setPending({ type, label, body: payload })
    } finally {
      setBusy('')
    }
  }

  const retry = () => {
    if (!pending) return
    void doSubmit(pending.type, pending.label, pending.body)
  }

  const openModal = (kind: ModalKind) => {
    setErr('')
    setModal(kind)
  }

  const closeModal = () => {
    if (busy) return
    setModal('')
  }

  const submitUseless = () => {
    void doSubmit('useless', '没用', {
      type: 'useless',
      content: note.trim(),
      reason_tags: tags,
    })
  }

  const submitNotFound = () => {
    void doSubmit('not_found', '没查到', {
      type: 'not_found',
      content: nfNote.trim(),
    })
  }

  const corrReady =
    corrTab === 'answer'
      ? !!answer.trim()
      : corrTab === 'metric'
        ? !!(metricText.trim() || metricCode.trim())
        : !!(docName.trim() || docNote.trim())

  const submitCorrection = () => {
    if (!corrReady) return
    if (corrTab === 'answer') {
      const a = answer.trim()
      void doSubmit('correction', '纠错（给正确答案）', {
        type: 'correction',
        flavor: 'correct_answer',
        corrected_answer: a,
        content: a,
        note: basis.trim(),
      })
    } else if (corrTab === 'metric') {
      const t = metricText.trim()
      const code = metricCode.trim()
      void doSubmit('correction', '纠错（换口径）', {
        type: 'correction',
        flavor: 'correct_metric',
        expected: t,
        content: t || `指标 ${code}`,
        target: code ? { metric_code: code } : undefined,
      })
    } else {
      const name = docName.trim()
      const dn = docNote.trim()
      void doSubmit('correction', '纠错（补文档）', {
        type: 'correction',
        flavor: 'missing_doc',
        content: dn || name,
        target: name ? { doc_name: name } : undefined,
        expected: dn || undefined,
      })
    }
  }

  const copy = async () => {
    const value = (text || '').trim()
    if (!value) {
      message.info('这条回答没有可复制的文字')
      return
    }
    try {
      await navigator.clipboard.writeText(value)
    } catch {
      message.warning('复制失败，请手动选择文本')
      return
    }
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1800)
    message.success('已复制')
    // 隐式信号失败静默，不影响聊天
    void feedbackApi.implicit('copy', { messageId, runId }).catch(() => {})
  }

  const adopt = () => {
    setAdopted(true)
    message.success('已采纳')
    void feedbackApi.implicit('adopt', { messageId, runId }).catch(() => {})
  }

  const errBox = err ? (
    <span className="wb-fb-err" role="alert">
      {err}
      {pending && (
        <Button
          size="small"
          type="link"
          loading={!!busy}
          onClick={retry}
          data-testid="feedback-retry"
        >
          重试
        </Button>
      )}
    </span>
  ) : null

  return (
    <div
      className="wb-fb"
      data-testid="feedback-bar"
      data-message-id={messageId}
      aria-label="对这条回答反馈"
    >
      <Button
        size="small"
        type="text"
        icon={<LikeOutlined />}
        className="wb-fb-btn"
        loading={busy === 'useful'}
        onClick={() => void doSubmit('useful', '有用', { type: 'useful' })}
        data-fb="useful"
      >
        有用
      </Button>
      <Button
        size="small"
        type="text"
        icon={<DislikeOutlined />}
        className="wb-fb-btn"
        onClick={() => openModal('useless')}
        data-fb="useless"
      >
        没用
      </Button>
      <Button
        size="small"
        type="text"
        icon={<EditOutlined />}
        className="wb-fb-btn"
        onClick={() => openModal('correction')}
        data-fb="correction"
      >
        纠错
      </Button>
      <Button
        size="small"
        type="text"
        icon={<SearchOutlined />}
        className="wb-fb-btn"
        onClick={() => openModal('not_found')}
        data-fb="not_found"
      >
        没查到
      </Button>
      <span className="wb-fb-sep" aria-hidden="true" />
      <Button
        size="small"
        type="text"
        icon={copied ? <CheckCircleOutlined /> : <CopyOutlined />}
        className="wb-fb-btn"
        onClick={() => void copy()}
        data-fb="copy"
      >
        {copied ? '已复制' : '复制'}
      </Button>
      <Button
        size="small"
        type="text"
        icon={<CheckCircleOutlined />}
        className={`wb-fb-btn${adopted ? ' on' : ''}`}
        onClick={adopt}
        data-fb="adopt"
      >
        {adopted ? '已采纳' : '采纳'}
      </Button>
      {sent && (
        <span className="wb-fb-sent" data-testid="feedback-sent">
          已反馈：{sent.label}
        </span>
      )}
      {errBox}
      {modal === 'useless' && (
        <Modal
          open
          title="没用：哪里不对？"
          width={460}
          okText="提交"
          cancelText="取消"
          confirmLoading={busy === 'useless'}
          onOk={submitUseless}
          onCancel={closeModal}
        >
          <div className="wb-fb-modal">
            <div className="wb-fb-modal-k">原因（可多选）</div>
            <Checkbox.Group
              className="wb-fb-check"
              options={USELESS_TAGS}
              value={tags}
              onChange={(v) => setTags(v as string[])}
            />
            <Input.TextArea
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="补充说明（可选）"
              autoSize={{ minRows: 3, maxRows: 6 }}
              maxLength={1000}
            />
            {errBox}
          </div>
        </Modal>
      )}
      {modal === 'not_found' && (
        <Modal
          open
          title="没查到：想查什么？"
          width={460}
          okText="提交"
          cancelText="取消"
          confirmLoading={busy === 'not_found'}
          onOk={submitNotFound}
          onCancel={closeModal}
        >
          <div className="wb-fb-modal">
            <div className="wb-fb-modal-k">补充说明（可选）</div>
            <Input.TextArea
              value={nfNote}
              onChange={(e) => setNfNote(e.target.value)}
              placeholder="例如：想查 2026 年某供电所的预算执行，没查到"
              autoSize={{ minRows: 3, maxRows: 6 }}
              maxLength={1000}
            />
            {errBox}
          </div>
        </Modal>
      )}
      {modal === 'correction' && (
        <Modal
          open
          title="纠错"
          width={520}
          okText="提交"
          cancelText="取消"
          confirmLoading={busy === 'correction'}
          okButtonProps={{ disabled: !corrReady }}
          onOk={submitCorrection}
          onCancel={closeModal}
        >
          <div className="wb-fb-modal">
            <div className="wb-fb-tabs" role="tablist" aria-label="纠错方式">
              {CORR_TABS.map((t) => (
                <Button
                  key={t.key}
                  size="small"
                  type={corrTab === t.key ? 'primary' : 'default'}
                  role="tab"
                  aria-selected={corrTab === t.key}
                  onClick={() => setCorrTab(t.key)}
                  data-corr-tab={t.key}
                >
                  {t.label}
                </Button>
              ))}
            </div>
            {corrTab === 'answer' && (
              <>
                <div className="wb-fb-modal-k">正确答案（必填）</div>
                <Input.TextArea
                  value={answer}
                  onChange={(e) => setAnswer(e.target.value)}
                  placeholder="这条回答应该是……"
                  autoSize={{ minRows: 3, maxRows: 8 }}
                  maxLength={2000}
                />
                <div className="wb-fb-modal-k">依据 / 链接（可选）</div>
                <Input
                  value={basis}
                  onChange={(e) => setBasis(e.target.value)}
                  placeholder="如：2026 年预算文件第 3 页 / 链接"
                  maxLength={500}
                />
              </>
            )}
            {corrTab === 'metric' && (
              <>
                <div className="wb-fb-modal-k">指标编码（可选）</div>
                <Input
                  value={metricCode}
                  onChange={(e) => setMetricCode(e.target.value)}
                  placeholder="如 MN-2026-001"
                  maxLength={120}
                />
                <div className="wb-fb-modal-k">应改成（口径 / 公式 / 数值，必填）</div>
                <Input.TextArea
                  value={metricText}
                  onChange={(e) => setMetricText(e.target.value)}
                  placeholder="如：预算执行率 = 已执行 / 预算 × 100%，不是 ÷ 已执行"
                  autoSize={{ minRows: 3, maxRows: 8 }}
                  maxLength={2000}
                />
              </>
            )}
            {corrTab === 'doc' && (
              <>
                <div className="wb-fb-modal-k">文档名 / 制度名</div>
                <Input
                  value={docName}
                  onChange={(e) => setDocName(e.target.value)}
                  placeholder="如《随州供电公司预算管理办法》"
                  maxLength={200}
                />
                <div className="wb-fb-modal-k">说明 / 链接（可选）</div>
                <Input.TextArea
                  value={docNote}
                  onChange={(e) => setDocNote(e.target.value)}
                  placeholder="这份文档应该补进知识库，因为……"
                  autoSize={{ minRows: 3, maxRows: 8 }}
                  maxLength={2000}
                />
              </>
            )}
            {errBox}
          </div>
        </Modal>
      )}
    </div>
  )
}
