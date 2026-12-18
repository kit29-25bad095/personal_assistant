# Phase T15.3 — Test & Verification Report

**Date:** 2026-12-18  
**Pre-Edit Baseline (`4d7a894`):** `326` tests in `158.344s` -> `OK`, `BASELINE_EXIT_CODE=0`  
**Gate 3 Final Regression:** **`334` tests in `165.908s` -> `OK`**, **`FINAL_SUITE_EXIT_CODE=0`** (`0` failures, `0` errors, `0` skipped)

---

## 1. Automated Verification Commands

| Check | Command | Observed Result | Exit Code |
| :--- | :--- | :--- | :---: |
| **Baseline Suite** | `.\.venv\Scripts\python.exe -X faulthandler -m unittest discover tests` | `326` passed in `158.344s` (`OK`) | `0` |
| **Gate 3 Suite** | `.\.venv\Scripts\python.exe -m unittest tests/test_distributed_gate3.py -v` | `8` test methods (`38` test items) passed in `5.303s` (`OK`) | `0` |
| **Compile Check** | `.\.venv\Scripts\python.exe -m compileall -q jarvis tests` | Clean syntax & bytecode compilation | `0` |
| **Dependency Audit** | `.\.venv\Scripts\python.exe -m pip_audit` | `No known vulnerabilities found` (after transitive `filelock` upgrade `4.2.4 -> 4.6.2`) | `0` |
| **Full T0–T15 Regression** | `.\.venv\Scripts\python.exe -X faulthandler -m unittest discover tests` | `334` passed in `165.908s` (`OK`) | `0` |

---

## 2. Gate 3 Test Coverage (`tests/test_distributed_gate3.py`)

All 38 required scenarios executed deterministically on Windows 11 loopback (`127.0.0.1`) with zero external network dependencies:
- **CA & Certificates (`#1`–`#7`, `#14`, `#16`, `#37`, `#38`):** Ed25519 Hub CA generation & self-sig validation, leaf rejection (`ca=False`), expired CA/device rejection, pre-issuance `DeviceRegistry.verify_registration(require_trusted=True)` enforcement, private-key non-disclosure across RAM `repr`, logs, SQLite & cert files, unavailable backend fail-closed check, certificate renewal superseding old fingerprints, CA rotation overlap planning, and `SessionMessageAuthenticator` key rotation.
- **Wire Protocol & Replay (`#18`–`#29`):** 4-byte framing, partial/chunked frame reassembly and truncated frame `FramingError`, oversized header rejection before body read (`OversizedFrameError`), malformed JSON / missing fields / extra fields, incompatible version (`ProtocolVersionError`), expired timestamp rejection, replay nonce & duplicate `message_id` rejection, monotonic `sequence_no` enforcement, recipient/sender mismatch checks, deep nesting & forbidden payload key/code rejection (`shell_command`, `powershell -enc`, `eval(...)`).
- **Mutual TLS 1.3 & Revocation (`#8`–`#13`, `#15`, `#17`, `#30`–`#36`):** TLS 1.3 exclusivity (`TLSv1.3`), listener default-disabled and `0.0.0.0`/public/unapproved-LAN guards, mTLS 1.3 handshake (`PING`/`PONG` + `HEARTBEAT`/`HEARTBEAT_ACK`), unknown CA rejection, missing client cert rejection, invalid server ID rejection, revoked node reconnection rejection, both active (`enforce_revocation_for_node`) and passive live-session revocation blocking post-revocation frames, handshake timeout on silent socket blackhole, concurrency limit (`max_concurrent_connections=1`) and queue exhaustion (`TransportQueueFullError`), concurrent worker threads, offline zero-socket `JarvisAssistant` continuity, and SHA-256 `verify_audit_chain() == True`.

---

## 3. Observed Windows Loopback Micro-Benchmarks

Measured with in-memory Ed25519 keys on Windows 11:
- **Hub CA Initialization:** `4.31 ms`
- **Average Device Cert Issuance (+ SQLite `node_credentials_metadata` write):** `31.77 ms`
- **mTLS 1.3 Loopback Mutual Handshake (`Ed25519` + `TLS_AES_256_GCM_SHA384`):** `41.32 ms`
- **Framed `PING`/`PONG` Loopback RTT (25-message average):** `79.86 ms`
