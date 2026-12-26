import type { ReactNode } from 'react'
import { Button, Empty, Result, Spin } from 'antd'

export type PageStateKind = 'loading' | 'empty' | 'error' | 'forbidden' | 'notfound'

/**
 * 统一页面状态占位（FND-02）：加载 / 空 / 错误 / 无权限 / 查无此物。
 * 只负责表现；重试、跳转由调用方给 onRetry / extra，不在这里编动作。
 */
export default function PageState({
  kind,
  text,
  hint,
  onRetry,
  retryText = '重试',
  extra,
}: {
  kind: PageStateKind
  /** 主文案（如「没有找到相关消息」） */
  text?: string
  /** 次要说明 */
  hint?: string
  onRetry?: () => void
  retryText?: string
  extra?: ReactNode
}) {
  if (kind === 'loading') {
    return (
      <div className="ui-state ui-state-loading" role="status" aria-live="polite">
        <Spin size="small" />
        <span>{text || '加载中…'}</span>
      </div>
    )
  }
  if (kind === 'empty') {
    return (
      <div className="ui-state ui-state-empty">
        <Empty description={text || '还没有内容'}>{extra}</Empty>
      </div>
    )
  }
  const meta =
    kind === 'forbidden'
      ? { status: '403' as const, title: text || '没有权限' }
      : kind === 'notfound'
        ? { status: '404' as const, title: text || '没有找到' }
        : { status: 'error' as const, title: text || '加载失败' }
  return (
    <div className="ui-state">
      <Result
        status={meta.status}
        title={meta.title}
        subTitle={hint}
        extra={
          extra ??
          (onRetry ? (
            <Button type="primary" onClick={onRetry}>
              {retryText}
            </Button>
          ) : undefined)
        }
      />
    </div>
  )
}
