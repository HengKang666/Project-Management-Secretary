import { useCallback, useEffect, useState } from 'react'
import ActionCard from './ActionCard'
import { actionsApi, type ActionDraft } from './actionsApi'

/** 轮询我的动作草稿：后端没有对应的 WS 事件，3 秒一轮；操作后由回调立即刷新 */
export function useActionDrafts(intervalMs = 3000) {
  const [drafts, setDrafts] = useState<ActionDraft[]>([])
  const [loaded, setLoaded] = useState(false)
  const [err, setErr] = useState('')

  const refresh = useCallback(async () => {
    try {
      const r = await actionsApi.listDrafts()
      setDrafts(r.items ?? [])
      setErr('')
    } catch (e: any) {
      setErr(e?.message || '动作草稿拉取失败')
    } finally {
      setLoaded(true)
    }
  }, [])

  useEffect(() => {
    void refresh()
    const t = window.setInterval(() => void refresh(), intervalMs)
    return () => window.clearInterval(t)
  }, [refresh, intervalMs])

  return { drafts, loaded, err, refresh }
}

/** 聊天里只挂「要人处理」的卡 + 刚提交完 15 分钟内的结果卡 */
export function visibleDrafts(drafts: ActionDraft[]) {
  const now = Date.now()
  return drafts.filter((d) => {
    if (d.status === 'pending' || d.status === 'failed' || d.status === 'unknown') return true
    if (d.status === 'submitted') {
      const ts = Date.parse(d.submitted_at || d.created_at || '')
      return Number.isFinite(ts) && now - ts < 15 * 60 * 1000
    }
    return false
  })
}

/** 聊天消息流底部的业务动作确认卡（不弹窗、不抢焦点） */
export default function ActionCards({ flashDraftId = '' }: { flashDraftId?: string }) {
  const { drafts, refresh, err } = useActionDrafts()
  const list = visibleDrafts(drafts)
  // 深链 ?draft=<id>：拿到草稿后滚到这张卡并高亮 2.4 秒（卡片本身带 data-draft-id）
  useEffect(() => {
    if (!flashDraftId) return
    const el = document.querySelector(`.wb-acard[data-draft-id="${flashDraftId}"]`)
    if (!el) return
    el.classList.add('flash')
    el.scrollIntoView({ block: 'center', behavior: 'smooth' })
    const t = window.setTimeout(() => el.classList.remove('flash'), 2400)
    return () => {
      window.clearTimeout(t)
      el.classList.remove('flash')
    }
  }, [flashDraftId, list.length])
  if (!list.length && !err) return null
  return (
    <div className="wb-acards">
      {err && <div className="wb-acards-err">业务动作卡片暂时拉不到：{err}</div>}
      {list.map((d) => (
        <ActionCard key={d.draft_id} draft={d} onChanged={refresh} />
      ))}
    </div>
  )
}
