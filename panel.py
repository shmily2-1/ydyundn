#!/usr/bin/env python3
"""移动云电脑保活面板（统一二开版）

- 公众版（ecloud）：通过 HTTP 转发到内嵌上游 1936-zero/ecloud-cmsszte-alive 的 Web 后端
  （默认 127.0.0.1:18081，多账号卡片、登录/短信/桌面/Path B 保活全部复用上游实现）。
- 政企版（V3.8.2）：面板进程内直接复用 imHansiy/ecloud-cloudpc-keepalive 的协议模块，
  提供多账号运行时 + desktopUptime 桌面会话保活线程。
- 面板自身：管理密码登录（签名 cookie 会话）、统一账号 API（/api/p/* 与 /api/e/*）、单页前端。

命令行：
  python panel.py                       # 启动面板（默认 0.0.0.0:8088）
  python panel.py set-password <密码>    # 设置/重置面板管理密码
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime
from functools import wraps
from pathlib import Path

import requests
from flask import Flask, Response, jsonify, make_response, render_template, request

PANEL_ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("ECLOUD_PANEL_DATA", str(PANEL_ROOT / "data")))
ENT_DIR = PANEL_ROOT / "vendor" / "enterprise"
PUBLIC_BASE = os.environ.get("ECLOUD_PUBLIC_BASE", "http://127.0.0.1:18081").rstrip("/")
PUBLIC_TOKEN = os.environ.get("ECLOUD_PUBLIC_TOKEN", "").strip()
PANEL_URL = os.environ.get("ECLOUD_PANEL_URL", "http://127.0.0.1:8088").rstrip("/")
COOKIE_NAME = "ecloud_panel_session"
SESSION_TTL = 7 * 24 * 3600
PANEL_FILE = DATA_DIR / "panel.json"
ENT_FILE = DATA_DIR / "enterprise_accounts.json"
NOTIFY_FILE = DATA_DIR / "notify.json"
DESKTOP_INFO_FILE = DATA_DIR / "desktop_info.json"
KA_STATS_FILE = DATA_DIR / "ka_stats.json"
CARD_ORDER_FILE = DATA_DIR / "card_order.json"
EXPIRY_STATE_FILE = DATA_DIR / "expiry_state.json"
SECRET_FILE = DATA_DIR / "panel_secret"

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("panel")

DATA_DIR.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _atomic_write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _read_secret() -> str:
    try:
        if SECRET_FILE.is_file():
            s = SECRET_FILE.read_text(encoding="utf-8").strip()
            if len(s) >= 16:
                return s
    except OSError:
        pass
    s = secrets.token_hex(32)
    SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    SECRET_FILE.write_text(s + "\n", encoding="utf-8")
    try:
        os.chmod(SECRET_FILE, 0o600)
    except OSError:
        pass
    return s


_SECRET = _read_secret()


def _hash_pw(password: str, salt: str | None = None, iterations: int = 150000) -> dict:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), iterations
    )
    return {"salt": salt, "hash": dk.hex(), "iterations": iterations}


def _check_pw(password: str, rec: dict) -> bool:
    try:
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(rec["salt"]),
            int(rec.get("iterations", 150000)),
        )
        return hmac.compare_digest(dk.hex(), rec.get("hash", ""))
    except Exception:
        return False


def _load_panel_cfg() -> dict:
    if PANEL_FILE.is_file():
        try:
            data = json.loads(PANEL_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception as e:
            log.warning("读取面板配置失败: %s", e)
    return {}


def _sign(v: str) -> str:
    return hmac.new(_SECRET.encode("utf-8"), v.encode("utf-8"), hashlib.sha256).hexdigest()


def _issue_session() -> str:
    exp = str(int(time.time()) + SESSION_TTL)
    return f"{exp}.{_sign(exp)}"


def _session_ok(token: str) -> bool:
    try:
        exp_s, sig = (token or "").split(".", 1)
        if not hmac.compare_digest(sig, _sign(exp_s)):
            return False
        return int(exp_s) > int(time.time())
    except Exception:
        return False


def _body() -> dict:
    data = request.get_json(force=True, silent=True)
    return data if isinstance(data, dict) else {}


# ---------------------------------------------------------------------------
# 政企版协议模块（vendor/enterprise，来自 imHansiy/ecloud-cloudpc-keepalive）
# ---------------------------------------------------------------------------
def _load_enterprise_modules() -> dict:
    ent_dir = str(ENT_DIR)
    if ent_dir not in sys.path:
        sys.path.insert(0, ent_dir)
    import config as ent_config
    import device as ent_device
    import login as ent_login
    import desktop_list as ent_desktop_list
    import desktop_session as ent_desktop_session
    from ecloud_client import EcloudError, EcloudHttpUtil

    return {
        "config": ent_config,
        "device": ent_device,
        "login": ent_login,
        "desktop_list": ent_desktop_list,
        "desktop_session": ent_desktop_session,
        "EcloudError": EcloudError,
        "EcloudHttpUtil": EcloudHttpUtil,
    }


_ENT = _load_enterprise_modules()


def _token_maybe_expired(err) -> bool:
    msg = (getattr(err, "message", None) or str(err) or "").lower()
    return any(h in msg for h in ["token", "失效", "未登录", "expire", "401", "授权", "过期", "登录"])


def _ent_token_ttl_seconds() -> float:
    try:
        return max(10.0, float(os.environ.get("ECLOUD_ENT_TOKEN_TTL_SECONDS", "1800") or 1800))
    except (TypeError, ValueError):
        return 1800.0


def _ent_token_refresh_margin_seconds() -> float:
    try:
        return max(0.0, float(os.environ.get("ECLOUD_ENT_TOKEN_REFRESH_MARGIN_SECONDS", "120") or 120))
    except (TypeError, ValueError):
        return 120.0


def _err_text(err) -> str:
    return getattr(err, "message", None) or str(err) or err.__class__.__name__


def _ent_poweron_timeout_seconds() -> float:
    try:
        return max(10.0, float(os.environ.get("ECLOUD_ENT_POWERON_TIMEOUT", "300") or 300))
    except (TypeError, ValueError):
        return 300.0


def _ent_pathb_enabled() -> bool:
    raw = str(os.environ.get("ECLOUD_ENT_PATHB", "1") or "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _ent_pathb_vendors() -> set[str]:
    raw = str(os.environ.get("ECLOUD_ENT_PATHB_VENDORS", "CMSSZTE") or "CMSSZTE")
    return {s.strip().upper() for s in raw.split(",") if s.strip()}


def _ent_pathb_heart_seconds() -> float:
    try:
        return min(120.0, max(5.0, float(os.environ.get("ECLOUD_ENT_PATHB_HEART", "35") or 35)))
    except (TypeError, ValueError):
        return 35.0


def _ent_pathb_timeout_seconds() -> float:
    try:
        return max(60.0, float(os.environ.get("ECLOUD_ENT_PATHB_TIMEOUT", "300") or 300))
    except (TypeError, ValueError):
        return 300.0


def _ent_zte_enabled() -> bool:
    raw = str(os.environ.get("ECLOUD_ENT_ZTE", "1") or "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _ent_zte_vendors() -> set[str]:
    raw = str(os.environ.get("ECLOUD_ENT_ZTE_VENDORS", "ZTE") or "ZTE")
    return {s.strip().upper() for s in raw.split(",") if s.strip()}


def _text_maybe_token_expired(text) -> bool:
    msg = str(text or "").lower()
    return any(h in msg for h in ["token", "失效", "未登录", "expire", "401", "授权", "过期"])


def _is_no_uptime_error(err) -> bool:
    code = str(getattr(err, "code", "") or "")
    msg = _err_text(err)
    return code == "NO_UPTIME" or any(
        h in msg for h in ("未返回运行时长", "返回无效运行时长", "桌面可能已关机")
    )


def _uptime_text_to_seconds(value) -> int:
    s = str(value or "")
    total = 0
    for unit, mult in (("天", 86400), ("小时", 3600), ("分", 60), ("秒", 1)):
        m = re.search(r"(\d+)\s*" + unit, s)
        if m:
            try:
                total += int(m.group(1)) * mult
            except ValueError:
                pass
    return total


def _extract_cloud_users(info) -> list[dict]:
    """从 /user/getLoginUserInfo 响应中提取移动云账号用户名列表。"""
    users: list[dict] = []
    if isinstance(info, dict):
        for u in info.get("userInfoList") or []:
            if not isinstance(u, dict):
                continue
            name = str(u.get("userName") or "").strip()
            if not name:
                continue
            users.append({
                "userName": name,
                "userTypeName": str(u.get("userTypeName") or ""),
                "tenantName": str(u.get("tenantName") or ""),
                "userId": str(u.get("userId") or ""),
            })
    return users


def _pick_cloud_username(users: list[dict], edition: str = "enterprise") -> str:
    pref = "公众版" if edition == "public" else "政企版"
    names: list[str] = []
    for u in users:
        if pref in str(u.get("userTypeName") or ""):
            n = str(u.get("userName") or "").strip()
            if n and n not in names:
                names.append(n)
    if not names:
        for u in users:
            n = str(u.get("userName") or "").strip()
            if n and n not in names:
                names.append(n)
    return " / ".join(names)


def _normalize_sms_code(code) -> str:
    """去掉空白并把全角数字转半角（与上游 normalize_sms_code 对齐）。"""
    s = "" if code is None else str(code).strip()
    s = "".join(s.split())
    return s.translate(str.maketrans("０１２３４５６７８９", "0123456789"))


# ---------------------------------------------------------------------------
# 政企版单账号运行时
# ---------------------------------------------------------------------------
class EntAccount:
    """政企版账号：协议登录 + desktopUptime 桌面会话保活线程。"""

    def __init__(self, mgr: "EnterpriseManager", meta: dict):
        self.mgr = mgr
        self.id = str(meta["id"])
        self._meta = meta
        self._lock = threading.RLock()
        self._http = None
        self._mobile = ""
        self._login_type = ""
        self._login_code = None
        self._logs: deque = deque(maxlen=600)
        self._log_seq = 0
        self._thread: threading.Thread | None = None
        self._stop_ev = threading.Event()
        self._starting = False
        self._ka = {
            "running": False,
            "health": "stopped",
            "mode": "http-uptime",
            "instance_id": "",
            "interval": int(meta.get("keepalive_interval") or 300),
            "rounds": 0,
            "last_uptime": "",
            "last_error": "",
            "last_heart_ok": None,
            "consecutive_errors": 0,
            "started_at": None,
            "last_success_at": None,
        }
        if not self._meta.get("device_uid"):
            self._meta["device_uid"] = str(uuid.uuid4())
            self.mgr.save()
        self._load_logs_file()

    # ------------------------------------------------------------------ logs
    def _logs_file(self) -> Path:
        return DATA_DIR / "ent_logs" / f"{self.id}.jsonl"

    def _load_logs_file(self) -> None:
        p = self._logs_file()
        if not p.is_file():
            return
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()[-200:]
            for ln in lines:
                try:
                    e = json.loads(ln)
                    if isinstance(e, dict) and "msg" in e:
                        self._logs.append(e)
                        self._log_seq = max(self._log_seq, int(e.get("seq") or 0))
                except Exception:
                    continue
        except OSError:
            pass

    def log(self, level: str, msg: str) -> dict:
        with self._lock:
            self._log_seq = max(int(time.time() * 1000), self._log_seq + 1)
            entry = {
                "seq": self._log_seq,
                "time": datetime.now().strftime("%H:%M:%S"),
                "level": level,
                "msg": str(msg),
            }
            self._logs.append(entry)
        try:
            p = self._logs_file()
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass
        return entry

    def get_logs(self, since: int = 0) -> list[dict]:
        with self._lock:
            return [e for e in self._logs if int(e.get("seq") or 0) > since]

    def clear_logs(self) -> dict:
        with self._lock:
            self._logs.clear()
        try:
            self._logs_file().unlink()
        except OSError:
            pass
        return {"ok": True}

    # ------------------------------------------------------------------ http / token
    def get_http(self):
        with self._lock:
            if self._http is None:
                dev = _ENT["device"].detect(device_uid=self._meta.get("device_uid"))
                self._http = _ENT["EcloudHttpUtil"](dev.to_common_params())
            tok = str(self._meta.get("access_token") or "").strip()
            if tok:
                try:
                    self._http.set_token(tok)
                except Exception:
                    pass
            return self._http

    def set_token(self, token: str, access_ticket: str = "") -> None:
        if not isinstance(token, str) or not token.strip():
            return
        token = token.strip()
        with self._lock:
            self._meta["access_token"] = token
            self._meta["token_issued_at"] = time.time()
            if isinstance(access_ticket, str) and access_ticket.strip():
                self._meta["access_ticket"] = access_ticket.strip()
            self._meta["updated_at"] = _now_iso()
            self.mgr.save()
            if self._http is not None:
                try:
                    self._http.set_token(token)
                except Exception:
                    pass

    # ------------------------------------------------------------------ cloud username
    def refresh_user_info(self) -> dict:
        if not self._meta.get("access_token"):
            return {"ok": False, "error": "未登录"}
        http = self.get_http()
        try:
            info = http.post("/user/getLoginUserInfo")
        except Exception as e:
            return {"ok": False, "error": f"获取用户名失败: {_err_text(e)[:160]}"}
        users = _extract_cloud_users(info)
        if not users:
            return {"ok": False, "error": "接口未返回用户名"}
        name = _pick_cloud_username(users, "enterprise")
        with self._lock:
            self._meta["cloud_users"] = users
            self._meta["cloud_username"] = name
            self._meta["updated_at"] = _now_iso()
            self.mgr.save()
        return {"ok": True, "cloud_username": name, "cloud_users": users}

    def _populate_cloud_user(self) -> None:
        try:
            self.refresh_user_info()
        except Exception:
            pass

    # ------------------------------------------------------------------ public meta
    def public_meta(self) -> dict:
        with self._lock:
            m = self._meta
            ka = dict(self._ka)
            return {
                "id": self.id,
                "edition": "enterprise",
                "label": m.get("label") or self.id,
                "username": m.get("username") or "",
                "cloud_username": m.get("cloud_username") or "",
                "cloud_users": m.get("cloud_users") or [],
                "logged_in": bool(m.get("access_token")),
                "has_password": bool(m.get("password")),
                "instance_id": m.get("instance_id") or "",
                "machine_id": m.get("machine_id") or "",
                "machine_name": m.get("machine_name") or "",
                "device_uid": (m.get("device_uid") or "")[:12],
                "plain_ready": False,
                "keepalive_interval": int(m.get("keepalive_interval") or 300),
                "account_keepalive_interval": 0,
                "keepalive": ka,
                "account_keepalive": {
                    "running": False,
                    "health": "stopped",
                    "interval": 0,
                    "rounds": 0,
                    "last_error": "",
                    "consecutive_errors": 0,
                    "started_at": None,
                    "last_success_at": None,
                },
                "starting": bool(self._starting),
                "last_error": self._ka.get("last_error") or "",
                "updated_at": m.get("updated_at") or "",
            }

    # ------------------------------------------------------------------ login
    def login(self, username: str, password: str) -> dict:
        username = (username or "").strip()
        password = password or ""
        if not username or not password:
            return {"status": "failed", "error": "账号和密码不能为空"}
        with self._lock:
            self._meta["username"] = username
            self._meta["password"] = password
            self._meta["updated_at"] = _now_iso()
            self.mgr.save()
        http = self.get_http()
        try:
            http.clear_token()
        except Exception:
            pass
        self.log("INFO", f"登录中: user={username}")
        try:
            result = _ENT["login"].login_with_password(http, username, password)
        except Exception as e:
            self.log("ERROR", f"登录异常: {type(e).__name__}: {e}")
            return {"status": "failed", "error": f"登录异常: {type(e).__name__}: {e}"}

        LR = _ENT["login"].LoginResult
        status = result.get("status")
        if status == LR.SUCCESS:
            token = result.get("access_token") or ""
            if not token:
                self.log("ERROR", "登录返回成功但缺少 access_token")
                return {"status": "failed", "error": "登录成功但未返回 access_token"}
            self.set_token(token, access_ticket=result.get("access_ticket") or "")
            with self._lock:
                self._login_type = ""
                self._mobile = ""
                self._login_code = None
            self._populate_cloud_user()
            self.log("INFO", "登录成功")
            return {"status": "success", "token": token[:20] + "..."}
        if status == LR.NEED_DEVICE_TRUST:
            with self._lock:
                self._mobile = result.get("mobile", "") or ""
                self._login_type = "device_trust"
                self._login_code = result.get("login_code")
            return {
                "status": "need_sms",
                "mobile": self._mobile,
                "login_type": "device_trust",
                "message": "该设备未授信，需要短信验证",
            }
        if status == LR.NEED_TWO_FACTOR:
            with self._lock:
                self._mobile = result.get("mobile", "") or ""
                self._login_type = "two_factor"
                self._login_code = result.get("login_code")
            return {
                "status": "need_sms",
                "mobile": self._mobile,
                "login_type": "two_factor",
                "message": "需要二次短信验证",
            }
        if status == LR.NEED_ENHANCED_SMS:
            with self._lock:
                self._mobile = result.get("mobile", "") or ""
                self._login_type = "enhanced_sms"
                self._login_code = result.get("login_code")
            return {
                "status": "need_sms",
                "mobile": self._mobile,
                "login_type": "enhanced_sms",
                "message": "需要增强策略短信验证",
            }
        if status == LR.NEED_4A:
            return {"status": "failed", "error": "需要 4A MFA 验证，暂不支持"}
        err = result.get("error") or "登录失败"
        self.log("ERROR", f"登录失败: {err}")
        return {"status": "failed", "error": err}

    def send_sms(self, mobile: str = "") -> dict:
        with self._lock:
            mobile = (mobile or self._mobile or "").strip()
            login_type = self._login_type
            username = self._meta.get("username") or ""
        if not mobile:
            return {"ok": False, "error": "缺少手机号"}
        http = self.get_http()
        try:
            if login_type == "two_factor":
                http.post(
                    _ENT["config"].Endpoint.LOGIN_AUTH_TWOFACTOR_GET,
                    {"mobile": mobile, "userName": username},
                )
            elif login_type == "device_trust":
                # 未授信设备分支必须用 codeType=trust，否则校验会返回 30002004 验证码验证失败
                _ENT["login"].send_sms(http, mobile, code_type="trust")
            else:
                _ENT["login"].send_sms(http, mobile, code_type="login")
            with self._lock:
                self._mobile = mobile
            self.log("INFO", f"短信已发送 mobile={mobile[-4:].rjust(len(mobile), '*')}")
            return {"ok": True, "mobile": mobile}
        except Exception as e:
            err = _err_text(e)
            self.log("ERROR", f"发送短信失败: {err}")
            return {"ok": False, "error": err}

    def verify_sms(self, mobile: str = "", code: str = "", login_type: str = "") -> dict:
        code = _normalize_sms_code(code)
        if not code:
            return {"status": "failed", "error": "验证码不能为空"}
        with self._lock:
            mobile = (mobile or self._mobile or "").strip()
            login_type = (login_type or self._login_type or "device_trust").strip()
            username = self._meta.get("username") or ""
            password = self._meta.get("password") or ""
            login_code = self._login_code
        if not mobile:
            return {"status": "failed", "error": "缺少手机号"}
        http = self.get_http()
        self.log("INFO", f"verify sms start: login_type={login_type} mobile_present={bool(mobile)}")
        try:
            if login_type == "device_trust":
                r = _ENT["login"].complete_device_trust(http, mobile, code, username, code=login_code)
            elif login_type == "two_factor":
                r = _ENT["login"].complete_two_factor(http, mobile, username, password, code, code=login_code)
            elif login_type == "enhanced_sms":
                r = _ENT["login"].complete_enhanced_sms(http, mobile, username, code, code=login_code)
            else:
                return {"status": "failed", "error": f"未知登录类型: {login_type}"}
        except Exception as e:
            err = _err_text(e)
            ec = getattr(e, "code", "") or ""
            self.log("ERROR", f"短信验证失败: {err}" + (f" (code={ec})" if ec else ""))
            return {"status": "failed", "error": err, "error_code": ec or None}

        LR = _ENT["login"].LoginResult
        if r.get("status") == LR.SUCCESS:
            token = r.get("access_token") or ""
            if not token:
                return {"status": "failed", "error": "验证成功但未返回 access_token"}
            self.set_token(token, access_ticket=r.get("access_ticket") or "")
            with self._lock:
                self._login_type = ""
                self._mobile = mobile
                self._login_code = None
            self._populate_cloud_user()
            self.log("INFO", "短信验证成功，已登录")
            return {"status": "success", "token": token[:20] + "..."}
        if r.get("status") == LR.NEED_4A:
            return {"status": "failed", "error": "需要 4A MFA 验证，暂不支持"}
        err = r.get("error") or "验证失败"
        self.log("ERROR", f"短信验证失败: {err}")
        return {"status": "failed", "error": err}

    def relogin(self):
        with self._lock:
            u = str(self._meta.get("username") or "").strip()
            p = str(self._meta.get("password") or "")
            old_tok = str(self._meta.get("access_token") or "").strip()
        if not u or not p:
            return None
        r = self.login(u, p)
        if r.get("status") == "success":
            with self._lock:
                tok = str(self._meta.get("access_token") or "").strip()
            return tok or None
        # 登录失败时 login() 已清掉 HTTP 客户端上的 token，恢复旧 token，避免后续请求处于无 token 状态
        if old_tok:
            try:
                self.get_http().set_token(old_tok)
            except Exception:
                pass
        return None

    # ------------------------------------------------------------------ desktops
    def list_desktops(self, _retry: bool = False) -> dict:
        if not self._meta.get("access_token"):
            return {"ok": False, "error": "未登录", "desktops": []}
        http = self.get_http()
        try:
            desktops = _ENT["desktop_list"].get_desktop_list(http)
            result = []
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
                )
            try:
                statuses = _ENT["desktop_list"].get_desktop_status(http, desktops)
                for r in result:
                    r["status"] = statuses.get(r["instance_id"], r.get("status") or "?")
            except Exception:
                pass
            return {"ok": True, "desktops": result}
        except Exception as e:
            if not _retry and _token_maybe_expired(e) and self.relogin():
                return self.list_desktops(_retry=True)
            err = _err_text(e)
            return {"ok": False, "error": err, "desktops": []}

    # ------------------------------------------------------------------ keepalive
    def start_keepalive(self, instance_id: str = "", machine_id: str = "", interval: int = 300) -> dict:
        if not self._meta.get("access_token"):
            return {"ok": False, "error": "未登录"}
        try:
            interval = int(interval)
        except (TypeError, ValueError):
            return {"ok": False, "error": "保活间隔必须是数字"}
        interval = max(30, interval)
        with self._lock:
            if self._starting or self._ka.get("running"):
                return {"ok": False, "error": "该账号保活正在启动或已在运行"}
            self._starting = True
            inst = (instance_id or self._meta.get("instance_id") or "").strip()
            mid = (machine_id or self._meta.get("machine_id") or "").strip()
        try:
            origin_hint = ""
            if not inst:
                r = self.list_desktops()
                ds = r.get("desktops") or []
                if not ds:
                    with self._lock:
                        self._starting = False
                    return {"ok": False, "error": r.get("error") or "账号下没有可用桌面"}
                inst = ds[0].get("instance_id", "")
                mid = ds[0].get("machine_id", "") or mid
                origin_hint = str(ds[0].get("vendor") or "").strip()
                if not inst:
                    with self._lock:
                        self._starting = False
                    return {"ok": False, "error": "桌面列表缺少 instance_id"}
            with self._lock:
                self._meta["instance_id"] = inst
                if mid:
                    self._meta["machine_id"] = mid
                if origin_hint:
                    self._meta["origin_company_code"] = origin_hint
                self._meta["keepalive_interval"] = interval
                self._meta["keepalive_desired"] = True
                self._meta["updated_at"] = _now_iso()
                self.mgr.save()
                stop_ev = threading.Event()
                self._stop_ev = stop_ev
                self._ka.update(
                    {
                        "running": True,
                        "health": "starting",
                        "instance_id": inst,
                        "interval": interval,
                        "rounds": 0,
                        "last_uptime": "",
                        "last_error": "",
                        "consecutive_errors": 0,
                        "started_at": _now_iso(),
                        "last_success_at": None,
                    }
                )
                self._starting = False
                t = threading.Thread(
                    target=self._ka_loop,
                    args=(inst, mid, interval, stop_ev),
                    daemon=True,
                    name=f"ent-ka-{self.id}",
                )
                self._thread = t
            t.start()
            self.log("INFO", f"保活已启动: instance={inst[:20]} interval={interval}s")
            return {"ok": True, "account": self.public_meta()}
        except Exception as e:
            with self._lock:
                self._starting = False
            return {"ok": False, "error": f"启动保活失败: {e}"}

    def _ka_stats_account(self) -> dict:
        with self._lock:
            m = self._meta
            return {
                "key": f"enterprise:{self.id}",
                "edition": "enterprise",
                "id": self.id,
                "label": str(m.get("label") or self.id),
                "username": str(m.get("username") or ""),
                "cloud_username": str(m.get("cloud_username") or ""),
            }

    def _refresh_token_if_needed(self, interval: float) -> None:
        now = time.time()
        with self._lock:
            issued = float(self._meta.get("token_issued_at") or 0)
        ttl = _ent_token_ttl_seconds()
        margin = _ent_token_refresh_margin_seconds()
        try:
            iv = max(0.0, float(interval or 0))
        except (TypeError, ValueError):
            iv = 300.0
        due = issued <= 0 or (now - issued) + iv >= ttl - margin
        if not due:
            return
        if issued <= 0:
            self.log("INFO", "尚未记录 token 签发时间，主动重新登录刷新登录态")
        else:
            self.log("INFO", f"token 已使用约 {max(0, int((now - issued) // 60))} 分钟，临近有效期，主动刷新登录态")
        tok = self.relogin()
        if tok:
            self.log("INFO", "token 主动刷新成功")
        else:
            self.log("WARN", "token 主动刷新失败，保留现有登录态继续尝试")
            if issued <= 0:
                with self._lock:
                    self._meta["token_issued_at"] = now
                    self._meta["updated_at"] = _now_iso()
                    self.mgr.save()

    def _track_uptime_change(self, prev_sec, uptime) -> int:
        sec = _uptime_text_to_seconds(uptime)
        if prev_sec is not None and sec > 0 and prev_sec > 120 and sec + 60 < prev_sec:
            self.log(
                "WARN",
                f"检测到云桌面重启，运行时长重置: 之前约 {prev_sec // 3600}小时{(prev_sec % 3600) // 60}分"
                f" -> 当前 {uptime}",
            )
        return sec if sec > 0 else prev_sec

    def _recover_keepalive(self, http, session, inst: str, mid: str, stop_ev: threading.Event) -> str:
        """保活异常时自动恢复：先短重试，再检查桌面是否关机并自动开机，最后轮询直到恢复。"""
        uptime_offline = False
        for delay in (2, 5):
            if stop_ev.wait(delay):
                return ""
            try:
                up = session.report_uptime()
                self.log("INFO", f"瞬时异常自动重试保活成功: {up}")
                return str(up)
            except Exception as e:
                if _token_maybe_expired(e):
                    return ""
                if _is_no_uptime_error(e):
                    uptime_offline = True

        ds = _ENT["desktop_list"]
        target = None
        try:
            desktops = ds.get_desktop_list(http)
            for d in desktops:
                if d.instance_id == inst:
                    target = d
                    break
        except Exception as e:
            self.log("WARN", f"自动恢复: 获取桌面列表失败: {_err_text(e)}")
        if target is not None:
            with self._lock:
                changed = False
                if getattr(target, "machine_id", "") and target.machine_id != self._meta.get("machine_id"):
                    self._meta["machine_id"] = target.machine_id
                    changed = True
                if getattr(target, "machine_name", "") and target.machine_name != self._meta.get("machine_name"):
                    self._meta["machine_name"] = target.machine_name
                    changed = True
                if changed:
                    self._meta["updated_at"] = _now_iso()
                    self.mgr.save()
            status = ""
            try:
                status = str((ds.get_desktop_status(http, [target]) or {}).get(inst, "") or "")
            except Exception as e:
                self.log("WARN", f"自动恢复: 查询桌面状态失败: {_err_text(e)}")

            def _power_on() -> None:
                try:
                    mid2 = getattr(target, "machine_id", "") or mid
                    name2 = getattr(target, "machine_name", "") or ""
                    pool2 = getattr(target, "resource_pool_uid", "") or ""
                    ds.operate_desktop(http, mid2, name2, "available", pool2)
                    self.log("INFO", "自动开机请求已发送，等待桌面就绪…")
                except Exception as e:
                    self.log("WARN", f"自动开机请求返回: {_err_text(e)[:160]}")

            running_states = {"available", "running", "active", "on", "up", "started"}
            powering_states = {"onavailable", "starting", "powering", "booting", "creating"}
            if status and status.lower() in running_states:
                self.log("INFO", f"自动恢复: 桌面状态为 {status}，未检测到关机，继续重试保活")
            elif status and status.lower() in powering_states:
                self.log("INFO", f"自动恢复: 桌面正在开机（状态: {status}），等待就绪…")
            elif status:
                self.log("WARN", f"检测到云桌面关机/不可用（状态: {status}），正在自动开机恢复…")
                _power_on()
            elif uptime_offline:
                self.log("WARN", "检测到 desktopUptime 返回空（桌面已关机/不可用），未获取到桌面状态，仍尝试自动开机恢复…")
                _power_on()
            else:
                self.log("WARN", "自动恢复: 未获取到桌面状态，先继续重试保活，暂不执行开机")
        else:
            self.log("WARN", "自动恢复: 未找到目标桌面实例，继续重试保活")

        timeout = _ent_poweron_timeout_seconds()
        deadline = time.time() + timeout
        attempt = 0
        while not stop_ev.is_set() and time.time() < deadline:
            attempt += 1
            try:
                up = session.report_uptime()
                self.log("INFO", f"自动恢复成功（第 {attempt} 次探测）运行时长: {up}")
                return str(up)
            except Exception as e:
                if _token_maybe_expired(e):
                    return ""
                if attempt == 1 or attempt % 3 == 0:
                    self.log("INFO", f"等待桌面保活恢复…（第 {attempt} 次）: {_err_text(e)[:120]}")
            wait_s = min(5.0, max(0.0, deadline - time.time()))
            if wait_s <= 0:
                break
            if stop_ev.wait(wait_s):
                break
        self.log("WARN", f"自动恢复超时（{int(timeout)} 秒），桌面仍未就绪")
        return ""

    def _detect_keepalive_mode(self, http, inst: str, mid: str) -> tuple[str, str]:
        """判断该桌面走 Path B SPICE 会话保活还是 HTTP desktopUptime。"""
        with self._lock:
            origin = str(self._meta.get("origin_company_code") or "").strip()
        if not origin:
            try:
                desktops = _ENT["desktop_list"].get_desktop_list(http)
                target = None
                for d in desktops or []:
                    if d.instance_id == inst or (mid and d.machine_id == mid):
                        target = d
                        break
                if target is not None:
                    origin = str(getattr(target, "origin_company_code", "") or "").strip()
                    with self._lock:
                        changed = False
                        if origin and origin != self._meta.get("origin_company_code"):
                            self._meta["origin_company_code"] = origin
                            changed = True
                        if getattr(target, "machine_id", "") and target.machine_id != self._meta.get("machine_id"):
                            self._meta["machine_id"] = target.machine_id
                            changed = True
                        if getattr(target, "machine_name", "") and target.machine_name != self._meta.get("machine_name"):
                            self._meta["machine_name"] = target.machine_name
                            changed = True
                        if changed:
                            self._meta["updated_at"] = _now_iso()
                            self.mgr.save()
            except Exception as e:
                self.log("WARN", f"查询桌面厂商信息失败，暂按 HTTP 保活处理: {_err_text(e)[:160]}")
        if _ent_zte_enabled() and origin and origin.upper() in _ent_zte_vendors():
            return "zte_session", origin
        if _ent_pathb_enabled() and origin and origin.upper() in _ent_pathb_vendors():
            return "path_b", origin
        return "http-uptime", origin

    def _pathb_data_dir(self) -> Path:
        d = DATA_DIR / "ent_pathb" / self.id
        rep = d / "reports"
        rep.mkdir(parents=True, exist_ok=True)
        for p in (d, rep):
            try:
                os.chmod(p, 0o700)
            except OSError:
                pass
        return d

    def _run_pathb_worker(self, acct_dir: Path, req: dict, stop_ev: threading.Event,
                          timeout_s: float) -> tuple[dict | None, str]:
        req_path = acct_dir / "request.json"
        log_path = acct_dir / "worker.log"
        _atomic_write_json(req_path, req)
        try:
            if log_path.is_file() and log_path.stat().st_size > 2_000_000:
                lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]
                log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError:
            pass
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--worker", "pathb", str(req_path)]
        else:
            cmd = [sys.executable, str(PANEL_ROOT / "ent_pathb_worker.py"), str(req_path)]
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        p = None
        out = ""
        timed_out = False
        launch_err = ""
        try:
            with open(log_path, "a", encoding="utf-8") as lf:
                lf.write(f"\n--- {_now_iso()} Path B round ---\n")
                lf.flush()
                p = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=lf,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    cwd=str(acct_dir),
                )
                deadline = time.time() + timeout_s
                while True:
                    rc = p.poll()
                    if rc is not None:
                        break
                    if stop_ev.is_set():
                        try:
                            p.terminate()
                            p.wait(timeout=5)
                        except Exception:
                            try:
                                p.kill()
                                p.wait(timeout=3)
                            except Exception:
                                pass
                        break
                    if time.time() > deadline:
                        timed_out = True
                        try:
                            p.kill()
                            p.wait(timeout=3)
                        except Exception:
                            pass
                        break
                    time.sleep(0.25)
                if p.stdout is not None:
                    try:
                        out = p.communicate(timeout=5)[0] or ""
                    except Exception:
                        out = ""
        except Exception as e:
            launch_err = f"Path B worker 启动失败: {type(e).__name__}: {_err_text(e)}"
        finally:
            try:
                req_path.unlink()
            except OSError:
                pass
        if stop_ev.is_set():
            return None, "stopped"
        if timed_out:
            return None, f"Path B 单轮超时（{int(timeout_s)}s）"
        parsed = None
        for line in reversed((out or "").splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict) and "ok" in obj:
                    parsed = obj
                    break
            except Exception:
                continue
        if parsed is None:
            tail = ""
            try:
                lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                tail = " | ".join(lines[-2:])[:200]
            except OSError:
                pass
            rc = p.returncode if p is not None else "?"
            return None, launch_err or f"Path B worker 无有效结果(exit={rc}): {tail}"
        return parsed, ""

    def _ka_loop_pathb(self, inst: str, mid: str, interval: int, stop_ev: threading.Event) -> None:
        acct_dir = self._pathb_data_dir()
        cfg_path = acct_dir / "cloud_pc.json"
        plain_path = acct_dir / "connectstr.plain"
        out_dir = acct_dir / "reports"
        heart = _ent_pathb_heart_seconds()
        timeout_s = _ent_pathb_timeout_seconds()
        with self._lock:
            self._ka["mode"] = "path_b"
        self.log(
            "INFO",
            f"Path B SPICE 会话保活就绪: 每轮真实桌面心跳 {heart:.0f}s，运行时长校验，间隔 {interval}s",
        )
        prev_uptime_sec = None
        retry_now = False
        relogin_done = False
        while not stop_ev.is_set():
            if not retry_now:
                relogin_done = False
                try:
                    self._refresh_token_if_needed(interval)
                except Exception as e:
                    self.log("WARN", f"token 自动刷新检查失败: {_err_text(e)}")
                with self._lock:
                    self._ka["rounds"] = int(self._ka.get("rounds") or 0) + 1
                    rnd = self._ka["rounds"]
            else:
                with self._lock:
                    rnd = int(self._ka.get("rounds") or 0)
            retry_now = False
            with self._lock:
                token = str(self._meta.get("access_token") or "").strip()
                device_uid = str(self._meta.get("device_uid") or "")
                machine_name = str(self._meta.get("machine_name") or "")
                mid_now = str(self._meta.get("machine_id") or mid or "")
            if not token or not mid_now:
                err = "未登录或缺少 machine_id，无法执行 Path B"
                with self._lock:
                    self._ka["consecutive_errors"] = int(self._ka.get("consecutive_errors") or 0) + 1
                    self._ka.update({"last_error": err, "health": "error"})
                self.log("WARN", f"[{rnd}] {err}")
                _ka_stats_record("failure", self._ka_stats_account(), err)
                if stop_ev.wait(interval):
                    break
                continue

            req = {
                "token": token,
                "device_uid": device_uid,
                "instance_id": inst,
                "machine_id": mid_now,
                "machine_name": machine_name,
                "username": str(self._meta.get("username") or ""),
                "plain_path": str(plain_path),
                "cfg_path": str(cfg_path),
                "out_dir": str(out_dir),
                "heart_listen": heart,
            }
            res, run_err = self._run_pathb_worker(acct_dir, req, stop_ev, timeout_s)
            if stop_ev.is_set():
                break
            if res and res.get("ok"):
                uptime = str(res.get("last_uptime") or "")
                status = str(res.get("status") or "")
                changed = False
                with self._lock:
                    for k in ("cag_host", "cag_port", "csapip", "gateway_source"):
                        v = str(res.get(k) or "").strip()
                        if v and str(self._meta.get(k) or "") != v:
                            self._meta[k] = v
                            changed = True
                    if changed:
                        self._meta["updated_at"] = _now_iso()
                if changed:
                    self.mgr.save()
                if uptime:
                    prev_uptime_sec = self._track_uptime_change(prev_uptime_sec, uptime)
                with self._lock:
                    self._ka.update(
                        {
                            "last_uptime": uptime or self._ka.get("last_uptime") or "",
                            "last_error": "",
                            "consecutive_errors": 0,
                            "last_success_at": _now_iso(),
                            "health": "ok",
                            "last_heart_ok": True,
                        }
                    )
                self.log(
                    "INFO",
                    f"[{rnd}] Path B 保活成功: heart=True uptime={uptime or '-'} status={status or '-'}",
                )
                _ka_stats_record("success", self._ka_stats_account(), detail=uptime or "heart_ok")
                if stop_ev.wait(interval):
                    break
                continue

            err = run_err or str((res or {}).get("error") or "") or "Path B 心跳未收到"
            err = err[:240]
            if not relogin_done and _text_maybe_token_expired(err):
                relogin_done = True
                self.log("WARN", f"[{rnd}] Path B 失败: {err}，疑似 token 失效，尝试重新登录后立即重试")
                tok = self.relogin()
                if tok:
                    self.log("INFO", "重新登录成功，立即重试 Path B 保活")
                    retry_now = True
                    continue
                self.log("WARN", "重新登录失败，保留原登录态")
            with self._lock:
                self._ka["consecutive_errors"] = int(self._ka.get("consecutive_errors") or 0) + 1
                self._ka.update({"last_error": err, "health": "error", "last_heart_ok": False})
            self.log("WARN", f"[{rnd}] Path B 保活失败: {err}")
            _ka_stats_record("failure", self._ka_stats_account(), err)
            if stop_ev.wait(interval):
                break
        with self._lock:
            self._ka.update({"running": False, "health": "stopped"})
        self.log("INFO", "保活已停止")

    def _ka_loop_zte(self, inst: str, mid: str, interval: int, stop_ev: threading.Event) -> None:
        """ZTE 真实桌面会话常驻 worker 守护（实现在 ent_zte_loop.py）。"""
        import ent_zte_loop
        ent_zte_loop.run_zte_loop(self, inst, mid, interval, stop_ev)

    def _ka_loop(self, inst: str, mid: str, interval: int, stop_ev: threading.Event) -> None:
        http = self.get_http()
        mode, origin = self._detect_keepalive_mode(http, inst, mid)
        with self._lock:
            self._ka["mode"] = mode
        if mode == "zte_session":
            self.log("INFO", f"桌面厂商 {origin}，启用 ZTE 真实桌面会话保活")
            self._ka_loop_zte(inst, mid, interval, stop_ev)
            return
        if mode == "path_b":
            self.log("INFO", f"桌面厂商 {origin}，启用 Path B SPICE 会话保活")
            self._ka_loop_pathb(inst, mid, interval, stop_ev)
            return
        self.log("INFO", f"桌面厂商 {origin or '未知'}，使用 HTTP desktopUptime 保活")
        session = _ENT["desktop_session"].DesktopSession(http, inst, mid)
        prev_uptime_sec = None

        def _mark_success(uptime_text: str, prefix: str = "") -> None:
            nonlocal prev_uptime_sec
            prev_uptime_sec = self._track_uptime_change(prev_uptime_sec, uptime_text)
            with self._lock:
                self._ka.update(
                    {
                        "last_uptime": str(uptime_text),
                        "last_error": "",
                        "consecutive_errors": 0,
                        "last_success_at": _now_iso(),
                        "health": "ok",
                    }
                )
            msg = f"{prefix} 保活成功: {uptime_text}" if prefix else f"保活成功: {uptime_text}"
            self.log("INFO", msg)
            _ka_stats_record("success", self._ka_stats_account(), detail=str(uptime_text))

        while not stop_ev.is_set():
            try:
                self._refresh_token_if_needed(interval)
            except Exception as e:
                self.log("WARN", f"token 自动刷新检查失败: {_err_text(e)}")
            with self._lock:
                self._ka["rounds"] = int(self._ka.get("rounds") or 0) + 1
                rnd = self._ka["rounds"]
            try:
                uptime = session.report_uptime()
                _mark_success(str(uptime), f"[{rnd}]")
            except Exception as e:
                err = _err_text(e)
                if not _token_maybe_expired(e):
                    self.log("WARN", f"[{rnd}] 保活异常: {err}，尝试自动恢复…")
                    rec = self._recover_keepalive(http, session, inst, mid, stop_ev)
                    if rec:
                        _mark_success(str(rec), f"[{rnd}] 自动恢复后")
                        if stop_ev.wait(interval):
                            break
                        continue
                    if stop_ev.is_set():
                        break
                    with self._lock:
                        self._ka["consecutive_errors"] = int(self._ka.get("consecutive_errors") or 0) + 1
                        self._ka.update({"last_error": err, "health": "error"})
                    self.log("WARN", f"[{rnd}] 保活失败: {err}（自动恢复未成功）")
                    _ka_stats_record("failure", self._ka_stats_account(), err)
                else:
                    self.log("WARN", f"[{rnd}] 保活失败: {err}")
                    self.log("INFO", "token 可能失效，尝试重新登录...")
                    tok = self.relogin()
                    if tok:
                        self.log("INFO", "重新登录成功，立即重试保活")
                        try:
                            uptime = session.report_uptime()
                            _mark_success(str(uptime), f"[{rnd}]")
                        except Exception as e2:
                            err2 = _err_text(e2)
                            with self._lock:
                                self._ka["consecutive_errors"] = int(self._ka.get("consecutive_errors") or 0) + 1
                                self._ka.update({"last_error": err2, "health": "error"})
                            self.log("WARN", f"[{rnd}] 重新登录后重试保活失败: {err2}")
                            _ka_stats_record("failure", self._ka_stats_account(), err2)
                    else:
                        with self._lock:
                            self._ka["consecutive_errors"] = int(self._ka.get("consecutive_errors") or 0) + 1
                            self._ka.update({"last_error": "重新登录失败（可能需短信验证）", "health": "error"})
                        self.log("ERROR", "重新登录失败（可能需短信验证）")
                        _ka_stats_record("failure", self._ka_stats_account(), "重新登录失败")
            if stop_ev.wait(interval):
                break
        with self._lock:
            self._ka.update({"running": False, "health": "stopped"})
        self.log("INFO", "保活已停止")

    def stop_keepalive(self) -> dict:
        with self._lock:
            ev = self._stop_ev
            t = self._thread
        try:
            ev.set()
        except Exception:
            pass
        if t and t.is_alive():
            t.join(timeout=8)
        with self._lock:
            self._ka.update({"running": False, "health": "stopped"})
            self._meta["keepalive_desired"] = False
            self._meta["updated_at"] = _now_iso()
            self.mgr.save()
        return {"ok": True, "account": self.public_meta()}

    # ------------------------------------------------------------------ misc
    def update(self, **kwargs) -> dict:
        with self._lock:
            if "label" in kwargs:
                self._meta["label"] = str(kwargs["label"] or "").strip() or self.id
            if "password" in kwargs and kwargs["password"] is not None:
                self._meta["password"] = str(kwargs["password"] or "")
            if "keepalive_interval" in kwargs and kwargs["keepalive_interval"] is not None:
                try:
                    iv = int(kwargs["keepalive_interval"])
                except (TypeError, ValueError):
                    return {"ok": False, "error": "保活间隔必须是数字"}
                self._meta["keepalive_interval"] = max(30, iv)
            if "instance_id" in kwargs:
                self._meta["instance_id"] = str(kwargs["instance_id"] or "").strip()
            if "machine_id" in kwargs:
                self._meta["machine_id"] = str(kwargs["machine_id"] or "").strip()
            if "machine_name" in kwargs:
                self._meta["machine_name"] = str(kwargs["machine_name"] or "").strip()
            self._meta["updated_at"] = _now_iso()
            self.mgr.save()
            return {"ok": True, "account": self.public_meta()}

    def logout(self) -> dict:
        self.stop_keepalive()
        try:
            if self._meta.get("access_token"):
                _ENT["login"].logout(self.get_http())
        except Exception:
            pass
        with self._lock:
            self._meta.pop("access_token", None)
            self._meta["updated_at"] = _now_iso()
            self.mgr.save()
            if self._http is not None:
                try:
                    self._http.clear_token()
                except Exception:
                    pass
        self.log("INFO", "已登出")
        return {"ok": True, "account": self.public_meta()}


# ---------------------------------------------------------------------------
# 政企版多账号管理器
# ---------------------------------------------------------------------------
class EnterpriseManager:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.path = data_dir / "enterprise_accounts.json"
        self._lock = threading.RLock()
        self._accounts: dict[str, EntAccount] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as e:
            log.warning("加载政企版账号失败: %s", e)
            return
        metas = data.get("accounts") if isinstance(data, dict) else data
        if isinstance(metas, dict):
            metas = list(metas.values())
        for meta in metas or []:
            if isinstance(meta, dict) and meta.get("id"):
                try:
                    self._accounts[str(meta["id"])] = EntAccount(self, meta)
                except Exception as e:
                    log.warning("初始化政企版账号失败 %s: %s", meta.get("id"), e)

    def save(self) -> None:
        with self._lock:
            data = {"accounts": [a._meta for a in self._accounts.values()]}
        _atomic_write_json(self.path, data)

    def list_meta(self) -> list[dict]:
        with self._lock:
            accs = list(self._accounts.values())
        return [a.public_meta() for a in accs]

    def get(self, aid: str) -> EntAccount | None:
        with self._lock:
            return self._accounts.get(aid)

    def create(self, label: str = "", username: str = "", password: str = "") -> dict:
        label = (label or username or "账号").strip()
        base = "".join(ch if ch.isalnum() else "-" for ch in (username or label))[:24].strip("-") or "acct"
        aid = f"ent-{base}-{uuid.uuid4().hex[:6]}"
        created = _now_iso()
        meta = {
            "id": aid,
            "label": label,
            "username": username,
            "password": password,
            "device_uid": str(uuid.uuid4()),
            "access_token": "",
            "instance_id": "",
            "machine_id": "",
            "machine_name": "",
            "keepalive_interval": 300,
            "keepalive_desired": False,
            "created_at": created,
            "updated_at": created,
        }
        with self._lock:
            acc = EntAccount(self, meta)
            self._accounts[aid] = acc
        self.save()
        acc.log("INFO", f"账号卡片已创建 label={label}")
        return {"account": acc.public_meta()}

    def delete(self, aid: str) -> dict:
        with self._lock:
            acc = self._accounts.pop(aid, None)
        if not acc:
            return {"ok": False, "error": "账号不存在"}
        try:
            acc.stop_keepalive()
        except Exception:
            pass
        self.save()
        try:
            (DATA_DIR / "ent_logs" / f"{aid}.jsonl").unlink()
        except OSError:
            pass
        return {"ok": True}

    def resume_desired(self) -> int:
        """面板启动时恢复上次处于保活状态的政企版账号。"""
        with self._lock:
            accs = list(self._accounts.values())
        resumed = 0
        for acc in accs:
            try:
                m = acc._meta
                if not m.get("keepalive_desired") or not m.get("access_token") or not m.get("instance_id"):
                    continue
                try:
                    iv = int(m.get("keepalive_interval") or 300)
                except (TypeError, ValueError):
                    iv = 300
                r = acc.start_keepalive(
                    instance_id=str(m.get("instance_id") or ""),
                    machine_id=str(m.get("machine_id") or ""),
                    interval=iv,
                )
                if r.get("ok"):
                    resumed += 1
                    acc.log("INFO", "面板启动：已自动恢复保活")
                else:
                    acc.log("WARN", f"面板启动：自动恢复保活未启动: {r.get('error')}")
            except Exception as e:
                log.warning("恢复政企版保活失败 %s: %s", getattr(acc, "id", "?"), e)
        return resumed


ent_mgr = EnterpriseManager(DATA_DIR)


# ---------------------------------------------------------------------------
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

    发现「登录态失效」或「保活持续未恢复」时发企业微信告警（每次故障只告警一次，
    恢复后再发一条恢复通知）；自动重登/重试恢复的瞬时失败不告警；
    手动登出会 suppress 一段时间，避免误报。
    """

    def __init__(self, interval: float | None = None):
        self.interval = float(interval or os.environ.get("ECLOUD_NOTIFY_CHECK_INTERVAL", "30"))
        try:
            self.keepalive_confirm_polls = max(2, int(os.environ.get("ECLOUD_NOTIFY_FAIL_CONFIRM_POLLS", "2") or 2))
        except (TypeError, ValueError):
            self.keepalive_confirm_polls = 2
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
            try:
                self.check_expiry()
            except Exception:
                log.exception("云电脑到期巡检异常")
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
            alert_type = ""
            keep_name = ""
            keep_rounds = 0
            keep_errors = 0
            with self._lock:
                st = self._status.get(key) or {}
                seen_logged = bool(st.get("seen_logged"))
            if not logged and seen_logged:
                reason = "账号未登录或登录态已失效"
                alert_type = "account"
            if not reason:
                for name, k in (("桌面保活", ka), ("账号保活", aka)):
                    if not k.get("running"):
                        continue
                    ce = k.get("consecutive_errors")
                    bad = (ce is not None and int(ce or 0) >= 1) or (ce is None and k.get("health") == "error")
                    if bad:
                        keep_name = name
                        keep_errors = int(ce or 0) if ce is not None else 1
                        try:
                            keep_rounds = int(k.get("rounds") or 0)
                        except (TypeError, ValueError):
                            keep_rounds = 0
                        reason = f"{name}失败: {k.get('last_error') or '未知错误'}"
                        alert_type = "keepalive"
                        break

            do_send = None
            recover_type = ""
            with self._lock:
                st = self._status.setdefault(
                    key,
                    {"bad": 0, "alerted": False, "kind": "", "alert_type": "", "seen_logged": False, "last_alert_at": 0.0},
                )
                if logged:
                    st["seen_logged"] = True
                suppressed = self._suppress.get(key, 0) > now
                if reason:
                    st["bad"] += 1
                else:
                    st["bad"] = 0
                # 保活失败：连续多次巡检确认仍未恢复才告警，自动重登恢复的瞬时失败不通知；账号掉线同样连续 2 次确认
                need_bad = self.keepalive_confirm_polls if alert_type == "keepalive" else 2
                new_kind = bool(st["alerted"]) and st.get("alert_type") != alert_type
                if reason and st["bad"] >= need_bad and (not st["alerted"] or new_kind) and not suppressed:
                    st["alerted"] = True
                    st["kind"] = reason
                    st["alert_type"] = alert_type
                    st["last_alert_at"] = now
                    do_send = "alert"
                elif st["alerted"] and not reason and logged and not suppressed:
                    prev_type = st.get("alert_type") or ""
                    st["alerted"] = False
                    st["kind"] = ""
                    st["alert_type"] = ""
                    if prev_type == "keepalive" and not (ka.get("running") or aka.get("running")):
                        do_send = None  # 手动停止保活，不发恢复通知
                    else:
                        recover_type = prev_type
                        do_send = "recover"

            if do_send == "alert":
                ver = "公众版" if edition == "public" else "政企版"
                if alert_type == "keepalive":
                    fail_txt = f"{keep_errors} 次"
                    if keep_rounds:
                        fail_txt += f"（第 {keep_rounds} 轮）"
                    content = (
                        "**移动云电脑 · 保活失败告警**\n"
                        f"> 账号：{label}（{username}）\n"
                        f"> 版本：{ver}\n"
                        f"> 类型：{keep_name}\n"
                        f"> 原因：{reason}\n"
                        f"> 失败次数：{fail_txt}\n"
                        f"> 时间：{_now_iso()}\n"
                        f"> 面板：{PANEL_URL}/"
                    )
                    ok, msg = send_wecom_markdown(content)
                    log.info("保活失败告警发送 %s: ok=%s %s", key, ok, msg)
                else:
                    content = (
                        "**移动云电脑 · 账号掉线告警**\n"
                        f"> 账号：{label}（{username}）\n"
                        f"> 版本：{ver}\n"
                        f"> 原因：{reason}\n"
                        f"> 时间：{_now_iso()}\n"
                        f"> 面板：{PANEL_URL}/"
                    )
                    ok, msg = send_wecom_markdown(content)
                    log.info("掉线告警发送 %s: ok=%s %s", key, ok, msg)
            elif do_send == "recover":
                ver = "公众版" if edition == "public" else "政企版"
                if recover_type == "keepalive":
                    content = (
                        "**移动云电脑 · 保活已恢复**\n"
                        f"> 账号：{label}（{username}）\n"
                        f"> 版本：{ver}\n"
                        "> 状态：保活已恢复正常\n"
                        f"> 时间：{_now_iso()}"
                    )
                else:
                    content = (
                        "**移动云电脑 · 账号已恢复**\n"
                        f"> 账号：{label}（{username}）\n"
                        f"> 版本：{ver}\n"
                        "> 状态：已重新登录，保活正常\n"
                        f"> 时间：{_now_iso()}"
                    )
                ok, msg = send_wecom_markdown(content)
                log.info("恢复通知发送 %s: ok=%s %s", key, ok, msg)

        with self._lock:
            for k in list(self._status):
                if k not in active_keys:
                    self._status.pop(k, None)

    def _fetch_account_labels(self) -> dict:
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
                f"> 面板：{PANEL_URL}/"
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




