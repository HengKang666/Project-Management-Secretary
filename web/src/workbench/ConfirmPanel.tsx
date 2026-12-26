import { Button, Popconfirm, Tag } from 'antd'
import { CloseOutlined } from '@ant-design/icons'
import dayjs from 'dayjs'
import type { ActionDraft } from './actionsApi'
import {
  ActionFields,
  ReversibleNote,
  actionNameOf,
  isRuleBlocked,
  needsSecondConfirm,
  secondConfirmDescription,
  statusMetaOf,
} from './ActionCardBody'

/**
 * 确认子页右侧面板（UI-03A / UI-03B）：只负责渲染草稿与按钮，确认/取消/撤回由 ConfirmPage 调接口。
 * 字段与聊天气泡里的 ActionCard 共用 ActionCardBody；ACT-01 的二次确认、规则阻断、撤回按钮都在这里。
 */
export default function ConfirmPanel({
  draft,
  busy,
  actionError,
  notice,
  undone,
  onConfirm,
  onCancel,
  onUndo,
  onBack,
}: {
  draft: ActionDraft
  busy: '' | 'confirm' | 'cancel' | 'undo'
  /** 确认/取消接口失败且草稿状态未变时，面板内兜底显示的原因 */
  actionError?: string
  /** 状态变化/过期等需要重新确认的提示（非红错） */
  notice?: string
  /** 已调用过撤回接口（草稿本身仍是 submitted，审计链可查） */
  undone?: boolean
  onConfirm: (secondAck: boolean) => void
  onCancel: () => void
  onUndo: () => void
  onBack: () => void
}) {
  const card = draft.card || {}
  const st = statusMetaOf(draft.status)
  const irreversible = card.reversible === false
  const canAct = draft.status === 'pending' || draft.status === 'failed' || draft.status === 'unknown'
  const needsAck = needsSecondConfirm(draft)
  const ruleBlocked = isRuleBlocked(draft)
  const confirmLabel = draft.status === 'pending' ? '确认提交' : '重试提交'
  const created = draft.created_at ? dayjs(draft.created_at).format('YYYY-MM-DD HH:mm') : ''
  const expires = draft.expires_at ? dayjs(draft.expires_at).format('YYYY-MM-DD HH:mm') : ''
  const hint =
    (typeof card.confirm_hint === 'string' && card.confirm_hint.trim()) ||
    '一次确认一张令牌，绑定当前参数；提交后按幂等键对账。'
  const errText = (actionError || '').trim()
  const noticeText = (notice || '').trim()

  return (
    <div className="office-confirm-panel-card" data-testid="confirm-panel">
      <div className="office-confirm-panel-head">
        <div className="office-confirm-panel-headmain">
          <div className="office-confirm-panel-title">{actionNameOf(draft)}</div>
          <div className="office-confirm-panel-sub">
            草稿 #{draft.draft_id}
            {created ? ` · 创建于 ${created}` : ''}
          </div>
        </div>
        <Tag color={st.color} className="wb-acard-tag office-confirm-status">
          {st.text}
        </Tag>
        <Button
          type="text"
          size="small"
          icon={<CloseOutlined />}
          aria-label="回聊天"
          onClick={onBack}
        />
      </div>

      <div className="office-confirm-panel-body">
        <ActionFields draft={draft} />
        <ReversibleNote card={card} />

        {draft.status === 'pending' && expires && (
          <div className="office-confirm-panel-expire">
            有效期至 {expires}（过期未确认不会提交业务系统）
          </div>
        )}

        {draft.status === 'submitted' && (
          <div className="wb-acard-result ok office-confirm-result">
            已提交
            {draft.receipt_id ? ` · 回执单号：${draft.receipt_id}` : ''}
            {!draft.receipt_id && draft.result ? ` · ${JSON.stringify(draft.result).slice(0, 120)}` : ''}
            {draft.already_submitted ? '（之前已提交过，没有重复提交）' : ''}
          </div>
        )}
        {undone && (
          <div className="wb-acard-result muted office-confirm-result" data-testid="undone-note">
            已撤回，原提交记录保留可审计
          </div>
        )}
        {draft.status === 'failed' && (
          <div className="wb-acard-result bad office-confirm-result">
            提交失败：{draft.error || '业务系统返回失败'}
          </div>
        )}
        {draft.status === 'unknown' && (
          <div className="wb-acard-result warn office-confirm-result">
            结果未知：{draft.error || '执行超时，已触发对账'}
            {draft.reconcile?.found === false ? '（对账暂未找到单据）' : ''}
            <span className="office-confirm-poll"> 每 3 秒只读核对一次，最多 5 次</span>
          </div>
        )}
        {draft.status === 'cancelled' && (
          <div className="wb-acard-result muted office-confirm-result">已取消，未提交业务系统</div>
        )}
        {draft.status === 'expired' && (
          <div className="wb-acard-result muted office-confirm-result">
            草稿已过期（24 小时未确认），未调用提交；请回聊天重新发起
          </div>
        )}

        {noticeText && !canAct && (
          <div className="wb-acard-result warn office-confirm-result" data-testid="confirm-notice">
            {noticeText}
          </div>
        )}
        {errText && draft.status !== 'failed' && draft.status !== 'unknown' && (
          <div className="wb-acard-result bad office-confirm-result">操作失败：{errText}</div>
        )}

        {canAct ? (
          <div className="office-confirm-actions">
            <Button
              size="middle"
              loading={busy === 'cancel'}
              disabled={busy === 'confirm'}
              onClick={onCancel}
              data-testid="confirm-cancel"
            >
              取消
            </Button>
            {ruleBlocked ? (
              <Button
                type="primary"
                danger={irreversible}
                size="middle"
                disabled
                className="wb-acard-confirm"
                data-testid="confirm-submit"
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
                onConfirm={() => onConfirm(true)}
              >
                <Button
                  type="primary"
                  danger={irreversible}
                  size="middle"
                  loading={busy === 'confirm'}
                  disabled={busy === 'cancel'}
                  className="wb-acard-confirm"
                  data-testid="confirm-submit"
                >
                  {confirmLabel}
                </Button>
              </Popconfirm>
            ) : (
              <Button
                type="primary"
                size="middle"
                loading={busy === 'confirm'}
                disabled={busy === 'cancel'}
                className="wb-acard-confirm"
                data-testid="confirm-submit"
                onClick={() => onConfirm(false)}
              >
                {confirmLabel}
              </Button>
            )}
          </div>
        ) : (
          <div className="office-confirm-actions">
            {draft.status === 'submitted' && !!draft.undo_tool && !undone && (
              <Button
                size="middle"
                loading={busy === 'undo'}
                onClick={onUndo}
                data-testid="confirm-undo"
              >
                撤回提交
              </Button>
            )}
            <Button type="primary" size="middle" onClick={onBack} data-testid="confirm-back">
              回到聊天
            </Button>
          </div>
        )}

        {canAct && (
          <div className="office-confirm-hint">
            {ruleBlocked
              ? '规则校验未通过，本次不能提交；可取消后在聊天里修改'
              : hint}
          </div>
        )}
        {noticeText && canAct && (
          <div className="office-confirm-hint" data-testid="confirm-notice">
            {noticeText}
          </div>
        )}
        <div className="office-confirm-audit">
          写操作只走业务系统接口，本人确认后才执行；有依据、有审计。
        </div>
      </div>
    </div>
  )
}
