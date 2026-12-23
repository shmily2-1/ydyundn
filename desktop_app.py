#!/usr/bin/env python3
"""移动云电脑保活面板 · Windows 桌面版入口（PyInstaller 打包用）。

架构与 Linux 双服务一致，避免 vendor/public 与 vendor/enterprise 同名模块污染：
  - 主进程：统一面板 panel.py（默认 127.0.0.1:8088）
  - 子进程 `--public-backend`：公众版 Web 后端（127.0.0.1:18081，内部随机令牌）
  - 子进程 `--worker pathb|zte <req.json>`：政企版保活 worker（由 panel 拉起）

运行数据目录 = exe 同级 data\\（可写、持久化）；首次运行随机管理密码写入
data\\首次运行密码.txt，启动后自动打开浏览器。关闭主窗口即停止全部保活。

兼容源码运行：python desktop_app.py。
"""
from __future__ import annotations

import atexit
import os
import secrets
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("ECLOUD_PANEL_DATA", str(APP_DIR / "data")))

PANEL_HOST = os.environ.get("ECLOUD_PANEL_HOST", "127.0.0.1")
PANEL_PORT = int(os.environ.get("ECLOUD_PANEL_PORT", "8088"))
PUBLIC_HOST = "127.0.0.1"
PUBLIC_PORT = int(os.environ.get("ECLOUD_PUBLIC_PORT", "18081"))


def _self_cmd(*args: str) -> list:
    if FROZEN:
        return [sys.executable, *args]
    return [sys.executable, str(Path(__file__).resolve()), *args]


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) != 0


def _pick_port(host: str, preferred: int) -> int:
    if _port_free(host, preferred):
        return preferred
    for p in range(preferred + 1, preferred + 50):
        if _port_free(host, p):
            return p
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def _setup_paths() -> None:
    for p in (str(BUNDLE_DIR),):
        if p not in sys.path:
            sys.path.insert(0, p)


def _internal_token() -> str:
    token = os.environ.get("ECLOUD_PUBLIC_TOKEN", "").strip()
    if token:
        return token
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    token_file = DATA_DIR / "internal_token"
    if token_file.is_file():
        token = token_file.read_text(encoding="utf-8").strip()
    if not token:
        token = secrets.token_hex(24)
        token_file.write_text(token + "\n", encoding="utf-8")
    return token


def _bootstrap_env(panel_port: int, public_port: int) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    pub_data = DATA_DIR / "public"
    pub_accounts = pub_data / "web_accounts"
    pub_data.mkdir(parents=True, exist_ok=True)
    pub_accounts.mkdir(parents=True, exist_ok=True)
    token = _internal_token()
    env = {
        "ECLOUD_PANEL_DATA": str(DATA_DIR),
        "ECLOUD_PUBLIC_BASE": f"http://{PUBLIC_HOST}:{public_port}",
        "ECLOUD_PUBLIC_TOKEN": token,
        "ECLOUD_WEBUI_TOKEN": token,
        "ECLOUD_DATA_DIR": str(pub_data),
        "ECLOUD_WEB_ACCOUNTS_DIR": str(pub_accounts),
        "CLOUD_PC_CONFIG_FILE": str(pub_data / "cloud_pc.json"),
        "ECLOUD_PANEL_HOST": PANEL_HOST,
        "ECLOUD_PANEL_PORT": str(panel_port),
        "ECLOUD_TRUST_ENV": "0",
        "PYTHONIOENCODING": "utf-8",
    }
    stub = BUNDLE_DIR / "vendor" / "public" / "data" / "config" / "installinfo.ini"
    if stub.is_file():
        env["INSTALLINFO_PATH"] = str(stub)
    os.environ.update(env)


def run_public_backend() -> int:
    """子进程模式：公众版 Web 后端（独立进程，隔离同名模块）。"""
    _setup_paths()
    pub_root = BUNDLE_DIR / "vendor" / "public"
    os.chdir(str(pub_root))
    if str(pub_root) not in sys.path:
        sys.path.insert(0, str(pub_root))
    port = int(os.environ.get("ECLOUD_PUBLIC_PORT", str(PUBLIC_PORT)))
    from web import server as pub_server
    pub_server.run(host=PUBLIC_HOST, port=port)
    return 0


def run_worker(kind: str, req_path: str) -> int:
    """子进程模式：政企版保活 worker（由 panel 拉起）。"""
    _setup_paths()
    sys.argv = [sys.argv[0], req_path]
    if kind == "pathb":
        import ent_pathb_worker
        return ent_pathb_worker.main()
    if kind == "zte":
        import ent_zte_worker
        return ent_zte_worker.main()
    print(f"unknown worker kind: {kind}", file=sys.stderr)
    return 2


