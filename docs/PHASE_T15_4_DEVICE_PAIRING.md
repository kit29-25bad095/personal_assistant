# Phase T15.4 — Device Pairing & Controlled Discovery Architecture

**Date:** 2026-12-18  
**Prior Baseline:** Commit `c0c7939` (`main`), SQLite `v4` -> `v5`  
**Modules Added:** `jarvis/distributed/pairing/` (`models.py`, `pairing_service.py`, `discovery.py`, `__init__.py`), UI tab in [security_panel.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/ui/security_panel.py), SQLite `v5` in [database.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/memory/database.py).

---

## 1. End-to-End Pairing Workflow

```
Candidate Device                             Hub PairingService                      Hub Owner (Security Center UI)
       |                                             |                                             |
       |                                             |<-- 1. create_pairing_invitation() ----------|
       |                                             |    (Generates >=144-bit one-time code,      |
       |                                             |     stores salted SHA-256 hash; CREATED)    |
       |<========== 2. Out-of-band pairing code + session_id transfer ==============================|
       |                                             |                                             |
       |-- 3. request_challenge(identity + code) --->|                                             |
       |                                             |-- Verifies code (constant time),            |
       |                                             |   checks not revoked, binds Ed25519 pubkey, |
       |                                             |   issues 256-bit CSPRNG challenge + 6-digit |
       |                                             |   SAS; state -> CHALLENGE_ISSUED            |
       |<-- 4. challenge + sas_verification_code ----|                                             |
       |                                             |                                             |
       |-- 5. submit_challenge_response(Ed25519) --->|                                             |
       |                                             |-- Verifies canonical transcript sig,        |
       |                                             |   consumes single-use challenge,            |
       |                                             |   RESPONSE_VERIFIED -> AWAITING_APPROVAL    |
       |                                             |   (Candidate remains UNTRUSTED!)            |
       |                                             |--- 6. Pending inspection card + SAS ------->|
       |                                             |                                             |
       |                                             |<-- 7. Explicit Approve / Reject / Cancel ---|
       |                                             |-- Checks EmergencyStop & T11 Auth,          |
       |                                             |   transitions DeviceRegistry -> TRUSTED,    |
       |                                             |   issues Ed25519 X.509 mTLS cert (CA)       |
```

---

## 2. Database Migration (`v4 -> v5`)

Added `pairing_sessions` in [database.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/memory/database.py) (`SCHEMA_VERSION = 5`, `DB_SCHEMA_VERSION = 5`):
- Automatic pre-upgrade online backup (`backups/pre_migrate_v4_to_v5.db`) created before `BEGIN IMMEDIATE`.
- Stores strictly hashed/public metadata: salted `bootstrap_code_hash`, `challenge_hash`, base64 Ed25519 public key + SHA-256 fingerprint, `sas_verification_code`, `requested_role IN ('worker')`, `CHECK` constraints across all 9 states (`CREATED`, `CHALLENGE_ISSUED`, `RESPONSE_VERIFIED`, `AWAITING_APPROVAL`, `APPROVED`, `REJECTED`, `EXPIRED`, `CANCELLED`, `FAILED`), `attempt_count` bounds, and indexed cleanup preserving at most `200` terminal sessions.
- Candidate entries do **not** occupy `distributed_nodes` (`max_registered_devices=16`) slots until explicit Hub owner approval, preventing unauthenticated spam from exhausting registry capacity.

---

## 3. Lifecycle & Security Center UI Integration

- `JarvisAssistant.pairing_service` and `JarvisAssistant.discovery_service` remain `None`/disabled by default; offline zero-worker startup is preserved 100%.
- `JarvisAssistant.stop()` calls `discovery_service.stop()` and `pairing_service.stop()` to cancel in-flight invitations and close UDP sockets cleanly.
- [security_panel.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/ui/security_panel.py) adds `"Device Pairing & Trust"` inside `SecurityCenterDialog`, displaying device name, candidate UUID, public-key fingerprint prefix, 6-digit SAS code, requested role & capabilities, expiry, and `AWAITING_APPROVAL` status with explicit confirmation prompts before `approve_pairing(...)`.

---

## 4. Controlled Discovery Limitations

- [discovery.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/distributed/pairing/discovery.py) (`ControlledDiscoveryService`) is disabled by default (`enabled=False`), restricts binds to loopback (`127.0.0.1`) or explicitly authorized private LAN interfaces (`0.0.0.0`/`::`/public IPs rejected), caps advertisements at `<= 2048` bytes, rate-limits per source IP, and forces every discovered record to `DeviceTrustState.UNTRUSTED`.
- Physical cross-device Wi-Fi/LAN discovery across two separate Windows hosts remains deferred (`NOT TESTED`); automated validation covered loopback UDP ingest, malformed drops, rate limits, and timeouts.
