import { consoleShell, ic } from '../layout.mjs'

function steps(active) {
  const items = ['上传接入包', '扫描并确认', '完成']
  return `<div class="steps">
    ${items
      .map((label, i) => {
        const n = i + 1
        const cls = n < active ? 'done' : n === active ? 'active' : ''
        const mark = n < active ? ic('check') : String(n)
        return `<div class="step-item ${cls}"><span class="step-num">${mark}</span><span>${label}</span></div>${i < items.length - 1 ? '<span class="step-line"></span>' : ''}`
      })
      .join('')}
  </div>`
}

const back = `<a class="back-link" href="08-systems-list.html">${ic('chev-l')} 业务系统</a>`

const uploadPanel = `<div class="wizard-panel" data-panel="upload">
  ${steps(1)}
  <div class="wizard-grid">
    <section class="sheet">
      <div class="detail-section" style="padding:22px 24px">
        <div class="drop">
          <div class="drop-ic">${ic('upload')}</div>
          <h3>把接入包拖到这里</h3>
          <p>或点击选择文件。支持 .yaml / .yml / .zip，可同时附口径表、流程文档。</p>
        </div>
        <div class="file-row">
          <span class="file-ic">${ic('file')}</span>
          <div class="file-body">
            <div class="file-name">接入包.yaml</div>
            <div class="file-meta">48 KB · 已解析 · package_version 1 · 系统 随州供电业务系统（suizhou）</div>
          </div>
          <span class="tag green">${ic('check')} 通过</span>
        </div>
        <div class="file-row">
          <span class="file-ic sheet">${ic('table')}</span>
          <div class="file-body">
            <div class="file-name">三季度口径表.xlsx</div>
            <div class="file-meta">附件 · 12 KB · 将随接入包一起保存</div>
          </div>
          <span class="tag line">附件</span>
        </div>
        <div class="upload-actions">
          <a class="btn btn-primary" href="09-onboarding.html?view=scan">${ic('search')} 开始扫描</a>
          <button class="btn btn-secondary" type="button">再选一个文件</button>
          <span class="help" style="margin-left:auto">扫描只读，不会改业务数据</span>
        </div>
        <div class="upload-note">
          <span>${ic('check')} 文件格式校验通过</span>
          <span>${ic('check')} 识别到 1 个系统、5 个接口</span>
          <span>${ic('lock')} 包里不含真实凭证</span>
        </div>
      </div>
    </section>
    <aside>
      <div class="side-card">
        <h4>接入包里有什么</h4>
        <ul class="checklist" style="list-style:none;padding:0;margin:0">
          <li>${ic('check')} 系统信息：名称、编码、负责人</li>
          <li>${ic('check')} 连接：API、数据库或文件</li>
          <li>${ic('check')} 接口、表与字段</li>
          <li>${ic('check')} 指标口径与事项定义</li>
          <li>${ic('check')} 权限与验收问题</li>
        </ul>
        <p class="help mt-4">不确定怎么填？<a href="#" style="color:var(--primary);font-weight:600">下载接入包模板</a>，按示例改。</p>
      </div>
      <div class="side-card">
        <h4>凭证怎么填</h4>
        <p class="help" style="line-height:1.7">接入包里只写引用名，例如 <span class="mono">SUZHOU_DB_RO</span>。真实的数据库账号密码在下一步填写，平台加密保存、不回显、不进日志。</p>
      </div>
    </aside>
  </div>
</div>`

