import sys

sys.stdout.reconfigure(encoding="utf-8")

# ============================================================ index.html
p = "templates/index.html"
s = open(p, encoding="utf-8").read()
orig = s

s = s.replace(
    '<label>保活间隔（秒，最小 30）</label>\n        <input id="editInterval" type="number" min="30" step="30">',
    '<label>保活间隔（分钟，最小 1）</label>\n        <input id="editInterval" type="number" min="1" step="1">',
    1,
)

s = s.replace('<h3>企业微信掉线通知</h3>', '<h3>通知与日志设置</h3>', 1)
old_notify_hint = '<p class="modal-hint">账号登录态失效，或保活连续 2 轮失败时，通过企业微信群机器人推送告警；恢复后也会推送恢复通知。</p>'
new_notify_hint = '<p class="modal-hint">账号登录态失效，或保活连续 2 轮失败时，通过企业微信群机器人推送告警；恢复后也会推送恢复通知。日志默认每 7 天自动清空一次（全部账号）。</p>'
assert old_notify_hint in s
s = s.replace(old_notify_hint, new_notify_hint, 1)
old_webhook_field = '''        <p class="modal-hint" id="notifyHint"></p>
      </div>
      <div class="form-err" id="notifyErr"></div>'''
new_webhook_field = '''        <p class="modal-hint" id="notifyHint"></p>
      </div>
      <div class="field">
        <label>日志自动清空周期（天，默认 7）</label>
        <input id="logRetentionDays" type="number" min="1" max="365" step="1" value="7">
        <p class="modal-hint" id="logCleanupHint"></p>
      </div>
      <div class="form-err" id="notifyErr"></div>'''
assert old_webhook_field in s
s = s.replace(old_webhook_field, new_webhook_field, 1)
assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("index.html patched")

# ============================================================ app.js
p = "static/app.js"
s = open(p, encoding="utf-8").read()
orig = s

# state
old = """    openLogs: new Map(),     // key -> { since, buf: [] }
    sms: null,               // { edition, id, login_type }"""
new = """    openLogs: new Map(),     // key -> { since, buf: [] }
    logScroll: new Map(),    // key -> { stick: bool, top: number }
    desktopInfo: {},         // key -> specs/region/expiry (from /api/desktop-info)
    desktopInfoSnap: '',
    sms: null,               // { edition, id, login_type }"""
assert old in s
s = s.replace(old, new, 1)

# doLogout reset
old = """    state.openLogs.clear();
    state.desktopCache.clear();"""
new = """    state.openLogs.clear();
    state.logScroll.clear();
    state.desktopCache.clear();
    state.desktopInfo = {};
    state.desktopInfoSnap = '';"""
assert old in s
s = s.replace(old, new, 1)

# refreshAccounts: merge desktop-info
old = """  async function refreshAccounts() {
    const [p, e] = await Promise.all([api('/api/p/accounts'), api('/api/e/accounts')]);
    if ((p && p._unauth) || (e && e._unauth)) return;"""
new = """  async function refreshAccounts() {
    const [p, e, di] = await Promise.all([api('/api/p/accounts'), api('/api/e/accounts'), api('/api/desktop-info')]);
    if ((p && p._unauth) || (e && e._unauth)) return;
    if (di && di.ok && di.info && typeof di.info === 'object') {
      const ds = JSON.stringify(di.info);
      if (ds !== state.desktopInfoSnap) {
        state.desktopInfoSnap = ds;
        state.desktopInfo = di.info;
        requestRender();
      }
    }"""
assert old in s
s = s.replace(old, new, 1)

# appendLogs: respect stick state
old = """  function appendLogs(key, logs) {
    $$('.logbox').forEach((box) => {
      if (box.dataset.logbox !== key) return;
      const nearBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
      box.insertAdjacentHTML('beforeend', logs.map(fmtLog).join(''));
      if (nearBottom) box.scrollTop = box.scrollHeight;
    });
  }"""
new = """  function appendLogs(key, logs) {
    const sc = state.logScroll.get(key) || { stick: true, top: 0 };
    $$('.logbox').forEach((box) => {
      if (box.dataset.logbox !== key) return;
      const stick = sc.stick !== false;
      const prevTop = box.scrollTop;
      box.insertAdjacentHTML('beforeend', logs.map(fmtLog).join(''));
      if (stick) box.scrollTop = box.scrollHeight;
      else box.scrollTop = prevTop;
    });
  }"""
assert old in s
s = s.replace(old, new, 1)

# doToggleLogs: init scroll state
old = """  function doToggleLogs(acc) {
    const key = keyOf(acc);
    if (state.openLogs.has(key)) {
      state.openLogs.delete(key);
      renderAll();
      return;
    }
    state.openLogs.set(key, { since: 0, buf: [] });
    renderAll();
    pollLogs();
  }"""
new = """  function doToggleLogs(acc) {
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
  }"""
assert old in s
s = s.replace(old, new, 1)

