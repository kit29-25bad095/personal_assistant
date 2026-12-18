"""In-Memory Mutual TLS 1.3 Transport & Live Registry Revocation Enforcement (Phase T15 Gate 3)."""

from __future__ import annotations

import ipaddress
import logging
import queue
import select
import socket
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Dict, Optional, Set

from cryptography import x509
from OpenSSL import SSL, crypto

from jarvis.distributed.exceptions import (
    CertificateRevokedError,
    CertificateValidationError,
    ProtocolError,
    TransportConfigurationError,
    TransportDisconnectedError,
    TransportError,
    TransportQueueFullError,
    TransportTimeoutError,
)
from jarvis.distributed.identity.models import (
    DeviceConnectionState,
    NodeRole,
    is_valid_device_uuid,
)
from jarvis.distributed.registry import DeviceRegistry
from jarvis.distributed.transport.certificates import (
    InMemoryDeviceIdentityBundle,
    LocalCertificateAuthority,
    certificate_fingerprint_sha256,
)
from jarvis.distributed.transport.protocol import (
    HEADER_STRUCT,
    MAX_FRAME_BYTES,
    BoundedReplayProtector,
    MessageType,
    ProtocolEnvelope,
    decode_frame_header,
)

logger = logging.getLogger("jarvis.distributed.transport.tls")


class TransportConnectionState(str, Enum):
    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    HANDSHAKING = "HANDSHAKING"
    AUTHENTICATED = "AUTHENTICATED"
    REVOKED = "REVOKED"
    DRAINING = "DRAINING"
    CLOSED = "CLOSED"


@dataclass(frozen=True)
class TransportLimits:
    max_concurrent_connections: int = 16
    max_send_queue_size: int = 64
    max_recv_queue_size: int = 64
    max_frame_bytes: int = MAX_FRAME_BYTES
    connect_timeout_seconds: float = 5.0
    handshake_timeout_seconds: float = 5.0
    read_timeout_seconds: float = 5.0
    write_timeout_seconds: float = 5.0
    heartbeat_interval_seconds: float = 15.0

    def validate(self) -> None:
        if self.max_concurrent_connections < 1 or self.max_concurrent_connections > 256:
            raise TransportConfigurationError("max_concurrent_connections must be 1..256.")
        if self.max_send_queue_size < 1 or self.max_recv_queue_size < 1:
            raise TransportConfigurationError("Bounded queue sizes must be >= 1.")
        if self.max_frame_bytes < 512 or self.max_frame_bytes > MAX_FRAME_BYTES:
            raise TransportConfigurationError(
                f"max_frame_bytes must be within 512..{MAX_FRAME_BYTES}."
            )
        for name in (
            "connect_timeout_seconds",
            "handshake_timeout_seconds",
            "read_timeout_seconds",
            "write_timeout_seconds",
            "heartbeat_interval_seconds",
        ):
            if getattr(self, name) <= 0:
                raise TransportConfigurationError(f"{name} must be > 0.")


def _is_loopback_host(host: str) -> bool:
    clean = (host or "").strip().lower()
    if clean in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        return ipaddress.ip_address(clean).is_loopback
    except ValueError:
        return False


def _is_private_or_loopback_host(host: str) -> bool:
    if _is_loopback_host(host):
        return True
    try:
        ip = ipaddress.ip_address(host.strip())
        return bool(ip.is_private and not ip.is_unspecified)
    except ValueError:
        return False


