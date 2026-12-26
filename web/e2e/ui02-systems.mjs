/**
 * UI-02（工作台 → 业务系统改成随州 MCP 视图）验收：
 * - /workbench/systems 是 MCP 服务页：随州名称/名称/地址/状态/最近发现/刷新发现/4 个工具（读/写标记）/资源清单；
 * - 页面没有 demo_ledger、接入新系统、旧接入包列表；
 * - 数据包（连接脱敏、数据集与表、指标口径、工具、文档）与文档正文（33/34/35）——依赖 MCP-03 资源读取接口；
 *   若 8202 尚未加载该接口，会明确断言“接口未就绪”提示，并把正文项记为 pending（不冒充通过）；
 * - 刷新发现按钮真实调用 POST /refresh（只读 discovery，不调用任何业务工具）；
 * - 1440 / 1024 / 390 无横向溢出；非管理员直达 /workbench/systems 被送回首页；旧 /admin/systems 仍直达。
 * 跑法：cd web && node e2e/ui02-systems.mjs
 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:5173'
const OUT =
  process.env.E2E_OUT ||
  'C:/Users/Fred/.dsh/bot/workspace/reports/2026-12-25-refactor/UI-02-evidence'
fs.mkdirSync(OUT, { recursive: true })
const log = []
const results = []
const pending = []
const phaseErrors = { newPage: [], legacy: [] }
let phase = 'newPage'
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
const markPending = (name, reason) => {
  pending.push({ name, reason })
  note(`PENDING ${name}：${reason}`)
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

const waitReady = async (page) => {
  await page.waitForFunction(
    () => {
      const el = document.querySelector('[data-testid="mcp-systems"]')
      if (!el) return false
      const r = el.getAttribute('data-resource-ready')
      return r === 'true' || r === 'false'
    },
    null,
    { timeout: 25000 }
  )
  return page.locator('[data-testid="mcp-systems"]').getAttribute('data-resource-ready')
}

let browser = null
let failed = null
try {
  browser = await chromium.launch({ channel: 'chrome' })
  const admin = await sso('admin')
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const page = await ctx.newPage()
  page.on('console', (m) => {
    if (m.type() === 'error') {
      const loc = m.location()
      phaseErrors[phase].push(`${m.text()}${loc?.url ? ` @ ${loc.url}` : ''}`)
    }
  })
  page.on('pageerror', (e) => phaseErrors[phase].push('pageerror: ' + e.message))
  await loginWith(page, admin)

  // ── 1. 工作台 → 业务系统入口 ──
  await page.goto(`${BASE}/workbench`, { waitUntil: 'domcontentloaded' })
  await page.locator('[data-testid="workbench-home"]').waitFor({ state: 'visible', timeout: 20000 })
  await page.getByTestId('wb-card-systems').click()
  await page.waitForURL('**/workbench/systems', { timeout: 15000 })
  await page.locator('[data-testid="mcp-service-name"]').waitFor({ state: 'visible', timeout: 20000 })
  const ready = await waitReady(page)
  note(`resource-ready=${ready}`)

  const bodyText = await page.locator('[data-testid="workbench-systems"]').innerText()
  check('工作台卡片进入 /workbench/systems（不再跳 /admin/systems）', new URL(page.url()).pathname === '/workbench/systems')
  check('不再出现 demo_ledger / 本地示例 / 接入新系统 / 旧接入包列表', !/demo_ledger|本地示例|接入新系统/.test(bodyText) && (await page.locator('[data-testid="systems-list-page"]').count()) === 0 && (await page.locator('[data-testid="systems-table"]').count()) === 0)
  check('服务名称/状态/MCP 地址', (await page.getByTestId('mcp-service-name').innerText()).includes('随州供电业务系统') && /已启用/.test(await page.getByTestId('mcp-status').innerText()) && (await page.getByTestId('mcp-endpoint').innerText()).trim() === 'http://127.0.0.1:8310/mcp')
  const discovery = (await page.getByTestId('mcp-last-discovery').innerText()).trim()
  check('显示最近发现时间（非空）', discovery.length >= 10 && !discovery.includes('尚未发现'), discovery)
  check('页头有更新时间/刷新发现按钮', (await page.getByTestId('mcp-refresh').count()) === 1 && /刷新发现|正在发现/.test(await page.getByTestId('mcp-refresh').innerText()))

  // ── 2. 工具 4 个，带读/写标记与中文说明 ──
  const toolNames = await page.locator('.mcp-tool-name').allInnerTexts()
  check('仅显示随州 MCP 发现的 4 个工具', toolNames.map((s) => s.trim()).sort().join(',') === ['workorder_get', 'workorder_update_status', 'budget_execution_dashboard', 'query_metric'].sort().join(','), toolNames.join(','))
  for (const name of toolNames.map((s) => s.trim())) {
    const txt = await page.locator(`[data-testid="mcp-tool-${name}"]`).innerText()
    if (name === 'workorder_update_status') {
      check(`写工具 ${name} 标记为「写 · 需确认」`, /写 · 需确认/.test(txt) && txt.length > 60)
    } else {
      check(`读工具 ${name} 标记为只读且有中文说明`, /只读/.test(txt) && txt.length > 40)
    }
  }
  await shot(page, 'ui02-tools-1440')

  // ── 3. 资源清单（package + docs 33/34/35） ──
  const resTexts = (await page.locator('.mcp-res-chip').allInnerTexts()).map((s) => s.trim())
  check('资源清单含 suizhou://package', resTexts.includes('suizhou://package'), resTexts.join('|'))
  check('资源清单含 docs 33 / 34 / 35', ['suizhou://docs/33', 'suizhou://docs/34', 'suizhou://docs/35'].every((u) => resTexts.includes(u)), resTexts.join('|'))
  check('页签：工具 / 数据包与连接 / 文档', /工具/.test(await page.getByTestId('mcp-tab-tools').innerText()) && /数据包与连接/.test(await page.getByTestId('mcp-tab-package').innerText()) && /文档/.test(await page.getByTestId('mcp-tab-docs').innerText()))

  // ── 4. 刷新发现（只读 discovery） ──
  await page.getByTestId('mcp-refresh').click()
  await page.waitForFunction(
    () => !!document.querySelector('[data-testid="mcp-refresh-note"], [data-testid="mcp-refresh-error"]'),
    null,
    { timeout: 25000 }
  )
  const rNote = (await page.locator('[data-testid="mcp-refresh-note"]').innerText({ timeout: 800 }).catch(() => '')).trim()
  const rErr = (await page.locator('[data-testid="mcp-refresh-error"]').innerText({ timeout: 800 }).catch(() => '')).trim()
  check('刷新发现成功：4 个工具 · 1 个资源', !rErr && /发现已刷新/.test(rNote) && /4 个工具/.test(rNote) && /1 个资源/.test(rNote), rErr || rNote)
  const discoveryAfter = (await page.getByTestId('mcp-last-discovery').innerText()).trim()
  check('刷新后最近发现时间已更新', discoveryAfter.length >= 10 && discoveryAfter !== '尚未发现', discoveryAfter)

  // ── 5. 数据包 / 文档正文（依赖 MCP-03 资源读取接口） ──
  await page.getByTestId('mcp-tab-package').click()
  await sleep(400)
  if (ready === 'true') {
    await page.locator('[data-testid="mcp-pkg"]').waitFor({ state: 'visible', timeout: 20000 })
    const pkgText = await page.locator('[data-testid="mcp-pkg"]').innerText()
    check('数据包分块：连接 / 数据集与表 / 指标口径 / 工具 / 文档', ['连接', '数据集与表', '指标口径', '工具', '文档'].every((w) => pkgText.includes(w)))
    check('连接（脱敏）：db_dlj/dlj_data 可见且不含口令字段', /db_dlj/.test(pkgText) && /dlj_data/.test(pkgText) && !/password|passwd|"pwd"/i.test(pkgText))
    check('数据集：t_power_work_order 等表可见', /t_power_work_order/.test(pkgText) && /t_power_company_budget_result/.test(pkgText))
    check('指标口径：wo_count / 工单数 可见', /wo_count/.test(pkgText) && /工单数/.test(pkgText) && /sum\(budget_total\)|工单预算合计/.test(pkgText))
    check('数据包文档块列出 33/34/35 并可点「阅读正文」', /suizhou:\/\/docs\/33/.test(pkgText) && (await page.locator('.mcp-read-btn').count()) >= 3)
    await shot(page, 'ui02-package-1440')

    await page.getByTestId('mcp-tab-docs').click()
    await page.locator('[data-testid="mcp-doc-text"]').waitFor({ state: 'visible', timeout: 20000 })
    const doc33 = await page.getByTestId('mcp-doc-text').innerText()
    check('文档 33 正文可读', doc33.length > 100 && /随州工单管理流程与状态规则/.test(doc33), `len=${doc33.length}`)
    await page.locator('[data-testid="mcp-doc-item-34"]').click()
    await page.waitForFunction(
      () => {
        const el = document.querySelector('[data-testid="mcp-doc-text"]')
        return !!el && el.textContent.includes('workOrder')
      },
      null,
      { timeout: 20000 }
    )
    const doc34 = await page.getByTestId('mcp-doc-text').innerText()
    check('文档 34 正文可读（工单接口说明）', doc34.length > 100 && /workOrder\/get/.test(doc34), `len=${doc34.length}`)
    await page.locator('[data-testid="mcp-doc-item-35"]').click()
    await page.waitForFunction(
      () => {
        const el = document.querySelector('[data-testid="mcp-doc-text"]')
        return !!el && el.textContent.includes('t_power_work_order')
      },
      null,
      { timeout: 20000 }
    )
    const doc35 = await page.getByTestId('mcp-doc-text').innerText()
    check('文档 35 正文可读（工单与预算统计口径）', doc35.length > 100 && /t_power_work_order/.test(doc35), `len=${doc35.length}`)
    await shot(page, 'ui02-docs-1440')
  } else {
    const notReady = await page.locator('[data-testid="mcp-pkg-not-ready"]').count()
    check('资源读取接口未就绪时给出明确提示（数据包正文暂不显示）', notReady === 1)
    markPending('数据包正文（连接脱敏/数据集与表/指标口径/工具/文档）', '8202 尚未加载 MCP-03 的 /resource 路由（resource-ready=false）')
    await shot(page, 'ui02-package-not-ready-1440')
    await page.getByTestId('mcp-tab-docs').click()
    await sleep(600)
    const docNotReady = await page.locator('[data-testid="mcp-doc-not-ready"]').count()
    check('文档正文接口未就绪时给出明确提示', docNotReady === 1)
    markPending('文档 33/34/35 正文可读', '同上')
  }

  // ── 6. 1024 / 390 基本检查 ──
  for (const [w, h] of [[1024, 768], [390, 844]]) {
    const c = await browser.newContext({ viewport: { width: w, height: h } })
    const p = await c.newPage()
    try {
      await loginWith(p, admin)
      await p.goto(`${BASE}/workbench/systems`, { waitUntil: 'domcontentloaded' })
      await p.locator('[data-testid="mcp-service-name"]').waitFor({ state: 'visible', timeout: 25000 })
      await sleep(900)
      const m = await p.evaluate(() => ({
        doc: document.documentElement.scrollWidth - window.innerWidth,
        top: document.querySelector('.office-topbar')
          ? document.querySelector('.office-topbar').scrollWidth - document.querySelector('.office-topbar').clientWidth
          : -1,
        topH: document.querySelector('.office-topbar')?.getBoundingClientRect().height || 0,
      }))
      check(`${w} 业务系统工具页无横向溢出且顶栏 64px`, m.doc <= 1 && m.top <= 1 && m.topH === 64, JSON.stringify(m))
      await p.getByTestId('mcp-tab-package').click()
      await sleep(700)
      const m2 = await p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
      check(`${w} 数据包页无横向溢出`, m2 <= 1, String(m2))
      await shot(p, `ui02-package-${w}`)
      await p.getByTestId('mcp-tab-docs').click()
      await sleep(900)
      const m3 = await p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
      check(`${w} 文档页无横向溢出`, m3 <= 1, String(m3))
      await shot(p, `ui02-docs-${w}`)
    } finally {
      await c.close().catch(() => {})
    }
  }

  // ── 7. 非管理员：无工作台入口，直达被送回首页 ──
  const gd = await sso('GD20260418001')
  const ctxU = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const pu = await ctxU.newPage()
  try {
    await loginWith(pu, gd)
    await pu.goto(`${BASE}/workbench/systems`, { waitUntil: 'domcontentloaded' })
    await pu.waitForURL((u) => u.pathname === '/', { timeout: 12000 }).catch(() => {})
    await sleep(300)
    check('非管理员直达 /workbench/systems 被送回首页', new URL(pu.url()).pathname === '/' && (await pu.locator('[data-testid="workbench-systems"]').count()) === 0)
  } finally {
    await ctxU.close().catch(() => {})
  }

  // ── 8. 旧 /admin/systems 已退役（CLEAN-02）：书签落到 /workbench，不再加载旧接入包页 ──
  phase = 'legacy'
  await page.goto(`${BASE}/admin/systems`, { waitUntil: 'domcontentloaded' })
  await page.waitForURL((u) => u.pathname === '/workbench', { timeout: 15000 }).catch(() => {})
  await sleep(600)
  check(
    '旧 /admin/systems 已退役并落到 /workbench（不加载旧接入包页）',
    new URL(page.url()).pathname === '/workbench' &&
      (await page.locator('[data-testid="workbench-home"]').count()) === 1 &&
      (await page.locator('[data-testid="systems-list-page"]').count()) === 0
  )
} catch (e) {
  failed = e?.message || String(e)
  note(`FAIL ${failed}`)
} finally {
  const result = {
    status: failed ? 'FAIL' : pending.length ? 'PASS (with pending)' : 'PASS',
    passed: results.length,
    pending,
    failed,
    consoleErrors: phaseErrors.newPage,
    legacyConsoleErrors: phaseErrors.legacy,
    checks: results,
  }
  fs.writeFileSync(path.join(OUT, 'ui02-systems-result.md'), renderResult(result, log))
  fs.writeFileSync(path.join(OUT, 'ui02-systems-console.log'), phaseErrors.newPage.join('\n'))
  console.log(
    `\n==== UI-02 业务系统 e2e ${result.status} · ${results.length} checks · ${pending.length} pending · ${((Date.now() - t0) / 1000).toFixed(1)}s ====`
  )
  if (failed) console.log('FAILED:', failed)
  if (phaseErrors.newPage.length) console.log('console errors (new page):', phaseErrors.newPage.slice(0, 8))
  if (phaseErrors.legacy.length) console.log('console errors (legacy /admin/systems):', phaseErrors.legacy.slice(0, 8))
  if (browser) await browser.close().catch(() => {})
  process.exitCode = failed ? 1 : 0
}

function renderResult(r, lines) {
  const out = []
  out.push(`# UI-02（工作台 → 业务系统 MCP 视图）e2e · ${r.status}`)
  out.push('')
  out.push(`- 通过断言：${r.passed}`)
  out.push(`- 待后端就绪：${r.pending.length}`)
  for (const p of r.pending) out.push(`  - ${p.name}：${p.reason}`)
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
    out.push('## console errors（新页）')
    out.push('```')
    out.push(...r.consoleErrors.slice(0, 20))
    out.push('```')
  }
  if (r.legacyConsoleErrors.length) {
    out.push('')
    out.push('## console errors（旧 /admin/systems，仅作记录）')
    out.push('```')
    out.push(...r.legacyConsoleErrors.slice(0, 20))
    out.push('```')
  }
  return out.join('\n')
}