monitor = AccountMonitor()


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


def _ka_stats_safe_error(msg) -> str:
    s = str(msg or "").strip()
    if len(s) > 240:
        s = s[:240] + "..."
    return s


def _ka_stats_normalize(d: dict, today: str) -> dict:
    if d.get("date") != today:
        return {
            "date": today,
            "success": 0,
            "failure": 0,
            "success_accounts": {},
            "failure_accounts": {},
        }
    for field in ("success_accounts", "failure_accounts"):
        if not isinstance(d.get(field), dict):
            d[field] = {}
    return d


def _ka_stats_record(kind: str, account=None, error: str = "", detail: str = "") -> dict:
    with _ka_stats_lock:
        today = _ka_stats_today()
        d = _ka_stats_normalize(_ka_stats_load_raw(), today)
        if kind == "success":
            d["success"] = int(d.get("success") or 0) + 1
        elif kind == "failure":
            d["failure"] = int(d.get("failure") or 0) + 1
        if kind in ("success", "failure"):
            acct = account if isinstance(account, dict) else None
            key = str((acct or {}).get("key") or "").strip()
            if acct and key:
                field = "success_accounts" if kind == "success" else "failure_accounts"
                bucket = d.setdefault(field, {})
                if not isinstance(bucket, dict):
                    bucket = {}
                    d[field] = bucket
                prev = bucket.get(key) if isinstance(bucket.get(key), dict) else {}
                item = dict(prev)
                item.update({
                    "key": key,
                    "edition": str(acct.get("edition") or prev.get("edition") or ""),
                    "id": str(acct.get("id") or prev.get("id") or ""),
                    "label": str(acct.get("label") or prev.get("label") or ""),
                    "username": str(acct.get("username") or prev.get("username") or ""),
                    "cloud_username": str(acct.get("cloud_username") or prev.get("cloud_username") or ""),
                    "count": int(prev.get("count") or 0) + 1,
                    "last_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                })
                if kind == "success":
                    item["last_result"] = _ka_stats_safe_error(detail) or str(prev.get("last_result") or "")
                else:
                    item["last_error"] = _ka_stats_safe_error(error) or str(prev.get("last_error") or "")
                bucket[key] = item
        d["date"] = today
        try:
            _atomic_write_json(KA_STATS_FILE, d)
        except Exception as e:
            log.warning("保存保活统计失败: %s", e)
        return dict(d)


def _ka_stats_accounts_list(d: dict, field: str) -> list[dict]:
    bucket = d.get(field)
    if not isinstance(bucket, dict):
        return []
    out = []
    for item in bucket.values():
        if isinstance(item, dict) and item.get("key"):
            out.append(dict(item))
    out.sort(key=lambda x: (int(x.get("count") or 0), str(x.get("last_time") or "")), reverse=True)
    return out


def _ka_stats_snapshot() -> dict:
    with _ka_stats_lock:
        today = _ka_stats_today()
        d = _ka_stats_normalize(_ka_stats_load_raw(), today)
        return {
            "date": today,
            "success": int(d.get("success") or 0),
            "failure": int(d.get("failure") or 0),
            "success_accounts": _ka_stats_accounts_list(d, "success_accounts"),
            "failure_accounts": _ka_stats_accounts_list(d, "failure_accounts"),
        }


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


# ---------------------------------------------------------------------------
# Flask 应用
# ---------------------------------------------------------------------------
app = Flask(__name__, template_folder=str(PANEL_ROOT / "templates"), static_folder=str(PANEL_ROOT / "static"))
try:
    app.json.ensure_ascii = False
except Exception:
    pass

_login_fail: dict[str, list] = {}
_login_fail_lock = threading.Lock()


def require_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not _session_ok(request.cookies.get(COOKIE_NAME, "")):
            return jsonify({"ok": False, "error": "unauthorized", "message": "请先登录面板"}), 401
        return fn(*args, **kwargs)

    return wrapper


# ------------------------------------------------------------------ 页面
@app.route("/")
def index():
    return render_template("index.html")


# ------------------------------------------------------------------ 面板鉴权
@app.route("/api/panel/me")
def api_panel_me():
    return jsonify({"ok": True, "authed": _session_ok(request.cookies.get(COOKIE_NAME, ""))})


@app.route("/api/panel/login", methods=["POST"])
def api_panel_login():
    data = _body()
    password = str(data.get("password") or "")
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
    now = time.time()
    with _login_fail_lock:
        rec = _login_fail.get(ip)
        if rec and rec[1] > now:
            return jsonify({"ok": False, "error": f"尝试过于频繁，请 {int(rec[1] - now) + 1} 秒后再试"}), 429
    cfg = _load_panel_cfg()
    pw_rec = cfg.get("password")
    if not isinstance(pw_rec, dict):
        return jsonify({"ok": False, "error": "尚未设置管理密码，请在服务器执行 python panel.py set-password <密码>"}), 400
    if not password or not _check_pw(password, pw_rec):
        with _login_fail_lock:
            rec = _login_fail.setdefault(ip, [0, 0.0])
            rec[0] += 1
            if rec[0] >= 5:
                rec[0] = 0
                rec[1] = now + 30
        return jsonify({"ok": False, "error": "密码错误"}), 401
    with _login_fail_lock:
        _login_fail.pop(ip, None)
    resp = make_response(jsonify({"ok": True}))
    resp.set_cookie(
        COOKIE_NAME, _issue_session(), max_age=SESSION_TTL,
        httponly=True, samesite="Lax", path="/",
    )
    return resp


@app.route("/api/panel/logout", methods=["POST"])
def api_panel_logout():
    resp = make_response(jsonify({"ok": True}))
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


@app.route("/api/panel/change-password", methods=["POST"])
@require_auth
def api_panel_change_password():
    data = _body()
    old = str(data.get("old") or "")
    new = str(data.get("new") or "")
    if len(new) < 6:
        return jsonify({"ok": False, "error": "新密码至少 6 位"}), 400
    cfg = _load_panel_cfg()
    pw_rec = cfg.get("password")
    if not isinstance(pw_rec, dict) or not _check_pw(old, pw_rec):
        return jsonify({"ok": False, "error": "原密码错误"}), 400
    cfg["password"] = _hash_pw(new)
    _atomic_write_json(PANEL_FILE, cfg)
    return jsonify({"ok": True})


# ------------------------------------------------------------------ 桌面配置缓存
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


# ------------------------------------------------------------------ 卡片顺序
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


# ------------------------------------------------------------------ 当日保活统计
@app.route("/api/panel/today-stats", methods=["GET"])
@require_auth
def api_panel_today_stats():
    ent = _ka_stats_snapshot()
    pub = {
        "date": ent["date"],
        "success": 0,
        "failure": 0,
        "success_accounts": [],
        "failure_accounts": [],
    }
    headers = {"Authorization": f"Bearer {PUBLIC_TOKEN}"} if PUBLIC_TOKEN else {}
    try:
        r = requests.get(f"{PUBLIC_BASE}/api/ka-stats", headers=headers, timeout=5)
        if r.status_code == 200:
            d = r.json()
            if isinstance(d, dict):
                pub_success = d.get("success_accounts")
                pub_failure = d.get("failure_accounts")
                pub = {
                    "date": str(d.get("date") or ent["date"]),
                    "success": int(d.get("success") or 0),
                    "failure": int(d.get("failure") or 0),
                    "success_accounts": pub_success if isinstance(pub_success, list) else [],
                    "failure_accounts": pub_failure if isinstance(pub_failure, list) else [],
                }
    except Exception:
        pass

    def _merge_accounts(field: str) -> list[dict]:
        merged = []
        for item in list(ent.get(field) or []) + list(pub.get(field) or []):
            if isinstance(item, dict) and item.get("key"):
                merged.append(item)
        merged.sort(key=lambda x: (int(x.get("count") or 0), str(x.get("last_time") or "")), reverse=True)
        return merged

    return jsonify({
        "ok": True,
        "date": ent["date"],
        "success": int(ent.get("success") or 0) + int(pub.get("success") or 0),
        "failure": int(ent.get("failure") or 0) + int(pub.get("failure") or 0),
        "success_accounts": _merge_accounts("success_accounts"),
        "failure_accounts": _merge_accounts("failure_accounts"),
        "enterprise": ent,
        "public": pub,
    })


# ------------------------------------------------------------------ 通知设置
@app.route("/api/panel/notify", methods=["GET"])
@require_auth
def api_notify_get():
    cfg = _notify_load()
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
        m = re.match(r"^(\d{1,2}):(\d{2})$", t)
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
    })


