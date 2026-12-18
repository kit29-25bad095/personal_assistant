"""Controlled local-only informational device discovery (disabled by default, Gate 4)."""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Deque, Dict, List, Optional, Tuple

from jarvis.distributed.exceptions import DiscoveryError
from jarvis.distributed.identity.models import DeviceTrustState, is_valid_device_uuid
from jarvis.security.secret_detection import detect_secret_in_text

logger = logging.getLogger("jarvis.distributed.pairing.discovery")


@dataclass(frozen=True)
class DiscoveryConfig:
    """Strict default-disabled local discovery policy (zero public bind, zero auto-trust)."""

    enabled: bool = False
    bind_host: str = "127.0.0.1"
    port: int = 0
    allow_lan_discovery: bool = False
    authorized_by: str = ""
    max_candidates: int = 16
    max_packet_bytes: int = 2048
    rate_limit_per_source: int = 5
    rate_window_seconds: float = 10.0
    socket_timeout_seconds: float = 0.5

    def validate(self) -> None:
        if not self.enabled:
            raise DiscoveryError("Local discovery is disabled by default; set enabled=True explicitly.")
        clean = (self.bind_host or "").strip()
        if not clean or clean in ("0.0.0.0", "::"):
            raise DiscoveryError("Discovery listener prohibits wildcard bindings (0.0.0.0 / ::).")
        try:
            ip = ipaddress.ip_address(clean)
        except ValueError as exc:
            raise DiscoveryError(f"Discovery bind_host must be an IP address, got '{clean}'.") from exc

        if not ip.is_loopback:
            if not self.allow_lan_discovery or not (self.authorized_by or "").strip():
                raise DiscoveryError("Non-loopback LAN discovery requires explicit allow_lan_discovery=True & authorized_by.")
            if not ip.is_private or ip.is_unspecified:
                raise DiscoveryError("Public internet discovery interfaces are prohibited.")
        if self.port < 0 or self.port > 65535:
            raise DiscoveryError("Discovery port must be within 0..65535.")
        if self.max_packet_bytes < 128 or self.max_packet_bytes > 4096:
            raise DiscoveryError("max_packet_bytes must be 128..4096.")
        if self.socket_timeout_seconds <= 0 or self.socket_timeout_seconds > 5.0:
            raise DiscoveryError("socket_timeout_seconds must be within (0, 5.0].")


@dataclass(frozen=True)
class DiscoveredDeviceCandidate:
    """Informational discovery entry; permanently UNTRUSTED regardless of advertisement payload."""

    node_id: str
    display_name: str
    source_ip: str
    listen_port: int
    protocol_version: str
    discovered_at: str
    trust_state: DeviceTrustState = field(default=DeviceTrustState.UNTRUSTED)


class ControlledDiscoveryService:
    """Bounded UDP/local discovery listener that strictly records UNTRUSTED candidate advertisements."""

    def __init__(self, config: Optional[DiscoveryConfig] = None) -> None:
        self.config = config or DiscoveryConfig(enabled=False)
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._candidates: Dict[str, DiscoveredDeviceCandidate] = {}
        self._source_hits: Dict[str, Deque[float]] = {}
        self.dropped_malformed = 0
        self.dropped_rate_limited = 0

    @property
    def is_running(self) -> bool:
        return self._sock is not None and not self._stop_event.is_set()

    @property
    def bound_address(self) -> Optional[Tuple[str, int]]:
        if self._sock is None:
            return None
        addr = self._sock.getsockname()
        return str(addr[0]), int(addr[1])

    def start(self) -> Tuple[str, int]:
        self.config.validate()
        with self._lock:
            if self._sock is not None:
                assert self.bound_address is not None
                return self.bound_address
            self._stop_event.clear()
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(self.config.socket_timeout_seconds)
            sock.bind((self.config.bind_host, self.config.port))
            self._sock = sock
            self._thread = threading.Thread(
                target=self._listen_loop,
                name="jarvis-discovery-udp",
                daemon=True,
            )
            self._thread.start()
            assert self.bound_address is not None
            return self.bound_address

    def stop(self, timeout: float = 2.0) -> None:
        with self._lock:
            self._stop_event.set()
            sock = self._sock
            self._sock = None
            th = self._thread
            self._thread = None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        if th is not None and th.is_alive():
            th.join(timeout=max(0.1, float(timeout)))

    def ingest_advertisement(
        self,
        raw_bytes: bytes,
        source_ip: str = "127.0.0.1",
        *,
        now_monotonic: Optional[float] = None,
    ) -> Optional[DiscoveredDeviceCandidate]:
        """Validate, rate-limit, and record an untrusted candidate advertisement."""
        now_m = now_monotonic if now_monotonic is not None else time.monotonic()
        with self._lock:
            hits = self._source_hits.setdefault(source_ip, deque())
            cutoff = now_m - self.config.rate_window_seconds
            while hits and hits[0] < cutoff:
                hits.popleft()
            if len(hits) >= self.config.rate_limit_per_source:
                self.dropped_rate_limited += 1
                return None
            hits.append(now_m)

        if not raw_bytes or len(raw_bytes) > self.config.max_packet_bytes:
            with self._lock:
                self.dropped_malformed += 1
            return None

        try:
            data = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            with self._lock:
                self.dropped_malformed += 1
            return None

        if not isinstance(data, dict):
            with self._lock:
                self.dropped_malformed += 1
            return None

        node_id = str(data.get("node_id", "")).strip()
        display_name = str(data.get("display_name", "")).strip()
        proto = str(data.get("protocol_version", "1.0")).strip()
        port_raw = data.get("listen_port", 0)
        if (
            not is_valid_device_uuid(node_id)
            or not display_name
            or len(display_name) > 64
            or detect_secret_in_text(display_name) is not None
            or not isinstance(port_raw, int)
            or isinstance(port_raw, bool)
            or port_raw < 0
            or port_raw > 65535
        ):
            with self._lock:
                self.dropped_malformed += 1
            return None

        # Even if advertisement tries claiming trust_state="TRUSTED", ignore & force UNTRUSTED!
        cand = DiscoveredDeviceCandidate(
            node_id=node_id,
            display_name=display_name,
            source_ip=source_ip,
            listen_port=port_raw,
            protocol_version=proto[:16],
            discovered_at=datetime.now(timezone.utc).isoformat(),
            trust_state=DeviceTrustState.UNTRUSTED,
        )
        with self._lock:
            if node_id not in self._candidates and len(self._candidates) >= self.config.max_candidates:
                oldest_key = next(iter(self._candidates))
                self._candidates.pop(oldest_key, None)
            self._candidates[node_id] = cand
        return cand

    def list_candidates(self) -> List[DiscoveredDeviceCandidate]:
        with self._lock:
            return list(self._candidates.values())

    def send_loopback_probe_timeout_test(self, host: str, port: int, timeout: float = 0.1) -> bool:
        """Send a bounded UDP probe expecting a quick timeout cleanly without blocking GUI."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(max(0.05, float(timeout)))
        try:
            sock.sendto(b'{"probe":"jarvis-discovery-ping"}', (host, int(port)))
            sock.recvfrom(self.config.max_packet_bytes)
            return True
        except TimeoutError:
            return False
        except OSError:
            return False
        finally:
            sock.close()

    def _listen_loop(self) -> None:
        while not self._stop_event.is_set():
            sock = self._sock
            if sock is None:
                break
            try:
                raw, addr = sock.recvfrom(self.config.max_packet_bytes + 1)
            except TimeoutError:
                continue
            except OSError:
                break
            self.ingest_advertisement(raw, source_ip=str(addr[0]))
