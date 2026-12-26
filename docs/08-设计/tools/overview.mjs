import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.join(here, '..')

const items = [
  ['01-home.png', '首页', '问候 + 一个输入框入口 + 固定今日待办。首页不内联回答，点击/回车进入我的秘书。', '01-home.html', ''],
  ['02-secretary-chat-top.png', '我的秘书 · 对话（更早一段）', '一条长会话：语音转文字、“刚才那个通知”对齐到任务、通知回执卡。', '02-secretary-chat.html', '?scroll=top'],
  ['02-secretary-chat.png', '我的秘书 · 对话（最新一段）', '办理脉络、任务卡、流式回复、右侧确认单与正在办；不是会话列表。', '02-secretary-chat.html', ''],
  ['03-notice-inbox.png', '通知 · 收件', '收件列表 + 详情，未读点、类型标签、直达确认单。', '03-secretary-notice.html', '?view=inbox'],
  ['03-notice-sent.png', '通知 · 我发出的', '已读/已回执/未回执、未回执名单、催办与“一天一次”规则提示。', '03-secretary-notice.html', '?view=sent'],
  ['03-notice-compose.png', '写通知 / 下发任务', '对象范围解析、标题正文、截止、回执开关、提醒；右侧发送前确认。', '03-secretary-notice.html', '?view=compose'],
  ['04-secretary-collab.png', '我的秘书 · 协作', '同事/群聊收进次级入口；消息单独归档，不混进秘书会话。', '04-secretary-collab.html', ''],
  ['05-task.png', '任务页', '任务编号、负责人、截止、来源原话、进展时间线、相关事项；上下文只带这一件事。', '05-task.html', ''],
  ['06-case-confirm.png', '事项与确认单', '改前/改后、依据、影响、不可撤销提示、详情、检查项与办理进度。', '06-case-confirm.html', ''],
  ['07-systems-empty.png', '业务系统 · 空状态', '空态 + 接入入口 + 4 步流程提示。演示从空配置开始。', '07-systems-empty.html', ''],
  ['08-systems-list.png', '业务系统 · 列表', '系统、连接、内容数量、最近扫描、状态与操作；含扫描中状态。', '08-systems-list.html', ''],
  ['09-onboarding-upload.png', '接入新系统 · 上传', '拖入接入包与附件；格式校验、待扫描提示、凭证说明。', '09-onboarding.html', '?view=upload'],
  ['09-onboarding-scan.png', '接入新系统 · 扫描结果', '连通结果、识别到的指标与事项草案、缺项待补；右侧确认接入。', '09-onboarding.html', '?view=scan'],
  ['10-package-edit.png', '编辑接入包 · 表单', '连接与凭证引用（不回显）、接口表、版本与校验；另含 YAML 视图。', '10-package-edit.html', ''],
  ['10-package-edit-yaml.png', '编辑接入包 · YAML', '高级用户直接看原始 YAML；凭证仍只写引用名。', '10-package-edit.html', '?view=yaml'],
  ['11-admin-dashboard.png', '工作台 · 运行概览', '控制台壳：统一侧栏、统计条、业务系统健康、待处理与最近写操作。', '11-admin-dashboard.html', ''],
  ['12-admin-audit.png', '工作台 · 审计', '筛选、台账表、来源与改前改后；每一条可回查。', '12-admin-audit.html', ''],
  ['12-admin-audit-detail.png', '工作台 · 审计详情', '右侧抽屉：运行信息、改前改后、依据与配置版本、幂等键与过程。', '12-admin-audit.html', '?view=detail'],
  ['13-admin-metrics.png', '工作台 · 指标口径', '统一指标清单 + 口径详情 + 版本历史；口径、来源与版本清晰可查。', '13-admin-metrics.html', ''],
]

const cards = items
  .map(
    ([png, title, desc, href, q]) => `<article class="card">
      <a class="shot" href="png/${png}" target="_blank"><img src="png/${png}" alt="${title} 样稿截图" loading="lazy"></a>
      <div class="body">
        <h2>${title}</h2>
        <p>${desc}</p>
        <div class="links"><a href="mockups/${href}${q}">打开 HTML 样稿</a><a href="png/${png}" target="_blank">查看 PNG</a></div>
      </div>
    </article>`
  )
  .join('\n')

