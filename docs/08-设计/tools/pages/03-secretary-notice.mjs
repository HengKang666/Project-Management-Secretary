import { focusShell, secretaryTabs, ic } from '../layout.mjs'

const writeBtn = `<a class="btn btn-primary" href="03-secretary-notice.html?view=compose">${ic('edit')} 写通知 / 下发任务</a>`

function inboxPanel() {
  return `<div class="notice-panel" data-panel="inbox">
  <div class="notice-head">
    <div>
      <h1>通知</h1>
      <p class="page-sub">3 条未读 · 共 12 条。通知会归到你正在办的任务或事项上。</p>
    </div>
    ${writeBtn}
  </div>
  <div class="notice-bar">
    <div class="seg" data-tabs>
      <button class="active" data-tab="inbox" type="button">收件 <span class="n">3</span></button>
      <button data-tab="sent" type="button">我发出的 <span class="n">4</span></button>
    </div>
    <div class="filter-chips" role="group" aria-label="按类型筛选">
      <button class="chip active" type="button">全部</button>
      <button class="chip" type="button">待确认</button>
      <button class="chip" type="button">任务</button>
      <button class="chip" type="button">通知</button>
      <button class="chip" type="button">催办</button>
      <button class="chip" type="button">预警</button>
    </div>
  </div>
  <div class="notice-body">
    <div class="notice-list" aria-label="收件">
      <a class="notice-item active" href="#">
        <div class="ni-top"><span class="ni-dot"></span><span class="tag amber">待确认</span><span class="ni-time">09:30</span></div>
        <div class="ni-title">工单 20261224001 待你确认</div>
        <div class="ni-desc">把状态改为「已处理」，提交后不可撤销。请在 15 分钟内确认。</div>
      </a>
      <a class="notice-item" href="#">
        <div class="ni-top"><span class="ni-dot"></span><span class="tag danger">催办</span><span class="ni-time">09:12</span></div>
        <div class="ni-title">还有 3 个供电所未回执</div>
        <div class="ni-desc">张伟、李娜、王强还没回执，明天 17:00 截止。要不要现在催一下？</div>
      </a>
      <a class="notice-item read" href="#">
        <div class="ni-top"><span class="tag green">回执</span><span class="ni-time">昨天 18:40</span></div>
        <div class="ni-title">张伟已回执《三季度预算执行情况》</div>
        <div class="ni-desc">已收齐 7/10，还有 3 人未回执。</div>
      </a>
      <a class="notice-item read" href="#">
        <div class="ni-top"><span class="tag blue">提醒</span><span class="ni-time">昨天 17:00</span></div>
        <div class="ni-title">明天 09:00 工单流转月度核对</div>
        <div class="ni-desc">你设置的周期任务，明早 9 点会在这里提醒你。</div>
      </a>
      <a class="notice-item read" href="#">
        <div class="ni-top"><span class="tag danger">预警</span><span class="ni-time">12-22 18:20</span></div>
        <div class="ni-title">任务 T-2026-017 已逾期 2 天</div>
        <div class="ni-desc">「核对 12 月两水供电所工程验收资料」还没有完成。</div>
      </a>
      <div class="ledger-foot">
        <span>只看未读</span>
        <a class="btn-link" href="#">全部标为已读 ${ic('chev-r', 'sm')}</a>
      </div>
    </div>
    <div class="notice-detail">
      <div class="nd-top">
        <span class="tag amber">待确认</span>
        <span class="tag line">事项 · 工单状态变更</span>
      </div>
      <h2 class="nd-title">工单 20261224001 待你确认</h2>
      <div class="nd-meta">${ic('spark')} 秘书 · 今天 09:30 <span>·</span> 关联任务 T-2026-018</div>
      <div class="nd-body">
        <p>王建国，工单 20261224001 当前状态为「待处理」。把状态改为「已处理」前，需要你本人核对确认。</p>
        <p>提交后业务系统没有撤回接口；确认单 15 分钟内有效。</p>
      </div>
      <a class="target-card" href="06-case-confirm.html">
        <span class="ts-ico">${ic('task')}</span>
        <div style="min-width:0;flex:1">
          <div class="tc-k">确认单 · 工单状态变更</div>
          <div class="tc-v">把工单 20261224001 改为「已处理」</div>
          <div class="tc-meta">原因：现场已消缺 · 依据：工单流转规定（2026）第 3 条</div>
        </div>
        ${ic('chev-r')}
      </a>
      <div class="nd-actions">
        <a class="btn btn-primary" href="06-case-confirm.html">去确认</a>
        <button class="btn btn-secondary" type="button">稍后处理</button>
        <button class="btn btn-ghost" type="button">标为已读</button>
      </div>
      <div class="nd-sep"></div>
      <div class="nd-foot">${ic('info')} 这是秘书发给你的待办通知，点「去确认」才会进入确认单，不会直接改动业务系统。</div>
    </div>
  </div>
</div>`
}

