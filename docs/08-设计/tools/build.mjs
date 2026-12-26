import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const outDir = path.join(here, '..', 'mockups')

const files = [
  '01-home.mjs',
  '02-secretary-chat.mjs',
  '03-secretary-notice.mjs',
  '04-secretary-collab.mjs',
  '05-task.mjs',
  '06-case-confirm.mjs',
  '07-systems-empty.mjs',
  '08-systems-list.mjs',
  '09-onboarding.mjs',
  '10-package-edit.mjs',
  '11-admin-dashboard.mjs',
  '12-admin-audit.mjs',
  '13-admin-metrics.mjs',
]

await fs.mkdir(outDir, { recursive: true })
for (const f of files) {
  const mod = await import(pathToFileURL(path.join(here, 'pages', f)).href)
  const page = mod.default
  await fs.writeFile(path.join(outDir, page.file), page.html, 'utf8')
  console.log('wrote', page.file, (page.html.length / 1024).toFixed(1) + ' KB')
}
