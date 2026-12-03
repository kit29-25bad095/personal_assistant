# Phase T14 — Production Readiness Initial Audit

**Date:** 2026-12-03  
**Audit Baseline Commit:** `62daea8` (`test(reliability): add system stress and recovery validation`)  
**Remote Sync Status:** Clean (`0` ahead / `0` behind `origin/main` at start of T14)  

---

## 1. Initial Test Baseline Verification

- **Command Executed:** `.\.venv\Scripts\python.exe -m unittest discover tests`
- **Observed Count:** **294 tests** (34 test modules across unit, integration E2E, and T13 reliability suites)
- **Duration:** `110.404s`
- **Outcome:** `OK` (`0` failures, `0` errors, `0` skipped)

---

## 2. Production Gap Audit Across T0–T13 Architecture

| Area | Existing Behavior at Audit Start | Production Hardening Required |
| :--- | :--- | :--- |
| **Configuration (`jarvis/config.py`)** | Single flat `JarvisConfig` loaded from CWD `.env`; no `JARVIS_ENV` separation (`dev`/`test`/`prod`); no `validate()` gate refusing unsafe production security settings (`require_confirmation=False`); no redacted config dump helper | Add environment profiles, startup `validate()`, safe URL/range/security checks, `to_redacted_dict()`, and updated `.env.example` |
| **Paths & User Data (`jarvis/config.py`, `main.py`)** | Hardcoded relative `"data/jarvis.db"`, `"data/logs/jarvis.log"`, and `"data/jarvis.instance.lock"` inside CWD (fails or loses data in read-only Program Files / frozen PyInstaller temp dirs) | Introduce `AppPaths` resolving `%LOCALAPPDATA%\PersonalJARVIS\{config,data,logs,backups,tmp,models}` in `production` / frozen builds while keeping dev CWD compatibility |
| **SQLite Migrations (`jarvis/memory/database.py`)** | `SCHEMA_VERSION = 2` with one inline `ALTER TABLE` check; no ordered migration table, no pre-migration automatic backup, and no future-schema incompatibility guard | Upgrade to `SCHEMA_VERSION = 3` (`migration_history` table), transactional ordered migrations, automatic pre-upgrade backup into `backups/`, and strict compatibility check rejecting unknown future schemas |
| **Logging & Redaction (`jarvis/utils/logging_config.py`)** | Unbounded `logging.FileHandler` (no size rotation) and regex filter covering only `msg` (missing `%` formatted args, `ghp_`, `glpat-`, `xox[bp]-`, query params) | Switch to `RotatingFileHandler` (`5 MB x 5`), add correlation ID formatting + redacted args handling + `ghp_`/`glpat-`/credential patterns, and user-initiated diagnostic bundle export |
| **Packaging & Dependencies (`pyproject.toml`, `requirements.txt`)** | `requirements.txt` & `pyproject.toml` omit `pywin32`/`PyYAML` used at runtime while listing un-installed `scipy`/`edge-tts` as mandatory; no PyInstaller spec, release build script, version module, or data-preserving uninstaller | Create `jarvis/__version__.py`, align core vs optional dependencies, add `packaging/jarvis.spec`, `packaging/build_release.ps1`, `packaging/uninstall_preserve_data.ps1`, and `--version`/`--validate-config`/`--backup-db` CLI flags |
| **Windows Session Integration** | No opt-in Windows autostart utility | Add strictly opt-in `jarvis/core/windows_startup.py` for HKCU Run registration with safe permission error handling |
| **Release Tooling Availability** | `PyInstaller` and Windows Authenticode signing certs are not pre-installed in `.venv` | Generate reproducible `packaging/jarvis.spec` + `build_release.ps1`, validate spec syntax/bundle structure in tests, and document PyInstaller/code-signing/vulnerability DB limits honestly |
