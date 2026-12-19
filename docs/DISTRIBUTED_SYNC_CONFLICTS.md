# Deterministic Conflict Detection & Incremental Recovery

## 1. Version-Driven Conflict Resolution (`SyncConflictResolver`)

Gate 7 never overwrites user data silently and never determines winners using unreliable wall-clock timestamps.

Outcomes for `(local_record, incoming, local_dirty)`:
- `APPLY_INSERT`: New record ID inserted cleanly.
- `DUPLICATE_NOOP`: Same `version` and identical SHA-256 `content_digest` ignored safely.
- `REJECT_STALE`: Strictly older incoming `version < local.version` with clean local state ignored safely.
- `CONFLICT_PRESERVED` (`PENDING_USER_REVIEW`): Triggered on concurrent same-version divergence (`version == local.version` with differing `content_digest`), out-of-order incoming against dirty local edits, or higher incoming version with `base_version < local.version` while `local_dirty=True`. Preserves BOTH `local_record` and `remote_record` inside SQLite `distributed_sync_conflicts` for explicit review (`resolve_conflict`) in the Security Center UI.
- `HUB_AUTHORITATIVE`: Permitted deterministically ONLY for non-user metadata (`SYNC_METADATA`, `APPROVED_CONFIGURATION`) when configured explicitly.

## 2. Incremental Cursors & Recovery

- `distributed_sync_cursors` tracks `(role, peer_device_id, category) -> last_acked_seq`.
- Transient transport failures use bounded exponential backoff + jitter (`max_retries`), halting immediately if `EmergencyStop` triggers.
- Cursors advance **strictly** upon valid `SyncAcknowledgement`; failed or crashed `SYNCING` transfers revert to `INTERRUPTED` on startup (`recover_on_startup()`) cleanly.
