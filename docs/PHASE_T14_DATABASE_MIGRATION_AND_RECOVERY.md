# Phase T14 — Database Migration, Backup & Recovery Runbook

## 1. Versioned Schema Architecture (`jarvis/memory/database.py`)

- **Current Schema Version:** `v3` (`DatabaseManager.SCHEMA_VERSION = 3`).
- **Tables Tracked:** `schema_meta`, `migration_history`, `db_backup_meta`, plus all T0–T11 domain tables (`conversations`, `notes`, `reminders`, `audit_log`, `security_audit_chain`, T6 execution, T7 scheduler, T8 monitoring, T9 FTS5 memory, T10 integrations).
- **Compatibility Guard:** If an older binary opens a database created by a newer schema (`existing_ver > SCHEMA_VERSION`), `DatabaseManager` raises `IncompatibleSchemaError` explicitly before modifying any data.
- **Pre-Upgrade Safety Copy:** When upgrading from `v1`/`v2` -> `v3` on an existing populated DB, `DatabaseManager` automatically takes a hot SQLite online backup into `backups/pre_migrate_v{old}_to_v3.db` before running migrations.

## 2. Operational Backup Procedure

```powershell
.\.venv\Scripts\python.exe main.py --backup-db
```

Produces both:
- `backups/jarvis_v3_cli_<UTC_TIMESTAMP>.db` (consistent WAL-safe online SQLite backup)
- `backups/jarvis_v3_cli_<UTC_TIMESTAMP>.meta.json` (`app_version`, `schema_version`, `sha256`, `size_bytes`)

## 3. Verified Restore Procedure

`DatabaseManager.restore_from(backup_path)` performs strict validation **before** touching live data:
1. Checks source file existence.
2. Runs `PRAGMA integrity_check;` on the backup file directly — aborts cleanly with `sqlite3.DatabaseError` if corrupt.
3. Restores atomically into active DB under thread lock `self._lock`.

CLI restore steps (when app is stopped):
1. Verify backup SHA-256 against `.meta.json`.
2. Back up current `jarvis.db` aside (e.g. `jarvis.db.broken`).
3. Restore verified backup via Python/SQLite backup or clean copy, remove stale `-wal`/`-shm` sidecars if offline, and run `.\.venv\Scripts\python.exe main.py --check`.
