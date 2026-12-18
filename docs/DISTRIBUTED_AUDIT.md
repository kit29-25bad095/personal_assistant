# Distributed Security Audit & Tamper-Evidence (`DistributedAuditRepository`)

## 1. Dual Audit Architecture

Implemented in `jarvis/distributed/security/audit_repository.py`, `DistributedAuditRepository` provides:

1. **Primary Distributed Hash Chain (`distributed_audit_chain`):**
   - Sequential SQLite ledger (`seq INTEGER PRIMARY KEY AUTOINCREMENT`) where each record links to the prior record via `prev_hash` (`GENESIS_DIST_AUDIT_HASH = "0" * 64` for row 1) and computes SHA-256 `entry_hash` over:
     `event_id | timestamp_utc | hub_id | node_id | operation_id | event_type | decision | reason_code | details | correlation_id | prev_hash`.
   - `verify_audit_chain()` recomputes every row's hash and linkage from `seq = 1` to tip, returning `(False, reason)` on any missing sequence gap, broken `prev_hash` link, or modified field.
   - Surface check integrated into `collect_system_diagnostics()` (`distributed_audit_chain_intact`).
2. **T11 Unified Audit Mirroring (`security_audit_chain`):**
   - Every distributed event optionally mirrors (`mirror_to_t11=True`, default) into T11 `SecurityRepository.append_audit(...)` with `integration="distributed:<node_id>"` so local + distributed security telemetry appear together in the unified audit log and Security Center UI.

## 2. Recorded Event Types

- `auth.allowed` / `auth.denied` / `auth.approval_required`
- `token.issued` / `token.consumed` / `token.revoked` / `token.validation_failed`
- `worker.lease_issued` / `worker.lease_expired` / `worker.validation_failed` / `worker.authorization_revoked`
- `emergency_stop.activated` / `emergency_stop.delivered` / `emergency_stop.delivery_failed` / `emergency_stop.acknowledged` / `emergency_stop.recovery_authorized`

## 3. Secret Scrubbing & Documented Limitation

- All `details` and `reason_code` fields pass through `jarvis.security.secret_detection.redact_text()` before database insertion or T11 mirroring, preventing private keys, Bearer tokens, API keys, or credentials from entering audit rows.
- **Explicit Limitation:** A local SQLite SHA-256 hash chain provides strong tamper-evidence against accidental corruption or partial row edits, **not** cryptographic non-repudiation against an OS administrator who has full local write access to rewrite both the SQLite file and recompute the entire chain offline.
