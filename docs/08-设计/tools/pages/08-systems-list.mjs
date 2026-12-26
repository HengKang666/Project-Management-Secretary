import { consoleShell, ic } from '../layout.mjs'

const body = `<div class="console-page systems-page">
  <div class="page-head">
    <div>
      <h1>业务系统</h1>
      <p class="page-sub">2 个已接入 · 1 个扫描中。秘书回答时会标注来源系统。</p>
    </div>
    <div class="page-actions">
      <a class="btn btn-primary" href="09-onboarding.html">${ic('plus')} 接入新系统</a>
    </div>
  </div>

  <div class="stat-strip mb-5">
    <div class="stat-cell">
      <div class="lab">已接入系统</div>
      <div class="val">2</div>
      <div class="sub">随州供电业务系统 · 营销日报文件库（样例）</div>
    </div>
    <div class="stat-cell">
      <div class="lab">数据集 / 指标</div>
      <div class="val">4<small>/</small>9</div>
      <div class="sub">随州 3 / 6，样例 1 / 3</div>
    </div>
    <div class="stat-cell">
      <div class="lab">事项</div>
      <div class="val">2</div>
      <div class="sub">工单状态变更等</div>
    </div>
    <div class="stat-cell">
      <div class="lab">需要处理</div>
      <div class="val" style="color:var(--amber)">1</div>
      <div class="sub">财务预算系统正在扫描</div>
    </div>
  </div>

  <section class="sheet">
    <table class="table">
      <thead>
        <tr>
          <th>系统</th>
          <th>连接</th>
          <th>内容</th>
          <th>最近扫描</th>
          <th>状态</th>
          <th style="text-align:right">操作</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td>
            <div class="t-main">随州供电业务系统</div>
            <div class="t-sub mono">suizhou · 供电业务 · 负责人 王建国</div>
          </td>
          <td><span class="tag line">API</span> <span class="tag line">MySQL 只读</span></td>
          <td><div class="tnum">数据集 3 · 指标 6 · 事项 2</div></td>
          <td><div class="tnum">今天 09:12</div><div class="t-sub">v1.2 · 42 秒</div></td>
          <td><span class="status green"><span class="dot"></span>已接入</span></td>
          <td>
            <div class="t-actions" style="justify-content:flex-end">
              <a href="10-package-edit.html">编辑接入包</a>
              <a href="#">重新扫描</a>
              <a href="#">查看</a>
            </div>
          </td>
        </tr>
        <tr>
          <td>
            <div class="t-main">营销日报文件库 <span class="tag line" style="height:22px;margin-left:4px">样例</span></div>
            <div class="t-sub mono">demo_file · 文件 · 负责人 刘艳</div>
          </td>
          <td><span class="tag line">文件</span> <span class="tag line">每日 08:00</span></td>
          <td><div class="tnum">数据集 1 · 指标 3 · 事项 0</div></td>
          <td><div class="tnum">今天 08:00</div><div class="t-sub">v1.0 · 8 秒</div></td>
          <td><span class="status green"><span class="dot"></span>已接入</span></td>
          <td>
            <div class="t-actions" style="justify-content:flex-end">
              <a href="10-package-edit.html">编辑接入包</a>
              <a href="#">重新扫描</a>
              <a href="#">查看</a>
            </div>
          </td>
        </tr>
        <tr>
          <td>
            <div class="t-main">财务预算系统</div>
            <div class="t-sub mono">budget · API · 负责人 王建国</div>
          </td>
          <td><span class="tag line">API</span> <span class="tag line">扫描中</span></td>
          <td><div class="tnum" style="color:var(--ink-3)">读接口和结构…</div></td>
          <td>
            <div class="row-flex" style="gap:8px">
              <span class="progress" style="width:88px"><i style="width:34%"></i></span>
              <span class="tnum">34%</span>
            </div>
            <div class="t-sub">已运行 12 秒</div>
          </td>
          <td><span class="status blue"><span class="dot"></span>扫描中</span></td>
          <td>
            <div class="t-actions" style="justify-content:flex-end">
              <a href="#">查看扫描</a>
              <a href="#">取消</a>
            </div>
          </td>
        </tr>
      </tbody>
    </table>
    <div class="ledger-foot">
      <span>接入包版本与扫描记录都会保留，可回看。</span>
      <a class="btn-link" href="#">查看扫描记录 ${ic('chev-r', 'sm')}</a>
    </div>
  </section>

  <div class="callout pine mt-5">
    ${ic('info')}
    <div>重新扫描不会改已有数据与事项；只有点「确认接入」才会新增版本。指标与事项都挂在系统下，回答会标注来源系统。</div>
  </div>
</div>`

export default { file: '08-systems-list.html', title: '业务系统 · 列表', html: consoleShell({ title: '业务系统 · 列表', sideActive: 'systems', body }) }
