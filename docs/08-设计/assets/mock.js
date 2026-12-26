/* 样稿最小交互：通过 ?view= 切换页面状态，方便截图与评审；实现时由路由/状态管理替代 */
(function () {
  var params = new URLSearchParams(location.search)
  var view = params.get('view')
  var panels = Array.prototype.slice.call(document.querySelectorAll('[data-panel]'))

  function showPanels(value) {
    if (!panels.length) return false
    var has = panels.some(function (p) { return p.getAttribute('data-panel') === value })
    if (!has) return false
    panels.forEach(function (p) {
      p.classList.toggle('hide', p.getAttribute('data-panel') !== value)
    })
    return true
  }

  function activate(group, value) {
    var btns = group.querySelectorAll('[data-tab]')
    var hit = false
    btns.forEach(function (b) {
      var on = b.getAttribute('data-tab') === value
      b.classList.toggle('active', on)
      if (on) hit = true
    })
    showPanels(value)
    return hit
  }

  document.querySelectorAll('[data-tabs]').forEach(function (group) {
    group.querySelectorAll('[data-tab]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var value = btn.getAttribute('data-tab')
        activate(group, value)
        try {
          history.replaceState(null, '', '?view=' + encodeURIComponent(value))
        } catch (e) { /* file:// 下个别环境不允许，忽略 */ }
      })
    })
  })

  if (view) {
    var matched = false
    document.querySelectorAll('[data-tabs]').forEach(function (group) {
      if (group.querySelector('[data-tab="' + view + '"]')) {
        activate(group, view)
        matched = true
      }
    })
    if (!matched) showPanels(view)
  }

  var drawer = document.querySelector('[data-drawer]')
  if (drawer) {
    if (view === 'detail') drawer.classList.remove('hide')
    var closers = drawer.querySelectorAll('[data-close]')
    closers.forEach(function (el) {
      el.addEventListener('click', function () { drawer.classList.add('hide') })
    })
  }

  // 长会话样稿：默认滚到底部；?scroll=top 看最早一段
  var scroller = document.querySelector('.chat-scroll')
  if (scroller) {
    var toTop = params.get('scroll') === 'top'
    scroller.scrollTop = toTop ? 0 : scroller.scrollHeight
  }
})()
