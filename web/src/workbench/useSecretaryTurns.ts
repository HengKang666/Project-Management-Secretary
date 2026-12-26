import { useCallback, useEffect, useRef, useState } from 'react'
import { App } from 'antd'
import { officeApi, streamSecretaryTurns, type SecretaryStreamState } from './secretaryTurns'

/**
 * 「我的秘书」一轮 SSE（UI-02B / QA-FIX-04）：Workbench 与确认子页左侧聊天共用。
 *
 * - 发送：POST /api/office/secretary/turns，状态机在临时气泡里显示流式正文/卡片/过程/提示；
 * - 落库消息由服务端写入并 WS 推送；这里只通过 onSync 补拉，按 message_id 去重由调用方负责；
 * - 失败（无 run_id 的 error / HTTP 非 2xx / 流断）保留错误与重试；停止调 /stop（不中断流）；
 * - finish.message_id 对应的落库消息进入调用方消息列表后，由调用方调 dismiss 清掉临时气泡。
 */
export interface UseSecretaryTurnsOptions {
  /** run / finish 后把服务端落库的消息补进调用方列表（按 message_id 去重） */
  onSync: (convId: string) => void | Promise<void>
  /** 一轮 SSE 正常收尾后回调（刷新草稿/待办等） */
  onFinished?: (convId: string) => void
}

