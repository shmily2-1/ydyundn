#!/usr/bin/env python3
"""政企版 CMSSZTE 桌面 Path B SPICE 保活单轮 worker。

由 panel.py 按轮次拉起独立子进程，避免 vendor/public 与 vendor/enterprise
同名模块（config/device/ecloud_client/desktop_list）互相污染。输入通过 0600
JSON 文件传递，stdout 最后一行输出不含密钥的公开结果 JSON。
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from pathlib import Path

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
PUBLIC_DIR = ROOT / "vendor" / "public"
if str(PUBLIC_DIR) not in sys.path:
    sys.path.insert(0, str(PUBLIC_DIR))

logging.basicConfig(
    level=logging.INFO,
    stream=sys.stderr,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("ent_pathb_worker")


def _env_float(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.environ.get(name, str(default)) or default))
    except (TypeError, ValueError):
        return default


def _save_json_0600(path: Path, data: dict) -> None:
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


def _sanitize_error(text, limit: int = 240) -> str:
    s = str(text or "").replace("\n", " ").strip()
    for marker in ("ticket:", "Bearer ", "access_token"):
        if marker.lower() in s.lower():
            return "worker_error_redacted"
    return s[:limit]


def _result(**kw) -> dict:
    base = {
        "ok": False,
        "heart_ok": False,
        "ok_heart_rounds": 0,
        "ok_redq_rounds": 0,
        "fail_rounds": 0,
        "last_uptime": "",
        "status": "",
        "host": "",
        "cag_host": "",
        "cag_port": "",
        "csapip": "",
        "gateway_source": "",
        "power_acted": False,
        "power_skip": "",
        "power_status": "",
        "error": "",
        "out_dir": "",
    }
    base.update(kw)
    return base


def main() -> int:
    if len(sys.argv) < 2:
        print(json.dumps(_result(error="missing_request_file")))
        return 2
    req_path = Path(sys.argv[1])
    req = _load_json(req_path)
    token = str(req.get("token") or "").strip()
    inst = str(req.get("instance_id") or "").strip()
    mid = str(req.get("machine_id") or "").strip()
    name = str(req.get("machine_name") or "").strip()
    device_uid = str(req.get("device_uid") or "").strip()
    plain = Path(str(req.get("plain_path") or "")).expanduser()
    cfg_path = Path(str(req.get("cfg_path") or "")).expanduser()
    out_dir = Path(str(req.get("out_dir") or "")).expanduser()
    heart_listen = float(req.get("heart_listen") or _env_float("ECLOUD_ENT_PATHB_HEART", 35.0))
    mint_timeout = _env_float("CLOUD_PC_MINT_TIMEOUT", 90.0)
    power_wait = _env_float("CLOUD_PC_POWER_WAIT", 60.0)
    if not token or not inst or not mid or not str(plain):
        print(json.dumps(_result(error="missing_required_fields")))
        return 2

    plain.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(plain.parent, 0o700)
    except OSError:
        pass
    out_dir.mkdir(parents=True, exist_ok=True)
    os.chdir(str(cfg_path.parent))

    if getattr(sys, "frozen", False):
        stub = PUBLIC_DIR / "data" / "config" / "installinfo.ini"
        if stub.is_file():
            os.environ.setdefault("INSTALLINFO_PATH", str(stub))

    import device as pub_device
    from ecloud_client import EcloudHttpUtil
    from l3.desktop_power_once import ensure_powered_once
    from l3.platform_paths import resolve_template_dirs
    from l3.product_setup import run_product_setup
    from l3.spice_oracle_keepalive_loop import run_spice_oracle_keepalive_loop

    cfg = _load_json(cfg_path)
    cfg.update({
        "access_token": token,
        "instance_id": inst,
        "machine_id": mid,
        "machine_name": name,
        "plain_path": str(plain),
        "username": str(req.get("username") or cfg.get("username") or ""),
    })
    _save_json_0600(cfg_path, cfg)

    def save_cfg(data: dict) -> None:
        _save_json_0600(cfg_path, data)

    http = EcloudHttpUtil(pub_device.detect(device_uid=device_uid).to_common_params())
    http.set_token(token)

    power_acted = False
    power_skip = ""
    power_status = ""
    try:
        pr = ensure_powered_once(
            http,
            cfg,
            machine_id=mid,
            machine_name=name,
            instance_id=inst,
            save_cfg_fn=save_cfg,
            wait_s=power_wait,
            force=False,
        )
        power_acted = bool(getattr(pr, "acted", False))
        power_skip = str(getattr(pr, "skipped_reason", "") or "")
        power_status = str(getattr(pr, "status_after", "") or getattr(pr, "status_before", "") or "")
        cfg = _load_json(cfg_path) or cfg
    except Exception as e:
        power_skip = f"power_check_error:{type(e).__name__}"
        log.warning("power check failed: %s: %s", type(e).__name__, _sanitize_error(e))

    plain_ok = plain.is_file() and plain.stat().st_size > 0
    need_mint = (not plain_ok) or power_acted
    setup_err = ""
    if need_mint:
        log.info("prepare connectstr: plain_ok=%s power_acted=%s", plain_ok, power_acted)
        try:
            setup = run_product_setup(
                cfg=cfg,
                client=http,
                save_config=save_cfg,
                plain_path=plain,
                do_power=False,
                force_power=False,
                do_mint=True,
                do_path_b=False,
                instance_id=inst,
                machine_id=mid,
                mint_timeout=mint_timeout,
                power_wait_s=power_wait,
                mint_power_retry=True,
            )
            cfg = _load_json(cfg_path) or cfg
            if not getattr(setup, "ok", False) and not (plain.is_file() and plain.stat().st_size > 0):
                setup_err = f"{getattr(setup, 'stage', 'mint')}:{getattr(setup, 'error', '')}"
        except Exception as e:
            setup_err = f"setup_exc:{type(e).__name__}:{_sanitize_error(e)}"
        try:
            if plain.is_file():
                os.chmod(plain, 0o600)
        except OSError:
            pass
    if setup_err:
        print(json.dumps(_result(
            error=setup_err,
            power_acted=power_acted,
            power_skip=power_skip,
            power_status=power_status,
            cag_host=str(cfg.get("cag_host") or ""),
            cag_port=str(cfg.get("cag_port") or ""),
            csapip=str(cfg.get("csapip") or ""),
            gateway_source=str(cfg.get("gateway_source") or ""),
            out_dir=str(out_dir),
        ), ensure_ascii=False))
        return 1

    # _try_remint_connectstr inside the loop resolves gateway from env first;
    # pin the per-account device gateway discovered by product_setup.
    host = str(cfg.get("cag_host") or os.environ.get("CAG_HOST") or "36.212.224.105")
    if cfg.get("cag_host"):
        os.environ["CAG_HOST"] = str(cfg["cag_host"])
    if cfg.get("cag_port"):
        os.environ["CAG_PORT"] = str(cfg["cag_port"])
    if cfg.get("csapip"):
        os.environ["CSAPIP"] = str(cfg["csapip"])
    os.environ["CLOUD_PC_CONFIG_FILE"] = str(cfg_path)
    os.environ["SHORT_CONNECT_PLAIN_FILE"] = str(plain)

    pre, post = resolve_template_dirs()
    summary = run_spice_oracle_keepalive_loop(
        http=http,
        instance_id=inst,
        machine_id=mid,
        host=host,
        plain=plain,
        pre=Path(pre),
        post=Path(post),
        heart_listen=heart_listen,
        ticket_mode="zeros",
        max_rounds=1,
        out_dir=out_dir,
        relogin_fn=None,
        do_account_ping=False,
        stop_on_fatal=False,
        auto_remint=True,
        remint_timeout_s=mint_timeout,
        mid_session_reconnect=True,
        should_stop=None,
    )
    try:
        os.chmod(plain, 0o600)
    except OSError:
        pass

    ok_heart = int(summary.get("ok_heart_rounds") or 0)
    fail_rounds = int(summary.get("fail_rounds") or 0)
    redq_rounds = int(summary.get("ok_redq_rounds") or 0)
    rows = summary.get("rows_tail") or []
    last_row = rows[-1] if rows else {}
    spice_err = str((last_row.get("spice") or {}).get("error") or "")
    oracle = last_row.get("oracle") or {}
    oracle_err = str(oracle.get("error") or "")
    err = spice_err or oracle_err
    out = _result(
        ok=(ok_heart > 0 and fail_rounds == 0),
        heart_ok=(ok_heart > 0),
        ok_heart_rounds=ok_heart,
        ok_redq_rounds=redq_rounds,
        fail_rounds=fail_rounds,
        last_uptime=str(summary.get("last_uptime") or ""),
        status=str(summary.get("last_resource_status") or ""),
        host=str(summary.get("host") or host),
        cag_host=str(cfg.get("cag_host") or ""),
        cag_port=str(cfg.get("cag_port") or ""),
        csapip=str(cfg.get("csapip") or ""),
        gateway_source=str(cfg.get("gateway_source") or ""),
        power_acted=power_acted,
        power_skip=power_skip,
        power_status=power_status,
        error=_sanitize_error(err),
        out_dir=str(out_dir),
    )
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(json.dumps(_result(error=f"worker_exc:{type(exc).__name__}:{_sanitize_error(exc)}"), ensure_ascii=False))
        raise SystemExit(1)
