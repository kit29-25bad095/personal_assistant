# Phase T13 — Reliability Baseline Assessment

**Date:** 2026-12-02  
**Baseline Commit:** `8e49093` (`feat(integration): unify personal assistant subsystems`)  
**Branch:** `main` (synchronized with `https://github.com/kit29-25bad095/personal_assistant.git`)  
**Working Tree:** Clean before T13 changes  

---

## 1. Environment & Platform Baseline

- **OS:** `Windows-11-10.0.26300-SP0`
- **Python:** `3.12.10` (`.venv\Scripts\python.exe`)
- **Primary Test Discovery:** `.\.venv\Scripts\python.exe -m unittest discover tests` (includes `tests/test_*.py` + `tests/integration/test_e2e_system.py`)

---

## 2. Automated Baseline Suite Verification

| Metric | Measured Baseline Value |
| :--- | :--- |
| **Test Suites Discovered** | 23 suites (22 unit/subsystem modules + 1 E2E integration suite) |
| **Baseline Test Count** | **253** |
| **Total Duration** | **90.547s** |
| **Failures** | **0** |
| **Errors** | **0** |
| **Skipped Tests** | **0** |

**Existing Test Output Warnings Observed (Non-Failing Expected Negative-Test Logs):**
- `SafetyPolicy locked by EMERGENCY STOP` during cleanup/unit shutdown cycles (`JarvisAssistant.stop()` invokes `computer.emergency_stop()`, triggering `SafetyPolicy` warning intentionally).
- Expected negative-test log messages (`User query exceeded 8000 characters`, `Provider 'ollama' raised error; falling back to local mock`, invalid state transition rejections, simulated hardware tool error in `test_tool_registry.py`, and missing audio file notices in `test_voice*.py`).

---

## 3. Isolated Runtime, Resource & Storage Measurements

Measured on an isolated temporary SQLite database with offline `mock` provider and semantic embeddings disabled:

| Measurement | Observed Baseline |
| :--- | :--- |
| **Assistant Startup Duration** | `2.072 s` |
| **Assistant Shutdown Duration** | `0.484 s` |
| **Idle Process RSS Memory** | `102.33 MB` |
| **Idle CPU Utilization (0.2s sample)** | `0.0%` |
| **Active Threads During Operation** | `4` |
| **Active Threads Post-Shutdown** | `1` (main thread only; 0 leaked background threads) |
| **Fresh Initialized Temp SQLite Size** | `405,504 bytes` (~396 KB) |
| **Existing Local `data/jarvis.db` Size** | `655,360 bytes` (640 KB) |

---

## 4. Queue, Worker, Timeout & Retry Policy Inventory

| Subsystem | Policy File | Key Bounds Verified |
| :--- | :--- | :--- |
| **Execution (`T6`)** | `jarvis/execution/execution_policy.py` | `max_active_tasks=5`, `max_steps_per_plan=25`, `max_retries_per_step=2`, `max_total_execution_seconds=300.0`, `max_step_timeout_seconds=30.0`, `max_recovery_attempts=3`, `approval_timeout_seconds=60.0`, `max_concurrent_workers=2`, `safe_retry_on_unknown_outcome=False` |
| **Scheduler (`T7`)** | `jarvis/scheduler/schedule_policy.py` | `max_active_schedules=100`, `max_queued_occurrences=50`, `max_concurrent_dispatches=2`, `max_catch_up_limit=5`, `min_interval_seconds=60`, `max_past_tolerance_seconds=5.0`, `poll_interval_seconds=1.0` |
| **Monitoring (`T8`)** | `jarvis/monitoring/monitor_policy.py` | `max_monitors=40`, `min_sample_interval_seconds=2.0`, `max_duration_window_seconds=3600.0`, `max_cooldown_seconds=86400.0`, `max_alert_history=500`, `max_queued_events=100`, `max_workers=2` |
| **Integrations (`T10`)** | `jarvis/integrations/execution_adapter.py` | `ThreadPoolExecutor(max_workers=4)`, per-provider & per-tool rate limiters, circuit breaker (`CLOSED/OPEN/HALF_OPEN`), bounded timeout futures, non-retry on `UNKNOWN_OUTCOME` |
| **SQLite Storage (`T9/T11`)** | `jarvis/memory/database.py` | `timeout=15.0`, `PRAGMA journal_mode = WAL;`, `PRAGMA foreign_keys = ON;` |

---

## 5. Principal Baseline Reliability Risks Identified (Before T13 Code Edits)

1. **Partial Startup Resource Cleanup (`JarvisAssistant.__init__`):** Several background services (`memory_service`, `scheduler`, `scheduler_service`, `monitoring_service`, `integration_service`) start sequentially during `__init__`. If an exception occurs mid-initialization, already-started worker threads are not automatically cleaned up via `self.stop()`.
2. **Thread-Safe Notification Listener List Operations:** Direct iteration/mutation on `notification_listeners` during concurrent shutdown/dispatch should be lock-protected.
3. **Database Backup/Integrity/Corruption Utilities:** Explicitly validating SQLite integrity checks (`PRAGMA integrity_check`) and safe hot backups (`sqlite3.Connection.backup`) under concurrent load and corruption fault injection requires targeted verification and helper support.
4. **Absence of Dedicated Stress, Concurrency & Fault-Injection Harness:** Existing T0–T12 tests validate correctness and E2E integration paths, not high-contention concurrency, repeated lifecycle stress, resource soak stability, or systematic boundary fault injection.