@app.route("/api/panel/notify/test", methods=["POST"])
@require_auth
def api_notify_test():
    content = (
        "**移动云电脑保活面板 · 通知测试**\n"
        "> 企业微信机器人配置成功，账号掉线、登录态失效、保活连续失败或云电脑即将到期时会在此提醒。\n"
        f"> 时间：{_now_iso()}"
    )
    ok, msg = send_wecom_markdown(content, ignore_enabled=True)
    if ok:
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": msg}), 400


# ------------------------------------------------------------------ 公众版代理
@app.route("/api/p/<path:sub>", methods=["GET", "POST", "PATCH", "DELETE", "PUT"])
@require_auth
def proxy_public(sub: str):
    url = f"{PUBLIC_BASE}/api/{sub}"
    headers = {}
    if PUBLIC_TOKEN:
        headers["Authorization"] = f"Bearer {PUBLIC_TOKEN}"
    kwargs: dict = {"params": request.args, "headers": headers, "timeout": 180}
    if request.method in ("POST", "PATCH", "PUT"):
        data = request.get_json(force=True, silent=True)
        kwargs["json"] = data if isinstance(data, dict) else {}
    try:
        r = requests.request(request.method, url, **kwargs)
    except requests.RequestException as e:
        return jsonify({
            "ok": False,
            "status": "failed",
            "error": f"公众版后端不可用: {e}",
            "desktops": [],
            "accounts": [],
        }), 502
    if request.method == "POST" and r.status_code == 200:
        parts = sub.strip("/").split("/")
        if len(parts) >= 3 and parts[0] == "accounts" and parts[2] == "logout":
            monitor.suppress("public", parts[1])
    # 公众版：修改保活间隔时若保活正在运行，按新间隔自动重启保活
    if request.method == "PATCH" and r.status_code == 200:
        parts = sub.strip("/").split("/")
        if len(parts) == 2 and parts[0] == "accounts":
            try:
                jd = r.json()
                acc_meta = jd.get("account") or {}
                ka = acc_meta.get("keepalive") or {}
                new_iv = int(acc_meta.get("keepalive_interval") or 0)
                old_iv = int(ka.get("interval") or 0)
                if ka.get("running") and new_iv and new_iv != old_iv:
                    aid = parts[1]
                    base = f"{PUBLIC_BASE}/api/accounts/{aid}"
                    requests.post(f"{base}/keepalive/stop", headers=headers, json={}, timeout=30)
                    body = {
                        "instance_id": acc_meta.get("instance_id") or ka.get("instance_id") or "",
                        "machine_id": acc_meta.get("machine_id") or "",
                        "interval": new_iv,
                    }
                    rr = requests.post(f"{base}/keepalive/start", headers=headers, json=body, timeout=60)
                    rj = rr.json() if rr.content else {}
                    if rr.status_code == 200 and rj.get("ok"):
                        jd["account"] = rj.get("account") or acc_meta
                    else:
                        jd["warning"] = f"保活间隔已保存，但按新间隔重启保活失败: {rj.get('error') or ('HTTP %s' % rr.status_code)}"
                        jd["account"] = rj.get("account") or acc_meta
                    return jsonify(jd)
            except Exception as e:
                log.warning("公众版保活间隔应用失败: %s", e)
    ctype = r.headers.get("Content-Type", "application/json; charset=utf-8")
    return Response(r.content, status=r.status_code, content_type=ctype)