@dataclass(frozen=True)
class TransportConfig:
    """Secure-by-default listener/client configuration (disabled listener & loopback default)."""

    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 0
    allow_lan_exposure: bool = False
    lan_authorized_by: str = ""
    limits: TransportLimits = field(default_factory=TransportLimits)

    def validate_listener(self) -> None:
        self.limits.validate()
        if not self.enabled:
            raise TransportConfigurationError(
                "Distributed transport listener is disabled by default; set enabled=True explicitly."
            )
        clean_host = (self.host or "").strip()
        if not clean_host:
            raise TransportConfigurationError("Listener host cannot be empty.")
        if clean_host in ("0.0.0.0", "::"):
            raise TransportConfigurationError(
                "Wildcard public listener binding (0.0.0.0 / ::) is prohibited; bind loopback or a specific private LAN interface."
            )
        if not _is_loopback_host(clean_host):
            if not self.allow_lan_exposure or not (self.lan_authorized_by or "").strip():
                raise TransportConfigurationError(
                    f"Non-loopback listener host '{clean_host}' requires allow_lan_exposure=True and explicit authorization."
                )
            if not _is_private_or_loopback_host(clean_host):
                raise TransportConfigurationError(
                    f"Public/non-private listener host '{clean_host}' is prohibited."
                )
        if self.port < 0 or self.port > 65535:
            raise TransportConfigurationError("Listener port must be 0..65535.")


def build_mtls13_context(identity: InMemoryDeviceIdentityBundle) -> SSL.Context:
    """Build a strict TLS 1.3-only PyOpenSSL Context consuming in-memory Ed25519 keys & certs (0 disk key files)."""
    ctx = SSL.Context(SSL.TLS_METHOD)
    ctx.set_min_proto_version(SSL.TLS1_3_VERSION)
    ctx.set_max_proto_version(SSL.TLS1_3_VERSION)
    ctx.set_options(SSL.OP_NO_COMPRESSION | SSL.OP_NO_TICKET)
    ctx.use_certificate(identity.certificate)
    ctx.use_privatekey(identity.private_key)
    ctx.check_privatekey()

    store = ctx.get_cert_store()
    for ca_cert in identity.trusted_ca_certificates:
        store.add_cert(crypto.X509.from_cryptography(ca_cert))

    def _verify_cb(_conn: SSL.Connection, _cert: crypto.X509, _errno: int, _depth: int, ok: int) -> bool:
        return bool(ok)

    ctx.set_verify(
        SSL.VERIFY_PEER | SSL.VERIFY_FAIL_IF_NO_PEER_CERT | SSL.VERIFY_CLIENT_ONCE,
        _verify_cb,
    )
    return ctx


