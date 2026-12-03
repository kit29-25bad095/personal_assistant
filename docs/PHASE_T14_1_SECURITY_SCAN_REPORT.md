# Phase T14.1 — Dependency & CVE Security Scan Report (`pip-audit`)

**Date:** 2026-12-03  
**Tool Executed:** `.\.venv\Scripts\python.exe -m pip_audit` (`pip-audit 2.10.1`, live PyPI Advisory DB)  

---

## 1. Initial Scan Findings

Command run: `.\.venv\Scripts\python.exe -m pip_audit` against initial `.venv`:

| Package | Installed Version | Advisories Reported | Fixed Versions | Severity Assessment | Remediation Action |
| :--- | :---: | :--- | :--- | :--- | :--- |
| **`pip`** *(build/env installer)* | `25.0.1` | `PYSEC-2026-1795`, `PYSEC-2026-1796`, `PYSEC-2026-2875`, `PYSEC-2026-2876`, `PYSEC-2026-196`, `PYSEC-2026-3721` (listed across Python advisories) | `25.3`, `26.0`, `26.1`, `26.1.2`, `26.2`, `26.3` | Build-time tooling vulnerability (not bundled into frozen app runtime) | Upgraded `.venv` `pip` from `25.0.1` to **`26.3`** via `python -m pip install --upgrade pip` |
| All 68 other direct & transitive packages (`PySide6 6.12.0`, `faster-whisper 1.2.1`, `requests 2.34.2`, `urllib3 2.8.0`, `psutil 7.2.2`, `pywin32 312`, `PyYAML 6.0.3`, `PyInstaller 6.22.3`, etc.) | Current `.venv` versions | **None (`0`)** | — | — | No upgrade required |

## 2. Post-Remediation Verification Scan

Command run after upgrading `pip` to `26.3`:

```powershell
.\.venv\Scripts\python.exe -m pip_audit
```

- **Observed Output:** `No known vulnerabilities found` (Command exited with code `0`).
- **Regression Impact:** Zero runtime dependency version changes; complete 309-test regression suite executed after upgrade to confirm zero breakage.