function sentPanel() {
  return `<div class="notice-panel hide" data-panel="sent">
  <div class="notice-head">
    <div>
      <h1>通知</h1>
      <p class="page-sub">我发出的：昨天发了 2 条，共 4 条。点开可看已读和回执。</p>
    </div>
    ${writeBtn}
  </div>
  <div class="notice-bar">
    <div class="seg" data-tabs>
      <button data-tab="inbox" type="button">收件 <span class="n">3</span></button>
      <button class="active" data-tab="sent" type="button">我发出的 <span class="n">4</span></button>
    </div>
    <div class="filter-chips" role="group" aria-label="按类型筛选">
      <button class="chip active" type="button">全部</button>
      <button class="chip" type="button">通知</button>
      <button class="chip" type="button">任务</button>
      <button class="chip" type="button">已完成</button>
      <button class="chip" type="button">待催办</button>
    </div>
  </div>
  <div class="notice-body">
    <div class="notice-list" aria-label="我发出的">
      <a class="notice-item active" href="#">
        <div class="ni-top"><span class="tag pine">通知</span><span class="tag green">进行中</span><span class="ni-time">昨天 17:20</span></div>
        <div class="ni-title">三季度预算执行情况报送</div>
        <div class="ni-desc">10 个供电所 · 已读 9/10 · 已回执 7/10</div>
      </a>
      <a class="notice-item read" href="#">
        <div class="ni-top"><span class="tag pine">通知</span><span class="tag green">已完成</span><span class="ni-time">昨天 10:05</span></div>
        <div class="ni-title">关于 12 月工单流转核对</div>
        <div class="ni-desc">4 人 · 已读 4/4 · 已回执 4/4</div>
      </a>
      <a class="notice-item read" href="#">
        <div class="ni-top"><span class="tag amber">任务</span><span class="tag amber">未回执</span><span class="ni-time">12-22</span></div>
        <div class="ni-title">核对 12 月两水供电所工程验收资料</div>
        <div class="ni-desc">发给 李娜 · 已读，未回执</div>
      </a>
      <a class="notice-item read" href="#">
        <div class="ni-top"><span class="tag pine">通知</span><span class="ni-time">12-21</span></div>
        <div class="ni-title">本周值班安排</div>
        <div class="ni-desc">12 人 · 已读 12/12 · 无需回执</div>
      </a>
      <div class="ledger-foot">
        <span>按周汇总</span>
        <a class="btn-link" href="#">导出记录 ${ic('download', 'sm')}</a>
      </div>
    </div>
    <div class="notice-detail">
      <div class="nd-top">
        <span class="tag pine">通知</span>
        <span class="tag line">需要回执</span>
        <span class="tag green">进行中</span>
      </div>
      <h2 class="nd-title">三季度预算执行情况报送</h2>
      <div class="nd-meta">发给 10 个供电所 <span>·</span> 昨天 17:20 发出 <span>·</span> 截止 明天 17:00</div>
      <div class="nd-body">
        <p>请各供电所在明天 17:00 前，报送 2026 年三季度预算执行情况（含附件），并在秘书里点「回执」。</p>
      </div>
      <div class="sent-stats">
        <div class="sent-stat"><div class="lab">已读</div><div class="v">9<small>/10</small></div></div>
        <div class="sent-stat"><div class="lab">已回执</div><div class="v">7<small>/10</small></div></div>
        <div class="sent-stat"><div class="lab">未回执</div><div class="v" style="color:var(--cinnabar-ink)">3<small>人</small></div></div>
      </div>
      <div class="section-title-sm">未回执的人 <span class="hint">同一任务一天最多催办一次</span></div>
      <div class="people-list">
        <div class="person-row">
          <span class="avatar">张</span><span class="person-name">张伟</span><span class="person-dept">两水供电所</span>
          <span class="status amber"><span class="dot"></span>已读 · 未回执</span>
        </div>
        <div class="person-row">
          <span class="avatar">李</span><span class="person-name">李娜</span><span class="person-dept">何店供电所</span>
          <span class="status"><span class="dot"></span>未读</span>
        </div>
        <div class="person-row">
          <span class="avatar">王</span><span class="person-name">王强</span><span class="person-dept">三里岗供电所</span>
          <span class="status"><span class="dot"></span>未读</span>
        </div>
      </div>
      <div class="nd-actions">
        <button class="btn btn-primary" type="button">${ic('bell')} 催办未回执 3 人</button>
        <button class="btn btn-secondary" type="button">查看回执附件</button>
        <button class="btn btn-ghost" type="button">再发一条</button>
      </div>
      <div class="nd-foot">${ic('lock')} 催办会通过秘书私聊发给本人，同一任务同一人一天只提醒一次。</div>
    </div>
  </div>
</div>`
}

