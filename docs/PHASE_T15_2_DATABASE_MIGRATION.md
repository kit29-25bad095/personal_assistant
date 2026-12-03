# Phase T15.2 — SQLite v3 -> v4 Migration Report

**Date:** 2026-12-03  
**Modules Modified:** [database.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/memory/database.py), [__version__.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/__version__.py) (`SCHEMA_VERSION = 4`, `DB_SCHEMA_VERSION = 4`)

---

## 1. Gate 2 Schema Scope (Non-Duplicative Design)

In accordance with Gate 2 scope rules, ONLY tables strictly needed for device identity, registration, capabilities, credential target metadata, and compatibility were created in `v4`. Auditing reuses T11's existing tamper-evident `security_audit_chain` (`SecurityRepository`), and speculative Gate 4–8 tables (`pairing_sessions`, `remote_assignments`, `memory_sync_policies`, etc.) were intentionally omitted:

1. **`distributed_nodes`:** Primary key `node_id`, device metadata fields, protocol compatibility (`protocol_version`, `min_protocol_version`, `max_protocol_version`, `app_version`, `schema_version`), constrained lifecycle states (`registration_state`, `trust_state`, `connection_state`), `capabilities_hash`, bounded `metadata_json`, and revocation metadata. Indexed via `idx_dist_nodes_trust` and `idx_dist_nodes_role`.
2. **`node_capabilities`:** Foreign-keyed (`REFERENCES distributed_nodes(node_id) ON DELETE CASCADE`), `UNIQUE(node_id, capability_name)`, constrained `risk_tier`, `requires_local_approval` (`0`/`1`), constraints JSON, and indexes (`idx_node_caps_node`, `idx_node_caps_name`).
3. **`node_credentials_metadata`:** Foreign-keyed (`REFERENCES distributed_nodes(node_id) ON DELETE CASCADE`), unique `credential_target` (`JARVIS_DISTRIBUTED:...`), `backend_name`, `fingerprint_sha256`, expiry, and revocation flag — **strictly metadata, zero private keys**. Indexed via `idx_node_creds_node`.

---

## 2. Transactional Atomicity & Backup Fix

During Gate 2 implementation, fault-injection testing (`test_19_migration_rollback_on_failure`) uncovered a critical SQLite transaction subtlety in `DatabaseManager.init_schema()`:
- Python `sqlite3` with default `isolation_level=""` does **not** begin an implicit transaction for DDL (`CREATE TABLE`) after `conn.executescript(...)` commits, meaning partial DDL executed before a mid-migration failure could leak partial tables.
- **Fix Applied:** Pre-migration online backup (`backups/pre_migrate_v{current}_to_v{target}.db`) now executes cleanly BEFORE opening an explicit `conn.execute("BEGIN IMMEDIATE")` transaction wrapping `_run_migrations_unlocked(...)`, with `conn.commit()` on success and `conn.rollback()` on any exception.
- Verified atomicity: injected mid-v4 errors roll back both `CREATE TABLE distributed_nodes` and `schema_meta`, leaving `version == 3`, zero partial v4 tables, and 100% preserved `v3` user data (`notes`, `reminders`, `conversations`, `settings`, `audit_log`).
- Re-opening an already-`v4` database is idempotent and skips unnecessary write transactions.
- Opening a `v99` database raises `IncompatibleSchemaError` fail-closed.
