"""ZTE 真实桌面会话常驻 worker 的面板守护循环。

单独成文件，避免 panel.py 过长；运行期从 panel 读取路径/统计/恢复 helpers。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


def run_zte_loop(acct, inst: str, mid: str, interval: int, stop_ev) -> None:
    import panel as P

    acct_dir = P.DATA_DIR / "ent_zte" / acct.id
    acct_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(acct_dir, 0o700)
    except OSError:
        pass
    req_path = acct_dir / "request.json"
    status_path = acct_dir / "status.json"
    log_path = acct_dir / "worker.log"
    with acct._lock:
        acct._ka["mode"] = "zte_session"
    acct.log(
        "INFO",
        "ZTE 真实桌面会话保活就绪：CAG TLS 1.3 + CAGMux + RAW SPICE 主/子链路 + 21Hz 心跳（常驻）",
    )
    worker = None

    def read_worker_status() -> dict:
        try:
            if status_path.is_file():
                st = json.loads(status_path.read_text(encoding="utf-8"))
                return st if isinstance(st, dict) else {}
        except Exception:
            pass
        return {}

    def write_worker_req() -> None:
        with acct._lock:
            tok = str(acct._meta.get("access_token") or "").strip()
            duid = str(acct._meta.get("device_uid") or "")
            mnow = str(acct._meta.get("machine_id") or mid or "")
            mname = str(acct._meta.get("machine_name") or "")
            user = str(acct._meta.get("username") or "")
        req = {
            "token": tok,
            "device_uid": duid,
            "instance_id": inst,
            "machine_id": mnow,
            "machine_name": mname,
            "username": user,
            "status_path": str(status_path),
        }
        try:
            P._atomic_write_json(req_path, req)
        except Exception as e:
            acct.log("WARN", f"写入 ZTE worker 请求失败: {P._err_text(e)[:120]}")

    def stop_worker() -> None:
        nonlocal worker
        p = worker
        worker = None
        if p is None:
            return
        try:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=6)
                except Exception:
                    try:
                        p.kill()
                        p.wait(timeout=3)
                    except Exception:
                        pass
        except Exception:
            pass

    def start_worker():
        nonlocal worker
        stop_worker()
        write_worker_req()
        try:
            if status_path.is_file():
                status_path.unlink()
        except OSError:
            pass
        try:
            if log_path.is_file() and log_path.stat().st_size > 2_000_000:
                lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
                log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError:
            pass
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        lf = None
        try:
            lf = open(log_path, "a", encoding="utf-8")
            lf.write(f"\n--- {P._now_iso()} ZTE worker start ---\n")
            lf.flush()
            worker_cmd = (
                [sys.executable, "--worker", "zte", str(req_path)]
                if getattr(sys, "frozen", False)
                else [sys.executable, str(P.PANEL_ROOT / "ent_zte_worker.py"), str(req_path)]
            )
            p = subprocess.Popen(
                worker_cmd,
                stdout=lf,
                stderr=lf,
                env=env,
                cwd=str(acct_dir),
            )
            lf.close()
            lf = None
            try:
                os.chmod(log_path, 0o600)
            except OSError:
                pass
            worker = p
            return p
        except Exception as e:
            if lf is not None:
                try:
                    lf.close()
                except Exception:
                    pass
            acct.log("WARN", f"启动 ZTE worker 失败: {type(e).__name__}: {P._err_text(e)[:160]}")
            return None

    def wait_worker_running(timeout: float = 20.0) -> dict:
        deadline = time.time() + timeout
        while not stop_ev.is_set() and time.time() < deadline:
            st = read_worker_status()
            if st.get("ok") and st.get("state") == "running":
                age = time.time() - float(st.get("updated_at") or 0)
                if age <= 10.0:
                    return st
            if worker is not None and worker.poll() is not None:
                return read_worker_status()
            if stop_ev.wait(0.5):
                break
        return read_worker_status()

    def worker_running(st: dict) -> bool:
        if worker is None or worker.poll() is not None:
            return False
        if not (st.get("ok") and st.get("state") == "running"):
            return False
        try:
            age = time.time() - float(st.get("updated_at") or 0)
        except (TypeError, ValueError):
            return False
        return age <= 30.0

    http = acct.get_http()
    session = P._ENT["desktop_session"].DesktopSession(http, inst, mid)
    prev_uptime_sec = None

    def mark_zte_success(uptime_text: str, st: dict, rnd: int, prefix: str = "") -> None:
        nonlocal prev_uptime_sec
        prev_uptime_sec = acct._track_uptime_change(prev_uptime_sec, uptime_text)
        hb = int(st.get("heartbeats") or 0)
        authed = int(st.get("authed_links") or 0)
        subs = int(st.get("sub_links") or 0)
        cag = f"{st.get('cag_host') or '-'}:{st.get('cag_port') or '-'}"
        with acct._lock:
            acct._ka.update(
                {
                    "last_uptime": str(uptime_text),
                    "last_error": "",
                    "consecutive_errors": 0,
                    "last_success_at": P._now_iso(),
                    "health": "ok",
                    "last_heart_ok": True,
                }
            )
        tag = f"{prefix} " if prefix else f"[{rnd}] "
        acct.log(
            "INFO",
            f"{tag}ZTE 真实会话保活成功: uptime={uptime_text} CAG={cag} "
            f"TLS={st.get('tls_version') or '-'} 子链路={authed}/{subs} 心跳={hb}",
        )
        P._ka_stats_record(
            "success",
            acct._ka_stats_account(),
            detail=f"{uptime_text} | ZTE hb={hb}",
        )

    try:
        start_worker()
        wait_worker_running(15.0)
        while not stop_ev.is_set():
            try:
                acct._refresh_token_if_needed(interval)
            except Exception as e:
                acct.log("WARN", f"token 自动刷新检查失败: {P._err_text(e)}")
            with acct._lock:
                acct._ka["rounds"] = int(acct._ka.get("rounds") or 0) + 1
                rnd = acct._ka["rounds"]
            write_worker_req()

            st = read_worker_status()
            if worker is None or worker.poll() is not None:
                werr = str(st.get("error") or "worker 未运行")[:160]
                acct.log("WARN", f"[{rnd}] ZTE 会话 worker 已退出: {werr}，尝试重启")
                if P._text_maybe_token_expired(werr):
                    acct.relogin()
                start_worker()
                st = wait_worker_running(20.0)
            elif not st:
                st = wait_worker_running(15.0)
            else:
                try:
                    age = time.time() - float(st.get("updated_at") or 0)
                except (TypeError, ValueError):
                    age = 999.0
                if not worker_running(st) and age > 20.0:
                    acct.log(
                        "WARN",
                        f"[{rnd}] ZTE 会话状态异常({st.get('state') or '?'}: "
                        f"{str(st.get('error') or '')[:120]})，重启 worker",
                    )
                    start_worker()
                    st = wait_worker_running(20.0)
                elif not worker_running(st):
                    st = wait_worker_running(15.0)

            try:
                uptime = session.report_uptime()
            except Exception as e:
                err = P._err_text(e)
                uptime = ""
                if P._token_maybe_expired(e):
                    acct.log("WARN", f"[{rnd}] token 可能失效，尝试重新登录后重试")
                    if acct.relogin():
                        write_worker_req()
                        try:
                            uptime = session.report_uptime()
                        except Exception as e2:
                            err = P._err_text(e2)
                    else:
                        err = "重新登录失败（可能需短信验证）"
                if not uptime:
                    acct.log("WARN", f"[{rnd}] HTTP 运行时长检查异常: {err}，尝试自动恢复…")
                    rec = acct._recover_keepalive(http, session, inst, mid, stop_ev)
                    if rec:
                        acct.log("INFO", f"[{rnd}] 自动恢复成功，重启 ZTE 真实会话 worker")
                        start_worker()
                        st = wait_worker_running(20.0)
                        if worker_running(st):
                            mark_zte_success(str(rec), st, rnd, prefix="自动恢复后")
                        else:
                            werr = str(st.get("error") or "真实会话未建立")[:160]
                            with acct._lock:
                                acct._ka["consecutive_errors"] = int(acct._ka.get("consecutive_errors") or 0) + 1
                                acct._ka.update({"last_error": werr, "health": "error", "last_heart_ok": False})
                            acct.log("WARN", f"[{rnd}] 桌面已开机，但 ZTE 真实会话未建立: {werr}")
                            P._ka_stats_record("failure", acct._ka_stats_account(), werr)
                        if stop_ev.wait(interval):
                            break
                        continue
                    if stop_ev.is_set():
                        break
                    with acct._lock:
                        acct._ka["consecutive_errors"] = int(acct._ka.get("consecutive_errors") or 0) + 1
                        acct._ka.update({"last_error": err, "health": "error", "last_heart_ok": False})
                    acct.log("WARN", f"[{rnd}] ZTE 真实会话保活失败: {err}（自动恢复未成功）")
                    P._ka_stats_record("failure", acct._ka_stats_account(), err)
                    if stop_ev.wait(interval):
                        break
                    continue

            if worker_running(st):
                mark_zte_success(str(uptime), st, rnd)
            else:
                werr = str(st.get("error") or st.get("state") or "真实会话未建立")[:160]
                with acct._lock:
                    acct._ka["consecutive_errors"] = int(acct._ka.get("consecutive_errors") or 0) + 1
                    acct._ka.update(
                        {
                            "last_error": f"HTTP 在线，但 ZTE 真实会话未建立: {werr}",
                            "health": "error",
                            "last_heart_ok": False,
                        }
                    )
                acct.log("WARN", f"[{rnd}] HTTP 运行时长 {uptime} 正常，但 ZTE 真实会话未建立: {werr}")
                P._ka_stats_record("failure", acct._ka_stats_account(), f"ZTE session down: {werr}")
            if stop_ev.wait(interval):
                break
    finally:
        stop_worker()
    with acct._lock:
        acct._ka.update({"running": False, "health": "stopped"})
    acct.log("INFO", "保活已停止")
