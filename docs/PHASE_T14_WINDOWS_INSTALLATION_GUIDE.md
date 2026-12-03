# Phase T14 — Windows 11 Installation & Operations Guide

## 1. Supported Environment

- **Operating System:** Windows 11 (x64)
- **Python Runtime (Source Install):** Python 3.12+ (`check_python_compatibility()` verifies `MIN_PYTHON = (3, 12)`)
- **Optional Local AI Runtime:** Ollama running at `http://localhost:11434` (not required for offline deterministic/FTS5 mode)

## 2. Installing from Source Repository

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
.\.venv\Scripts\python.exe main.py --validate-config
.\.venv\Scripts\python.exe main.py --check
```

## 3. Launching & CLI Operational Commands

| Command | Purpose |
| :--- | :--- |
| `.\.venv\Scripts\python.exe main.py` | Launch desktop GUI / Floating Companion (`SingleInstanceGuard` enforced; add `--allow-multiple` to override) |
| `.\.venv\Scripts\python.exe main.py --cli` | Interactive terminal CLI HUD mode |
| `.\.venv\Scripts\python.exe main.py --version` | Print JSON app version, schema version (`v3`), and build metadata |
| `.\.venv\Scripts\python.exe main.py --validate-config` | Validate settings & display secret-redacted configuration JSON |
| `.\.venv\Scripts\python.exe main.py --check` | Run non-destructive startup self-test across DB, voice, provider, scheduler, monitoring & audit chain |
| `.\.venv\Scripts\python.exe main.py --backup-db` | Create verified hot SQLite backup + `.meta.json` SHA-256 sidecar inside `backups/` |
| `.\.venv\Scripts\python.exe main.py --export-diagnostics path\diag.json` | Export privacy-redacted system diagnostic bundle |

## 4. Safe Uninstallation Preserving User Data

Use [packaging/uninstall_preserve_data.ps1](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/packaging/uninstall_preserve_data.ps1):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File packaging\uninstall_preserve_data.ps1 -InstallDir "C:\Program Files\PersonalJARVIS"
```

- Removes application binaries and any opt-in HKCU Run startup registration.
- **Preserves `%LOCALAPPDATA%\PersonalJARVIS`** (databases, memories, schedules, audit chains, backups) by default unless `-RemoveUserData` + `DELETE_USER_DATA` interactive confirmation are supplied.