def _wait_public(port: int, timeout: float = 40.0) -> bool:
    import requests

    token = os.environ.get("ECLOUD_PUBLIC_TOKEN", "")
    url = f"http://{PUBLIC_HOST}:{port}/api/accounts"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=2)
            if r.status_code in (200, 401):
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _write_pid_file(panel_port: int, public_port: int) -> Path:
    """data\\panel.pid：主进程 PID + 实际端口，供 停止/状态 脚本使用。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    pid_file = DATA_DIR / "panel.pid"
    import json as _json
    pid_file.write_text(_json.dumps({
        "pid": os.getpid(),
        "panel_port": panel_port,
        "public_port": public_port,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "exe": str(Path(sys.executable).resolve()),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return pid_file


def main() -> None:
    args = sys.argv[1:]
    if args and args[0] == "--public-backend":
        raise SystemExit(run_public_backend())
    if args and args[0] == "--worker":
        if len(args) < 3:
            print("usage: --worker pathb|zte <request.json>", file=sys.stderr)
            raise SystemExit(2)
        raise SystemExit(run_worker(args[1], args[2]))

    no_browser = "--no-browser" in args
    quiet = "--quiet" in args
    args = [a for a in args if a not in ("--no-browser", "--quiet")]

    _setup_paths()
    if not quiet:
        print("=" * 56)
        print("移动云电脑保活面板 · Windows 版")
        print(f"程序目录: {APP_DIR}")
        print(f"数据目录: {DATA_DIR}")
        print("=" * 56)

    if args and args[0] == "set-password":
        _bootstrap_env(PANEL_PORT, PUBLIC_PORT)
        import panel
        panel.main()
        return

    panel_port = _pick_port(PANEL_HOST, PANEL_PORT)
    public_port = _pick_port(PUBLIC_HOST, PUBLIC_PORT)
    _bootstrap_env(panel_port, public_port)
    os.environ["ECLOUD_PUBLIC_PORT"] = str(public_port)

    pid_file = _write_pid_file(panel_port, public_port)

    def _rm_pid() -> None:
        try:
            pid_file.unlink()
        except OSError:
            pass

    atexit.register(_rm_pid)

    pub_log_path = DATA_DIR / "public_backend.log"
    pub_log = open(pub_log_path, "a", encoding="utf-8")
    pub_log.write(f"\n--- public backend start (port={public_port}) ---\n")
    pub_log.flush()
    pub_proc = subprocess.Popen(
        _self_cmd("--public-backend"),
        stdout=pub_log,
        stderr=pub_log,
        env=os.environ.copy(),
        cwd=str(BUNDLE_DIR),
    )

    def _cleanup() -> None:
        try:
            if pub_proc.poll() is None:
                pub_proc.terminate()
                try:
                    pub_proc.wait(timeout=6)
                except Exception:
                    pub_proc.kill()
        except Exception:
            pass
        try:
            pub_log.close()
        except Exception:
            pass

    atexit.register(_cleanup)

    if not _wait_public(public_port):
        print("[错误] 公众版后端未能启动，详见:", pub_log_path)
        try:
            tail = pub_log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-8:]
            print("\n".join(tail))
        except Exception:
            pass
        if not quiet:
            print("按回车退出…")
            try:
                input()
            except EOFError:
                pass
        _cleanup()
        raise SystemExit(1)
    if not quiet:
        print(f"[OK] 公众版后端已就绪: http://{PUBLIC_HOST}:{public_port}")

    import panel

    pw_file = DATA_DIR / "首次运行密码.txt"
    cfg = panel._load_panel_cfg()
    if not isinstance(cfg.get("password"), dict):
        pw = secrets.token_urlsafe(9)
        cfg["password"] = panel._hash_pw(pw)
        panel._atomic_write_json(panel.PANEL_FILE, cfg)
        pw_file.write_text(
            f"面板管理密码（首次运行自动生成，可随时在面板中修改）:\n{pw}\n",
            encoding="utf-8",
        )
        if not quiet:
            print(f"[提示] 首次运行，已生成管理密码并保存到: {pw_file}")
            print(f"[提示] 管理密码: {pw}")

    os.chdir(str(BUNDLE_DIR))
    url = f"http://{PANEL_HOST}:{panel_port}"

    def open_browser() -> None:
        time.sleep(1.5)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    import threading
    if not no_browser:
        threading.Thread(target=open_browser, daemon=True).start()
    if not quiet:
        print(f"[OK] 面板启动: {url}  （关闭本窗口即停止全部保活）")

    import signal

    def _sig_stop(signum, frame):  # noqa: ARG001
        raise SystemExit(0)

    try:
        signal.signal(signal.SIGTERM, _sig_stop)
        if hasattr(signal, "SIGBREAK"):
            signal.signal(signal.SIGBREAK, _sig_stop)
    except (ValueError, OSError):
        pass
    try:
        panel.main()
    except KeyboardInterrupt:
        if not quiet:
            print("\n已退出。")
    finally:
        _cleanup()


if __name__ == "__main__":
    main()
