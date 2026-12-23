#!/usr/bin/env python3
"""政企版 ZTE 桌面真实会话常驻 worker。

由 panel.py 为 ZTE 厂商账号拉起并常驻：
  CAG TLS 1.3 握手 -> CAGMux -> RAW SPICE 主/子链路 -> 21Hz 心跳。
状态写入 0600 的 status.json，stdout/stderr 由 panel 重定向到 worker.log，
不输出 token / connectStr / -k / accessTicket。
"""
from __future__ import annotations

import json
import logging
import os
import re
import signal
import sys
import threading
import time
from pathlib import Path

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
PUBLIC_DIR = ROOT / "vendor" / "public"
if str(PUBLIC_DIR) not in sys.path:
    sys.path.insert(0, str(PUBLIC_DIR))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("ent_zte_worker")
STOP = threading.Event()


def _sanitize(text, limit: int = 240) -> str:
    s = str(text or "").replace("\n", " ").strip()
    for marker in ("accessToken", "access_token", "connectStr", "-k ", "ticket:", "Bearer "):
        if marker.lower() in s.lower():
            return "worker_error_redacted"
    return s[:limit]


def _atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _load_json(path: Path) -> dict:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}


def _parse_clp(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except Exception:
            return {}
    return value if isinstance(value, dict) else {}


def _fetch_gateway(http, mid: str):
    resp = http.post("/user/getDeviceInfo", {
        "companyCode": "ECloud",
        "allCompany": True,
        "version": "1.0.0",
    })
    machine_list = resp.get("machineList", []) if isinstance(resp, dict) else []
    target = None
    for m in machine_list or []:
        if isinstance(m, dict) and m.get("machineId") == mid:
            target = m
            break
    if target is None and machine_list:
        target = next((m for m in machine_list if isinstance(m, dict)), None)
    clp = _parse_clp((target or {}).get("customLoginParams"))
    cags = []
    for item in clp.get("cagList") or []:
        if not isinstance(item, dict):
            continue
        host = str(item.get("addr") or item.get("ip") or item.get("host") or "").strip()
        if not host or ":" in host:
            continue
        try:
            port = int(item.get("port") or 8899)
        except (TypeError, ValueError):
            port = 8899
        if (host, port) not in cags:
            cags.append((host, port))
    csapip = str(clp.get("csapip") or clp.get("csapIp") or "").strip()
    if not cags:
        env_c = os.environ.get("ECLOUD_ENT_ZTE_CAG_HOST", "").strip()
        env_p = os.environ.get("ECLOUD_ENT_ZTE_CAG_PORT", "8899").strip()
        if env_c:
            try:
                cags = [(env_c, int(env_p))]
            except ValueError:
                cags = [(env_c, 8899)]
    lo = str((target or {}).get("logonType") or "")
    return cags, csapip, lo


def _mint_connectstr(cags, csapip: str, mid: str):
    from l3.csap_aes_encode import build_suoper_param
    import requests

    body = build_suoper_param(vmid=mid, op_type=3, language="zh", pretty=True)
    last_err = ""
    with requests.Session() as sess:
        sess.trust_env = False
        for host, port in cags:
            url = f"http://{host}:{port}/cs/cs_suOperDesktop.action"
            headers = {
                "Accept": "*/*",
                "Content-Type": "application/xml",
                "X-Ap-sHost": csapip or f"{host}:{port}",
            }
            try:
                resp = sess.post(url, headers=headers, data=json.dumps(body, ensure_ascii=False), timeout=12)
                j = resp.json()
            except Exception as e:
                last_err = f"{host}:{port} {type(e).__name__}"
                continue
            cs = str(j.get("connectStr") or j.get("connectstr") or "").strip()
            if j.get("success") and cs:
                return cs, (host, port)
            last_err = f"{host}:{port} result={j.get('result')} msg={str(j.get('mesg') or '')[:80]}"
    raise RuntimeError(f"mint connectStr failed: {last_err}")


def _parse_connect(cs: str):
    from vendor.zte.zte_connect_params import decode_connect_params, parse_connect_params

    if "--vmid" in cs or re.search(r"(?:^|\s)-[hpk]\s", cs):
        return parse_connect_params(cs)
    return decode_connect_params(cs)


def main() -> int:
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    signal.signal(signal.SIGINT, lambda *_: STOP.set())
    if len(sys.argv) < 2:
        print("missing request file", file=sys.stderr)
        return 2
    req_path = Path(sys.argv[1])
    req = _load_json(req_path)
    status_path = Path(str(req.get("status_path") or req_path.with_name("status.json"))).expanduser()
    status_path.parent.mkdir(parents=True, exist_ok=True)
    os.chdir(str(status_path.parent))

    def write_status(data: dict) -> None:
        out = dict(data)
        out.setdefault("pid", os.getpid())
        out["updated_at"] = time.time()
        try:
            _atomic_json(status_path, out)
        except Exception:
            pass

    write_status({"ok": False, "state": "starting", "error": ""})

    token = str(req.get("token") or "").strip()
    mid = str(req.get("machine_id") or "").strip()
    inst = str(req.get("instance_id") or "").strip()
    device_uid = str(req.get("device_uid") or "").strip()
    if not token or not mid:
        write_status({"ok": False, "state": "error", "error": "missing token/machine_id"})
        return 2

    import device as pub_device
    from ecloud_client import EcloudHttpUtil
    from vendor.zte.session import ZTESession

    auth_template_hex = os.environ.get("ECLOUD_ENT_ZTE_AUTH_TEMPLATE_HEX", "").strip()
    try:
        dial_timeout = max(5.0, float(os.environ.get("ECLOUD_ENT_ZTE_DIAL_TIMEOUT", "10")))
    except ValueError:
        dial_timeout = 10.0
    try:
        heartbeat_hz = max(1.0, float(os.environ.get("ECLOUD_ENT_ZTE_HEARTBEAT_HZ", "21")))
    except ValueError:
        heartbeat_hz = 21.0

    last_error = ""
    backoff = 3.0
    while not STOP.is_set():
        req = _load_json(req_path) or req
        token = str(req.get("token") or token).strip() or token
        mid = str(req.get("machine_id") or mid).strip() or mid
        device_uid = str(req.get("device_uid") or device_uid).strip() or device_uid
        inst = str(req.get("instance_id") or inst).strip() or inst

        http = EcloudHttpUtil(pub_device.detect(device_uid=device_uid).to_common_params())
        http.set_token(token)
        try:
            cags, csapip, _lo = _fetch_gateway(http, mid)
        except Exception as e:
            last_error = f"getDeviceInfo: {type(e).__name__}: {_sanitize(e)}"
            write_status({"ok": False, "state": "error", "error": last_error})
            log.warning(last_error)
            STOP.wait(backoff)
            backoff = min(backoff * 1.5, 15.0)
            continue
        if not cags:
            last_error = "customLoginParams 缺少可用 CAG"
            write_status({"ok": False, "state": "error", "error": last_error})
            log.warning(last_error)
            STOP.wait(backoff)
            continue

        sess = None
        try:
            if STOP.is_set():
                break
            write_status({"ok": False, "state": "connecting", "error": ""})
            cs, mint_cag = _mint_connectstr(cags, csapip, mid)
            cp = _parse_connect(cs)
            log.info(
                "connectStr ready: inner_host=%s inner_port=%s vmid=%s",
                cp.host, cp.port, (cp.vm_id or "")[:8],
            )
            dial_order = [mint_cag] + [c for c in cags if c != mint_cag]
            last_dial_err = ""
            connected = False
            for host, port in dial_order:
                if STOP.is_set():
                    break
                try:
                    sess = ZTESession(
                        cp,
                        host,
                        port,
                        auth_template_hex=auth_template_hex,
                        dial_timeout=dial_timeout,
                    ).connect()
                    connected = True
                    last_error = ""
                    backoff = 3.0
                    log.info(
                        "ZTE session connected: cag=%s:%s tls=%s authed=%d/%d",
                        host, port, sess.tls_version, len(sess.authed), len(sess.sub_links),
                    )
                    base = {
                        "ok": True,
                        "state": "running",
                        "cag_host": host,
                        "cag_port": port,
                        "tls_version": sess.tls_version,
                        "sub_links": len(sess.sub_links),
                        "authed_links": len(sess.authed),
                        "error": "",
                    }

                    def _status_cb(snap: dict, _base=base) -> None:
                        d = dict(_base)
                        d.update(snap)
                        write_status(d)

                    write_status(base)
                    sess.run_keepalive(
                        lambda: STOP.is_set(),
                        _status_cb,
                        interval=25.0,
                        heartbeat_hz=heartbeat_hz,
                    )
                    last_error = "keepalive loop ended"
                    break
                except Exception as e:
                    last_dial_err = f"CAG {host}:{port}: {type(e).__name__}: {_sanitize(e)}"
                    log.warning(last_dial_err)
                    if sess is not None:
                        try:
                            sess.close()
                        except Exception:
                            pass
                        sess = None
            if not connected and last_dial_err:
                last_error = last_dial_err
        except Exception as e:
            last_error = f"{type(e).__name__}: {_sanitize(e)}"
            log.warning("ZTE session attempt failed: %s", last_error)
        finally:
            if sess is not None:
                try:
                    sess.close()
                except Exception:
                    pass
        if STOP.is_set():
            break
        write_status({"ok": False, "state": "reconnecting", "error": last_error})
        STOP.wait(backoff)
        backoff = min(backoff * 1.5, 15.0)

    write_status({"ok": False, "state": "stopped", "error": last_error})
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0)
