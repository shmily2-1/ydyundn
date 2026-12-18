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


def record(kind: str) -> dict:
    with _lock:
        today = _today()
        d = _load()
        if d.get("date") != today:
            d = {"date": today, "success": 0, "failure": 0}
        if kind == "success":
            d["success"] = int(d.get("success") or 0) + 1
        elif kind == "failure":
            d["failure"] = int(d.get("failure") or 0) + 1
        else:
            return snapshot()
        d["date"] = today
        _save(d)
        return dict(d)


def snapshot() -> dict:
    with _lock:
        today = _today()
        d = _load()
        if d.get("date") != today:
            return {"date": today, "success": 0, "failure": 0}
        return {
            "date": today,
            "success": int(d.get("success") or 0),
            "failure": int(d.get("failure") or 0),
        }
