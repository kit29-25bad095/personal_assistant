# Phase T15.2 — Persistent DeviceRegistry Design & APIs

**Date:** 2026-12-03  
**Module:** [registry.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/distributed/registry.py)

---

## 1. Purpose & Lifecycle Controls

`DeviceRegistry` provides thread-safe (`threading.RLock` + `DatabaseManager._lock`), transactional (`BEGIN IMMEDIATE`) persistence for distributed node identities without opening any network listeners in Gate 2:

- Wired into [assistant.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/core/assistant.py) (`JarvisAssistant.device_registry`), reusing `DatabaseManager` and `CentralAuthorizationService.repository` (`SecurityRepository`).
- Preserves 100% offline local functionality when `0` worker devices are registered.

---

## 2. Operations & Enforced Guarantees

| Method | Behavior & Fail-Closed Guard |
| :--- | :--- |
| `register_device(identity)` | Validates UUIDv4, metadata bounds, compatibility, and capabilities; rejects pre-revoked, duplicate IDs (`DuplicateDeviceError`), revoked ID re-use (`DeviceRevokedError`), capacity overflow (`max_registered_devices=16`), and initial `TRUSTED` state (`ALLOWED_INITIAL_TRUST_STATES = {UNTRUSTED, PAIRING_PENDING}`). |
| `get_device(node_id)` | Validates UUIDv4 syntax and reconstructs `DeviceIdentity` + `DeviceCapability` list cleanly. |
| `list_devices(role, trust_state, include_revoked)` | Filtered, parameterized SQLite lookup preserving registration order. |
| `update_metadata(node_id, metadata)` | Rejects missing/revoked devices; updates validated metadata without ever modifying `trust_state`. |
| `update_capabilities(node_id, capabilities)` | Rejects missing/revoked devices; atomically replaces `node_capabilities` and `capabilities_hash` without modifying `trust_state`. |
| `update_trust_status(node_id, target)` | Enforces `ALLOWED_TRUST_TRANSITIONS`; promoting to `TRUSTED` requires `approved_by_workflow=True`, non-empty `approval_ref`, non-worker actor, and non-triggered `EmergencyStop`. |
| `mark_disconnected(node_id)` | Marks active device `OFFLINE` while retaining `REVOKED` status for revoked devices. |
| `revoke_device(node_id)` | Sets `trust_state=REVOKED`, `connection_state=REVOKED`, records timestamp/actor/reason, marks `node_credentials_metadata.revoked=1`, and scrubs secrets if `DistributedCredentialStore` is supplied. |
| `remove_device(node_id)` | Deletes node (`ON DELETE CASCADE` clears `node_capabilities` and `node_credentials_metadata`), optionally purges secrets, while retaining immutable entries in `security_audit_chain`. |
| `verify_registration(node_id, require_trusted)` | Fail-closed boolean + reason check rejecting malformed, missing, unregistered, revoked, incompatible, or untrusted (when required) nodes. |
| `record_credential_metadata` / `list_credential_metadata` | Persists secret-free `JARVIS_DISTRIBUTED:...` target metadata for Gate 3 handoff; rejects revoked nodes. |
