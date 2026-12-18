/* 移动云电脑保活面板 · 前端逻辑（原生 JS，无外部依赖） */
(() => {
  'use strict';

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));

  const ED = {
    public: { api: '/api/p', label: '公众版', badge: 'badge-public' },
    enterprise: { api: '/api/e', label: '政企版', badge: 'badge-enterprise' },
  };

  const state = {
    accounts: [],
    lastSnap: '',
    pendingRender: false,
    desktopCache: new Map(), // key -> desktops[]
    selected: new Map(),     // key -> instance_id
    openLogs: new Map(),     // key -> { since, buf: [] }
    logScroll: new Map(),    // key -> { stick: bool, top: number }
    desktopInfo: {},         // key -> specs/region/expiry (from /api/desktop-info)
    desktopInfoSnap: '',
    detailKey: null,         // 当前打开的账号详情 key
    todayStats: { success: 0, failure: 0, success_accounts: [], failure_accounts: [] }, // 当日保活成功/失败次数及账号明细
    todayStatsSnap: '',
    cardOrder: [],           // 卡片顺序（edition:id 列表，后端持久化）
    cardOrderSnap: '',
    draggingKey: null,       // 正在拖拽的卡片 key
    suppressCardClickUntil: 0,
    intervalSavingKey: null, // 正在保存保活间隔的账号 key（保存期间暂停重绘，防止输入框被旧值回填）
    sms: null,               // { edition, id, login_type }
    edit: null,              // { edition, id }
    warnedPublic: false,
    pollTimers: [],
  };

  const keyOf = (a) => a.edition + ':' + a.id;
  const apiBase = (edition) => ED[edition].api;

  function applyCardOrder(list, order) {
    if (!Array.isArray(order) || !order.length) return list;
    const pos = new Map(order.map((k, i) => [k, i]));
    return list
      .map((a, i) => ({ a, i, p: pos.has(keyOf(a)) ? pos.get(keyOf(a)) : Number.MAX_SAFE_INTEGER }))
      .sort((x, y) => (x.p - y.p) || (x.i - y.i))
      .map((x) => x.a);
  }
  const findAcc = (edition, id) => state.accounts.find((a) => a.edition === edition && a.id === id);
  const findAccByKey = (key) => state.accounts.find((a) => keyOf(a) === key);

  // ---------------------------------------------------------------- toast
  function toast(msg, type = 'info', ms = 3200) {
    const box = $('#toasts');
    if (!box) return;
    const el = document.createElement('div');
    el.className = 'toast ' + (type === 'ok' ? 'ok' : type === 'err' ? 'err' : '');
    el.textContent = String(msg);
    box.appendChild(el);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transition = 'opacity .25s';
      setTimeout(() => el.remove(), 260);
    }, ms);
  }

  // ---------------------------------------------------------------- api
  async function api(path, opts = {}) {
    const init = { method: opts.method || 'GET', headers: {}, credentials: 'same-origin' };
    if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    let resp;
    try {
      resp = await fetch(path, init);
    } catch (e) {
      return { ok: false, status: 'failed', error: '网络错误: ' + e.message, _net: true };
    }
    if (resp.status === 401 && !path.startsWith('/api/panel/login')) {
      showLogin();
      return { ok: false, status: 'failed', error: '请先登录面板', _unauth: true };
    }
    let data = null;
    try { data = await resp.json(); } catch (e) {
      data = { ok: false, status: 'failed', error: '响应解析失败 (HTTP ' + resp.status + ')' };
    }
    if (data && typeof data === 'object') data._status = resp.status;
    return data;
  }

  async function runBtn(btn, fn) {
    if (!btn || btn.disabled) return undefined;
    const old = btn.textContent;
    btn.disabled = true;
    btn.textContent = '处理中…';
    try { return await fn(); }
    finally { btn.disabled = false; btn.textContent = old; }
  }

  // ---------------------------------------------------------------- 视图切换
  function showLogin() {
    $('#loginView').hidden = false;
    $('#appView').hidden = true;
    const pw = $('#loginPw');
    if (pw) setTimeout(() => pw.focus(), 30);
  }

  function showApp() {
    $('#loginView').hidden = true;
    $('#appView').hidden = false;
  }

  function startApp() {
    refreshAll();
    if (!state.pollTimers.length) {
      state.pollTimers.push(setInterval(pollAccounts, 4000));
      state.pollTimers.push(setInterval(pollLogs, 2500));
    }
  }

  async function doLogout() {
    await api('/api/panel/logout', { method: 'POST', body: {} });
    state.pollTimers.forEach((t) => clearInterval(t));
    state.pollTimers = [];
    state.accounts = [];
    state.lastSnap = '';
    state.openLogs.clear();
    state.logScroll.clear();
    state.desktopCache.clear();
    state.desktopInfo = {};
    state.desktopInfoSnap = '';
    state.detailKey = null;
    state.todayStats = { success: 0, failure: 0, success_accounts: [], failure_accounts: [] };
    state.todayStatsSnap = '';
    state.cardOrder = [];
    state.cardOrderSnap = '';
    state.draggingKey = null;
    state.suppressCardClickUntil = 0;
    state.intervalSavingKey = null;
    const dm = $('#mDetail');
    if (dm) dm.hidden = true;
    const db = $('#detailBody');
    if (db) db.innerHTML = '';
    $('#grid').innerHTML = '';
    $('#stats').innerHTML = '';
    showLogin();
  }

  // ---------------------------------------------------------------- 数据轮询
  async function refreshAll() {
    await Promise.all([refreshAccounts(), pollLogs()]);
  }

  async function pollAccounts() {
    if ($('#appView').hidden) return;
    await refreshAccounts();
  }

  async function refreshAccounts() {
    const [p, e, di, ts, co] = await Promise.all([
      api('/api/p/accounts'), api('/api/e/accounts'), api('/api/desktop-info'),
      api('/api/panel/today-stats'), api('/api/panel/card-order'),
    ]);
    if ((p && p._unauth) || (e && e._unauth)) return;
    if (co && co.ok && Array.isArray(co.order)) {
      const os = JSON.stringify(co.order);
      if (os !== state.cardOrderSnap) {
        state.cardOrderSnap = os;
        state.cardOrder = co.order;
        requestRender();
      }
    }
    if (ts && ts.ok) {
      const successAccounts = Array.isArray(ts.success_accounts) ? ts.success_accounts : [];
      const failureAccounts = Array.isArray(ts.failure_accounts) ? ts.failure_accounts : [];
      const snap = JSON.stringify({
        s: ts.success, f: ts.failure, d: ts.date, sa: successAccounts, fa: failureAccounts,
      });
      if (snap !== state.todayStatsSnap) {
        state.todayStatsSnap = snap;
        state.todayStats = {
          success: Number(ts.success) || 0,
          failure: Number(ts.failure) || 0,
          success_accounts: successAccounts,
          failure_accounts: failureAccounts,
        };
        requestRender();
      }
    }
    if (di && di.ok && di.info && typeof di.info === 'object') {
      const ds = JSON.stringify(di.info);
      if (ds !== state.desktopInfoSnap) {
        state.desktopInfoSnap = ds;
        state.desktopInfo = di.info;
        requestRender();
      }
    }
    if (p && p._status >= 500) {
      if (!state.warnedPublic) {
        state.warnedPublic = true;
        toast('公众版后端不可用：' + (p.error || '连接失败'), 'err', 6000);
      }
    } else {
      state.warnedPublic = false;
    }
    const pub = (p && Array.isArray(p.accounts) ? p.accounts : []).map((a) => ({ ...a, edition: 'public' }));
    const ent = (e && Array.isArray(e.accounts) ? e.accounts : []).map((a) => ({ ...a, edition: 'enterprise' }));
    const merged = applyCardOrder([...pub, ...ent], state.cardOrder);
    state.accounts = merged;
    const snap = JSON.stringify(merged);
    if (snap !== state.lastSnap) {
      state.lastSnap = snap;
      requestRender();
    }
  }

  function focusInGrid() {
    const el = document.activeElement;
    if (!el || !el.closest) return false;
    if (!el.closest('#grid, #detailBody')) return false;
    return el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'TEXTAREA' || el.tagName === 'BUTTON';
  }

  function requestRender() {
    state.pendingRender = true;
    // 正在保存保活间隔或拖拽排序时暂停重绘，避免 DOM 被刷新打断操作
    if (!state.draggingKey && !state.intervalSavingKey && !focusInGrid()) {
      state.pendingRender = false;
      renderAll();
    }
  }

  document.addEventListener('focusout', () => {
    setTimeout(() => {
      if (state.pendingRender && !state.draggingKey && !state.intervalSavingKey && !focusInGrid()) {
        state.pendingRender = false;
        renderAll();
      }
    }, 0);
  });

  // ---------------------------------------------------------------- 日志
  function fmtLog(e) {
    const lvl = String(e.level || 'INFO').toUpperCase();
    return `<div class="l-${esc(lvl)}">[${esc(e.time || '')}] ${esc(lvl)} ${esc(e.msg || '')}</div>`;
  }

  function appendLogs(key, logs) {
    const sc = state.logScroll.get(key) || { stick: true, top: 0 };
    $$('.logbox').forEach((box) => {
      if (box.dataset.logbox !== key) return;
      const stick = sc.stick !== false;
      const prevTop = box.scrollTop;
      box.insertAdjacentHTML('beforeend', logs.map(fmtLog).join(''));
      if (stick) box.scrollTop = box.scrollHeight;
      else box.scrollTop = prevTop;
    });
  }

  async function pollLogs() {
    for (const [key, st] of Array.from(state.openLogs)) {
      const a = findAccByKey(key);
      if (!a) {
        state.openLogs.delete(key);
        continue;
      }
      const r = await api(`${apiBase(a.edition)}/accounts/${encodeURIComponent(a.id)}/logs?since=${st.since}`);
      if (r && Array.isArray(r.logs) && r.logs.length) {
        st.since = r.logs[r.logs.length - 1].seq || st.since;
        st.buf.push(...r.logs);
        if (st.buf.length > 500) st.buf = st.buf.slice(-500);
        appendLogs(key, r.logs);
      }
    }
  }

  function doToggleLogs(acc) {
    const key = keyOf(acc);
    if (state.openLogs.has(key)) {
      state.openLogs.delete(key);
      state.logScroll.delete(key);
      renderAll();
      return;
    }
    state.openLogs.set(key, { since: 0, buf: [] });
    state.logScroll.set(key, { stick: true, top: 0 });
    renderAll();
    pollLogs();
  }

  // ---------------------------------------------------------------- 渲染
  function kaBadge(a) {
    const ka = a.keepalive || {};
    if (a.starting) return '<span class="badge badge-amber"><i class="dot"></i>启动中</span>';
    if (ka.running) {
      const h = ka.health || 'ok';
      if (h === 'error') return '<span class="badge badge-red"><i class="dot"></i>保活异常</span>';
      if (h === 'starting') return '<span class="badge badge-amber"><i class="dot"></i>启动中</span>';
      return '<span class="badge badge-green"><i class="dot"></i>保活中</span>';
    }
    return '<span class="badge badge-gray"><i class="dot"></i>未保活</span>';
  }

  function loggedBadge(a) {
    return a.logged_in
      ? '<span class="badge badge-green"><i class="dot"></i>已登录</span>'
      : '<span class="badge badge-gray"><i class="dot"></i>未登录</span>';
  }

  function desktopInfoOf(a) { return state.desktopInfo[keyOf(a)] || {}; }

  function cloudUsernameText(a) {
    const names = [];
    const primary = String(a.cloud_username || '').trim();
    if (primary) names.push(primary);
    const list = Array.isArray(a.cloud_users) ? a.cloud_users : [];
    for (const u of list) {
      const n = String((u && u.userName) || '').trim();
      if (n && !names.includes(n)) names.push(n);
    }
    return names.join(' / ');
  }

  function cloudUsersTitle(a) {
    const list = Array.isArray(a.cloud_users) ? a.cloud_users : [];
    if (!list.length) return a.cloud_username || '';
    return list.map((u) => `${u.userName || ''}${u.userTypeName ? '（' + u.userTypeName + '）' : ''}`).join(' / ');
  }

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

  function fmtDateTime(v) {
    if (!v) return '';
    const str = String(v);
    const m = str.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})/);
    return m ? `${m[1]} ${m[2]}` : str;
  }

  function lastKaText(a) {
    const ka = a.keepalive || {};
    return fmtDateTime(ka.last_success_at || '');
  }

  function intervalMinutes(a) {
    const ka = a.keepalive || {};
    const sec = Number(a.keepalive_interval || ka.interval || 300);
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
    if (region) items.push(`<div class="spec-item"><span class="spec-k">地区：</span><span class="spec-v" title="${esc(region)}">${esc(region)}</span></div>`);
    if (info.resource_version) items.push(`<div class="spec-item"><span class="spec-k">版本：</span><span class="spec-v" title="${esc(info.resource_version)}">${esc(info.resource_version)}</span></div>`);
    if (expire) items.push(`<div class="spec-item full"><span class="spec-k">到期：</span><span class="spec-v" title="${esc(expire)}">${esc(expire)}</span></div>`);
    if (config) items.push(`<div class="spec-item full"><span class="spec-k">配置：</span><span class="spec-v" title="${esc(config)}">${esc(config)}</span></div>`);
    if (!items.length) return '';
    return `<div class="spec-box">${items.join('')}</div>`;
  }

  async function saveDesktopInfo(acc, info) {
    if (!info || typeof info !== 'object' || !Object.keys(info).length) return;
    const key = keyOf(acc);
    state.desktopInfo[key] = info;
    await api('/api/desktop-info', { method: 'POST', body: { edition: acc.edition, id: acc.id, info } });
  }

  async function syncDesktopInfo(acc, instanceId) {
    const r = await api(`${apiBase(acc.edition)}/accounts/${encodeURIComponent(acc.id)}/desktops`);
    if (!r || !r.ok) return;
    const list = r.desktops || [];
    const key = keyOf(acc);
    state.desktopCache.set(key, list);
    const match = list.find((d) => d.instance_id === instanceId) || list[0];
    if (match && match.info && Object.keys(match.info).length) {
      await saveDesktopInfo(acc, { ...match.info, instance_id: match.instance_id || '' });
    }
  }

  function desktopControl(a) {
    const key = keyOf(a);
    const ds = state.desktopCache.get(key);
    const curId = state.selected.get(key) || a.instance_id || '';
    if (ds && ds.length) {
      const opts = ds.map((d) => {
        const id = d.instance_id || '';
        const name = d.machine_name || id || '(未命名)';
        const st = d.status ? ` · ${d.status}` : '';
        const sel = id === curId ? ' selected' : '';
        return `<option value="${esc(id)}" data-machine="${esc(d.machine_id || '')}"${sel}>${esc(name)}${esc(st)}</option>`;
      }).join('');
      return `<select data-role="desk">${opts}</select>`;
    }
    const text = a.machine_name || a.instance_id || '未选桌面（启动时自动选第一台）';
    return `<span class="v mono">${esc(text)}</span>`;
  }

  function renderMiniCard(a) {
    const key = keyOf(a);
    const ed = ED[a.edition];
    const config = desktopConfigText(a) || '—';
    const expire = expireText(a) || '—';
    const lastKa = lastKaText(a) || '—';
    const mins = intervalMinutes(a);
    return `
      <div class="card mini-card" data-key="${esc(key)}" data-act="open" role="button" tabindex="0" draggable="true" aria-label="查看账号详情，拖动调整位置">
        <div class="mini-top">
          <div class="card-title">
            <div class="label" title="${esc(a.label || '')}">${esc(a.label || a.id)}</div>
            <div class="user">${esc(a.username || '未填写账号')}</div>
          </div>
          <div class="mini-top-right">
            <span class="drag-grip" title="按住卡片拖动调整位置" aria-hidden="true"><svg viewBox="0 0 8 14" width="8" height="14" fill="currentColor"><circle cx="2" cy="2" r="1.3"/><circle cx="6" cy="2" r="1.3"/><circle cx="2" cy="7" r="1.3"/><circle cx="6" cy="7" r="1.3"/><circle cx="2" cy="12" r="1.3"/><circle cx="6" cy="12" r="1.3"/></svg></span>
            <span class="badge ${ed.badge}">${ed.label}</span>
            <span class="mini-arrow" aria-hidden="true">›</span>
          </div>
        </div>
        <div class="mini-rows">
          <div class="mini-row"><span class="mini-k">状态：</span><span class="mini-v mini-badges">${loggedBadge(a)}${kaBadge(a)}</span></div>
          <div class="mini-row"><span class="mini-k">配置：</span><span class="mini-v" title="${esc(config)}">${esc(config)}</span></div>
          <div class="mini-row"><span class="mini-k">上次保活：</span><span class="mini-v" title="${esc(lastKa)}">${esc(lastKa)}</span></div>
          <div class="mini-row"><span class="mini-k">到期日期：</span><span class="mini-v" title="${esc(expire)}">${esc(expire)}</span></div>
          <div class="mini-row"><span class="mini-k">保活间隔：</span><span class="mini-v">每 ${mins} 分钟</span></div>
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
          </div>
          <div class="badges">
            <span class="badge ${ed.badge}">${ed.label}</span>
            ${loggedBadge(a)}
            ${kaBadge(a)}
          </div>
        </div>

        <div class="info-row">
          <span class="k">登录账号：</span><span class="v mono">${esc(a.username || '—')}</span>
        </div>

        <div class="info-row">
          <span class="k">账号用户名：</span><span class="v mono">${esc(cloudUsernameText(a) || '—')}</span>
        </div>

        <div class="info-row">
          <span class="k">桌面：</span>${desktopControl(a)}
          ${logged ? '<button class="btn btn-sm" data-act="desktops">刷新桌面</button>' : ''}
        </div>

        ${specsHtml(a)}

        <div class="info-row">
          <span class="k">上次保活：</span><span class="v">${esc(lastSuccess || '暂无')}</span>
          ${rounds ? `<span class="k">第</span><span class="v">${rounds}</span><span class="k">轮</span>` : ''}
          ${lastUp ? `<span class="v">${lastUp}</span>` : ''}
        </div>

        <div class="ka-row">
          <label>保活间隔：</label>
          <input class="iv" type="number" min="1" step="1" data-role="interval" value="${intervalMinutes(a)}">
          <label>分钟</label>
          <button class="btn btn-sm" data-act="save-interval">保存间隔</button>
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

  function renderStats() {
    const accs = state.accounts;
    const total = accs.length;
    const running = accs.filter((a) => a.keepalive && a.keepalive.running).length;
    const logged = accs.filter((a) => a.logged_in).length;
    const pub = accs.filter((a) => a.edition === 'public').length;
    const ent = total - pub;
    const ts = state.todayStats || { success: 0, failure: 0 };
    $('#stats').innerHTML =
      `<span class="stat-chip">账号 <b>${total}</b></span>` +
      `<span class="stat-chip">已登录 <b>${logged}</b></span>` +
      `<span class="stat-chip green">保活运行 <b>${running}</b></span>` +
      `<button type="button" class="stat-chip green clickable" data-global="successes" title="点击查看今日保活成功的账号">今日成功 <b>${ts.success || 0}</b></button>` +
      `<button type="button" class="stat-chip red clickable" data-global="failures" title="点击查看今日保活失败的账号">今日失败 <b>${ts.failure || 0}</b></button>` +
      `<span class="stat-chip">公众版 <b>${pub}</b></span>` +
      `<span class="stat-chip">政企版 <b>${ent}</b></span>`;
    $('#empty').hidden = total !== 0;
  }

  function renderDetail() {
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
    $$('.modal-mask').forEach((m) => { if (!m.hidden && m.id !== 'mDetail') closeModal(m.id); });
    const key = keyOf(acc);
    state.detailKey = key;
    renderDetail();
    openModal('mDetail');
    if (acc.logged_in && !Object.keys(desktopInfoOf(acc)).length && !state.desktopCache.get(key)) {
      syncDesktopInfo(acc, acc.instance_id || '').then(() => {
        if (state.detailKey === key) renderDetail();
      }).catch(() => {});
    }
    if (acc.logged_in && !acc.cloud_username) {
      doRefreshUserInfo(acc, null, true).catch(() => {});
    }
  }

  function renderAll() {
    renderStats();
    const grid = $('#grid');
    grid.innerHTML = state.accounts.map(renderMiniCard).join('');
    if (state.detailKey) renderDetail();
    const fm = $('#mFailures');
    if (fm && !fm.hidden) renderFailures();
    const sm = $('#mSuccesses');
    if (sm && !sm.hidden) renderSuccesses();
  }

  function renderStatAccounts(kind) {
    const isSuccess = kind === 'success';
    const body = $(isSuccess ? '#successesBody' : '#failuresBody');
    if (!body) return;
    const ts = state.todayStats || { success: 0, failure: 0, success_accounts: [], failure_accounts: [] };
    const listKey = isSuccess ? 'success_accounts' : 'failure_accounts';
    const totalKey = isSuccess ? 'success' : 'failure';
    const list = Array.isArray(ts[listKey]) ? ts[listKey] : [];
    const total = Number(ts[totalKey]) || 0;
    const word = isSuccess ? '成功' : '失败';
    if (!list.length) {
      body.innerHTML = `<div class="failures-empty">${total > 0
        ? `今日累计有保活${word}次数，但这台服务器尚未记录到具体账号明细（升级前的记录无法回溯）。`
        : `今日暂无账号保活${word}记录。`}</div>`;
      return;
    }
    body.innerHTML =
      `<div class="failures-summary">今日累计${word} <b>${total}</b> 次，涉及 <b>${list.length}</b> 个账号</div>` +
      `<div class="failure-list">` + list.map((item) => {
        const key = item.key || `${item.edition || ''}:${item.id || ''}`;
        const acc = findAccByKey(key);
        const edition = (acc && acc.edition) || item.edition || '';
        const ed = ED[edition] || { label: edition || '账号', badge: '' };
        const label = (acc && acc.label) || item.label || item.id || '未知账号';
        const username = (acc && acc.username) || item.username || '';
        const cloud = (acc && acc.cloud_username) || item.cloud_username || '';
        const count = Number(item.count) || 0;
        const lastTime = item.last_time || '';
        const lastResult = item.last_result || '';
        const lastError = item.last_error || '';
        const sub = [username, cloud].filter(Boolean).join(' · ');
        const detail = isSuccess
          ? (lastResult ? `<div class="success-result">运行时长：${esc(lastResult)}</div>` : '')
          : (lastError ? `<div class="failure-err">${esc(lastError)}</div>` : '');
        return `<div class="failure-item">
          <div class="failure-head">
            <div class="card-title">
              <div class="label">${esc(label)}</div>
              <div class="user">${esc(sub || '未填写账号')}</div>
            </div>
            <div class="failure-meta">
              <span class="badge ${ed.badge}">${esc(ed.label)}</span>
              <span class="${isSuccess ? 'success-count' : 'failure-count'}">${word} ${count} 次</span>
            </div>
          </div>
          <div class="failure-detail">
            <span>最后${word}：${esc(lastTime || '—')}</span>
            ${detail}
          </div>
        </div>`;
      }).join('') + `</div>`;
  }

  function renderFailures() { renderStatAccounts('failure'); }
  function renderSuccesses() { renderStatAccounts('success'); }

  function openStatAccounts(kind) {
    const isSuccess = kind === 'success';
    const modalId = isSuccess ? 'mSuccesses' : 'mFailures';
    const render = isSuccess ? renderSuccesses : renderFailures;
    closeDetailIfOpen();
    render();
    openModal(modalId);
    refreshAccounts().then(() => {
      const m = $('#' + modalId);
      if (m && !m.hidden) render();
    }).catch(() => {});
  }

  function openFailures() { openStatAccounts('failure'); }
  function openSuccesses() { openStatAccounts('success'); }

  // ---------------------------------------------------------------- 模态框
  function openModal(id) { $('#' + id).hidden = false; }
  function closeModal(id) {
    const m = $('#' + id);
    if (m) m.hidden = true;
    if (id === 'mDetail') {
      state.detailKey = null;
      const body = $('#detailBody');
      if (body) body.innerHTML = '';
    }
  }

  // 打开其他弹窗前先收起账号详情，避免两个窗口重叠
  function closeDetailIfOpen() {
    const dm = $('#mDetail');
    if (dm && !dm.hidden) closeModal('mDetail');
  }

  document.addEventListener('click', (ev) => {
    const c = ev.target.closest('[data-close]');
    if (c) { closeModal(c.dataset.close); return; }
    const g = ev.target.closest('[data-global]');
    if (!g) return;
    const act = g.dataset.global;
    if (act === 'add') openAdd();
    if (act === 'notify') openNotify();
    if (act === 'successes') openSuccesses();
    if (act === 'failures') openFailures();
    if (act === 'pwd') {
      closeDetailIfOpen();
      $('#pwdOld').value = '';
      $('#pwdNew').value = '';
      $('#pwdNew2').value = '';
      $('#pwdErr').textContent = '';
      openModal('mPwd');
    }
    if (act === 'logout') doLogout();
  });

  // 添加账号、短信验证窗口：只能通过关闭/取消按钮退出，点遮罩和按 Esc 均不关闭
  const STRICT_CLOSE_MODALS = new Set(['mAdd', 'mSms']);

  $$('.modal-mask').forEach((m) => m.addEventListener('mousedown', (ev) => {
    if (ev.target === m && !STRICT_CLOSE_MODALS.has(m.id)) closeModal(m.id);
  }));

  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') {
      $$('.modal-mask').forEach((m) => {
        if (!m.hidden && !STRICT_CLOSE_MODALS.has(m.id)) closeModal(m.id);
      });
    }
  });

  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Enter' && ev.key !== ' ') return;
    const card = ev.target.closest && ev.target.closest('.mini-card[data-act="open"]');
    if (!card) return;
    ev.preventDefault();
    card.click();
  });

  // ---------------------------------------------------------------- 账号操作
  async function doLogin(acc, btn) {
    return runBtn(btn, async () => {
      const r = await api(`${apiBase(acc.edition)}/accounts/${encodeURIComponent(acc.id)}/login`, { method: 'POST', body: {} });
      handleLoginResult(acc, r);
    });
  }

  function handleLoginResult(acc, r) {
    if (!r) { toast('无响应', 'err'); return; }
    if (r.status === 'success') {
      toast(`「${acc.label}」登录成功`, 'ok');
      refreshAccounts();
      return;
    }
    if (r.status === 'need_sms') {
      openSms(acc, r.mobile || '', r.login_type || 'device_trust', r.message || '需要短信验证');
      return;
    }
    toast(`登录失败: ${r.error || '未知错误'}`, 'err', 5000);
    refreshAccounts();
  }

  async function doRefreshUserInfo(acc, btn, silent = false) {
    const key = keyOf(acc);
    const path = acc.edition === 'public'
      ? `/api/p/accounts/${encodeURIComponent(acc.id)}/refresh-user-info`
      : `/api/e/accounts/${encodeURIComponent(acc.id)}/refresh-user-info`;
    const work = async () => {
      const r = await api(path, { method: 'POST', body: {} });
      if (r && r.ok) {
        if (r.account) {
          const idx = state.accounts.findIndex((x) => keyOf(x) === key);
          if (idx >= 0) {
            state.accounts[idx] = { ...state.accounts[idx], ...r.account, edition: acc.edition };
            state.lastSnap = JSON.stringify(state.accounts);
          }
        }
        if (state.detailKey === key) renderDetail();
        if (!silent) toast('账号用户名已刷新', 'ok');
      } else if (!silent) {
        toast(`刷新用户名失败: ${(r && r.error) || '未知错误'}`, 'err', 5000);
      }
      return r;
    };
    return btn ? runBtn(btn, work) : work();
  }

  async function doListDesktops(acc, btn) {
    return runBtn(btn, async () => {
      const r = await api(`${apiBase(acc.edition)}/accounts/${encodeURIComponent(acc.id)}/desktops`);
      if (r && r.ok) {
        const key = keyOf(acc);
        const list = r.desktops || [];
        state.desktopCache.set(key, list);
        if (list.length) {
          const cur = state.selected.get(key) || acc.instance_id || '';
          const match = list.find((d) => d.instance_id === cur) || list[0];
          if (match) {
            state.selected.set(key, match.instance_id || cur);
            if (match.info && Object.keys(match.info).length) {
              await saveDesktopInfo(acc, { ...match.info, instance_id: match.instance_id || '' });
            }
          }
        }
        if (list.length) toast(`「${acc.label}」查到 ${list.length} 台桌面`, 'ok');
        else toast(`「${acc.label}」账号下没有桌面`, 'err');
        renderAll();
      } else {
        toast(`刷新桌面失败: ${(r && r.error) || '未知错误'}`, 'err', 5000);
      }
    });
  }

  async function doStartKa(acc, card, btn) {
    const sel = card.querySelector('select[data-role="desk"]');
    const ivEl = card.querySelector('input[data-role="interval"]');
    let instance_id = '';
    let machine_id = '';
    if (sel && sel.value) {
      instance_id = sel.value;
      const opt = sel.options[sel.selectedIndex];
      machine_id = (opt && opt.dataset.machine) || '';
    }
    let interval = 300;
    if (ivEl && ivEl.value) {
      const mins = parseFloat(ivEl.value);
      if (!Number.isFinite(mins) || mins < 1) {
        toast('保活间隔至少 1 分钟', 'err');
        return undefined;
      }
      interval = Math.round(mins * 60);
    }
    return runBtn(btn, async () => {
      const r = await api(`${apiBase(acc.edition)}/accounts/${encodeURIComponent(acc.id)}/keepalive/start`, {
        method: 'POST', body: { instance_id, machine_id, interval },
      });
      if (r && r.ok) {
        toast(`「${acc.label}」保活已启动`, 'ok');
        const key = keyOf(acc);
        const ds = state.desktopCache.get(key) || [];
        const target = ds.find((d) => d.instance_id === instance_id) || ds[0];
        if (target && target.info && Object.keys(target.info).length) {
          await saveDesktopInfo(acc, { ...target.info, instance_id: target.instance_id || '' });
        } else {
          await syncDesktopInfo(acc, instance_id || acc.instance_id || '');
        }
      } else toast(`启动失败: ${(r && r.error) || '未知错误'}`, 'err', 5000);
      refreshAccounts();
    });
  }

  async function doSaveInterval(acc, card, btn) {
    const ivEl = card.querySelector('input[data-role="interval"]');
    if (!ivEl) return undefined;
    const mins = parseFloat(ivEl.value);
    if (!Number.isFinite(mins) || mins < 1) {
      toast('保活间隔至少 1 分钟', 'err');
      return undefined;
    }
    const interval = Math.round(mins * 60);
    const oldInterval = Number(acc.keepalive_interval || 0);
    const changed = interval !== oldInterval;
    const running = !!(acc.keepalive && acc.keepalive.running);
    const key = keyOf(acc);
    state.intervalSavingKey = key;
    ivEl.disabled = true;
    return runBtn(btn, async () => {
      try {
        const r = await api(`${apiBase(acc.edition)}/accounts/${encodeURIComponent(acc.id)}`, {
          method: 'PATCH', body: { keepalive_interval: interval },
        });
        if (r && r.ok) {
          acc.keepalive_interval = interval;
          if (r.warning) toast(r.warning, 'err', 6000);
          else if (!changed) toast(`「${acc.label}」保活间隔保持不变（${Math.round(interval / 60)} 分钟）`, 'ok', 3000);
          else toast(`「${acc.label}」保活间隔已更新为 ${Math.round(interval / 60)} 分钟${running ? '，并按新间隔重启保活' : ''}`, 'ok', 4500);
        } else {
          toast(`修改保活间隔失败: ${(r && r.error) || '未知错误'}`, 'err', 5000);
          ivEl.value = intervalMinutes(acc);
        }
      } finally {
        state.intervalSavingKey = null;
        ivEl.disabled = false;
      }
      refreshAccounts();
    });
  }

  async function doStopKa(acc, btn) {
    return runBtn(btn, async () => {
      const r = await api(`${apiBase(acc.edition)}/accounts/${encodeURIComponent(acc.id)}/keepalive/stop`, { method: 'POST', body: {} });
      if (r && r.ok) toast(`「${acc.label}」保活已停止`, 'ok');
      else toast(`停止失败: ${(r && r.error) || '未知错误'}`, 'err');
      refreshAccounts();
    });
  }

  async function doToggleAka(acc, btn) {
    const running = !!(acc.account_keepalive && acc.account_keepalive.running);
    const path = running ? 'account-keepalive/stop' : 'account-keepalive/start';
    return runBtn(btn, async () => {
      const r = await api(`${apiBase(acc.edition)}/accounts/${encodeURIComponent(acc.id)}/${path}`, {
        method: 'POST', body: running ? {} : { interval: Number(acc.account_keepalive_interval || 300) },
      });
      if (r && r.ok) toast(running ? '账号保活已停止' : '账号保活已启动', 'ok');
      else if (r && r.error) toast(r.error, 'err');
      refreshAccounts();
    });
  }

  async function doDelete(acc) {
    if (!confirm(`确定删除账号「${acc.label}」？将同时停止保活并删除本地保存的凭证。`)) return;
    const r = await api(`${apiBase(acc.edition)}/accounts/${encodeURIComponent(acc.id)}`, { method: 'DELETE' });
    if (r && r.ok) {
      const key = keyOf(acc);
      state.desktopCache.delete(key);
      state.openLogs.delete(key);
      state.logScroll.delete(key);
      delete state.desktopInfo[key];
      toast('已删除', 'ok');
    } else {
      toast(`删除失败: ${(r && r.error) || '未知错误'}`, 'err');
    }
    refreshAccounts();
  }

  // 卡片 / 详情内事件委托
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
    if (act === 'open') {
      if (Date.now() < state.suppressCardClickUntil) return;
      openDetail(acc);
    }
    else if (act === 'login') doLogin(acc, btn);
    else if (act === 'desktops') doListDesktops(acc, btn);
    else if (act === 'start-ka') doStartKa(acc, card, btn);
    else if (act === 'save-interval') doSaveInterval(acc, card, btn);
    else if (act === 'stop-ka') doStopKa(acc, btn);
    else if (act === 'toggle-aka') doToggleAka(acc, btn);
    else if (act === 'logs') doToggleLogs(acc);
    else if (act === 'edit') openEdit(acc);
    else if (act === 'delete') doDelete(acc);
  });

  // 桌面下拉选择记忆
  document.addEventListener('change', (ev) => {
    const sel = ev.target.closest('select[data-role="desk"]');
    if (!sel) return;
    const card = sel.closest('[data-key]');
    if (!card) return;
    const key = card.dataset.key;
    state.selected.set(key, sel.value);
    const sep = key.indexOf(':');
    const acc = findAcc(key.slice(0, sep), key.slice(sep + 1));
    if (!acc || !acc.logged_in) return;
    const ds = state.desktopCache.get(key) || [];
    const d = ds.find((x) => x.instance_id === sel.value);
    if (d && d.info && Object.keys(d.info).length) {
      saveDesktopInfo(acc, { ...d.info, instance_id: d.instance_id || '' }).then(() => renderAll());
    }
  });

  // 卡片拖拽排序：拖动调整显示位置并保存到后端
  async function saveCardOrder(order) {
    const r = await api('/api/panel/card-order', { method: 'POST', body: { order } });
    if (!r || !r.ok) toast(`卡片顺序保存失败: ${(r && r.error) || '未知错误'}`, 'err');
  }

  function finishCardDrag() {
    if (!state.draggingKey) return;
    state.draggingKey = null;
    state.suppressCardClickUntil = Date.now() + 350;
    $$('.mini-card.dragging', $('#grid')).forEach((c) => c.classList.remove('dragging'));
    const order = $$('.mini-card', $('#grid')).map((c) => c.dataset.key).filter(Boolean);
    if (!order.length) return;
    state.cardOrder = order;
    state.cardOrderSnap = JSON.stringify(order);
    state.accounts = applyCardOrder(state.accounts, order);
    saveCardOrder(order);
    if (state.pendingRender) {
      state.pendingRender = false;
      renderAll();
    }
  }

  (function bindCardDrag() {
    const gridEl = $('#grid');
    if (!gridEl) return;
    gridEl.addEventListener('dragstart', (ev) => {
      const card = ev.target.closest && ev.target.closest('.mini-card');
      if (!card || !card.dataset.key) return;
      state.draggingKey = card.dataset.key;
      state.suppressCardClickUntil = Date.now() + 350;
      card.classList.add('dragging');
      try {
        ev.dataTransfer.effectAllowed = 'move';
        ev.dataTransfer.setData('text/plain', card.dataset.key);
      } catch (e) {}
    });
    gridEl.addEventListener('dragover', (ev) => {
      if (!state.draggingKey) return;
      ev.preventDefault();
      try { ev.dataTransfer.dropEffect = 'move'; } catch (e) {}
      const grid = $('#grid');
      const dragged = $$('.mini-card', grid).find((c) => c.dataset.key === state.draggingKey);
      if (!dragged) return;
      if (ev.target === grid) {
        if (grid.lastElementChild !== dragged) grid.appendChild(dragged);
        return;
      }
      const target = ev.target.closest && ev.target.closest('.mini-card');
      if (!target || target === dragged) return;
      const rect = target.getBoundingClientRect();
      const before = ev.clientX < rect.left + rect.width / 2;
      if (before) grid.insertBefore(dragged, target);
      else grid.insertBefore(dragged, target.nextSibling);
    });
    gridEl.addEventListener('drop', (ev) => {
      if (!state.draggingKey) return;
      ev.preventDefault();
      finishCardDrag();
    });
    gridEl.addEventListener('dragend', () => finishCardDrag());
  })();

  // 日志滚动位置：记录是否贴底，用户上滑查看历史时不强制拉回底部
  document.addEventListener('scroll', (ev) => {
    const box = ev.target;
    if (!box || !box.classList || !box.classList.contains('logbox')) return;
    const key = box.dataset.logbox;
    const nearBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 24;
    state.logScroll.set(key, { stick: nearBottom, top: box.scrollTop });
  }, true);

  // ---------------------------------------------------------------- 添加账号
  function openAdd() {
    closeDetailIfOpen();
    $('#addErr').textContent = '';
    $('#addLabel').value = '';
    $('#addUser').value = '';
    $('#addPass').value = '';
    const first = $('input[name="addEdition"][value="public"]');
    if (first) first.checked = true;
    $$('#addEditionRow .radio-card').forEach((l) => l.classList.toggle('active', l.dataset.edition === 'public'));
    openModal('mAdd');
    setTimeout(() => $('#addUser').focus(), 30);
  }

  $('#addEditionRow').addEventListener('change', () => {
    $$('#addEditionRow .radio-card').forEach((l) => {
      const inp = l.querySelector('input');
      l.classList.toggle('active', !!(inp && inp.checked));
    });
  });

  $('#addSubmit').addEventListener('click', async (ev) => {
    const checked = $('input[name="addEdition"]:checked');
    const edition = (checked && checked.value) || 'public';
    const label = $('#addLabel').value.trim();
    const username = $('#addUser').value.trim();
    const password = $('#addPass').value;
    const errEl = $('#addErr');
    errEl.textContent = '';
    if (!username || !password) { errEl.textContent = '请填写云电脑账号和密码'; return; }
    await runBtn(ev.currentTarget, async () => {
      const r = await api(`${apiBase(edition)}/accounts`, { method: 'POST', body: { edition, label, username, password } });
      if (!r || !r.ok) { errEl.textContent = (r && r.error) || '创建失败'; return; }
      const created = r.account || {};
      const newId = created.id;
      if (!newId) { errEl.textContent = '创建成功但未返回账号 ID'; return; }
      closeModal('mAdd');
      $('#addLabel').value = '';
      $('#addUser').value = '';
      $('#addPass').value = '';
      toast('账号已创建，正在登录…', 'ok');
      await refreshAccounts();
      const live = findAcc(edition, newId) || { ...created, edition, id: newId, label: created.label || label || username };
      const lr = await api(`${apiBase(edition)}/accounts/${encodeURIComponent(newId)}/login`, { method: 'POST', body: {} });
      handleLoginResult(live, lr);
    });
  });

  // ---------------------------------------------------------------- 短信验证
  function openSms(acc, mobile, loginType, message) {
    closeDetailIfOpen();
    state.sms = { edition: acc.edition, id: acc.id, login_type: loginType };
    $('#smsTitle').textContent = `${ED[acc.edition].label} · 短信验证`;
    $('#smsMsg').textContent = message || '需要短信验证，请先点击“发送验证码”。';
    $('#smsMobile').value = mobile || '';
    $('#smsCode').value = '';
    $('#smsErr').textContent = '';
    $('#smsSendHint').textContent = '';
    openModal('mSms');
    setTimeout(() => $('#smsCode').focus(), 30);
  }

  $('#smsSend').addEventListener('click', async (ev) => {
    const s = state.sms;
    if (!s) return;
    const mobile = $('#smsMobile').value.trim();
    if (!mobile) { $('#smsErr').textContent = '请输入手机号'; return; }
    $('#smsErr').textContent = '';
    await runBtn(ev.currentTarget, async () => {
      const r = await api(`${apiBase(s.edition)}/accounts/${encodeURIComponent(s.id)}/send-sms`, { method: 'POST', body: { mobile } });
      if (r && r.ok) {
        $('#smsSendHint').textContent = ' 已发送，请查收短信';
        toast('验证码已发送', 'ok');
      } else {
        $('#smsErr').textContent = (r && r.error) || '发送失败';
      }
    });
  });

  $('#smsVerify').addEventListener('click', async (ev) => {
    const s = state.sms;
    if (!s) return;
    const mobile = $('#smsMobile').value.trim();
    const code = $('#smsCode').value.trim();
    if (!code) { $('#smsErr').textContent = '请输入短信验证码'; return; }
    $('#smsErr').textContent = '';
    await runBtn(ev.currentTarget, async () => {
      const r = await api(`${apiBase(s.edition)}/accounts/${encodeURIComponent(s.id)}/verify-sms`, {
        method: 'POST', body: { mobile, code, login_type: s.login_type },
      });
      if (r && r.status === 'success') {
        closeModal('mSms');
        state.sms = null;
        toast('短信验证成功，已登录', 'ok');
        refreshAccounts();
      } else {
        $('#smsErr').textContent = (r && (r.error || r.message)) || '验证失败';
      }
    });
  });

  // ---------------------------------------------------------------- 编辑账号
  function openEdit(acc) {
    closeDetailIfOpen();
    state.edit = { edition: acc.edition, id: acc.id };
    $('#editTitle').textContent = `编辑账号 · ${acc.label}`;
    $('#editLabel').value = acc.label || '';
    $('#editPass').value = '';
    $('#editInterval').value = Math.max(1, Math.round(Number(acc.keepalive_interval || 300) / 60));
    $('#editErr').textContent = '';
    openModal('mEdit');
  }

  $('#editSave').addEventListener('click', async (ev) => {
    const e = state.edit;
    if (!e) return;
    const row = $('#editInterval').value.trim();
    const mins = row ? parseFloat(row) : 5;
    if (!Number.isFinite(mins) || mins < 1) { $('#editErr').textContent = '保活间隔至少 1 分钟'; return; }
    const interval = Math.round(mins * 60);
    const body = { label: $('#editLabel').value.trim(), keepalive_interval: interval };
    const pw = $('#editPass').value;
    if (pw) body.password = pw;
    await runBtn(ev.currentTarget, async () => {
      const r = await api(`${apiBase(e.edition)}/accounts/${encodeURIComponent(e.id)}`, { method: 'PATCH', body });
      if (r && r.ok) {
        closeModal('mEdit');
        state.edit = null;
        if (r.warning) toast(r.warning, 'err', 6000);
        else toast('已保存', 'ok');
        refreshAccounts();
      } else {
        $('#editErr').textContent = (r && r.error) || '保存失败';
      }
    });
  });

  // ---------------------------------------------------------------- 修改管理密码
  $('#pwdSave').addEventListener('click', async (ev) => {
    const oldPw = $('#pwdOld').value;
    const n1 = $('#pwdNew').value;
    const n2 = $('#pwdNew2').value;
    const errEl = $('#pwdErr');
    errEl.textContent = '';
    if (n1.length < 6) { errEl.textContent = '新密码至少 6 位'; return; }
    if (n1 !== n2) { errEl.textContent = '两次输入的新密码不一致'; return; }
    await runBtn(ev.currentTarget, async () => {
      const r = await api('/api/panel/change-password', { method: 'POST', body: { old: oldPw, new: n1 } });
      if (r && r.ok) {
        closeModal('mPwd');
        toast('管理密码已修改', 'ok');
      } else {
        errEl.textContent = (r && r.error) || '修改失败';
      }
    });
  });

  // ---------------------------------------------------------------- 企业微信通知设置
  async function openNotify() {
    closeDetailIfOpen();
    $('#notifyErr').textContent = '';
    $('#notifyWebhook').value = '';
    $('#notifyHint').textContent = '加载中…';
    openModal('mNotify');
    const [r, st] = await Promise.all([api('/api/panel/notify'), api('/api/panel/settings')]);
    if (r && r.ok) {
      $('#notifyEnabled').checked = !!r.enabled;
      $('#notifyHint').textContent = r.configured
        ? `当前已配置（${r.webhook_hint}），留空保持不变`
        : '尚未配置，请粘贴企业微信群机器人 Webhook 地址';
      $('#expiryEnabled').checked = r.expiry_enabled !== false;
      $('#expiryDays').value = r.expiry_days != null ? r.expiry_days : 7;
      $('#expiryTime').value = r.expiry_time || '09:00';
    } else {
      $('#notifyHint').textContent = '读取配置失败';
      $('#notifyErr').textContent = (r && r.error) || '';
    }
    if (st && st.ok) {
      $('#logRetentionDays').value = st.log_retention_days || 7;
      $('#logCleanupHint').textContent = `上次清空：${st.last_log_cleanup || '—'}　下次清空：${st.next_log_cleanup || '—'}`;
    } else {
      $('#logCleanupHint').textContent = '';
    }
  }

  $('#notifySave').addEventListener('click', async (ev) => {
    const errEl = $('#notifyErr');
    errEl.textContent = '';
    const body = { enabled: $('#notifyEnabled').checked };
    const url = $('#notifyWebhook').value.trim();
    if (url) body.wecom_webhook = url;
    const days = parseFloat($('#logRetentionDays').value);
    if (!Number.isFinite(days) || days < 1 || days > 365) { errEl.textContent = '日志清空周期请填 1-365 之间的天数'; return; }
    const expDays = parseFloat($('#expiryDays').value);
    if (!Number.isFinite(expDays) || expDays < 0 || expDays > 365) { errEl.textContent = '提前提醒天数请填 0-365 之间的数字'; return; }
    const expTime = ($('#expiryTime').value || '').trim() || '09:00';
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(expTime)) { errEl.textContent = '每日通知时间格式应为 HH:MM'; return; }
    body.expiry_enabled = $('#expiryEnabled').checked;
    body.expiry_days = expDays;
    body.expiry_time = expTime;
    await runBtn(ev.currentTarget, async () => {
      const r = await api('/api/panel/notify', { method: 'POST', body });
      if (!r || !r.ok) { errEl.textContent = (r && r.error) || '保存失败'; return; }
      const r2 = await api('/api/panel/settings', { method: 'POST', body: { log_retention_days: days } });
      if (!r2 || !r2.ok) { errEl.textContent = (r2 && r2.error) || '日志设置保存失败'; return; }
      closeModal('mNotify');
      toast('通知与日志设置已保存', 'ok');
    });
  });

  $('#notifyTest').addEventListener('click', async (ev) => {
    const errEl = $('#notifyErr');
    errEl.textContent = '';
    await runBtn(ev.currentTarget, async () => {
      const r = await api('/api/panel/notify/test', { method: 'POST', body: {} });
      if (r && r.ok) toast('测试消息已发送，请查看企业微信群', 'ok');
      else errEl.textContent = (r && r.error) || '发送失败';
    });
  });

  // ---------------------------------------------------------------- 登录
  $('#loginForm').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const pw = $('#loginPw').value;
    const errEl = $('#loginErr');
    errEl.textContent = '';
    const btn = $('#loginBtn');
    btn.disabled = true;
    const r = await api('/api/panel/login', { method: 'POST', body: { password: pw } });
    btn.disabled = false;
    if (r && r.ok) {
      $('#loginPw').value = '';
      showApp();
      startApp();
    } else {
      errEl.textContent = (r && (r.error || r.message)) || '登录失败';
    }
  });

  // ---------------------------------------------------------------- 启动
  (async function boot() {
    const me = await api('/api/panel/me');
    if (me && me.authed) {
      showApp();
      startApp();
    } else {
      showLogin();
    }
  })();
})();
