/**
 * UI-02：AI 助手回答里的 Markdown 表格渲染
 * 1) 真实方式：admin 在 /assistant 新对话问「今年预算分配了多少」，验证真实回答里的表格渲染（记录新增会话/消息 id，不清理）。
 * 2) mock 方式：验证单元格内 **粗体** / `行内代码`、对齐、长表格在消息内横向滚动、窄屏不撑破页面、非表格文本不变。
 * 跑法：cd web && node e2e/ui02-assistant-tables.mjs
 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:5173'
const OUT = 'C:/Users/Fred/.dsh/bot/workspace/reports/2026-12-27-final/screenshots'
const EVD = 'C:/Users/Fred/.dsh/bot/workspace/reports/2026-12-27-final'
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
const waitFor = async (fn, ms = 30000, interval = 200) => {
  const t = Date.now()
  while (Date.now() - t < ms) {
    try {
      if (await fn()) return true
    } catch {
      /* wait */
    }
    await sleep(interval)
  }
  return false
}
const shot = async (page, name) => {
  await page.screenshot({ path: path.join(OUT, name), fullPage: false })
  note(`截图 ${name}`)
}
async function api(p, token, method = 'GET', body) {
  const r = await fetch(BASE + p, {
    method,
    headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await r.text()
  let data = text
  try {
    data = JSON.parse(text)
  } catch {
    /* text */
  }
  return { status: r.status, data }
}
async function sso(u) {
  const r = await api('/api/v1/auth/sso/login', null, 'POST', { username: u })
  if (r.status !== 200) throw new Error(`sso ${u} ${r.status}`)
  return r.data
}
const evidence = { startedAt: new Date().toISOString(), real: {}, mock: {} }

// ── 真实方式 ─────────────────────────────────────────────────────────────
async function runReal() {
  const auth = await sso('admin')
  const token = auth.access_token
  const before = (await api('/api/office/assistant/conversations?limit=100', token)).data.items || []
  const realResp = []
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 1400 }, locale: 'zh-CN' })
  const page = await ctx.newPage()
  page.on('console', (m) => {
    if (m.type() === 'error') consoleErrors.push({ part: 'real', text: m.text(), url: m.location()?.url || '' })
  })
  page.on('pageerror', (e) => pageErrors.push({ part: 'real', text: String(e) }))
  page.on('response', async (r) => {
    try {
      if (r.request().method() === 'POST' && r.url().includes('/api/office/assistant/turns')) {
        realResp.push(await r.json())
      }
    } catch {
      /* ignore */
    }
  })
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded' })
  await page.evaluate((pl) => {
    localStorage.setItem('kb_token', pl.access_token)
    localStorage.setItem('kb_user', JSON.stringify({ ...pl.user, roles: pl.roles, permissions: pl.permissions }))
  }, auth)
  await page.goto(`${BASE}/assistant`, { waitUntil: 'domcontentloaded' })
  await page.getByTestId('assistant-page').waitFor({ state: 'visible', timeout: 25000 })
  await sleep(800)
  await page.getByTestId('assistant-new').click()
  await page.getByTestId('assistant-empty').waitFor({ state: 'visible', timeout: 15000 })
  await page.locator('.asst-composer textarea').fill('今年预算分配了多少')
  await page.getByTestId('assistant-send').click()
  const ok = await waitFor(async () => {
    const n = await page.locator('[data-testid="assistant-msg"]').count()
    const sending = await page.locator('[data-testid="assistant-sending"]').count()
    return n >= 1 && sending === 0
  }, 240000)
  if (!ok) throw new Error('等待真实回答超时')
  await sleep(900)
  const last = page.locator('[data-testid="assistant-msg"]').last()
  await last.locator('[data-testid="assistant-md-table"]').first().waitFor({ state: 'visible', timeout: 15000 })
  const tables = last.locator('[data-testid="assistant-md-table"]')
  const tableCount = await tables.count()
  const table = tables.first()
  const head = (await table.locator('thead th').allInnerTexts()).map((s) => s.trim())
  const bodyRows = await table.locator('tbody tr').count()
  const bodyText = await table.locator('tbody').innerText()
  const msgText = await last.innerText()
  const wrap = table.locator('xpath=..')
  const wrapStyle = await wrap.evaluate((el) => {
    const cs = getComputedStyle(el)
    return { overflowX: cs.overflowX, maxWidth: cs.maxWidth, whiteSpace: cs.whiteSpace }
  })
  const strongCount = await last.locator('strong').count()
  check('真实回答：Markdown 表格渲染为 <table> 元素', tableCount >= 1, `tables=${tableCount}`)
  check('真实表格：表头正确（单位 / 预算金额（元））', head.length >= 2 && head.includes('单位') && head.some((h) => h.includes('预算金额')), head.join('|'))
  check('真实表格：数据行含 4 个单位和全市合计', bodyRows >= 5 && ['广水市供电公司', '随县供电公司', '曾都区供电公司', '高新区供电中心', '全市合计'].every((s) => bodyText.includes(s)), `rows=${bodyRows}`)
  check('真实表格：不再显示管道原文（|---|---|）', !msgText.includes('|---') && !msgText.includes('| ---'), msgText.replace(/\s+/g, ' ').slice(0, 120))
  check('真实表格：外层容器可横向滚动（overflow-x:auto）', wrapStyle.overflowX === 'auto' && wrapStyle.maxWidth === '100%', JSON.stringify(wrapStyle))
  check('真实回答：粗体仍然生效', strongCount >= 1, `strong=${strongCount}`)
  check('真实回答：表格外的正文仍保留', msgText.includes('依据') && msgText.includes('2750'))
  await shot(page, '08-助手-表格.png')
  const resp = realResp[0] || {}
  evidence.real = {
    conversationId: resp.conversation_id,
    userMessageId: resp.user_message_id,
    assistantMessageId: resp.assistant_message_id,
    status: resp.status,
    baselineConvIds: before.map((c) => c.id),
    tableCount,
    heads: head,
    bodyRows,
    wrapStyle,
    strongCount,
    answerHead: (await last.innerText()).slice(0, 500),
  }
  await page.setViewportSize({ width: 390, height: 844 })
  await sleep(500)
  const m390 = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth }))
  check('真实回答：390 宽度页面无横向溢出', m390.sw <= m390.iw + 1, JSON.stringify(m390))
  await ctx.close()
}