# ------------------------------------------------------------------ 政企版 API
def _e_acc_or_err(aid: str):
    acc = ent_mgr.get(aid)
    if not acc:
        return None, (jsonify({"ok": False, "error": "账号不存在"}), 404)
    return acc, None


@app.route("/api/e/accounts", methods=["GET"])
@require_auth
def e_accounts_list():
    return jsonify({"ok": True, "accounts": ent_mgr.list_meta()})


@app.route("/api/e/accounts", methods=["POST"])
@require_auth
def e_accounts_create():
    data = _body()
    result = ent_mgr.create(
        label=str(data.get("label") or "").strip(),
        username=str(data.get("username") or "").strip(),
        password=str(data.get("password") or ""),
    )
    return jsonify({"ok": True, **result})


@app.route("/api/e/accounts/<aid>", methods=["GET"])
@require_auth
def e_accounts_get(aid: str):
    acc, err = _e_acc_or_err(aid)
    if err:
        return err
    return jsonify({"ok": True, "account": acc.public_meta()})


@app.route("/api/e/accounts/<aid>", methods=["PATCH"])
@require_auth
def e_accounts_patch(aid: str):
    acc, err = _e_acc_or_err(aid)
    if err:
        return err
    data = _body()
    kwargs = {}
    for k in ("label", "password", "keepalive_interval", "instance_id", "machine_id", "machine_name"):
        if k in data:
            kwargs[k] = data[k]
    if not kwargs:
        return jsonify({"ok": False, "error": "无更新字段"}), 400
    had_interval = "keepalive_interval" in data and data.get("keepalive_interval") is not None
    result = acc.update(**kwargs)
    if not result.get("ok"):
        return jsonify(result), 400
    if had_interval:
        meta = acc.public_meta()
        ka = meta.get("keepalive") or {}
        try:
            new_iv = int(meta.get("keepalive_interval") or 0)
            old_iv = int(ka.get("interval") or 0)
        except (TypeError, ValueError):
            new_iv = old_iv = 0
        # 保活运行中：按新间隔自动重启保活，使修改立即生效
        if ka.get("running") and new_iv and new_iv != old_iv:
            inst = meta.get("instance_id") or ka.get("instance_id") or ""
            mid = meta.get("machine_id") or ""
            acc.stop_keepalive()
            rr = acc.start_keepalive(instance_id=inst, machine_id=mid, interval=new_iv)
            if not rr.get("ok"):
                return jsonify({
                    "ok": True,
                    "warning": f"保活间隔已保存，但按新间隔重启保活失败: {rr.get('error') or '未知错误'}",
                    "account": acc.public_meta(),
                })
            result = {**result, "account": acc.public_meta()}
    return jsonify(result)