function composePanel() {
  return `<div class="notice-panel hide" data-panel="compose">
  <div class="notice-head">
    <div>
      <a class="back-link" href="03-secretary-notice.html?view=inbox">${ic('chev-l')} 通知</a>
      <h1>写通知 / 下发任务</h1>
      <p class="page-sub">先出确认单，确认后才发送。对象、标题、截止和回执要求都可以改。</p>
    </div>
    <span class="tag line">草稿</span>
  </div>
  <div class="compose-wrap">
    <div class="compose-grid">
      <div class="compose-form">
        <div class="form-grid">
          <div class="field span-2">
            <span class="label">对象</span>
            <div>
              <span class="recipient-chip">各供电所（10 人）<span class="x">${ic('x')}</span></span>
            </div>
            <span class="help">已按组织范围解析：10 个供电所，各 1 名负责人。<a href="#" style="color:var(--primary);font-weight:600">换个范围</a></span>
          </div>
          <div class="field span-2">
            <span class="label">标题</span>
            <input class="input" value="三季度预算执行情况报送" aria-label="标题">
          </div>
          <div class="field span-2">
            <span class="label">内容</span>
            <textarea class="textarea" rows="3" aria-label="内容">请各供电所在明天 17:00 前，报送 2026 年三季度预算执行情况（含附件），并在秘书里点「回执」。</textarea>
          </div>
          <div class="field">
            <span class="label">截止时间</span>
            <input class="input num" value="2026-12-25 17:00" aria-label="截止时间">
          </div>
          <div class="field">
            <span class="label">提醒</span>
            <input class="input" value="到期前 2 小时" aria-label="提醒">
          </div>
          <div class="field span-2">
            <div class="toggle-row">
              <div><span>需要回执</span><span class="sub">收件人要在秘书里点「回执」，你才能看到进度</span></div>
              <span class="switch" aria-hidden="true"></span>
            </div>
          </div>
          <div class="field span-2">
            <span class="label">附件 <span class="opt">可选</span></span>
            <div><span class="attach-chip">${ic('file')} 三季度口径表.xlsx<span class="x">${ic('x')}</span></span></div>
          </div>
        </div>
      </div>
      <aside class="compose-side">
        <h4 style="font-size:16px;font-weight:600;margin-bottom:4px">发送前确认</h4>
        <p class="help" style="margin-bottom:8px">确认前不会发给任何人。</p>
        <div class="summary-list">
          <div class="summary-row"><span class="k">类型</span><span class="v">通知</span></div>
          <div class="summary-row"><span class="k">对象</span><span class="v">各供电所<small>10 人 · 已解析</small></span></div>
          <div class="summary-row"><span class="k">截止</span><span class="v num">2026-12-25 17:00</span></div>
          <div class="summary-row"><span class="k">回执</span><span class="v">需要</span></div>
          <div class="summary-row"><span class="k">提醒</span><span class="v">到期前 2 小时<small>再提醒 1 次，不会半夜发</small></span></div>
          <div class="summary-row"><span class="k">送达</span><span class="v">秘书私聊 + 通知页 + 待办</span></div>
        </div>
        <div class="callout pine" style="margin:10px 0 12px">${ic('info')} 发出后可在「我发出的」查看已读、回执，并催办未回执的人。</div>
        <div class="cc-actions">
          <a class="btn btn-secondary" href="03-secretary-notice.html?view=inbox">取消</a>
          <button class="btn btn-primary" type="button">确认发送</button>
        </div>
      </aside>
    </div>
  </div>
</div>`
}

const body = `<div class="secretary">
  <div class="secretary-head">
    <span class="secretary-title">我的秘书</span>
    ${secretaryTabs('notice')}
  </div>
  ${inboxPanel()}
  ${sentPanel()}
  ${composePanel()}
</div>`

export default { file: '03-secretary-notice.html', title: '我的秘书 · 通知', html: focusShell({ title: '我的秘书 · 通知', active: 'secretary', body }) }
