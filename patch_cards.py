import sys

sys.stdout.reconfigure(encoding="utf-8")

# ============================================================ index.html
p = "templates/index.html"
s = open(p, encoding="utf-8").read()
orig = s
old = '''  <div id="toasts" class="toasts"></div>'''
new = '''  <!-- 账号详情 -->
  <div class="modal-mask" id="mDetail" hidden>
    <div class="modal modal-wide">
      <div class="detail-head">
        <h3 id="detailTitle">账号详情</h3>
        <button class="btn btn-sm btn-ghost" data-close="mDetail">关闭</button>
      </div>
      <div id="detailBody"></div>
    </div>
  </div>

  <div id="toasts" class="toasts"></div>'''
assert old in s
s = s.replace(old, new, 1)
assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("index.html patched")

# ============================================================ app.js
p = "static/app.js"
s = open(p, encoding="utf-8").read()
orig = s

# state
old = """    desktopInfo: {},         // key -> specs/region/expiry (from /api/desktop-info)
    desktopInfoSnap: '',
    sms: null,               // { edition, id, login_type }"""
new = """    desktopInfo: {},         // key -> specs/region/expiry (from /api/desktop-info)
    desktopInfoSnap: '',
    detailKey: null,         // 当前打开的账号详情 key
    sms: null,               // { edition, id, login_type }"""
assert old in s
s = s.replace(old, new, 1)

# logout reset
old = """    state.desktopInfo = {};
    state.desktopInfoSnap = '';
    $('#grid').innerHTML = '';"""
new = """    state.desktopInfo = {};
    state.desktopInfoSnap = '';
    state.detailKey = null;
    const dm = $('#mDetail');
    if (dm) dm.hidden = true;
    const db = $('#detailBody');
    if (db) db.innerHTML = '';
    $('#grid').innerHTML = '';"""
assert old in s
s = s.replace(old, new, 1)

# focusInGrid includes detail body
old = """  function focusInGrid() {
    const el = document.activeElement;
    return !!(el && el.closest && el.closest('#grid') &&
      (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA'));
  }"""
new = """  function focusInGrid() {
    const el = document.activeElement;
    return !!(el && el.closest && el.closest('#grid, #detailBody') &&
      (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA'));
  }"""
assert old in s
s = s.replace(old, new, 1)

# specsHtml -> helpers + specsHtml
start = s.index("  function specsHtml(a) {")
end = s.index("  async function saveDesktopInfo(acc, info) {")
new_block = """  function loggedBadge(a) {
    return a.logged_in
      ? '<span class="badge badge-green"><i class="dot"></i>已登录</span>'
      : '<span class="badge badge-gray"><i class="dot"></i>未登录</span>';
  }

  function desktopInfoOf(a) { return state.desktopInfo[keyOf(a)] || {}; }

  function desktopConfigText(a) {
    const info = desktopInfoOf(a);
    const parts = [];
    if (info.cpu || info.mem) parts.push(`${info.cpu || '?'}核${info.mem || '?'}G`);
    if (info.sys_disk) parts.push(`系统盘 ${info.sys_disk}G`);
    if (info.data_disk) parts.push(`数据盘 ${info.data_disk}G`);
    if (info.os) parts.push(info.os);
    return parts.join(' · ');
  }

  function expireText(a) {
    const info = desktopInfoOf(a);
    if (!info.expire_at) return '';
    let t = String(info.expire_at);
    const ts = Number(info.expire_ts || 0);
    if (ts) {
      const days = Math.ceil((ts - Date.now()) / 86400000);
      t += days >= 0 ? `（剩 ${days} 天）` : '（已到期）';
    }
    return t;
  }

  function lastKaText(a) {
    const ka = a.keepalive || {};
    return ka.last_success_at || '';
  }

  function intervalMinutes(a) {
    const ka = a.keepalive || {};
    const sec = Number(ka.interval || a.keepalive_interval || 300);
    return Math.max(1, Math.round((Number.isFinite(sec) && sec > 0 ? sec : 300) / 60));
  }

  function specsHtml(a) {
    const info = desktopInfoOf(a);
    if (!Object.keys(info).length) {
      if (a.logged_in && (a.instance_id || a.machine_name)) {
        return '<div class="spec-empty">桌面配置 / 地区 / 到期：点「刷新桌面」后自动显示</div>';
      }
      return '';
    }
    const region = info.pool_name || info.region_code || '';
    const config = desktopConfigText(a);
    const expire = expireText(a);
    const items = [];
    if (region) items.push(`<div class="spec-item"><span class="spec-k">地区</span><span class="spec-v" title="${esc(region)}">${esc(region)}</span></div>`);
    if (info.resource_version) items.push(`<div class="spec-item"><span class="spec-k">版本</span><span class="spec-v" title="${esc(info.resource_version)}">${esc(info.resource_version)}</span></div>`);
    if (expire) items.push(`<div class="spec-item full"><span class="spec-k">到期</span><span class="spec-v" title="${esc(expire)}">${esc(expire)}</span></div>`);
    if (config) items.push(`<div class="spec-item full"><span class="spec-k">配置</span><span class="spec-v" title="${esc(config)}">${esc(config)}</span></div>`);
    if (!items.length) return '';
    return `<div class="spec-box">${items.join('')}</div>`;
  }

"""
s = s[:start] + new_block + s[end:]

