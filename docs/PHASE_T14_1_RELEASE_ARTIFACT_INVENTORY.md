# Phase T14.1 — Release Artifact Inventory

**Distribution Root (Local Unsigned Build, gitignored `dist/`):**  
`C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis\dist\PersonalJARVIS`

---

## 1. Bundle Statistics

- **Total Files:** `356` files
- **Total Uncompressed Size:** `335.98 MB`
- **Main Executable:** `PersonalJARVIS.exe` (`12.59 MB`, windowed PyInstaller `--onedir` bootloader)
- **Authenticode Status:** `NotSigned` (verified via `Get-AuthenticodeSignature`)

## 2. Top-Level Bundle Structure

| Item | Size / Role | Verification |
| :--- | :--- | :--- |
| `PersonalJARVIS.exe` | `12.59 MB` — Application entry executable | Verified cold launch in isolated Unicode profile (`Maya தமிழ் UserProfile`) |
| `_internal/` | `323.39 MB` (`352` files) — Python 3.12 runtime, PySide6 Qt6 DLLs/plugins, Faster-Whisper/CTranslate2, PyWin32/COM, `jarvis` modules, `.env.example`, `README.md`, `LICENSE` | Audited via `test_packaged_executable.py`: 0 `.env`, 0 `.db`, 0 `.log` |
| `SHA256SUMS.txt` | BOM-free UTF-8 SHA-256 manifest covering all bundled files | 100% file hashes verified (`verified >= 100`, all `355` hashed entries matched exact SHA-256) |
| `release_manifest.json` | JSON build provenance (`version: "1.0.0"`, `schema_version: 3`, `git_commit: "14c6c6a"`, `python_compatible: true`) | Parsed & validated strictly without UTF-8 BOM |

## 3. Clean-State & Privacy Verification

- Confirmed `dist\PersonalJARVIS` does **not** ship `data/`, `.env`, `jarvis.db`, `jarvis.log`, `tests/`, or local Ollama GGUF models.
- All mutable user state is written exclusively outside the installation folder into `%LOCALAPPDATA%\PersonalJARVIS\`.
