import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { App, Button } from 'antd'
import PageState from '../../components/ui/PageState'
import ConfirmPanel from '../../workbench/ConfirmPanel'
import ConfirmChatPane from '../../workbench/ConfirmChatPane'
import { actionsApi, type ActionDraft, type ConfirmDraftBody } from '../../workbench/actionsApi'
import { secondConfirmDescription } from '../../workbench/ActionCardBody'

/**
 * 写操作确认子页（UI-03A）：OfficeShell 内，左侧继续聊天、右侧确认面板。
 * 只用现有 actionsApi（getDraft / confirmDraft / cancelDraft）；ACT-01 新字段的展示位留在 ConfirmPanel。
 */
export default function ConfirmPage() {
  const { draftId } = useParams()
  const navigate = useNavigate()
  const { message, modal } = App.useApp()
  const id = Number(draftId)
  const valid = !!draftId && Number.isInteger(id) && id > 0

  const [draft, setDraft] = useState<ActionDraft | null>(null)
  const [loading, setLoading] = useState(true)
  const [booted, setBooted] = useState(false)
  const [loadErr, setLoadErr] = useState<{ status?: number; message: string } | null>(null)
  const [busy, setBusy] = useState<'' | 'confirm' | 'cancel' | 'undo'>('')
  const [actionError, setActionError] = useState('')
  /** 状态变化/过期等提示（非红错）；撤回成功后置 undone（草稿仍是 submitted，审计链可查） */
  const [notice, setNotice] = useState('')
  const [undone, setUndone] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setLoadErr(null)
    if (!valid) {
      setLoading(false)
      setBooted(true)
      setLoadErr({ status: 404, message: '没有这个动作草稿' })
      return
    }
    try {
      const d = await actionsApi.getDraft(id)
      setDraft(d)
    } catch (e: any) {
      const status = e?.status
      setLoadErr({
        status,
        message:
          e?.message ||
          (status === 404
            ? '没有这个动作草稿'
            : status === 403
              ? '只有草稿发起人本人或管理员能看'
              : '草稿加载失败'),
      })
    } finally {
      setLoading(false)
      setBooted(true)
    }
  }, [id, valid])

  useEffect(() => {
    setDraft(null)
    setActionError('')
    setNotice('')
    setUndone(false)
    void load()
  }, [load])

  /** 静默刷新草稿（确认/取消失败后对齐服务端状态） */
  const refresh = async () => {
    if (!valid) return
    try {
      const d = await actionsApi.getDraft(id)
      setDraft(d)
      setLoadErr(null)
    } catch {
      /* 保留旧状态，错误原因已由 actionError 提示 */
    }
  }

  const confirm = async (secondAck = false) => {
    if (!draft || busy) return
    setBusy('confirm')
    setActionError('')
    setNotice('')
    try {
      const body: ConfirmDraftBody = {}
      if (draft.state_hash) body.state_hash = draft.state_hash
      if (secondAck) body.second_ack = true
      const d = await actionsApi.confirmDraft(draft.draft_id, body)
      setDraft(d)
      if (d.status === 'submitted') {
        message.success(d.receipt_id ? `已提交，回执单号 ${d.receipt_id}` : '已提交')
      } else if (d.status === 'unknown') {
        message.warning('提交结果未知（已触发对账），请稍后核对')
      } else if (d.status === 'failed') {
        message.error(d.error || '提交失败')
      } else {
        message.info('已提交，结果待确认')
      }
    } catch (e: any) {
      const code = e?.code
      const msg = e?.message || '提交失败'
      if (code === 'SECOND_CONFIRM_REQUIRED' && !secondAck) {
        // 草稿没带 need_second_confirm（旧草稿/旧卡）时按错误码兜底二次确认
        modal.confirm({
          title: '需要二次确认',
          content: secondConfirmDescription(draft),
          okText: '确认提交',
          cancelText: '再想想',
          onOk: () => void confirm(true),
        })
        return
      }
      if (code === 'STATE_CHANGED') {
        setNotice('业务状态已变化，已刷新草稿；请核对最新内容后重新确认')
        message.warning('业务状态已变化，已刷新草稿，请核对后重新确认')
      } else if (code === 'DRAFT_EXPIRED') {
        setNotice(msg)
        message.warning(msg)
      } else if (code === 'DRAFT_STATE') {
        setNotice('这条草稿状态已变化，已刷新')
        message.info('这条草稿状态已变化，已刷新')
      } else {
        setActionError(msg)
        message.error(msg)
      }
      await refresh()
    } finally {
      setBusy('')
    }
  }

  const cancel = async () => {
    if (!draft || busy) return
    setBusy('cancel')
    setActionError('')
    setNotice('')
    try {
      const d = await actionsApi.cancelDraft(draft.draft_id)
      setDraft(d)
      message.success('已取消，未提交业务系统')
    } catch (e: any) {
      const msg = e?.message || '取消失败'
      setActionError(msg)
      message.error(msg)
      await refresh()
    } finally {
      setBusy('')
    }
  }

  const undo = async () => {
    if (!draft || busy) return
    setBusy('undo')
    setActionError('')
    setNotice('')
    try {
      const r = await actionsApi.undoDraft(draft.draft_id)
      if (r?.status === 'undone') {
        setUndone(true)
        message.success('已撤回，原提交记录保留可审计')
      } else {
        message.info('撤回已受理')
      }
    } catch (e: any) {
      const code = e?.code
      const msg = e?.message || '撤回失败'
      if (code === 'UNDO_NOT_AVAILABLE') {
        setNotice(msg)
        message.warning(msg)
      } else if (code === 'DRAFT_STATE') {
        setNotice(msg)
        message.info(msg)
      } else {
        setActionError(msg)
        message.error(msg)
      }
      await refresh()
    } finally {
      setBusy('')
    }
  }

  // 结果未知：每 3 秒只读核对一次，最多 5 次；绝不自动重发 confirm
  useEffect(() => {
    if (!draft || draft.status !== 'unknown') return
    let n = 0
    const timer = window.setInterval(async () => {
      n += 1
      if (n > 5) {
        window.clearInterval(timer)
        return
      }
      try {
        const d = await actionsApi.getDraft(draft.draft_id)
        if (d.status !== 'unknown') {
          window.clearInterval(timer)
          setDraft(d)
        } else {
          setDraft((prev) =>
            prev
              ? { ...prev, reconcile: d.reconcile ?? prev.reconcile, error: d.error || prev.error }
              : d
          )
        }
      } catch {
        /* 只读刷新失败，下次再试 */
      }
    }, 3000)
    return () => window.clearInterval(timer)
  }, [draft?.status, draft?.draft_id])

  const goChat = () => navigate('/chat')
  const goHome = () => navigate('/')

  const errKind =
    loadErr?.status === 403 ? 'forbidden' : loadErr?.status === 404 ? 'notfound' : 'error'

  return (
    <div className="office-confirm-page" data-testid="confirm-page">
      <div className="office-confirm-crumb">
        <Link to="/" className="office-confirm-crumb-home">
          ← 首页
        </Link>
        <span className="office-confirm-crumb-sep">/</span>
        <span className="office-confirm-crumb-title">工单确认</span>
        <span className="office-confirm-crumb-hint">左侧继续聊天，右侧确认后提交</span>
      </div>

      <div className="office-confirm-split">
        <section className="office-confirm-chat" aria-label="继续聊天">
          {booted ? (
            <ConfirmChatPane taskId={draft?.task_id ?? null} />
          ) : (
            <div className="wb-col office-confirm-chat-main office-confirm-chat-state">
              <PageState kind="loading" text="正在打开会话…" />
            </div>
          )}
        </section>

        <aside className="office-confirm-panel" aria-label="确认面板">
          {loading && !booted ? (
            <div className="office-confirm-panel-state">
              <PageState kind="loading" text="正在读取草稿…" />
            </div>
          ) : loadErr ? (
            <div className="office-confirm-panel-state" data-testid="confirm-load-error">
              <PageState
                kind={errKind}
                text={
                  loadErr.status === 403
                    ? '只有草稿发起人本人或管理员能看'
                    : loadErr.status === 404
                      ? '没有这个动作草稿'
                      : '草稿加载失败'
                }
                hint={
                  loadErr.status === 403
                    ? loadErr.message
                    : loadErr.status === 404
                      ? '草稿可能已被删除，或链接有误；可以回聊天重新发起'
                      : loadErr.message
                }
                extra={
                  <div className="office-confirm-state-actions">
                    {errKind === 'error' && (
                      <Button type="primary" onClick={() => void load()}>
                        重试
                      </Button>
                    )}
                    <Button type={errKind === 'error' ? 'default' : 'primary'} onClick={goChat}>
                      回到聊天
                    </Button>
                    <Button onClick={goHome}>回首页</Button>
                  </div>
                }
              />
            </div>
          ) : !draft ? (
            <div className="office-confirm-panel-state">
              <PageState kind="loading" text="正在读取草稿…" />
            </div>
          ) : (
            <ConfirmPanel
              draft={draft}
              busy={busy}
              actionError={actionError}
              notice={notice}
              undone={undone}
              onConfirm={(ack) => void confirm(ack)}
              onCancel={() => void cancel()}
              onUndo={() => void undo()}
              onBack={goChat}
            />
          )}
        </aside>
      </div>
    </div>
  )
}
