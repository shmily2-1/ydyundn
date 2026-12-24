import sys

sys.stdout.reconfigure(encoding="utf-8")

# ============================================================ panel.py
p = "panel.py"
s = open(p, encoding="utf-8").read()
orig = s

old = "KA_STATS_FILE = DATA_DIR / \"ka_stats.json\"\nEXPIRY_STATE_FILE"
new = "KA_STATS_FILE = DATA_DIR / \"ka_stats.json\"\nCARD_ORDER_FILE = DATA_DIR / \"card_order.json\"\nEXPIRY_STATE_FILE"
assert old in s
s = s.replace(old, new, 1)

marker = '''# ------------------------------------------------------------------ 当日保活统计
@app.route("/api/panel/today-stats", methods=["GET"])'''
assert marker in s
order_helpers_routes = '''# ------------------------------------------------------------------ 卡片顺序
_card_order_lock = threading.Lock()


def _card_order_load() -> list[str]:
    if CARD_ORDER_FILE.is_file():
        try:
            d = json.loads(CARD_ORDER_FILE.read_text(encoding="utf-8"))
            order = d.get("order") if isinstance(d, dict) else d
            if isinstance(order, list):
                return [str(x) for x in order if isinstance(x, str) and x.strip()]
        except Exception as e:
            log.warning("读取卡片顺序失败: %s", e)
    return []


def _card_order_save(order) -> list[str]:
    cleaned: list[str] = []
    seen = set()
    if isinstance(order, list):
        for k in order:
            if not isinstance(k, str):
                continue
            k = k.strip()
            if not k or len(k) > 200 or k in seen:
                continue
            seen.add(k)
            cleaned.append(k)
            if len(cleaned) >= 500:
                break
    with _card_order_lock:
        _atomic_write_json(CARD_ORDER_FILE, {"order": cleaned, "updated_at": _now_iso()})
    return cleaned


@app.route("/api/panel/card-order", methods=["GET"])
@require_auth
def api_card_order_get():
    return jsonify({"ok": True, "order": _card_order_load()})


@app.route("/api/panel/card-order", methods=["POST"])
@require_auth
def api_card_order_set():
    data = _body()
    order = data.get("order")
    if not isinstance(order, list):
        return jsonify({"ok": False, "error": "参数无效"}), 400
    saved = _card_order_save(order)
    return jsonify({"ok": True, "order": saved})


''' + marker
s = s.replace(marker, order_helpers_routes, 1)

assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("panel.py patched")

# ============================================================ app.js
p = "static/app.js"
s = open(p, encoding="utf-8").read()
orig = s

old = """    todayStats: { success: 0, failure: 0 }, // 当日保活成功/失败次数
    todayStatsSnap: '',"""
new = """    todayStats: { success: 0, failure: 0 }, // 当日保活成功/失败次数
    todayStatsSnap: '',
    cardOrder: [],           // 卡片顺序（edition:id 列表，后端持久化）
    cardOrderSnap: '',
    draggingKey: null,       // 正在拖拽的卡片 key
    suppressCardClickUntil: 0,"""
assert old in s
s = s.replace(old, new, 1)

old = """    state.todayStats = { success: 0, failure: 0 };
    state.todayStatsSnap = '';
    state.intervalSavingKey = null;"""
new = """    state.todayStats = { success: 0, failure: 0 };
    state.todayStatsSnap = '';
    state.cardOrder = [];
    state.cardOrderSnap = '';
    state.draggingKey = null;
    state.suppressCardClickUntil = 0;
    state.intervalSavingKey = null;"""
assert old in s
s = s.replace(old, new, 1)

# 排序辅助函数放在 keyOf 附近
old = """  const keyOf = (a) => a.edition + ':' + a.id;
  const apiBase = (edition) => ED[edition].api;"""
