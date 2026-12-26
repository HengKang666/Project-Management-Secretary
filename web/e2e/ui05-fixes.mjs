/**
 * UI-05 小修验收（只读）：
 * 1) 工作台 运行记录→反馈与改进 去掉「配置变更」页签，不再调 CLEAN-01 已撤的 /api/office/config-changes*；
 *    工作台四块可达代码不再引用已撤接口（sources/datasets/metrics/rules/tools/intent-rules/releases/memory-standards/packages/config-changes）。
 * 2) AgentConfigPanel 内层页签改为本地状态，点内层「技能」不再切到外层 AgentSection「技能」页；「去技能页」链接可达。
 * 3) 点击工作台运行记录/智能体等页签时没有 API 404、没有请求已撤接口。
 * 只读：只访问工作台页面与 GET 接口；不访问 /assistant、/chat，不发消息、不触发 turns、不写业务数据。
 * 跑法：cd web && node e2e/ui05-fixes.mjs
 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:5173'
const OUT =
  process.env.E2E_OUT ||
  'C:/Users/Fred/.dsh/bot/workspace/reports/2026-12-25-refactor/UI-05-evidence'
fs.mkdirSync(OUT, { recursive: true })
const log = []
const results = []
const consoleErrors = []
const pageErrors = []
const removedRequests = []
const api404 = []
const apiNon2xx = []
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
      /* 导航/加载中 */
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
const openPage = async (page, url, waitFn) => {
  let lastErr
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      await page.goto(`${BASE}${url}`, { waitUntil: 'domcontentloaded' })
      await page.locator('.office-topbar').waitFor({ state: 'visible', timeout: 25000 })
      if (waitFn) await waitFn()
      await sleep(300)
      return
    } catch (e) {
      lastErr = e
      await sleep(900)
    }
  }
  throw lastErr
}

/** CLEAN-01 已撤的接口前缀（GET/POST 都算）。 */
const REMOVED_ENDPOINTS = [
  '/api/office/admin/sources',
  '/api/office/admin/fields',
  '/api/office/admin/datasets',
  '/api/office/admin/object-maps',
  '/api/office/admin/metrics',
  '/api/office/admin/acceptance-questions',
  '/api/office/admin/releases',
  '/api/office/admin/access-packages',
  '/api/office/admin/packages',
  '/api/office/admin/biz-systems',
  '/api/office/admin/systems',
  '/api/office/admin/rules',
  '/api/office/admin/alerts/scan',
  '/api/office/admin/tools',
  '/api/office/admin/intent-rules',
  '/api/office/admin/memory-standards',
  '/api/office/config-changes',
  '/api/office/memory/standards',
]
const isRemovedUrl = (url) => REMOVED_ENDPOINTS.some((p) => String(url).includes(p))

/** 工作台四块入口 + 递归 import 的可达源码。 */
const WB_ENTRIES = [
  'pages/workbench/WorkbenchHome.tsx',
  'pages/workbench/SystemsSection.tsx',
  'pages/workbench/AgentSection.tsx',
  'pages/workbench/WorkflowDocs.tsx',
  'pages/workbench/PeopleSection.tsx',
  'pages/workbench/RecordsSection.tsx',
  'pages/workbench/SectionShell.tsx',
]
const EXT = ['.ts', '.tsx', '.js', '.jsx']
function scanReachable(SRC) {
  const seen = new Set()
  const queue = WB_ENTRIES.map((e) => path.join(SRC, e))
  const resolveImport = (from, spec) => {
    if (!spec.startsWith('.')) return null
    const base = path.resolve(path.dirname(from), spec)
    const candidates = [base, ...EXT.map((e) => base + e), ...EXT.map((e) => path.join(base, 'index' + e))]
    return candidates.find((c) => fs.existsSync(c) && fs.statSync(c).isFile()) || null
  }
  while (queue.length) {
    const f = queue.pop()
    if (seen.has(f)) continue
    seen.add(f)
    if (!EXT.includes(path.extname(f))) continue
    const text = fs.readFileSync(f, 'utf8')
    const re = /(?:import|export)\s+(?:type\s+)?(?:[\s\S]*?from\s+)?['"]([^'"]+)['"]|import\(\s*['"]([^'"]+)['"]\s*\)/g
    let m
    while ((m = re.exec(text))) {
      const spec = m[1] || m[2]
      const target = resolveImport(f, spec)
      if (target) queue.push(target)
    }
  }
  const files = [...seen].filter((f) => EXT.includes(path.extname(f))).map((f) => path.relative(SRC, f).replace(/\\/g, '/'))
  const endpointHits = []
  for (const rel of files) {
    const abs = path.join(SRC, rel)
    const lines = fs.readFileSync(abs, 'utf8').split(/\r?\n/)
    lines.forEach((line, i) => {
      const hit = REMOVED_ENDPOINTS.find((p) => line.includes(p))
      if (hit) endpointHits.push(`${rel}:${i + 1}: ${line.trim().slice(0, 120)}`)
    })
  }
  const deadModules = /^api\/admin\/(configChanges|intentRules|sources|metrics|rules|tools|releases|memoryStandards|packages|datasets)\.ts$/
  const reachableDeadModules = files.filter((f) => deadModules.test(f))
  return { files, endpointHits, reachableDeadModules }
}

