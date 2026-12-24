import sys

sys.stdout.reconfigure(encoding="utf-8")

# ============================================================ public keepalive_manager
p = "vendor/public/web/keepalive_manager.py"
s = open(p, encoding="utf-8").read()
orig = s
old = "import keepalive as account_keepalive\nfrom ecloud_client import EcloudError, EcloudHttpUtil"
new = "import keepalive as account_keepalive\nimport ka_stats\nfrom ecloud_client import EcloudError, EcloudHttpUtil"
assert old in s
s = s.replace(old, new, 1)

old = '''    def _record_success(self, uptime: str, heart_ok: Optional[bool] = None):
        with self._lock:
            self._last_uptime = uptime or self._last_uptime
            self._last_error = ""
            self._last_success_at = datetime.now()
            self._consecutive_errors = 0
            if heart_ok is not None:
                self._last_heart_ok = heart_ok

    def _record_error(self, msg: str, heart_ok: Optional[bool] = None):
        with self._lock:
            self._last_error = msg
            self._consecutive_errors += 1
            if heart_ok is not None:
                self._last_heart_ok = heart_ok'''
new = '''    def _record_success(self, uptime: str, heart_ok: Optional[bool] = None):
        with self._lock:
            self._last_uptime = uptime or self._last_uptime
            self._last_error = ""
            self._last_success_at = datetime.now()
            self._consecutive_errors = 0
            if heart_ok is not None:
                self._last_heart_ok = heart_ok
        try:
            ka_stats.record("success")
        except Exception:
            pass

    def _record_error(self, msg: str, heart_ok: Optional[bool] = None):
        with self._lock:
            self._last_error = msg
            self._consecutive_errors += 1
            if heart_ok is not None:
                self._last_heart_ok = heart_ok
        try:
            ka_stats.record("failure")
        except Exception:
            pass'''
assert old in s
s = s.replace(old, new, 1)
assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("public keepalive_manager patched")

# ============================================================ public server route
p = "vendor/public/web/server.py"
s = open(p, encoding="utf-8").read()
orig = s
old = "import login_rate_limit\nimport desktop_list"
new = "import login_rate_limit\nimport ka_stats\nimport desktop_list"
assert old in s
s = s.replace(old, new, 1)
old = '''    # -----------------------------------------------------------------------
    # Multi-account cards (Path B per-account) — see web/accounts_routes.py
    # -----------------------------------------------------------------------
    from web.accounts_routes import register_account_routes'''
new = '''    @app.route("/api/ka-stats")
    def api_ka_stats():
        try:
            data = ka_stats.snapshot()
        except Exception:
            data = {"date": time.strftime("%Y-%m-%d"), "success": 0, "failure": 0}
        return jsonify({"ok": True, **data})

    # -----------------------------------------------------------------------
    # Multi-account cards (Path B per-account) — see web/accounts_routes.py
    # -----------------------------------------------------------------------
    from web.accounts_routes import register_account_routes'''
assert old in s
s = s.replace(old, new, 1)
assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("public server patched")

# ============================================================ panel.py
p = "panel.py"
s = open(p, encoding="utf-8").read()
orig = s

old = "DESKTOP_INFO_FILE = DATA_DIR / \"desktop_info.json\"\nEXPIRY_STATE_FILE"
new = "DESKTOP_INFO_FILE = DATA_DIR / \"desktop_info.json\"\nKA_STATS_FILE = DATA_DIR / \"ka_stats.json\"\nEXPIRY_STATE_FILE"
assert old in s
s = s.replace(old, new, 1)

# helpers inserted after _desktop_info_save
marker = '''    return clean


# ---------------------------------------------------------------------------
# 日志自动清空（默认每 7 天清掉全部账号日志）'''
assert marker in s
helpers = '''    return clean


# ---------------------------------------------------------------------------
# 当日保活成功/失败计数（跨天自动归零）
# ---------------------------------------------------------------------------
_ka_stats_lock = threading.Lock()


def _ka_stats_today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _ka_stats_load_raw() -> dict:
    if KA_STATS_FILE.is_file():
        try:
            d = json.loads(KA_STATS_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception as e:
            log.warning("读取保活统计失败: %s", e)
    return {}


def _ka_stats_record(kind: str) -> dict:
    with _ka_stats_lock:
        today = _ka_stats_today()
        d = _ka_stats_load_raw()
        if d.get("date") != today:
            d = {"date": today, "success": 0, "failure": 0}
        if kind == "success":
            d["success"] = int(d.get("success") or 0) + 1
        elif kind == "failure":
            d["failure"] = int(d.get("failure") or 0) + 1
        d["date"] = today
        try:
            _atomic_write_json(KA_STATS_FILE, d)
        except Exception as e:
            log.warning("保存保活统计失败: %s", e)
        return dict(d)


def _ka_stats_snapshot() -> dict:
    with _ka_stats_lock:
        today = _ka_stats_today()
        d = _ka_stats_load_raw()
        if d.get("date") != today:
            return {"date": today, "success": 0, "failure": 0}
        return {
            "date": today,
            "success": int(d.get("success") or 0),
            "failure": int(d.get("failure") or 0),
        }


# ---------------------------------------------------------------------------
# 日志自动清空（默认每 7 天清掉全部账号日志）'''
s = s.replace(marker, helpers, 1)

# hook enterprise ka loop
old = '''                self.log("INFO", f"[{rnd}] 保活成功: {uptime}")
            except Exception as e:'''
new = '''                self.log("INFO", f"[{rnd}] 保活成功: {uptime}")
                _ka_stats_record("success")
            except Exception as e:'''
assert old in s
s = s.replace(old, new, 1)

