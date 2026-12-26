import { consoleShell, ic } from '../layout.mjs'

const rows = [
  ['今天 09:41', '王建国', '工单状态变更', '<span class="mono">20261224001</span>', `<span class="row-diff">待处理 ${ic('arrow-r')} <span class="to">已处理</span></span>`, '成功', '我的秘书 · 确认单'],
  ['今天 09:39', '王建国', '发送通知', '三季度预算执行情况报送', '10 个供电所', '成功', '通知页'],
  ['今天 09:12', '王建国', '重新扫描接入包', '随州供电业务系统 v1.2', '接口 4 · 表 3', '成功', '业务系统'],
  ['昨天 18:40', '张伟', '回执', '三季度预算执行情况', '附件 1 个', '成功', '通知'],
  ['昨天 17:20', '王建国', '发送通知', '三季度预算执行情况报送', '10 个供电所', '成功', '我的秘书'],
  ['昨天 10:05', '李娜', '确认回执', '12 月工单流转核对', '4 人', '成功', '通知'],
]

const body = `<div class="console-page">
  <div class="page-head">
    <div>
      <h1>审计</h1>
      <p class="page-sub">写操作、确认和配置变更都有记录，可按人、按对象回查。</p>
    </div>
    <div class="page-actions">
      <button class="btn btn-secondary btn-sm" type="button">${ic('download')} 导出 CSV</button>
    </div>
  </div>

  <div class="filter-bar">
    <input class="input" placeholder="搜对象、运行号或操作人" aria-label="搜索审计">
    <select class="select" aria-label="动作"><option>全部动作</option><option>工单状态变更</option><option>发送通知</option><option>重新扫描</option></select>
    <select class="select" aria-label="结果"><option>全部结果</option><option>成功</option><option>失败</option></select>
    <select class="select" aria-label="时间"><option>近 7 天</option><option>今天</option><option>近 30 天</option></select>
    <span class="spacer"></span>
    <button class="btn btn-secondary btn-sm" type="button">${ic('filter')} 筛选</button>
  </div>

  <section class="sheet">
    <table class="table">
      <thead>
        <tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>改前 / 改后</th><th>结果</th><th>来源</th><th style="text-align:right">查看</th></tr>
      </thead>
      <tbody>
        ${rows
          .map(
            ([time, who, action, obj, diff, result, from]) => `<tr>
          <td class="tnum">${time}</td>
          <td>${who}</td>
          <td><span class="t-main">${action}</span></td>
          <td>${obj}</td>
          <td>${diff}</td>
          <td><span class="status green"><span class="dot"></span>${result}</span></td>
          <td><span class="t-sub">${from}</span></td>
          <td style="text-align:right"><a class="btn-link" href="12-admin-audit.html?view=detail">详情</a></td>
        </tr>`
          )
          .join('\n        ')}
      </tbody>
    </table>
    <div class="ledger-foot">
      <span>共 48 条 · 只显示近 7 天</span>
      <a class="btn-link" href="#">加载更多 ${ic('chev-d', 'sm')}</a>
    </div>
  </section>
</div>

<div class="drawer-root hide" data-drawer>
  <div class="scrim" data-close></div>
  <aside class="drawer" role="dialog" aria-label="审计详情">
    <div class="drawer-head">
      <h3>审计详情</h3>
      <span class="tag green">成功</span>
      <button class="icon-btn sm" type="button" data-close aria-label="关闭">${ic('x')}</button>
    </div>
    <div class="drawer-body">
      <div class="row-flex" style="margin-bottom:14px">
        <span class="row-ico">${ic('task')}</span>
        <div>
          <div class="row-title">工单状态变更</div>
          <div class="row-sub mono">运行号 AR-20261224-0041</div>
        </div>
      </div>
      <dl class="kv">
        <dt>时间</dt><dd class="mono">2026-12-24 09:41:08</dd>
        <dt>操作人</dt><dd>王建国（本人确认）</dd>
        <dt>来源</dt><dd>我的秘书 · 确认单 C-20261224-0031</dd>
        <dt>业务系统</dt><dd>随州供电业务系统</dd>
        <dt>对象</dt><dd class="mono">工单 20261224001</dd>
        <dt>结果</dt><dd>成功 · 回读状态 = 已处理</dd>
      </dl>

      <div class="dr-section">
        <h4>改前 → 改后</h4>
        <div class="dr-diff">
          <span>状态 待处理</span>${ic('arrow-r')}<span class="to">已处理</span>
          <span class="muted" style="margin-left:auto;font-size:13px">原因：现场已消缺</span>
        </div>
      </div>

      <div class="dr-section">
        <h4>依据与配置</h4>
        <div class="dr-code">配置版本 v1.2 · 事项 workorder.update<br>知识库《工单流转管理规定（2026 版）》第 3 条</div>
      </div>

      <div class="dr-section">
        <h4>调用与幂等</h4>
        <div class="dr-code">POST /power/workOrder/update · 调用 1 次 · 幂等键 wu-20261224-0041<br>耗时 412 ms · 超时未重试</div>
      </div>

      <div class="dr-section">
        <h4>过程</h4>
        <div class="timeline">
          <div class="tl-item" style="padding-bottom:12px">
            <span class="tl-mark">${ic('check')}</span>
            <div class="tl-body"><div class="tl-top"><span class="tl-title" style="font-size:14px">生成确认单</span><span class="tl-time">09:40:52</span></div></div>
          </div>
          <div class="tl-item" style="padding-bottom:12px">
            <span class="tl-mark">${ic('check')}</span>
            <div class="tl-body"><div class="tl-top"><span class="tl-title" style="font-size:14px">王建国本人确认</span><span class="tl-time">09:41:02</span></div></div>
          </div>
          <div class="tl-item" style="padding-bottom:12px">
            <span class="tl-mark">${ic('check')}</span>
            <div class="tl-body"><div class="tl-top"><span class="tl-title" style="font-size:14px">调用 workOrder/update</span><span class="tl-time">09:41:04</span></div></div>
          </div>
          <div class="tl-item">
            <span class="tl-mark">${ic('check')}</span>
            <div class="tl-body"><div class="tl-top"><span class="tl-title" style="font-size:14px">回读成功并写回执</span><span class="tl-time">09:41:08</span></div></div>
          </div>
        </div>
      </div>
    </div>
    <div class="drawer-foot">
      <button class="btn btn-secondary" style="flex:1" type="button">查看原始事件</button>
      <button class="btn btn-primary" style="flex:1" type="button">复制运行号</button>
    </div>
  </aside>
</div>`

export default { file: '12-admin-audit.html', title: '工作台 · 审计', html: consoleShell({ title: '工作台 · 审计', sideActive: 'audit', body }) }