export function useSecretaryTurns(opts: UseSecretaryTurnsOptions) {
  const { message } = App.useApp()
  const [stream, setStream] = useState<SecretaryStreamState | null>(null)
  const streamRef = useRef<SecretaryStreamState | null>(null)
  streamRef.current = stream
  const seqRef = useRef(0)
  const abortRef = useRef<AbortController | null>(null)
  const optsRef = useRef(opts)
  optsRef.current = opts
  const timersRef = useRef<number[]>([])

  useEffect(
    () => () => {
      seqRef.current += 1
      abortRef.current?.abort()
      for (const t of timersRef.current) window.clearTimeout(t)
    },
    []
  )

  const dismiss = useCallback(() => {
    seqRef.current += 1
    abortRef.current?.abort()
    abortRef.current = null
    setStream(null)
  }, [])

  const send = useCallback(
    async (raw: string, convId: string, fileIds?: string[]) => {
      const text = String(raw || '').trim()
      const fids = Array.isArray(fileIds) ? fileIds.filter(Boolean) : []
      if ((!text && !fids.length) || !convId) return
      if (streamRef.current?.status === 'streaming') {
        message.info('上一条还在回答，请稍等')
        return
      }
      const seqNo = ++seqRef.current
      abortRef.current?.abort()
      const ctl = new AbortController()
      abortRef.current = ctl
      setStream({
        convId,
        userText: text,
        fileIds: fids,
        status: 'streaming',
        runId: '',
        messageId: null,
        text: '',
        card: null,
        citations: [],
        caseCard: null,
        route: null,
        tools: [],
        notices: [],
        error: '',
        stopRequested: false,
      })
      let finished = false
      const handle = (ev: any) => {
        if (seqNo !== seqRef.current || !ev || typeof ev !== 'object') return
        if (ev.type === 'run') {
          const cid = ev.conversation_id != null ? String(ev.conversation_id) : convId
          const rid = String(ev.run_id || '')
          setStream((prev) => (prev ? { ...prev, runId: rid, convId: cid } : prev))
          // 用户消息在 run 事件之前已落库：补拉（WS 通常也会推；两边按 message_id 去重）
          void optsRef.current.onSync(cid)
          return
        }
        if (ev.type === 'route') {
          setStream((prev) => (prev ? { ...prev, route: ev } : prev))
          return
        }
        if (ev.type === 'tool-call-start') {
          setStream((prev) =>
            prev ? { ...prev, tools: [...prev.tools, { name: String(ev.name || '工具'), done: false }] } : prev
          )
          return
        }
        if (ev.type === 'tool-call-result') {
          setStream((prev) => {
            if (!prev) return prev
            const tools = [...prev.tools]
            for (let i = tools.length - 1; i >= 0; i -= 1) {
              if (!tools[i].done) {
                tools[i] = { ...tools[i], done: true, error: !!ev.is_error }
                break
              }
            }
            return { ...prev, tools }
          })
          return
        }
        if (ev.type === 'text-delta') {
          const t = String(ev.text || '')
          if (t) setStream((prev) => (prev ? { ...prev, text: prev.text + t } : prev))
          return
        }
        if (ev.type === 'citation') {
          const c = {
            seq: ev.seq,
            citation_type: ev.citation_type,
            ref_id: ev.ref_id,
            title: ev.title,
            version_no: ev.version_no,
            snippet: ev.snippet,
          }
          setStream((prev) => {
            if (!prev) return prev
            const cur = prev.citations || []
            const sig = (x: any) => `${x?.seq ?? ''}:${x?.ref_id ?? ''}:${x?.citation_type ?? ''}`
            if (cur.some((x: any) => sig(x) === sig(c))) return prev
            return { ...prev, citations: [...cur, c] }
          })
          return
        }
        if (ev.type === 'case') {
          setStream((prev) => (prev ? { ...prev, caseCard: ev.case || null } : prev))
          return
        }
        if (ev.type === 'card') {
          setStream((prev) =>
            prev
              ? {
                  ...prev,
                  card: ev.card || null,
                  caseCard: ev.card?.type === 'case' ? ev.card : prev.caseCard,
                }
              : prev
          )
          return
        }
        if (ev.type === 'error') {
          const msg = String(ev.message || ev.code || '出错了')
          if (!ev.run_id) throw new Error(msg)
          setStream((prev) => (prev ? { ...prev, notices: [...prev.notices, msg] } : prev))
          return
        }
        if (ev.type === 'finish') {
          finished = true
          const st = String(ev.status || 'done')
          const ans = ev.answer ? String(ev.answer) : ''
          const mid = ev.message_id != null ? Number(ev.message_id) : null
          setStream((prev) => {
            if (!prev) return prev
            const extra: string[] = []
            if (st === 'failed') extra.push('这一轮没有正常完成')
            if (st === 'stopped') extra.push('已按停止结束本轮')
            if (mid == null) extra.push('回答已生成，但没有写入会话记录')
            return {
              ...prev,
              status: st === 'stopped' ? 'stopped' : 'done',
              text: prev.text || ans,
              messageId: mid,
              runId: String(ev.run_id || prev.runId),
              notices: extra.length ? [...prev.notices, ...extra] : prev.notices,
            }
          })
          // 助手消息在 finish 之前已落库：补拉一次；漏了再补一次（WS 也可能已经推过）
          void optsRef.current.onSync(convId)
          timersRef.current.push(
            window.setTimeout(() => {
              if (seqNo === seqRef.current) void optsRef.current.onSync(convId)
            }, 800)
          )
          return
        }
      }
      try {
        await streamSecretaryTurns(
          {
            text,
            ...(fids.length ? { file_ids: fids } : {}),
            conversation_id: Number(convId),
          },
          { signal: ctl.signal, onEvent: handle }
        )
        if (seqNo !== seqRef.current) return
        if (!finished) throw new Error('回答中断了，请重试')
        optsRef.current.onFinished?.(convId)
      } catch (e: any) {
        if (seqNo !== seqRef.current) return
        if (e?.name === 'AbortError') {
          setStream((prev) =>
            prev && prev.status === 'streaming'
              ? { ...prev, status: 'stopped', notices: [...prev.notices, '已取消'] }
              : prev
          )
          return
        }
        setStream((prev) => (prev ? { ...prev, status: 'error', error: e?.message || '发送失败' } : prev))
      } finally {
        if (abortRef.current === ctl) abortRef.current = null
      }
    },
    [message]
  )

  /** 停止生成：只调 /stop 标记本人 run（后端不中断已生成的回答，流仍会收尾） */
  const stop = useCallback(async () => {
    const st = streamRef.current
    if (!st || st.status !== 'streaming' || st.stopRequested) return
    if (!st.runId) {
      message.info('还没开始生成，稍等一下')
      return
    }
    setStream((prev) => (prev ? { ...prev, stopRequested: true } : prev))
    try {
      await officeApi.stop(st.runId)
      message.success('已请求停止')
    } catch (e: any) {
      setStream((prev) => (prev ? { ...prev, stopRequested: false } : prev))
      message.error(e?.message || '停止失败')
    }
  }, [message])

  const retry = useCallback(() => {
    const st = streamRef.current
    if (!st || st.status === 'streaming') return
    void send(st.userText, st.convId, st.fileIds)
  }, [send])

  return { stream, send, stop, retry, dismiss }
}
