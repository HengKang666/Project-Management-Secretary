import { plainShell, ic } from '../layout.mjs'

const body = `<main class="page detail-page confirm-page">
  <div class="crumbs">
    <a href="01-home.html">首页</a>${ic('chev-r')}
    <a href="02-secretary-chat.html">我的秘书</a>${ic('chev-r')}
    <a href="05-task.html">事项</a>${ic('chev-r')}
    <span class="here">工单状态变更</span>
  </div>

  <div class="detail-head">
    <div>
      <div class="detail-kicker">
        <span class="id">确认单 C-20261224-0031</span>
        <span class="tag amber">待你确认</span>
        <span>事项 · 工单状态变更</span>
      </div>
      <h1>把工单 20261224001 改为「已处理」</h1>
      <div class="detail-meta">
        <span>发起人 <b>王建国</b></span>
        <span>来源 <b>我的秘书对话</b></span>
        <span>生成于 <b>今天 09:41</b></span>
      </div>
    </div>
    <div class="detail-actions">
      <a class="btn btn-ghost" href="02-secretary-chat.html">${ic('msg')} 回到对话</a>
    </div>
  </div>

  <div class="detail-grid">
    <section class="sheet">
      <div class="detail-section">
        <div class="confirm-bigdiff">
          <div class="diff-box"><span class="lab">当前状态 · 改前</span><span class="val">待处理</span></div>
          <span class="diff-arrow">${ic('arrow-r')}</span>
          <div class="diff-box to"><span class="lab">提交后 · 改后</span><span class="val">已处理</span></div>
        </div>

        <div class="kv-grid">
          <div class="kv-item"><div class="k">工单号</div><div class="v mono">20261224001</div></div>
          <div class="kv-item"><div class="k">原因</div><div class="v">现场已消缺</div></div>
          <div class="kv-item"><div class="k">执行系统</div><div class="v">随州供电业务系统</div></div>
          <div class="kv-item"><div class="k">执行接口</div><div class="v mono">workOrder/update</div></div>
          <div class="kv-item"><div class="k">风险级别</div><div class="v">L2 · 需本人确认</div></div>
          <div class="kv-item"><div class="k">影响范围</div><div class="v">这张工单从待办中移除，状态回读为「已处理」</div></div>
        </div>

        <div class="section-title-sm">依据 <span class="hint">命中 2 条，可点开核对原文</span></div>
        <div class="basis">
          <div class="basis-row">
            <b>《工单流转规定（2026）》第 3 条</b>：待处理工单在确认现场已消缺后，可由所属站所负责人改为已处理。
            <span class="src">知识库 · 工单流转管理规定（2026 版）· 第 3 条</span>
          </div>
          <div class="basis-row">
            <b>操作规范</b>：变更工单状态须本人确认，并留存改前改后与原因。
            <span class="src">规则 · workorder.update · 确认与审计规则</span>
          </div>
        </div>

        <div class="section-title-sm">工单详情 <span class="hint">今天 09:40 读取 · 1 次</span></div>
        <div class="facts-grid">
          <div><div class="k">工单标题</div><div class="v">10kV 两水线 03 号杆 缺相消缺</div></div>
          <div><div class="k">所属站所</div><div class="v">两水供电所</div></div>
          <div><div class="k">当前处理人</div><div class="v">张伟</div></div>
          <div><div class="k">创建时间</div><div class="v mono">2026-12-23 15:12</div></div>
          <div><div class="k">设备</div><div class="v">两水线 03 号杆</div></div>
          <div><div class="k">优先级</div><div class="v">高</div></div>
        </div>

        <div class="warn-line">${ic('alert')} 不可撤销：提交后业务系统没有撤回接口。只调用一次；若超时，只对账，不自动重试。</div>

        <div class="confirm-bar">
          <span class="note">${ic('lock')} 仅你本人可确认 · 09:56 前有效</span>
          <button class="btn btn-ghost" type="button">和秘书说说</button>
          <a class="btn btn-secondary" href="02-secretary-chat.html">先不了</a>
          <button class="btn btn-primary" type="button">确认提交</button>
        </div>
      </div>
    </section>

    <aside class="stack">
      <section class="sheet">
        <div class="detail-section">
          <h3>办理进度</h3>
          <div class="timeline">
            <div class="tl-item">
              <span class="tl-mark">${ic('check')}</span>
              <div class="tl-body"><div class="tl-top"><span class="tl-title">听懂：工单状态变更</span><span class="tl-time">09:40</span></div></div>
            </div>
            <div class="tl-item">
              <span class="tl-mark">${ic('check')}</span>
              <div class="tl-body"><div class="tl-top"><span class="tl-title">查身份与权限：可以修改</span><span class="tl-time">09:40</span></div></div>
            </div>
            <div class="tl-item">
              <span class="tl-mark">${ic('check')}</span>
              <div class="tl-body"><div class="tl-top"><span class="tl-title">查规则：命中 2 条</span><span class="tl-time">09:40</span></div></div>
            </div>
            <div class="tl-item">
              <span class="tl-mark">${ic('check')}</span>
              <div class="tl-body"><div class="tl-top"><span class="tl-title">读取现状：待处理</span><span class="tl-time">09:40</span></div></div>
            </div>
            <div class="tl-item">
              <span class="tl-mark now">${ic('clock')}</span>
              <div class="tl-body"><div class="tl-top"><span class="tl-title">等你本人确认</span><span class="tl-time">当前</span></div></div>
            </div>
            <div class="tl-item">
              <span class="tl-mark wait">${ic('sendplane')}</span>
              <div class="tl-body"><div class="tl-top"><span class="tl-title">提交并回执</span><span class="tl-time">等待中</span></div></div>
            </div>
          </div>
        </div>
      </section>
      <section class="sheet">
        <div class="detail-section">
          <h3>检查了什么</h3>
          <ul class="check-list">
            <li>${ic('check')}<span>身份：王建国 · 随州供电 · 两水供电所负责人</span></li>
            <li>${ic('check')}<span>权限：workOrder.update · 仅限本站所工单</span></li>
            <li>${ic('check')}<span>规则：《工单流转规定（2026）》第 3 条</span></li>
            <li>${ic('check')}<span>知识：《工单流转管理规定（2026 版）》</span></li>
            <li>${ic('check')}<span>现状：工单 20261224001 当前为「待处理」</span></li>
          </ul>
        </div>
      </section>
      <section class="sheet">
        <div class="detail-section">
          <h3>来源系统</h3>
          <div class="row-flex">
            <span class="row-ico">${ic('db')}</span>
            <div style="min-width:0;flex:1">
              <div class="row-title">随州供电业务系统</div>
              <div class="row-sub">suizhou · API + MySQL 只读 · 已连通</div>
            </div>
            <span class="status green"><span class="dot"></span>正常</span>
          </div>
        </div>
      </section>
    </aside>
  </div>
</main>`

export default { file: '06-case-confirm.html', title: '事项与确认单', html: plainShell({ title: '事项与确认单', active: 'secretary', body }) }
