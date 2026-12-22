"""ZTE CAG TLS + CAGMux + RAW SPICE 会话生命周期。

流程与 1936-zero/cmcc-cloud-alive 的 IPv4-CAGMux+SPICE 一致：
  CAG TCP/TLS 握手 -> CAGMux -> 主链路 REDQ 握手 -> 7 条子链路认证
  -> 21Hz 显示心跳 + 子通道自动应答。
"""
from __future__ import annotations

import socket
import threading
import time
from typing import Callable, Dict, Optional

from .zte_cag import CAGDialOptions, CAGSessionInfo, dial_cag_tcp_tls
from .zte_cag_mux import CAGMux, CAGMuxLink, open_cag_mux_link
from .zte_connect_params import ConnectParams, inner_from_connect_params
from .zte_raw_spice import (
    BuildZTERawDisplayHeartbeat,
    BuildZTERawDisplayInit,
    BuildZTERawInputInit,
    RawMainHandshake,
    RawState,
    RawSubChannelHandshake,
    WriteRawMessage,
    rawMessageWithPrefix,
)

_SUBCHANNEL_REDQS = [
    (3, 4, 1),
    (2, 6, 0),
    (4, 5, 0),
    (6, 3, 0),
    (7, 2, 0),
    (8, 4, 0),
    (5, 2, 1),
]
_SUBCHANNEL_INIT = {
    6: BuildZTERawInputInit,
    5: BuildZTERawDisplayInit,
    7: BuildZTERawDisplayInit,
}


