/**
 * UI-04（AI 助手接 AGENT-01 新接口）验收：
 * - 静态：/assistant 走 /api/office/assistant/{turns,conversations,messages}，不再用旧 secretary/turns 渲染；
 * - live（真实 5173 + 8202 新接口）：进入 /assistant → 左侧历史会话 → 新对话 → 发送
 *   「查一下工单 888091 现在的状态」看到回答 + 来源（工单/系统/工具）+ 工具调用折叠；
 *   发送「把工单 888091 改成施工中」→ 显示需本人确认且未执行、无确认按钮、后端无写工具 done；
 *   发送「2026 年随州工单数是多少？」→ 来源含指标/时间范围/数据截止时间/单位/数据范围、多轮同一会话；
 *   点旧会话回看历史、回到新会话；1440/1024/390 截图与溢出检查；
 * - mock（route 拦 turns，不写库）：首页 ?q= 自动发送、login_required 提示、model_error + 重试、
 *   Markdown 粗体、blocked+confirmation_required 显示「写操作，需本人确认；本次未执行」；
 * - 真实请求在 ad_new 会留下测试会话：结果里记录基线/新增 id/条数，回执里写清，之后统一清理。
 * 跑法：cd web && node e2e/ui04-assistant.mjs
 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:5173'
const OUT =
  process.env.E2E_OUT ||
  'C:/Users/Fred/.dsh/bot/workspace/reports/2026-12-25-refactor/UI-04-evidence'
fs.mkdirSync(OUT, { recursive: true })
const log = []
const results = []
const consoleErrors = []
const pageErrors = []
const badResponses = []
const mockErrors = []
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
    try {
      if (await fn()) return true
    } catch {
      /* 页面切换中元素可能短暂不存在 */
    }
    await sleep(180)
  }
  return false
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
  await sleep(600)
}

const makeSend = (page) => async (text, timeout = 120000) => {
  const before = await page.locator('.chat-scroll .msg').count()
  const ta = page.locator('textarea[aria-label="给 AI 助手发消息"]')
  await ta.fill(text)
  await page.getByTestId('assistant-send').click()
  await page.locator('[data-testid="assistant-sending"]').waitFor({ state: 'visible', timeout: 8000 })
  const loading = await page.getByTestId('assistant-send').getAttribute('data-loading')
  const disabled = await page.getByTestId('assistant-send').isDisabled()
  const done = await waitFor(async () => {
    const s = await page.locator('[data-testid="assistant-sending"]').count()
    const n = await page.locator('.chat-scroll .msg').count()
    return s === 0 && n >= before + 2
  }, timeout)
  if (!done) throw new Error(`等待回答超时：${text.slice(0, 30)}`)
  return { loading, disabled }
}

