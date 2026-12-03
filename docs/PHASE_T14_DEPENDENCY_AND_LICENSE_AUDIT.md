# Phase T14 — Dependency, License & Supply-Chain Audit

**Date:** 2026-12-03  
**Python Runtime Audited:** Python 3.12.10 (`.\.venv\Scripts\python.exe`)  

---

## 1. Direct & Key Runtime Dependency Inventory (Verified in `.venv`)

| Package | Version | License | Role | Classification |
| :--- | :---: | :--- | :--- | :--- |
| `PySide6` (`_Addons`, `_Essentials`, `_Pdf`, `_WebEngine`, `shiboken6`) | `6.12.0` | `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only` | Desktop HUD & Floating Companion UI | **Core GUI** *(LGPL notice applies to dynamic distribution)* |
| `faster-whisper` | `1.2.1` | `MIT` | Local multilingual STT inference | **Core Voice / Offline** |
| `ctranslate2` | `4.8.3` | `MIT` | Inference engine for `faster-whisper` | **Transitive Core** |
| `onnxruntime` | `1.31.0` | `MIT` | VAD/speech runtime | **Transitive Core** |
| `sounddevice` | `0.5.6` | `MIT` | Microphone audio capture | **Core Voice** *(degrades safely if absent)* |
| `numpy` | `2.5.4` | `BSD-3-Clause` | Audio buffer math | **Core Voice** |
| `pyttsx3` | `2.99` | `MPL-2.0` | Windows SAPI5 offline TTS | **Core Voice (Windows)** |
| `pywin32` | `312` | `PSF` | Windows desktop & COM automation | **Core Windows** |
| `comtypes` | `1.4.17` | `MIT` | Windows COM SAPI5 bridge | **Core Windows** |
| `python-dotenv` | `1.2.4` | `BSD-3-Clause` | `.env` configuration loader | **Core Config** |
| `requests` | `2.34.2` | `Apache-2.0` | Ollama / REST HTTP client | **Core Network/Local** |
| `psutil` | `7.2.2` | `BSD-3-Clause` | System vitals & monitoring | **Core Telemetry** |
| `PyYAML` | `6.0.3` | `MIT` | Declarative manifest parsing | **Core Integrations** |
| `huggingface_hub` / `tokenizers` / `av` / `tqdm` | `2.2.0` / `0.23.3` / `19.0.2` / `4.70.1` | `Apache-2.0` / metadata / `BSD-3-Clause` / `MPL-2.0 AND MIT` | Transitive model/media helpers | **Transitive** |
| `urllib3` / `certifi` / `idna` / `charset-normalizer` / `truststore` | `2.8.0` / `2026.10.19` / `3.20` / `3.5.2` / `0.10.5` | `MIT` / `MPL-2.0` / `BSD-3-Clause` / `MIT` / `MIT` | TLS & HTTP transport | **Transitive** |
| `edge-tts` | Not installed in `.venv` | — | Optional cloud neural TTS | **Optional `[cloud_tts]`** |
| `pyinstaller` | Not installed in `.venv` | — | Release packaging binary builder | **Optional `[packaging]`** |

## 2. Manifest Alignment Changes Applied

- Updated `pyproject.toml` and `requirements.txt` to include `PyYAML>=6.0`, `pywin32>=306; platform_system == 'Windows'`, and `comtypes>=1.2.0; platform_system == 'Windows'` cleanly, while relocating `edge-tts` and `pyinstaller` into explicit `[project.optional-dependencies]` (`cloud_tts`, `packaging`) and removing unused `scipy`.

## 3. Known Vulnerability & Compliance Audit Disclosure

- **Automated CVE Scan (`pip-audit`):** **NOT PERFORMED** (`pip-audit` is not installed in `.venv` and offline verification does not access external vulnerability feeds; must be run in an online security CI step prior to external distribution).
- **Licensing Compatibility Note:** `PySide6` uses `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only`; shipping PySide6 in `--onedir` dynamic shared-library layout respects LGPL relinkability obligations when third-party notices are included (`LICENSE`). `pypiwin32==223` reports `UNKNOWN` license metadata on PyPI wrapper metadata (delegates to PSF `pywin32`).