@app.route("/api/e/accounts/<aid>", methods=["DELETE"])
@require_auth
def e_accounts_delete(aid: str):
    result = ent_mgr.delete(aid)
    if not result.get("ok"):
        return jsonify(result), 404
    return jsonify(result)


@app.route("/api/e/accounts/<aid>/login", methods=["POST"])
@require_auth
def e_accounts_login(aid: str):
    acc, err = _e_acc_or_err(aid)
    if err:
        return err
    data = _body()
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    if not username:
        username = str(acc._meta.get("username") or "").strip()
    if not password:
        password = str(acc._meta.get("password") or "")
    result = acc.login(username, password)
    return jsonify({**result, "ok": result.get("status") == "success", "account": acc.public_meta()})


@app.route("/api/e/accounts/<aid>/send-sms", methods=["POST"])
@require_auth
def e_accounts_send_sms(aid: str):
    acc, err = _e_acc_or_err(aid)
    if err:
        return err
    data = _body()
    result = acc.send_sms(mobile=str(data.get("mobile") or "").strip())
    return jsonify(result), (200 if result.get("ok") else 400)


@app.route("/api/e/accounts/<aid>/verify-sms", methods=["POST"])
@require_auth
def e_accounts_verify_sms(aid: str):
    acc, err = _e_acc_or_err(aid)
    if err:
        return err
    data = _body()
    result = acc.verify_sms(
        mobile=str(data.get("mobile") or "").strip(),
        code=str(data.get("code") or data.get("verification_code") or ""),
        login_type=str(data.get("login_type") or "").strip(),
    )
    return jsonify({**result, "ok": result.get("status") == "success", "account": acc.public_meta()})


