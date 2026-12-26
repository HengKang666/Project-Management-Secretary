import { consoleShell, ic } from '../layout.mjs'

const formPanel = `<div data-panel="form">
  <div class="pkg-grid">
    <div class="stack">
      <section class="sheet">
        <div class="detail-section">
          <div class="section-head">
            <div>
              <div class="section-title">连接</div>
              <div class="section-sub">凭证只保存加密引用，页面不回显真实值。</div>
            </div>
            <span class="tag green">2 / 2 已测试通过</span>
          </div>
          <div class="conn-card">
            <div class="conn-head">
              <span class="conn-ic">${ic('db')}</span>
              <span class="conn-name">API</span>
              <span class="conn-key">api</span>
              <span class="status green"><span class="dot"></span>已连通 · 218 ms</span>
            </div>
            <div class="conn-grid">
              <div class="field"><span class="label">地址 base_url</span><input class="input" value="http://127.0.0.1:11999/power" readonly></div>
              <div class="field"><span class="label">认证方式</span><input class="input" value="用户单点登录 · suizhou" readonly></div>
            </div>
          </div>
          <div class="conn-card">
            <div class="conn-head">
              <span class="conn-ic">${ic('db')}</span>
              <span class="conn-name">MySQL 只读</span>
              <span class="conn-key">db</span>
              <span class="status green"><span class="dot"></span>已连通 · 96 ms</span>
            </div>
            <div class="conn-grid">
              <div class="field"><span class="label">库名</span><input class="input" value="dlj_data" readonly></div>
              <div class="field"><span class="label">只读</span><input class="input" value="是（不提供写连接）" readonly></div>
              <div class="field"><span class="label">凭证引用 credential_ref</span><input class="input mono" value="SUZHOU_DB_RO" readonly></div>
              <div class="field"><span class="label">凭证</span><div class="cred-row">${ic('lock')} 已保存 · 不回显<span class="btn-link">替换</span></div></div>
            </div>
          </div>
        </div>
      </section>

      <section class="sheet">
        <div class="detail-section">
          <div class="section-head" style="margin-bottom:6px">
            <div>
              <div class="section-title">接口</div>
              <div class="section-sub">写接口单独标出风险级别和是否需要本人确认。</div>
            </div>
            <a class="btn-link" href="#">+ 新增接口</a>
          </div>
          <table class="table">
            <thead>
              <tr><th>接口</th><th>路径</th><th>类型</th><th>风险与确认</th></tr>
            </thead>
            <tbody>
              <tr>
                <td><div class="t-main">查询工单</div><div class="t-sub mono">workorder.get</div></td>
                <td class="mono" style="font-size:13px">POST /power/workOrder/get</td>
                <td><span class="tag line">读</span></td>
                <td><span class="t-sub">—</span></td>
              </tr>
              <tr>
                <td><div class="t-main">修改工单</div><div class="t-sub mono">workorder.update</div></td>
                <td class="mono" style="font-size:13px">POST /power/workOrder/update</td>
                <td><span class="tag line">写</span></td>
                <td><span class="tag amber">L2 · 需确认</span></td>
              </tr>
            </tbody>
          </table>
          <div class="row-flex" style="margin-top:10px">
            <a class="btn-link" href="#">查看全部 4 个接口 ${ic('chev-r', 'sm')}</a>
          </div>
        </div>
      </section>
    </div>

    <aside class="stack">
      <section class="side-card" style="background:#fff">
        <h4>保存与版本</h4>
        <div class="summary-list">
          <div class="summary-row"><span class="k">当前版本</span><span class="v"><span class="mono">v1.2</span> 草稿<small>上一版 v1.1 · 12-23 18:10</small></span></div>
          <div class="summary-row"><span class="k">校验</span><span class="v">通过，带 1 条提醒<small>5 项通过 · 1 项提醒</small></span></div>
        </div>
        <div class="v-ok">${ic('check-circle')} 包结构、引用、接口与事项定义完整</div>
        <div class="v-warn">${ic('alert')} close_time 缺中文名，问数时会显示字段名</div>
        <div class="callout pine" style="margin:10px 0 12px">${ic('info')} 保存生成 v1.2；重新扫描只更新草案，不会影响正在用的版本。</div>
        <div class="cc-actions">
          <button class="btn btn-secondary" type="button">取消修改</button>
          <button class="btn btn-primary" type="button">保存为新版本</button>
        </div>
      </section>
      <section class="side-card">
        <h4>包内内容</h4>
        <div class="pkg-stats">
          <div><div class="k">接口</div><div class="v">4</div></div>
          <div><div class="k">数据表</div><div class="v">3</div></div>
          <div><div class="k">指标</div><div class="v">6</div></div>
          <div><div class="k">事项</div><div class="v">2</div></div>
          <div><div class="k">权限</div><div class="v">2</div></div>
          <div><div class="k">验收问题</div><div class="v">8</div></div>
        </div>
        <a class="btn-link" href="10-package-edit.html?view=yaml">切到 YAML 文本 ${ic('chev-r', 'sm')}</a>
      </section>
    </aside>
  </div>
</div>`

