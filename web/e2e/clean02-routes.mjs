/**
 * CLEAN-02 验收：已退役的旧后台页全部从路由撤掉并落到 /workbench；保留页仍可直达；
 * 工作台四块里没有指向退役页面的链接/按钮；非管理员落到首页；build 之外只读、不造业务数据。
 * 跑法：cd web && node e2e/clean02-routes.mjs
 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:5173'
const OUT =
  process.env.E2E_OUT ||
  'C:/Users/Fred/.dsh/bot/workspace/reports/2026-12-25-refactor/CLEAN-02-evidence'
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
const waitFor = async (fn, ms = 15000) => {
  const start = Date.now()
  while (Date.now() - start < ms) {
    try {
      if (await fn()) return true
    } catch {
      /* 导航中元素可能短暂不存在 */
    }
    await sleep(150)
  }
  return false
}
const shot = async (page, name) => {
  await page.screenshot({ path: path.join(OUT, `${name}.png`) })
  note(`截图 ${name}.png`)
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

/** 整页打开一个路由，等顶栏（和可选的元素）；偶发 Vite dev 资源加载失败时重试一次。 */
const openPage = async (page, url, waitFn) => {
  let lastErr
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      await page.goto(`${BASE}${url}`, { waitUntil: 'domcontentloaded' })
      await page.locator('.office-topbar').waitFor({ state: 'visible', timeout: 25000 })
      if (waitFn) await waitFn()
      await sleep(200)
      return
    } catch (e) {
      lastErr = e
      await sleep(900)
    }
  }
  throw lastErr
}

/** 退役的旧入口（全部应落到 /workbench）。 */
const RETIRED = [
  '/admin/systems',
  '/admin/systems/new',
  '/admin/systems/suizhou',
  '/admin/systems/suizhou/package',
  '/admin/sources',
  '/admin/fields',
  '/admin/metrics',
  '/admin/rules',
  '/admin/tools',
  '/admin/intent-rules',
  '/admin/releases',
  '/admin/memory-standards',
  '/admin/system',
  '/admin/users',
  '/admin/agent',
  '/admin/permissions',
  '/admin/feedback',
  '/admin/audit',
  '/admin/eval',
  '/admin/evals',
  '/home',
  '/overview',
  '/agent-chat',
  '/kb',
  '/alerts',
  '/actions',
  '/skills',
  '/rules',
  '/agent',
  '/settings',
  '/permissions',
  '/system',
  '/tasks',
  '/specs',
  '/records',
  '/schema',
  '/workflows',
  '/conflicts',
  '/tags',
  '/search',
  '/history',
  '/audit',
]

/** 退役路径匹配（含 /admin/ 前缀的旧路由；动态子路径也算）。 */
const RETIRED_NAMES =
  'admin\\/(?:systems|sources|fields|metrics|rules|tools|intent-rules|releases|memory-standards|system|users|agent|permissions|feedback|audit|eval|evals)|home|overview|agent-chat|kb|alerts|actions|skills|rules|agent|settings|permissions|system|specs|records|schema|workflows|conflicts|tags|search|history|audit'
const ROUTE_STRING_RE = new RegExp(
  `(?:to=|navigate\\(|href=|Redirect\\s+to=)\\s*["'\`]\\/(?:${RETIRED_NAMES})(?:[/?#"'\`]|$)`
)

