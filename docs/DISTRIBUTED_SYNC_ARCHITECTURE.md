# Distributed Selective Synchronization Architecture

## 1. Hub vs. Worker Responsibilities

- **Hub (`HubSyncEngine` + `SyncPolicyEngine`):**
  - Owns `distributed_sync_policy`, default-deny rules, per-device category permissions, and explicit exclusions.
  - Publishes strictly validated `SyncRecord`s with monotonic `change_seq` integers and SHA-256 `content_digest`s.
  - Binds each `SyncEnvelope` batch into a single-use Gate 5 `DistributedApprovalToken` via `HubDistributedAuthorizationService`.
  - Maintains per-device, per-category `SyncCursor`s (`distributed_sync_cursors`) that advance **only** upon receiving a verified `SyncAcknowledgement`.
- **Worker (`WorkerSyncApplier` + `SyncSecurityValidator` + `SyncConflictResolver`):**
  - Independently validates every incoming batch through all 13 security/policy/Gate 5 checks before touching local storage.
  - Enforces local privacy & classification guards (`validate_record_privacy_and_eligibility`).
  - Resolves updates deterministically against local records, preserving conflicting versions for user review cleanly.
  - Persists idempotent `SyncAcknowledgement`s (`distributed_sync_acknowledgements`).

## 2. Wire Protocol (`JARVIS-DIST/1.0`)

Added `MessageType` values inside `jarvis/distributed/transport/protocol.py`:
- `SYNC_REQUEST`, `SYNC_BATCH`, `SYNC_ACK`, `SYNC_CONFLICT`, `SYNC_STATUS_QUERY`, `SYNC_STATUS_RESPONSE`, `SYNC_POLICY_UPDATE`.

## 3. SQLite Schema `v7 -> v8`

Added transactionally in `DatabaseManager._apply_v8_migration_unlocked()` with automatic `pre_migrate_v*_to_v8.db` backups:
- `distributed_sync_policy`
- `distributed_sync_records`
- `distributed_sync_cursors`
- `distributed_sync_acknowledgements`
- `distributed_sync_conflicts`
- `distributed_sync_history`