class MtlsTlsChannel:
    """Deadline-bounded, thread-safe mTLS 1.3 framed channel with live revocation re-checks."""

    def __init__(
        self,
        *,
        raw_socket: socket.socket,
        tls_conn: SSL.Connection,
        local_node_id: str,
        peer_node_id: str,
        peer_certificate: x509.Certificate,
        ca: LocalCertificateAuthority,
        registry: DeviceRegistry,
        limits: TransportLimits,
        replay_protector: Optional[BoundedReplayProtector] = None,
        peer_role: Optional[NodeRole] = None,
    ) -> None:
        self._sock = raw_socket
        self._tls = tls_conn
        self.local_node_id = local_node_id
        self.peer_node_id = peer_node_id
        self.peer_certificate = peer_certificate
        self.peer_fingerprint = certificate_fingerprint_sha256(peer_certificate)
        self.peer_role = peer_role
        self.ca = ca
        self.registry = registry
        self.limits = limits
        self.replay = replay_protector or BoundedReplayProtector()
        self.session_id = f"tls_{uuid.uuid4().hex[:12]}"

        self.state = TransportConnectionState.AUTHENTICATED
        self.protocol_version_name = str(tls_conn.get_protocol_version_name() or "")
        self.cipher_name = str(tls_conn.get_cipher_name() or "")

        self._io_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._send_seq = 0
        self._closed_event = threading.Event()
        self._send_queue: queue.Queue[ProtocolEnvelope] = queue.Queue(maxsize=limits.max_send_queue_size)

    @property
    def is_closed(self) -> bool:
        return self._closed_event.is_set()

    def _run_tls_op(self, op: Callable[[], Any], timeout: float) -> Any:
        deadline = time.monotonic() + max(0.05, float(timeout))
        while not self._closed_event.is_set():
            try:
                return op()
            except SSL.WantReadError:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TransportTimeoutError("mTLS 1.3 read operation timed out.")
                rlist, _, _ = select.select([self._sock], [], [], min(rem, 0.25))
                if not rlist and time.monotonic() >= deadline:
                    raise TransportTimeoutError("mTLS 1.3 read operation timed out.")
            except SSL.WantWriteError:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TransportTimeoutError("mTLS 1.3 write operation timed out.")
                _, wlist, _ = select.select([], [self._sock], [], min(rem, 0.25))
                if not wlist and time.monotonic() >= deadline:
                    raise TransportTimeoutError("mTLS 1.3 write operation timed out.")
            except SSL.ZeroReturnError as exc:
                raise TransportDisconnectedError("Peer closed TLS session cleanly.") from exc
            except SSL.SysCallError as exc:
                raise TransportDisconnectedError(f"TLS transport socket failure: {exc}") from exc
            except OSError as exc:
                raise TransportDisconnectedError(f"Socket OS error during TLS I/O: {exc}") from exc
        raise TransportDisconnectedError("Transport channel closed.")

    def _read_exact(self, num_bytes: int, timeout: float) -> bytes:
        chunks = bytearray()
        deadline = time.monotonic() + max(0.05, float(timeout))
        while len(chunks) < num_bytes:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TransportTimeoutError(
                    f"Timed out waiting for {num_bytes} bytes (received {len(chunks)})."
                )
            need = num_bytes - len(chunks)
            chunk = self._run_tls_op(lambda n=need: self._tls.recv(n), rem)
            if not chunk:
                raise TransportDisconnectedError("Peer closed connection mid-frame.")
            chunks.extend(chunk)
        return bytes(chunks)

    def _send_raw(self, data: bytes, timeout: float) -> None:
        view = memoryview(data)
        sent_total = 0
        deadline = time.monotonic() + max(0.05, float(timeout))
        while sent_total < len(data):
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TransportTimeoutError("Timed out writing TLS frame.")
            n = self._run_tls_op(lambda v=view[sent_total:]: self._tls.send(v), rem)
            if n <= 0:
                raise TransportDisconnectedError("Socket closed while writing TLS frame.")
            sent_total += n

    def assert_peer_still_trusted(self, *, now: Optional[datetime] = None) -> None:
        """Enforce Gate 2 registry authority + certificate validity on ALREADY-ESTABLISHED sessions."""
        if self._closed_event.is_set():
            raise TransportDisconnectedError("Transport channel is closed.")
        try:
            self.ca.verify_device_certificate(
                self.peer_certificate,
                expected_node_id=self.peer_node_id,
                expected_role=self.peer_role,
                now=now,
            )
        except CertificateRevokedError:
            with self._state_lock:
                self.state = TransportConnectionState.REVOKED
            self.close(reason="Peer revoked during active session")
            raise
        except CertificateValidationError:
            self.close(reason="Peer certificate no longer valid during active session")
            raise

    def next_sequence_no(self) -> int:
        with self._state_lock:
            self._send_seq += 1
            return self._send_seq

    def enqueue_outbound(self, envelope: ProtocolEnvelope) -> None:
        """Queue an outbound message inside bounded backpressure buffer."""
        try:
            self._send_queue.put_nowait(envelope)
        except queue.Full as exc:
            raise TransportQueueFullError(
                f"Outbound queue limit ({self.limits.max_send_queue_size}) reached."
            ) from exc

    def flush_outbound(self, *, timeout: Optional[float] = None) -> int:
        sent = 0
        while not self._send_queue.empty():
            env = self._send_queue.get_nowait()
            self.send_envelope(env, timeout=timeout)
            sent += 1
        return sent

    def send_envelope(
        self,
        envelope: ProtocolEnvelope,
        *,
        timeout: Optional[float] = None,
    ) -> None:
        self.assert_peer_still_trusted()
        envelope.validate(
            expected_sender=self.local_node_id,
            expected_recipient=self.peer_node_id,
        )
        frame = envelope.encode_frame()
        with self._io_lock:
            self._send_raw(frame, timeout=timeout or self.limits.write_timeout_seconds)

    def send_message(
        self,
        message_type: MessageType | str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        correlation_id: Optional[str] = None,
        ttl_seconds: float = 30.0,
        timeout: Optional[float] = None,
    ) -> ProtocolEnvelope:
        env = ProtocolEnvelope.create(
            message_type=message_type,
            sender_node_id=self.local_node_id,
            recipient_node_id=self.peer_node_id,
            sequence_no=self.next_sequence_no(),
            payload=payload,
            correlation_id=correlation_id,
            ttl_seconds=ttl_seconds,
        )
        self.send_envelope(env, timeout=timeout)
        return env

    def receive_envelope(
        self,
        *,
        timeout: Optional[float] = None,
        now: Optional[datetime] = None,
        enforce_replay: bool = True,
    ) -> ProtocolEnvelope:
        self.assert_peer_still_trusted(now=now)
        read_to = timeout or self.limits.read_timeout_seconds
        with self._io_lock:
            header = self._read_exact(HEADER_STRUCT.size, timeout=read_to)
            length = decode_frame_header(header, max_frame_bytes=self.limits.max_frame_bytes)
            body = self._read_exact(length, timeout=read_to)

        # Re-verify revocation immediately after frame bytes arrive from socket
        self.assert_peer_still_trusted(now=now)

        env = ProtocolEnvelope.decode_json_bytes(
            body,
            expected_recipient=self.local_node_id,
            expected_sender=self.peer_node_id,
            now=now,
        )
        if enforce_replay:
            self.replay.verify_and_record(env)
        return env

    def close(self, *, reason: str = "Normal close") -> None:
        if self._closed_event.is_set():
            return
        self._closed_event.set()
        with self._state_lock:
            if self.state != TransportConnectionState.REVOKED:
                self.state = TransportConnectionState.CLOSED
        try:
            self._tls.shutdown()
        except Exception:
            pass
        try:
            self._tls.close()
        except Exception:
            pass
        try:
            self._sock.close()
        except Exception:
            pass
        logger.debug(f"Closed mTLS channel {self.session_id} peer={self.peer_node_id}: {reason}")


