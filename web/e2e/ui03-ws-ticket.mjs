/**
 * UI-03（WebSocket 迁到一次性票据 + AI 助手改称呼）验收：
 * - 静态：web/src 里不再有 /ws/chat?token= 的 JWT 用法；chatApi 先 POST /api/chat/ws-ticket 再拼 /ws/chat?ticket=；
 *   三处连接点每次连接/重连都重新取票，4401 有上限重试；
 * - 5173 live：/assistant 打开后先 POST /api/chat/ws-ticket（JWT 在 Authorization 头），WS URL 带 ticket= 不带 token=/JWT；
 *   连接保持打开；主动断开后自动重连并取新票（旧票不复用）；能收到服务端心跳 ping 帧；
 * - /chat（同事与群聊）的 WS 同样走票据；
 * - AI 助手页可见称呼/头像为「AI 助手」（不是「秘书」）。
 * 只读：不发消息、不建任务/通知；除登录/取票/WS 连接外无写操作（票据仅内存）。
 * 跑法：cd web && node e2e/ui03-ws-ticket.mjs
 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:5173'
const OUT =
  process.env.E2E_OUT ||
  'C:/Users/Fred/.dsh/bot/workspace/reports/2026-12-25-refactor/UI-03-evidence'
fs.mkdirSync(OUT, { recursive: true })
const log = []
const results = []
const consoleErrors = []
const pageErrors = []
const badResponses = []
const t0 = Date.now()
const clock = () => new Date().toISOString().slice(11, 23)
const note = (s) => {
  const line = `[${clock()}] ${s}`
  console.log(line)
  log.push(line)
}
const check = (name, cond, extra = '') => {
  if (!cond) throw new Error(`${name}${extra ? '：' + extra : ''}`)
  results.push({ name, ok: true })
  note(`PASS ${name}${extra ? ' ' + extra : ''}`)
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const waitFor = async (fn, ms = 30000) => {
  const start = Date.now()
  while (Date.now() - start < ms) {
    if (await fn()) return true
    await sleep(150)
  }
  return false
}
const mask = (t) => (t ? `${t.slice(0, 4)}…${t.slice(-2)}` : '(none)')
function walk(dir, out = []) {
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, e.name)
    if (e.isDirectory()) walk(p, out)
    else out.push(p)
  }
  return out
}

const sso = async (username) => {
  const r = await fetch(`${BASE}/api/v1/auth/sso/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username }),
  })
  if (!r.ok) throw new Error(`sso ${username} ${r.status}`)
  return r.json()
}

const loginWith = async (page, payload) => {
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded' })
  await page.evaluate((pl) => {
    localStorage.setItem('kb_token', pl.access_token)
    localStorage.setItem(
      'kb_user',
      JSON.stringify({ ...pl.user, roles: pl.roles, permissions: pl.permissions })
    )
  }, payload)
  await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' })
  await page.locator('.office-topbar').waitFor({ state: 'visible', timeout: 25000 })
  await sleep(800)
}

let browser = null
let failed = null
try {
  // ── 0. 源码静态检查 ──
  const SRC = path.resolve(process.cwd(), 'src')
  const srcFiles = walk(SRC).filter((f) => /\.(ts|tsx)$/.test(f))
  const tokenUrlHits = srcFiles.filter((f) => /\/ws\/chat\?token=/.test(fs.readFileSync(f, 'utf8')))
  check(
    '源码里没有把 JWT 拼进 WS URL（无 /ws/chat?token=）',
    tokenUrlHits.length === 0,
    tokenUrlHits.map((f) => path.basename(f)).join(',')
  )
  const chatApiSrc = fs.readFileSync(path.join(SRC, 'workbench/chatApi.ts'), 'utf8')
  check(
    'chatApi 先取票再连：/api/chat/ws-ticket → /ws/chat?ticket=',
    chatApiSrc.includes("'/api/chat/ws-ticket'") &&
      chatApiSrc.includes('/ws/chat?ticket=') &&
      !chatApiSrc.includes('/ws/chat?token=')
  )
  for (const [label, rel] of [
    ['AI 助手 SecretaryChat', 'pages/secretary/SecretaryChat.tsx'],
    ['协作/旧工作台 LegacyWorkbench', 'workbench/LegacyWorkbench.tsx'],
    ['确认子页左栏 ConfirmChatPane', 'workbench/ConfirmChatPane.tsx'],
  ]) {
    const s = fs.readFileSync(path.join(SRC, rel), 'utf8')
    check(`${label}：每次连接/重连都 await wsUrl()（重新取票）`, /await wsUrl\(/.test(s))
    check(`${label}：4401 重新取票重连且有上限（不死循环）`, /4401/.test(s) && /(authTries|authRetryRef)/.test(s))
  }
  check(
    'chatApi 不再把 JWT 读进 WS URL（wsUrl 不再用 getToken）',
    !/wsUrl[\s\S]{0,400}getToken/.test(chatApiSrc)
  )

  // ── 1. live 环境 ──
  browser = await chromium.launch({ channel: 'chrome' })
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const page = await ctx.newPage()
  // 记录页面自己创建的 WebSocket，用于主动断开模拟掉线（不碰 Vite HMR 的另类 WS）
  await page.addInitScript(() => {
    const Orig = window.WebSocket
    function Wrapped(url, protocols) {
      const ws = protocols === undefined ? new Orig(url) : new Orig(url, protocols)
      try {
        ;(window.__dshSockets = window.__dshSockets || []).push(ws)
      } catch {
        /* ignore */
      }
      return ws
    }
    Wrapped.prototype = Orig.prototype
    for (const k of ['CONNECTING', 'OPEN', 'CLOSING', 'CLOSED']) {
      try {
        Wrapped[k] = Orig[k]
      } catch {
        /* ignore */
      }
    }
    window.WebSocket = Wrapped
  })

  const wsEvents = []
  const ticketReqs = []
  const jwtUrlLeaks = []
  page.on('response', (res) => {
    if (res.status() >= 400) badResponses.push(`${res.status()} ${res.request().method()} ${res.url()}`)
  })
  page.on('request', (req) => {
    const u = req.url()
    if (u.includes('eyJ')) jwtUrlLeaks.push(u.replace(/eyJ[^&/]+/g, 'eyJ…'))
    if (u.includes('/api/chat/ws-ticket')) {
      const h = req.headers()
      ticketReqs.push({
        method: req.method(),
        url: u,
        hasBearer: String(h['authorization'] || '').startsWith('Bearer '),
      })
    }
  })
  page.on('websocket', (ws) => {
    const u = ws.url()
    if (!u.includes('/ws/chat')) return
    let ticket = ''
    try {
      ticket = new URL(u.replace(/^ws/, 'http')).searchParams.get('ticket') || ''
    } catch {
      /* ignore */
    }
    const ev = { url: u, ticket, closes: [], frames: [] }
    wsEvents.push(ev)
    ws.on('close', () => ev.closes.push(Date.now()))
    ws.on('framereceived', (f) => {
      const s = String(f.payload).slice(0, 400)
      // /chat 的 after_seq=0 会先收到历史消息帧；心跳 ping 必须单独留证（不能被前 5 帧挤掉）
      if (ev.frames.length < 5 || s.includes('"ping"')) ev.frames.push(s.slice(0, 160))
    })
    ws.on('socketerror', (e) => ev.frames.push('socketerror:' + String(e)))
  })
  page.on('console', (m) => {
    if (m.type() === 'error') {
      const loc = m.location()
      consoleErrors.push(`${m.text()}${loc?.url ? ` @ ${loc.url}` : ''}`)
    }
  })
  page.on('pageerror', (e) => pageErrors.push('pageerror: ' + e.message))

  const admin = await sso('admin')
  await loginWith(page, admin)

  // ── 2. /assistant（UI-04 起用新接口，不再开 WS）：称呼/头像与输入框 ──
  await page.goto(`${BASE}/assistant`, { waitUntil: 'domcontentloaded' })
  await page.locator('[data-testid="assistant-page"]').waitFor({ state: 'visible', timeout: 25000 })
  await page.locator('[data-testid="assistant-chat"]').waitFor({ state: 'visible', timeout: 20000 })
  await waitFor(() => page.locator('.chat-scroll .msg').count().then((n) => n > 0), 15000)
  check('/assistant（UI-04 新接口）不连旧 WS（无 /ws/chat 连接）', wsEvents.length === 0, `ws=${wsEvents.length}`)

  const names = await page.locator('.chat-scroll .msg-name').allInnerTexts()
  check(
    'AI 助手页：输入框 aria-label 为「给 AI 助手发消息」',
    (await page.locator('textarea[aria-label="给 AI 助手发消息"]').count()) === 1
  )
  check(
    'AI 助手页：消息称呼/头像为 AI 助手（无「秘书」）',
    names.some((n) => n.includes('AI 助手')) &&
      !names.some((n) => n.includes('秘书')) &&
      (await page.locator('.chat-scroll .msg-avatar.ai').count()) > 0 &&
      (await page.locator('.chat-scroll .msg-avatar').filter({ hasText: '秘' }).count()) === 0,
    names.join('|')
  )
  await page.screenshot({ path: path.join(OUT, 'ui03-assistant-1440.png') })
  note('截图 ui03-assistant-1440.png')

  // ── 3. /chat（同事与群聊）：先取票，再用 ticket 连 WS ──
  await page.goto(`${BASE}/chat`, { waitUntil: 'domcontentloaded' })
  await page.locator('[data-testid="chat-page"]').waitFor({ state: 'visible', timeout: 25000 })
  const got1 = await waitFor(() => wsEvents.length >= 1, 30000)
  check('/chat（同事与群聊）打开后连上 /ws/chat', got1, `ws=${wsEvents.length}`)
  const ev1 = wsEvents[0]
  check(
    '/chat 的 WS URL 带一次性票据、不带 JWT（无 token= / eyJ）',
    /\/ws\/chat\?/.test(ev1.url) &&
      /[?&]ticket=/.test(ev1.url) &&
      !/[?&]token=/.test(ev1.url) &&
      !ev1.url.includes('eyJ') &&
      ev1.ticket.length >= 32,
    `ticketLen=${ev1.ticket.length} ticket=${mask(ev1.ticket)}`
  )
  check('/chat 的 WS URL 保留 after_seq 参数', /[?&]after_seq=/.test(ev1.url), ev1.url.replace(/ticket=[^&]+/, 'ticket=***'))

  const gotReq = await waitFor(() => ticketReqs.length >= 1, 8000)
  check(
    '先 POST /api/chat/ws-ticket 取票（JWT 在 Authorization 头）',
    gotReq && ticketReqs[0].method === 'POST' && ticketReqs[0].hasBearer,
    JSON.stringify({ method: ticketReqs[0]?.method, bearer: ticketReqs[0]?.hasBearer })
  )
  check(
    '取票请求的 URL 不带 JWT / token 查询参数',
    ticketReqs.every((r) => !r.url.includes('eyJ') && !/[?&]token=/.test(r.url))
  )

  await sleep(2500)
  check('票据连接保持打开（没有被 4401 拒绝）', ev1.closes.length === 0, `closes=${ev1.closes.length}`)

  // ── 4. 主动断开 /chat 的 WS → 自动重连并重新取票（旧票一次性） ──
  const closedN = await page.evaluate(() => {
    const list = (window.__dshSockets || []).filter((s) => String(s.url).includes('/ws/chat'))
    list.forEach((s) => {
      try {
        s.close(4000, 'ui03 reconnect test')
      } catch {
        /* ignore */
      }
    })
    return list.length
  })
  check('找到页面当前的 /ws/chat 连接并主动断开', closedN >= 1, `closed=${closedN}`)
  const got2 = await waitFor(() => wsEvents.length >= 2, 20000)
  check('断线后自动重连（产生新的 WS 连接）', got2, `ws=${wsEvents.length}`)
  if (got2) {
    const ev2 = wsEvents[1]
    check(
      '重连重新取票：新连接带新票据、不复用旧票',
      ev2.ticket.length >= 32 &&
        ev2.ticket !== ev1.ticket &&
        /[?&]ticket=/.test(ev2.url) &&
        !/[?&]token=/.test(ev2.url) &&
        !ev2.url.includes('eyJ'),
      `old=${mask(ev1.ticket)} new=${mask(ev2.ticket)}`
    )
    check('重连前再次 POST /api/chat/ws-ticket', ticketReqs.length >= 2, `ticketReqs=${ticketReqs.length}`)
    await sleep(2000)
    check('重连后的票据连接保持打开', ev2.closes.length === 0, `closes=${ev2.closes.length}`)
  }

  // ── 5. 真实实时帧（服务端 30s 心跳 ping）：证明票据连接活且能收推送 ──
  const gotPing = await waitFor(
    () => wsEvents.some((e) => e.frames.some((f) => f.includes('"ping"'))),
    40000
  )
  check(
    '票据连接收到服务端实时帧（心跳 ping）',
    gotPing,
    wsEvents.map((e) => `frames=${e.frames.length}`).join(',')
  )

  // ── 6. 全页抓包：没有 JWT 出现在任何 URL ──
  check(
    '整页抓包：没有任何请求或 WS URL 带 JWT（eyJ）',
    jwtUrlLeaks.length === 0 && wsEvents.every((e) => !e.url.includes('eyJ')),
    jwtUrlLeaks.slice(0, 3).join(',')
  )
  check(
    '所有 /ws/chat 连接均为票据连接（无 token= 查询参数）',
    wsEvents.length >= 2 && wsEvents.every((e) => !/[?&]token=/.test(e.url)),
    `ws=${wsEvents.length}`
  )
  check(
    '每次 WS 连接前都重新取票（取票数 ≥ /ws/chat 连接数）',
    ticketReqs.length >= wsEvents.length,
    `tickets=${ticketReqs.length} ws=${wsEvents.length}`
  )
} catch (e) {
  failed = e?.message || String(e)
  note(`FAIL ${failed}`)
} finally {
  const result = {
    status: failed ? 'FAIL' : 'PASS',
    passed: results.length,
    failed,
    consoleErrors,
    pageErrors,
    badResponses,
    checks: results,
  }
  fs.writeFileSync(path.join(OUT, 'ui03-ws-ticket-result.md'), renderResult(result, log))
  fs.writeFileSync(path.join(OUT, 'ui03-ws-ticket-console.log'), consoleErrors.join('\n'))
  console.log(
    `\n==== UI-03 WS 票据 e2e ${result.status} · ${results.length} checks · ${((Date.now() - t0) / 1000).toFixed(1)}s ====`
  )
  if (failed) console.log('FAILED:', failed)
  if (consoleErrors.length) console.log('console errors:', consoleErrors.slice(0, 8))
  if (pageErrors.length) console.log('page errors:', pageErrors.slice(0, 8))
  if (browser) await browser.close().catch(() => {})
  process.exitCode = failed ? 1 : 0
}

function renderResult(r, lines) {
  const out = []
  out.push(`# UI-03（WS 一次性票据 + AI 助手改称呼）e2e · ${r.status}`)
  out.push('')
  out.push(`- 通过断言：${r.passed}`)
  out.push(`- 失败：${r.failed || '无'}`)
  out.push('')
  out.push('## 断言')
  for (const c of r.checks) out.push(`- [x] ${c.name}`)
  out.push('')
  out.push('## 运行日志')
  out.push('```')
  out.push(...lines)
  out.push('```')
  if (r.consoleErrors.length) {
    out.push('')
    out.push('## console errors')
    out.push('```')
    out.push(...r.consoleErrors.slice(0, 20))
    out.push('```')
  }
  if (r.pageErrors.length) {
    out.push('')
    out.push('## page errors')
    out.push('```')
    out.push(...r.pageErrors.slice(0, 20))
    out.push('```')
  }
  if (r.badResponses.length) {
    out.push('')
    out.push('## 非 2xx 响应（仅记录）')
    out.push('```')
    out.push(...r.badResponses.slice(0, 20))
    out.push('```')
  }
  return out.join('\n')
}
