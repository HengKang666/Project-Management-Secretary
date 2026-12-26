import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { createRequire } from 'node:module'

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.join(here, '..')
const mockDir = path.join(root, 'mockups')
const pngDir = path.join(root, 'png')
await fs.mkdir(pngDir, { recursive: true })

const require = createRequire('D:/秘书智能体/web/package.json')
const { chromium } = require('playwright')

const shots = [
  { name: '01-home', file: '01-home.html', h: 1000 },
  { name: '02-secretary-chat', file: '02-secretary-chat.html', h: 1000, scroll: 'bottom' },
  { name: '02-secretary-chat-top', file: '02-secretary-chat.html', h: 1000, scroll: 'top' },
  { name: '03-notice-inbox', file: '03-secretary-notice.html', view: 'inbox', h: 1000 },
  { name: '03-notice-sent', file: '03-secretary-notice.html', view: 'sent', h: 1000 },
  { name: '03-notice-compose', file: '03-secretary-notice.html', view: 'compose', h: 1000 },
  { name: '04-secretary-collab', file: '04-secretary-collab.html', h: 1000 },
  { name: '05-task', file: '05-task.html', h: 1000, full: true },
  { name: '06-case-confirm', file: '06-case-confirm.html', h: 1000, full: true },
  { name: '07-systems-empty', file: '07-systems-empty.html', h: 1000 },
  { name: '08-systems-list', file: '08-systems-list.html', h: 1000 },
  { name: '09-onboarding-upload', file: '09-onboarding.html', view: 'upload', h: 1000 },
  { name: '09-onboarding-scan', file: '09-onboarding.html', view: 'scan', h: 1000, full: true },
  { name: '10-package-edit', file: '10-package-edit.html', view: 'form', h: 1000, full: true },
  { name: '10-package-edit-yaml', file: '10-package-edit.html', view: 'yaml', h: 1000, full: true },
  { name: '11-admin-dashboard', file: '11-admin-dashboard.html', h: 1000 },
  { name: '12-admin-audit', file: '12-admin-audit.html', h: 1000 },
  { name: '12-admin-audit-detail', file: '12-admin-audit.html', view: 'detail', h: 1000 },
  { name: '13-admin-metrics', file: '13-admin-metrics.html', h: 1000 },
]

const browser = await chromium.launch()
const report = []
for (const shot of shots) {
  const page = await browser.newPage({ viewport: { width: 1440, height: shot.h }, deviceScaleFactor: 1.5 })
  const url = pathToFileURL(path.join(mockDir, shot.file))
  const q = new URLSearchParams()
  if (shot.view) q.set('view', shot.view)
  if (shot.scroll) q.set('scroll', shot.scroll)
  url.search = q.toString()
  await page.goto(url.href, { waitUntil: 'load' })
  await page.waitForTimeout(450)

  let height = shot.h
  if (shot.full) {
    const docH = await page.evaluate(() => document.documentElement.scrollHeight)
    if (docH > height) {
      height = docH
      await page.setViewportSize({ width: 1440, height })
      await page.waitForTimeout(250)
    }
  }

  const diag = await page.evaluate(() => {
    const pick = (sel) => {
      const el = document.querySelector(sel)
      if (!el) return null
      const r = el.getBoundingClientRect()
      return { sh: el.scrollHeight, ch: el.clientHeight, top: Math.round(r.top), bottom: Math.round(r.bottom) }
    }
    const fonts = {
      sans: document.fonts.check('16px "Noto Sans SC"'),
      serif: document.fonts.check('16px "Noto Serif SC"'),
      mono: document.fonts.check('16px "Cascadia Mono"'),
    }
    const scroller = document.querySelector('.chat-scroll')
    return {
      docW: document.documentElement.scrollWidth,
      docH: document.documentElement.scrollHeight,
      fonts,
      chat: scroller
        ? { st: Math.round(scroller.scrollTop), sh: scroller.scrollHeight, ch: scroller.clientHeight }
        : null,
      regions: {
        chatScroll: pick('.chat-scroll'),
        noticeBody: pick('.notice-body'),
        noticeList: pick('.notice-list'),
        noticeDetail: pick('.notice-detail'),
        composeWrap: pick('.compose-wrap'),
        sidebar: pick('.sidebar'),
        consolePage: pick('.console-page'),
        drawerBody: pick('.drawer-body'),
        collabFoot: pick('.collab-foot'),
        collabMain: pick('.collab-main'),
      },
    }
  })

  const out = path.join(pngDir, shot.name + '.png')
  await page.screenshot({ path: out })
  await page.close()
  const issues = []
  if (diag.docW > 1440) issues.push(`doc scrollWidth=${diag.docW}`)
  if (!diag.fonts.sans) issues.push('Noto Sans SC not detected')
  if (!diag.fonts.serif) issues.push('Noto Serif SC not detected')
  for (const [k, v] of Object.entries(diag.regions)) {
    if (!v) continue
    if (v.sh > v.ch + 2 && ['sidebar', 'notice-list', 'notice-body', 'compose-wrap', 'drawerBody', 'consolePage', 'chatScroll'].includes(k)) {
      issues.push(`${k} overflow ${v.sh}/${v.ch}`)
    }
    if (v.bottom > height + 1) issues.push(`${k} bottom ${v.bottom}>${height}`)
  }
  if (shot.full && diag.docH > height) issues.push(`full docH=${diag.docH} > ${height}`)
  report.push({ shot: shot.name, w: 1440, h: height, issues, docH: diag.docH, chat: diag.chat, fonts: diag.fonts })
  console.log(shot.name.padEnd(26), issues.length ? 'CHECK: ' + issues.join(' | ') : 'ok', `h=${height}`, diag.chat ? `chat st=${diag.chat.st}/${diag.chat.sh - diag.chat.ch}` : '')
}
await browser.close()
await fs.writeFile(path.join(here, 'render-report.json'), JSON.stringify(report, null, 2), 'utf8')