// ── mock 方式：单元格粗体/代码、对齐、长表格滚动、窄屏 ─────────────────────
async function runMock() {
  const auth = await sso('admin')
  const mock = { messages: [], nextId: 1, convId: 88001 }
  const answer = `**开头粗体** 和 \`行内代码\` 段落。

| 指标 | 说明 | 数值 | 单位 | 口径 | 来源 | 备注 |
|:---|---:|---:|---|---|---|---|
| **工单数** | 含 \`wo_count\` | 1,225 | 个 | 统计周期内未删除 | 项目工单 | 这是用来撑宽表格的较长备注文本，确保表格宽度超过消息容器，只在消息内横向滚动 |
| **预算配置合计** | 含 \`budget_allocation_total\` | 27,500,000 | 元 | 年度预算配置 | 县公司预算配置 | 再放一段较长备注文本让表格在 1440 宽度下也超出容器，验证横向滚动条确实可用 |

结尾文本 **保留**，\`still_code\` 也在。`
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 1400 }, locale: 'zh-CN' })
  const page = await ctx.newPage()
  page.on('console', (m) => {
    if (m.type() === 'error') consoleErrors.push({ part: 'mock', text: m.text(), url: m.location()?.url || '' })
  })
  page.on('pageerror', (e) => pageErrors.push({ part: 'mock', text: String(e) }))
  await page.route('**/api/office/assistant/**', async (route) => {
    const req = route.request()
    const url = new URL(req.url())
    const p = url.pathname.replace(/^.*\/api\/office\/assistant/, '')
    const method = req.method()
    const json = (status, body) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
    if (method === 'GET' && p === '/conversations') {
      const items = mock.messages.length
        ? [{ id: mock.convId, title: '表格测试', created_at: new Date().toISOString(), updated_at: new Date().toISOString(), message_count: mock.messages.length }]
        : []
      return json(200, { items, total: items.length })
    }
    if (method === 'GET' && p === `/conversations/${mock.convId}/messages`) {
      return json(200, { conversation: { id: mock.convId, title: '表格测试' }, items: mock.messages, total: mock.messages.length })
    }
    if (method === 'POST' && p === '/turns') {
      let body = {}
      try {
        body = JSON.parse(req.postData() || '{}')
      } catch {
        /* ignore */
      }
      const user = { id: mock.nextId++, conversation_id: mock.convId, role: 'user', content: body.message || '', created_at: new Date().toISOString() }
      mock.messages.push(user)
      const asst = {
        id: mock.nextId++,
        conversation_id: mock.convId,
        role: 'assistant',
        content: answer,
        status: 'done',
        tool_calls: [],
        sources: [],
        model: 'ui02-mock',
        created_at: new Date().toISOString(),
      }
      mock.messages.push(asst)
      return json(200, {
        conversation_id: mock.convId,
        user_message_id: user.id,
        assistant_message_id: asst.id,
        status: 'done',
        login_required: false,
        answer,
        sources: [],
        tool_calls: [],
        confirmation: null,
        confirmations: [],
        model: 'ui02-mock',
        steps: 1,
      })
    }
    return json(404, { detail: { code: 'UI02_MOCK_UNKNOWN', message: `未 mock：${method} ${p}` } })
  })
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded' })
  await page.evaluate((pl) => {
    localStorage.setItem('kb_token', pl.access_token)
    localStorage.setItem('kb_user', JSON.stringify({ ...pl.user, roles: pl.roles, permissions: pl.permissions }))
  }, auth)
  await page.goto(`${BASE}/assistant`, { waitUntil: 'domcontentloaded' })
  await page.getByTestId('assistant-empty').waitFor({ state: 'visible', timeout: 20000 })
  await page.locator('.asst-composer textarea').fill('表格测试')
  await page.getByTestId('assistant-send').click()
  await waitFor(async () => (await page.locator('[data-testid="assistant-msg"]').count()) >= 1 && (await page.locator('[data-testid="assistant-sending"]').count()) === 0, 30000)
  await sleep(500)
  const last = page.locator('[data-testid="assistant-msg"]').last()
  const table = last.locator('[data-testid="assistant-md-table"]')
  await table.waitFor({ state: 'visible', timeout: 10000 })
  const headCells = (await table.locator('thead th').allInnerTexts()).map((s) => s.trim())
  const bodyRows = await table.locator('tbody tr').count()
  const cellStrong = (await table.locator('tbody strong').allInnerTexts()).map((s) => s.trim())
  const cellCode = (await table.locator('tbody code').allInnerTexts()).map((s) => s.trim())
  const tableText = await table.innerText()
  const msgText = await last.innerText()
  check('mock 表格：7 列、表头对齐解析正确', headCells.length === 7 && headCells[0] === '指标' && headCells[2] === '数值', headCells.join('|'))
  check('mock 表格：数据行 2 行', bodyRows === 2, `rows=${bodyRows}`)
  check('mock 表格：单元格内 **粗体** 渲染为 <strong>', cellStrong.includes('工单数') && cellStrong.includes('预算配置合计') && !tableText.includes('**'), `strong=${cellStrong.join(',')}`)
  check('mock 表格：单元格内 `行内代码` 渲染为 <code>', cellCode.includes('wo_count') && cellCode.includes('budget_allocation_total') && !tableText.includes('`'), `code=${cellCode.join(',')}`)
  const aligns = await table.locator('tbody tr').first().locator('td').evaluateAll((tds) => tds.map((td) => getComputedStyle(td).textAlign))
  check('mock 表格：冒号对齐生效（第 1 列 left / 第 2 列 right / 第 3 列 right）', aligns[0] === 'left' && aligns[1] === 'right' && aligns[2] === 'right', aligns.join(','))
  check('mock：表格外文本仍保留粗体/行内代码', msgText.includes('开头粗体') && msgText.includes('行内代码') && msgText.includes('结尾文本') && msgText.includes('保留') && msgText.includes('still_code') && !msgText.includes('**'))
  const wrap = table.locator('xpath=..')
  const scroll1440 = await wrap.evaluate((el) => ({ sw: el.scrollWidth, cw: el.clientWidth, ox: getComputedStyle(el).overflowX }))
  check('mock：1440 下长表格在消息内横向滚动（不撑破页面）', scroll1440.ox === 'auto' && scroll1440.sw > scroll1440.cw + 1, JSON.stringify(scroll1440))
  const doc1440 = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth }))
  check('mock：1440 下页面无横向溢出', doc1440.sw <= doc1440.iw + 1, JSON.stringify(doc1440))
  await table.scrollIntoViewIfNeeded()
  await shot(page, '16-助手-表格-粗体代码长表.png')
  await page.setViewportSize({ width: 390, height: 844 })
  await sleep(500)
  const scroll390 = await wrap.evaluate((el) => ({ sw: el.scrollWidth, cw: el.clientWidth, ox: getComputedStyle(el).overflowX }))
  const doc390 = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth }))
  check('mock：390 下长表格在消息内横向滚动且页面无横向溢出', scroll390.ox === 'auto' && scroll390.sw > scroll390.cw + 1 && doc390.sw <= doc390.iw + 1, JSON.stringify({ scroll390, doc390 }))
  await table.scrollIntoViewIfNeeded()
  await shot(page, '17-助手-表格-窄屏.png')
  evidence.mock = { headCells, bodyRows, cellStrong, cellCode, aligns, scroll1440, doc1440, scroll390, doc390 }
  await ctx.close()
}

