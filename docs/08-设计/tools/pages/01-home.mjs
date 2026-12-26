import { html, plainShell, ic } from '../layout.mjs'

const body = `<main class="page home">
  <header class="home-head">
    <div class="dateline">${ic('calendar')} 2026年12月24日 星期四 · 随州供电</div>
    <h1 class="greet">上午好，王建国</h1>
    <p class="home-sum">今天有 <b>3</b> 件事：1 件待确认、1 件待办、<span class="overdue">1 件已逾期</span>。</p>
  </header>

  <a class="entry" href="02-secretary-chat.html" aria-label="跟秘书说件事，进入我的秘书">
    <div class="entry-input">
      <span class="ph">跟秘书说件事，比如：把工单 20261224001 改成已处理</span><span class="caret"></span>
    </div>
    <div class="entry-foot">
      <span class="icon-btn" aria-hidden="true">${ic('clip')}</span>
      <span class="icon-btn" aria-hidden="true">${ic('mic')}</span>
      <span class="entry-hint">Enter 直接进入「我的秘书」</span>
      <span class="send-btn" aria-hidden="true">${ic('send')}</span>
    </div>
  </a>
  <div class="entry-note">${ic('lock')} 秘书会先查身份、规则和现状，再请你确认；首页只负责把你送进对话。</div>

  <div class="todo-head">
    <h2>今日待办</h2>
    <span class="todo-count">3</span>
    <a class="btn-link" href="05-task.html">全部任务与事项 ${ic('chev-r', 'sm')}</a>
  </div>

  <section class="ledger" aria-label="今日待办">
    <a class="ledger-row" href="06-case-confirm.html">
      <div class="ledger-time"><span class="lt-lab">收到</span><span class="lt-val">09:30</span></div>
      <div class="ledger-ico amber">${ic('task')}</div>
      <div class="ledger-body">
        <div class="ledger-title">工单 20261224001 状态改为「已处理」</div>
        <div class="ledger-meta">随州供电业务系统 · 原因：现场已消缺 · 来自秘书</div>
      </div>
      <span class="tag amber">待你确认</span>
      ${ic('chev-r', 'chev')}
    </a>
    <a class="ledger-row" href="05-task.html">
      <div class="ledger-time"><span class="lt-lab">截止</span><span class="lt-val">明天 17:00</span></div>
      <div class="ledger-ico">${ic('task')}</div>
      <div class="ledger-body">
        <div class="ledger-title">收集各供电所三季度预算执行情况回执</div>
        <div class="ledger-meta">任务 T-2026-019 · 10 个供电所，3 个未回执 · 负责人 王建国</div>
      </div>
      <span class="tag line">跟进中</span>
      ${ic('chev-r', 'chev')}
    </a>
    <a class="ledger-row is-overdue" href="05-task.html">
      <div class="ledger-time"><span class="lt-lab">截止</span><span class="lt-val overdue">12-22 18:00</span></div>
      <div class="ledger-ico danger">${ic('task')}</div>
      <div class="ledger-body">
        <div class="ledger-title">核对 12 月两水供电所工程验收资料</div>
        <div class="ledger-meta">任务 T-2026-017 · 来源：12月22日 会话 · 负责人 王建国</div>
      </div>
      <span class="tag danger">已逾期 2 天</span>
      ${ic('chev-r', 'chev')}
    </a>
    <div class="ledger-foot">
      <span>三件事都记在「我的秘书」里，点进哪件就从哪件继续。</span>
      <a class="btn-link" href="03-secretary-notice.html">看看通知 ${ic('chev-r', 'sm')}</a>
    </div>
  </section>
</main>`

export default { file: '01-home.html', title: '首页', html: plainShell({ title: '首页', active: 'home', body }) }
