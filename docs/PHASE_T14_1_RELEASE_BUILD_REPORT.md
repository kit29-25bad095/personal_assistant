# Phase T14.1 — Real Windows Executable Release Build Report

**Date:** 2026-12-03  
**Version:** `PersonalJARVIS v1.0.0` (Schema `v3`, Commit `14c6c6a`)  
**Packager:** `PyInstaller 6.22.3` (`packaging/jarvis.spec`, `packaging/build_release.ps1`)  

---

## 1. Build Execution & Root-Cause Fix

- **Command Executed:**
  ```powershell
  .\.venv\Scripts\python.exe -m pip install "pyinstaller>=6.0.0" pip-audit
  powershell -NoProfile -ExecutionPolicy Bypass -File packaging\build_release.ps1
  ```
- **Packaging Issue Found & Fixed:**
  1. Added `collect_submodules("jarvis")` and explicit hidden imports (`sqlite3`, `yaml`, `win32api`, `win32con`, `win32gui`, `comtypes`, `pyttsx3.drivers.sapi5`) to `packaging/jarvis.spec` so lazy subsystem imports bundle reliably.
  2. Fixed UTF-8 BOM in `packaging/build_release.ps1` (`Set-Content -Encoding UTF8` in PowerShell 5.1 wrote a BOM prefix breaking line 1 SHA-256 checksum & strict JSON readers; switched to `[System.Text.UTF8Encoding]::new($false)`), rebuilt bundle, and verified 100% checksum match.

## 2. Signing Status

- **Authenticode Status:** Checked via `Get-AuthenticodeSignature -FilePath dist\PersonalJARVIS\PersonalJARVIS.exe` -> **`NotSigned`** (`SignerCertificate: None`).
- **Signing Readiness:** Release archive remains intentionally **unsigned** because no publisher code-signing certificate is present in the environment. Before public external distribution, sign `PersonalJARVIS.exe` using `signtool.exe sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /a dist\PersonalJARVIS\PersonalJARVIS.exe`, re-generate `SHA256SUMS.txt`, and verify with `Get-AuthenticodeSignature`.
