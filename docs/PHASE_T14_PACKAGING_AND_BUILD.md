# Phase T14 — Packaging & Build Engineering Report

## 1. Selected Strategy: PyInstaller `--onedir` Portable Distribution

- **Spec File:** [packaging/jarvis.spec](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/packaging/jarvis.spec)
- **Build Script:** [packaging/build_release.ps1](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/packaging/build_release.ps1)
- **Rationale:** Matches PySide6, Faster-Whisper/CTranslate2 native DLLs cleanly in `--onedir` layout without per-launch onefile decompression overhead or writing state into transient `_MEIPASS` temp directories.

## 2. Binary vs User-Data Isolation

- `packaging/jarvis.spec` bundles only read-only application code (`main.py`, `jarvis/`) and non-secret metadata templates (`.env.example`, `README.md`, `LICENSE`), excluding `tests/`, `data/`, `.env`, `*.db`, `logs/`, and `models/`.
- At runtime in frozen builds (`sys.frozen=True`), `jarvis.paths` routes all writes automatically into `%LOCALAPPDATA%\PersonalJARVIS\`.
- Large local LLMs (`Ollama` GGUF models) and Faster-Whisper model downloads are **not** bundled into installers; users pull local models via `ollama pull <model>` or run offline rule-based mode directly.

## 3. Verification & Honest Tooling/Signing Limitations

- `packaging/jarvis.spec` verified syntactically via AST parsing and excluded test/secret paths cleanly.
- `packaging/build_release.ps1 -DryRun` verified exit code `0` cleanly.
- **Actual `.exe` Freeze Not Executed Locally:** `PyInstaller` is not installed in the current `.venv` (checked via `pip show pyinstaller`).
- **Code Signing Certificate Unavailable:** No Authenticode EV/OV certificate exists in the local workspace; any generated build will remain **unsigned** (`Windows SmartScreen` prompt expected until signed during CI/release distribution).