@app.route("/api/e/accounts/<aid>/refresh-user-info", methods=["POST"])
@require_auth
def e_accounts_refresh_user_info(aid: str):
    acc, err = _e_acc_or_err(aid)
    if err:
        return err
    result = acc.refresh_user_info()
    return jsonify({**result, "account": acc.public_meta()}), (200 if result.get("ok") else 400)


@app.route("/api/e/accounts/<aid>/desktops", methods=["GET"])
@require_auth
def e_accounts_desktops(aid: str):
    acc, err = _e_acc_or_err(aid)
    if err:
        return err
    result = acc.list_desktops()
    if result.get("error") and not result.get("desktops"):
        return jsonify({"ok": False, **result}), 400
    return jsonify({"ok": True, **result})


@app.route("/api/e/accounts/<aid>/keepalive/start", methods=["POST"])
@require_auth
def e_accounts_ka_start(aid: str):
    acc, err = _e_acc_or_err(aid)
    if err:
        return err
    data = _body()
    try:
        interval = int(data.get("interval") or 300)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "interval 必须是数字"}), 400
    result = acc.start_keepalive(
        instance_id=str(data.get("instance_id") or "").strip(),
        machine_id=str(data.get("machine_id") or "").strip(),
        interval=interval,
    )
    status = 200 if result.get("ok") else 400
    return jsonify({**result, "account": acc.public_meta()}), status


