# Phase T15.3 — Mutual TLS 1.3 Transport Architecture

**Date:** 2026-12-18  
**Module:** [tls_transport.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/distributed/transport/tls_transport.py)

---

## 1. Security & Listener Defaults

- **Disabled Until Configured:** `JarvisConfig.distributed_transport_enabled` defaults to `False` (`JarvisAssistant.distributed_transport_server = None`). Zero TCP ports open in standard local operation.
- **Loopback Default:** `TransportConfig.host` defaults to `"127.0.0.1"`.
- **Forbidden Binds:** Wildcard bindings (`0.0.0.0`, `::`) and public IP binds are unconditionally rejected (`TransportConfigurationError`). Non-loopback private LAN binds require both `allow_lan_exposure=True` and explicit `lan_authorized_by`.
- **TLS 1.3 Exclusivity:** `SSL.TLS1_3_VERSION` pinned as both minimum and maximum protocol version, `OP_NO_COMPRESSION | OP_NO_TICKET`, mutual cert verification (`VERIFY_PEER | VERIFY_FAIL_IF_NO_PEER_CERT | VERIFY_CLIENT_ONCE`), zero plaintext fallback.

---

## 2. Live Revocation & Session State Machine

- **States (`TransportConnectionState`):** `DISCONNECTED -> CONNECTING -> HANDSHAKING -> AUTHENTICATED -> (REVOKED | DRAINING | CLOSED)`.
- **Dual Established-Session Revocation Enforcement:**
  1. **Active Teardown:** `MtlsTransportServer.enforce_revocation_for_node(node_id)` immediately marks all active sessions for `node_id` `REVOKED` and closes their TLS/TCP handles cleanly while logging `transport.session_revoked`.
  2. **Per-Frame Fail-Closed Re-Verification:** Both `send_envelope` and `receive_envelope` invoke `assert_peer_still_trusted()` (calling `ca.verify_device_certificate(...)` against live `DeviceRegistry`) before sending, before polling socket bytes, and immediately after receiving frame bytes—guaranteeing an already-established socket cannot accept or process further application messages once revoked.

---

## 3. Bounded Reliability & Lifecycle Integration

- **Deadlines & Non-Blocking I/O:** Underlying sockets run non-blocking with `select.select` deadline enforcement (`connect_timeout=5s`, `handshake_timeout=5s`, `read_timeout=5s`, `write_timeout=5s`).
- **Backpressure Ceilings:** `max_concurrent_connections=16`, `max_send_queue_size=64`, `max_recv_queue_size=64`, `max_frame_bytes=262,144`. Exceeding send capacity raises `TransportQueueFullError`; exceeding concurrency caps drops & audits `transport.connection_limit`.
- **T12 Compatibility:** `JarvisAssistant.stop()` calls `distributed_transport_server.stop(timeout=2.0)` safely without blocking the PySide6 GUI thread.
