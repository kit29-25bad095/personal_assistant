# Phase T15.3 — JARVIS-DIST/1.0 Protocol Specification

**Date:** 2026-12-18  
**Module:** [protocol.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/distributed/transport/protocol.py)

---

## 1. Wire Framing

```
+-----------------------------------+------------------------------------------+
| 4-byte unsigned network length !I | UTF-8 canonical JSON ProtocolEnvelope    |
| (1 .. MAX_FRAME_BYTES = 262,144)  | (exact declared length bytes)            |
+-----------------------------------+------------------------------------------+
```

- `decode_frame_header` checks `0 < length <= MAX_FRAME_BYTES (262,144)` **strictly before** allocating body buffers, preventing memory exhaustion attacks (`OversizedFrameError` / `FramingError`).

---

## 2. Canonical Envelope Fields (`REQUIRED_ENVELOPE_FIELDS`)

| Field | Type / Constraint | Validation Rule |
| :--- | :--- | :--- |
| `protocol_version` | `str` (`"1.0"`) | Major version must match `1`; mismatch raises `ProtocolVersionError`. |
| `message_id` | `str` (`[A-Za-z0-9._:-]{1,64}`) | Unique per message; tracked inside replay cache. |
| `correlation_id` | `str` (`[A-Za-z0-9._:-]{1,64}`) | Propagated cleanly for distributed T11/T12 traceability. |
| `message_type` | `MessageType` enum | Gate 3 session/control types: `HELLO`, `HELLO_ACK`, `HEARTBEAT`, `HEARTBEAT_ACK`, `PING`, `PONG`, `CAPABILITY_ADVERTISE`, `ERROR_NOTICE`, `REVOCATION_NOTICE`, `CLOSE_NOTIFY`. |
| `sender_node_id` | Canonical UUIDv4 | Must match mTLS-authenticated peer certificate `node_id`. |
| `recipient_node_id` | Canonical UUIDv4 | Must match local receiver `node_id`. |
| `timestamp_utc` | ISO-8601 UTC | Explicit timezone required; rejected if `> now + 30s`. |
| `expires_at_utc` | ISO-8601 UTC | Strictly `> timestamp_utc`; rejected if `now > expires_at + 30s`. |
| `nonce` | Hex `24..64` chars | Cryptographic nonce; per-peer uniqueness enforced by `BoundedReplayProtector`. |
| `sequence_no` | `int >= 1` | Strictly monotonic per authenticated session (`sequence_no > last_seq`). |
| `payload` | JSON object (`dict`) | Bounded depth `<= 6`, keys `<= 64`, strings `<= 4096`, list items `<= 128`; extra top-level envelope keys rejected. |

---

## 3. Payload Content & Replay Hardening

- **No Executable Code:** Rejects dangerous payload keys (`shell_command`, `raw_command`, `powershell_script`, `python_code`, `eval_code`, `exec_code`, `arbitrary_script`, `os_command`) and code patterns (`powershell -enc`, `eval(`, `exec(`, `__import__(`, `subprocess.*`, `os.system(`).
- **Zero Secret Transmission:** Payload strings scanned with T11 `detect_secret_in_text`.
- **Bounded Replay Protection (`BoundedReplayProtector`):** LRU-bounded (`max_entries_per_peer=4096`, `max_peers=64`) preventing unbounded heap growth while catching duplicate nonces, replayed `message_id`s, and sequence rollbacks.