def _perform_handshake_with_deadline(tls: SSL.Connection, raw_sock: socket.socket, timeout: float) -> None:
    deadline = time.monotonic() + max(0.05, float(timeout))
    while True:
        try:
            tls.do_handshake()
            return
        except SSL.WantReadError:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TransportTimeoutError("mTLS 1.3 handshake timed out.")
            rlist, _, _ = select.select([raw_sock], [], [], min(rem, 0.25))
            if not rlist and time.monotonic() >= deadline:
                raise TransportTimeoutError("mTLS 1.3 handshake timed out.")
        except SSL.WantWriteError:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TransportTimeoutError("mTLS 1.3 handshake timed out.")
            _, wlist, _ = select.select([], [raw_sock], [], min(rem, 0.25))
            if not wlist and time.monotonic() >= deadline:
                raise TransportTimeoutError("mTLS 1.3 handshake timed out.")
        except SSL.Error as exc:
            raise CertificateValidationError(f"mTLS 1.3 handshake rejected by OpenSSL: {exc}") from exc
        except OSError as exc:
            raise TransportDisconnectedError(f"Socket error during handshake: {exc}") from exc


def connect_mtls_client(
    *,
    host: str,
    port: int,
    identity: InMemoryDeviceIdentityBundle,
    ca: LocalCertificateAuthority,
    registry: DeviceRegistry,
    expected_server_node_id: Optional[str] = None,
    limits: Optional[TransportLimits] = None,
    replay_protector: Optional[BoundedReplayProtector] = None,
) -> MtlsTlsChannel:
    """Connect as an authenticated Worker/Client strictly enforcing TLS 1.3 mutual authentication."""
    lim = limits or TransportLimits()
    lim.validate()

    # Validate local client identity & registry before dialing
    ca.verify_device_certificate(
        identity.certificate,
        expected_node_id=identity.node_id,
        expected_role=identity.role,
    )
    if expected_server_node_id is not None and not is_valid_device_uuid(expected_server_node_id):
        raise TransportConfigurationError("expected_server_node_id must be a valid UUIDv4.")

    ctx = build_mtls13_context(identity)
    try:
        raw_sock = socket.create_connection((host, int(port)), timeout=lim.connect_timeout_seconds)
    except TimeoutError as exc:
        raise TransportTimeoutError(f"TCP connect to {host}:{port} timed out.") from exc
    except OSError as exc:
        raise TransportDisconnectedError(f"Failed connecting to {host}:{port}: {exc}") from exc

    raw_sock.setblocking(False)
    tls = SSL.Connection(ctx, raw_sock)
    tls.set_connect_state()

    try:
        _perform_handshake_with_deadline(tls, raw_sock, timeout=lim.handshake_timeout_seconds)
        proto = str(tls.get_protocol_version_name() or "")
        if proto != "TLSv1.3":
            raise CertificateValidationError(f"Prohibited TLS protocol negotiated: '{proto}'; expected TLSv1.3.")
        peer_x509 = tls.get_peer_certificate()
        if peer_x509 is None:
            raise CertificateValidationError("Server presented no certificate during mTLS handshake.")
        peer_cert = peer_x509.to_cryptography()
        peer_node_id = ca.verify_device_certificate(
            peer_cert,
            expected_node_id=expected_server_node_id,
            expected_role=NodeRole.HUB,
        )
    except Exception:
        try:
            tls.close()
        except Exception:
            pass
        try:
            raw_sock.close()
        except Exception:
            pass
        raise

    return MtlsTlsChannel(
        raw_socket=raw_sock,
        tls_conn=tls,
        local_node_id=identity.node_id,
        peer_node_id=peer_node_id,
        peer_certificate=peer_cert,
        ca=ca,
        registry=registry,
        limits=lim,
        replay_protector=replay_protector,
        peer_role=NodeRole.HUB,
    )