@app.route("/api/e/accounts/<aid>/keepalive/stop", methods=["POST"])
@require_auth
def e_accounts_ka_stop(aid: str):
    acc, err = _e_acc_or_err(aid)
    if err:
        return err
    result = acc.stop_keepalive()
    return jsonify({**result, "account": acc.public_meta()})


@app.route("/api/e/accounts/<aid>/account-keepalive/start", methods=["POST"])
@require_auth
def e_accounts_aka_start(aid: str):
    return jsonify({"ok": False, "error": "政企版无账号级保活，仅桌面会话保活"}), 400


@app.route("/api/e/accounts/<aid>/account-keepalive/stop", methods=["POST"])
@require_auth
def e_accounts_aka_stop(aid: str):
    return jsonify({"ok": True, "account": None})


@app.route("/api/e/accounts/<aid>/logs", methods=["GET"])
@require_auth
def e_accounts_logs(aid: str):
    acc, err = _e_acc_or_err(aid)
    if err:
        return err
    try:
        since = int(request.args.get("since", 0) or 0)
    except (TypeError, ValueError):
        since = 0
    return jsonify({"ok": True, "logs": acc.get_logs(since)})


@app.route("/api/e/accounts/<aid>/logs", methods=["DELETE"])
@require_auth
def e_accounts_logs_clear(aid: str):
    acc, err = _e_acc_or_err(aid)
    if err:
        return err
    return jsonify(acc.clear_logs())


