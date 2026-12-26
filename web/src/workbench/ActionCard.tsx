import { useState } from 'react'
import { App, Button, Popconfirm, Tag } from 'antd'
import { ThunderboltOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import { actionsApi, type ActionDraft, type ConfirmDraftBody } from './actionsApi'
import {
  ActionFields,
  ReversibleNote,
  actionNameOf,
  isRuleBlocked,
  needsSecondConfirm,
  secondConfirmDescription,
  statusMetaOf,
} from './ActionCardBody'

export { raw, actionNameOf } from './ActionCardBody'

/**
 * 业务动作确认卡（T15/T16 + ACT-01）：挂在消息流里，不弹窗。
 * 确认前必须让人看到「影响金额」与「是否可撤销」；确认后才 POST confirm。
 * ACT-01：need_second_confirm / 不可撤销 → Popconfirm 二次确认并带 second_ack:true；
 * 普通草稿带最新 state_hash；409 SECOND_CONFIRM_REQUIRED 也会兜底弹一次再重发；
 * 可撤回动作提交后给「撤回提交」（POST /undo）。
 */
export default function ActionCard({
  draft,
  onChanged,
}: {
  draft: ActionDraft
  onChanged: () => void | Promise<void>
}) {
  const { message, modal } = App.useApp()
  const [busy, setBusy] = useState<'' | 'confirm' | 'cancel' | 'undo'>('')
  const [undone, setUndone] = useState(false)
  const card = draft.card || {}
  const st = statusMetaOf(draft.status)
  const canAct = draft.status === 'pending' || draft.status === 'failed' || draft.status === 'unknown'
  const irreversible = card.reversible === false
  const needsAck = needsSecondConfirm(draft)
  const ruleBlocked = isRuleBlocked(draft)

  const confirm = async (secondAck = false) => {
    setBusy('confirm')
    try {
      const body: ConfirmDraftBody = {}
      if (draft.state_hash) body.state_hash = draft.state_hash
      if (secondAck) body.second_ack = true
      const d = await actionsApi.confirmDraft(draft.draft_id, body)
      if (d.status === 'submitted') {
        message.success(d.receipt_id ? `已提交，回执单号 ${d.receipt_id}` : '已提交')
      } else if (d.status === 'unknown') {
        message.warning('提交结果未知（已触发对账），请稍后核对')
      } else if (d.status === 'failed') {
        message.error(d.error || '提交失败')
      } else {
        message.info('已提交，结果待确认')
      }
      await onChanged()
    } catch (e: any) {
      const code = e?.code
      if (code === 'SECOND_CONFIRM_REQUIRED' && !secondAck) {
        // 旧草稿没有 need_second_confirm 字段时，按后端错误码再弹一次二次确认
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
        message.warning('业务状态已变化，已重新拉取草稿，请核对后重新确认')
      } else if (code === 'DRAFT_EXPIRED') {
        message.warning(e?.message || '草稿已过期（24 小时）')
      } else if (code === 'DRAFT_STATE') {
        message.info('这条草稿状态已变化，已刷新')
      } else {
        message.error(e?.message || '提交失败')
      }
      await onChanged()
    } finally {
      setBusy('')
    }
  }

  const cancel = async () => {
    setBusy('cancel')
    try {
      await actionsApi.cancelDraft(draft.draft_id)
      message.success('已取消，未提交业务系统')
      await onChanged()
    } catch (e: any) {
      message.error(e?.message || '取消失败')
      await onChanged()
    } finally {
      setBusy('')
    }
  }

  const undo = async () => {
    setBusy('undo')
    try {
      const r = await actionsApi.undoDraft(draft.draft_id)
      if (r?.status === 'undone') {
        setUndone(true)
        message.success('已撤回，原提交记录保留可审计')
      } else {
        message.info('撤回已受理')
      }
      await onChanged()
    } catch (e: any) {
      const code = e?.code
      if (code === 'UNDO_NOT_AVAILABLE') message.warning(e?.message || '该操作不可撤回')
      else if (code === 'DRAFT_STATE') message.info(e?.message || '当前状态不能撤回')
      else message.error(e?.message || '撤回失败')
      await onChanged()
    } finally {
      setBusy('')
    }
  }

  const when = draft.created_at ? dayjs(draft.created_at).format('MM-DD HH:mm') : ''
  const confirmLabel = draft.status === 'pending' ? '确认提交' : '重试提交'

  return (
    <div className={`wb-acard ${draft.status}`} data-draft-id={draft.draft_id}>
      <div className="wb-acard-head">
        <ThunderboltOutlined className="wb-acard-icon" />
        <span className="wb-acard-title">业务动作确认</span>
        <span className="wb-acard-name">{actionNameOf(draft)}</span>
        <span className="wb-acard-when">{when}</span>
        <Tag color={st.color} className="wb-acard-tag">
          {st.text}
        </Tag>
      </div>

      <ActionFields draft={draft} />

      <ReversibleNote card={card} />

      {draft.status === 'submitted' && (
        <div className="wb-acard-result ok">
          已提交
          {draft.receipt_id ? ` · 回执单号：${draft.receipt_id}` : ''}
          {!draft.receipt_id && draft.result ? ` · ${JSON.stringify(draft.result).slice(0, 120)}` : ''}
        </div>
      )}
      {undone && (
        <div className="wb-acard-result muted" data-testid="undone-note">
          已撤回，原提交记录保留可审计
        </div>
      )}
      {draft.status === 'failed' && (
        <div className="wb-acard-result bad">提交失败：{draft.error || '业务系统返回失败'}</div>
      )}
      {draft.status === 'unknown' && (
        <div className="wb-acard-result warn">
          结果未知：{draft.error || '执行超时，已触发对账'}
          {draft.reconcile?.found === false ? '（对账暂未找到单据）' : ''}
        </div>
      )}
      {draft.status === 'cancelled' && <div className="wb-acard-result muted">已取消，未提交业务系统</div>}
      {draft.status === 'expired' && (
        <div className="wb-acard-result muted">已过期（24 小时未确认），未提交业务系统</div>
      )}

      {draft.status === 'submitted' && !!draft.undo_tool && !undone && (
        <div className="wb-acard-actions wb-acard-undo-row">
          <Button
            size="small"
            loading={busy === 'undo'}
            onClick={() => void undo()}
            className="wb-acard-undo"
            data-testid="acard-undo"
          >
            撤回提交
          </Button>
          <span className="wb-acard-hint">调用业务系统撤回接口，同样走审计</span>
        </div>
      )}

      {canAct && (
        <div className="wb-acard-actions">
          {ruleBlocked ? (
            <Button
              type="primary"
              danger={irreversible}
              size="small"
              disabled
              className="wb-acard-confirm"
              title="规则校验未通过，不能提交"
            >
              {confirmLabel}
            </Button>
          ) : needsAck ? (
            <Popconfirm
              title="确认提交？"
              description={secondConfirmDescription(draft)}
              okText="确认提交"
              cancelText="再想想"
              onConfirm={() => void confirm(true)}
            >
              <Button
                type="primary"
                danger={irreversible}
                size="small"
                loading={busy === 'confirm'}
                className="wb-acard-confirm"
              >
                {confirmLabel}
              </Button>
            </Popconfirm>
          ) : (
            <Button
              type="primary"
              size="small"
              loading={busy === 'confirm'}
              className="wb-acard-confirm"
              onClick={() => void confirm(false)}
            >
              {confirmLabel}
            </Button>
          )}
          <Button
            size="small"
            loading={busy === 'cancel'}
            className="wb-acard-cancel"
            onClick={() => void cancel()}
          >
            取消
          </Button>
          <span className="wb-acard-hint">
            {ruleBlocked
              ? '规则校验未通过，本次不能提交；可取消后在聊天里修改'
              : card.confirm_hint || '点确认后才调用业务提交；不确认 24 小时后草稿过期'}
          </span>
        </div>
      )}
    </div>
  )
}
