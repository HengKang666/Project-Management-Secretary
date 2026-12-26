import { consoleShell, ic } from '../layout.mjs'

const body = `<div class="console-page">
  <div class="page-head">
    <div>
      <h1>运行概览</h1>
      <p class="page-sub">2026年12月24日 星期四 · 随州供电 · 以下数字为示例</p>
    </div>
    <div class="page-actions">
      <button class="btn btn-ghost btn-sm" type="button">${ic('refresh')} 刷新</button>
    </div>
  </div>

  <div class="stat-strip">
    <div class="stat-cell">
      <div class="lab">今日对话</div>
      <div class="val">128<small>条</small></div>
      <div class="sub">较昨日 +12 · 含协作</div>
    </div>
    <div class="stat-cell">
      <div class="lab">本周办理事项</div>
      <div class="val">14<small>件</small></div>
      <div class="sub">完成 11 · 进行中 3</div>
    </div>
    <div class="stat-cell">
      <div class="lab">待确认</div>
      <div class="val">2<small>件</small></div>
      <div class="sub">最晚 15 分钟内有效</div>
    </div>
    <div class="stat-cell">
      <div class="lab">写操作成功率</div>
      <div class="val">99.2<small>%</small></div>
      <div class="sub">本周 128 次 · 失败 1 次</div>
    </div>
  </div>

  <div class="dash-grid">
    <div class="stack">
      <section class="panel">
        <div class="panel-head">
          <h3>业务系统</h3>
          <a class="btn-link" href="08-systems-list.html">全部业务系统 ${ic('chev-r', 'sm')}</a>
        </div>
        <div class="panel-body panel-list">
          <div class="row">
            <span class="row-ico">${ic('db')}</span>
            <div class="row-body">
              <div class="row-title">随州供电业务系统</div>
              <div class="row-sub">API + MySQL 只读 · 指标 6 · 事项 2</div>
            </div>
            <div class="row-side">今天 09:12 扫描</div>
            <span class="status green"><span class="dot"></span>正常</span>
          </div>
          <div class="row">
            <span class="row-ico">${ic('folder')}</span>
            <div class="row-body">
              <div class="row-title">营销日报文件库 <span class="tag line" style="height:22px;margin-left:4px">样例</span></div>
              <div class="row-sub">文件 · 指标 3 · 每天 08:00 更新</div>
            </div>
            <div class="row-side">今天 08:00</div>
            <span class="status green"><span class="dot"></span>正常</span>
          </div>
          <div class="row">
            <span class="row-ico amber">${ic('db')}</span>
            <div class="row-body">
              <div class="row-title">财务预算系统</div>
              <div class="row-sub">API · 扫描到 34% · 待补凭证</div>
            </div>
            <div class="row-side">扫描中</div>
            <span class="status blue"><span class="dot"></span>扫描中</span>
          </div>
        </div>
      </section>

      <section class="panel">
        <div class="panel-head">
          <h3>最近写操作</h3>
          <a class="btn-link" href="12-admin-audit.html">审计 ${ic('chev-r', 'sm')}</a>
        </div>
        <div class="panel-body panel-list">
          <div class="row">
            <span class="row-ico">${ic('task')}</span>
            <div class="row-body">
              <div class="row-title">工单状态变更 <span class="tnum" style="font-weight:400;color:var(--ink-3)">20261224001</span></div>
              <div class="row-sub">王建国 · 待处理 → 已处理</div>
            </div>
            <div class="row-side mono">09:41</div>
            <span class="status green"><span class="dot"></span>成功</span>
          </div>
          <div class="row">
            <span class="row-ico">${ic('sendplane')}</span>
            <div class="row-body">
              <div class="row-title">发送通知 · 三季度预算执行情况报送</div>
              <div class="row-sub">王建国 · 发给 10 个供电所</div>
            </div>
            <div class="row-side mono">09:39</div>
            <span class="status green"><span class="dot"></span>成功</span>
          </div>
          <div class="row">
            <span class="row-ico">${ic('refresh')}</span>
            <div class="row-body">
              <div class="row-title">重新扫描 · 随州供电业务系统</div>
              <div class="row-sub">王建国 · v1.2</div>
            </div>
            <div class="row-side mono">09:12</div>
            <span class="status green"><span class="dot"></span>成功</span>
          </div>
        </div>
      </section>
    </div>

    <div class="stack">
      <section class="panel">
        <div class="panel-head">
          <h3>需要你处理</h3>
          <span class="tag amber">3 项</span>
        </div>
        <div class="panel-body">
          <div class="need-item">
            <span class="need-ico amber">${ic('alert')}</span>
            <div>
              <div class="t">补全财务预算系统的数据库凭证</div>
              <div class="s">扫描到 2 个接口；凭证缺失，再扫还需要它</div>
            </div>
            <a class="btn-link" href="10-package-edit.html">去补</a>
          </div>
          <div class="need-item">
            <span class="need-ico pine">${ic('task')}</span>
            <div>
              <div class="t">1 条配置待发布</div>
              <div class="s">指标口径 wo_pending · 草稿</div>
            </div>
            <a class="btn-link" href="10-package-edit.html">去发布</a>
          </div>
          <div class="need-item">
            <span class="need-ico amber">${ic('sendplane')}</span>
            <div>
              <div class="t">3 个供电所还没回执</div>
              <div class="s">三季度预算执行情况 · 明天 17:00 截止</div>
            </div>
            <a class="btn-link" href="03-secretary-notice.html?view=sent">去催办</a>
          </div>
        </div>
      </section>

      <section class="panel">
        <div class="panel-head">
          <h3>最近</h3>
        </div>
        <div class="panel-body panel-list">
          <div class="row">
            <span class="row-ico">${ic('check-circle')}</span>
            <div class="row-body">
              <div class="row-title">张伟已回执</div>
              <div class="row-sub">三季度预算执行情况 · 还差 3 人</div>
            </div>
            <div class="row-side">昨天</div>
          </div>
          <div class="row">
            <span class="row-ico">${ic('calendar')}</span>
            <div class="row-body">
              <div class="row-title">明天 09:00 周期任务</div>
              <div class="row-sub">工单流转月度核对 · 4 人</div>
            </div>
            <div class="row-side">提醒</div>
          </div>
        </div>
      </section>
    </div>
  </div>
</div>`

export default { file: '11-admin-dashboard.html', title: '工作台 · 运行概览', html: consoleShell({ title: '工作台 · 运行概览', sideActive: 'dashboard', body }) }
