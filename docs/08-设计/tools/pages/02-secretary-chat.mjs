import { focusShell, secretaryTabs, ic } from '../layout.mjs'

const waves = [5, 10, 16, 8, 21, 13, 24, 17, 10, 20, 14, 8, 18, 11, 6]
  .map((h) => `<i style="height:${h}px"></i>`)
  .join('')

const body = `<div class="secretary">
  <div class="secretary-head">
    <span class="secretary-title">我的秘书</span>
    ${secretaryTabs('chat')}
    <div class="secretary-head-right">
      <span class="head-note">${ic('check-circle')} 记忆已同步</span>
      <a class="btn btn-ghost btn-sm" href="05-task.html">${ic('list')} 全部任务</a>
    </div>
  </div>

  <div class="chat-body">
    <div class="chat-main">
      <div class="chat-scroll">
        <div class="chat-col">
          <div class="chat-archive">
            <span class="line"></span>
            <span>更早的消息已归档 14 条 · 关键决定已记住</span>
            <span class="line"></span>
          </div>
          <div class="date-sep">12月24日 星期四</div>

          <div class="msg user">
            <div class="msg-avatar">王</div>
            <div class="msg-col">
              <div class="msg-meta"><span class="mono">09:38</span><span class="msg-name">你</span></div>
              <div class="bubble voice">
                <button class="play" type="button" aria-label="播放语音">${ic('play')}</button>
                <span class="wave" aria-hidden="true">${waves}</span>
                <span class="dur mono">0:09</span>
                <div class="transcript"><b>转文字</b>刚才那个通知，各所回执齐了吗？</div>
              </div>
            </div>
          </div>

          <div class="msg">
            <div class="msg-avatar">秘</div>
            <div class="msg-col">
              <div class="msg-meta"><span class="msg-name">秘书</span><span class="mono">09:38</span></div>
              <div class="msg-text">你 12 月 23 日发的通知，10 个供电所里 <strong>9 个已读、7 个已回执</strong>；还差张伟、李娜、王强 3 人。</div>
              <div class="notice-card">
                <div class="nc-head">
                  <span class="tag amber">通知回执</span>
                  <span class="nc-id">N-20261223-004</span>
                  <span class="nc-when">12月23日 17:20 发出</span>
                </div>
                <div class="nc-title">三季度预算执行情况报送</div>
                <div class="nc-stats">
                  <span class="nc-stat">已读 <b>9</b><span class="of">/10</span></span>
                  <span class="nc-stat">已回执 <b>7</b><span class="of">/10</span></span>
                  <span class="nc-stat">未回执 <b>3</b><span class="of">人</span></span>
                </div>
                <div class="nc-bar"><i></i></div>
                <div class="nc-actions">
                  <a class="btn-link" href="03-secretary-notice.html?view=sent">查看回执</a>
                  <span class="muted">·</span>
                  <a class="btn-link" href="03-secretary-notice.html?view=sent">催办未回执 3 人</a>
                </div>
              </div>
            </div>
          </div>

          <div class="msg user">
            <div class="msg-avatar">王</div>
            <div class="msg-col">
              <div class="msg-meta"><span class="mono">09:40</span><span class="msg-name">你</span></div>
              <div class="bubble">把工单 20261224001 改成已处理，现场已消缺。</div>
              <span class="att-chip">${ic('file')} 消缺现场.jpg <span class="size">1.2 MB</span></span>
            </div>
          </div>

          <div class="msg">
            <div class="msg-avatar">秘</div>
            <div class="msg-col">
              <div class="msg-meta"><span class="msg-name">秘书</span><span class="mono">09:40</span></div>
              <div class="msg-text">已核对：这单当前是「待处理」，符合流转规则。确认单放在右边，请核对后由你本人确认，提交后不可撤销。</div>
              <div class="case-steps">
                <div class="cs-row done"><span class="cs-ic">${ic('check')}</span><span class="cs-k">听懂</span><span class="cs-v">工单状态变更</span></div>
                <div class="cs-row done"><span class="cs-ic">${ic('check')}</span><span class="cs-k">身份与权限</span><span class="cs-v">王建国 · 随州供电 · 可修改</span></div>
                <div class="cs-row done"><span class="cs-ic">${ic('check')}</span><span class="cs-k">知识 / 规则</span><span class="cs-v">工单流转规定（2026）第 3 条</span></div>
                <div class="cs-row done"><span class="cs-ic">${ic('check')}</span><span class="cs-k">读取现状</span><span class="cs-v">工单 20261224001 · 待处理</span></div>
                <div class="cs-row now"><span class="cs-ic">${ic('clock')}</span><span class="cs-k">待你确认</span><span class="cs-v">确认单在右侧，15 分钟内有效</span></div>
              </div>
              <a class="task-strip" href="05-task.html">
                <span class="ts-ico">${ic('task')}</span>
                <div class="ts-body">
                  <div class="ts-id">任务 T-2026-018 · 关联工单 20261224001</div>
                  <div class="ts-title">工单状态变更</div>
                </div>
                <span class="ts-meta">今天 18:00</span>
                <span class="tag amber">待确认</span>
                ${ic('chev-r', 'chev')}
              </a>
            </div>
          </div>

          <div class="msg">
            <div class="msg-avatar">秘</div>
            <div class="msg-col">
              <div class="msg-meta">
                <span class="msg-name">秘书</span>
                <span class="typing" aria-label="正在回复"><i></i><i></i><i></i></span>
                <span class="mono">09:42</span>
              </div>
              <div class="msg-text">另外，张伟已读但还没回执。我建议明天 09:00 单独提醒他一次；同一任务今天不再重复催。<span class="caret"></span></div>
              <div class="stream-hint">${ic('lock')} 正在记录这条跟进安排，不会重复催办</div>
            </div>
          </div>
        </div>
      </div>

      <div class="chat-foot">
        <div class="composer">
          <div class="composer-placeholder">继续跟秘书说，或直接说“确认”…</div>
          <div class="composer-foot">
            <span class="icon-btn sm" aria-hidden="true">${ic('clip')}</span>
            <span class="icon-btn sm" aria-hidden="true">${ic('mic')}</span>
            <span class="hint">Enter 发送 · Shift+Enter 换行</span>
            <span class="send-btn" aria-hidden="true">${ic('send')}</span>
          </div>
        </div>
      </div>
    </div>

    <aside class="rail" aria-label="待确认与正在办">
      <div class="rail-head">
        <h3>待你确认</h3>
        <span class="rail-count">1</span>
        <a class="btn-link" href="06-case-confirm.html">打开整页 ${ic('chev-r', 'sm')}</a>
      </div>
      <div class="confirm-card">
        <div class="cc-top">
          <span class="tag amber">待确认</span>
          <span class="cc-kind">事项 · 工单状态变更</span>
        </div>
        <div class="cc-title">把工单 20261224001 改为「已处理」</div>
        <dl class="kv">
          <dt>工单号</dt><dd class="mono">20261224001</dd>
          <dt>原因</dt><dd>现场已消缺</dd>
        </dl>
        <div class="diff">
          <div class="diff-box"><span class="lab">当前状态</span><span class="val">待处理</span></div>
          <span class="diff-arrow">${ic('arrow-r')}</span>
          <div class="diff-box to"><span class="lab">改为</span><span class="val">已处理</span></div>
        </div>
        <div class="cc-src">依据：工单流转规定（2026）第 3 条 · <a href="#">查看 2 条依据</a></div>
        <div class="warn-line">${ic('alert')} 提交后业务系统没有撤回接口，确认即执行。</div>
        <div class="cc-detail"><span>工单详情、影响范围</span>${ic('chev-d')}</div>
        <div class="cc-actions">
          <button class="btn btn-secondary" type="button">先不了</button>
          <button class="btn btn-primary" type="button">确认提交</button>
        </div>
        <div class="cc-foot">仅你本人可确认 · 确认单 15 分钟内有效</div>
      </div>

      <div class="rail-sub">正在办 <span class="rail-count">2</span></div>
      <a class="mini-task" href="05-task.html">
        <span class="ts-ico">${ic('task')}</span>
        <div class="mt-body">
          <div class="mt-id">T-2026-018 · 今天 18:00</div>
          <div class="mt-title">工单状态变更 · 20261224001</div>
        </div>
        <span class="tag amber">待确认</span>
      </a>
      <a class="mini-task" href="05-task.html">
        <span class="ts-ico">${ic('sendplane')}</span>
        <div class="mt-body">
          <div class="mt-id">T-2026-019 · 明天</div>
          <div class="mt-title">三季度预算执行回执收集</div>
        </div>
        <span class="tag line">3 人未回执</span>
      </a>
    </aside>
  </div>
</div>`

export default { file: '02-secretary-chat.html', title: '我的秘书 · 对话', html: focusShell({ title: '我的秘书 · 对话', active: 'secretary', body }) }
