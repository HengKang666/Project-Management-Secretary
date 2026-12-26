import { agentHttp, getToken } from '../api/client'
import { APP_BASE } from '../api/base'

/**
 * 我的秘书运行时（RUN-01 / UI-02B）。
 * - `POST /api/office/secretary/turns`：SSE，`data: {json}` 事件
 *   run / route / tool-call-start / tool-call-result / citation / text-delta / card / finish / error。
 * - `POST /api/office/secretary/stop`：只标记本人 run，不中断已生成的回答。
 * - `GET /api/office/runs/{run_id}`：本人或管理员；引用原文（doc_id/chunk_id）从这里取。
 * 字段与 server/app/office/api_modules.py、runtime.py 对齐，不造字段。
 */

const CFG = { baseURL: APP_BASE || '/' }

export type SecretaryStreamStatus = 'streaming' | 'done' | 'error' | 'stopped'

export interface SecretaryTool {
  name: string
  done: boolean
  error?: boolean
}

/** 工作台里「秘书正在流式回答」的临时气泡（落库消息到达后清掉，避免重复气泡） */
export interface SecretaryStreamState {
  convId: string
  userText: string
  fileIds?: string[]
  status: SecretaryStreamStatus
  runId: string
  messageId: number | null
  text: string
  card: any | null
  /** 流式过程里的 citation 事件（最终以 card.citations / 落库消息为准） */
  citations?: any[]
  /** 事项引擎（CASE-01）case 事件/最终 case 卡；右侧确认单用 */
  caseCard?: any | null
  route: any | null
  tools: SecretaryTool[]
  notices: string[]
  error: string
  stopRequested: boolean
}

export interface TurnsPayload {
  text: string
  file_ids?: string[]
  todo_ref?: string
  draft_id?: number
  conversation_id?: number
  client_msg_id?: string
}

const errorOf = async (res: Response): Promise<Error & { code?: string; status?: number }> => {
  let msg = `秘书暂时没有响应（${res.status}）`
  let code = ''
  try {
    const d: any = await res.json()
    const det = d?.detail
    if (det) {
      if (typeof det === 'string') msg = det
      else {
        msg = det.message || msg
        code = det.code || ''
      }
    }
  } catch {
    /* 不是 JSON 就用状态码文案 */
  }
  const e: any = new Error(msg)
  e.status = res.status
  e.code = code
  return e
}

/**
 * 走一轮秘书 SSE。返回时流已结束；是否正常完成由调用方根据 finish 事件判断。
 * onEvent 抛错会取消读取并把错误抛给调用方（用于没有 run_id 的致命错误）。
 */
export async function streamSecretaryTurns(
  payload: TurnsPayload,
  opts: { signal?: AbortSignal; onEvent: (ev: any) => void }
): Promise<void> {
  const res = await fetch(`${APP_BASE}/api/office/secretary/turns`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${getToken() || ''}`,
    },
    body: JSON.stringify(payload),
    signal: opts.signal,
  })
  if (!res.ok || !res.body) throw await errorOf(res)

  const reader = res.body.getReader()
  const dec = new TextDecoder()
  let buf = ''
  const consume = (part: string) => {
    for (const line of part.split('\n')) {
      if (!line.startsWith('data:')) continue
      const raw = line.slice(5).trim()
      if (!raw) continue
      let ev: any
      try {
        ev = JSON.parse(raw)
      } catch {
        continue
      }
      opts.onEvent(ev)
    }
  }
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      buf += dec.decode(value, { stream: true })
      const parts = buf.split('\n\n')
      buf = parts.pop() || ''
      for (const part of parts) consume(part)
    }
    buf += dec.decode()
    if (buf.trim()) consume(buf)
  } catch (e) {
    try {
      await reader.cancel()
    } catch {
      /* 已经断了 */
    }
    throw e
  }
}

export const officeApi = {
  stop: (runId: string) =>
    agentHttp.post<any, { ok: boolean }>('/api/office/secretary/stop', { run_id: runId }, CFG),
  /** 运行详情：citations 里带 doc_id / chunk_id / locator（卡片的 citations 只有 seq/title/snippet） */
  getRun: (runId: string) => agentHttp.get<any, any>(`/api/office/runs/${encodeURIComponent(runId)}`, CFG),
}

const fileError = (e: any) => {
  if (e?.code === 'FILE_NOT_FOUND' || e?.status === 404) return '文件已不存在（临时文件可能已过期清理）'
  if (e?.status === 401 || e?.status === 403) return '没有权限下载这个文件'
  return e?.message || '文件下载失败，请稍后再试'
}

export const officeFileApi = {
  blob: async (url: string) => {
    const r = await fetch(url, { headers: { Authorization: `Bearer ${getToken() || ''}` } })
    if (!r.ok) {
      const e: any = new Error(fileError({ status: r.status }))
      e.status = r.status
      throw e
    }
    return r.blob()
  },
  download: async (url: string, filename: string) => {
    try {
      const blob = await officeFileApi.blob(url)
      const href = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = href
      a.download = filename || '文件'
      document.body.appendChild(a)
      a.click()
      a.remove()
      window.setTimeout(() => URL.revokeObjectURL(href), 2000)
    } catch (e: any) {
      throw new Error(fileError(e))
    }
  },
  open: async (url: string) => {
    try {
      const blob = await officeFileApi.blob(url)
      const href = URL.createObjectURL(blob)
      window.open(href, '_blank', 'noopener')
      window.setTimeout(() => URL.revokeObjectURL(href), 60000)
    } catch (e: any) {
      throw new Error(fileError(e))
    }
  },
}
