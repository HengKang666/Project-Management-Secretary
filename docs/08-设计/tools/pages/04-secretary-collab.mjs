import { focusShell, secretaryTabs, ic } from '../layout.mjs'

function item({ name, dept, preview, time, active = false, unread = 0, group = false, initial = '' }) {
  return `<a class="collab-item${active ? ' active' : ''}" href="#">
      <span class="avatar${group ? ' group' : ''}">${initial || name.slice(0, 1)}</span>
      <div class="ci-body">
        <div class="ci-top"><span class="ci-name">${name}</span><span class="ci-time">${time}</span></div>
        <div class="ci-prev">${dept ? `<span>${dept} · </span>` : ''}${preview}</div>
      </div>
      ${unread ? `<span class="ci-badge">${unread}</span>` : ''}
    </a>`
}

const body = `<div class="secretary">
  <div class="secretary-head">
    <span class="secretary-title">我的秘书</span>
    ${secretaryTabs('collab')}
    <div class="secretary-head-right">
      <span class="head-note">${ic('shield')} 同事往来单独归档</span>
    </div>
  </div>
  <div class="collab">
    <div class="collab-list">
      <div class="collab-search">
        <div class="seg" data-tabs style="flex:1">
          <button class="active" data-tab="colleagues" type="button">同事</button>
          <button data-tab="groups" type="button">群聊</button>
        </div>
        <button class="icon-btn bordered sm" type="button" aria-label="搜索">${ic('search')}</button>
      </div>
      <div class="collab-scroll">
        ${item({ name: '张伟', dept: '两水供电所', preview: '王所长，三季度预算执行情况已报上来…', time: '09:52', active: true })}
        ${item({ name: '李娜', dept: '何店供电所', preview: '好的，我下午去现场核对。', time: '昨天', unread: 1 })}
        ${item({ name: '何店供电所工作群', dept: '', preview: '李娜：明早 9 点前报预算执行情况', time: '昨天', unread: 4, group: true, initial: '何' })}
        ${item({ name: '王强', dept: '三里岗供电所', preview: '收到。', time: '昨天' })}
        ${item({ name: '三季度预算执行工作群', dept: '', preview: '张伟：附件已上传', time: '昨天', group: true, initial: '三' })}
        ${item({ name: '刘艳', dept: '县公司财务部', preview: '口径表更新了，发你一份。', time: '12-22' })}
      </div>
    </div>

    <div class="collab-main">
      <div class="collab-head">
        <span class="avatar">张</span>
        <div>
          <div class="ch-name">张伟</div>
          <div class="ch-sub">两水供电所 · 在线</div>
        </div>
        <span class="collab-note" style="margin-left:auto">${ic('lock')} 消息只在这个同事会话内可见</span>
        <button class="icon-btn sm" type="button" aria-label="更多">${ic('more')}</button>
      </div>

      <div class="collab-messages">
        <div class="msg">
          <div class="msg-avatar">张</div>
          <div class="msg-col">
            <div class="msg-meta"><span class="msg-name">张伟</span><span class="mono">09:51</span></div>
            <div class="bubble">王所长，三季度预算执行情况已报上来，附件是盖章版。</div>
            <span class="att-chip">${ic('file')} 三季度预算执行情况（盖章）.pdf <span class="size">2.1 MB</span></span>
          </div>
        </div>
        <div class="msg user">
          <div class="msg-avatar">王</div>
          <div class="msg-col">
            <div class="msg-meta"><span class="mono">09:52</span><span class="msg-name">你</span></div>
            <div class="bubble">收到，我让秘书登记回执。</div>
          </div>
        </div>
        <div class="msg">
          <div class="msg-avatar">张</div>
          <div class="msg-col">
            <div class="msg-meta"><span class="msg-name">张伟</span><span class="mono">09:52</span></div>
            <div class="bubble">好的，麻烦你了。</div>
          </div>
        </div>
      </div>

      <div class="collab-foot">
        <div class="composer">
          <div class="composer-placeholder">给张伟发消息…</div>
          <div class="composer-foot">
            <span class="icon-btn sm" aria-hidden="true">${ic('clip')}</span>
            <span class="icon-btn sm" aria-hidden="true">${ic('mic')}</span>
            <span class="hint">Enter 发送</span>
            <span class="send-btn" aria-hidden="true">${ic('send')}</span>
          </div>
        </div>
      </div>
    </div>
  </div>
</div>`

export default { file: '04-secretary-collab.html', title: '我的秘书 · 协作', html: focusShell({ title: '我的秘书 · 协作', active: 'secretary', body }) }
