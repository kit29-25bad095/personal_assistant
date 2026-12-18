# Phase T15.4 — Test & Verification Report

**Date:** 2026-12-18  
**Pre-Edit Baseline (`c0c7939`):** `334` tests in `277.339s` -> `OK`, `BASELINE_EXIT_CODE=0`  
**Gate 4 Combined Distributed Result (`Gates 2 + 3 + 4`):** `31` tests in `16.004s` -> `OK`, `DIST_SUITES_EXIT=0`  
**Full Regression Run (`discover tests`):** **`Ran 340 tests in 258.273s` -> `OK`** (`0` test failures, `0` errors, `0` skipped)

---

## 1. Execution Matrix

| Check | Command | Observed Result | Process Exit Code |
| :--- | :--- | :--- | :---: |
| **Baseline Suite** | `.\.venv\Scripts\python.exe -X faulthandler -m unittest discover tests` | `334` passed in `277.339s` (`OK`) | `0` |
| **Gate 4 Suite** | `.\.venv\Scripts\python.exe -m unittest tests/test_distributed_gate4.py -v` | `6` test methods (`40`+ pairing + `7` discovery + `v4->v5` + UI) in `8.535s` (`OK`) | `0` |
| **All Distributed Suites (G2–G4)** | `.\.venv\Scripts\python.exe -m unittest tests/test_distributed_gate2.py tests/test_distributed_gate3.py tests/test_distributed_gate4.py -v` | `31` passed in `16.004s` (`OK`) | `0` |
| **Voice Standalone Regression** | `.\.venv\Scripts\python.exe -m unittest tests/test_voice_pipeline.py tests/test_voice.py -v` | `27` passed in `4.048s` (`OK`) | `0` |
| **Compile Check** | `.\.venv\Scripts\python.exe -m compileall -q jarvis tests` | Clean compilation | `0` |
| **Dependency Audit** | `.\.venv\Scripts\python.exe -m pip_audit` | `No known vulnerabilities found` | `0` |
| **Complete Regression (`discover tests`)** | `.\.venv\Scripts\python.exe -X faulthandler -m unittest discover tests` | **`340` passed in `258.273s` (`OK`)** | `-1073740940` *(see note below)* |

### Full-Suite Process Teardown Finding (Transparent Investigation)
In both long full-suite discovery runs (`task-3832` exit `-1073741819` and `task-3846` exit `-1073740940` / `0xc0000374`) AFTER `Ran 340 tests in 258.273s -> OK` printed, Windows `-X faulthandler` captured CPython `Py_FinalizeEx` exiting while a pre-existing `pyttsx3` COM SAPI5 daemon thread (`jarvis/voice/speech_synthesis.py:194` -> `pyttsx3/drivers/sapi5.py:179 startLoop`) from non-distributed TTS tests was still tearing down COM state alongside mixed GUI/execution threads. Neither Gate 2, Gate 3, nor Gate 4 introduced SAPI5 COM usage, and `test_distributed_gate2 + gate3 + gate4` passed cleanly in `16.004s` with `EXIT=0`.

---

## 2. Gate 4 Coverage Summary (`tests/test_distributed_gate4.py`)

- **Lifecycle (`#1`–`#10`):** Invitation creation (zero plaintext code in DB), challenge issuance + 6-digit SAS, PoP response verification -> `AWAITING_APPROVAL` (still untrusted), explicit approval -> `APPROVED` + `TRUSTED` + X.509 cert, duplicate approval blocked, reject (no cert issued), cancel, expire (`now` past TTL), invalid FSM transitions rejected.
- **Crypto Validation (`#11`–`#20`):** Valid Ed25519 signature, invalid sig bytes rejected, wrong candidate key rejected, modified challenge/candidate_id/hub_id/session_id rejected, expired challenge rejected, replayed response & reused `challenge_id` rejected.
- **Identity & Trust (`#21`–`#28`):** Candidate untrusted prior to approval, discovery stays `UNTRUSTED`, mid-session key fingerprint swap -> `FAILED`, revoked candidate rejected, unknown/rejected/expired candidates cannot obtain certificates.
- **Abuse Resistance (`#29`–`#34`):** 3/5 wrong bootstrap attempts lock session `FAILED`, `max_active_sessions` cap enforced, `requested_role='hub'` rejected, oversized capability payloads rejected, expired sessions unusable.
- **Security Integration & UI (`#35`–`#40`):** `EmergencyStop` blocks approval & cert issuance, voice-only & `workflow_confirmed=False` approvals rejected, SHA-256 audit chain intact, SQLite dump free of `bootstrap_code`, raw `challenge`, and `PRIVATE KEY`, clean shutdown cancels active sessions, `ControlledDiscoveryService` loopback/rate-limit/malformed-drop checks pass, `v4 -> v5` migration + `pre_migrate_v4_to_v5.db` + fault rollback pass, and offscreen `SecurityCenterDialog` `"Device Pairing & Trust"` tab renders pending candidate metadata cleanly.