/** 工作台四块 + 保留页 + 内嵌页的源码（这些文件里不允许出现指向退役路由的链接）。 */
const LIVE_FILES = [
  'layouts/AppShell.tsx',
  'pages/Home.tsx',
  'pages/assistant/AssistantPage.tsx',
  'pages/chat/ChatPage.tsx',
  'pages/chat/ConfirmPage.tsx',
  'pages/secretary/SecretaryNotice.tsx',
  'pages/secretary/SecretaryChat.tsx',
  'pages/tasks/TaskPage.tsx',
  'pages/cases/CasePage.tsx',
  'pages/me/ComingSoonPage.tsx',
  'pages/MySettings.tsx',
  'pages/MyKb.tsx',
  'pages/ScreenAsk.tsx',
  'pages/Prompts.tsx',
  'pages/SiteConfig.tsx',
  'pages/workbench/WorkbenchHome.tsx',
  'pages/workbench/SystemsSection.tsx',
  'pages/workbench/AgentSection.tsx',
  'pages/workbench/WorkflowDocs.tsx',
  'pages/workbench/PeopleSection.tsx',
  'pages/workbench/RecordsSection.tsx',
  'pages/workbench/SectionShell.tsx',
  'pages/Agent.tsx',
  'pages/Skills.tsx',
  'components/agent/AgentConfigPanel.tsx',
  'pages/Flows.tsx',
  'pages/Kb.tsx',
  'pages/Users.tsx',
  'pages/admin/Permissions.tsx',
  'pages/admin/Audit.tsx',
  'pages/Actions.tsx',
  'pages/admin/Evals.tsx',
  'pages/admin/Feedback.tsx',
  'pages/admin/CorrectionsPanel.tsx',
  'pages/admin/ConfigChanges.tsx',
  'pages/admin/FeedbackMetrics.tsx',
  'workbench/home/TodayPanel.tsx',
  'workbench/home/HomeComposer.tsx',
  'workbench/LegacyWorkbench.tsx',
  'workbench/ConfirmChatPane.tsx',
]

/** 允许的内部路径（保留并可直达的页面）。 */
const ALLOWED_INTERNAL = [
  /^\/$/,
  /^\/login$/,
  /^\/assistant$/,
  /^\/chat(?:\/|$)/,
  /^\/workbench(?:\/|$)/,
  /^\/admin\/ask$/,
  /^\/admin\/db$/,
  /^\/screen$/,
  /^\/me(?:\/|$)/,
  /^\/tasks(?:\/|$)/,
  /^\/cases(?:\/|$)/,
  /^\/secretary$/,
]

