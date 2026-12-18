"""公众版当日保活成功/失败计数（跨进程持久化，跨天自动归零）。"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent
_DEFAULT_PATH = Path(
    os.environ.get(
        "ECLOUD_KA_STATS_FILE",
        str(_PROJECT_ROOT / "data" / "ka_stats.json"),
    )
)

_lock = threading.RLock()


def _path() -> Path:
    return Path(
        os.environ.get(
            "ECLOUD_KA_STATS_FILE",
            str(_DEFAULT_PATH),
        )
    )


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _load() -> dict:
    p = _path()
    if p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {}


def _save(d: dict) -> None:
    p = _path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def _normalize(d: dict, today: str) -> dict:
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


def _safe_error(msg) -> str:
    s = str(msg or "").strip()
    if len(s) > 240:
        s = s[:240] + "..."
    return s


def _account_list(d: dict, field: str) -> list[dict]:
    bucket = d.get(field)
    if not isinstance(bucket, dict):
        return []
    out = [dict(v) for v in bucket.values() if isinstance(v, dict) and v.get("key")]
    out.sort(key=lambda x: (int(x.get("count") or 0), str(x.get("last_time") or "")), reverse=True)
    return out


def record(kind: str, account: dict | None = None, error: str = "", detail: str = "") -> dict:
    with _lock:
        today = _today()
        d = _normalize(_load(), today)
        if kind == "success":
            d["success"] = int(d.get("success") or 0) + 1
        elif kind == "failure":
            d["failure"] = int(d.get("failure") or 0) + 1
        else:
            return snapshot()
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
                "edition": str(acct.get("edition") or prev.get("edition") or "public"),
                "id": str(acct.get("id") or prev.get("id") or ""),
                "label": str(acct.get("label") or prev.get("label") or ""),
                "username": str(acct.get("username") or prev.get("username") or ""),
                "cloud_username": str(acct.get("cloud_username") or prev.get("cloud_username") or ""),
                "count": int(prev.get("count") or 0) + 1,
                "last_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            })
            if kind == "success":
                item["last_result"] = _safe_error(detail) or str(prev.get("last_result") or "")
            else:
                item["last_error"] = _safe_error(error) or str(prev.get("last_error") or "")
            bucket[key] = item
        d["date"] = today
        _save(d)
        return dict(d)


def snapshot() -> dict:
    with _lock:
        today = _today()
        d = _normalize(_load(), today)
        return {
            "date": today,
            "success": int(d.get("success") or 0),
            "failure": int(d.get("failure") or 0),
            "success_accounts": _account_list(d, "success_accounts"),
            "failure_accounts": _account_list(d, "failure_accounts"),
        }
