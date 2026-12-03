# Phase T15.2 — Device Identity & Credential Storage Contract

**Date:** 2026-12-03  
**Module Package:** `jarvis/distributed/identity/` & [jarvis/integrations/credential_store.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/integrations/credential_store.py)

---

## 1. Device Identity Model

Implemented across [models.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/distributed/identity/models.py) and [lifecycle.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/distributed/identity/lifecycle.py):

- **Cryptographic Identifier (`generate_device_uuid`):** Uses 16 bytes from `os.urandom` formatted strictly as RFC 4122 lowercase UUID version 4 (`is_valid_device_uuid`). Explicitly treated as a non-secret identity label — **never** as an authentication credential.
- **Role & Lifecycle Enums:** `NodeRole` (`hub`, `worker`), `DeviceRegistrationState` (`UNREGISTERED`, `PENDING`, `REGISTERED`, `REMOVED`), `DeviceTrustState` (`UNTRUSTED`, `PAIRING_PENDING`, `TRUSTED`, `DEGRADED`, `INCOMPATIBLE`, `REVOKED`), and `DeviceConnectionState` (`ONLINE`, `DEGRADED`, `OFFLINE`, `UNTRUSTED`, `REVOKED`, `INCOMPATIBLE`).
- **Bounded Metadata (`DeviceMetadata`):** Enforces character caps (`display_name <= 64`, `hostname <= 128`, `platform <= 64`, `region_tags <= 8`, `custom_labels <= 16`, serialized JSON `<= 4096` bytes), rejects ASCII control chars, and scans values via T11 `detect_secret_in_text`.
- **Capabilities (`DeviceCapability`):** Enforces regex `[a-z][a-z0-9_.-]{1,63}`, max `64` entries/device, `risk_tier in {READ_ONLY, LOW, MEDIUM, HIGH, CRITICAL}`, `platform_constraints <= 1024` bytes, and permanently forbids arbitrary shell/script capability names (`FORBIDDEN_REMOTE_CAPABILITY_NAMES`: `shell`, `cmd`, `powershell`, `pwsh`, `bash`, `sh`, `zsh`, `arbitrary_exec`, `exec`, `eval`, `exec_script`, `run_script`, `run_command`, `raw_filesystem`, `unrestricted_shell`, `system_exec`).
- **Compatibility (`DeviceCompatibility`):** Tracks `protocol_version`, `[min_protocol_version, max_protocol_version]`, `app_version`, and `schema_version`, verifying major-version and range compatibility cleanly.
- **Revocation Metadata (`DeviceRevocationInfo`):** Preserves `revoked`, `revoked_at`, `revoked_by`, and redacted `reason`.

---

## 2. Fail-Closed Credential Storage Contract (For Gate 3)

Gate 2 extended [credential_store.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/integrations/credential_store.py) with `DistributedCredentialStore` and `DistributedCredentialRef` rather than duplicating credential storage:

- **Shared `CredentialBackend` Abstraction:** Reuses `WindowsCredentialManagerBackend` (Win32 `advapi32.dll` `CredWriteW`/`CredReadW`/`CredDeleteW`) by default on Windows.
- **Unique Scoped Targets:** Strictly formatted as `JARVIS_DISTRIBUTED:{hub_id}:{node_id}:{secret_kind}` (`hub_id`/`node_id` validated against `[A-Za-z0-9._-]{1,64}`, zero `..` traversal).
- **Allowed Secret Kinds (`SUPPORTED_SECRET_KINDS`):** `device_private_key`, `mtls_client_key`, `hub_ca_key`, `session_hmac_key`, `pairing_secret`, `node_auth_token`.
- **Fail-Closed & No Plaintext Fallback:** Every operation calls `require_available()`. If the OS backend is unavailable (`UnavailableCredentialBackend`), `CredentialStoreUnavailableError` is raised with zero plaintext disk or SQLite fallback.
- **Zero Secret Leakage:** Logs, `DistributedCredentialRef.__repr__()`, `to_dict()`, SQLite `node_credentials_metadata`, and exceptions never emit raw secret material; `SENSITIVE_KEY_WORDS` includes `private_key`, `passphrase`, `client_key`, `signing_key`, and `hmac_key`.

---

## 3. Windows-Specific Validation Status & Limitations

- Automated tests exercised `DistributedCredentialStore` with an in-memory mock (`_MockWindowsCredentialBackend`) and `UnavailableCredentialBackend` + `EphemeralTestCredentialBackend` to keep host Windows Credential Manager state clean during CI runs.
- `WindowsCredentialManagerBackend` instantiation on Windows was verified (`isinstance(store.backend, WindowsCredentialManagerBackend)`), while live `CredWriteW` / `CredReadW` / `CredDeleteW` roundtrips for `JARVIS_DISTRIBUTED:*` entries remain deferred to Gate 3 TLS key provisioning / manual Windows smoke validation.
