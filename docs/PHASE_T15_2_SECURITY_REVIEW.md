# Phase T15.2 — Distributed Identity & Registry Security Review

**Date:** 2026-12-03  
**Scope:** Gate 2 Security Controls, Threat Mitigations & T11 Integration

---

## 1. Enforced Security Properties

| Control | Implementation Verification |
| :--- | :--- |
| **Fail-Closed Identity Validation** | Invalid UUIDs (non-UUIDv4, strings, empty), ASCII control chars, invalid protocol ranges, and secret patterns detected inside metadata (`display_name`, `custom_labels`, constraints) are rejected immediately via `InvalidDeviceIdentityError`. |
| **Zero Automatic Trust** | `create_device_identity` and `DeviceRegistry.register_device` strictly allow only `UNTRUSTED` or `PAIRING_PENDING` initial trust states. Metadata and capability updates never escalate `trust_state`. |
| **Authorized Trust Transition Gate** | Promoting a node to `TRUSTED` requires a valid `PAIRING_PENDING -> TRUSTED` or `DEGRADED -> TRUSTED` edge, `approved_by_workflow=True`, a non-empty `approval_ref`, a non-worker actor, and checks T11 `EmergencyStop` state (`is_triggered == False`). |
| **Revocation Permanence** | `revoke_device` permanently sets `REVOKED` state, invalidates credential metadata, optionally clears secrets in `DistributedCredentialStore`, blocks re-registration/updates/promotion, and fails `verify_registration`. |
| **No Arbitrary Shell Capabilities** | `validate_capabilities` tokenizes capability names on `[._-]+` and permanently rejects `shell`, `cmd`, `powershell`, `pwsh`, `bash`, `sh`, `exec`, `eval`, `run_script`, `run_command`, `raw_filesystem`, and related tokens. |
| **No Plaintext Key Fallback** | `DistributedCredentialStore.require_available()` raises `CredentialStoreUnavailableError` if no secure backend is active; private keys never touch SQLite (`node_credentials_metadata` holds target pointers & public fingerprints only) or JSON configs. |
| **SQL Injection & Race Resistance** | All SQL statements in `DeviceRegistry` and `DatabaseManager` use `?` parameterized bindings under thread locks + SQLite `BEGIN IMMEDIATE` serialization (`DuplicateDeviceError` on concurrent race). |
| **Unified T11 Audit Chain** | All registrations, denied trust escalations, metadata/capability updates, disconnects, revocations, and removals write redacted events to T11's SHA-256 hash-chained `security_audit_chain` (`SecurityRepository.verify_audit_chain() == True`), retaining history even after `remove_device`. |

---

## 2. Residual Gate 2 Limitations (Explicit)

1. Cryptographic device authentication (mTLS 1.3 X.509 device keys, signed frames, replay nonce caches, and interactive Hub pairing challenges) is intentionally deferred to **Gates 3–4**; Gate 2 establishes the trusted identity registry and OS credential contract without network transport.
2. Live Win32 Windows Credential Manager `CredWriteW`/`CredReadW` calls were mocked in automated tests (`_MockWindowsCredentialBackend`) to avoid mutating the user's host Windows credential vault during CI runs.
