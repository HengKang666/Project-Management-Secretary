/**
 * FE-06 工作台「业务系统」普通管理后台验收：
 * 列表 / 接入新系统（表单 + 自动刷新发现 + 工具配置）/ 详情（概览、工具开关、数据与口径、文档）/ 编辑 / 删除。
 * 用本地 mock MCP 服务（auth_mode=none）建临时业务系统，测试完删除，不留测试系统、不写业务数据。
 * 跑法：cd web && node e2e/fe06-systems.mjs
 */
import { chromium } from 'playwright'
import http from 'node:http'
import fs from 'node:fs'
import path from 'node:path'

const BASE = process.env.E2E_BASE || 'http://127.0.0.1:5173'
const OUT =
  process.env.E2E_OUT || 'C:/Users/Fred/.dsh/bot/workspace/reports/2026-12-27-rebuild/FE-06-evidence'
fs.mkdirSync(OUT, { recursive: true })
const CODE = `fe06_e2e_${Date.now().toString(36)}`
const NAME = 'FE-06 测试业务系统'
const NAME2 = 'FE-06 测试业务系统（已编辑）'
const log = []
const results = []
const consoleErrors = []
const pageErrors = []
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
const waitFor = async (fn, ms = 15000, interval = 150) => {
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

// ── 本地 mock MCP（Streamable HTTP，JSON 响应） ──────────────────────────
const MOCK_TOOLS = [
  {
    name: 'mock_get',
    title: '查测试工单',
    description: '按编号查询测试工单',
    inputSchema: { type: 'object', properties: { id: { type: 'string' } }, required: ['id'] },
    annotations: { readOnlyHint: true },
  },
  {
    name: 'mock_update',
    title: '改测试工单',
    description: '修改测试工单状态',
    inputSchema: {
      type: 'object',
      properties: { id: { type: 'string' }, status: { type: 'string' } },
      required: ['id', 'status'],
    },
    annotations: { readOnlyHint: false },
  },
]
const MOCK_PACKAGE = {
  system: { code: 'fe06mock', name: 'FE-06 测试系统' },
  package_version: 1,
  connections: [
    { key: 'main', type: 'postgres', host: 'db.internal', database: 'testdb', readonly: true, password: 'should-not-show' },
  ],
  datasets: [
    {
      name: '测试工单表',
      description: '记录测试工单',
      time_field: 'created_at',
      org_fields: { county: 'county_id' },
      schema: 'public',
      connection: 'main',
      object: 't_order',
      fields: [
        { name: 'id', cn_name: '编号', description: '工单编号' },
        { name: 'status', cn_name: '状态' },
      ],
    },
  ],
  metrics: [
    {
      code: 'm_test',
      name: '测试指标',
      definition: '统计测试工单数量',
      formula: 'count(*)',
      table: 't_order',
      time_field: 'created_at',
      unit: '条',
      dimensions: ['县市', '状态'],
    },
  ],
  tools: ['mock_get', 'mock_update'],
  docs: [{ id: 1, name: '测试文档', description: 'FE-06 测试文档' }],
}
const MOCK_DOC = '# 测试文档\n\n这是 FE-06 测试文档正文。\n'
const MOCK_RESOURCES = [
  { uri: 'fe06mock://package', name: 'package', title: '数据包', description: '测试数据包', mimeType: 'application/json' },
  { uri: 'fe06mock://docs/1', name: 'doc1', title: '测试文档', description: 'FE-06 测试文档', mimeType: 'text/markdown' },
]

function startMockMcp() {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      const chunks = []
      req.on('data', (c) => chunks.push(c))
      req.on('end', () => {
        const url = String(req.url || '')
        if (!url.startsWith('/mcp')) {
          res.writeHead(404)
          res.end()
          return
        }
        if (req.method === 'DELETE') {
          res.writeHead(200)
          res.end()
          return
        }
        if (req.method === 'GET') {
          res.writeHead(405)
          res.end()
          return
        }
        if (req.method !== 'POST') {
          res.writeHead(405)
          res.end()
          return
        }
        let msg
        try {
          msg = JSON.parse(Buffer.concat(chunks).toString('utf8'))
        } catch {
          res.writeHead(400)
          res.end()
          return
        }
        if (msg.id == null) {
          res.writeHead(202)
          res.end()
          return
        }
        const send = (payload) => {
          res.writeHead(200, { 'Content-Type': 'application/json' })
          res.end(JSON.stringify({ jsonrpc: '2.0', id: msg.id, ...payload }))
        }
        const result = (r) => send({ result: r })
        const error = (code, message) => send({ error: { code, message } })
        switch (msg.method) {
          case 'initialize':
            result({
              protocolVersion: msg.params?.protocolVersion || '2025-06-18',
              capabilities: { tools: { listChanged: false }, resources: { subscribe: false, listChanged: false } },
              serverInfo: { name: 'fe06-mcp-mock', version: '1.0.0' },
            })
            break
          case 'ping':
            result({})
            break
          case 'tools/list':
            result({ tools: MOCK_TOOLS })
            break
          case 'resources/list':
            result({ resources: MOCK_RESOURCES })
            break
          case 'resources/read': {
            const uri = String(msg.params?.uri || '')
            if (uri === 'fe06mock://package') {
              result({ contents: [{ uri, mimeType: 'application/json', text: JSON.stringify(MOCK_PACKAGE) }] })
            } else if (uri === 'fe06mock://docs/1') {
              result({ contents: [{ uri, mimeType: 'text/markdown', text: MOCK_DOC }] })
            } else {
              error(-32602, `未知资源：${uri}`)
            }
            break
          }
          case 'tools/call':
            result({ content: [{ type: 'text', text: '{}' }], isError: false })
            break
          default:
            error(-32601, `Method not found: ${msg.method}`)
        }
      })
    })
    server.listen(0, '127.0.0.1', () => resolve({ server, port: server.address().port }))
  })
}