const scanPanel = `<div class="wizard-panel hide" data-panel="scan">
  ${steps(2)}
  <div class="wizard-grid">
    <section class="sheet">
      <div class="detail-section" style="padding:22px 24px">
        <div class="row-flex" style="justify-content:space-between;align-items:flex-start;margin-bottom:2px">
          <div>
            <div class="section-title">扫描结果</div>
            <div class="help">接入包.yaml · 随州供电业务系统（suizhou）· 负责人 王建国</div>
          </div>
          <span class="tag green">${ic('check')} 校验通过</span>
        </div>
        <div class="scan-stats">
          <div><div class="k">接口</div><div class="v">4</div></div>
          <div><div class="k">数据表</div><div class="v">3</div></div>
          <div><div class="k">字段</div><div class="v">42</div></div>
          <div><div class="k">指标</div><div class="v">6</div></div>
          <div><div class="k">事项</div><div class="v">2</div></div>
          <div><div class="k">验收问题</div><div class="v">8</div></div>
        </div>

        <div class="scan-section">
          <h4>连通结果 <span class="tag green">2 / 2 通过</span></h4>
          <div class="check-row">
            <span class="cr-ic">${ic('check')}</span>
            <div class="cr-main">
              <div class="cr-title">API · 随州供电业务系统</div>
              <div class="cr-sub">POST /power/workOrder/get 响应 218 ms · 4 个接口可读</div>
            </div>
            <span class="tag green">通过</span>
          </div>
          <div class="check-row">
            <span class="cr-ic">${ic('check')}</span>
            <div class="cr-main">
              <div class="cr-title">MySQL 只读 · dlj_data</div>
              <div class="cr-sub">响应 96 ms · 读到 3 张表、42 个字段</div>
            </div>
            <span class="tag green">通过</span>
          </div>
        </div>

        <div class="scan-section">
          <h4>识别到的内容 <span class="tag line">草案，可改</span></h4>
          <table class="table" style="border:1px solid var(--line);border-radius:10px;overflow:hidden">
            <thead>
              <tr><th>指标</th><th>口径</th><th>维度</th></tr>
            </thead>
            <tbody>
              <tr><td><span class="t-main">工单数</span> <span class="t-sub mono">wo_count</span></td><td class="mono" style="font-size:13px">count(id)</td><td>站所、时间</td></tr>
              <tr><td><span class="t-main">待处理工单数</span> <span class="t-sub mono">wo_pending</span></td><td class="mono" style="font-size:13px">count(id) where status = 待处理</td><td>站所</td></tr>
              <tr><td><span class="t-main">按时办结率</span> <span class="t-sub mono">wo_on_time</span></td><td class="mono" style="font-size:13px">按时办结 / 办结</td><td>站所、月份</td></tr>
            </tbody>
          </table>
          <div class="check-row" style="border-top:0;padding-top:10px">
            <span class="cr-ic">${ic('task')}</span>
            <div class="cr-main">
              <div class="cr-title">事项 · 工单状态变更</div>
              <div class="cr-sub">触发说法 3 条 · 读 workorder.get · 写 workorder.update（L2，需确认）· 确认单已生成</div>
            </div>
            <span class="tag line">草案</span>
          </div>
          <div class="row-flex" style="margin-top:2px">
            <a class="btn-link" href="#">查看全部 6 个指标</a>
            <a class="btn-link" href="#">查看 2 个事项</a>
            <a class="btn-link" href="#">查看 8 个验收问题</a>
          </div>
        </div>

        <div class="scan-section">
          <h4>待补全 <span class="tag amber">2 项</span></h4>
          <div class="issue-list">
            <div class="issue">${ic('alert')}<div><b>凭证 <span class="mono">SUZHOU_DB_RO</span> 未填写</b>：数据库连接要等填完凭证才能测试查询。<span class="muted">必填</span></div><a class="btn-link" href="10-package-edit.html">去填写</a></div>
            <div class="issue">${ic('info')}<div><b>字段 <span class="mono">close_time</span> 缺中文名</b>：不影响接入，问数时可能看不懂。<span class="muted">可选</span></div><a class="btn-link" href="10-package-edit.html">去补</a></div>
          </div>
        </div>
      </div>
    </section>

    <aside>
      <div class="side-card">
        <div class="row-flex" style="justify-content:space-between">
          <h4 style="margin:0">接入包</h4>
          <span class="tag line">v1</span>
        </div>
        <div class="file-row" style="padding:8px 10px;margin-top:8px">
          <span class="file-ic">${ic('file')}</span>
          <div class="file-body"><div class="file-name" style="font-size:14px">接入包.yaml</div><div class="file-meta">48 KB · 已校验</div></div>
        </div>
        <div class="file-row" style="padding:8px 10px">
          <span class="file-ic sheet">${ic('table')}</span>
          <div class="file-body"><div class="file-name" style="font-size:14px">三季度口径表.xlsx</div><div class="file-meta">12 KB · 附件</div></div>
        </div>
        <div class="mt-4">
          <a class="btn btn-primary" style="width:100%" href="08-systems-list.html">确认接入</a>
          <a class="btn btn-secondary" style="width:100%;margin-top:8px" href="09-onboarding.html?view=scan">${ic('refresh')} 重新扫描</a>
        </div>
        <p class="help mt-3">确认后会创建业务系统、数据集、指标与事项；不会修改业务数据。</p>
      </div>
      <div class="side-card">
        <h4>扫描后你还可以改</h4>
        <ul class="checklist" style="list-style:none;padding:0;margin:0">
          <li>${ic('check')} 指标口径与中文名</li>
          <li>${ic('check')} 事项的触发说法、槽位与确认单</li>
          <li>${ic('check')} 权限范围与验收问题</li>
        </ul>
        <p class="help mt-3">在「编辑接入包」里改，保存为新版本，旧版本仍可回看。</p>
      </div>
    </aside>
  </div>
</div>`

const body = `<div class="console-page wizard-page">
  ${back}
  <div class="page-head">
    <div>
      <h1>接入新系统</h1>
      <p class="page-sub">上传一份接入包，平台会先扫描；扫描只读，不会改业务数据。</p>
    </div>
  </div>
  ${uploadPanel}
  ${scanPanel}
</div>`

export default { file: '09-onboarding.html', title: '接入新系统向导', html: consoleShell({ title: '接入新系统向导', sideActive: 'systems', body }) }