# renderCard -> renderMiniCard + renderDetailBody
start = s.index("  function renderCard(a) {")
end = s.index("  function renderStats() {")
new_block = """  function renderMiniCard(a) {
    const key = keyOf(a);
    const ed = ED[a.edition];
    const config = desktopConfigText(a) || '—';
    const expire = expireText(a) || '—';
    const lastKa = lastKaText(a) || '—';
    const mins = intervalMinutes(a);
    return `
      <div class="card mini-card" data-key="${esc(key)}" data-act="open" role="button" tabindex="0" aria-label="查看账号详情">
        <div class="mini-top">
          <div class="card-title">
            <div class="label" title="${esc(a.label || '')}">${esc(a.label || a.id)}</div>
            <div class="user">${esc(a.username || '未填写账号')}</div>
          </div>
          <div class="mini-top-right">
            <span class="badge ${ed.badge}">${ed.label}</span>
            <span class="mini-arrow" aria-hidden="true">›</span>
          </div>
        </div>
        <div class="mini-rows">
          <div class="mini-row"><span class="mini-k">状态</span><span class="mini-v mini-badges">${loggedBadge(a)}${kaBadge(a)}</span></div>
          <div class="mini-row"><span class="mini-k">配置</span><span class="mini-v" title="${esc(config)}">${esc(config)}</span></div>
          <div class="mini-row"><span class="mini-k">上次保活</span><span class="mini-v" title="${esc(lastKa)}">${esc(lastKa)}</span></div>
          <div class="mini-row"><span class="mini-k">到期日期</span><span class="mini-v" title="${esc(expire)}">${esc(expire)}</span></div>
          <div class="mini-row"><span class="mini-k">保活间隔</span><span class="mini-v">每 ${mins} 分钟</span></div>
        </div>
      </div>`;
  }

  function renderDetailBody(a) {
    const key = keyOf(a);
    const ed = ED[a.edition];
    const ka = a.keepalive || {};
    const aka = a.account_keepalive || {};
    const running = !!ka.running;
    const logged = !!a.logged_in;
    const rounds = Number(ka.rounds || 0);
    const lastUp = ka.last_uptime ? `时长 ${esc(String(ka.last_uptime).slice(0, 48))}` : '';
    const lastSuccess = lastKaText(a);
    const err = a.last_error || ka.last_error || aka.last_error || '';
    const logSt = state.openLogs.get(key);
    const logOpen = !!logSt;

    return `
      <div class="detail-pane" data-key="${esc(key)}">
        <div class="card-top">
          <div class="card-title">
            <div class="label" title="${esc(a.label || '')}">${esc(a.label || a.id)}</div>
            <div class="user">${esc(a.username || '未填写账号')}</div>
          </div>
          <div class="badges">
            <span class="badge ${ed.badge}">${ed.label}</span>
            ${loggedBadge(a)}
            ${kaBadge(a)}
          </div>
        </div>

        <div class="info-row">
          <span class="k">桌面</span>${desktopControl(a)}
          ${logged ? '<button class="btn btn-sm" data-act="desktops">刷新桌面</button>' : ''}
        </div>

        ${specsHtml(a)}

        <div class="info-row">
          <span class="k">上次保活</span><span class="v">${esc(lastSuccess || '暂无')}</span>
          ${rounds ? `<span class="k">第</span><span class="v">${rounds}</span><span class="k">轮</span>` : ''}
          ${lastUp ? `<span class="v">${lastUp}</span>` : ''}
        </div>

        <div class="ka-row">
          <label>保活间隔</label>
          <input class="iv" type="number" min="1" step="1" data-role="interval" value="${intervalMinutes(a)}">
          <label>分钟</label>
        </div>

        ${err ? `<div class="err-line">${esc(err)}</div>` : ''}

        <div class="actions">
          <button class="btn btn-sm btn-primary" data-act="login">${logged ? '重新登录' : '登录'}</button>
          ${running
            ? '<button class="btn btn-sm btn-red" data-act="stop-ka">停止保活</button>'
            : '<button class="btn btn-sm btn-green" data-act="start-ka">启动保活</button>'}
          ${a.edition === 'public'
            ? `<button class="btn btn-sm" data-act="toggle-aka" title="账号登录态保活（可保持 token 有效）">${aka.running ? '停止账号保活' : '账号保活'}</button>`
            : ''}
          <span class="spacer"></span>
          <button class="btn btn-sm" data-act="logs">${logOpen ? '收起日志' : '日志'}</button>
          <button class="btn btn-sm" data-act="edit">修改配置</button>
          <button class="btn btn-sm btn-red" data-act="delete">删除</button>
        </div>

        ${logOpen ? `<pre class="logbox" data-logbox="${esc(key)}">${logSt.buf.map(fmtLog).join('')}</pre>` : ''}
      </div>`;
  }

"""
s = s[:start] + new_block + s[end:]