old = '''                self.log("WARN", f"[{rnd}] 保活失败: {err}")
                if _token_maybe_expired(e):'''
new = '''                self.log("WARN", f"[{rnd}] 保活失败: {err}")
                _ka_stats_record("failure")
                if _token_maybe_expired(e):'''
assert old in s
s = s.replace(old, new, 1)

old = '''                            self.log("INFO", f"[{rnd}] 保活成功: {uptime}")
                        except Exception as e2:'''
new = '''                            self.log("INFO", f"[{rnd}] 保活成功: {uptime}")
                            _ka_stats_record("success")
                        except Exception as e2:'''
assert old in s
s = s.replace(old, new, 1)

old = '''                            self.log("WARN", f"[{rnd}] 重新登录后重试保活失败: {err2}")'''
new = '''                            self.log("WARN", f"[{rnd}] 重新登录后重试保活失败: {err2}")
                            _ka_stats_record("failure")'''
assert old in s
s = s.replace(old, new, 1)

# route after settings route (before 通知设置 marker)
marker = '''# ------------------------------------------------------------------ 通知设置
@app.route("/api/panel/notify", methods=["GET"])'''
assert marker in s
route = '''# ------------------------------------------------------------------ 当日保活统计
@app.route("/api/panel/today-stats", methods=["GET"])
@require_auth
def api_panel_today_stats():
    ent = _ka_stats_snapshot()
    pub = {"date": ent["date"], "success": 0, "failure": 0}
    headers = {"Authorization": f"Bearer {PUBLIC_TOKEN}"} if PUBLIC_TOKEN else {}
    try:
        r = requests.get(f"{PUBLIC_BASE}/api/ka-stats", headers=headers, timeout=5)
        if r.status_code == 200:
            d = r.json()
            if isinstance(d, dict):
                pub = {
                    "date": str(d.get("date") or ent["date"]),
                    "success": int(d.get("success") or 0),
                    "failure": int(d.get("failure") or 0),
                }
    except Exception:
        pass
    return jsonify({
        "ok": True,
        "date": ent["date"],
        "success": int(ent.get("success") or 0) + int(pub.get("success") or 0),
        "failure": int(ent.get("failure") or 0) + int(pub.get("failure") or 0),
        "enterprise": ent,
        "public": pub,
    })


''' + marker
s = s.replace(marker, route, 1)

assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("panel.py patched")

# ============================================================ app.js
p = "static/app.js"
s = open(p, encoding="utf-8").read()
orig = s

old = """    detailKey: null,         // 当前打开的账号详情 key
    sms: null,               // { edition, id, login_type }"""
new = """    detailKey: null,         // 当前打开的账号详情 key
    todayStats: { success: 0, failure: 0 }, // 当日保活成功/失败次数
    todayStatsSnap: '',
    sms: null,               // { edition, id, login_type }"""
assert old in s
s = s.replace(old, new, 1)

old = """    state.detailKey = null;
    const dm = $('#mDetail');"""
new = """    state.detailKey = null;
    state.todayStats = { success: 0, failure: 0 };
    state.todayStatsSnap = '';
    const dm = $('#mDetail');"""
assert old in s
s = s.replace(old, new, 1)

old = """  async function refreshAccounts() {
    const [p, e, di] = await Promise.all([api('/api/p/accounts'), api('/api/e/accounts'), api('/api/desktop-info')]);
    if ((p && p._unauth) || (e && e._unauth)) return;"""
new = """  async function refreshAccounts() {
    const [p, e, di, ts] = await Promise.all([
      api('/api/p/accounts'), api('/api/e/accounts'), api('/api/desktop-info'), api('/api/panel/today-stats'),
    ]);
    if ((p && p._unauth) || (e && e._unauth)) return;
    if (ts && ts.ok) {
      const snap = JSON.stringify({ s: ts.success, f: ts.failure, d: ts.date });
      if (snap !== state.todayStatsSnap) {
        state.todayStatsSnap = snap;
        state.todayStats = { success: Number(ts.success) || 0, failure: Number(ts.failure) || 0 };
        requestRender();
      }
    }"""
assert old in s
s = s.replace(old, new, 1)

old = """    $('#stats').innerHTML =
      `<span class="stat-chip">账号 <b>${total}</b></span>` +
      `<span class="stat-chip">已登录 <b>${logged}</b></span>` +
      `<span class="stat-chip green">保活运行 <b>${running}</b></span>` +
      `<span class="stat-chip">公众版 <b>${pub}</b></span>` +
      `<span class="stat-chip">政企版 <b>${ent}</b></span>`;"""
new = """    const ts = state.todayStats || { success: 0, failure: 0 };
    $('#stats').innerHTML =
      `<span class="stat-chip">账号 <b>${total}</b></span>` +
      `<span class="stat-chip">已登录 <b>${logged}</b></span>` +
      `<span class="stat-chip green">保活运行 <b>${running}</b></span>` +
      `<span class="stat-chip" title="今日桌面保活成功次数">今日成功 <b>${ts.success || 0}</b></span>` +
      `<span class="stat-chip red" title="今日桌面保活失败次数">今日失败 <b>${ts.failure || 0}</b></span>` +
      `<span class="stat-chip">公众版 <b>${pub}</b></span>` +
      `<span class="stat-chip">政企版 <b>${ent}</b></span>`;"""
assert old in s
s = s.replace(old, new, 1)

assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("app.js patched")

# ============================================================ style.css
p = "static/style.css"
s = open(p, encoding="utf-8").read()
orig = s
old = ".stat-chip.green b { color: var(--green); }"
new = ".stat-chip.green b { color: var(--green); }\n.stat-chip.red b { color: var(--red); }"
assert old in s
s = s.replace(old, new, 1)
assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("style.css patched")