let browser = null
let failed = null
try {
  // ── 0. 源码静态核对 ──
  const SRC = path.resolve(process.cwd(), 'src')
  const scan = scanReachable(SRC)
  const feedbackSrc = fs.readFileSync(path.join(SRC, 'pages/admin/Feedback.tsx'), 'utf8')
  const agentPanelSrc = fs.readFileSync(path.join(SRC, 'components/agent/AgentConfigPanel.tsx'), 'utf8')
  note(`工作台四块可达源码 ${scan.files.length} 个文件（含内嵌页与 API 模块）`)

  check(
    '工作台四块可达代码没有引用已撤接口（端点字符串扫描 = 0）',
    scan.endpointHits.length === 0,
    scan.endpointHits.slice(0, 6).join(' | ')
  )
  check(
    '工作台四块可达代码没有 import 已撤 API 模块（configChanges/intentRules/sources/...）',
    scan.reachableDeadModules.length === 0,
    scan.reachableDeadModules.join(',')
  )
  check(
    '工作台可达源码不再包含反馈「配置变更」Tab（Feedback/ConfigChanges/configChanges）',
    !scan.files.includes('pages/admin/ConfigChanges.tsx') &&
      !scan.files.includes('api/admin/configChanges.ts') &&
      !feedbackSrc.includes('ConfigChanges') &&
      !feedbackSrc.includes('配置变更')
  )
  check(
    '反馈与改进只剩 3 个页签：处理队列 / 纠错审核 / 度量（无 config/配置变更）',
    feedbackSrc.includes("key: 'queue'") &&
      feedbackSrc.includes("key: 'corrections'") &&
      feedbackSrc.includes("key: 'metrics'") &&
      !/key:\s*'config'/.test(feedbackSrc) &&
      !/label:\s*'配置变更'/.test(feedbackSrc)
  )
  check(
    'AgentConfigPanel 内层页签不再写 URL ?tab（useTab 已移除，改为本地 useState）',
    !agentPanelSrc.includes('useTab') &&
      agentPanelSrc.includes("useState('profile')") &&
      !/setSp\(/.test(agentPanelSrc)
  )

  // ── 1. 登录（管理員） ──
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
  page.on('request', (req) => {
    if (isRemovedUrl(req.url())) removedRequests.push(`${req.method()} ${req.url()}`)
  })
  page.on('response', (res) => {
    const u = res.url()
    if (!u.includes('/api/')) return
    if (res.status() === 404) api404.push(`${res.status()} ${res.request().method()} ${u}`)
    if (res.status() >= 400) apiNon2xx.push(`${res.status()} ${res.request().method()} ${u}`)
  })
  await loginWith(page, admin)

  // ── 2. 反馈与改进：没有「配置变更」页签；点遍剩余页签不请求已撤接口、不 404 ──
  await openPage(page, '/workbench/records?tab=feedback', () =>
    page.locator('[data-testid="admin-feedback"]').waitFor({ state: 'visible', timeout: 20000 })
  )
  await sleep(1500)
  const fbTabsAll = (await page.locator('[data-testid="admin-feedback"] .ant-tabs-tab').allInnerTexts())
    .map((t) => t.replace(/\s+/g, ''))
    .filter(Boolean)
  const fbTabs = fbTabsAll.filter((t) => ['处理队列', '纠错审核', '度量', '配置变更'].includes(t))
  check(
    '运行记录→反馈与改进只剩 3 个页签（无「配置变更」）',
    fbTabs.join('|') === '处理队列|纠错审核|度量' &&
      (await page.locator('[data-testid="admin-feedback"]').getByText('配置变更', { exact: true }).count()) === 0 &&
      (await page.locator('[data-testid="admin-feedback"] [data-testid^="config-change"]').count()) === 0,
    fbTabs.join('|')
  )
  await shot(page, 'ui05-feedback-tabs')

  for (const label of ['纠错审核', '度量', '处理队列']) {
    await page
      .locator('[data-testid="admin-feedback"] .ant-tabs-tab', { hasText: label })
      .first()
      .click()
    await sleep(1000)
    check(`点击反馈页签「${label}」不 404、不请求已撤接口`, removedRequests.length === 0 && api404.length === 0, `${removedRequests.length} removed / ${api404.length} 404`)
  }

  // ── 3. 工作台四块逐页签点开（只读） ──
  await openPage(page, '/workbench', () =>
    page.locator('[data-testid="workbench-home"]').waitFor({ state: 'visible', timeout: 20000 })
  )
  check('工作台首页可达', (await page.locator('.ws-card').count()) === 4)

  await openPage(page, '/workbench/systems', () =>
    page.locator('[data-testid="workbench-systems"]').waitFor({ state: 'visible', timeout: 20000 })
  )
  await sleep(1200)

  // 智能体：先确认内层「技能」页签不再切走外层页签，且去技能页可达
  await openPage(page, '/workbench/agent', () =>
    page.locator('[data-testid="agent-identity"]').waitFor({ state: 'visible', timeout: 20000 })
  )
  const identity = page.locator('[data-testid="agent-identity"]')
  await identity.locator('a', { hasText: '去提示词页改' }).first().waitFor({ state: 'visible', timeout: 20000 })
  await identity.locator('.ant-tabs-tab', { hasText: '技能' }).first().click()
  await identity.locator('a', { hasText: '去技能页' }).first().waitFor({ state: 'visible', timeout: 10000 })
  const innerSkillHref = await identity.locator('a', { hasText: '去技能页' }).first().getAttribute('href')
  const afterInnerSkill = {
    path: new URL(page.url()).pathname,
    search: new URL(page.url()).search,
    identity: await page.locator('[data-testid="agent-identity"]').count(),
    outerActive: (await page.locator('.ws-tabs button.active').first().innerText().catch(() => '')).trim(),
  }
  check(
    '内层「技能」页签不再切到外层（URL 仍 /workbench/agent、无 ?tab=、外层仍 身份与风格）',
    afterInnerSkill.path === '/workbench/agent' &&
      !afterInnerSkill.search.includes('tab=') &&
      afterInnerSkill.identity === 1 &&
      afterInnerSkill.outerActive.includes('身份与风格'),
    JSON.stringify(afterInnerSkill)
  )
  check('内层技能页「去技能页」链接为 /workbench/agent?tab=skills', innerSkillHref === '/workbench/agent?tab=skills', String(innerSkillHref))
  await shot(page, 'ui05-agent-inner-skills')

  // 内层其余页签也点一遍
  await identity.locator('.ant-tabs-tab', { hasText: '模型' }).first().click()
  await identity.locator('a', { hasText: '去平台设置' }).first().waitFor({ state: 'visible', timeout: 10000 })
  const dbHref = await identity.locator('a', { hasText: '去平台设置' }).first().getAttribute('href')
  check('内层模型页「去平台设置」链接为 /admin/db', dbHref === '/admin/db', String(dbHref))
  await identity.locator('.ant-tabs-tab', { hasText: '工具' }).first().click()
  await sleep(400)
  await identity.locator('.ant-tabs-tab', { hasText: '身份与风格' }).first().click()
  await sleep(400)

  // 外层智能体页签（技能 / 工作流与文档 + 文档子页签）
  await page.getByTestId('agent-tab-skills').click()
  await page.locator('[data-testid="agent-skills"]').waitFor({ state: 'visible', timeout: 20000 })
  await sleep(900)
  await page.getByTestId('agent-tab-workflow').click()
  await page.locator('[data-testid="workbench-workflow-docs"]').waitFor({ state: 'visible', timeout: 20000 })
  await sleep(900)
  await page.getByTestId('wd-tab-docs').click()
  await page.locator('[data-testid="wd-docs"]').waitFor({ state: 'visible', timeout: 20000 })
  await sleep(900)
  check('智能体外层页签（技能/工作流与文档）可点击且没有 API 404', removedRequests.length === 0 && api404.length === 0, `${removedRequests.length} removed / ${api404.length} 404`)

  // 人员与权限
  await openPage(page, '/workbench/people', () =>
    page.locator('[data-testid="workbench-people"]').waitFor({ state: 'visible', timeout: 20000 })
  )
  await page.getByTestId('people-tab-permissions').click()
  await page.locator('[data-testid="people-permissions"]').waitFor({ state: 'visible', timeout: 20000 })
  await sleep(900)
  check('人员与权限两页签可点击且没有 API 404', removedRequests.length === 0 && api404.length === 0, `${removedRequests.length} removed / ${api404.length} 404`)

  // 运行记录四个页签
  await openPage(page, '/workbench/records', () =>
    page.locator('[data-testid="workbench-records"]').waitFor({ state: 'visible', timeout: 20000 })
  )
  for (const [tab, sel] of [
    ['actions', 'records-actions'],
    ['eval', 'records-eval'],
    ['feedback', 'records-feedback'],
    ['audit', 'records-audit'],
  ]) {
    await page.getByTestId(`records-tab-${tab}`).click()
    await page.locator(`[data-testid="${sel}"]`).waitFor({ state: 'visible', timeout: 20000 })
    await sleep(1000)
  }
  check('运行记录四页签（审计/业务动作与确认/评测/反馈与改进）可点击且没有 API 404', removedRequests.length === 0 && api404.length === 0, `${removedRequests.length} removed / ${api404.length} 404`)

  // ── 4. 全程网络核对 ──
  check('全程没有请求 CLEAN-01 已撤接口', removedRequests.length === 0, removedRequests.slice(0, 6).join(' | '))
  check('全程没有 API 404（含反馈/智能体/运行记录页签点击）', api404.length === 0, api404.slice(0, 6).join(' | '))
  check('全程没有 pageerror', pageErrors.length === 0, pageErrors.slice(0, 3).join(' | '))
  note(`API 非 2xx（仅记录；含 404 以外环境性错误）：${apiNon2xx.length} 条 ${apiNon2xx.slice(0, 5).join(' | ')}`)
  note(`console errors（既有告警，如 Users 表重复 key / antd 弃用 / favicon）：${consoleErrors.length} 条`)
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
    removedRequests,
    api404,
    apiNon2xx,
    checks: results,
  }
  fs.writeFileSync(path.join(OUT, 'ui05-fixes-result.md'), renderResult(result, log))
  fs.writeFileSync(path.join(OUT, 'ui05-fixes-console.log'), consoleErrors.slice(0, 200).join('\n'))
  console.log(
    `\n==== UI-05 小修 e2e ${result.status} · ${results.length} checks · ${((Date.now() - t0) / 1000).toFixed(1)}s ====`
  )
  if (failed) console.log('FAILED:', failed)
  if (consoleErrors.length) console.log('console errors count:', consoleErrors.length, consoleErrors.slice(0, 4))
  if (apiNon2xx.length) console.log('api non-2xx:', apiNon2xx.slice(0, 6))
  if (browser) await browser.close().catch(() => {})
  process.exitCode = failed ? 1 : 0
}

function renderResult(r, lines) {
  const out = []
  out.push(`# UI-05 小修 e2e（配置变更页签移除 + 智能体内层页签冲突）· ${r.status}`)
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
  if (r.removedRequests.length) {
    out.push('')
    out.push('## 已撤接口请求（不应有）')
    out.push('```')
    out.push(...r.removedRequests.slice(0, 20))
    out.push('```')
  }
  if (r.api404.length) {
    out.push('')
    out.push('## API 404（不应有）')
    out.push('```')
    out.push(...r.api404.slice(0, 20))
    out.push('```')
  }
  if (r.apiNon2xx.length) {
    out.push('')
    out.push('## API 非 2xx（仅记录）')
    out.push('```')
    out.push(...r.apiNon2xx.slice(0, 20))
    out.push('```')
  }
  if (r.consoleErrors.length) {
    out.push('')
    out.push(`## console errors（${r.consoleErrors.length} 条，既有告警，仅记录）`)
    out.push('```')
    out.push(...r.consoleErrors.slice(0, 12))
    out.push('```')
  }
  return out.join('\n')
}