# renderAll + detail render
old = """  function renderAll() {
    renderStats();
    const grid = $('#grid');
    grid.innerHTML = state.accounts.map(renderCard).join('');
    $$('.logbox', grid).forEach((box) => {
      const key = box.dataset.logbox;
      const sc = state.logScroll.get(key) || { stick: true, top: 0 };
      box.scrollTop = sc.stick === false ? (sc.top || 0) : box.scrollHeight;
    });
  }"""
new = """  function renderDetail() {
    const key = state.detailKey;
    const body = $('#detailBody');
    if (!body) return;
    if (!key) { body.innerHTML = ''; return; }
    const acc = findAccByKey(key);
    if (!acc) {
      closeModal('mDetail');
      state.detailKey = null;
      body.innerHTML = '';
      return;
    }
    $('#detailTitle').textContent = '账号详情';
    body.innerHTML = renderDetailBody(acc);
    $$('.logbox', body).forEach((box) => {
      const sc = state.logScroll.get(box.dataset.logbox) || { stick: true, top: 0 };
      box.scrollTop = sc.stick === false ? (sc.top || 0) : box.scrollHeight;
    });
  }

  function openDetail(acc) {
    const key = keyOf(acc);
    state.detailKey = key;
    renderDetail();
    openModal('mDetail');
    if (acc.logged_in && !Object.keys(desktopInfoOf(acc)).length && !state.desktopCache.get(key)) {
      syncDesktopInfo(acc, acc.instance_id || '').then(() => {
        if (state.detailKey === key) renderDetail();
      }).catch(() => {});
    }
  }

  function renderAll() {
    renderStats();
    const grid = $('#grid');
    grid.innerHTML = state.accounts.map(renderMiniCard).join('');
    if (state.detailKey) renderDetail();
  }"""
assert old in s
s = s.replace(old, new, 1)

# modal helpers + mask + escape
old = """  function openModal(id) { $('#' + id).hidden = false; }
  function closeModal(id) { $('#' + id).hidden = true; }"""
new = """  function openModal(id) { $('#' + id).hidden = false; }
  function closeModal(id) {
    const m = $('#' + id);
    if (m) m.hidden = true;
    if (id === 'mDetail') {
      state.detailKey = null;
      const body = $('#detailBody');
      if (body) body.innerHTML = '';
    }
  }"""
assert old in s
s = s.replace(old, new, 1)

old = """  $$('.modal-mask').forEach((m) => m.addEventListener('mousedown', (ev) => {
    if (ev.target === m) m.hidden = true;
  }));

  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') $$('.modal-mask').forEach((m) => { m.hidden = true; });
  });"""
new = """  $$('.modal-mask').forEach((m) => m.addEventListener('mousedown', (ev) => {
    if (ev.target === m) closeModal(m.id);
  }));

  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') $$('.modal-mask').forEach((m) => { if (!m.hidden) closeModal(m.id); return; });
  });

  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Enter' && ev.key !== ' ') return;
    const card = ev.target.closest && ev.target.closest('.mini-card[data-act="open"]');
    if (!card) return;
    ev.preventDefault();
    card.click();
  });"""
assert old in s
s = s.replace(old, new, 1)