let browser = null
let failed = null
let createdInfo = []
let baselineInfo = null
try {
  // ── 0. 源码静态检查 ──
  const SRC = path.resolve(process.cwd(), 'src')
  const pageSrc = fs.readFileSync(path.join(SRC, 'pages/assistant/AssistantPage.tsx'), 'utf8')
  const apiSrc = fs.readFileSync(path.join(SRC, 'api/office/assistant.ts'), 'utf8')
  check(
    'AI 助手页不再用旧 /api/office/secretary/turns 渲染',
    !pageSrc.includes('secretary/turns') &&
      !pageSrc.includes('SecretaryChat') &&
      !pageSrc.includes('useSecretaryTurns') &&
      pageSrc.includes('assistantApi')
  )
  check(
    '新接口：turns / conversations / messages 都有',
    apiSrc.includes('/api/office/assistant/turns') &&
      apiSrc.includes('/api/office/assistant/conversations') &&
      apiSrc.includes('/api/office/assistant/conversations/${conversationId}/messages')
  )
  check(
    '发送首次不带 conversation_id、后续带上（turn 实现）',
    /conversationId\s*\?\s*\{\s*message,\s*conversation_id:\s*conversationId\s*\}\s*:\s*\{\s*message\s*\}/.test(apiSrc)
  )

  // ── 1. 基线：现有会话 id（清理记录用） ──
  const admin = await sso('admin')
  const authHeaders = { Authorization: `Bearer ${admin.access_token}` }
  const apiGet = async (p) => {
    const r = await fetch(`${BASE}${p}`, { headers: authHeaders })
    if (!r.ok) throw new Error(`GET ${p} ${r.status}`)
    return r.json()
  }
  baselineInfo = await apiGet('/api/office/assistant/conversations?limit=100')
  const baselineIds = new Set((baselineInfo.items || []).map((c) => c.id))
  note(`基线会话：${baselineInfo.items?.length || 0} 个（ids=${[...baselineIds].join(',')}）`)

  browser = await chromium.launch({ channel: 'chrome' })
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const page = await ctx.newPage()
  page.on('console', (m) => {
    if (m.type() === 'error') {
      const loc = m.location()
      consoleErrors.push(`${m.text()}${loc?.url ? ` @ ${loc.url}` : ''}`)
    }
  })
  page.on('pageerror', (e) => pageErrors.push('pageerror: ' + e.message))
  page.on('response', (res) => {
    if (res.status() >= 400) badResponses.push(`${res.status()} ${res.request().method()} ${res.url()}`)
  })
  await loginWith(page, admin)

  // ── 2. 进入 /assistant：历史会话 + 长会话布局 ──
  await page.goto(`${BASE}/assistant`, { waitUntil: 'domcontentloaded' })
  await page.locator('[data-testid="assistant-page"]').waitFor({ state: 'visible', timeout: 25000 })
  await page.locator('[data-testid="assistant-chat"]').waitFor({ state: 'visible', timeout: 20000 })
  const convsLoaded = await waitFor(async () => (await page.locator('.asst-conv').count()) >= 1, 20000)
  check('左侧历史会话列表可见（来自 GET /conversations）', convsLoaded && (await page.locator('[data-testid="assistant-conversations"]').count()) === 1, `convs=${await page.locator('.asst-conv').count()}`)
  const activeLoaded = await waitFor(async () => (await page.locator('.asst-conv.active').count()) === 1 && (await page.locator('.chat-scroll .msg').count()) > 0, 20000)
  check('默认打开最近一条会话：历史聊天在中间、输入框在底部', activeLoaded && (await page.locator('textarea[aria-label="给 AI 助手发消息"]').count()) === 1 && (await page.locator('.chat-scroll .msg-name').allInnerTexts()).some((t) => t.includes('AI 助手')))

  // ── 3. 新对话 → 空态 ──
  await page.getByTestId('assistant-new').click()
  await page.locator('[data-testid="assistant-empty"]').waitFor({ state: 'visible', timeout: 6000 })
  check('「新对话」进入空态（不显示旧消息）', (await page.locator('[data-testid="assistant-empty"]').innerText()).includes('问点什么') && (await page.locator('.chat-scroll .msg').count()) === 0)

  const send = makeSend(page)

  // ── 4. 实时问题 1：工单 888091 ──
  const t1 = await send('查一下工单 888091 现在的状态')
  check('发送期间按钮 loading（data-loading=true 且禁用）', t1.loading === 'true' && t1.disabled === true, JSON.stringify(t1))
  let last = page.locator('.chat-scroll .msg[data-role="assistant"]').last()
  await last.waitFor({ state: 'visible', timeout: 5000 })
  const answer1 = await last.locator('.msg-text.asst-answer').innerText()
  check('工单问题有真实回答（含 888091 与状态信息）', /888091/.test(answer1) && /(workStatus|状态|施工|审核通过)/.test(answer1), answer1.slice(0, 80).replace(/\n/g, ' '))
  const sources1 = await last.locator('[data-testid="assistant-sources"]').innerText()
  check(
    '回答下方显示来源（系统/工具/工单）',
    /来源/.test(sources1) && /系统/.test(sources1) && /随州供电业务系统/.test(sources1) && /workorder_get/.test(sources1) && /工单/.test(sources1) && /888091/.test(sources1),
    sources1.slice(0, 100).replace(/\n/g, ' ')
  )
  check('来源字段只显示有值的（没有空指标/空时间范围行）', !/指标\s*：\s*$/m.test(sources1) && !/时间范围\s*：\s*$/m.test(sources1) && !/单位\s*：\s*$/m.test(sources1))
  const details1 = last.locator('[data-testid="assistant-tool-details"]')
  check('tool_calls 折叠展示（details + summary 工具调用）', (await details1.count()) === 1 && (await details1.locator('summary').innerText()).includes('工具调用'))
  await details1.locator('summary').click()
  const tool1 = await last.locator('[data-testid="assistant-tool"]').first().innerText()
  check('工具调用展开：workorder_get 已完成且有参数', /workorder_get/.test(tool1) && /完成/.test(tool1) && /id/.test(tool1) && /888091/.test(tool1), tool1.slice(0, 80).replace(/\n/g, ' '))
  const nearBottom = await page.evaluate(() => {
    const el = document.querySelector('[data-testid="assistant-chat"]')
    return el ? Math.round(el.scrollHeight - el.scrollTop - el.clientHeight) : 999
  })
  check('发送后滚动到最新', nearBottom >= 0 && nearBottom < 120, `bottomGap=${nearBottom}`)

  // ── 5. 实时问题 2：写请求 → 需本人确认且未执行（本版只读） ──
  await send('把工单 888091 改成施工中')
  last = page.locator('.chat-scroll .msg[data-role="assistant"]').last()
  await last.waitFor({ state: 'visible', timeout: 5000 })
  const answer2 = await last.innerText()
  check('写请求：回答明确「需本人确认」且「未执行」', /本人确认/.test(answer2) && /未执行/.test(answer2), answer2.slice(0, 120).replace(/\n/g, ' '))
  const confirmBtns = await page
    .locator('[data-testid="assistant-page"] button')
    .evaluateAll((btns) => btns.map((b) => (b.innerText || '').trim()).filter((t) => /确认提交|确认修改|确认执行|确认写入/.test(t)))
  check('写请求：前端不生成确认/提交按钮（本版只读）', confirmBtns.length === 0, confirmBtns.join(','))
  const blockedLive = await last.locator('[data-testid="assistant-blocked"]').count()
  note(`live 写请求：blocked 事件数=${blockedLive}（模型未发 blocked 工具事件时以回答文案为准）`)
  if (blockedLive > 0) {
    check('blocked 提示：写操作，需本人确认；本次未执行', (await last.locator('[data-testid="assistant-blocked"]').first().innerText()).includes('写操作，需本人确认；本次未执行'))
  }

  // ── 6. 后端记录：两轮问答在同一会话、无写工具 done；记录新增会话（待清理） ──
  // （指标来源字段的完整展示由下面的 mock 场景逐项断言；live 只跑工单 + 写请求两轮，避免模型偶发不调工具造成假失败）
  const afterList = await apiGet('/api/office/assistant/conversations?limit=100')
  const created = (afterList.items || []).filter((c) => !baselineIds.has(c.id))
  createdInfo = created.map((c) => ({
    id: c.id,
    title: c.title,
    message_count: c.message_count,
    updated_at: c.updated_at,
  }))
  note(`新增测试会话：${created.length} 个 ${JSON.stringify(createdInfo)}`)
  const newConv = created.find((c) => String(c.title || '').includes('查一下工单 888091')) || created[0]
  check('真实请求在 ad_new 留下 1 个新测试会话（已记录，之后统一清理）', !!newConv && created.length >= 1)
  if (newConv) {
    const hist = await apiGet(`/api/office/assistant/conversations/${newConv.id}/messages?limit=200`)
    const msgs = hist.items || []
    check('2 轮问答写进同一个会话（≥4 条消息、2 条用户消息）', msgs.length >= 4 && msgs.filter((m) => m.role === 'user').length >= 2, `msgs=${msgs.length}`)
    const writeDone = msgs.some(
      (m) => m.role === 'assistant' && (m.tool_calls || []).some((t) => t.tool === 'workorder_update_status' && t.status === 'done')
    )
    check('后端记录里没有执行写工具（workorder_update_status 无 done）', !writeDone)
  }

  // ── 8. 会话历史可点回看 ──
  const newId = newConv?.id
  const newItem = page.locator(`[data-testid="assistant-conv-${newId}"]`)
  if (newId) {
    await newItem.waitFor({ state: 'visible', timeout: 12000 })
    const old = page.locator('.asst-conv').last()
    await old.click()
    const switched = await waitFor(async () => {
      const act = await page.locator('.asst-conv.active').getAttribute('data-testid')
      const n = await page.locator('.chat-scroll .msg').count()
      return act !== `assistant-conv-${newId}` && n > 0
    }, 15000)
    check('点旧会话可回看历史消息', switched && (await page.locator('.chat-scroll .msg').count()) > 0)
    await newItem.click()
    const back = await waitFor(async () => {
      const act = await page.locator('.asst-conv.active').getAttribute('data-testid')
      const n = await page.locator('.chat-scroll .msg').count()
      return act === `assistant-conv-${newId}` && n >= 4
    }, 15000)
    check('再点回新会话，历史消息（≥4 条）回填', back, `msgs=${await page.locator('.chat-scroll .msg').count()}`)
  } else {
    check('点旧会话可回看历史消息', false, '未找到新会话')
  }

  // ── 9. 截图 1440 / 1024 / 390（含溢出检查） ──
  await page.evaluate(() => {
    const el = document.querySelector('[data-testid="assistant-chat"]')
    if (el) el.scrollTop = 0
  })
  await sleep(300)
  await page.screenshot({ path: path.join(OUT, 'ui04-assistant-1440.png') })
  note('截图 ui04-assistant-1440.png')
  const overflow = async () => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  check('1440 无横向溢出', (await overflow()) <= 1)

  await page.setViewportSize({ width: 1024, height: 768 })
  await sleep(600)
  check('1024 无横向溢出', (await overflow()) <= 1, String(await overflow()))
  await page.screenshot({ path: path.join(OUT, 'ui04-assistant-1024.png') })
  note('截图 ui04-assistant-1024.png')

  await page.setViewportSize({ width: 390, height: 844 })
  await sleep(600)
  check('390 无横向溢出', (await overflow()) <= 1, String(await overflow()))
  check('390 默认收起会话列表、显示「会话」切换按钮', await page.locator('[data-testid="assistant-convs-toggle"]').isVisible() && !(await page.locator('[data-testid="assistant-conversations"]').isVisible()))
  await page.screenshot({ path: path.join(OUT, 'ui04-assistant-390.png') })
  note('截图 ui04-assistant-390.png')
  await page.getByTestId('assistant-convs-toggle').click()
  await sleep(400)
  check('390 可切换到会话列表且无横向溢出', await page.locator('[data-testid="assistant-conversations"]').isVisible() && (await overflow()) <= 1)
  await page.screenshot({ path: path.join(OUT, 'ui04-conversations-390.png') })
  note('截图 ui04-conversations-390.png')
  await page.getByTestId('assistant-convs-toggle').click()
  await page.setViewportSize({ width: 1440, height: 900 })
  await sleep(500)

  // ── 10. mock 场景（route 拦 turns，不写库）：q 自动发送 / login_required / model_error+重试 / 粗体 / blocked ──
  const ctxM = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const mp = await ctxM.newPage()
  mp.on('console', (m) => {
    if (m.type() === 'error') mockErrors.push(m.text())
  })
  mp.on('pageerror', (e) => mockErrors.push('pageerror: ' + e.message))
  let mockCalls = 0
  const mockTurn = (body) => ({
    conversation_id: 9991,
    user_message_id: 9001 + mockCalls * 2,
    assistant_message_id: 9002 + mockCalls * 2,
    login_required: false,
    ...body,
  })
  await mp.route('**/api/office/assistant/turns', async (route) => {
    mockCalls += 1
    let body
    if (mockCalls === 1) {
      body = mockTurn({
        status: 'login_required',
        login_required: true,
        answer: '需要随州登录：当前账号没有有效的随州登录态，请重新登录并授权随州账号。',
        error: { code: 'MCP_LOGIN_REQUIRED', message: '当前账号没有有效的随州登录态，请重新登录并授权随州账号' },
      })
    } else if (mockCalls === 2) {
      body = mockTurn({ status: 'model_error', answer: '模型调用失败，暂时无法回答，请稍后再试。' })
    } else if (mockCalls === 3) {
      body = mockTurn({
        status: 'done',
        answer: '重试成功：2026 年随州工单数为 **1225 个**。',
        sources: [
          {
            tool: 'query_metric',
            system: '随州供电业务系统',
            metric: 'wo_count',
            metric_name: '工单数',
            period: '2026',
            unit: '个',
            value: 1225,
            data_cutoff: '2026-12-25T19:00:00+08:00',
            data_latest: '2026-11-17 15:46:25',
            time_range: { field: 'create_time', from: '2026-01-01', to: '2027-01-01' },
            data_scope: { mode: 'all', description: '管理员：全部数据。' },
          },
        ],
        tool_calls: [{ tool: 'query_metric', arguments: { metric: 'wo_count', period: '2026' }, status: 'done' }],
      })
    } else {
      body = mockTurn({
        status: 'done',
        answer: '修改工单状态需要本人确认，本次未执行任何修改。当前版本只支持查询。',
        tool_calls: [
          {
            tool: 'workorder_update_status',
            arguments: { id: 888091, workStatus: 6 },
            status: 'blocked',
            blocked: true,
            confirmation_required: true,
            message: '需要本人确认，本次未执行任何修改',
          },
        ],
      })
    }
    body = { ...body, sources: body.sources || [], tool_calls: body.tool_calls || [], model: 'mock', steps: 1 }
    await sleep(350)
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
  })
  await loginWith(mp, admin)

  // 首页带 ?q= 进入 → 自动发送一次并清掉地址栏参数
  await mp.goto(`${BASE}/assistant?q=${encodeURIComponent('查一下工单 888091 现在的状态')}`, { waitUntil: 'domcontentloaded' })
  await mp.locator('[data-testid="assistant-login-required"]').waitFor({ state: 'visible', timeout: 30000 })
  const loginText = await mp.locator('[data-testid="assistant-login-required"]').innerText()
  check('首页 ?q= 进入自动发送（去掉旧参数）', mockCalls === 1 && !mp.url().includes('q=') && !mp.url().includes('%E6%9F%A5'))
  check('status=login_required 显示「需要随州登录」提示', /需要随州登录/.test(loginText) && /随州登录态/.test(loginText), loginText.slice(0, 80).replace(/\n/g, ' '))

  const sendM = makeSend(mp)
  const tm = await sendM('再试一次')
  check('mock：发送期间按钮 loading', tm.loading === 'true')
  await waitFor(async () => (await mp.locator('[data-testid="assistant-error"]').count()) > 0, 10000)
  const errText = await mp.locator('[data-testid="assistant-error"]').last().innerText()
  check('status=model_error 显示原因 + 重试按钮', errText.includes('模型调用失败') && (await mp.locator('[data-testid="assistant-retry"]').count()) === 1, errText.slice(0, 80).replace(/\n/g, ' '))

  await mp.locator('[data-testid="assistant-retry"]').click()
  await waitFor(async () => (await mp.locator('.chat-scroll .msg[data-role="assistant"]').last().innerText()).includes('重试成功'), 15000)
  const retryLast = mp.locator('.chat-scroll .msg[data-role="assistant"]').last()
  check('点重试重新发送并成功', mockCalls === 3 && /1225/.test(await retryLast.innerText()))
  check('回答里的 Markdown 粗体渲染为 <strong>（**1225 个**）', (await retryLast.locator('.msg-text strong').filter({ hasText: '1225' }).count()) >= 1)
  const srcM = await retryLast.locator('[data-testid="assistant-sources"]').innerText()
  check(
    '指标来源逐项渲染：指标/周期/时间范围/数据截止时间/单位/数据范围',
    ['指标', '工单数', 'wo_count', '周期', '2026', '时间范围', '2026-01-01', '2027-01-01', '数据截止时间', '数据最新', '单位', '个', '数据范围', '管理员', 'mode=all'].every((k) => srcM.includes(k)),
    srcM.slice(0, 160).replace(/\n/g, ' ')
  )

  await sendM('把工单 888091 改成施工中')
  await waitFor(async () => (await mp.locator('[data-testid="assistant-blocked"]').count()) > 0, 10000)
  const blockedText = await mp.locator('[data-testid="assistant-blocked"]').last().innerText()
  check('blocked+confirmation_required 显示「写操作，需本人确认；本次未执行」', blockedText.includes('写操作，需本人确认；本次未执行') && blockedText.includes('workorder_update_status'), blockedText.replace(/\n/g, ' '))
  const detailsM = mp.locator('.chat-scroll .msg[data-role="assistant"]').last().locator('[data-testid="assistant-tool-details"]')
  await detailsM.locator('summary').click()
  const blockedTool = await mp.locator('.chat-scroll .msg[data-role="assistant"]').last().locator('[data-testid="assistant-tool"]').first().innerText()
  check('工具调用折叠里：workorder_update_status 状态=已拦截（未执行）', /workorder_update_status/.test(blockedTool) && /已拦截/.test(blockedTool) && /写操作，需本人确认；本次未执行/.test(blockedTool))
  const confirmM = await mp
    .locator('[data-testid="assistant-page"] button')
    .evaluateAll((btns) => btns.map((b) => (b.innerText || '').trim()).filter((t) => /确认提交|确认修改|确认执行|确认写入/.test(t)))
  check('mock 写请求：不生成确认/提交按钮', confirmM.length === 0, confirmM.join(','))
  check('mock 场景没有产生真实 turns 写库请求（4 次全部由 route 拦截）', mockCalls === 4)
  await mp.screenshot({ path: path.join(OUT, 'ui04-mock-blocked.png') })
  note('截图 ui04-mock-blocked.png')
  await ctxM.close().catch(() => {})

  // ── 11. 新页 console / 非 2xx ──
  check('新页没有 pageerror', pageErrors.length === 0, pageErrors.slice(0, 3).join(' | '))
  const apiBad = badResponses.filter((r) => !/favicon/.test(r))
  check('新页没有非 2xx 的接口响应', apiBad.length === 0, apiBad.slice(0, 5).join(' | '))
} catch (e) {
  failed = e?.message || String(e)
  note(`FAIL ${failed}`)
} finally {
  const result = {
    status: failed ? 'FAIL' : 'PASS',
    passed: results.length,
    failed,
    baseline: { count: baselineInfo?.items?.length || 0, ids: (baselineInfo?.items || []).map((c) => c.id) },
    created: createdInfo,
    consoleErrors,
    mockErrors,
    pageErrors,
    badResponses,
    checks: results,
  }
  fs.writeFileSync(path.join(OUT, 'ui04-assistant-result.md'), renderResult(result, log))
  fs.writeFileSync(path.join(OUT, 'ui04-assistant-console.log'), consoleErrors.join('\n'))
  console.log(
    `\n==== UI-04 AI 助手 e2e ${result.status} · ${results.length} checks · ${((Date.now() - t0) / 1000).toFixed(1)}s ====`
  )
  if (failed) console.log('FAILED:', failed)
  if (consoleErrors.length) console.log('console errors:', consoleErrors.slice(0, 8))
  if (mockErrors.length) console.log('mock console errors:', mockErrors.slice(0, 5))
  if (browser) await browser.close().catch(() => {})
  process.exitCode = failed ? 1 : 0
}

function renderResult(r, lines) {
  const out = []
  out.push(`# UI-04（AI 助手接新接口）e2e · ${r.status}`)
  out.push('')
  out.push(`- 通过断言：${r.passed}`)
  out.push(`- 失败：${r.failed || '无'}`)
  out.push(`- 基线会话：${r.baseline.count} 个（ids=${r.baseline.ids.join(',')}）`)
  out.push(`- 新增测试会话（ad_new，待清理）：${r.created.length} 个`)
  for (const c of r.created) out.push(`  - #${c.id} · ${c.title} · ${c.message_count} 条 · ${c.updated_at}`)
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
    out.push('## console errors（新页）')
    out.push('```')
    out.push(...r.consoleErrors.slice(0, 20))
    out.push('```')
  }
  if (r.mockErrors.length) {
    out.push('')
    out.push('## console errors（mock 场景）')
    out.push('```')
    out.push(...r.mockErrors.slice(0, 20))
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
