import sys

sys.stdout.reconfigure(encoding="utf-8")
p = "panel.py"
s = open(p, encoding="utf-8").read()
orig = s

# 1) notify file constant
s = s.replace(
    '''ENT_FILE = DATA_DIR / "enterprise_accounts.json"
SECRET_FILE = DATA_DIR / "panel_secret"''',
    '''ENT_FILE = DATA_DIR / "enterprise_accounts.json"
NOTIFY_FILE = DATA_DIR / "notify.json"
SECRET_FILE = DATA_DIR / "panel_secret"''',
)

# 2) notification + monitor block inserted before Flask app section
marker = '''# ---------------------------------------------------------------------------
# Flask 应用
# ---------------------------------------------------------------------------'''
assert marker in s
block = '''# ---------------------------------------------------------------------------
# 企业微信通知 + 账号掉线监控
# ---------------------------------------------------------------------------
def _notify_load() -> dict:
    if NOTIFY_FILE.is_file():
        try:
            d = json.loads(NOTIFY_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception as e:
            log.warning("读取通知配置失败: %s", e)
    return {}


def _notify_save(cfg: dict) -> None:
    _atomic_write_json(NOTIFY_FILE, cfg)


def _wecom_mask(url: str) -> str:
    if not url:
        return ""
    key = ""
    try:
        from urllib.parse import parse_qs, urlparse
        key = (parse_qs(urlparse(url).query).get("key") or [""])[0]
    except Exception:
        pass
    return "…" + ((key or url)[-6:])


def send_wecom_markdown(content: str, ignore_enabled: bool = False) -> tuple[bool, str]:
    """发送企业微信群机器人 markdown 消息。返回 (ok, message)。"""
    cfg = _notify_load()
    if not ignore_enabled and not cfg.get("enabled", True):
        return False, "通知未启用"
    url = str(cfg.get("wecom_webhook") or "").strip()
    if not url:
        return False, "未配置企业微信 Webhook"
    try:
        r = requests.post(url, json={"msgtype": "markdown", "markdown": {"content": content}}, timeout=10)
        try:
            data = r.json() if r.content else {}
        except Exception:
            data = {}
        if r.status_code == 200 and int(data.get("errcode", -1)) == 0:
            return True, "ok"
        return False, f"企业微信返回: HTTP {r.status_code} {data}"
    except Exception as e:
        return False, f"发送异常: {type(e).__name__}: {e}"


class AccountMonitor:
    """周期巡检面板内全部账号（公众版 + 政企版）。

    发现「登录态失效」或「保活连续 2 轮失败」时发企业微信告警（每次故障只告警一次，
    恢复后再发一条恢复通知）；手动登出会 suppress 一段时间，避免误报。
    """

    def __init__(self, interval: float | None = None):
        self.interval = float(interval or os.environ.get("ECLOUD_NOTIFY_CHECK_INTERVAL", "30"))
        self._lock = threading.Lock()
        self._status: dict[str, dict] = {}
        self._suppress: dict[str, float] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="account-monitor")
        self._thread.start()

    def suppress(self, edition: str, aid: str, seconds: float = 180.0) -> None:
        """手动登出等预期操作：重置该账号巡检状态并短暂抑制告警。"""
        key = f"{edition}:{aid}"
        with self._lock:
            self._status.pop(key, None)
            self._suppress[key] = time.time() + seconds

    def _run(self) -> None:
        self._stop.wait(8)  # 等后端就绪
        while not self._stop.is_set():
            try:
                self.check_once()
            except Exception:
                log.exception("账号巡检异常")
            self._stop.wait(self.interval)

    def _fetch_accounts(self) -> list[dict]:
        headers = {"Authorization": f"Bearer {PUBLIC_TOKEN}"} if PUBLIC_TOKEN else {}
        r = requests.get(f"{PUBLIC_BASE}/api/accounts", headers=headers, timeout=12)
        r.raise_for_status()
        pub = [dict(a, edition="public") for a in (r.json().get("accounts") or [])]
        ent = [dict(a, edition="enterprise") for a in ent_mgr.list_meta()]
        return pub + ent

    def check_once(self) -> None:
        try:
            accounts = self._fetch_accounts()
        except Exception as e:
            log.warning("巡检拉取公众版账号失败，本轮跳过: %s", e)
            return
        now = time.time()
        active_keys = set()
        for a in accounts:
            edition = a.get("edition", "public")
            aid = str(a.get("id") or "")
            if not aid:
                continue
            key = f"{edition}:{aid}"
            active_keys.add(key)
            label = a.get("label") or aid
            username = a.get("username") or ""
            logged = bool(a.get("logged_in"))
            ka = a.get("keepalive") or {}
            aka = a.get("account_keepalive") or {}

            reason = ""
            with self._lock:
                st = self._status.get(key) or {}
                seen_logged = bool(st.get("seen_logged"))
            if not logged and seen_logged:
                reason = "账号未登录或登录态已失效"
            if not reason:
                for name, k in (("桌面保活", ka), ("账号保活", aka)):
                    if not k.get("running"):
                        continue
                    ce = k.get("consecutive_errors")
                    bad = (ce is not None and int(ce or 0) >= 2) or (ce is None and k.get("health") == "error")
                    if bad:
                        reason = f"{name}连续失败: {k.get('last_error') or '未知错误'}"
                        break

            do_send = None
            with self._lock:
                st = self._status.setdefault(
                    key,
                    {"bad": 0, "alerted": False, "kind": "", "seen_logged": False, "last_alert_at": 0.0},
                )
                if logged:
                    st["seen_logged"] = True
                suppressed = self._suppress.get(key, 0) > now
                if reason:
                    st["bad"] += 1
                else:
                    st["bad"] = 0
                if reason and st["bad"] >= 2 and not st["alerted"] and not suppressed:
                    st["alerted"] = True
                    st["kind"] = reason
                    st["last_alert_at"] = now
                    do_send = "alert"
                elif st["alerted"] and not reason and logged and not suppressed:
                    st["alerted"] = False
                    st["kind"] = ""
                    do_send = "recover"

            if do_send == "alert":
                ver = "公众版" if edition == "public" else "政企版"
                content = (
                    "**移动云电脑 · 账号掉线告警**\\n"
                    f"> 账号：{label}（{username}）\\n"
                    f"> 版本：{ver}\\n"
                    f"> 原因：{reason}\\n"
                    f"> 时间：{_now_iso()}\\n"
                    "> 面板：http://117.72.150.66:8088/"
                )
                ok, msg = send_wecom_markdown(content)
                log.info("掉线告警发送 %s: ok=%s %s", key, ok, msg)
            elif do_send == "recover":
                ver = "公众版" if edition == "public" else "政企版"
                content = (
                    "**移动云电脑 · 账号已恢复**\\n"
                    f"> 账号：{label}（{username}）\\n"
                    f"> 版本：{ver}\\n"
                    "> 状态：已重新登录，保活正常\\n"
                    f"> 时间：{_now_iso()}"
                )
                ok, msg = send_wecom_markdown(content)
                log.info("恢复通知发送 %s: ok=%s %s", key, ok, msg)

        with self._lock:
            for k in list(self._status):
                if k not in active_keys:
                    self._status.pop(k, None)


monitor = AccountMonitor()


''' + marker
s = s.replace(marker, block, 1)

