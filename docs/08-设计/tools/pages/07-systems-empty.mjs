import { consoleShell, ic } from '../layout.mjs'

const body = `<div class="console-page systems-page">
  <div class="page-head">
    <div>
      <h1>业务系统</h1>
      <p class="page-sub">接入你的业务系统和数据，秘书才能按你单位的规则查数、办事。</p>
    </div>
    <div class="page-actions">
      <a class="btn btn-secondary" href="#">${ic('download')} 下载接入包模板</a>
      <a class="btn btn-primary" href="09-onboarding.html">${ic('plus')} 接入新系统</a>
    </div>
  </div>

  <div class="sheet sys-empty">
    <div class="empty">
      <div class="empty-mark">${ic('db')}</div>
      <h3>还没有接入业务系统</h3>
      <p>上传一份《接入包》，平台会先扫描、测试连通、读出接口和表，确认后才接入。扫描和接入都不会改动业务数据。</p>
      <div class="empty-actions">
        <a class="btn btn-primary" href="09-onboarding.html">${ic('upload')} 接入新系统</a>
        <a class="btn btn-secondary" href="#">看看接入包模板</a>
      </div>
    </div>
    <div class="flow-hint">
      <span><span class="n">1</span> 准备接入包</span>${ic('chev-r')}
      <span><span class="n">2</span> 上传并扫描</span>${ic('chev-r')}
      <span><span class="n">3</span> 核对并确认</span>${ic('chev-r')}
      <span><span class="n">4</span> 开始查数和办事</span>
    </div>
  </div>

  <div class="callout pine mt-5">
    ${ic('info')}
    <div>一份 <b class="mono">接入包.yaml</b>，可附口径表、流程文档或打成一个 zip。凭证只写引用名（如 <span class="mono">SUZHOU_DB_RO</span>），真实账号密码在接入时加密保存、不回显。</div>
  </div>
</div>`

export default { file: '07-systems-empty.html', title: '业务系统 · 空状态', html: consoleShell({ title: '业务系统 · 空状态', sideActive: 'systems', body }) }
