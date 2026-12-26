import { consoleShell, ic } from '../layout.mjs'

const rows = [
  ['工单数', 'wo_count', 'count(id)', '随州供电业务系统', 'v2026.1', '生效', true],
  ['待处理工单数', 'wo_pending', 'count(id) where status = 待处理', '随州供电业务系统', 'v2026.1', '生效'],
  ['按时办结率', 'wo_on_time', '按时办结数 / 办结数', '随州供电业务系统', 'v2026.1', '生效'],
  ['超期工单数', 'wo_overdue', 'count(id) where 已超期', '随州供电业务系统', 'v2026.0', '草稿'],
  ['平均处理时长', 'wo_avg_hours', 'avg(处理时长)', '随州供电业务系统', 'v2026.1', '生效'],
  ['预算执行率', 'budget_rate', '已执行金额 / 预算金额', '营销日报文件库（样例）', 'v1.0', '生效'],
]

const body = `<div class="console-page">
  <div class="page-head">
    <div>
      <h1>指标口径</h1>
      <p class="page-sub">随州供电业务系统 · 6 个指标 · 口径版本 v2026.1。秘书回答时会标注口径与来源系统。</p>
    </div>
    <div class="page-actions">
      <button class="btn btn-secondary" type="button">${ic('refresh')} 从接入包扫描</button>
      <button class="btn btn-primary" type="button">${ic('plus')} 新建指标</button>
    </div>
  </div>

  <div class="filter-bar">
    <input class="input" placeholder="搜指标名、编码或口径" aria-label="搜索指标">
    <select class="select" aria-label="来源系统"><option>全部系统</option><option>随州供电业务系统</option><option>营销日报文件库（样例）</option></select>
    <select class="select" aria-label="状态"><option>全部状态</option><option>生效</option><option>草稿</option></select>
    <span class="spacer"></span>
    <button class="btn btn-secondary btn-sm" type="button">${ic('filter')} 筛选</button>
  </div>

  <div class="detail-grid">
    <section class="sheet">
      <table class="table compact">
        <thead>
          <tr><th>指标</th><th>口径</th><th>版本</th><th>状态</th><th style="text-align:right">操作</th></tr>
        </thead>
        <tbody>
          ${rows
            .map(
              ([name, code, formula, system, version, status, active]) => `<tr${active ? ' class="selected"' : ''}>
            <td><div class="t-main">${name}</div><div class="t-sub"><span class="mono">${code}</span> · ${system}</div></td>
            <td class="mono" style="font-size:13px;white-space:nowrap">${formula}</td>
            <td class="tnum">${version}</td>
            <td><span class="status ${status === '生效' ? 'green' : 'amber'}"><span class="dot"></span>${status}</span></td>
            <td><div class="t-actions" style="justify-content:flex-end;flex-wrap:nowrap"><a href="#">编辑</a><a href="#">版本</a></div></td>
          </tr>`
            )
            .join('\n          ')}
        </tbody>
      </table>
      <div class="ledger-foot">
        <span>口径改完先存草稿；发布后才用于问数。</span>
        <a class="btn-link" href="#">查看全部版本 ${ic('chev-r', 'sm')}</a>
      </div>
    </section>

    <aside class="stack">
      <section class="sheet">
        <div class="detail-section">
          <div class="row-flex" style="justify-content:space-between">
            <h3 style="margin:0">口径详情</h3>
            <span class="tag green">${ic('check')} 生效</span>
          </div>
          <dl class="kv mt-4" style="grid-template-columns:78px minmax(0,1fr)">
            <dt>指标</dt><dd>工单数</dd>
            <dt>编码</dt><dd class="mono">wo_count</dd>
            <dt>公式</dt><dd class="mono" style="font-size:13.5px">count(id)</dd>
            <dt>数据表</dt><dd class="mono" style="font-size:13.5px">t_power_ai_work_order</dd>
            <dt>维度</dt><dd>站所、时间</dd>
            <dt>单位</dt><dd>个</dd>
            <dt>同义词</dt><dd>工单数量、报修工单</dd>
            <dt>来源</dt><dd>随州供电业务系统</dd>
          </dl>
          <div class="callout pine mt-4">${ic('info')} 口径与源表一致；回答时展示口径编码、版本 v2026.1 和数据时间。</div>
          <div class="cc-actions mt-4">
            <button class="btn btn-secondary" type="button">查看验收问题</button>
            <button class="btn btn-primary" type="button">编辑口径</button>
          </div>
        </div>
      </section>

      <section class="sheet">
        <div class="detail-section">
          <h3>版本历史</h3>
          <div class="related-row"><span class="k mono">v2026.1</span><span class="v">当前生效</span><span class="row-side">12-23 18:10</span></div>
          <div class="related-row"><span class="k mono">v2026.0</span><span class="v">已归档</span><span class="row-side">11-10 09:30</span></div>
          <div class="related-row"><span class="k mono">v2025.3</span><span class="v">已归档</span><span class="row-side">09-02 14:05</span></div>
        </div>
      </section>
    </aside>
  </div>
</div>`

export default { file: '13-admin-metrics.html', title: '工作台 · 指标口径', html: consoleShell({ title: '工作台 · 指标口径', sideActive: 'metrics', body }) }
