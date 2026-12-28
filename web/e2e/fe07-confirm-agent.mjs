/**
 * FE-07 验收：
 * A. AI 助手确认卡（/assistant）：用 Playwright 拦截 /api/office/assistant/** 返回 mock 确认卡，
 *    测确认/取消/加载/过期/已用/非本人/出错后的可读原因与状态；不点真实写、不新建真实会话。
 * B. 工作台 → 智能体：知识 / 技能 / 工作流 / 工具四页签只读检查（真实 8202 接口，只做 GET）。
 * 跑法：cd web && node e2e/fe07-confirm-agent.mjs
 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:5173'
const OUT = process.env.E2E_OUT || 'C:/Users/Fred/.dsh/bot/workspace/reports/2026-12-27-rebuild/FE-07-evidence'
fs.mkdirSync(OUT, { recursive: true })
const log = []
const results = []
const consoleErrors = []
const pageErrors = []
const t0 = Date.now()
const note = (s) => {
  const line = `[${new Date().toISOString().slice(11, 23)}] ${s}`
  console.log(line)
  log.push(line)
}
const check = (name, cond, extra = '') => {
  if (!cond) throw new Error(`${name}${extra ? '：' + extra : ''}`)
  results.push({ name, ok: true })
  note(`PASS ${name}${extra ? ' ' + extra : ''}`)
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const waitFor = async (fn, ms = 20000, interval = 150) => {
  const start = Date.now()
  while (Date.now() - start < ms) {
    try {
      if (await fn()) return true
    } catch {
      /* waiting */
    }
    await sleep(interval)
  }
  return false
}
const shot = async (page, name) => {
  await page.screenshot({ path: path.join(OUT, `${name}.png`), fullPage: true })
  note(`截图 ${name}.png`)
}
async function sso(username) {
  const r = await fetch(`${BASE}/api/v1/auth/sso/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username }),
  })
  if (!r.ok) throw new Error(`sso ${username} ${r.status}`)
  return r.json()
}

// ── 确认卡 mock 状态 ────────────────────────────────────────────────────
const CONV_ID = 77007
const mock = {
  messages: [],
  nextMsgId: 1,
  cardSeq: 0,
  cards: new Map(), // confirm_id -> { scenario, card }
  requests: [],
  messageFetches: 0,
  delayMs: 500,
}
let mockConvTitle = ''

function nextHexId() {
  mock.cardSeq += 1
  return `fe07${String(mock.cardSeq).padStart(4, '0')}${'a'.repeat(24)}`
}
function scenarioFor(text) {
  if (text.includes('过期')) return 'expired'
  if (text.includes('已用')) return 'used'
  if (text.includes('非本人')) return 'forbidden'
  if (text.includes('出错')) return 'error'
  if (text.includes('取消')) return 'cancel'
  return 'ok'
}
function pushMessage(role, content, extra = {}) {
  const m = {
    id: mock.nextMsgId++,
    conversation_id: CONV_ID,
    role,
    content,
    created_at: new Date().toISOString(),
    status: 'done',
    tool_calls: [],
    sources: [],
    model: '',
    ...extra,
  }
  mock.messages.push(m)
  return m
}
function makeCard(scenario, assistantMessageId) {
  const id = nextHexId()
  const expires = new Date(Date.now() + 10 * 60 * 1000).toISOString()
  const card = {
    id,
    confirm_id: id,
    conversation_id: CONV_ID,
    status: 'pending',
    service: 'suizhou',
    service_name: '随州供电业务系统',
    tool: 'workorder_update_status',
    tool_name: 'workorder_update_status',
    title: '改工单状态',
    fields: [
      { label: '工单编号', value: '888091' },
      { label: '目标状态', value: '施工中（6）' },
    ],
    note: '请核对以上内容；点击确认后才会执行，取消不会做任何修改。确认 10 分钟内有效并仅可使用一次。',
    expires_at: expires,
    created_at: new Date().toISOString(),
    confirmed_at: null,
    cancelled_at: null,
    assistant_message_id: assistantMessageId,
    error: '',
  }
  mock.cards.set(id, { scenario, card })
  return card
}

function json(route, status, body) {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
}

async function installMock(page) {
  await page.route('**/api/office/assistant/**', async (route) => {
    const req = route.request()
    const url = new URL(req.url())
    const p = url.pathname.replace(/^.*\/api\/office\/assistant/, '')
    const method = req.method()
    let body = {}
    try {
      body = req.postData() ? JSON.parse(req.postData()) : {}
    } catch {
      body = {}
    }
    mock.requests.push({ method, path: p, body })

    if (method === 'GET' && p === '/conversations') {
      const items =
        mock.messages.length > 0
          ? [
              {
                id: CONV_ID,
                title: mockConvTitle,
                created_at: mock.messages[0].created_at,
                updated_at: mock.messages[mock.messages.length - 1].created_at,
                message_count: mock.messages.length,
              },
            ]
          : []
      return json(route, 200, { items, total: items.length })
    }
    if (method === 'GET' && p === `/conversations/${CONV_ID}/messages`) {
      mock.messageFetches += 1
      return json(route, 200, {
        conversation: {
          id: CONV_ID,
          title: mockConvTitle,
          created_at: mock.messages[0]?.created_at || new Date().toISOString(),
          updated_at: new Date().toISOString(),
        },
        items: mock.messages,
        total: mock.messages.length,
      })
    }
    if (method === 'POST' && p === '/turns') {
      const text = String(body.message || '')
      if (!mockConvTitle) mockConvTitle = text.slice(0, 40)
      const scenario = scenarioFor(text)
      const user = pushMessage('user', text)
      const card = makeCard(scenario, -1)
      const event = {
        tool: 'suizhou__workorder_update_status',
        arguments: { id: 888091, workStatus: 6 },
        kind: 'mcp',
        status: 'confirmation_required',
        blocked: true,
        confirmation_required: true,
        confirmation_id: card.id,
        service_code: 'suizhou',
        tool_name: 'workorder_update_status',
        business_name: '改工单状态',
        message: '「改工单状态」是写操作，已生成待确认卡，需要本人确认，尚未执行。',
      }
      const answer =
        '修改工单状态需要你确认，尚未执行。请在确认卡中核对后点击「确认」；点击「取消」不会做任何修改。'
      const assistant = pushMessage('assistant', answer, { tool_calls: [event] })
      card.assistant_message_id = assistant.id
      return json(route, 200, {
        conversation_id: CONV_ID,
        user_message_id: user.id,
        assistant_message_id: assistant.id,
        status: 'done',
        login_required: false,
        answer,
        sources: [],
        tool_calls: [event],
        confirmation: card,
        confirmations: [card],
        model: 'fe07-mock',
        steps: 2,
      })
    }
    if (method === 'POST' && p === '/confirm') {
      const id = String(body.confirm_id || '')
      const meta = mock.cards.get(id)
      await sleep(mock.delayMs)
      if (!meta) {
        return json(route, 404, { detail: { code: 'ASSISTANT_CONFIRM_NOT_FOUND', message: '没有找到这张确认卡。' } })
      }
      if (meta.scenario === 'expired') {
        meta.card.status = 'expired'
        return json(route, 410, {
          detail: { code: 'ASSISTANT_CONFIRM_EXPIRED', message: '这个确认已过期，请重新发起。' },
        })
      }
      if (meta.scenario === 'used') {
        return json(route, 409, {
          detail: { code: 'ASSISTANT_CONFIRM_USED', message: '这个确认已经使用过，不能再次确认。' },
        })
      }
      if (meta.scenario === 'forbidden') {
        return json(route, 403, {
          detail: { code: 'ASSISTANT_CONFIRM_FORBIDDEN', message: '这不是当前账号发起的确认单。' },
        })
      }
      if (meta.scenario === 'error') {
        return json(route, 500, {
          detail: { code: 'ASSISTANT_EXEC_FAILED', message: '服务暂时不可用，请稍后再试。' },
        })
      }
      const answer = '已办理「改工单状态」，回读核对一致。'
      const event = {
        tool: 'suizhou__workorder_update_status',
        service_code: 'suizhou',
        tool_name: 'workorder_update_status',
        business_name: '改工单状态',
        status: 'done',
        confirmed: true,
        confirmed_success: true,
        readback_ok: true,
        confirmation_id: id,
      }
      const msg = pushMessage('assistant', answer, { tool_calls: [event] })
      meta.card = { ...meta.card, status: 'confirmed', confirmed_at: new Date().toISOString(), readback_ok: true }
      return json(route, 200, {
        ok: true,
        confirm_id: id,
        status: 'done',
        execution_status: 'done',
        confirmation_status: 'confirmed',
        conversation_id: CONV_ID,
        assistant_message_id: msg.id,
        answer,
        confirmation: meta.card,
        readback_ok: true,
        error: '',
      })
    }
    if (method === 'POST' && p === '/cancel') {
      const id = String(body.confirm_id || '')
      const meta = mock.cards.get(id)
      await sleep(mock.delayMs)
      if (!meta) {
        return json(route, 404, { detail: { code: 'ASSISTANT_CONFIRM_NOT_FOUND', message: '没有找到这张确认卡。' } })
      }
      if (meta.scenario === 'expired') {
        meta.card.status = 'expired'
        return json(route, 410, {
          detail: { code: 'ASSISTANT_CONFIRM_EXPIRED', message: '这个确认已过期，请重新发起。' },
        })
      }
      const answer = '已取消「改工单状态」，未执行任何修改。'
      const event = {
        tool: 'suizhou__workorder_update_status',
        service_code: 'suizhou',
        tool_name: 'workorder_update_status',
        business_name: '改工单状态',
        status: 'cancelled',
        confirmed: false,
        confirmation_id: id,
      }
      const msg = pushMessage('assistant', answer, { tool_calls: [event] })
      meta.card = { ...meta.card, status: 'cancelled', cancelled_at: new Date().toISOString() }
      return json(route, 200, {
        ok: true,
        confirm_id: id,
        status: 'cancelled',
        confirmation_status: 'cancelled',
        conversation_id: CONV_ID,
        assistant_message_id: msg.id,
        answer,
        confirmation: meta.card,
      })
    }
    return json(route, 404, { detail: { code: 'FE07_MOCK_UNKNOWN', message: `未 mock 的接口 ${method} ${p}` } })
  })
}

const browser = await chromium.launch()
let failed = null
try {
  const session = await sso('admin')
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  page.on('console', (m) => {
    if (m.type() !== 'error') return
    const t = m.text()
    const u = m.location()?.url || ''
    // 本脚本故意 mock 的 410/409/403/500 会被浏览器记为 Failed to load resource；不算页面报错
    if (t.includes('Failed to load resource') && u.includes('/api/office/assistant/')) return
    consoleErrors.push(t)
  })
  page.on('pageerror', (e) => pageErrors.push(String(e)))
  await installMock(page)

  // 后端 BE-03 路由已加载（只读 openapi 检查；不调用真实 confirm/cancel）
  const backend = process.env.E2E_BACKEND || 'http://127.0.0.1:8202'
  const oa = await (await fetch(`${backend}/openapi.json`)).json()
  check(
    '8202 已加载 BE-03：POST /api/office/assistant/confirm 与 /cancel',
    !!oa?.paths?.['/api/office/assistant/confirm']?.post && !!oa?.paths?.['/api/office/assistant/cancel']?.post
  )

  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded' })
  await page.evaluate((pl) => {
    localStorage.setItem('kb_token', pl.access_token)
    localStorage.setItem('kb_user', JSON.stringify({ ...pl.user, roles: pl.roles, permissions: pl.permissions }))
  }, session)

  // ══════════ B. 工作台 → 智能体四页签（真实接口，只读） ══════════
  await page.goto(`${BASE}/workbench/agent`, { waitUntil: 'domcontentloaded' })
  await page.locator('.office-topbar').waitFor({ state: 'visible', timeout: 25000 })
  await page.getByTestId('workbench-agent').waitFor({ state: 'visible', timeout: 20000 })
  const tabs = (await page.locator('.ws-tabs button').allInnerTexts()).map((s) => s.trim())
  check('智能体页签 = 知识 / 技能 / 工作流 / 工具（无身份与风格）', tabs.join('|') === '知识|技能|工作流|工具', tabs.join('|'))
  const agentText = await page.locator('[data-testid="workbench-agent"]').innerText()
  check('页面不再出现「身份与风格」/旧配置面板', !agentText.includes('身份与风格') && (await page.locator('[data-testid="agent-identity"]').count()) === 0)

  // 知识：Kb 页（知识库与文档）
  await page.getByTestId('agent-knowledge').waitFor({ state: 'visible', timeout: 20000 })
  const kbLoaded = await waitFor(async () => (await page.locator('[data-testid="agent-knowledge"]').innerText()).includes('检索测试'), 25000)
  // Kb 默认选第一个库（可能是空的「我的资料库」）；切到「单位制度库」验证文档列表可读
  await page.locator('[data-testid="agent-knowledge"] .ant-select').first().click()
  await page.locator('.ant-select-item-option', { hasText: '单位制度库' }).first().click()
  const kbOk = await waitFor(async () => /共 20 篇/.test(await page.locator('[data-testid="agent-knowledge"]').innerText()), 25000)
  const kbText = await page.locator('[data-testid="agent-knowledge"]').innerText()
  const kbRows = await page.locator('[data-testid="agent-knowledge"] .ant-table-tbody tr.ant-table-row').count()
  check(
    '知识页签：复用 Kb（文档/库/检索测试 + 选库后 20 篇文档可读）',
    kbLoaded && kbText.includes('文档') && kbText.includes('检索测试') && kbOk && kbRows > 0,
    `rows=${kbRows} ${kbText.replace(/\s+/g, ' ').slice(0, 140)}`
  )
  await shot(page, 'fe07-agent-knowledge-1440')

  // 知识内层页签是 Kb 自己的 ?tab=（docs/libs/search），不能把外层智能体页签带跑
  await page.locator('[data-testid="agent-knowledge"] .ant-tabs-tab', { hasText: '库' }).first().click()
  await sleep(800)
  const afterKbTab = {
    outer: await page.locator('.ws-tabs button.active').first().innerText(),
    knowledge: await page.locator('[data-testid="agent-knowledge"]').count(),
  }
  check('Kb 内层页签切换后外层仍停在「知识」', afterKbTab.knowledge === 1 && afterKbTab.outer.trim() === '知识', JSON.stringify(afterKbTab))
  await page.locator('[data-testid="agent-knowledge"] .ant-tabs-tab', { hasText: '文档' }).first().click()
  await sleep(400)

  // 技能
  await page.getByTestId('agent-tab-skills').click()
  await page.getByTestId('agent-skills').waitFor({ state: 'visible', timeout: 20000 })
  const skillsOk = await waitFor(async () => (await page.locator('[data-testid="agent-skills"]').innerText()).includes('公文格式'), 25000)
  const skillsText = await page.locator('[data-testid="agent-skills"]').innerText()
  check(
    '技能页签：复用 Skills（5 个真实技能）',
    skillsOk && ['文章速读', '文章纠错', '出Excel台账', '写工作汇报', '公文格式'].every((n) => skillsText.includes(n)),
    skillsText.replace(/\s+/g, ' ').slice(0, 160)
  )
  await shot(page, 'fe07-agent-skills-1440')

  // 工作流
  await page.getByTestId('agent-tab-flows').click()
  await page.getByTestId('agent-flows').waitFor({ state: 'visible', timeout: 20000 })
  const flowsOk = await waitFor(async () => (await page.locator('[data-testid="agent-flows"] .ant-table-tbody tr.ant-table-row').count()) === 4, 25000)
  const flowsText = await page.locator('[data-testid="agent-flows"]').innerText()
  check(
    '工作流页签：复用 Flows（4 个真实流程）',
    flowsOk &&
      ['项目结算与决算到期未完成', '考评 · 项目执行效率', '考评 · 项目执行投产比', '考评 · 预算投入与指标提升投产比'].every((n) => flowsText.includes(n)),
    flowsText.replace(/\s+/g, ' ').slice(0, 200)
  )
  await shot(page, 'fe07-agent-flows-1440')
  // 点开一个流程，确认带中文说明文档（只读打开，不保存）
  await page.locator('[data-testid="agent-flows"] .ant-table-tbody a', { hasText: '项目结算与决算到期未完成' }).first().click()
  await page.locator('.ant-drawer').waitFor({ state: 'visible', timeout: 20000 })
  const docOk = await waitFor(async () => {
    const v = await page.locator('.ant-drawer textarea').first().inputValue()
    return v.length > 50
  }, 20000)
  const docVal = await page.locator('.ant-drawer textarea').first().inputValue()
  const drawerText = await page.locator('.ant-drawer').innerText()
  check('工作流说明文档：打开流程能看到中文文档正文', docOk && /[\u4e00-\u9fa5]{10,}/.test(docVal) && drawerText.includes('文档') && drawerText.includes('用中文写清'), `len=${docVal.length}`)
  await shot(page, 'fe07-agent-flow-doc-1440')
  await page.locator('.ant-drawer .ant-drawer-close').first().click()
  await waitFor(async () => (await page.locator('.ant-drawer:visible').count()) === 0, 10000)

  // 工具（只读表格）
  await page.getByTestId('agent-tab-tools').click()
  await page.getByTestId('agent-tools').waitFor({ state: 'visible', timeout: 20000 })
  const toolsOk = await waitFor(async () => {
    const n = await page.locator('[data-testid="agent-tools"] .ant-table-tbody tr.ant-table-row').count()
    const spin = await page.locator('[data-testid="agent-tools"] .ant-spin-spinning').count()
    return n >= 4 && spin === 0
  }, 25000)
  const toolHeads = (await page.locator('[data-testid="agent-tools"] .ant-table-thead th').allInnerTexts()).map((s) => s.trim())
  const toolRows = await page.locator('[data-testid="agent-tools"] .ant-table-tbody tr.ant-table-row').allInnerTexts()
  const toolCells = await page.locator('[data-testid="agent-tools"] .ant-table-tbody tr.ant-table-row').evaluateAll((trs) =>
    trs.map((tr) => [...tr.querySelectorAll('td')].map((td) => td.innerText.trim()))
  )
  const readCount = toolCells.filter((r) => r[1] === '查').length
  const writeCount = toolCells.filter((r) => r[1] === '办').length
  const toolText = await page.locator('[data-testid="agent-tools"]').innerText()
  check(
    '工具页签：只读表格列 = 业务名 / 查 办 / 所属系统 / 是否需本人确认 / 最近调用',
    toolsOk &&
      toolHeads.length === 5 &&
      toolHeads[0] === '业务名' &&
      toolHeads[1] === '查 / 办' &&
      toolHeads[2] === '所属系统' &&
      toolHeads[3] === '是否需本人确认' &&
      toolHeads[4] === '最近调用',
    toolHeads.join('|')
  )
  check(
    `工具页签：${toolCells.length} 个已启用工具（${readCount} 查 + ${writeCount} 办），写工具显示「需本人确认」`,
    toolsOk &&
      toolCells.length >= 4 &&
      readCount >= 1 &&
      writeCount >= 1 &&
      toolCells.filter((r) => r[3] === '需本人确认').length === writeCount &&
      toolCells.every((r) => r[2] === '随州供电业务系统'),
    toolCells.map((r) => r.join(' ')).join(' | ')
  )
  check(
    '工具页签：只读（无输入/开关/按钮），提示去业务系统改',
    (await page.locator('[data-testid="agent-tools"] .ant-table-tbody input, [data-testid="agent-tools"] .ant-table-tbody button, [data-testid="agent-tools"] .ant-table-tbody .ant-switch').count()) === 0 &&
      toolText.includes('业务系统') &&
      (await page.locator('[data-testid="agent-tools"] a[href="/workbench/systems"]').count()) >= 1
  )
  await shot(page, 'fe07-agent-tools-1440')
  // 页签写进 URL，刷新后仍停在工具
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.getByTestId('agent-tools').waitFor({ state: 'visible', timeout: 20000 })
  await waitFor(async () => (await page.locator('[data-testid="agent-tools"] .ant-table-tbody tr.ant-table-row').count()) >= 4, 20000)
  check('工具页签 URL ?tab=tools，刷新后仍停在工具', new URL(page.url()).searchParams.get('tab') === 'tools')
  // 1024 / 390 无横向溢出
  for (const [w, h] of [[1024, 768], [390, 844]]) {
    await page.setViewportSize({ width: w, height: h })
    await sleep(500)
    const m = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth }))
    check(`${w} 智能体-工具页无横向溢出`, m.sw <= m.iw + 1, JSON.stringify(m))
    await shot(page, `fe07-agent-tools-${w}`)
  }
  await page.setViewportSize({ width: 1440, height: 900 })

  // ══════════ A. AI 助手确认卡（mock /turns/confirm/cancel） ══════════
  await page.goto(`${BASE}/assistant`, { waitUntil: 'domcontentloaded' })
  await page.getByTestId('assistant-page').waitFor({ state: 'visible', timeout: 25000 })
  await page.getByTestId('assistant-empty').waitFor({ state: 'visible', timeout: 20000 })

  const send = async (text) => {
    await page.locator('.asst-composer textarea').fill(text)
    await page.getByTestId('assistant-send').click()
  }
  const lastCard = () => page.locator('[data-testid="assistant-confirm-card"]').last()

  // 1) 确认成功 + 卡片内容 + loading
  await send('确认成功')
  await page.locator('[data-testid="assistant-confirm-card"]').first().waitFor({ state: 'visible', timeout: 15000 })
  let card = page.locator('[data-testid="assistant-confirm-card"]').first()
  let cardId = await card.getAttribute('data-card-id')
  const cardText = await card.innerText()
  const turnsReq = mock.requests.filter((r) => r.path === '/turns')[0]
  check('发送后 turns 请求正确（首轮不带 conversation_id）', turnsReq && turnsReq.method === 'POST' && turnsReq.body.message === '确认成功' && !('conversation_id' in turnsReq.body), JSON.stringify(turnsReq?.body))
  check(
    '确认卡内容：标题 / 字段 label+value / 说明 / 有效期 / 确认+取消按钮',
    (await card.getByTestId('assistant-confirm-title').innerText()) === '改工单状态' &&
      (await card.getByTestId('assistant-confirm-field').count()) === 2 &&
      cardText.includes('工单编号') &&
      cardText.includes('888091') &&
      cardText.includes('目标状态') &&
      cardText.includes('施工中（6）') &&
      cardText.includes('点击确认后才会执行') &&
      /有效期至 \d{4}-\d{2}-\d{2}/.test(cardText) &&
      (await card.getByTestId('assistant-confirm-ok').count()) === 1 &&
      (await card.getByTestId('assistant-confirm-cancel').count()) === 1,
    cardText.replace(/\s+/g, ' ').slice(0, 220)
  )
  check(
    '卡片不展示 service/tool 技术标识与原始 JSON',
    !/workorder_update_status|suizhou|service_code|tool_name|"arguments"|\{"id"/.test(cardText),
    cardText.replace(/\s+/g, ' ').slice(0, 200)
  )
  const msgWithCard = page.locator('[data-testid="assistant-msg"]', { has: page.locator('[data-testid="assistant-confirm-card"]') }).last()
  check('有确认卡时不再重复显示带工具名/参数的拦截条', (await msgWithCard.locator('[data-testid="assistant-blocked"]').count()) === 0)
  await shot(page, 'fe07-assistant-pending-1440')

  const fetchesBefore = mock.messageFetches
  await card.getByTestId('assistant-confirm-ok').click()
  await sleep(180)
  const loading = await card
    .getByTestId('assistant-confirm-ok')
    .evaluate((el) => el.className.includes('ant-btn-loading') || el.disabled === true)
    .catch(() => false)
  check('点确认后按钮 loading/禁用', loading)
  const confOk = await waitFor(async () =>
    (await page.locator(`[data-testid="assistant-confirm-card"][data-card-id="${cardId}"]`).getAttribute('data-status')) === 'confirmed'
  , 10000)
  const confirmedCardText = await page.locator(`[data-testid="assistant-confirm-card"][data-card-id="${cardId}"]`).innerText()
  const confirmReq = mock.requests.filter((r) => r.path === '/confirm')[0]
  check('确认请求体只带 confirm_id', confirmReq && confirmReq.method === 'POST' && JSON.stringify(confirmReq.body) === JSON.stringify({ confirm_id: cardId }), JSON.stringify(confirmReq?.body))
  check(
    '确认后卡片置为「已确认」、不再有点击按钮，并刷新会话消息显示返回 answer',
    confOk &&
      confirmedCardText.includes('已确认') &&
      (await page.locator(`[data-testid="assistant-confirm-card"][data-card-id="${cardId}"]`).getByTestId('assistant-confirm-ok').count()) === 0 &&
      mock.messageFetches > fetchesBefore &&
      (await page.locator('[data-testid="assistant-msg"]').allInnerTexts()).join('\n').includes('已办理「改工单状态」，回读核对一致。'),
    `fetches ${fetchesBefore}->${mock.messageFetches}`
  )
  await shot(page, 'fe07-assistant-confirmed-1440')

  // 2) 取消成功
  await send('取消成功')
  const cancelCard = await waitFor(async () => (await page.locator('[data-testid="assistant-confirm-card"][data-status="pending"]').count()) >= 1, 15000)
  check('第二轮生成第二张待确认卡', cancelCard)
  card = page.locator('[data-testid="assistant-confirm-card"][data-status="pending"]').last()
  cardId = await card.getAttribute('data-card-id')
  await card.getByTestId('assistant-confirm-cancel').click()
  const cancelOk = await waitFor(async () =>
    (await page.locator(`[data-testid="assistant-confirm-card"][data-card-id="${cardId}"]`).getAttribute('data-status')) === 'cancelled'
  , 10000)
  const cancelReq = mock.requests.filter((r) => r.path === '/cancel')[0]
  const cancelledText = await page.locator(`[data-testid="assistant-confirm-card"][data-card-id="${cardId}"]`).innerText()
  check(
    '取消：请求带 confirm_id，卡片置为「已取消」不可再点，结果消息「未执行任何修改」出现',
    cancelReq && JSON.stringify(cancelReq.body) === JSON.stringify({ confirm_id: cardId }) &&
      cancelOk &&
      cancelledText.includes('已取消') &&
      (await page.locator(`[data-testid="assistant-confirm-card"][data-card-id="${cardId}"]`).getByTestId('assistant-confirm-cancel').count()) === 0 &&
      (await page.locator('[data-testid="assistant-msg"]').allInnerTexts()).join('\n').includes('已取消「改工单状态」，未执行任何修改。'),
    JSON.stringify(cancelReq?.body)
  )
  await shot(page, 'fe07-assistant-cancelled-1440')

  // 3) 过期 / 已用 / 非本人 / 出错
  const failCases = [
    ['确认过期', '过期', '这个确认已过期，请重新发起。'],
    ['确认已用', '已使用', '这个确认已经使用过，不能再次确认。'],
    ['确认非本人', '无权操作', '这不是当前账号发起的确认单。'],
  ]
  for (const [text, statusLabel, reason] of failCases) {
    await send(text)
    await waitFor(async () => (await page.locator('[data-testid="assistant-confirm-card"][data-status="pending"]').count()) >= 1, 15000)
    card = page.locator('[data-testid="assistant-confirm-card"][data-status="pending"]').last()
    cardId = await card.getAttribute('data-card-id')
    const cardEl = page.locator(`[data-testid="assistant-confirm-card"][data-card-id="${cardId}"]`)
    await card.getByTestId('assistant-confirm-ok').click()
    const errOk = await waitFor(async () => (await cardEl.innerText()).includes(reason), 12000)
    const cText = await cardEl.innerText()
    check(
      `${text}：显示可读原因「${reason}」，卡片置为「${statusLabel}」且不可再点`,
      errOk &&
        cText.includes(statusLabel) &&
        (await cardEl.getByTestId('assistant-confirm-ok').count()) === 0 &&
        (await cardEl.getByTestId('assistant-confirm-cancel').count()) === 0,
      cText.replace(/\s+/g, ' ').slice(0, 180)
    )
    await shot(page, `fe07-assistant-${statusLabel === '已使用' ? 'used' : statusLabel === '无权操作' ? 'forbidden' : 'expired'}-1440`)
  }

  // 4) 网络/服务出错：保留可读原因，按钮仍在（可重试）；再取消成功
  await send('确认出错')
  await waitFor(async () => (await page.locator('[data-testid="assistant-confirm-card"][data-status="pending"]').count()) >= 1, 15000)
  card = page.locator('[data-testid="assistant-confirm-card"][data-status="pending"]').last()
  cardId = await card.getAttribute('data-card-id')
  const errCardEl = page.locator(`[data-testid="assistant-confirm-card"][data-card-id="${cardId}"]`)
  await card.getByTestId('assistant-confirm-ok').click()
  const err500 = await waitFor(async () => (await errCardEl.innerText()).includes('服务暂时不可用，请稍后再试。'), 12000)
  check(
    '确认失败（HTTP 500）：显示后端可读原因，卡片仍待确认可再操作',
    err500 && (await errCardEl.getAttribute('data-status')) === 'pending' && (await errCardEl.getByTestId('assistant-confirm-ok').count()) === 1
  )
  await shot(page, 'fe07-assistant-confirm-error-1440')
  await errCardEl.getByTestId('assistant-confirm-cancel').click()
  const errThenCancel = await waitFor(async () => (await errCardEl.getAttribute('data-status')) === 'cancelled', 10000)
  check('出错后仍可取消：卡片置为已取消', errThenCancel)

  // 5) 390 待确认卡不横向溢出
  await send('确认成功')
  await waitFor(async () => (await page.locator('[data-testid="assistant-confirm-card"][data-status="pending"]').count()) >= 1, 15000)
  await page.setViewportSize({ width: 390, height: 844 })
  await sleep(500)
  const m390 = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth }))
  const pending390 = await page.locator('[data-testid="assistant-confirm-card"][data-status="pending"]').last().isVisible()
  check('390 宽度：待确认卡可见且页面无横向溢出', pending390 && m390.sw <= m390.iw + 1, JSON.stringify(m390))
  await shot(page, 'fe07-assistant-pending-390')
  await page.setViewportSize({ width: 1440, height: 900 })

  // 6) 刷新页面（mock /messages 不带卡片 payload）不应报错；未决项在回执说明
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.getByTestId('assistant-page').waitFor({ state: 'visible', timeout: 20000 })
  await sleep(800)
  check('刷新页面后会话仍加载，无 pageerror', pageErrors.length === 0, pageErrors.slice(0, 2).join(' | '))

  check('全程无 pageerror', pageErrors.length === 0, pageErrors.slice(0, 2).join(' | '))
  await page.close()
} catch (e) {
  failed = e
  note(`FAIL ${e?.message || e}`)
  try {
    const p = browser.contexts()[0]?.pages()?.[0]
    if (p) await shot(p, 'fe07-failed')
  } catch {
    /* ignore */
  }
} finally {
  await browser.close()
}

const status = failed ? 'FAIL' : 'PASS'
const dur = ((Date.now() - t0) / 1000).toFixed(1)
const out = [
  `# FE-07 AI 助手确认卡 + 智能体四页签 e2e · ${status}`,
  `- 时间：${new Date().toISOString()}`,
  `- 检查：${results.length} 条通过${failed ? '，失败：' + (failed?.message || failed) : ''}`,
  `- 耗时：${dur}s`,
  `- 页面 pageerror：${pageErrors.length}`,
  `- console error：${consoleErrors.length}`,
  `- 确认卡接口全部走 Playwright mock（未触发真实 turns/confirm/cancel，未新建助手会话）`,
  '',
  '## 检查项',
  ...results.map((r) => `- PASS ${r.name}`),
  '',
  '## console errors',
  ...consoleErrors.map((e) => `- ${e}`),
  '',
  '## 日志',
  ...log,
  '',
  failed ? 'STATUS: FAIL' : 'STATUS: PASS',
].join('\n')
fs.writeFileSync(path.join(OUT, 'fe07-confirm-agent-result.md'), out, 'utf8')
fs.writeFileSync(path.join(OUT, 'fe07-confirm-agent.log'), log.join('\n'), 'utf8')
console.log(`\n==== FE-07 确认卡+智能体 e2e ${status} · ${results.length} checks · ${dur}s ====`)
if (failed) {
  console.error(failed)
  process.exit(1)
}
