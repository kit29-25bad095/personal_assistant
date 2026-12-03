# Phase T14 — Upgrade, Versioning & Rollback Procedure

## 1. Versioning Scheme

- **Format:** Semantic Versioning `MAJOR.MINOR.PATCH` defined canonically in [jarvis/__version__.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/__version__.py) (`__version__ = "1.0.0"`, `DB_SCHEMA_VERSION = 3`) and [pyproject.toml](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/pyproject.toml).
- **Build Provenance:** `--version` emits app name, version, channel, SQLite schema version, Git short SHA (or `"packaged"`), frozen flag, Python version check, and platform.
- **No Unverified Auto-Updater:** Per Phase T14 security policy, no silent background binary auto-downloader is installed; upgrades are explicit and user-controlled.

## 2. Safe Manual Upgrade Procedure

1. Close running J.A.R.V.I.S. windows cleanly.
2. Back up live database & verify checksum:
   ```powershell
   .\.venv\Scripts\python.exe main.py --backup-db
   ```
3. Update repository / replace application directory binaries (`Program Files\PersonalJARVIS`), keeping `%LOCALAPPDATA%\PersonalJARVIS` untouched.
4. Validate configuration & schema migration:
   ```powershell
   .\.venv\Scripts\python.exe main.py --validate-config
   .\.venv\Scripts\python.exe main.py --check
   ```
5. `DatabaseManager` automatically creates `backups/pre_migrate_v{old}_to_v{new}.db` before executing ordered transactional SQLite migrations.

## 3. Rollback Procedure

1. Close application cleanly.
2. Restore previous application binaries / checkout previous Git tag/commit.
3. If the new release upgraded the SQLite schema version cleanly beyond what the older binary supports (`IncompatibleSchemaError`), restore the pre-upgrade snapshot via `pre_migrate_v*_to_v*.db` (validated first with `PRAGMA integrity_check`) so data from before the upgrade opens cleanly.
4. Run `main.py --check` to confirm database, services, and `AuditChain=INTACT`.