new = """  const keyOf = (a) => a.edition + ':' + a.id;
  const apiBase = (edition) => ED[edition].api;

  function applyCardOrder(list, order) {
    if (!Array.isArray(order) || !order.length) return list;
    const pos = new Map(order.map((k, i) => [k, i]));
    return list
      .map((a, i) => ({ a, i, p: pos.has(keyOf(a)) ? pos.get(keyOf(a)) : Number.MAX_SAFE_INTEGER }))
      .sort((x, y) => (x.p - y.p) || (x.i - y.i))
      .map((x) => x.a);
  }"""
assert old in s
s = s.replace(old, new, 1)

old = """  async function refreshAccounts() {
    const [p, e, di, ts] = await Promise.all([
      api('/api/p/accounts'), api('/api/e/accounts'), api('/api/desktop-info'), api('/api/panel/today-stats'),
    ]);
    if ((p && p._unauth) || (e && e._unauth)) return;"""
new = """  async function refreshAccounts() {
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
    }"""
assert old in s
s = s.replace(old, new, 1)

old = """    const pub = (p && Array.isArray(p.accounts) ? p.accounts : []).map((a) => ({ ...a, edition: 'public' }));
    const ent = (e && Array.isArray(e.accounts) ? e.accounts : []).map((a) => ({ ...a, edition: 'enterprise' }));
    const merged = [...pub, ...ent];
    state.accounts = merged;"""
new = """    const pub = (p && Array.isArray(p.accounts) ? p.accounts : []).map((a) => ({ ...a, edition: 'public' }));
    const ent = (e && Array.isArray(e.accounts) ? e.accounts : []).map((a) => ({ ...a, edition: 'enterprise' }));
    const merged = applyCardOrder([...pub, ...ent], state.cardOrder);
    state.accounts = merged;"""
assert old in s
s = s.replace(old, new, 1)

old = """  function requestRender() {
    state.pendingRender = true;
    if (!focusInGrid()) {
      state.pendingRender = false;
      renderAll();
    }
  }"""
new = """  function requestRender() {
    state.pendingRender = true;
    if (state.draggingKey) return; // 拖拽中暂停重绘，结束后再应用
    if (!focusInGrid()) {
      state.pendingRender = false;
      renderAll();
    }
  }"""
assert old in s
s = s.replace(old, new, 1)

old = """    return `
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
        </div>"""
new = """    return `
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
        </div>"""
assert old in s
s = s.replace(old, new, 1)

old = """    const act = btn.dataset.act;
    if (act === 'open') openDetail(acc);"""
new = """    const act = btn.dataset.act;
    if (act === 'open') {
      if (Date.now() < state.suppressCardClickUntil) return;
      openDetail(acc);
    }"""
assert old in s
s = s.replace(old, new, 1)

# 拖拽排序事件（插在日志滚动监听之前）
marker = """  // 日志滚动位置：记录是否贴底，用户上滑查看历史时不强制拉回底部
  document.addEventListener('scroll', (ev) => {"""
assert marker in s
drag_code = """  // 卡片拖拽排序：拖动调整显示位置并保存到后端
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

""" + marker
s = s.replace(marker, drag_code, 1)

assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("app.js patched")

# ============================================================ style.css
p = "static/style.css"
s = open(p, encoding="utf-8").read()
orig = s
old = """.mini-card:focus-visible {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px rgba(37, 99, 235, .18);
}"""
new = """.mini-card:focus-visible {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px rgba(37, 99, 235, .18);
}
.mini-card { user-select: none; }
.mini-card.dragging {
  opacity: .45;
  border-style: dashed;
  border-color: var(--accent);
  box-shadow: none;
  transform: none;
}
.drag-grip {
  display: inline-flex;
  align-items: center;
  color: #cbd5e1;
  cursor: grab;
  padding: 2px 1px;
}
.mini-card:hover .drag-grip { color: #94a3b8; }
.mini-card.dragging .drag-grip { cursor: grabbing; }"""
assert old in s
s = s.replace(old, new, 1)
assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("style.css patched")
