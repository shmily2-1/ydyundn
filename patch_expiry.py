import sys

sys.stdout.reconfigure(encoding="utf-8")

# ============================================================ panel.py
p = "panel.py"
s = open(p, encoding="utf-8").read()
orig = s

# 1) import re
s = s.replace("import json\nimport logging\nimport os\n", "import json\nimport logging\nimport os\nimport re\n", 1)
assert "import re\n" in s

# 2) state file constant
s = s.replace(
    'DESKTOP_INFO_FILE = DATA_DIR / "desktop_info.json"\nSECRET_FILE',
    'DESKTOP_INFO_FILE = DATA_DIR / "desktop_info.json"\nEXPIRY_STATE_FILE = DATA_DIR / "expiry_state.json"\nSECRET_FILE',
    1,
)
assert "EXPIRY_STATE_FILE" in s

# 3) expiry cfg + state helpers + monitor methods (insert before monitor = AccountMonitor())
marker = "monitor = AccountMonitor()\n"
assert marker in s
block = r'''
# ---------------------------------------------------------------------------
# 云电脑到期提醒配置 / 状态
# ---------------------------------------------------------------------------
_expiry_state_lock = threading.Lock()


def _expiry_cfg(cfg: dict | None = None) -> tuple[bool, float, str]:
    """返回 (是否启用, 提前天数, 每日提醒时间 HH:MM)。"""
    if cfg is None:
        cfg = _notify_load()
    enabled = bool(cfg.get("expiry_enabled", True))
    raw_days = cfg.get("expiry_days", 7)
    try:
        days = float(raw_days)
    except (TypeError, ValueError):
        days = 7.0
    if days < 0:
        days = 0.0
    if days > 365:
        days = 365.0
    t = str(cfg.get("expiry_time") or "09:00").strip()
    m = re.match(r"^(\d{1,2}):(\d{2})$", t)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        t = "09:00"
    else:
        t = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
    return enabled, days, t


def _expiry_state_load() -> dict:
    if EXPIRY_STATE_FILE.is_file():
        try:
            d = json.loads(EXPIRY_STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception as e:
            log.warning("读取到期提醒状态失败: %s", e)
    return {}


def _expiry_state_save(state: dict) -> None:
    try:
        _atomic_write_json(EXPIRY_STATE_FILE, state)
    except Exception as e:
        log.warning("保存到期提醒状态失败: %s", e)


def _desktop_config_text(info: dict) -> str:
    parts = []
    if info.get("cpu") or info.get("mem"):
        parts.append(f"{info.get('cpu') or '?'}核{info.get('mem') or '?'}G")
    if info.get("sys_disk"):
        parts.append(f"系统盘 {info.get('sys_disk')}G")
    if info.get("data_disk"):
        parts.append(f"数据盘 {info.get('data_disk')}G")
    if info.get("os"):
        parts.append(str(info.get("os")))
    return " · ".join(parts)


'''
s = s.replace(marker, block + marker, 1)

# 4) _run call check_expiry
old = '''    def _run(self) -> None:
        self._stop.wait(8)  # 等后端就绪
        while not self._stop.is_set():
            try:
                self.check_once()
            except Exception:
                log.exception("账号巡检异常")
            self._stop.wait(self.interval)'''
new = '''    def _run(self) -> None:
        self._stop.wait(8)  # 等后端就绪
        while not self._stop.is_set():
            try:
                self.check_once()
            except Exception:
                log.exception("账号巡检异常")
            try:
                self.check_expiry()
            except Exception:
                log.exception("云电脑到期巡检异常")
            self._stop.wait(self.interval)'''
assert old in s
s = s.replace(old, new, 1)

