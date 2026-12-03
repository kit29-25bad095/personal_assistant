# Phase T14.1 — Clean Installation, Upgrade & Rollback Validation

**Executed Test Suite:** [tests/production/test_packaged_executable.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/tests/production/test_packaged_executable.py)  
**Result:** `Ran 2 tests in 20.797s -> OK`  

---

## 1. Isolated Clean Windows Installation Verified

- Copied `dist\PersonalJARVIS\` into a separate temporary installation directory containing spaces: `<tmp>\Program Install Dir\PersonalJARVIS\`.
- Configured isolated Windows profile path containing spaces and Tamil Unicode characters: `LOCALAPPDATA=<tmp>\Maya தமிழ் UserProfile`, clearing dev workspace environment overrides and running from unrelated `<tmp>` working directory.
- Verified real compiled `PersonalJARVIS.exe`:
  - `--export-diagnostics`: exited `0`, confirmed `frozen_build: true`, `environment: "production"`, `lifecycle_state: "READY"`.
  - `--backup-db`: exited `0`, created online backup + `.meta.json` SHA-256 sidecar inside `%LOCALAPPDATA%\PersonalJARVIS\backups\`.
  - `--query "take a note titled PackagedNote: persistent check"`: exited `0`, initialized `jarvis.db` and wrote `logs\jarvis.log` inside `%LOCALAPPDATA%\PersonalJARVIS\`, while leaving the installation directory read-only (`data/` absent inside `Program Install Dir`).
  - `--gui` (`QT_QPA_PLATFORM=offscreen`): booted Qt PySide6 application cleanly and remained alive past 4s until terminated cleanly.

## 2. Legacy `v1 -> v3` Frozen Executable Upgrade Verified

- Pre-seeded a legacy `v1` SQLite database (`schema_meta=1`, `LegacyNote`) into an isolated Unicode profile (`Upgrade தமிழ் Profile\PersonalJARVIS\data\jarvis.db`).
- Launched frozen `PersonalJARVIS.exe --validate-config` and `--export-diagnostics`.
- Confirmed:
  - Automatic safety backup `backups/pre_migrate_v1_to_v3.db` created before schema update.
  - Database migrated cleanly to `schema_meta = 3`.
  - Legacy note row (`FrozenLegacyNote`) preserved `1/1`.
- Rollback verification (`DatabaseManager.restore_from()` + `IncompatibleSchemaError` + `pre_migrate_*.db`) remained green across `test_packaging_and_migrations.py` and `test_database_reliability.py`.