const html = `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>「清墨」AI 办公平台二轮设计样稿总览</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; background: #F2F4EF; color: #1A2421; font-family: 'Noto Sans SC','Microsoft YaHei','PingFang SC',sans-serif; font-size: 15px; line-height: 1.6; }
  a { color: #0E4F45; text-decoration: none; }
  a:hover { text-decoration: underline; text-underline-offset: 3px; }
  .wrap { max-width: 1280px; margin: 0 auto; padding: 40px 28px 64px; }
  .head { display: flex; align-items: flex-end; justify-content: space-between; gap: 24px; margin-bottom: 10px; }
  .brand { display: inline-flex; align-items: center; gap: 10px; font-size: 14px; color: #4A5853; margin-bottom: 18px; }
  .mark { width: 32px; height: 32px; border-radius: 9px; background: #0E4F45; color: #fff; display: grid; place-items: center; font-family: 'Noto Serif SC','SimSun',serif; font-size: 19px; font-weight: 600; }
  h1 { font-family: 'Noto Serif SC','SimSun',serif; font-weight: 600; font-size: 38px; letter-spacing: .01em; margin: 0 0 10px; line-height: 1.3; }
  .lead { color: #4A5853; max-width: 760px; line-height: 1.75; }
  .meta { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 14px; }
  .tag { display: inline-flex; align-items: center; height: 26px; padding: 0 10px; border-radius: 6px; background: #E7F0EC; color: #0A3832; font-size: 13px; font-weight: 600; }
  .tag.line { background: transparent; border: 1px solid #CBD4CD; color: #4A5853; font-weight: 500; }
  .principles { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; margin: 26px 0 10px; }
  .principle { background: #fff; border: 1px solid #E2E7E1; border-radius: 14px; padding: 16px 18px; }
  .principle b { display: block; font-size: 15px; margin-bottom: 3px; }
  .principle span { color: #62706B; font-size: 13.5px; line-height: 1.65; }
  .cols { columns: 2; column-gap: 22px; margin-top: 24px; }
  .card { break-inside: avoid; background: #fff; border: 1px solid #E2E7E1; border-radius: 16px; overflow: hidden; margin-bottom: 22px; box-shadow: 0 1px 2px rgba(17,42,36,.05); }
  .shot { display: block; background: #F7F8F5; border-bottom: 1px solid #E2E7E1; }
  .shot img { display: block; width: 100%; height: auto; }
  .body { padding: 15px 18px 14px; }
  .body h2 { font-size: 17px; font-weight: 600; margin: 0 0 4px; }
  .body p { margin: 0 0 10px; color: #62706B; font-size: 13.5px; line-height: 1.65; }
  .links { display: flex; gap: 16px; font-size: 13.5px; font-weight: 600; }
  .foot { margin-top: 12px; padding-top: 20px; border-top: 1px solid #E2E7E1; color: #62706B; font-size: 13px; line-height: 1.8; }
  @media (max-width: 900px) { .cols { columns: 1; } .principles { grid-template-columns: 1fr; } h1 { font-size: 30px; } }
</style>
</head>
<body>
<div class="wrap">
  <div class="brand"><span class="mark">秘</span> AI 办公平台 · 二轮设计样稿</div>
  <div class="head">
    <div>
      <h1>「清墨」：浅色、克制、可读</h1>
      <p class="lead">给 40–50 岁办公人员的一套新界面：松烟绿主色、纸白底、衬线大标题配无衬线正文、等宽数字、台账式列表；一套顶栏，聚焦模式（首页 / 我的秘书）与控制台模式（工作台）两种框架。所有页面共用一套 token 与组件。</p>
      <div class="meta"><span class="tag">设计系统与实现规范见同名 MD</span><span class="tag line">13 个页面 · 19 张截图</span><span class="tag line">设计基准 1440px</span></div>
    </div>
  </div>
  <div class="principles">
    <div class="principle"><b>一屏一件事</b><span>首页只做入口；对话即长会话；确认单不弹窗、放右侧或独立页。</span></div>
    <div class="principle"><b>证据在手边</b><span>依据、改前改后、来源系统、办理进度始终可见；写操作先确认。</span></div>
    <div class="principle"><b>看得清、点得中</b><span>正文 15–16px、最小 13px、按钮 44px、高对比、状态不只靠颜色。</span></div>
  </div>
  <div class="cols">
${cards}
  </div>
  <div class="foot">
    说明：样稿中的姓名、数字、工单号、通知、扫描结果均为示例数据，不代表真实业务；页面右下角有“设计样稿 · 示例数据”标记。<br>
    复现：<code>cd D:\\秘书智能体\\docs\\08-设计 && node tools\\build.mjs && node tools\\render.mjs</code>（截图由 Playwright 以 1440 宽、1.5x 渲染；长页按整页高度输出）。<br>
    源文件：设计 token 与组件样式在 <a href="assets/app.css">assets/app.css</a>，页面模板在 <code>tools/pages/</code>，静态样稿在 <a href="mockups/">mockups/</a>。
  </div>
</div>
</body>
</html>
`

await fs.writeFile(path.join(root, '样稿总览.html'), html, 'utf8')
console.log('wrote 样稿总览.html')
