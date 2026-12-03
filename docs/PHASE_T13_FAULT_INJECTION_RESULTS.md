# Phase T13 — Boundary Fault-Injection Results Matrix

Executed in [tests/reliability/test_fault_injection.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/tests/reliability/test_fault_injection.py), [test_voice_resilience.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/tests/reliability/test_voice_resilience.py), [test_provider_resilience.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/tests/reliability/test_provider_resilience.py), [test_database_reliability.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/tests/reliability/test_database_reliability.py), and [test_execution_recovery.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/tests/reliability/test_execution_recovery.py):

| Injected Fault | Expected Behavior | Observed Behavior | Status |
| :--- | :--- | :--- | :--- |
| Ollama unavailable / timeout / bad JSON | Deterministic rule-based fallback | Fell back to `provider_name="mock"`; zero crashes | **PASS** |
| STT unavailable / `TimeoutError` | Text fallback + `VoiceState.IDLE` | Returned graceful error message; restored `IDLE` | **PASS** |
| TTS / Speaker unavailable | Text response returned cleanly | Delivered full `AssistantResult` response | **PASS** |
| Database unavailable (`OSError`) | Explicit failure, no false success | Raised `OSError` loudly; zero false confirmation | **PASS** |
| Scheduler worker error / DB outage | Controlled recovery, no crash | Halted dispatch safely without process exit | **PASS** |
| Monitoring worker / sensor exception | Graceful degradation, no false alarm | Recorded unavailable sample / surfaced error cleanly | **PASS** |
| Integration HTTP timeout / 4xx / 5xx | Bounded failure + CircuitBreaker OPEN | Stopped non-idempotent POST safely; tripped breaker | **PASS** |
| Credential store unavailable | Fail closed | Raised `CredentialStoreUnavailableError` | **PASS** |
| Authorization service exception | Deny protected action (fail closed) | Returned `ToolResult(success=False)` `AUTH_SERVICE_UNAVAILABLE` | **PASS** |
| `EmergencyStop` active | Reject new execution | Denied `tell_time`, T4 computer & scheduler dispatches | **PASS** |
| GUI closed with background services | Clean listener removal & teardown | `lifecycle_state == STOPPED`; background threads drained | **PASS** |
| Interrupted `RUNNING` external task | Recover conservatively (`UNKNOWN_OUTCOME`) | Marked step `UNKNOWN_OUTCOME` without blind replay | **PASS** |
| Disk write failure / corrupt backup | No false success; protect live DB | Rejected corrupt source (`DatabaseError`); primary intact | **PASS** |
| Malformed tool exception (`1/0`) | Safe structured failure | Caught inside `ToolRegistry.execute` -> `ToolResult(success=False)` | **PASS** |
