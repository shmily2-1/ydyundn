import sys

sys.stdout.reconfigure(encoding="utf-8")

HELPER = '''

def _format_expire(ms):
    """毫秒时间戳 -> 北京时间日期字符串（北京时间 UTC+8）。"""
    try:
        if not ms:
            return ""
        ms = int(ms)
        if ms <= 0:
            return ""
        if ms < 10**12:
            ms = ms * 1000
        from datetime import datetime, timedelta, timezone
        return datetime.fromtimestamp(ms / 1000.0, timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    except Exception:
        return ""


def _extract_desktop_info(m: dict) -> dict:
    """从 machineList 项提取配置/地区/到期信息（兼容字段缺失）。"""
    if not isinstance(m, dict):
        return {}
    cp = m.get("customParams") or {}
    if not isinstance(cp, dict):
        cp = {}
    expire_ms = m.get("expireTime")
    expire_ts = None
    if isinstance(expire_ms, (int, float)):
        expire_ts = int(expire_ms)
    elif isinstance(expire_ms, str) and expire_ms.strip().isdigit():
        expire_ts = int(expire_ms.strip())
    info = {
        "pool_name": m.get("poolName") or "",
        "region_code": m.get("region") or "",
        "resource_version": m.get("resourceVersion") or "",
        "resource_type": m.get("resourceType") or "",
        "cpu": cp.get("cpu") or cp.get("vcpu") or "",
        "mem": cp.get("mem") or "",
        "sys_disk": cp.get("sysDiskSize") or "",
        "data_disk": cp.get("extraDataDiskSize") or "",
        "qos_size": cp.get("qosSize") or "",
        "os": cp.get("osVersion") or "",
        "status_cn": m.get("resourceStatusCn") or "",
        "expire_ts": expire_ts,
        "expire_at": _format_expire(expire_ts),
        "effective_at": _format_expire(m.get("effectiveTime")),
        "auto_renew": m.get("autoRenew"),
    }
    return {k: v for k, v in info.items() if v not in ("", None)}
'''

# ---------------------------------------------------------------- 1) enterprise desktop_list.py
p = "vendor/enterprise/desktop_list.py"
s = open(p, encoding="utf-8").read()
assert "from dataclasses import dataclass" in s
s = s.replace("from dataclasses import dataclass", "from dataclasses import dataclass, field", 1)
s = s.replace(
    '''    resource_pool_uid: str = ""
    status: str = ""          # 来自 getDesktopStatus''',
    '''    resource_pool_uid: str = ""
    status: str = ""          # 来自 getDesktopStatus
    info: dict = field(default_factory=dict)  # 配置/地区/到期等展示信息''',
    1,
)
s = s.replace(
    '''@dataclass
class Desktop:''',
    HELPER + '''

@dataclass
class Desktop:''',
    1,
)
s = s.replace(
    '''            resource_pool_uid=m.get("resourcePoolUid", ""),
        )''',
    '''            resource_pool_uid=m.get("resourcePoolUid", ""),
            info=_extract_desktop_info(m),
        )''',
    1,
)
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("enterprise desktop_list patched")

# ---------------------------------------------------------------- 2) public desktop_list.py
p = "vendor/public/desktop_list.py"
s = open(p, encoding="utf-8").read()
assert "from dataclasses import dataclass" in s
s = s.replace("from dataclasses import dataclass", "from dataclasses import dataclass, field", 1)
s = s.replace(
    '''    # #75fixx: machineList[].customLoginParams (dict|raw) → region CAG
    custom_login_params: dict | str | None = None''',
    '''    # #75fixx: machineList[].customLoginParams (dict|raw) → region CAG
    custom_login_params: dict | str | None = None
    # 面板展示用：配置/地区/到期信息
    extra: dict = field(default_factory=dict)''',
    1,
)
s = s.replace(
    '''@dataclass
class Desktop:''',
    HELPER + '''

@dataclass
class Desktop:''',
    1,
)
s = s.replace(
    '''            custom_login_params=clp if clp not in ("", None) else None,
        )''',
    '''            custom_login_params=clp if clp not in ("", None) else None,
            extra=_extract_desktop_info(m),
        )''',
    1,
)
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("public desktop_list patched")

# ---------------------------------------------------------------- 3) public account_runtime list_desktops info
p = "vendor/public/web/account_runtime.py"
s = open(p, encoding="utf-8").read()
old = '''                result.append({
                    "instance_id": d.instance_id,
                    "machine_id": d.machine_id,
                    "machine_name": d.machine_name,
                    "vendor": getattr(d, "origin_company_code", "") or "",
                    "status": getattr(d, "status", "") or "",
                })'''
new = '''                result.append({
                    "instance_id": d.instance_id,
                    "machine_id": d.machine_id,
                    "machine_name": d.machine_name,
                    "vendor": getattr(d, "origin_company_code", "") or "",
                    "status": getattr(d, "status", "") or "",
                    "info": getattr(d, "extra", None) or {},
                })'''
