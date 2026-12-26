import { plainShell, ic } from '../layout.mjs'

const body = `<main class="page detail-page">
  <div class="crumbs">
    <a href="01-home.html">首页</a>${ic('chev-r')}
    <a href="02-secretary-chat.html">我的秘书</a>${ic('chev-r')}
    <span class="here">任务</span>
  </div>

  <div class="detail-head">
    <div>
      <div class="detail-kicker">
        <span class="id">任务 T-2026-018</span>
        <span class="tag amber">待确认</span>
        <span>来自 12月24日 对话</span>
      </div>
      <h1>把工单 20261224001 的状态改为「已处理」</h1>
      <div class="detail-meta">
        <span>负责人 <b>王建国</b></span>
        <span>截止 <b>今天 18:00</b></span>
        <span>关联事项 <b>工单状态变更</b></span>
        <span>来源 <b>我的秘书对话</b></span>
      </div>
    </div>
    <div class="detail-actions">
      <a class="btn btn-primary" href="06-case-confirm.html">去确认</a>
      <button class="btn btn-secondary" type="button">改期</button>
      <button class="btn btn-ghost" type="button">更多</button>
    </div>
  </div>

  <div class="facts-strip">
    <div class="fact"><div class="k">当前状态</div><div class="v"><span class="status amber"><span class="dot"></span>待你确认</span></div></div>
    <div class="fact"><div class="k">负责人</div><div class="v">王建国</div></div>
    <div class="fact"><div class="k">截止</div><div class="v">今天 18:00</div></div>
    <div class="fact"><div class="k">来源</div><div class="v">12月24日 09:40 对话</div></div>
  </div>

  <div class="detail-grid">
    <div class="stack">
      <section class="sheet">
        <div class="detail-section">
          <h3>进展 <span class="count">5 步 · 已到第 3 步</span></h3>
          <div class="timeline">
            <div class="tl-item">
              <span class="tl-mark">${ic('check')}</span>
              <div class="tl-body">
                <div class="tl-top"><span class="tl-title">从对话里建任务</span><span class="tl-time">09:40</span></div>
                <div class="tl-desc">你在「我的秘书」里说：把工单 20261224001 改成已处理，现场已消缺。</div>
              </div>
            </div>
            <div class="tl-item">
              <span class="tl-mark">${ic('check')}</span>
              <div class="tl-body">
                <div class="tl-top"><span class="tl-title">核对身份、规则和工单现状</span><span class="tl-time">09:40</span></div>
                <div class="tl-desc">身份 王建国 · 随州供电；命中《工单流转规定（2026）》第 3 条；工单当前为「待处理」。</div>
              </div>
            </div>
            <div class="tl-item">
              <span class="tl-mark now">${ic('clock')}</span>
              <div class="tl-body">
                <div class="tl-top"><span class="tl-title">生成确认单，等你本人确认</span><span class="tl-time">待确认</span></div>
                <div class="tl-desc">确认单 15 分钟内有效；提交后业务系统没有撤回接口。</div>
              </div>
            </div>
            <div class="tl-item">
              <span class="tl-mark wait">${ic('sendplane')}</span>
              <div class="tl-body">
                <div class="tl-top"><span class="tl-title">提交到随州供电业务系统</span><span class="tl-time">等待中</span></div>
                <div class="tl-desc">调用 workOrder/update 一次；成功后才算办完，超时只对账不重试。</div>
              </div>
            </div>
            <div class="tl-item">
              <span class="tl-mark wait">${ic('check-circle')}</span>
              <div class="tl-body">
                <div class="tl-top"><span class="tl-title">回执与审计</span><span class="tl-time">等待中</span></div>
                <div class="tl-desc">回执贴回任务页，同时写入审计；相关通知会同步已读状态。</div>
              </div>
            </div>
          </div>
        </div>
        <div class="detail-section">
          <h3>回执 <span class="count">0 条</span></h3>
          <div class="callout pine">${ic('info')} 提交成功后，业务系统的回执会自动贴到这里，并同步到审计。</div>
        </div>
      </section>
    </div>

    <aside class="stack">
      <section class="sheet">
        <div class="detail-section">
          <h3>来源原话</h3>
          <div class="quote-card">
            <div class="who">${ic('mic')} 09:40 · 语音转文字</div>
            “把工单 20261224001 改成已处理，现场已消缺。”
          </div>
          <div class="mt-3"><a class="btn-link" href="02-secretary-chat.html">回到对话上下文 ${ic('chev-r', 'sm')}</a></div>
        </div>
      </section>
      <section class="sheet">
        <div class="detail-section">
          <h3>相关</h3>
          <div class="related-row"><span class="k">事项</span><span class="v">工单状态变更</span>${ic('chev-r')}</div>
          <div class="related-row"><span class="k">业务系统</span><span class="v">随州供电业务系统</span>${ic('chev-r')}</div>
          <div class="related-row"><span class="k">工单</span><span class="v mono">20261224001</span>${ic('chev-r')}</div>
          <div class="related-row"><span class="k">通知</span><span class="v">N-20261223-004</span>${ic('chev-r')}</div>
        </div>
      </section>
      <section class="sheet">
        <div class="detail-section">
          <h3>继续和秘书说这件任务</h3>
          <div class="mini-composer"><span>问秘书这件事的进展…</span><span class="send-btn" aria-hidden="true">${ic('send')}</span></div>
          <p class="help mt-3">任务里的上下文只带这件事，不会串到别的事上。</p>
        </div>
      </section>
    </aside>
  </div>
</main>`

export default { file: '05-task.html', title: '任务页', html: plainShell({ title: '任务页', active: 'secretary', body }) }