class ZTESession:
    def __init__(
        self,
        cp: ConnectParams,
        cag_host: str,
        cag_port: int,
        *,
        auth_template_hex: str = "",
        dial_timeout: float = 12.0,
    ):
        self.cp = cp
        self.cag_host = cag_host
        self.cag_port = int(cag_port)
        self.auth_template_hex = auth_template_hex or ""
        self.dial_timeout = float(dial_timeout)
        self.tls = None
        self.info: Optional[CAGSessionInfo] = None
        self.mux: Optional[CAGMux] = None
        self.main: Optional[CAGMuxLink] = None
        self.sub_links: Dict[int, CAGMuxLink] = {}
        self.authed = set()
        self.spice_session_id = 0
        self.tls_version = ""
        self.stop_event = threading.Event()
        self._sub_threads = []

    def connect(self) -> "ZTESession":
        inner = inner_from_connect_params(self.cp)
        opts = CAGDialOptions(
            address=f"{self.cag_host}:{self.cag_port}",
            inner=inner,
            auth_template_hex=self.auth_template_hex,
            timeout=self.dial_timeout,
        )
        tls, info = dial_cag_tcp_tls(opts)
        self.tls = tls
        self.info = info
        try:
            self.tls_version = tls.version() or ""
        except Exception:
            self.tls_version = ""
        self.mux = CAGMux.open(tls)
        self.main = open_cag_mux_link(self.mux, self.cp)
        res = RawMainHandshake(
            self.main,
            self.cp.key,
            self.cp.vm_id,
            self.main.link_uuid,
            self.main.trace_id,
            self.main.redq_span_id,
        )
        if not res.OK:
            raise RuntimeError(f"raw SPICE main handshake failed: {res.error or 'unknown'}")
        self.spice_session_id = res.SpiceSessionID

        self.sub_links = {}
        for _ in range(len(_SUBCHANNEL_REDQS)):
            link = self.mux.open_link(
                self.cp,
                trace_id=self.main.trace_id,
                span_id=self.main.redq_span_id,
            )
            self.sub_links[link.link_id] = link
        authed = set()
        for link_id, channel_type, channel_id in _SUBCHANNEL_REDQS:
            link = self.sub_links.get(link_id)
            if link is None:
                continue
            link.settimeout(8.0)
            ok = RawSubChannelHandshake(
                link,
                self.cp.key,
                self.cp.vm_id,
                self.main.link_uuid,
                self.main.trace_id,
                self.main.redq_span_id,
                self.spice_session_id,
                channel_type,
                channel_id,
            )
            if ok:
                authed.add(link_id)
                init_builder = _SUBCHANNEL_INIT.get(link_id)
                if init_builder is not None:
                    WriteRawMessage(link, 1, init_builder())
        self.authed = authed

        for link_id, link in self.sub_links.items():
            t = threading.Thread(
                target=_keep_subchannel_alive,
                args=(link, link_id, self.stop_event),
                daemon=True,
                name=f"zte-sub-{link_id}",
            )
            t.start()
            self._sub_threads.append(t)
        return self

    def run_keepalive(
        self,
        stop_cb: Callable[[], bool],
        status_cb: Callable[[dict], None],
        *,
        interval: float = 25.0,
        heartbeat_hz: float = 21.0,
    ) -> dict:
        """主链路读/应答 + 子通道保活；正常停止返回 counters，读错误抛异常。"""
        if self.main is None:
            raise RuntimeError("session not connected")
        state = RawState()
        started = time.time()
        next_tick = started
        hb_interval = (1.0 / heartbeat_hz) if heartbeat_hz and heartbeat_hz > 0 else None
        next_hb = started
        hb_counter = 0
        hb_seq = 0
        counters = {
            "messages": 0,
            "autoReplies": 0,
            "ticks": 0,
            "heartbeats": 0,
            "display_type3_heartbeat_frames": 0,
            "errors": 0,
        }
        display_links = [l for lid, l in self.sub_links.items() if lid in (5, 7)]
        last_status = 0.0
        while not stop_cb():
            read_timeout = min(hb_interval, 1.0) if hb_interval else min(1.0, max(0.1, interval))
            try:
                msg_type, payload = state.ReadMessage(self.main, read_timeout)
                counters["messages"] += 1
                if state.AutoReply(self.main, msg_type, payload):
                    counters["autoReplies"] += 1
            except (socket.timeout, TimeoutError):
                pass
            now = time.time()
            if now >= next_tick:
                try:
                    self.main.sendall(rawMessageWithPrefix(state.nextSerial(), BuildZTERawDisplayInit()))
                    self.main.sendall(rawMessageWithPrefix(state.nextSerial(), BuildZTERawInputInit()))
                    counters["ticks"] += 1
                except Exception:
                    counters["errors"] += 1
                    raise
                next_tick = now + interval
            if hb_interval and now >= next_hb:
                try:
                    suffix = state.LastSuffix if state.LastSuffix else b"\x00" * 5
                    hb_msg = (
                        rawMessageWithPrefix(state.nextSerial(), BuildZTERawDisplayHeartbeat(hb_counter))
                        + suffix
                    )
                    targets = display_links if display_links else [self.main]
                    for link in targets:
                        link.sendall(hb_msg)
                    counters["heartbeats"] += 1
                    counters["display_type3_heartbeat_frames"] += len(targets)
                    hb_seq += 1
                    if hb_seq % 5 == 0:
                        hb_counter = (hb_counter + 250) & 0xFFFFFFFF
                except Exception:
                    counters["errors"] += 1
                    raise
                next_hb = now + hb_interval
            if now - last_status >= 1.0:
                last_status = now
                snap = dict(counters)
                snap.update(
                    {
                        "ok": True,
                        "state": "running",
                        "connected_at": started,
                        "updated_at": time.time(),
                        "last_heartbeat_at": now if counters["heartbeats"] else 0,
                        "heartbeat_hz": heartbeat_hz,
                        "tls_version": self.tls_version,
                        "conv": int(getattr(self.info, "conv", 0) or 0),
                        "spice_session_id": int(self.spice_session_id or 0),
                        "sub_links": len(self.sub_links),
                        "authed_links": len(self.authed),
                    }
                )
                try:
                    status_cb(snap)
                except Exception:
                    pass
        return counters

    def close(self) -> None:
        self.stop_event.set()
        for t in self._sub_threads:
            t.join(timeout=2.0)
        self._sub_threads = []
        if self.mux is not None:
            try:
                self.mux.close()
            except Exception:
                pass
            self.mux = None
        if self.tls is not None:
            try:
                self.tls.close()
            except Exception:
                pass
            self.tls = None


def _keep_subchannel_alive(link: CAGMuxLink, link_id: int, stop_event: threading.Event,
                           read_timeout: float = 2.0) -> None:
    state = RawState()
    while not stop_event.is_set():
        try:
            msg_type, payload = state.ReadMessage(link, read_timeout)
        except (socket.timeout, TimeoutError):
            continue
        except Exception:
            break
        try:
            state.AutoReply(link, msg_type, payload)
        except Exception:
            break