const browser = await chromium.launch()
let failed = null
try {
  await runReal()
  await runMock()
  check('全程无 pageerror', pageErrors.length === 0, pageErrors.slice(0, 2).map((x) => x.text).join(' | '))
} catch (e) {
  failed = e
  note(`FAIL ${e?.message || e}`)
} finally {
  await browser.close()
}

const status = failed ? 'FAIL' : 'PASS'
const dur = ((Date.now() - t0) / 1000).toFixed(1)
const out = [
  `# UI-02 AI 助手 Markdown 表格渲染 e2e · ${status}`,
  `- 时间：${new Date().toISOString()}`,
  `- 检查：${results.length} 条通过${failed ? '，失败：' + (failed?.message || failed) : ''}`,
  `- 耗时：${dur}s`,
  `- pageerror：${pageErrors.length}；console error：${consoleErrors.length}`,
  '- 真实部分：admin 在 /assistant 新对话问「今年预算分配了多少」，真实 8202 接口，不清理；mock 部分只 mock /api/office/assistant/** 用来验证单元格粗体/代码与长表格滚动',
  '',
  '## 检查项',
  ...results.map((r) => `- PASS ${r.name}`),
  '',
  '## 真实部分新增数据',
  '```json',
  JSON.stringify(evidence.real, null, 2),
  '```',
  '',
  '## mock 检查数据',
  '```json',
  JSON.stringify(evidence.mock, null, 2),
  '```',
  '',
  '## console errors',
  ...consoleErrors.map((e) => `- [${e.part}] ${e.text}`),
  '',
  '## pageerror',
  ...pageErrors.map((e) => `- [${e.part}] ${e.text}`),
  '',
  '## 日志',
  ...log,
  '',
  failed ? 'STATUS: FAIL' : 'STATUS: PASS',
].join('\n')
fs.writeFileSync(path.join(EVD, 'ui02-tables-result.md'), out, 'utf8')
fs.writeFileSync(path.join(EVD, 'ui02-tables.log'), log.join('\n'), 'utf8')
fs.writeFileSync(path.join(EVD, 'ui02-tables-evidence.json'), JSON.stringify({ evidence, results, consoleErrors, pageErrors, failed: failed ? String(failed?.message || failed) : '' }, null, 2), 'utf8')
console.log(`\n==== UI-02 Markdown 表格 e2e ${status} · ${results.length} checks · ${dur}s ====`)
if (failed) {
  console.error(failed)
  process.exit(1)
}