# 5) add _fetch_account_labels + check_expiry before monitor = AccountMonitor()
marker = "monitor = AccountMonitor()\n"
methods = r'''    def _fetch_account_labels(self) -> dict:
        """尽力获取账号元信息（备注名/手机号），公众版失败不影响政企版。"""
        out: dict[str, dict] = {}
        headers = {"Authorization": f"Bearer {PUBLIC_TOKEN}"} if PUBLIC_TOKEN else {}
        try:
            r = requests.get(f"{PUBLIC_BASE}/api/accounts", headers=headers, timeout=12)
            r.raise_for_status()
            for a in r.json().get("accounts") or []:
                out[f"public:{a.get('id')}"] = a
        except Exception as e:
            log.warning("到期提醒拉取公众版账号失败: %s", e)
        try:
            for a in ent_mgr.list_meta():
                out[f"enterprise:{a.get('id')}"] = a
        except Exception as e:
            log.warning("到期提醒拉取政企版账号失败: %s", e)
        return out

    def check_expiry(self) -> None:
        """到达每日设定时间后，对提醒期内的云电脑推送一次到期提醒（每台每天最多一次）。"""
        cfg = _notify_load()
        enabled, days, time_str = _expiry_cfg(cfg)
        if not enabled:
            return
        if not cfg.get("enabled", True):
            return
        if not str(cfg.get("wecom_webhook") or "").strip():
            return
        now = time.time()
        local = datetime.now()
        hh, mm = (int(x) for x in time_str.split(":"))
        if (local.hour, local.minute) < (hh, mm):
            return
        today = local.strftime("%Y-%m-%d")
        infos = _desktop_info_load()
        if not infos:
            return
        with _expiry_state_lock:
            state = _expiry_state_load()
        accounts = self._fetch_account_labels()
        pending: list[tuple[str, str]] = []
        for key, info in infos.items():
            if not isinstance(info, dict):
                continue
            raw_ts = info.get("expire_ts")
            try:
                ts = float(raw_ts)
            except (TypeError, ValueError):
                continue
            if ts <= 0:
                continue
            if ts > 1e12:
                ts = ts / 1000.0
            try:
                expire_dt = datetime.fromtimestamp(ts)
            except Exception:
                continue
            diff_days = (expire_dt.date() - local.date()).days
            if diff_days < 0:
                if now > ts + 86400:  # 过期超过 24 小时不再提醒
                    continue
                left_txt = "已到期"
            elif diff_days > days:
                continue
            elif diff_days == 0:
                left_txt = "今天到期"
            else:
                left_txt = f"剩 {diff_days} 天"
            inst = str(info.get("instance_id") or "")
            skey = f"{key}:{inst}:{raw_ts}"
            if state.get(skey) == today:
                continue
            a = accounts.get(key) or {}
            label = a.get("label") or key
            username = a.get("username") or ""
            edition = key.split(":", 1)[0]
            ver = "公众版" if edition == "public" else "政企版"
            desktop_name = a.get("machine_name") or inst or "—"
            region = info.get("pool_name") or info.get("region_code") or "—"
            config = _desktop_config_text(info) or "—"
            expire_at = info.get("expire_at") or expire_dt.strftime("%Y-%m-%d")
            content = (
                "**移动云电脑 · 到期提醒**\n"
                f"> 账号：{label}（{username}）\n"
                f"> 版本：{ver}\n"
                f"> 桌面：{desktop_name}\n"
                f"> 地区：{region}\n"
                f"> 配置：{config}\n"
                f"> 到期日期：{expire_at}（{left_txt}）\n"
                f"> 时间：{_now_iso()}\n"
                "> 面板：http://117.72.150.66:8088/"
            )
            pending.append((skey, content))
        for skey, content in pending:
            ok, msg = send_wecom_markdown(content)
            log.info("到期提醒发送 %s: ok=%s %s", skey, ok, msg)
            if ok:
                with _expiry_state_lock:
                    state = _expiry_state_load()
                    state[skey] = today
                    _expiry_state_save(state)


'''
assert marker in s
s = s.replace(marker, methods + marker, 1)

# 6) routes: GET/POST notify + test content
old = '''    return jsonify({
        "ok": True,
        "enabled": bool(cfg.get("enabled", True)),
        "configured": bool(url),
        "webhook_hint": _wecom_mask(url) if url else "",
    })


@app.route("/api/panel/notify", methods=["POST"])'''
new = '''    expiry_enabled, expiry_days, expiry_time = _expiry_cfg(cfg)
    return jsonify({
        "ok": True,
        "enabled": bool(cfg.get("enabled", True)),
        "configured": bool(url),
        "webhook_hint": _wecom_mask(url) if url else "",
        "expiry_enabled": expiry_enabled,
        "expiry_days": expiry_days,
        "expiry_time": expiry_time,
    })


@app.route("/api/panel/notify", methods=["POST"])'''
assert old in s
s = s.replace(old, new, 1)

old = '''    if "wecom_webhook" in data:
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
    })'''
new = '''    if "wecom_webhook" in data:
        url = str(data.get("wecom_webhook") or "").strip()
        if url:
            if not url.startswith("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key="):
                return jsonify({"ok": False, "error": "请填写企业微信群机器人 Webhook（https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...）"}), 400
            cfg["wecom_webhook"] = url
        elif data.get("clear"):
            cfg.pop("wecom_webhook", None)
    if "expiry_enabled" in data:
        cfg["expiry_enabled"] = bool(data.get("expiry_enabled"))
    if "expiry_days" in data:
        try:
            days = float(data.get("expiry_days"))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "到期提前提醒天数必须是数字"}), 400
        if days < 0 or days > 365:
            return jsonify({"ok": False, "error": "到期提前提醒天数范围 0-365 天"}), 400
        cfg["expiry_days"] = int(days) if days == int(days) else days
    if "expiry_time" in data:
        t = str(data.get("expiry_time") or "").strip()
        m = re.match(r"^(\\d{1,2}):(\\d{2})$", t)
        if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
            return jsonify({"ok": False, "error": "每日通知时间格式应为 HH:MM（例如 09:00）"}), 400
        cfg["expiry_time"] = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
    _notify_save(cfg)
    url = str(cfg.get("wecom_webhook") or "").strip()
    expiry_enabled, expiry_days, expiry_time = _expiry_cfg(cfg)
    return jsonify({
        "ok": True,
        "enabled": bool(cfg.get("enabled", True)),
        "configured": bool(url),
        "webhook_hint": _wecom_mask(url) if url else "",
        "expiry_enabled": expiry_enabled,
        "expiry_days": expiry_days,
        "expiry_time": expiry_time,
    })'''
assert old in s
s = s.replace(old, new, 1)

old = '''        "**移动云电脑保活面板 · 通知测试**\\n"
        "> 企业微信机器人配置成功，账号掉线、登录态失效或保活连续失败时会在此提醒。\\n"'''
new = '''        "**移动云电脑保活面板 · 通知测试**\\n"
        "> 企业微信机器人配置成功，账号掉线、登录态失效、保活连续失败或云电脑即将到期时会在此提醒。\\n"'''
assert old in s
s = s.replace(old, new, 1)

assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("panel.py expiry patched")