# insert helpers before desktopControl
old = """  function desktopControl(a) {"""
new = """  function specsHtml(a) {
    const key = keyOf(a);
    const info = state.desktopInfo[key];
    if (!info) {
      if (a.logged_in && (a.instance_id || a.machine_name)) {
        return '<div class="spec-empty">桌面配置 / 地区 / 到期：点「刷新桌面」后自动显示</div>';
      }
      return '';
    }
    const region = info.pool_name || info.region_code || '';
    const parts = [];
    if (info.cpu || info.mem) parts.push(`${info.cpu || '?'}核${info.mem || '?'}G`);
    if (info.sys_disk) parts.push(`系统盘 ${info.sys_disk}G`);
    if (info.data_disk) parts.push(`数据盘 ${info.data_disk}G`);
    if (info.os) parts.push(info.os);
    const config = parts.join(' · ');
    let expire = '';
    if (info.expire_at) {
      expire = String(info.expire_at);
      const ts = Number(info.expire_ts || 0);
      if (ts) {
        const days = Math.ceil((ts - Date.now()) / 86400000);
        expire += days >= 0 ? `（剩 ${days} 天）` : '（已到期）';
      }
    }
    const items = [];
    if (region) items.push(`<div class="spec-item"><span class="spec-k">地区</span><span class="spec-v" title="${esc(region)}">${esc(region)}</span></div>`);
    if (info.resource_version) items.push(`<div class="spec-item"><span class="spec-k">版本</span><span class="spec-v" title="${esc(info.resource_version)}">${esc(info.resource_version)}</span></div>`);
    if (expire) items.push(`<div class="spec-item full"><span class="spec-k">到期</span><span class="spec-v" title="${esc(expire)}">${esc(expire)}</span></div>`);
    if (config) items.push(`<div class="spec-item full"><span class="spec-k">配置</span><span class="spec-v" title="${esc(config)}">${esc(config)}</span></div>`);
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

  function desktopControl(a) {"""
assert old in s
s = s.replace(old, new, 1)

# renderCard: insert specsHtml after info-row; interval minutes
old = """        <div class="info-row">
          <span class="k">桌面</span>${desktopControl(a)}
          ${logged ? '<button class="btn btn-sm" data-act="desktops">刷新桌面</button>' : ''}
        </div>

        <div class="ka-row">
          <label>间隔</label>
          <input class="iv" type="number" min="30" step="30" data-role="interval" value="${Number(a.keepalive_interval || 300)}">
          <label>秒</label>"""
new = """        <div class="info-row">
          <span class="k">桌面</span>${desktopControl(a)}
          ${logged ? '<button class="btn btn-sm" data-act="desktops">刷新桌面</button>' : ''}
        </div>

        ${specsHtml(a)}

        <div class="ka-row">
          <label>间隔</label>
          <input class="iv" type="number" min="1" step="1" data-role="interval" value="${Math.max(1, Math.round(Number(a.keepalive_interval || 300) / 60))}">
          <label>分钟</label>"""
assert old in s
s = s.replace(old, new, 1)

# renderAll: restore scroll per logbox
old = """  function renderAll() {
    renderStats();
    const grid = $('#grid');
    grid.innerHTML = state.accounts.map(renderCard).join('');
    $$('.logbox', grid).forEach((box) => { box.scrollTop = box.scrollHeight; });
  }"""
new = """  function renderAll() {
    renderStats();
    const grid = $('#grid');
    grid.innerHTML = state.accounts.map(renderCard).join('');
    $$('.logbox', grid).forEach((box) => {
      const key = box.dataset.logbox;
      const sc = state.logScroll.get(key) || { stick: true, top: 0 };
      box.scrollTop = sc.stick === false ? (sc.top || 0) : box.scrollHeight;
    });
  }"""
assert old in s
s = s.replace(old, new, 1)

# doListDesktops: persist selected desktop info
old = """      if (r && r.ok) {
        const key = keyOf(acc);
        state.desktopCache.set(key, r.desktops || []);
        if ((r.desktops || []).length) toast(`「${acc.label}」查到 ${r.desktops.length} 台桌面`, 'ok');
        else toast(`「${acc.label}」账号下没有桌面`, 'err');
        renderAll();"""
new = """      if (r && r.ok) {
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
        renderAll();"""
assert old in s
s = s.replace(old, new, 1)

# doStartKa: minutes + sync desktop info
old = """    let interval = 300;
    if (ivEl && ivEl.value) {
      interval = parseInt(ivEl.value, 10);
      if (!Number.isFinite(interval) || interval < 30) {
        toast('保活间隔至少 30 秒', 'err');
        return undefined;
      }
    }
    return runBtn(btn, async () => {
      const r = await api(`${apiBase(acc.edition)}/accounts/${encodeURIComponent(acc.id)}/keepalive/start`, {
        method: 'POST', body: { instance_id, machine_id, interval },
      });
      if (r && r.ok) toast(`「${acc.label}」保活已启动`, 'ok');
      else toast(`启动失败: ${(r && r.error) || '未知错误'}`, 'err', 5000);
      refreshAccounts();
    });"""
