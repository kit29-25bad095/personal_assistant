# Phase T15 Gate 7: Selective Distributed State & Memory Synchronization

## 1. Architecture Summary & Security Boundaries

Gate 7 adds secure, opt-in, default-deny incremental synchronization between the authoritative J.A.R.V.I.S. Hub and explicitly trusted worker nodes over Gate 3 mutual TLS 1.3 (`JARVIS-DIST/1.0`) and Gate 5 cryptographic authorization (`HubDistributedAuthorizationService` + `WorkerSecurityBoundary`).

### Core Guarantees
- **Disabled by Default & Default-Deny:** Both `RemoteSyncConfig.enabled` (`JarvisConfig.distributed_sync_enabled`) and `SyncPolicyEngine` default to `False` / `DENY`.
- **Selective Categories Only (`SyncRecordCategory`):**
  - `APPROVED_PREFERENCES`
  - `APPROVED_CONFIGURATION`
  - `REMINDER_METADATA`
  - `TASK_METADATA`
  - `APPROVED_MEMORY`
  - `SYNC_METADATA`
- **Strictly Excluded Data (Zero Full-DB Sync):**
  - Conversation histories, `MemoryCategory.RESTRICTED`, `MemoryCategory.TEMPORARY`, unconfirmed memories (`ConfirmationStatus != CONFIRMED`), `PrivacyClassification.SENSITIVE_RESTRICTED`, records tagged `local_only`/`private`/`no_sync`, credentials, API keys, passwords, private cryptographic keys, authentication tokens, raw filesystem contents, and prompt-injection payloads.
- **Hub Authority & Worker Enforcement:**
  - The Hub owns `SyncPolicyEngine` (workers cannot grant themselves sync permissions), issues Gate 5 node/batch-bound `DistributedApprovalToken`s, tracks per-device incremental `SyncCursor`s, and revokes sync access immediately.
  - Workers independently verify Hub identity, `EmergencyStop == CLEAR`, active `WorkerLease`, `DistributedApprovalToken` signature & `args_digest`, record content digests, local privacy rules (`MemoryPolicy` + `detect_secret_in_text`), and deterministic conflict checks before storing anything locally.

## 2. Package Modules (`jarvis/distributed/sync/`)

- `sync_models.py`: Typed models (`SyncRecord`, `SyncRecordCategory`, `SyncOperation`, `SyncEnvelope`, `SyncVersion`, `SyncCursor`, `SyncAcknowledgement`, `SyncConflict`, `SyncPolicy`, `SyncResult`, `SyncDeviceStatus`, `SyncConfig`, conflict enums).
- `sync_policy.py`: Centralized default-deny `SyncPolicyEngine` with per-device permissions, category allowlists, explicit record/tag exclusions, revocation, policy versioning, and audit logging.
- `sync_security.py`: `SyncSecurityValidator` enforcing all 13 mandatory Gate 7 checks (protocol version, Hub identity, `DeviceRegistry` trust, target node ID, policy allow, record eligibility, category, schema version, SHA-256 `content_digest`, bounded batch/payload limits, replay `batch_id` rejection, `EmergencyStop`, `WorkerLease`, plus Gate 5 `DistributedApprovalToken`) and T9 `MemoryPolicy` privacy bridge.
- `sync_conflict_resolver.py`: Deterministic conflict detector comparing monotonic `(version, base_version, source_device_id, content_digest, local_dirty, deleted)` — preserves conflicting Hub/Worker versions in SQLite (`PENDING_USER_REVIEW`) rather than relying on device clocks or silently overwriting user data.
- `sync_repository.py`: Transactional SQLite `v8` persistence (`distributed_sync_policy`, `distributed_sync_records`, `distributed_sync_cursors`, `distributed_sync_acknowledgements`, `distributed_sync_conflicts`, `distributed_sync_history`).
- `sync_engine.py`: Hub & Worker incremental synchronization orchestrator supporting bounded batches, monotonic `change_seq` cursors, idempotent `SYNC_ACK` advancement, bounded exponential backoff + jitter retries, `EmergencyStop` preemption, startup recovery, and real `MtlsTransportServer` / `connect_mtls_client` wire handlers.