MessageHandler = Callable[[MtlsTlsChannel, ProtocolEnvelope], Optional[ProtocolEnvelope]]


class MtlsTransportServer:
    """Bounded, fail-closed Hub mTLS 1.3 TCP listener compatible with JarvisAssistant lifecycle."""

    def __init__(
        self,
        *,
        config: TransportConfig,
        identity: InMemoryDeviceIdentityBundle,
        ca: LocalCertificateAuthority,
        registry: DeviceRegistry,
        on_message: Optional[MessageHandler] = None,
    ) -> None:
        config.validate_listener()
        self.config = config
        self.limits = config.limits
        self.identity = identity
        self.ca = ca
        self.registry = registry
        self.on_message = on_message
        self.replay_protector = BoundedReplayProtector()

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._listen_sock: Optional[socket.socket] = None
        self._accept_thread: Optional[threading.Thread] = None
        self._worker_threads: Set[threading.Thread] = set()
        self._active_sessions: Dict[str, Set[MtlsTlsChannel]] = {}
        self._recv_queue: queue.Queue[ProtocolEnvelope] = queue.Queue(
            maxsize=self.limits.max_recv_queue_size
        )

        # Operational diagnostics counters
        self.rejected_connections = 0
        self.rejected_messages = 0
        self.accepted_messages = 0
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def bound_address(self) -> Optional[tuple[str, int]]:
        if self._listen_sock is None:
            return None
        addr = self._listen_sock.getsockname()
        return str(addr[0]), int(addr[1])

    def _audit_transport(
        self,
        *,
        node_id: str,
        action: str,
        decision: str,
        result: str,
        reason: str = "",
        risk_level: str = "MEDIUM",
        correlation_id: Optional[str] = None,
    ) -> None:
        self.registry._audit(
            actor="mtls_server",
            node_id=node_id,
            action=action,
            decision=decision,
            execution_result=result,
            reason=reason,
            risk_level=risk_level,
            correlation_id=correlation_id,
        )

    def start(self) -> tuple[str, int]:
        """Start mTLS 1.3 listener cleanly after verifying Hub server identity & config."""
        self.config.validate_listener()
        self.ca.verify_device_certificate(
            self.identity.certificate,
            expected_node_id=self.identity.node_id,
            expected_role=NodeRole.HUB,
        )
        with self._lock:
            if self._running and self._listen_sock is not None:
                assert self.bound_address is not None
                return self.bound_address
            self._stop_event.clear()
            lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            lsock.bind((self.config.host, self.config.port))
            lsock.listen(min(32, self.limits.max_concurrent_connections))
            lsock.setblocking(False)
            self._listen_sock = lsock
            self._running = True
            self._accept_thread = threading.Thread(
                target=self._accept_loop,
                name="jarvis-mtls-accept",
                daemon=True,
            )
            self._accept_thread.start()
            addr = self.bound_address
            assert addr is not None
            self._audit_transport(
                node_id=self.identity.node_id,
                action="transport.server_start",
                decision="ALLOW",
                result="LISTENING",
                reason=f"bound={addr[0]}:{addr[1]} tls=TLSv1.3",
                risk_level="LOW",
            )
            return addr

    def stop(self, timeout: float = 3.0) -> None:
        """Idempotently stop listener, close active sessions, and join worker threads without GUI blocking."""
        with self._lock:
            if not self._running and self._listen_sock is None:
                return
            self._running = False
            self._stop_event.set()
            if self._listen_sock is not None:
                try:
                    self._listen_sock.close()
                except Exception:
                    pass
                self._listen_sock = None
            all_channels = [
                ch for group in self._active_sessions.values() for ch in list(group)
            ]
            threads = list(self._worker_threads)
            accept_t = self._accept_thread
            self._accept_thread = None

        for ch in all_channels:
            ch.close(reason="Server shutdown")

        deadline = time.monotonic() + max(0.2, float(timeout))
        if accept_t is not None and accept_t.is_alive():
            accept_t.join(timeout=max(0.1, deadline - time.monotonic()))
        for t in threads:
            if t.is_alive():
                t.join(timeout=max(0.1, deadline - time.monotonic()))

        with self._lock:
            self._active_sessions.clear()
            self._worker_threads.clear()

    def enforce_revocation_for_node(self, node_id: str, reason: str = "Node revoked") -> int:
        """Immediately sever all established active TLS sessions belonging to a revoked node."""
        with self._lock:
            targets = list(self._active_sessions.pop(node_id, set()))
        closed = 0
        for ch in targets:
            with ch._state_lock:
                ch.state = TransportConnectionState.REVOKED
            ch.close(reason=reason)
            closed += 1
        if closed:
            self._audit_transport(
                node_id=node_id,
                action="transport.session_revoked",
                decision="ALLOW",
                result="DISCONNECTED",
                reason=f"Closed {closed} active session(s): {reason}",
                risk_level="HIGH",
            )
        return closed

    def active_session_count(self) -> int:
        with self._lock:
            return sum(len(s) for s in self._active_sessions.values())

    def pop_received_message(self, timeout: float = 0.05) -> Optional[ProtocolEnvelope]:
        try:
            return self._recv_queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set():
            lsock = self._listen_sock
            if lsock is None:
                break
            try:
                readable, _, _ = select.select([lsock], [], [], 0.2)
            except (OSError, ValueError):
                break
            if not readable:
                continue
            try:
                client_sock, _addr = lsock.accept()
            except OSError:
                continue

            if self.active_session_count() >= self.limits.max_concurrent_connections:
                with self._lock:
                    self.rejected_connections += 1
                try:
                    client_sock.close()
                except Exception:
                    pass
                self._audit_transport(
                    node_id=self.identity.node_id,
                    action="transport.connection_limit",
                    decision="DENY",
                    result="REJECTED",
                    reason="max_concurrent_connections exceeded",
                    risk_level="MEDIUM",
                )
                continue

            t = threading.Thread(
                target=self._handle_client_socket,
                args=(client_sock,),
                name="jarvis-mtls-conn",
                daemon=True,
            )
            with self._lock:
                self._worker_threads.add(t)
            t.start()

    def _handle_client_socket(self, client_sock: socket.socket) -> None:
        channel: Optional[MtlsTlsChannel] = None
        peer_node_id = "unknown"
        try:
            client_sock.setblocking(False)
            ctx = build_mtls13_context(self.identity)
            tls = SSL.Connection(ctx, client_sock)
            tls.set_accept_state()
            _perform_handshake_with_deadline(tls, client_sock, timeout=self.limits.handshake_timeout_seconds)

            proto = str(tls.get_protocol_version_name() or "")
            if proto != "TLSv1.3":
                raise CertificateValidationError(f"Unsupported TLS protocol '{proto}'.")

            peer_x509 = tls.get_peer_certificate()
            if peer_x509 is None:
                raise CertificateValidationError("Client did not present mTLS certificate.")
            peer_cert = peer_x509.to_cryptography()
            peer_node_id = self.ca.verify_device_certificate(peer_cert, expected_role=NodeRole.WORKER)

            # Single-session sequence counter starts fresh per authenticated TLS connection
            self.replay_protector.reset_peer_sequence(peer_node_id)

            channel = MtlsTlsChannel(
                raw_socket=client_sock,
                tls_conn=tls,
                local_node_id=self.identity.node_id,
                peer_node_id=peer_node_id,
                peer_certificate=peer_cert,
                ca=self.ca,
                registry=self.registry,
                limits=self.limits,
                replay_protector=self.replay_protector,
                peer_role=NodeRole.WORKER,
            )
            with self._lock:
                self._active_sessions.setdefault(peer_node_id, set()).add(channel)

            self._audit_transport(
                node_id=peer_node_id,
                action="transport.handshake",
                decision="ALLOW",
                result="AUTHENTICATED",
                reason=f"tls={proto} cipher={channel.cipher_name}",
                risk_level="LOW",
            )

            while not self._stop_event.is_set() and not channel.is_closed:
                try:
                    env = channel.receive_envelope(timeout=0.3)
                except TransportTimeoutError:
                    # Wait poll cycle without dropping healthy idle TLS session
                    continue
                except TransportDisconnectedError:
                    break

                with self._lock:
                    self.accepted_messages += 1

                if env.message_type == MessageType.CLOSE_NOTIFY:
                    break

                if self.on_message is not None:
                    reply = self.on_message(channel, env)
                    if reply is not None:
                        channel.send_envelope(reply)
                else:
                    try:
                        self._recv_queue.put_nowait(env)
                    except queue.Full:
                        with self._lock:
                            self.rejected_messages += 1
                        raise TransportQueueFullError("Server inbound queue capacity exceeded.")

                    if env.message_type == MessageType.PING:
                        channel.send_message(
                            MessageType.PONG,
                            {"echo_id": env.message_id},
                            correlation_id=env.correlation_id,
                        )
                    elif env.message_type == MessageType.HEARTBEAT:
                        channel.send_message(
                            MessageType.HEARTBEAT_ACK,
                            {"ack_id": env.message_id, "server_time": datetime.now(timezone.utc).isoformat()},
                            correlation_id=env.correlation_id,
                        )

        except (
            CertificateRevokedError,
            CertificateValidationError,
            ProtocolError,
            TransportQueueFullError,
            TransportTimeoutError,
        ) as exc:
            with self._lock:
                self.rejected_connections += 1
                self.rejected_messages += 1
            self._audit_transport(
                node_id=peer_node_id if is_valid_device_uuid(peer_node_id) else self.identity.node_id,
                action="transport.reject",
                decision="DENY",
                result="BLOCKED",
                reason=str(exc),
                risk_level="HIGH",
            )
        except Exception as exc:
            with self._lock:
                self.rejected_connections += 1
            logger.debug(f"Server connection handler terminated safely: {exc}")
        finally:
            if channel is not None:
                channel.close(reason="Handler exited")
                with self._lock:
                    group = self._active_sessions.get(peer_node_id)
                    if group is not None:
                        group.discard(channel)
                        if not group:
                            self._active_sessions.pop(peer_node_id, None)
            else:
                try:
                    client_sock.close()
                except Exception:
                    pass
            with self._lock:
                self._worker_threads.discard(threading.current_thread())

    def diagnostics(self) -> Dict[str, Any]:
        return {
            "enabled": self.config.enabled,
            "running": self._running,
            "host": self.config.host,
            "port": self.bound_address[1] if self.bound_address else self.config.port,
            "active_sessions": self.active_session_count(),
            "accepted_messages": self.accepted_messages,
            "rejected_connections": self.rejected_connections,
            "rejected_messages": self.rejected_messages,
        }