const yamlPanel = `<div class="hide" data-panel="yaml">
  <div class="pkg-grid">
    <section class="sheet">
      <div class="detail-section" style="padding:16px 20px">
        <div class="row-flex" style="justify-content:space-between;margin-bottom:10px">
          <div class="section-title">接入包.yaml</div>
          <span class="tag line">只读预览 · 改动后用表单保存</span>
        </div>
        <div class="yaml">
<div><span class="yk">package_version</span>: <span class="yv">1</span></div>
<div><span class="yk">system</span>:</div>
<div>  <span class="yk">code</span>: suizhou</div>
<div>  <span class="yk">name</span>: 随州供电业务系统</div>
<div>  <span class="yk">owner</span>: 王建国</div>
<div><span class="yk">connections</span>:</div>
<div>  - <span class="yk">key</span>: api</div>
<div>    <span class="yk">type</span>: http</div>
<div>    <span class="yk">base_url</span>: http://127.0.0.1:11999/power</div>
<div>    <span class="yk">auth</span>: { mode: user_sso, provider: suizhou }</div>
<div>  - <span class="yk">key</span>: db</div>
<div>    <span class="yk">type</span>: mysql</div>
<div>    <span class="yk">database</span>: dlj_data</div>
<div>    <span class="yk">readonly</span>: true</div>
<div>    <span class="yk">credential_ref</span>: SUZHOU_DB_RO</div>
<div><span class="yk">apis</span>:</div>
<div>  - <span class="yk">key</span>: workorder.get</div>
<div>    <span class="yk">method</span>: POST · <span class="yk">path</span>: /power/workOrder/get</div>
<div>    <span class="yk">mode</span>: read</div>
<div>  - <span class="yk">key</span>: workorder.update</div>
<div>    <span class="yk">method</span>: POST · <span class="yk">path</span>: /power/workOrder/update</div>
<div>    <span class="yk">mode</span>: write · <span class="yk">risk</span>: L2 · <span class="yk">confirm</span>: true</div>
<div><span class="yk">metrics</span>:</div>
<div>  - { <span class="yk">code</span>: wo_count, <span class="yk">name</span>: 工单数, <span class="yk">formula</span>: count(id) }</div>
<div><span class="yk">cases</span>:</div>
<div>  - { <span class="yk">code</span>: workorder.update, <span class="yk">name</span>: 工单状态变更, <span class="yk">write</span>: workorder.update }</div>
        </div>
        <p class="help mt-3">YAML 里凭证仍只写引用名 <span class="mono">SUZHOU_DB_RO</span>；真实账号密码只保存在平台加密存储里。</p>
      </div>
    </section>
    <aside class="stack">
      <section class="side-card" style="background:#fff">
        <h4>文本编辑提示</h4>
        <div class="v-ok">${ic('check-circle')} 保存前会先校验：必填项、引用是否存在、接口路径是否重复</div>
        <div class="v-warn">${ic('alert')} YAML 适合高级用户；日常改口径、事项建议回表单</div>
        <p class="help mt-3">保存后生成 v1.2，旧版本可回看与回滚。</p>
        <div class="cc-actions" style="margin-top:14px">
          <button class="btn btn-secondary" type="button">取消</button>
          <button class="btn btn-primary" type="button">保存为新版本</button>
        </div>
      </section>
    </aside>
  </div>
</div>`

const body = `<div class="console-page wizard-page">
  <a class="back-link" href="08-systems-list.html">${ic('chev-l')} 业务系统</a>
  <div class="page-head">
    <div>
      <h1>编辑接入包</h1>
      <p class="page-sub">随州供电业务系统 · suizhou · 当前版本 v1.2（草稿）</p>
    </div>
    <div class="page-actions">
      <button class="btn btn-secondary" type="button">${ic('refresh')} 重新扫描</button>
      <button class="btn btn-primary" type="button">保存为新版本</button>
    </div>
  </div>

  <div class="pkg-tabs" data-tabs>
    <a class="pkg-tab active" href="10-package-edit.html?view=form" data-tab="form">连接</a>
    <a class="pkg-tab" href="#">接口</a>
    <a class="pkg-tab" href="#">数据表</a>
    <a class="pkg-tab" href="#">指标口径</a>
    <a class="pkg-tab" href="#">事项</a>
    <a class="pkg-tab" href="#">权限</a>
    <a class="pkg-tab" href="10-package-edit.html?view=yaml" data-tab="yaml">YAML 文本</a>
  </div>
  ${formPanel}
  ${yamlPanel}
</div>`

export default { file: '10-package-edit.html', title: '编辑接入包', html: consoleShell({ title: '编辑接入包', sideActive: 'systems', body }) }
