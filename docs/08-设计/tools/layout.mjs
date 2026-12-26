// 样稿页面外壳：统一顶栏 / 侧栏 / 图标 / 示例数据标记
export const ic = (name, cls = '') => `<span class="ic i-${name} ${cls}"></span>`

const NAV = [
  ['home', '01-home.html', '首页'],
  ['secretary', '02-secretary-chat.html', '我的秘书'],
  ['console', '08-systems-list.html', '工作台'],
]

export function topbar(active = '') {
  return `<header class="topbar">
  <a class="brand" href="01-home.html" aria-label="AI 办公平台 首页">
    <span class="brand-mark">秘</span>
    <span class="brand-name">AI 办公平台</span>
    <span class="brand-sep"></span>
    <span class="brand-org">随州供电</span>
  </a>
  <nav class="nav" aria-label="主导航">
    ${NAV.map(([key, href, label]) => `<a href="${href}" class="${active === key ? 'active' : ''}"${active === key ? ' aria-current="page"' : ''}>${label}</a>`).join('\n    ')}
  </nav>
  <div class="topbar-right">
    <button class="bell" type="button" aria-label="通知，3 条未读">
      ${ic('bell')}
      <span class="badge-count">3</span>
    </button>
    <div class="user-chip">
      <span class="avatar user">王</span>
      <span class="name">王建国</span>
      ${ic('chev-d', 'sm')}
    </div>
  </div>
</header>`
}

const SIDEBAR = [
  ['总览', [['dashboard', '11-admin-dashboard.html', '仪表盘', 'grid']]],
  [
    '业务',
    [
      ['systems', '08-systems-list.html', '业务系统', 'folder'],
      ['cases', '#', '事项定义', 'task'],
    ],
  ],
  [
    '数据',
    [
      ['sources', '#', '数据源', 'db'],
      ['datasets', '#', '数据集与字段', 'table'],
      ['metrics', '13-admin-metrics.html', '指标口径', 'chart'],
    ],
  ],
  [
    '规则',
    [
      ['rules', '#', '业务规则', 'filter'],
      ['permissions', '#', '权限', 'shield'],
    ],
  ],
  [
    '运行',
    [
      ['audit', '12-admin-audit.html', '审计', 'list'],
      ['evals', '#', '评测', 'check-circle'],
      ['feedback', '#', '反馈与改进', 'msg'],
    ],
  ],
  [
    '系统',
    [
      ['users', '#', '账号与权限', 'users'],
      ['release', '#', '配置发布', 'upload'],
      ['settings', '#', '系统设置', 'settings'],
    ],
  ],
]

export function sidebar(active = '') {
  return `<aside class="sidebar" aria-label="工作台导航">
  ${SIDEBAR.map(([label, items]) => `<div class="side-group">
    <div class="side-label">${label}</div>
    ${items.map(([key, href, text, icon]) => `<a class="side-item${active === key ? ' active' : ''}" href="${href}"${active === key ? ' aria-current="page"' : ''}>${ic(icon)}<span>${text}</span></a>`).join('\n    ')}
  </div>`).join('\n  ')}
  <div class="side-foot">配置只影响平台，不改业务数据。<br><a href="#">查看操作手册</a></div>
</aside>`
}

export function html({ title, body, bodyClass = '' }) {
  return `<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>${title} · AI 办公平台 样稿</title>
  <link rel="stylesheet" href="../assets/app.css">
</head>
<body${bodyClass ? ` class="${bodyClass}"` : ''}>
${body}
<span class="mock-badge">设计样稿 · 示例数据</span>
<script src="../assets/mock.js"></script>
</body>
</html>
`
}

export function plainShell({ title, active, body }) {
  return html({ title, body: `${topbar(active)}\n${body}` })
}

export function focusShell({ title, active, body }) {
  return html({ title, body: `<div class="focus-app">\n${topbar(active)}\n${body}\n</div>` })
}

export function consoleShell({ title, sideActive, body }) {
  return html({
    title,
    body: `${topbar('console')}
<div class="console">
${sidebar(sideActive)}
<main class="console-main">
${body}
</main>
</div>`,
  })
}

export function secretaryTabs(active = 'chat') {
  const tabs = [
    ['chat', '02-secretary-chat.html', '对话', ''],
    ['notice', '03-secretary-notice.html', '通知', '<span class="cnt">3</span>'],
    ['collab', '04-secretary-collab.html', '协作', ''],
  ]
  return `<nav class="secretary-tabs" aria-label="我的秘书">
    ${tabs.map(([key, href, label, extra]) => `<a class="secretary-tab${active === key ? ' active' : ''}" href="${href}"${active === key ? ' aria-current="page"' : ''}>${label}${extra}</a>`).join('\n    ')}
  </nav>`
}