assert old in s, "public account_runtime list_desktops snippet not found"
s = s.replace(old, new, 1)
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("public account_runtime patched")

# ---------------------------------------------------------------- 4) panel.py
p = "panel.py"
s = open(p, encoding="utf-8").read()
orig = s

s = s.replace(
    '''ENT_FILE = DATA_DIR / "enterprise_accounts.json"
NOTIFY_FILE = DATA_DIR / "notify.json"
SECRET_FILE = DATA_DIR / "panel_secret"''',
    '''ENT_FILE = DATA_DIR / "enterprise_accounts.json"
NOTIFY_FILE = DATA_DIR / "notify.json"
DESKTOP_INFO_FILE = DATA_DIR / "desktop_info.json"
SECRET_FILE = DATA_DIR / "panel_secret"''',
    1,
)

# Enterprise list_desktops: include info
old = '''            result = []
            for d in desktops:
                result.append(
                    {
                        "instance_id": d.instance_id,
                        "machine_id": d.machine_id,
                        "machine_name": d.machine_name,
                        "vendor": getattr(d, "origin_company_code", "") or "",
                        "status": getattr(d, "status", "") or "",
                    }
                )'''
new = '''            result = []
            for d in desktops:
                result.append(
                    {
                        "instance_id": d.instance_id,
                        "machine_id": d.machine_id,
                        "machine_name": d.machine_name,
                        "vendor": getattr(d, "origin_company_code", "") or "",
                        "status": getattr(d, "status", "") or "",
                        "info": getattr(d, "info", None) or {},
                    }
                )'''
assert old in s, "EntAccount.list_desktops snippet not found"
s = s.replace(old, new, 1)

# backend v2 block after monitor = AccountMonitor()
marker = "monitor = AccountMonitor()\n"
assert marker in s
block = marker + '''

# ---------------------------------------------------------------------------
# 桌面配置缓存（地区/配置/到期日期，按 edition:id 保存）
# ---------------------------------------------------------------------------
_desktop_info_lock = threading.Lock()
_DESKTOP_INFO_KEYS = {
    "pool_name", "region_code", "resource_version", "resource_type",
    "cpu", "mem", "sys_disk", "data_disk", "qos_size", "os",
    "status_cn", "expire_at", "effective_at", "expire_ts", "auto_renew",
    "instance_id",
}


def _desktop_info_load() -> dict:
    if DESKTOP_INFO_FILE.is_file():
        try:
            d = json.loads(DESKTOP_INFO_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception as e:
            log.warning("读取桌面配置缓存失败: %s", e)
    return {}


def _clean_desktop_info(info) -> dict:
    out = {}
    if not isinstance(info, dict):
        return out
    for k in _DESKTOP_INFO_KEYS:
        if k not in info:
            continue
        v = info[k]
        if v is None:
            continue
        if isinstance(v, (int, float, bool)):
            out[k] = v
        elif isinstance(v, str):
            out[k] = v[:120]
    return out


def _desktop_info_save(edition: str, aid: str, info) -> dict:
    clean = _clean_desktop_info(info)
    key = f"{edition}:{aid}"
    with _desktop_info_lock:
        d = _desktop_info_load()
        d[key] = clean
        _atomic_write_json(DESKTOP_INFO_FILE, d)
    return clean


# ---------------------------------------------------------------------------
# 日志自动清空（默认每 7 天清掉全部账号日志）
# ---------------------------------------------------------------------------
_panel_cfg_lock = threading.Lock()
LOG_CLEANER_TICK = 300


def _settings_view() -> dict:
    cfg = _load_panel_cfg()
    try:
        days = float(cfg.get("log_retention_days") or 7)
    except Exception:
        days = 7.0
    last = float(cfg.get("last_log_cleanup") or 0)
    nxt = float(cfg.get("next_log_cleanup") or 0)
    if not nxt and last:
        nxt = last + days * 86400

    def _fmt(ts):
        try:
            return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else ""
        except Exception:
            return ""

    return {
        "log_retention_days": days,
        "last_log_cleanup": _fmt(last),
        "next_log_cleanup": _fmt(nxt),
    }


def _clear_all_logs_now() -> None:
    """清空所有账号日志（公众版后端 + 政企版内存/文件）。"""
    headers = {"Authorization": f"Bearer {PUBLIC_TOKEN}"} if PUBLIC_TOKEN else {}
    try:
        r = requests.get(f"{PUBLIC_BASE}/api/accounts", headers=headers, timeout=12)
        r.raise_for_status()
        for a in r.json().get("accounts") or []:
            aid = a.get("id")
            if not aid:
                continue
            try:
                requests.delete(f"{PUBLIC_BASE}/api/accounts/{aid}/logs", headers=headers, timeout=12)
            except Exception as e:
                log.warning("清理公众版账号 %s 日志失败: %s", aid, e)
        try:
            requests.post(f"{PUBLIC_BASE}/api/global-logs/clear", headers=headers, timeout=12)
        except Exception as e:
            log.warning("清理公众版全局日志失败: %s", e)
    except Exception as e:
        log.warning("拉取公众版账号用于清理日志失败: %s", e)
    for acc in list(ent_mgr._accounts.values()):
        try:
            acc.clear_logs()
        except Exception as e:
            log.warning("清理政企版账号 %s 日志失败: %s", getattr(acc, "id", "?"), e)
    log.info("已自动清空全部账号日志")


class LogCleaner(threading.Thread):
    """按周期（默认 7 天）自动清空所有账号日志。"""

    def __init__(self):
        super().__init__(daemon=True, name="log-cleaner")

    def run(self) -> None:
        while True:
            try:
                self.tick()
            except Exception:
                log.exception("日志清理调度异常")
            time.sleep(LOG_CLEANER_TICK)

    def tick(self) -> None:
        now = time.time()
        with _panel_cfg_lock:
            cfg = _load_panel_cfg()
            try:
                days = float(cfg.get("log_retention_days") or 7)
            except Exception:
                days = 7.0
            if days < 1:
                days = 1.0
            last = float(cfg.get("last_log_cleanup") or 0)
            if not last:
                cfg["log_retention_days"] = days
                cfg["last_log_cleanup"] = now
                cfg["next_log_cleanup"] = now + days * 86400
                _atomic_write_json(PANEL_FILE, cfg)
                return
            nxt = float(cfg.get("next_log_cleanup") or (last + days * 86400))
            if now < nxt:
                return
            _clear_all_logs_now()
            cfg["log_retention_days"] = days
            cfg["last_log_cleanup"] = now
            cfg["next_log_cleanup"] = now + days * 86400
            _atomic_write_json(PANEL_FILE, cfg)
            log.info(
                "日志自动清理完成，下次清理: %s",
                datetime.fromtimestamp(cfg["next_log_cleanup"]).strftime("%Y-%m-%d %H:%M"),
            )


log_cleaner = LogCleaner()
'''
s = s.replace(marker, block, 1)