let browser = null
let failed = null
try {
  // ── 0. 源码静态检查 ──
  const SRC = path.resolve(process.cwd(), 'src')
  const appSrc = fs.readFileSync(path.join(SRC, 'App.tsx'), 'utf8')
  const retiredImports = [
    "'./pages/Overview'",
    "'./pages/AgentChat'",
    "'./pages/admin/Sources'",
    "'./pages/admin/Fields'",
    "'./pages/admin/Metrics'",
    "'./pages/admin/Rules'",
    "'./pages/admin/Tools'",
    "'./pages/admin/IntentRules'",
    "'./pages/admin/Releases'",
    "'./pages/admin/MemoryStandards'",
    "'./pages/admin/systems/",
    "'./pages/Settings'",
    "'./pages/TaskRules'",
    "'./pages/Actions'",
    "'./pages/Kb'",
    "'./pages/Flows'",
    "'./pages/Agent'",
    "'./pages/Users'",
    "'./pages/admin/Audit'",
    "'./pages/admin/Evals'",
    "'./pages/admin/Feedback'",
    "'./pages/admin/Permissions'",
  ]
  const stillImported = retiredImports.filter((s) => appSrc.includes(s))
  check('App.tsx 不再 import/挂载已退役页面', stillImported.length === 0, stillImported.join(','))
  const mustHave = [
    'path="assistant"',
    'path="chat"',
    'path="workbench"',
    'path="workbench/systems"',
    'path="workbench/agent"',
    'path="workbench/people"',
    'path="workbench/records"',
    'path="admin/ask"',
    'path="screen"',
    'path="admin/db"',
    'path="tasks/:id"',
    'path="cases/:id"',
    'path="chat/confirm/:draftId"',
    'path="me/settings"',
    'path="me/kb"',
    'path="me/memory"',
    'path="me/feedback"',
    'path="me/skills"',
  ]
  const missing = mustHave.filter((s) => !appSrc.includes(s))
  check('保留路由仍在 App.tsx 声明（工作台四块/问数/大屏/平台设置/个人/旧子页）', missing.length === 0, missing.join(','))
  check('App.tsx 仍保留 /admin → /workbench 书签兜底', appSrc.includes('path="admin" element={<Navigate to="/workbench" replace />}'))
  check('App.tsx 里没有把退役页当 element 渲染', !/element=\{<(Overview|AgentChat|Sources|Fields|Metrics|Rules|Tools|IntentRules|Releases|MemoryStandards|SystemsList|Onboarding|PackageEdit|Settings|TaskRules|Actions|Kb|Flows|Agent|Users|Audit|Evals|FeedbackAdmin|Permissions)\b/.test(appSrc))

  const violations = []
  for (const rel of LIVE_FILES) {
    const file = path.join(SRC, rel)
    if (!fs.existsSync(file)) {
      violations.push(`missing:${rel}`)
      continue
    }
    const text = fs.readFileSync(file, 'utf8')
    const lines = text.split(/\r?\n/)
    lines.forEach((line, i) => {
      if (ROUTE_STRING_RE.test(line)) violations.push(`${rel}:${i + 1}: ${line.trim().slice(0, 100)}`)
    })
  }
  check('工作台四块/内嵌页/保留页源码没有指向退役路由的链接', violations.length === 0, violations.slice(0, 6).join(' | '))
  // AgentConfigPanel 内层页签已改为本地状态（UI-05），不再与工作台外层共用 ?tab=；
  // 这里仍静态核对「去技能页」链接目标是保留路由（/workbench/agent?tab=skills）。
  const agentPanelSrc = fs.readFileSync(path.join(SRC, 'components/agent/AgentConfigPanel.tsx'), 'utf8')
  check(
    '智能体「去技能页」链接目标为保留路由 /workbench/agent?tab=skills（静态）',
    agentPanelSrc.includes('<Link to="/workbench/agent?tab=skills">去技能页</Link>')
  )

  // ── 1. 管理员登录 ──
  const admin = await sso('admin')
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

  // ── 2. 退役路由全部落到 /workbench ──
  // 先整页进入 /workbench 一次；随后用 React Router 的 popstate 客户端跳转逐个走退役路径
  // （避免几十次整页重载把 Vite dev 的连接打满；另抽 5 条做整页 goto 验证旧书签/deep-link）。
  await openPage(page, '/workbench', () => page.locator('[data-testid="workbench-home"]').waitFor({ state: 'visible', timeout: 20000 }))
  const badRedirects = []
  for (const p of RETIRED) {
    let ok = false
    let detail = ''
    try {
      await page.evaluate((pa) => {
        window.history.pushState({}, '', pa)
        window.dispatchEvent(new PopStateEvent('popstate'))
      }, p)
      ok = await waitFor(() => new URL(page.url()).pathname === '/workbench', 6000)
      if (ok) {
        await page.locator('[data-testid="workbench-home"]').waitFor({ state: 'visible', timeout: 6000 })
      } else {
        detail = `now=${new URL(page.url()).pathname}`
      }
    } catch (e) {
      detail = e?.message || String(e)
    }
    if (ok) {
      results.push({ name: `退役路由 ${p} → /workbench`, ok: true })
      note(`PASS 退役路由 ${p} → /workbench（SPA）`)
    } else {
      badRedirects.push(`${p}(${detail})`)
      note(`FAIL 退役路由 ${p} 没有落到 /workbench ${detail}`)
    }
  }
  check(`已退役旧入口全部落到 /workbench（${RETIRED.length} 条，客户端路由）`, badRedirects.length === 0, badRedirects.join(','))

  // 整页 deep-link 样本（旧书签）：确认刷新/直接打开也落到 /workbench
  const RELOAD_SAMPLES = ['/admin/systems', '/home', '/agent-chat', '/admin/sources', '/admin/systems/suizhou/package']
  const reloadBad = []
  for (const p of RELOAD_SAMPLES) {
    let ok = false
    let detail = ''
    try {
      await page.goto(`${BASE}${p}`, { waitUntil: 'domcontentloaded' })
      ok = await waitFor(() => new URL(page.url()).pathname === '/workbench', 12000)
      if (ok) await page.locator('[data-testid="workbench-home"]').waitFor({ state: 'visible', timeout: 15000 })
      else detail = `now=${new URL(page.url()).pathname}`
    } catch (e) {
      detail = e?.message || String(e)
    }
    if (ok) {
      results.push({ name: `旧书签整页打开 ${p} → /workbench`, ok: true })
      note(`PASS 旧书签整页打开 ${p} → /workbench`)
    } else {
      reloadBad.push(`${p}(${detail})`)
      note(`FAIL 旧书签整页打开 ${p} 没有落到 /workbench ${detail}`)
    }
  }
  check(`旧书签整页打开落到 /workbench（${RELOAD_SAMPLES.length} 条样本）`, reloadBad.length === 0, reloadBad.join(','))
  await shot(page, 'clean02-retired-to-workbench')

  // ── 3. 保留并可直达的页面 ──
  const RETAINED = [
    ['/assistant', '[data-testid="assistant-page"]', 'AI 助手'],
    ['/chat', '[data-testid="chat-page"]', '对话'],
    ['/workbench', '[data-testid="workbench-home"]', '工作台'],
    ['/workbench/systems', '[data-testid="workbench-systems"]', '业务系统'],
    ['/workbench/agent', '[data-testid="workbench-agent"]', '智能体'],
    ['/workbench/people', '[data-testid="workbench-people"]', '人员与权限'],
    ['/workbench/records', '[data-testid="workbench-records"]', '运行记录'],
    ['/admin/ask', null, '问数配置'],
    ['/screen', null, '大屏问数'],
    ['/admin/db', null, '平台设置'],
    ['/me/settings', null, '我的设置'],
    ['/me/kb', null, '我的资料库'],
    ['/me/skills', null, '我的技能'],
    ['/me/memory', '[data-testid="coming-soon"]', '我的记忆'],
    ['/me/feedback', '[data-testid="coming-soon"]', '我的反馈'],
  ]
  const retainedBad = []
  for (const [p, sel, heading] of RETAINED) {
    let ok = false
    let detail = ''
    try {
      await openPage(page, p, async () => {
        if (sel) {
          await page.locator(sel).first().waitFor({ state: 'visible', timeout: 20000 })
        } else {
          await page.locator('h4', { hasText: heading }).first().waitFor({ state: 'visible', timeout: 20000 })
        }
      })
      ok = new URL(page.url()).pathname === p
      if (!ok) detail = `now=${new URL(page.url()).pathname}`
    } catch (e) {
      detail = e?.message || String(e)
    }
    if (ok) {
      results.push({ name: `保留页 ${p} 可直达`, ok: true })
      note(`PASS 保留页 ${p} 可直达（${heading}）`)
    } else {
      retainedBad.push(`${p}(${detail})`)
      note(`FAIL 保留页 ${p} 没能直达 ${detail}`)
    }
  }
  check(`保留页全部可直达（${RETAINED.length} 条）`, retainedBad.length === 0, retainedBad.join(','))
  await openPage(page, '/admin/ask', () => page.locator('h4', { hasText: '问数配置' }).first().waitFor({ state: 'visible', timeout: 20000 }))
  await shot(page, 'clean02-admin-ask')
  await openPage(page, '/admin/db', () => page.locator('h4', { hasText: '平台设置' }).first().waitFor({ state: 'visible', timeout: 20000 }))
  await sleep(500)
  await shot(page, 'clean02-admin-db')

  // 旧子页（tasks / cases / confirm）仍直达，不被工作台重定向吞掉
  const SUBPAGES = ['/tasks/1', '/cases/1', '/chat/confirm/1']
  const subBad = []
  for (const p of SUBPAGES) {
    await openPage(page, p)
    await sleep(700)
    const ok = new URL(page.url()).pathname === p
    if (ok) {
      results.push({ name: `旧子页 ${p} 仍直达`, ok: true })
      note(`PASS 旧子页 ${p} 仍直达`)
    } else {
      subBad.push(`${p}→${new URL(page.url()).pathname}`)
      note(`FAIL 旧子页 ${p} 被重定向到 ${new URL(page.url()).pathname}`)
    }
  }
  check('旧 tasks / cases / confirm 子页仍直达（不被退役）', subBad.length === 0, subBad.join(','))

  // /secretary 旧别名仍进入 AI 助手
  await page.goto(`${BASE}/secretary`, { waitUntil: 'domcontentloaded' })
  await waitFor(() => new URL(page.url()).pathname === '/assistant', 12000)
  check('旧 /secretary 仍进入 /assistant', new URL(page.url()).pathname === '/assistant')

  // ── 4. 工作台四块：所有链接/按钮只指向保留页 ──
  const WB_VIEWS = [
    '/workbench',
    '/workbench/systems',
    '/workbench/agent',
    '/workbench/agent?tab=skills',
    '/workbench/agent?tab=workflow',
    '/workbench/people',
    '/workbench/people?tab=permissions',
    '/workbench/records',
    '/workbench/records?tab=actions',
    '/workbench/records?tab=eval',
    '/workbench/records?tab=feedback',
  ]
  const linkViolations = []
  const unknownLinks = []
  for (const v of WB_VIEWS) {
    await openPage(page, v, () => page.locator('[data-testid="app-shell"]').waitFor({ state: 'visible', timeout: 20000 }))
    await sleep(1400)
    const hrefs = await page.locator('a[href]').evaluateAll((els) => els.map((a) => a.getAttribute('href') || ''))
    for (const href of hrefs) {
      if (!href || href.startsWith('#') || href.startsWith('javascript:')) continue
      let u
      try {
        u = new URL(href, BASE)
      } catch {
        continue
      }
      if (u.origin !== new URL(BASE).origin) continue
      const p = u.pathname
      if (ALLOWED_INTERNAL.some((re) => re.test(p))) continue
      // 不允许：退役路径或未知内部路径
      linkViolations.push(`${v} → ${u.pathname}${u.search}`)
    }
    const text = await page.locator('main').innerText().catch(() => '')
    if (/现场配置/.test(text.slice(0, 60))) linkViolations.push(`${v} → 现场配置`)
  }
  check('工作台四块所有页面里的链接都指向保留页（无退役/未知内部路径）', linkViolations.length === 0, linkViolations.slice(0, 8).join(' | '))

  // 工作台里的旧快捷按钮已移除（不再有指向退役页的按钮；extra 在嵌入页头里原本也被隐藏）
  await openPage(page, '/workbench/records?tab=eval', () =>
    page.locator('[data-testid="workbench-records"]').waitFor({ state: 'visible', timeout: 20000 })
  )
  await sleep(1800)
  const evalBtnTexts = (await page.locator('button').allInnerTexts()).map((s) => s.trim())
  check(
    '评测页不再有「指标口径 / 规则 / 反馈队列」旧快捷按钮',
    !evalBtnTexts.some((t) => ['指标口径', '规则', '反馈队列'].includes(t)),
    evalBtnTexts.filter(Boolean).join('|').slice(0, 120)
  )
  await openPage(page, '/workbench/records?tab=feedback', () =>
    page.locator('[data-testid="workbench-records"]').waitFor({ state: 'visible', timeout: 20000 })
  )
  await sleep(1800)
  const fbBtnTexts = (await page.locator('button').allInnerTexts()).map((s) => s.trim())
  check(
    '反馈页不再有「配置发布 / 数据源 / 组织标准」旧快捷按钮',
    !fbBtnTexts.some((t) => ['配置发布', '数据源', '组织标准'].includes(t)),
    fbBtnTexts.filter(Boolean).join('|').slice(0, 120)
  )
  await openPage(page, '/workbench/people?tab=permissions', () =>
    page.locator('[data-testid="workbench-people"]').waitFor({ state: 'visible', timeout: 20000 })
  )
  await sleep(1000)
  const permBtnTexts = (await page.locator('button').allInnerTexts()).map((s) => s.trim())
  check(
    '权限页不再有「配置发布 / 回滚」旧快捷按钮',
    !permBtnTexts.some((t) => t.includes('配置发布')),
    permBtnTexts.filter(Boolean).join('|').slice(0, 120)
  )

  // 身份与风格里的快捷链接都指向保留页（嵌入的 AgentConfigPanel 三个子页签里）
  // UI-05 起内层页签用本地状态（不再写 ?tab=），点内层「技能」不会切到外层「技能」页。
  await openPage(page, '/workbench/agent', () =>
    page.locator('[data-testid="agent-identity"]').waitFor({ state: 'visible', timeout: 20000 })
  )
  const identity = page.locator('[data-testid="agent-identity"]')
  await identity.locator('a', { hasText: '去提示词页改' }).first().waitFor({ state: 'visible', timeout: 20000 })
  const promptHref = await identity.locator('a', { hasText: '去提示词页改' }).first().getAttribute('href')
  await identity.locator('.ant-tabs-tab', { hasText: '技能' }).click()
  await identity.locator('a', { hasText: '去技能页' }).first().waitFor({ state: 'visible', timeout: 10000 })
  const skillHref = await identity.locator('a', { hasText: '去技能页' }).first().getAttribute('href')
  const afterInnerSkill = {
    path: new URL(page.url()).pathname,
    search: new URL(page.url()).search,
    identity: await page.locator('[data-testid="agent-identity"]').count(),
    outerActive: (await page.locator('.ws-tabs button.active').first().innerText().catch(() => '')).trim(),
  }
  check(
    '内层「技能」页签不再切到外层页签（URL 仍为 /workbench/agent、无 ?tab=、外层仍是身份与风格）',
    afterInnerSkill.path === '/workbench/agent' &&
      !afterInnerSkill.search.includes('tab=') &&
      afterInnerSkill.identity === 1 &&
      afterInnerSkill.outerActive.includes('身份与风格'),
    JSON.stringify(afterInnerSkill)
  )
  await identity.locator('.ant-tabs-tab', { hasText: '模型' }).click()
  await identity.locator('a', { hasText: '去平台设置' }).first().waitFor({ state: 'visible', timeout: 10000 })
  const dbHref = await identity.locator('a', { hasText: '去平台设置' }).first().getAttribute('href')
  check(
    '智能体页快捷链接（提示词/技能/平台设置）都指向保留路由',
    promptHref === '/admin/ask?tab=ask' && skillHref === '/workbench/agent?tab=skills' && dbHref === '/admin/db',
    `提示词=${promptHref} | 技能=${skillHref} | 平台设置=${dbHref}`
  )

  // ── 5. 非管理员：退役路由经 /workbench 守卫落到首页，看不到工作台 ──
  const gd = await sso('GD20260418001')
  const ctxU = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const pu = await ctxU.newPage()
  try {
    await loginWith(pu, gd)
    await pu.goto(`${BASE}/admin/systems`, { waitUntil: 'domcontentloaded' })
    await pu.waitForURL((u) => u.pathname === '/', { timeout: 12000 }).catch(() => {})
    await sleep(300)
    check(
      '非管理员访问退役 /admin/systems → /workbench 守卫送回首页（无工作台内容）',
      new URL(pu.url()).pathname === '/' && (await pu.locator('[data-testid="workbench-home"]').count()) === 0
    )
    await pu.goto(`${BASE}/kb`, { waitUntil: 'domcontentloaded' })
    await pu.waitForURL((u) => u.pathname === '/', { timeout: 12000 }).catch(() => {})
    await sleep(300)
    check('非管理员访问退役 /kb 同样落到首页', new URL(pu.url()).pathname === '/')
  } finally {
    await ctxU.close().catch(() => {})
  }

  // ── 6. 汇总 ──
  check('新页/保留页没有 pageerror', pageErrors.length === 0, pageErrors.slice(0, 3).join(' | '))
  note(`console errors（保留页/内嵌旧页可能既有告警）：${consoleErrors.length} 条；非 2xx 响应：${badResponses.length} 条`)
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
  fs.writeFileSync(path.join(OUT, 'clean02-routes-result.md'), renderResult(result, log))
  fs.writeFileSync(path.join(OUT, 'clean02-routes-console.log'), consoleErrors.slice(0, 200).join('\n'))
  console.log(
    `\n==== CLEAN-02 旧路由退役 e2e ${result.status} · ${results.length} checks · ${((Date.now() - t0) / 1000).toFixed(1)}s ====`
  )
  if (failed) console.log('FAILED:', failed)
  if (consoleErrors.length) console.log('console errors count:', consoleErrors.length, consoleErrors.slice(0, 5))
  if (badResponses.length) console.log('bad responses:', badResponses.slice(0, 8))
  if (browser) await browser.close().catch(() => {})
  process.exitCode = failed ? 1 : 0
}

function renderResult(r, lines) {
  const out = []
  out.push(`# CLEAN-02（旧路由退役）e2e · ${r.status}`)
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
    out.push(`## console errors（${r.consoleErrors.length} 条，保留页/内嵌旧页既有告警）`)
    out.push('```')
    out.push(...r.consoleErrors.slice(0, 20))
    out.push('```')
  }
  if (r.badResponses.length) {
    out.push('')
    out.push('## 非 2xx 响应（仅记录）')
    out.push('```')
    out.push(...r.badResponses.slice(0, 30))
    out.push('```')
  }
  return out.join('\n')
}
