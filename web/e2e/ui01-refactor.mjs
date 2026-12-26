/**
 * UI-01（2026-12-25 重构）验收：三入口页面壳、首页 → AI 助手、对话（IM + 我的秘书通知）、
 * 管理员工作台四块（含工作流与文档合并）、旧路由直达、个人占位页、非管理员守卫、1440/1024/390。
 * 只读为主：不发真实消息/任务/通知；admin 用平台 SSO 换票（不试随州密码，避免账号锁定）。
 * 跑法：cd web && node e2e/ui01-refactor.mjs
 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:5173'
const OUT =
  process.env.E2E_OUT ||
  'C:/Users/Fred/.dsh/bot/workspace/reports/2026-12-25-refactor/UI-01-evidence'
fs.mkdirSync(OUT, { recursive: true })
const log = []
const results = []
const consoleErrors = []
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
const shot = async (page, name) => {
  await page.screenshot({ path: path.join(OUT, `${name}.png`) })
  note(`截图 ${name}.png`)
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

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
  await sleep(1000)
}

let browser = null
let failed = null
try {
  browser = await chromium.launch({ channel: 'chrome' })
  const admin = await sso('admin')
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const page = await ctx.newPage()
  page.on('console', (m) => {
    if (m.type() === 'error') consoleErrors.push(m.text())
  })
  page.on('pageerror', (e) => consoleErrors.push('pageerror: ' + e.message))
  await loginWith(page, admin)

  // ── 1. 壳与首页 ──
  const nav = await page.locator('.office-topbar .nav a').allInnerTexts()
  check('顶栏只有 首页 / 对话 / 工作台（管理员）', nav.map((s) => s.trim()).join('|') === '首页|对话|工作台', nav.join('|'))
  check('默认无控制台侧栏、无旧导航分组', (await page.locator('.sidebar').count()) === 0 && (await page.locator('[data-testid="app-sidebar"]').count()) === 0 && (await page.locator('.office-secretary-link').count()) === 0)
  check('旧导航文案不出现在顶栏', !/概览|数据源|数据库连接|指标口径|工具登记|意图路由|业务规则|组织标准|配置发布|大屏问数/.test(await page.locator('.office-topbar').innerText()))
  check('首页保留问候 / 输入框 / 今日待办', (await page.locator('[data-testid="office-home"]').count()) === 1 && (await page.locator('[data-testid="home-greeting"]').count()) === 1 && (await page.locator('textarea[aria-label="首页输入框"]').count()) === 1 && (await page.locator('[data-testid="today-panel"]').count()) === 1)
  check('今日待办「全部任务与事项」指向 AI 助手', (await page.locator('.todo-head .btn-link').getAttribute('href')) === '/assistant')
  await shot(page, 'ui01-home-1440')

  // 点输入框 → AI 助手长期会话（有历史、输入框在底部；不发送）
  await page.locator('textarea[aria-label="首页输入框"]').click()
  await page.waitForURL((u) => u.pathname === '/assistant', { timeout: 15000 })
  await page.locator('[data-testid="assistant-page"]').waitFor({ state: 'visible', timeout: 20000 })
  // UI-04：AI 助手改用 /api/office/assistant/* 新页（左侧历史会话 + 中间消息，历史稍晚于页头加载）
  await page.locator('[data-testid="assistant-chat"] .msg').first().waitFor({ state: 'visible', timeout: 20000 }).catch(() => {})
  await sleep(1800)
  check('点首页输入框 → /assistant（AI 助手长期会话）', new URL(page.url()).pathname === '/assistant')
  const assistantNames = await page.locator('.chat-scroll .msg-name').allInnerTexts()
  check('AI 助手有历史消息与底部输入框', (await page.locator('[data-testid="assistant-chat"]').count()) === 1 && (await page.locator('.chat-scroll .msg').count()) > 0 && (await page.locator('textarea[aria-label="给 AI 助手发消息"]').count()) === 1)
  check(
    'AI 助手页称呼/头像已改为 AI 助手（不是秘书）',
    assistantNames.some((n) => n.includes('AI 助手')) &&
      !assistantNames.some((n) => n.includes('秘书')) &&
      (await page.locator('.chat-scroll .msg-avatar.ai').count()) > 0 &&
      (await page.locator('.chat-scroll .msg-avatar').filter({ hasText: '秘' }).count()) === 0,
    assistantNames.join('|')
  )
  check('首页顶栏高亮（AI 助手属于首页入口）', (await page.locator('.office-home-link').getAttribute('class')).includes('active'))
  check('直接刷新 /assistant 仍可打开（新路由不进部署前缀）', await (async () => {
    await page.reload({ waitUntil: 'domcontentloaded' })
    await page.locator('[data-testid="assistant-page"]').waitFor({ state: 'visible', timeout: 20000 })
    return (await page.locator('.office-topbar').count()) === 1
  })())
  await shot(page, 'ui01-assistant-1440')

  // ── 2. 对话（IM + 我的秘书通知） ──
  await page.locator('.office-chat-link').click()
  await page.locator('[data-testid="chat-page"]').waitFor({ state: 'visible', timeout: 20000 })
  await sleep(1800)
  const convNames = await page.locator('.chat-page-im .wb.collab .wb-conv-name').allInnerTexts()
  check('/chat 是「对话」页：有 同事与群聊 / 我的秘书（通知）两个入口', (await page.locator('[data-testid="chat-tab-im"]').count()) === 1 && (await page.locator('[data-testid="chat-tab-notice"]').count()) === 1)
  check('对话页的「我的秘书（通知）」仍叫我的秘书', (await page.locator('[data-testid="chat-tab-notice"]').innerText()).includes('我的秘书'))
  check('对话页复用同事/群聊（不显示我的秘书会话）', (await page.locator('.chat-page-im .wb.collab').count()) === 1 && convNames.length > 0 && !convNames.some((s) => s.includes('我的秘书')), convNames.join('|'))
  await shot(page, 'ui01-chat-1440')
  await page.locator('[data-testid="chat-tab-notice"]').click()
  await page.locator('[data-testid="chat-notice-view"] .notice-panel').waitFor({ state: 'visible', timeout: 20000 })
  await sleep(800)
  check('我的秘书（通知）可进入，并保留写通知入口', (await page.locator('[data-testid="notice-inbox"]').count()) === 1 && (await page.locator('[data-testid="notice-compose-btn"]').count()) === 1)
  check('对话页顶栏高亮', (await page.locator('.office-chat-link').getAttribute('class')).includes('active'))
  await shot(page, 'ui01-chat-notice-1440')

  // ── 3. 工作台四块 ──
  await page.locator('.office-workbench-link').click()
  await page.locator('[data-testid="workbench-home"]').waitFor({ state: 'visible', timeout: 20000 })
  await sleep(800)
  const cards = await page.locator('.ws-card h2').allInnerTexts()
  check('工作台首页四块：业务系统 / 智能体 / 人员与权限 / 运行记录', cards.join('|') === '业务系统|智能体|人员与权限|运行记录', cards.join('|'))
  check('工作台顶栏高亮、无侧栏', (await page.locator('.office-workbench-link').getAttribute('class')).includes('active') && (await page.locator('.sidebar').count()) === 0)
  await shot(page, 'ui01-workbench-1440')

  await page.getByTestId('wb-card-agent').click()
  await page.locator('[data-testid="workbench-agent"]').waitFor({ state: 'visible', timeout: 20000 })
  await page.locator('[data-testid="agent-identity"]').waitFor({ state: 'visible', timeout: 20000 })
  await sleep(1200)
  check('智能体页含 身份与风格 / 技能 / 工作流与文档', (await page.locator('[data-testid="agent-tab-identity"]').count()) === 1 && (await page.locator('[data-testid="agent-tab-skills"]').count()) === 1 && (await page.locator('[data-testid="agent-tab-workflow"]').count()) === 1)
  check('身份与风格内容真实加载（非空白）', (await page.locator('[data-testid="agent-identity"]').innerText()).length > 10)
  await shot(page, 'ui01-agent-1440')
  await page.getByTestId('agent-tab-workflow').click()
  await page.locator('[data-testid="workbench-workflow-docs"]').waitFor({ state: 'visible', timeout: 15000 })
  await sleep(1000)
  check('工作流与文档合并成一个界面（两个页签）', (await page.locator('[data-testid="wd-tab-flows"]').count()) === 1 && (await page.locator('[data-testid="wd-tab-docs"]').count()) === 1 && (await page.locator('[data-testid="wd-flows"]').count()) === 1)
  await shot(page, 'ui01-workflow-docs-1440')
  await page.getByTestId('wd-tab-docs').click()
  await page.locator('[data-testid="wd-docs"]').waitFor({ state: 'visible', timeout: 15000 })
  await sleep(900)
  check('文档/知识库在同一个界面内可切换（不再单列入口）', (await page.locator('[data-testid="wd-docs"]').innerText()).length > 10)

  await page.locator('.ws-back').click()
  await page.locator('[data-testid="workbench-home"]').waitFor({ state: 'visible', timeout: 15000 })
  await page.getByTestId('wb-card-people').click()
  await page.locator('[data-testid="workbench-people"]').waitFor({ state: 'visible', timeout: 20000 })
  await page.locator('[data-testid="people-users"]').waitFor({ state: 'visible', timeout: 20000 })
  await sleep(1000)
  check('人员与权限含 人员 / 权限 页签且人员内容加载', (await page.locator('[data-testid="people-tab-users"]').count()) === 1 && (await page.locator('[data-testid="people-tab-permissions"]').count()) === 1 && (await page.locator('[data-testid="people-users"]').innerText()).length > 10)
  await page.getByTestId('people-tab-permissions').click()
  await page.locator('[data-testid="people-permissions"]').waitFor({ state: 'visible', timeout: 15000 })
  await sleep(500)
  await shot(page, 'ui01-people-1440')

  await page.locator('.ws-back').click()
  await page.locator('[data-testid="workbench-home"]').waitFor({ state: 'visible', timeout: 15000 })
  await page.getByTestId('wb-card-records').click()
  await page.locator('[data-testid="workbench-records"]').waitFor({ state: 'visible', timeout: 20000 })
  await page.locator('[data-testid="records-audit"]').waitFor({ state: 'visible', timeout: 20000 })
  await sleep(1000)
  const recTabs = await page.locator('.ws-tabs button').allInnerTexts()
  check('运行记录含 审计 / 业务动作与确认 / 评测 / 反馈与改进', recTabs.join('|') === '审计|业务动作与确认|评测|反馈与改进', recTabs.join('|'))
  check('运行记录内容加载（真实旧审计页）', (await page.locator('[data-testid="records-audit"]').innerText()).length > 10)
  await shot(page, 'ui01-records-1440')
  await page.locator('.ws-back').click()
  await page.locator('[data-testid="workbench-home"]').waitFor({ state: 'visible', timeout: 15000 })

  // 业务系统：工作台内的 MCP 服务页（UI-02 起不再是旧接入包列表）
  await page.getByTestId('wb-card-systems').click()
  await page.waitForURL('**/workbench/systems', { timeout: 15000 })
  await page.locator('[data-testid="mcp-service-name"]').waitFor({ state: 'visible', timeout: 20000 })
  await sleep(800)
  check(
    '业务系统是新的 MCP 服务页（随州，无 demo_ledger）',
    (await page.locator('.office-topbar').count()) === 1 &&
      (await page.locator('[data-testid="mcp-service-name"]').innerText()).includes('随州') &&
      !(await page.locator('body').innerText()).includes('demo_ledger')
  )
  await shot(page, 'ui01-systems-1440')

  // ── 4. 仍保留的旧直达页 / 占位页（CLEAN-02：概览 /home 已退役 → /workbench） ──
  for (const [p, word] of [
    ['/admin/ask', '问数配置'],
    ['/screen', '大屏问数'],
  ]) {
    await page.goto(`${BASE}${p}`, { waitUntil: 'domcontentloaded' })
    await page.locator('.office-topbar').waitFor({ state: 'visible', timeout: 20000 })
    await sleep(600)
    check(`旧路由 ${p} 仍可直达（未进主导航）`, (await page.locator('.office-topbar').count()) === 1 && !/现场配置/.test((await page.locator('body').innerText()).slice(0, 60)), word)
  }
  // CLEAN-02：旧 /home（概览）已退役，书签落到 /workbench
  await page.goto(`${BASE}/home`, { waitUntil: 'domcontentloaded' })
  await page.waitForURL((u) => u.pathname === '/workbench', { timeout: 15000 }).catch(() => {})
  await sleep(500)
  check('旧 /home 已退役并落到 /workbench', new URL(page.url()).pathname === '/workbench' && (await page.locator('[data-testid="workbench-home"]').count()) === 1)
  for (const [p, title] of [
    ['/me/memory', '我的记忆'],
    ['/me/feedback', '我的反馈'],
  ]) {
    await page.goto(`${BASE}${p}`, { waitUntil: 'domcontentloaded' })
    await page.locator('[data-testid="coming-soon"]').waitFor({ state: 'visible', timeout: 20000 })
    check(`${title} 保留入口但本期为占位页`, (await page.locator('[data-testid="coming-soon"]').innerText()).includes(title) && (await page.locator('[data-testid="coming-soon"]').innerText()).includes('下期'))
  }
  await shot(page, 'ui01-me-placeholder-1440')

  // 旧 /secretary 进入 AI 助手
  await page.goto(`${BASE}/secretary`, { waitUntil: 'domcontentloaded' })
  await page.waitForURL((u) => u.pathname === '/assistant', { timeout: 15000 })
  check('旧 /secretary 跳转到 /assistant', new URL(page.url()).pathname === '/assistant')
  // 旧 /chat?q= 仍转到 AI 助手（不真发消息：这里用空 q，只验证路由）
  await page.goto(`${BASE}/chat?q=`, { waitUntil: 'domcontentloaded' })
  await page.locator('[data-testid="assistant-page"]').waitFor({ state: 'visible', timeout: 20000 })
  check('旧 /chat?q= 转到 /assistant', new URL(page.url()).pathname === '/assistant')

  // ── 5. 非管理员：无工作台入口，直达被送回首页 ──
  const gd = await sso('GD20260418001')
  const ctxU = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const pu = await ctxU.newPage()
  try {
    await loginWith(pu, gd)
    const navU = (await pu.locator('.office-topbar .nav a').allInnerTexts()).map((s) => s.trim())
    check('非管理员顶栏无工作台，仅 首页 / 对话', navU.join('|') === '首页|对话' && (await pu.locator('.office-workbench-link').count()) === 0, navU.join('|'))
    await pu.goto(`${BASE}/workbench`, { waitUntil: 'domcontentloaded' })
    await pu.waitForURL((u) => u.pathname === '/', { timeout: 12000 }).catch(() => {})
    await sleep(300)
    check('非管理员直达 /workbench 被送回首页', new URL(pu.url()).pathname === '/' && (await pu.locator('[data-testid="workbench-home"]').count()) === 0)
    check('非管理员仍无侧栏', (await pu.locator('.sidebar').count()) === 0)
    await shot(pu, 'ui01-gd-home-1440')
  } finally {
    await ctxU.close().catch(() => {})
  }

  // ── 6. 1024 / 390 基本检查（新页面不横向溢出、顶栏可见） ──
  for (const [w, h] of [[1024, 768], [390, 844]]) {
    const c = await browser.newContext({ viewport: { width: w, height: h } })
    const p = await c.newPage()
    try {
      await loginWith(p, admin)
      for (const [tag, url, sel] of [
        ['home', '/', '[data-testid="office-home"]'],
        ['assistant', '/assistant', '[data-testid="assistant-page"]'],
        ['chat', '/chat', '[data-testid="chat-page"]'],
        ['workbench', '/workbench', '[data-testid="workbench-home"]'],
      ]) {
        await p.goto(`${BASE}${url}`, { waitUntil: 'domcontentloaded' })
        await p.locator(sel).waitFor({ state: 'visible', timeout: 25000 }).catch(() => {})
        await sleep(900)
        const m = await p.evaluate(() => ({
          doc: document.documentElement.scrollWidth - window.innerWidth,
          top: document.querySelector('.office-topbar') ? document.querySelector('.office-topbar').scrollWidth - document.querySelector('.office-topbar').clientWidth : -1,
          topH: document.querySelector('.office-topbar')?.getBoundingClientRect().height || 0,
        }))
        check(`${w} ${tag} 无横向溢出且顶栏 64px`, m.doc <= 1 && m.top <= 1 && m.topH === 64, JSON.stringify(m))
        await shot(p, `ui01-${w}-${tag}`)
      }
    } finally {
      await c.close().catch(() => {})
    }
  }
} catch (e) {
  failed = e?.message || String(e)
  note(`FAIL ${failed}`)
} finally {
  const result = {
    status: failed ? 'FAIL' : 'PASS',
    passed: results.length,
    failed,
    consoleErrors,
    checks: results,
  }
  fs.writeFileSync(path.join(OUT, 'ui01-refactor-result.md'), renderResult(result, log))
  fs.writeFileSync(path.join(OUT, 'ui01-refactor-console.log'), consoleErrors.join('\n'))
  console.log(`\n==== UI-01 2026-12-25 重构 e2e ${result.status} · ${results.length} checks · ${((Date.now() - t0) / 1000).toFixed(1)}s ====`)
  if (failed) console.log('FAILED:', failed)
  if (consoleErrors.length) console.log('console errors:', consoleErrors.slice(0, 8))
  if (browser) await browser.close().catch(() => {})
  process.exitCode = failed ? 1 : 0
}

function renderResult(r, lines) {
  const out = []
  out.push(`# UI-01（2026-12-25 重构）e2e · ${r.status}`)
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
  return out.join('\n')
}
