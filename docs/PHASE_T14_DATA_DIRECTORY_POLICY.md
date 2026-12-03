# Phase T14 — Windows User Data & Directory Lifecycle Policy

## 1. Directory Separation (`jarvis/paths.py`)

In `production` / frozen builds (`%LOCALAPPDATA%\PersonalJARVIS`):

| Subdirectory | Contents | Persistence / Retention Policy |
| :--- | :--- | :--- |
| `config/` | User `.env` override file | Preserved across upgrades & default uninstall |
| `data/` | `jarvis.db` (memories, tasks, schedules, audits), `jarvis.instance.lock` | Preserved indefinitely; never auto-wiped at startup |
| `logs/` | `jarvis.log` + rotated `.1`..`.5` (`5 MB` each) | Bounded to ~`30 MB` total on disk (`5 MB x (1 active + 5 backups)`) |
| `backups/` | Pre-migration auto-backups (`pre_migrate_v*_to_v*.db`) & manual CLI backups + `.meta.json` SHA-256 sidecars | Preserved across uninstall; user-managed archive pruning |
| `tmp/` | Transient scratch assets & temporary captures | Safe to clear on shutdown / maintenance |
| `models/` | Local STT/embedding cache metadata | External to application binary folder |

## 2. Upgrade & Uninstall Guarantees

- Startup creates missing subdirectories via `AppPaths.ensure_directories()` without truncating or deleting existing databases.
- Paths containing spaces and non-ASCII Unicode characters (e.g. `Maya தமிழ் User`) resolve cleanly via `pathlib.Path`.
- Uninstaller (`packaging/uninstall_preserve_data.ps1`) defaults to **strict preservation** of `%LOCALAPPDATA%\PersonalJARVIS` unless both `-RemoveUserData` and interactive confirmation (`DELETE_USER_DATA`) are entered.