@app.route("/api/e/accounts/<aid>/logout", methods=["POST"])
@require_auth
def e_accounts_logout(aid: str):
    acc, err = _e_acc_or_err(aid)
    if err:
        return err
    monitor.suppress("enterprise", aid)
    result = acc.logout()
    return jsonify({**result, "account": acc.public_meta()})


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def main() -> None:
    args = sys.argv[1:]
    if args and args[0] == "set-password":
        if len(args) < 2:
            print("用法: panel.py set-password <新密码>")
            raise SystemExit(2)
        pw = args[1]
        if len(pw) < 6:
            print("密码至少 6 位")
            raise SystemExit(2)
        cfg = _load_panel_cfg()
        cfg["password"] = _hash_pw(pw)
        _atomic_write_json(PANEL_FILE, cfg)
        print("面板管理密码已设置")
        return
    host = os.environ.get("ECLOUD_PANEL_HOST", "0.0.0.0")
    port = int(os.environ.get("ECLOUD_PANEL_PORT", "8088"))
    try:
        n = ent_mgr.resume_desired()
        if n:
            log.info("政企版保活自动恢复: %d 个账号", n)
    except Exception:
        log.exception("恢复政企版保活失败")
    try:
        monitor.start()
        log_cleaner.start()
    except Exception:
        log.exception("启动后台线程失败")
    log.info("移动云电脑保活面板启动: http://%s:%d (公众版后端 %s, 巡检间隔 %ss)", host, port, PUBLIC_BASE, monitor.interval)
    app.run(host=host, port=port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