# click delegation: grid -> document, add open
old = """  // 卡片内事件委托
  $('#grid').addEventListener('click', (ev) => {
    const btn = ev.target.closest('[data-act]');
    if (!btn) return;
    const card = btn.closest('[data-key]');
    if (!card) return;
    const key = card.dataset.key;
    const sep = key.indexOf(':');
    const edition = key.slice(0, sep);
    const id = key.slice(sep + 1);
    const acc = findAcc(edition, id);
    if (!acc) return;
    const act = btn.dataset.act;
    if (act === 'login') doLogin(acc, btn);
    else if (act === 'desktops') doListDesktops(acc, btn);
    else if (act === 'start-ka') doStartKa(acc, card, btn);
    else if (act === 'stop-ka') doStopKa(acc, btn);
    else if (act === 'toggle-aka') doToggleAka(acc, btn);
    else if (act === 'logs') doToggleLogs(acc);
    else if (act === 'edit') openEdit(acc);
    else if (act === 'delete') doDelete(acc);
  });"""
new = """  // 卡片 / 详情内事件委托
  document.addEventListener('click', (ev) => {
    const btn = ev.target.closest('[data-act]');
    if (!btn) return;
    const card = btn.closest('[data-key]');
    if (!card) return;
    const key = card.dataset.key;
    const sep = key.indexOf(':');
    const edition = key.slice(0, sep);
    const id = key.slice(sep + 1);
    const acc = findAcc(edition, id);
    if (!acc) return;
    const act = btn.dataset.act;
    if (act === 'open') openDetail(acc);
    else if (act === 'login') doLogin(acc, btn);
    else if (act === 'desktops') doListDesktops(acc, btn);
    else if (act === 'start-ka') doStartKa(acc, card, btn);
    else if (act === 'stop-ka') doStopKa(acc, btn);
    else if (act === 'toggle-aka') doToggleAka(acc, btn);
    else if (act === 'logs') doToggleLogs(acc);
    else if (act === 'edit') openEdit(acc);
    else if (act === 'delete') doDelete(acc);
  });"""
assert old in s
s = s.replace(old, new, 1)

# change + scroll delegation to document
old = """  // 桌面下拉选择记忆
  $('#grid').addEventListener('change', (ev) => {"""
new = """  // 桌面下拉选择记忆
  document.addEventListener('change', (ev) => {"""
assert old in s
s = s.replace(old, new, 1)

old = """  // 日志滚动位置：记录是否贴底，用户上滑查看历史时不强制拉回底部
  $('#grid').addEventListener('scroll', (ev) => {"""
new = """  // 日志滚动位置：记录是否贴底，用户上滑查看历史时不强制拉回底部
  document.addEventListener('scroll', (ev) => {"""
assert old in s
s = s.replace(old, new, 1)

# doDelete also clear desktopInfo and close detail happens via renderDetail
old = """    if (r && r.ok) {
      const key = keyOf(acc);
      state.desktopCache.delete(key);
      state.openLogs.delete(key);
      toast('已删除', 'ok');"""
new = """    if (r && r.ok) {
      const key = keyOf(acc);
      state.desktopCache.delete(key);
      state.openLogs.delete(key);
      state.logScroll.delete(key);
      delete state.desktopInfo[key];
      toast('已删除', 'ok');"""
assert old in s
s = s.replace(old, new, 1)

assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("app.js patched")

# ============================================================ style.css
p = "static/style.css"
s = open(p, encoding="utf-8").read()
orig = s
marker = "/* ------------------------------------------------------------------ 日志框 + 滚动条 */"
assert marker in s
add = """/* ------------------------------------------------------------------ 账号小卡片 */
.mini-card {
  cursor: pointer;
  gap: 10px;
  padding: 14px 15px 13px;
  transition: border-color .15s, box-shadow .15s, transform .12s;
  outline: none;
}
.mini-card:hover {
  border-color: #93c5fd;
  box-shadow: 0 10px 26px rgba(37, 99, 235, .13);
  transform: translateY(-1px);
}
.mini-card:focus-visible {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px rgba(37, 99, 235, .18);
}
.mini-top { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
.mini-top-right { display: flex; align-items: center; gap: 6px; flex: none; }
.mini-arrow { color: #94a3b8; font-size: 20px; line-height: 1; margin-top: -2px; }
.mini-card:hover .mini-arrow { color: var(--accent); }
.mini-rows { display: flex; flex-direction: column; gap: 6px; font-size: 12.5px; border-top: 1px solid var(--line-2); padding-top: 9px; }
.mini-row { display: flex; align-items: baseline; gap: 8px; min-width: 0; }
.mini-k { color: #94a3b8; flex: none; width: 62px; }
.mini-v { color: #1e293b; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mini-badges { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; white-space: normal; }

/* ------------------------------------------------------------------ 详情弹窗 */
.modal-wide { max-width: 620px; }
.detail-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; }
.detail-head h3 { margin: 0; }
.detail-pane { display: flex; flex-direction: column; gap: 12px; }

"""
s = s.replace(marker, add + marker, 1)
assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("style.css patched")