# 3) suppress on manual logout: enterprise route + public proxy
old_e = '''    result = acc.logout()
    return jsonify({**result, "account": acc.public_meta()})'''
new_e = '''    monitor.suppress("enterprise", aid)
    result = acc.logout()
    return jsonify({**result, "account": acc.public_meta()})'''
assert old_e in s
s = s.replace(old_e, new_e, 1)

old_proxy = '''    ctype = r.headers.get("Content-Type", "application/json; charset=utf-8")
    return Response(r.content, status=r.status_code, content_type=ctype)'''
new_proxy = '''    if request.method == "POST" and r.status_code == 200:
        parts = sub.strip("/").split("/")
        if len(parts) >= 3 and parts[0] == "accounts" and parts[2] == "logout":
            monitor.suppress("public", parts[1])
    ctype = r.headers.get("Content-Type", "application/json; charset=utf-8")
    return Response(r.content, status=r.status_code, content_type=ctype)'''
assert old_proxy in s
s = s.replace(old_proxy, new_proxy, 1)

# 4) notify API routes inserted right before "# ------------------------------------------------------------------ 公众版代理"
marker2 = '''# ------------------------------------------------------------------ 公众版代理'''
assert marker2 in s
routes = '''# ------------------------------------------------------------------ 通知设置
@app.route("/api/panel/notify", methods=["GET"])
@require_auth
def api_notify_get():
    cfg = _notify_load()
    url = str(cfg.get("wecom_webhook") or "").strip()
    return jsonify({
        "ok": True,
        "enabled": bool(cfg.get("enabled", True)),
        "configured": bool(url),
        "webhook_hint": _wecom_mask(url) if url else "",
    })


@app.route("/api/panel/notify", methods=["POST"])
@require_auth
def api_notify_set():
    data = _body()
    cfg = _notify_load()
    if "enabled" in data:
        cfg["enabled"] = bool(data.get("enabled"))
    if "wecom_webhook" in data:
        url = str(data.get("wecom_webhook") or "").strip()
        if url:
            if not url.startswith("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key="):
                return jsonify({"ok": False, "error": "请填写企业微信群机器人 Webhook（https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...）"}), 400
            cfg["wecom_webhook"] = url
        elif data.get("clear"):
            cfg.pop("wecom_webhook", None)
    _notify_save(cfg)
    url = str(cfg.get("wecom_webhook") or "").strip()
    return jsonify({
        "ok": True,
        "enabled": bool(cfg.get("enabled", True)),
        "configured": bool(url),
        "webhook_hint": _wecom_mask(url) if url else "",
    })


@app.route("/api/panel/notify/test", methods=["POST"])
@require_auth
def api_notify_test():
    content = (
        "**移动云电脑保活面板 · 通知测试**\\n"
        "> 企业微信机器人配置成功，账号掉线、登录态失效或保活连续失败时会在此提醒。\\n"
        f"> 时间：{_now_iso()}"
    )
    ok, msg = send_wecom_markdown(content, ignore_enabled=True)
    if ok:
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": msg}), 400


''' + marker2
s = s.replace(marker2, routes, 1)

# 5) start monitor in main()
old_main = '''    log.info("移动云电脑保活面板启动: http://%s:%d (公众版后端 %s)", host, port, PUBLIC_BASE)
    app.run(host=host, port=port, debug=False, threaded=True)'''
new_main = '''    try:
        monitor.start()
    except Exception:
        log.exception("启动账号巡检线程失败")
    log.info("移动云电脑保活面板启动: http://%s:%d (公众版后端 %s, 巡检间隔 %ss)", host, port, PUBLIC_BASE, monitor.interval)
    app.run(host=host, port=port, debug=False, threaded=True)'''
assert old_main in s
s = s.replace(old_main, new_main, 1)

assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("panel.py notify module patched OK")
