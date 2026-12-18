# Phase T15 Gate 5: Security Review & Threat Mitigation Verification

## 1. Threat Model Coverage Matrix

| Threat Vector | Gate 5 Defense | Verification Source |
| --- | --- | --- |
| Prompt injection / AI forging remote approval | `requested_by_ai=True` without Hub interactive T11 token denied (`REQUIRE_APPROVAL`); Hub enforces `DeviceCapability.risk_tier` floor (`test_07_08_09`) | `tests/test_distributed_gate5.py` |
| Voice-only high-risk authorization bypass | `request.is_voice=True` blocks `MEDIUM`/`HIGH`/`CRITICAL` distributed authorization (`EXPLICIT_HUB_APPROVAL_REQUIRED`) & recovery (`is_voice_only=True` rejected) | `tests/test_distributed_gate5.py` |
| Cross-worker token replay / substitution | `DistributedApprovalToken` signs `worker_node_id` & `worker_cert_fingerprint`; Worker & Hub verify constant-time equality (`TOKEN_WORKER_MISMATCH`) | `tests/test_distributed_gate5.py` |
| Argument / resource / operation tampering post-approval | Token signs `operation_id`, `operation_type`, `approved_capability`, `resource_scope`, and `args_digest` (`canonical_args_digest`) | `tests/test_distributed_gate5.py` |
| Post-restart token replay | `distributed_auth_tokens` persists `CONSUMED`/`REVOKED` state in SQLite; new Hub instance on same DB rejects replay (`TOKEN_ALREADY_CONSUMED`) | `tests/test_distributed_gate5.py` |
| Compromised Hub or unauthorized worker bypass | `WorkerSecurityBoundary` independently verifies Ed25519 signature, Hub identity/cert, lease, `EmergencyStop`, `SecurityGate.is_app_allowed()`, capability & resource prefixes | `tests/test_distributed_gate5.py` |
| Network partition leaving stopped worker stale | Bounded `WorkerLease` TTL (`DEFAULT_LEASE_TTL_SECONDS = 60s`); unreachable workers stop automatically on expiry (`LEASE_MISSING_OR_EXPIRED`) | `tests/test_distributed_gate5.py` |
| Silent un-stop via stale recovery or reconnect lease | Monotonic `generation` + `_last_stop_generation`; reconnect leases at `gen <= _last_stop_generation` raise `EmergencyStopStateError` | `tests/test_distributed_gate5.py` |
| Secret leakage in audit logs | `redact_text()` applied on all `DistributedAuditRepository` entries & T11 mirrors | `tests/test_distributed_gate5.py` |
| Arbitrary remote code execution | Forbidden remote capabilities (`remote_shell`, `powershell`, `pwsh`, `arbitrary_exec`, etc.) blocked on both Hub and Worker | `tests/test_distributed_gate5.py` |

## 2. Discoveries & Remediations Applied During Gate 5

1. **`EmergencyStop.is_stopped()` API Drift Fix:** Earlier Gate 2 (`jarvis/distributed/registry.py`) and Gate 4 (`jarvis/distributed/pairing/pairing_service.py`) code checked `getattr(stop_obj, "is_triggered", False)` while `jarvis/computer/emergency_stop.py` implements `.is_stopped()`. All distributed checks now inspect `("is_stopped", "is_triggered")` cleanly so active T11 `EmergencyStop` state cannot be missed.
2. **TTS (`pyttsx3` / Win32 SAPI5 COM) Teardown Defect Fix (`Section 13`):** `jarvis/voice/speech_synthesis.py` previously initialized `pyttsx3.init()` on the constructor's thread (`MainThread`), creating a single-threaded apartment COM object (`SAPI.SpVoice`), and then invoked `runAndWait()` from background daemon threads while `stop_speaking()` exited without thread join or `CoUninitialize()`. Updated `SpeechSynthesizer` to instantiate `pyttsx3.init()` exclusively inside the dedicated worker thread with paired `comtypes.CoInitialize()` / `CoUninitialize()`, marshalled cancellation via `started-utterance`/`started-word` callbacks, and wired `JarvisAssistant.stop()` to call `self.synthesizer.shutdown(timeout=2.0)`.

## 3. Residual Limitations

- Physical multi-machine LAN tests and live Win32 Credential Manager tests require a second physical Windows host and cannot execute in isolated single-host tests.
- Local SQLite SHA-256 hash chaining offers tamper-evidence rather than hardware HSM non-repudiation against an unrestricted local OS administrator.