new = """    let interval = 300;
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
    });"""
assert old in s
s = s.replace(old, new, 1)

# change handler: persist selected desktop info
old = """  // 桌面下拉选择记忆
  $('#grid').addEventListener('change', (ev) => {
    const sel = ev.target.closest('select[data-role="desk"]');
    if (!sel) return;
    const card = sel.closest('[data-key]');
    if (card) state.selected.set(card.dataset.key, sel.value);
  });"""
new = """  // 桌面下拉选择记忆
  $('#grid').addEventListener('change', (ev) => {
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

  // 日志滚动位置：记录是否贴底，用户上滑查看历史时不强制拉回底部
  $('#grid').addEventListener('scroll', (ev) => {
    const box = ev.target;
    if (!box || !box.classList || !box.classList.contains('logbox')) return;
    const key = box.dataset.logbox;
    const nearBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 24;
    state.logScroll.set(key, { stick: nearBottom, top: box.scrollTop });
  }, true);"""
assert old in s
s = s.replace(old, new, 1)

# openEdit & editSave -> minutes
old = """    $('#editInterval').value = acc.keepalive_interval || 300;"""
new = """    $('#editInterval').value = Math.max(1, Math.round(Number(acc.keepalive_interval || 300) / 60));"""
assert old in s
s = s.replace(old, new, 1)

old = """    const row = $('#editInterval').value.trim();
    const interval = row ? parseInt(row, 10) : 300;
    if (!Number.isFinite(interval) || interval < 30) { $('#editErr').textContent = '保活间隔至少 30 秒'; return; }
    const body = { label: $('#editLabel').value.trim(), keepalive_interval: interval };"""
new = """    const row = $('#editInterval').value.trim();
    const mins = row ? parseFloat(row) : 5;
    if (!Number.isFinite(mins) || mins < 1) { $('#editErr').textContent = '保活间隔至少 1 分钟'; return; }
    const interval = Math.round(mins * 60);
    const body = { label: $('#editLabel').value.trim(), keepalive_interval: interval };"""
assert old in s
s = s.replace(old, new, 1)

# openNotify: also load settings
old = """    const r = await api('/api/panel/notify');
    if (r && r.ok) {
      $('#notifyEnabled').checked = !!r.enabled;
      $('#notifyHint').textContent = r.configured
        ? `当前已配置（${r.webhook_hint}），留空保持不变`
        : '尚未配置，请粘贴企业微信群机器人 Webhook 地址';
    } else {
      $('#notifyHint').textContent = '读取配置失败';
      $('#notifyErr').textContent = (r && r.error) || '';
    }
  }"""
new = """    const [r, st] = await Promise.all([api('/api/panel/notify'), api('/api/panel/settings')]);
    if (r && r.ok) {
      $('#notifyEnabled').checked = !!r.enabled;
      $('#notifyHint').textContent = r.configured
        ? `当前已配置（${r.webhook_hint}），留空保持不变`
        : '尚未配置，请粘贴企业微信群机器人 Webhook 地址';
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
  }"""
assert old in s
s = s.replace(old, new, 1)

# notifySave: also save settings
old = """  $('#notifySave').addEventListener('click', async (ev) => {
    const body = { enabled: $('#notifyEnabled').checked };
    const url = $('#notifyWebhook').value.trim();
    if (url) body.wecom_webhook = url;
    const errEl = $('#notifyErr');
    errEl.textContent = '';
    await runBtn(ev.currentTarget, async () => {
      const r = await api('/api/panel/notify', { method: 'POST', body });
      if (r && r.ok) {
        closeModal('mNotify');
        toast('通知设置已保存', 'ok');
      } else {
        errEl.textContent = (r && r.error) || '保存失败';
      }
    });
  });"""
new = """  $('#notifySave').addEventListener('click', async (ev) => {
    const body = { enabled: $('#notifyEnabled').checked };
    const url = $('#notifyWebhook').value.trim();
    if (url) body.wecom_webhook = url;
    const days = parseFloat($('#logRetentionDays').value);
    if (!Number.isFinite(days) || days < 1 || days > 365) { $('#notifyErr').textContent = '日志清空周期请填 1-365 之间的天数'; return; }
    const errEl = $('#notifyErr');
    errEl.textContent = '';
    await runBtn(ev.currentTarget, async () => {
      const r = await api('/api/panel/notify', { method: 'POST', body });
      if (!r || !r.ok) { errEl.textContent = (r && r.error) || '保存失败'; return; }
      const r2 = await api('/api/panel/settings', { method: 'POST', body: { log_retention_days: days } });
      if (!r2 || !r2.ok) { errEl.textContent = (r2 && r2.error) || '日志设置保存失败'; return; }
      closeModal('mNotify');
      toast('通知与日志设置已保存', 'ok');
    });
  });"""
assert old in s
s = s.replace(old, new, 1)

assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("app.js patched")
