/**
 * FE-06 只读冒烟：真实随州业务系统详情（不点保存/刷新/删除，不调用业务工具，只读 GET）。
 * 跑法：cd web && node e2e/fe06-suizhou-live.mjs
 */
import { chromium } from 'playwright'
import fs from 'node:fs'
import path from 'node:path'

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:5173'
const OUT = process.env.E2E_OUT || 'C:/Users/Fred/.dsh/bot/workspace/reports/2026-12-27-rebuild/FE-06-evidence'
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
const waitFor = async (fn, ms = 20000) => {
  const start = Date.now()
  while (Date.now() - start < ms) {
    try {
      if (await fn()) return true
    } catch {
      /* wait */
    }
    await sleep(150)
  }
  return false
}
const shot = async (page, name) => {
  await page.screenshot({ path: path.join(OUT, `${name}.png`), fullPage: true })
  note(`截图 ${name}.png`)
}

const browser = await chromium.launch()
let failed = null
try {
  const r = await fetch(`${BASE}/api/v1/auth/sso/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: 'admin' }),
  })
  if (!r.ok) throw new Error(`sso admin ${r.status}`)
  const session = await r.json()
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  page.on('console', (m) => {
    if (m.type() === 'error') consoleErrors.push(m.text())
  })
  page.on('pageerror', (e) => pageErrors.push(String(e)))
  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded' })
  await page.evaluate((pl) => {
    localStorage.setItem('kb_token', pl.access_token)
    localStorage.setItem('kb_user', JSON.stringify({ ...pl.user, roles: pl.roles, permissions: pl.permissions }))
  }, session)
  await page.goto(`${BASE}/workbench/systems`, { waitUntil: 'domcontentloaded' })
  await page.getByTestId('sys-name-suizhou').waitFor({ state: 'visible', timeout: 30000 })
  await page.getByTestId('sys-name-suizhou').click()
  await page.waitForURL('**/workbench/systems/suizhou', { timeout: 15000 })
  await page.getByTestId('sys-overview').waitFor({ state: 'visible', timeout: 30000 })
  await waitFor(async () => (await page.getByTestId('sys-overview').innerText()).includes('3 篇'), 30000)
  const ov = await page.getByTestId('sys-overview').innerText()
  check(
    '随州详情概览：名称/启用/认证方式/工具 4 个/文档 3 篇',
    ov.includes('随州供电业务系统') &&
      ov.includes('已启用') &&
      ov.includes('当前用户随州登录态') &&
      ov.includes('4 个已启用 / 4 个已发现') &&
      ov.includes('3 篇'),
    ov.replace(/\s+/g, ' ').slice(0, 240)
  )
  await shot(page, 'fe06-suizhou-overview')

  await page.getByTestId('sys-tab-tools').click()
  await waitFor(async () => (await page.locator('.ant-table-tbody tr.ant-table-row').count()) === 4, 20000)
  const rows = await page.locator('.ant-table-tbody tr.ant-table-row').allInnerTexts()
  const rowText = rows.join('\n')
  check(
    '随州工具表：4 个工具都在',
    ['workorder_get', 'workorder_update_status', 'budget_execution_dashboard', 'query_metric'].every((n) => rowText.includes(n)),
    rows.map((x) => x.replace(/\s+/g, ' ').slice(0, 40)).join(' | ')
  )
  const upd = page.locator('.ant-table-tbody tr.ant-table-row', { hasText: 'workorder_update_status' }).first()
  const updText = await upd.innerText()
  check(
    '随州写工具：办 + 需本人确认 + 回读 workorder_get / workStatus,work_status',
    updText.includes('需本人确认') &&
      (await upd.locator('.ant-select-selection-item').first().innerText()).trim() === '办' &&
      (await page.getByTestId('tool-readback-tool-workorder_update_status').inputValue()) === 'workorder_get' &&
      (await page.getByTestId('tool-readback-field-workorder_update_status').inputValue()).includes('workStatus'),
    updText.replace(/\s+/g, ' ').slice(0, 160)
  )
  await shot(page, 'fe06-suizhou-tools')

  await page.getByTestId('sys-tab-data').click()
  await page.locator('text=指标口径（4）').first().waitFor({ state: 'visible', timeout: 30000 })
  const dataText = await page.locator('.ant-tabs-tabpane-active').innerText()
  check(
    '随州数据与口径：3 个数据集 + 4 个指标口径（业务内容）',
    dataText.includes('数据集（3）') &&
      dataText.includes('指标口径（4）') &&
      dataText.includes('t_power_work_order') &&
      dataText.includes('工单数'),
    dataText.replace(/\s+/g, ' ').slice(0, 260)
  )
  await shot(page, 'fe06-suizhou-data')

  await page.getByTestId('sys-tab-docs').click()
  await page.getByTestId('sys-doc-text').waitFor({ state: 'visible', timeout: 30000 })
  const docButtons = await page.locator('.ant-tabs-tabpane-active button').allInnerTexts()
  const docText = await page.getByTestId('sys-doc-text').innerText()
  check(
    '随州文档：3 篇 + 自动读到第一篇正文',
    docButtons.length === 3 &&
      docButtons.some((t) => t.includes('随州工单管理流程')) &&
      docButtons.some((t) => t.includes('随州工单接口说明')) &&
      docButtons.some((t) => t.includes('随州工单与预算统计口径')) &&
      docText.length > 100,
    `buttons=${docButtons.length} textLen=${docText.length}`
  )
  await page.getByTestId('sys-doc-34').click()
  await waitFor(async () => (await page.getByTestId('sys-doc-text').innerText()).includes('接口'), 15000)
  const docText2 = await page.getByTestId('sys-doc-text').innerText()
  check('随州文档：点第二篇能切换正文', docText2 !== docText && docText2.length > 100, `textLen=${docText2.length}`)
  await shot(page, 'fe06-suizhou-docs')

  check('随州只读检查：无 pageerror', pageErrors.length === 0, pageErrors.slice(0, 2).join(' | '))
  await page.close()
} catch (e) {
  failed = e
  note(`FAIL ${e?.message || e}`)
} finally {
  await browser.close()
}

const status = failed ? 'FAIL' : 'PASS'
const dur = ((Date.now() - t0) / 1000).toFixed(1)
const out = [
  `# FE-06 真实随州业务系统只读冒烟 · ${status}`,
  `- 时间：${new Date().toISOString()}`,
  `- 检查：${results.length} 条通过${failed ? '，失败：' + (failed?.message || failed) : ''}`,
  `- 耗时：${dur}s`,
  `- 页面 pageerror：${pageErrors.length}`,
  `- console error：${consoleErrors.length}`,
  '',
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
fs.writeFileSync(path.join(OUT, 'fe06-suizhou-live-result.md'), out, 'utf8')
console.log(`\n==== FE-06 随州只读冒烟 ${status} · ${results.length} checks · ${dur}s ====`)
if (failed) {
  console.error(failed)
  process.exit(1)
}