# Routes: desktop-info + settings, inserted before "# ------------------------------------------------------------------ 通知设置"
marker2 = "# ------------------------------------------------------------------ 通知设置"
assert marker2 in s
routes = '''# ------------------------------------------------------------------ 桌面配置缓存
@app.route("/api/desktop-info", methods=["GET"])
@require_auth
def api_desktop_info_get():
    return jsonify({"ok": True, "info": _desktop_info_load()})


@app.route("/api/desktop-info", methods=["POST"])
@require_auth
def api_desktop_info_set():
    data = _body()
    edition = str(data.get("edition") or "").strip()
    aid = str(data.get("id") or "").strip()
    info = data.get("info")
    if edition not in ("public", "enterprise") or not aid or not isinstance(info, dict):
        return jsonify({"ok": False, "error": "参数无效"}), 400
    clean = _desktop_info_save(edition, aid, info)
    return jsonify({"ok": True, "info": clean})


# ------------------------------------------------------------------ 面板设置（日志自动清空）
@app.route("/api/panel/settings", methods=["GET"])
@require_auth
def api_panel_settings_get():
    return jsonify({"ok": True, **_settings_view()})


@app.route("/api/panel/settings", methods=["POST"])
@require_auth
def api_panel_settings_set():
    data = _body()
    if "log_retention_days" in data:
        try:
            days = float(data.get("log_retention_days"))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "日志清空周期必须是数字"}), 400
        if days < 1 or days > 365:
            return jsonify({"ok": False, "error": "日志清空周期范围 1-365 天"}), 400
        now = time.time()
        with _panel_cfg_lock:
            cfg = _load_panel_cfg()
            cfg["log_retention_days"] = days
            last = float(cfg.get("last_log_cleanup") or 0)
            if not last:
                cfg["last_log_cleanup"] = now
            cfg["next_log_cleanup"] = float(cfg.get("last_log_cleanup") or now) + days * 86400
            _atomic_write_json(PANEL_FILE, cfg)
    return jsonify({"ok": True, **_settings_view()})


''' + marker2
s = s.replace(marker2, routes, 1)

# main(): start log cleaner too
old_main = '''    try:
        monitor.start()
    except Exception:
        log.exception("启动账号巡检线程失败")'''
new_main = '''    try:
        monitor.start()
        log_cleaner.start()
    except Exception:
        log.exception("启动后台线程失败")'''
assert old_main in s
s = s.replace(old_main, new_main, 1)

assert s != orig
open(p, "w", encoding="utf-8", newline="\n").write(s)
print("panel.py v2 patched OK")