// ── 平台 API（SSO 登录） ────────────────────────────────────────────────
let token = ''
async function api(p, method = 'GET', body) {
  const r = await fetch(`${BASE}${p}`, {
    method,
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await r.text()
  let data = text
  try {
    data = JSON.parse(text)
  } catch {
    /* 非 JSON */
  }
  return { status: r.status, data }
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

const mock = await startMockMcp()
const endpoint = `http://127.0.0.1:${mock.port}/mcp`
const browser = await chromium.launch()
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await ctx.newPage()
page.on('console', (m) => {
  if (m.type() === 'error') consoleErrors.push(m.text())
})
page.on('pageerror', (e) => pageErrors.push(String(e)))

const pickSelect = async (testid, optionText) => {
  await page.getByTestId(testid).click()
  await page.locator('.ant-select-item-option', { hasText: optionText }).first().click()
  await sleep(150)
}
const apiTools = async () => {
  const r = await api(`/api/office/admin/mcp/services/${CODE}/tools`)
  return r.status === 200 ? r.data.items || [] : []
}
const toolBy = async (name) => (await apiTools()).find((t) => (t.tool_name || t.name) === name)

let failed = null
try {
  const session = await sso('admin')
  token = session.access_token
  check('admin SSO 登录成功', !!token)

  // 清理同 code 残留（理论上不存在）
  await api(`/api/office/admin/mcp/services/${CODE}`, 'DELETE')

  // 后端 BE-01 接口在位
  const probe = await api('/api/office/admin/mcp/services')
  check('业务系统列表接口可用', probe.status === 200, `status=${probe.status}`)

  await page.goto(`${BASE}/login`, { waitUntil: 'domcontentloaded' })
  await page.evaluate((pl) => {
    localStorage.setItem('kb_token', pl.access_token)
    localStorage.setItem('kb_user', JSON.stringify({ ...pl.user, roles: pl.roles, permissions: pl.permissions }))
  }, session)
  await page.goto(`${BASE}/workbench/systems`, { waitUntil: 'domcontentloaded' })
  await page.locator('.office-topbar').waitFor({ state: 'visible', timeout: 25000 })
  await page.getByTestId('sys-add').waitFor({ state: 'visible', timeout: 25000 })
  await waitFor(async () => (await page.locator('.ant-table-tbody tr.ant-table-row').count()) > 0, 20000)

  // ── 1. 列表 ──
  const heads = (await page.locator('.ant-table-thead th').allInnerTexts()).map((s) => s.trim())
  check(
    '列表列头：名称/说明/负责人/状态/工具数/文档数/最近发现/操作',
    ['名称', '说明', '负责人', '状态', '工具数', '文档数', '最近发现', '操作'].every((h) => heads.includes(h)),
    heads.join('|')
  )
  check('右上「接入新系统」按钮可见', await page.getByTestId('sys-add').isVisible())
  const body1 = await page.locator('body').innerText()
  check('不再出现 demo_ledger', !body1.includes('demo_ledger'))

  const szRow = page.locator('.ant-table-tbody tr.ant-table-row', { has: page.getByTestId('sys-name-suizhou') })
  if ((await szRow.count()) > 0) {
    const t = await szRow.innerText()
    check(
      '随州行：名称/状态/文档数/查看编辑停用删除',
      t.includes('随州') && t.includes('已启用') && t.includes('查看') && t.includes('编辑') && t.includes('停用') && t.includes('删除'),
      t.replace(/\s+/g, ' ').slice(0, 140)
    )
    check('随州行：工具数/文档数为数字', /\d/.test((await szRow.locator('td').nth(4).innerText()).trim()) && /\d/.test((await szRow.locator('td').nth(5).innerText()).trim()))
  } else {
    note('WARN 列表中没有随州业务系统（环境数据为空）')
  }
  await shot(page, 'fe06-list-1440')

  // ── 2. 接入新系统 ──
  await page.getByTestId('sys-add').click()
  await page.waitForURL('**/workbench/systems/new', { timeout: 15000 })
  await page.getByTestId('sys-form').waitFor({ state: 'visible', timeout: 15000 })
  await page.getByTestId('sys-form-code').fill(CODE)
  await page.getByTestId('sys-form-name').fill(NAME)
  await page.getByTestId('sys-form-description').fill('FE-06 验收用临时系统')
  await page.getByTestId('sys-form-owner').fill('前端工程师')
  await page.getByTestId('sys-form-endpoint').fill(endpoint)
  await pickSelect('sys-form-auth', '无')
  check('表单字段可填（code/名称/说明/负责人/MCP 地址/认证方式/启用）', (await page.getByTestId('sys-form-code').inputValue()) === CODE && (await page.getByTestId('sys-form-endpoint').inputValue()) === endpoint)
  await shot(page, 'fe06-form-new-1440')
  await page.getByTestId('sys-form-save').click()
  await page.waitForURL(`**/workbench/systems/${CODE}/edit`, { timeout: 30000 })
  await page.getByTestId('sys-form-refresh-note').waitFor({ state: 'visible', timeout: 30000 })
  const note1 = await page.getByTestId('sys-form-refresh-note').innerText()
  check('保存后自动刷新发现并提示（2 工具 / 2 资源）', note1.includes('2 个工具') && note1.includes('2 个资源'), note1)

  const svcAfterCreate = await api(`/api/office/admin/mcp/services/${CODE}`)
  check(
    '新建成功：名称/说明/负责人/地址/认证方式=无/启用',
    svcAfterCreate.status === 200 &&
      svcAfterCreate.data.service.name === NAME &&
      svcAfterCreate.data.service.description === 'FE-06 验收用临时系统' &&
      svcAfterCreate.data.service.owner === '前端工程师' &&
      svcAfterCreate.data.service.endpoint === endpoint &&
      svcAfterCreate.data.service.auth_mode === 'none' &&
      svcAfterCreate.data.service.enabled === true,
    JSON.stringify(svcAfterCreate.data.service || svcAfterCreate.data)
  )

  const waitTools = async () => {
    const ok = await waitFor(async () => (await page.locator('.ant-table-tbody tr.ant-table-row').count()) === 2, 20000)
    if (!ok) throw new Error('工具列表没有出现 2 行')
  }
  await waitTools()
  const initialTools = await apiTools()
  check(
    '新发现工具默认未启用、默认按写处理',
    initialTools.length === 2 &&
      initialTools.every((t) => t.enabled === false && t.kind === 'write' && t.confirm === true),
    JSON.stringify(initialTools.map((t) => [t.tool_name, t.enabled, t.kind]))
  )
  const rowsNew = await page.locator('.ant-table-tbody tr.ant-table-row').allInnerTexts()
  check('刷新后发现 2 个工具并展示（mock_get / mock_update）', rowsNew.some((t) => t.includes('mock_get')) && rowsNew.some((t) => t.includes('mock_update')))
  await shot(page, 'fe06-form-tools-1440')

  // ── 3. 勾选启用 + 业务名/说明/查办/回读 + 保存 ──
  await page.getByTestId('tool-enabled-mock_get').click()
  await page.getByTestId('tool-business-mock_get').fill('查测试工单')
  await page.getByTestId('tool-desc-mock_get').fill('查询测试工单当前状态')
  await pickSelect('tool-kind-mock_get', '查')
  await page.getByTestId('tool-save').click()
  const okGet = await waitFor(async () => {
    const t = await toolBy('mock_get')
    return t && t.enabled === true && t.business_name === '查测试工单' && t.kind === 'read' && t.description === '查询测试工单当前状态'
  }, 15000)
  check('工具配置保存：mock_get 启用/查/业务名/说明（PUT tools 生效）', okGet, JSON.stringify(await toolBy('mock_get')))

  await page.getByTestId('tool-enabled-mock_update').click()
  await page.getByTestId('tool-business-mock_update').fill('改测试工单')
  await page.getByTestId('tool-desc-mock_update').fill('修改测试工单状态')
  await page.getByTestId('tool-readback-tool-mock_update').fill('mock_get')
  await page.getByTestId('tool-readback-field-mock_update').fill('status')
  await page.getByTestId('tool-save').click()
  const okUpd = await waitFor(async () => {
    const t = await toolBy('mock_update')
    return (
      t &&
      t.enabled === true &&
      t.kind === 'write' &&
      t.confirm === true &&
      t.business_name === '改测试工单' &&
      t.readback_tool === 'mock_get' &&
      t.readback_field === 'status'
    )
  }, 15000)
  check('工具配置保存：mock_update 启用/办/回读工具与字段（写固定需确认）', okUpd, JSON.stringify(await toolBy('mock_update')))
  const rbUiOk = await waitFor(
    async () =>
      (await page.getByTestId('tool-readback-tool-mock_update').inputValue()) === 'mock_get' &&
      (await page.getByTestId('tool-readback-field-mock_update').inputValue()) === 'status',
    8000
  )
  const updRowUi = await page.locator('.ant-table-tbody tr.ant-table-row', { hasText: 'mock_update' }).innerText()
  check('工具表格显示「写需本人确认」且回读已填', rbUiOk && updRowUi.includes('需本人确认'), updRowUi.replace(/\s+/g, ' ').slice(0, 160))
  await shot(page, 'fe06-form-tools-saved-1440')

  // ── 4. 列表反映新增系统 ──
  await page.getByTestId('sys-form-back').click()
  await page.waitForURL('**/workbench/systems', { timeout: 15000 })
  await page.getByTestId(`sys-name-${CODE}`).waitFor({ state: 'visible', timeout: 20000 })
  await sleep(400)
  const row = page.locator('.ant-table-tbody tr.ant-table-row', { has: page.getByTestId(`sys-name-${CODE}`) })
  const cells = (await row.locator('td').allInnerTexts()).map((s) => s.trim())
  check(
    '列表行：名称/说明/负责人/状态/工具数=2/文档数=1/最近发现',
    cells[0] === NAME &&
      cells[1] === 'FE-06 验收用临时系统' &&
      cells[2] === '前端工程师' &&
      cells[3] === '已启用' &&
      cells[4] === '2' &&
      cells[5] === '1' &&
      cells[6] !== '—' &&
      cells[7].includes('查看') &&
      cells[7].includes('编辑') &&
      cells[7].includes('停用') &&
      cells[7].includes('删除'),
    cells.join(' | ')
  )
  await shot(page, 'fe06-list-with-temp-1440')

  // ── 5. 点名称进详情：概览 ──
  await page.getByTestId(`sys-name-${CODE}`).click()
  await page.waitForURL(`**/workbench/systems/${CODE}`, { timeout: 15000 })
  await page.getByTestId('sys-overview').waitFor({ state: 'visible', timeout: 20000 })
  await waitFor(async () => (await page.getByTestId('sys-overview').innerText()).includes('1 篇'), 20000)
  const ov = await page.getByTestId('sys-overview').innerText()
  check(
    '概览：名称/说明/负责人/认证方式/地址/状态/工具数/文档数',
    ov.includes(NAME) &&
      ov.includes('FE-06 验收用临时系统') &&
      ov.includes('前端工程师') &&
      ov.includes('无') &&
      ov.includes(endpoint) &&
      ov.includes('已启用') &&
      ov.includes('2 个已启用 / 2 个已发现') &&
      ov.includes('1 篇'),
    ov.replace(/\s+/g, ' ').slice(0, 240)
  )
  const tabTexts = (await page.locator('.ant-tabs-tab').allInnerTexts()).map((s) => s.trim())
  check('详情页签：概览/工具/数据与口径/文档', tabTexts.some((t) => t.startsWith('概览')) && tabTexts.some((t) => t.startsWith('工具')) && tabTexts.some((t) => t.startsWith('数据与口径')) && tabTexts.some((t) => t.startsWith('文档')), tabTexts.join('|'))
  await shot(page, 'fe06-detail-overview-1440')

  // ── 6. 工具页签：表格与开关 ──
  await page.getByTestId('sys-tab-tools').click()
  await waitFor(async () => (await page.locator('.ant-table-tbody tr.ant-table-row').count()) === 2, 15000)
  const getRowLoc = page.locator('.ant-table-tbody tr.ant-table-row', { hasText: 'mock_get' }).first()
  const updRowLoc = page.locator('.ant-table-tbody tr.ant-table-row', { hasText: 'mock_update' }).first()
  const getRow = await getRowLoc.innerText()
  const updRow = await updRowLoc.innerText()
  const getKind = (await getRowLoc.locator('.ant-select-selection-item').first().innerText()).trim()
  const updKind = (await updRowLoc.locator('.ant-select-selection-item').first().innerText()).trim()
  check('工具表：mock_get 显示 查，写需本人确认列为 —', getKind === '查' && !getRow.includes('需本人确认'), `${getKind} / ${getRow.replace(/\s+/g, ' ').slice(0, 140)}`)
  check(
    '工具表：mock_update 显示 办 + 需本人确认 + 回读工具/字段',
    updKind === '办' &&
      updRow.includes('需本人确认') &&
      (await page.getByTestId('tool-readback-tool-mock_update').inputValue()) === 'mock_get' &&
      (await page.getByTestId('tool-readback-field-mock_update').inputValue()) === 'status',
    `${updKind} / ${updRow.replace(/\s+/g, ' ').slice(0, 180)}`
  )
  await shot(page, 'fe06-detail-tools-1440')

  await page.getByTestId('tool-enabled-mock_get').click()
  await page.getByTestId('tool-save').click()
  const offOk = await waitFor(async () => (await toolBy('mock_get'))?.enabled === false, 15000)
  check('工具开关：关闭 mock_get 后保存生效', offOk)
  await page.getByTestId('tool-enabled-mock_get').click()
  await page.getByTestId('tool-save').click()
  const onOk = await waitFor(async () => (await toolBy('mock_get'))?.enabled === true, 15000)
  check('工具开关：重新开启 mock_get 后保存生效', onOk)
  await waitFor(async () => (await page.locator('.ant-table-tbody tr.ant-table-row').count()) === 2, 15000)

  // ── 7. 数据与口径 ──
  await page.getByTestId('sys-tab-data').click()
  await page.locator('text=测试工单表').first().waitFor({ state: 'visible', timeout: 20000 })
  const dataText = await page.locator('.ant-tabs-tabpane-active').innerText()
  check(
    '数据与口径：数据集 / 指标口径（业务语言）',
    dataText.includes('数据集（1）') &&
      dataText.includes('测试工单表') &&
      dataText.includes('记录测试工单') &&
      dataText.includes('指标口径（1）') &&
      dataText.includes('测试指标') &&
      dataText.includes('统计测试工单数量') &&
      dataText.includes('条'),
    dataText.replace(/\s+/g, ' ').slice(0, 240)
  )
  check('技术细节（连接/schema）默认折叠，且不显示明文口令', !dataText.includes('t_order') && !dataText.includes('should-not-show'))
  await shot(page, 'fe06-detail-data-1440')
  await page.locator('.ant-table-row-expand-icon').first().click()
  await waitFor(async () => (await page.locator('.ant-tabs-tabpane-active').innerText()).includes('t_order'), 8000)
  const dataExpand = await page.locator('.ant-tabs-tabpane-active').innerText()
  check('展开数据集显示技术细节（对象/连接/字段）', dataExpand.includes('技术标识') && dataExpand.includes('t_order') && dataExpand.includes('county=county_id') && dataExpand.includes('工单编号'), dataExpand.replace(/\s+/g, ' ').slice(0, 200))
  await page.locator('.ant-collapse-header', { hasText: '技术细节（连接' }).click()
  await sleep(400)
  const dataConn = await page.locator('.ant-tabs-tabpane-active').innerText()
  check('连接技术细节折叠可展开，口令脱敏', dataConn.includes('db.internal') && dataConn.includes('••••••') && !dataConn.includes('should-not-show'), dataConn.replace(/\s+/g, ' ').slice(-160))

  // ── 8. 文档 ──
  await page.getByTestId('sys-tab-docs').click()
  await page.getByTestId('sys-doc-text').waitFor({ state: 'visible', timeout: 20000 })
  const docText = await page.getByTestId('sys-doc-text').innerText()
  check('文档：自动读取第一篇正文（resource 接口）', docText.includes('FE-06 测试文档正文'), docText.slice(0, 80))
  check('文档列表显示「测试文档」', (await page.getByTestId('sys-tab-docs').innerText()).includes('1') && (await page.locator('.ant-tabs-tabpane-active').innerText()).includes('测试文档'))
  await shot(page, 'fe06-detail-docs-1440')

  // ── 9. 刷新发现 ──
  await page.getByTestId('sys-refresh').click()
  await page.getByTestId('sys-refresh-note').waitFor({ state: 'visible', timeout: 30000 })
  const refreshText = await page.getByTestId('sys-refresh-note').innerText()
  check('详情页刷新发现：提示 2 工具 / 2 资源、无报错', refreshText.includes('2 个工具') && refreshText.includes('2 个资源') && (await page.getByTestId('sys-refresh-error').count()) === 0, refreshText)
  await shot(page, 'fe06-detail-refreshed-1440')

  // ── 10. 视图宽度：1440 / 1024 / 390 ──
  for (const [w, h] of [[1024, 768], [390, 844]]) {
    await page.setViewportSize({ width: w, height: h })
    await page.getByTestId('sys-tab-overview').click()
    await sleep(500)
    const m = await page.evaluate(() => ({
      sw: document.documentElement.scrollWidth,
      iw: window.innerWidth,
    }))
    check(`${w} 详情页无横向溢出`, m.sw <= m.iw + 1, JSON.stringify(m))
    await shot(page, `fe06-detail-${w}`)
  }
  await page.setViewportSize({ width: 1440, height: 900 })

  // ── 11. 编辑 ──
  await page.goto(`${BASE}/workbench/systems/${CODE}/edit`, { waitUntil: 'domcontentloaded' })
  await page.getByTestId('sys-form').waitFor({ state: 'visible', timeout: 20000 })
  await waitFor(async () => (await page.getByTestId('sys-form-name').inputValue()) === NAME, 15000)
  check('编辑表单回填现有值（code 不可改）', (await page.getByTestId('sys-form-code').inputValue()) === CODE && (await page.getByTestId('sys-form-code').isDisabled()) && (await page.getByTestId('sys-form-owner').inputValue()) === '前端工程师')
  await page.getByTestId('sys-form-name').fill(NAME2)
  await page.getByTestId('sys-form-owner').fill('FE-06 负责人')
  await page.getByTestId('sys-form-save').click()
  await page.getByTestId('sys-form-refresh-note').waitFor({ state: 'visible', timeout: 30000 })
  const editOk = await waitFor(async () => {
    const r = await api(`/api/office/admin/mcp/services/${CODE}`)
    return r.status === 200 && r.data.service.name === NAME2 && r.data.service.owner === 'FE-06 负责人'
  }, 15000)
  check('编辑保存生效（名称/负责人）并自动刷新发现', editOk)
  if ((await page.locator('.ant-table-tbody tr.ant-table-row').count()) === 2) {
    check('编辑页仍展示扫描到的工具列表', (await page.locator('.ant-table-tbody').innerText()).includes('mock_get'))
  } else {
    await waitFor(async () => (await page.locator('.ant-table-tbody tr.ant-table-row').count()) === 2, 15000)
    check('编辑页仍展示扫描到的工具列表', (await page.locator('.ant-table-tbody').innerText()).includes('mock_get'))
  }

  // 列表显示新名称 + 1024/390 无横向溢出
  await page.getByTestId('sys-form-back').click()
  await page.waitForURL('**/workbench/systems', { timeout: 15000 })
  await page.getByTestId(`sys-name-${CODE}`).waitFor({ state: 'visible', timeout: 20000 })
  check('列表显示编辑后的名称', (await page.getByTestId(`sys-name-${CODE}`).innerText()) === NAME2)
  for (const [w, h] of [[1024, 768], [390, 844]]) {
    await page.setViewportSize({ width: w, height: h })
    await sleep(500)
    const m = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth }))
    check(`${w} 列表页无横向溢出`, m.sw <= m.iw + 1, JSON.stringify(m))
    await shot(page, `fe06-list-${w}`)
  }
  await page.setViewportSize({ width: 1440, height: 900 })

  // ── 12. 删除 ──
  await page.getByTestId(`sys-delete-${CODE}`).click()
  await page.locator('.ant-popconfirm .ant-btn-primary').click()
  const gone = await waitFor(async () => {
    const r = await api(`/api/office/admin/mcp/services/${CODE}`)
    return r.status === 404
  }, 15000)
  check('列表删除：服务被删除（接口 404）', gone, `GET status=${(await api(`/api/office/admin/mcp/services/${CODE}`)).status}`)
  const rowGone = await waitFor(async () => (await page.getByTestId(`sys-name-${CODE}`).count()) === 0, 10000)
  check('列表删除：行从表格消失', rowGone)
  const toolsAfter = await apiTools()
  check('删除后工具配置一并清理', toolsAfter.length === 0, JSON.stringify(toolsAfter))
  await shot(page, 'fe06-list-after-delete')

  // ── 13. 管理端鉴权 ──
  const gd = await sso('GD20260418001')
  const r403 = await fetch(`${BASE}/api/office/admin/mcp/services`, {
    headers: { Authorization: `Bearer ${gd.access_token}` },
  })
  check('非管理员访问 MCP 管理接口被拒（403）', r403.status === 403 || r403.status === 401, `status=${r403.status}`)

  check('页面无 pageerror', pageErrors.length === 0, pageErrors.slice(0, 2).join(' | '))
} catch (e) {
  failed = e
  note(`FAIL ${e?.message || e}`)
  try {
    await shot(page, 'fe06-failed')
  } catch {
    /* ignore */
  }
} finally {
  await api(`/api/office/admin/mcp/services/${CODE}`, 'DELETE').catch(() => {})
  await sleep(300)
  const leftover = await api(`/api/office/admin/mcp/services/${CODE}`).catch(() => ({ status: -1 }))
  note(`清理检查：GET /services/${CODE} status=${leftover.status}`)
  await browser.close()
  await new Promise((r) => mock.server.close(r))
}

const okCount = results.length
const status = failed ? 'FAIL' : 'PASS'
const dur = ((Date.now() - t0) / 1000).toFixed(1)
const out = [
  `# FE-06 业务系统（普通管理后台）e2e · ${status}`,
  `- 时间：${new Date().toISOString()}`,
  `- 检查：${okCount} 条通过${failed ? '，1 条失败：' + (failed?.message || failed) : ''}`,
  `- 耗时：${dur}s`,
  `- 临时系统 code：${CODE}（测试后已删除）`,
  `- 页面 pageerror：${pageErrors.length}`,
  `- console error：${consoleErrors.length}`,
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
  failed ? `STATUS: FAIL` : 'STATUS: PASS',
].join('\n')
fs.writeFileSync(path.join(OUT, 'fe06-systems-result.md'), out, 'utf8')
fs.writeFileSync(path.join(OUT, 'fe06-systems.log'), log.join('\n'), 'utf8')
console.log(`\n==== FE-06 业务系统 e2e ${status} · ${okCount} checks · ${dur}s ====`)
if (failed) {
  console.error(failed)
  process.exit(1)
}
