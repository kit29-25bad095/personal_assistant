# PHASE T7 TEST REPORT & REGRESSION AUDIT
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Phase:** T7 — Advanced Persistent Scheduler  
**Verification Command:** `.\.venv\Scripts\python.exe -m unittest discover tests -v`  
**Execution Date:** December 1, 2026  

---

## 1. Executive Summary

- **Total Test Suites:** 18 (17 existing T0–T6 suites + `tests/test_scheduler_subsystem.py`)
- **Total Tests Executed:** 183
- **Passed:** 183 (162 regression tests + 21 new T7 scheduler tests)
- **Failed:** 0
- **Errors:** 0
- **Skipped:** 0
- **Total Execution Time:** 37.597 seconds

All tests ran cleanly in deterministic environments (injectable `FakeClock`, isolated temporary SQLite WAL databases, headless PySide6 `-platform offscreen` Qt rendering, and mock tool handlers without executing destructive real OS actions).

---

## 2. Phase T7 Test Coverage Breakdown (`tests/test_scheduler_subsystem.py` — 21 Tests)

### 2.1 `TestTimezoneAndDST` (3 tests)
1. `test_iana_and_windows_timezone_resolution`: Maps Windows timezone names (`India Standard Time`, `Eastern Standard Time`) to canonical IANA names and rejects invalid timezones with `TimezoneResolutionError`.
2. `test_dst_spring_forward_nonexistent_time`: Verifies `2026-03-08 02:30 America/New_York` shifts forward cleanly to `03:30 EDT` under `shift_forward` and raises `TimezoneResolutionError` under `reject`.
3. `test_dst_fall_back_ambiguous_time_and_no_double_fire`: Verifies `2026-11-01 01:30 America/New_York` resolves `fold=0` vs `fold=1` across 3600s and advances daily recurrence to Nov 2 without double-firing.

### 2.2 `TestRecurrenceEngine` (3 tests)
4. `test_daily_weekly_weekdays_and_monthly_recurrence`: Covers daily, specific weekdays, and month-end clamping (`Jan 31 -> Feb 28`).
5. `test_invalid_recurrence_rejection`: Rejects `interval=0`, empty weekdays list, malformed `25:99` time strings, and sub-minute `seconds` intervals.
6. `test_end_date_and_execution_limit`: Verifies `compute_next_occurrence` returns `None` once `max_executions` or `end_date_utc` is exhausted.

### 2.3 `TestSchedulerCoreAndIntegration` (11 tests)
7. `test_schedule_and_occurrence_state_machines`: Validates legal transitions and rejects terminal mutations (`COMPLETED -> ACTIVE` and `COMPLETED -> QUEUED`).
8. `test_one_time_schedule_validation_and_execution`: Rejects past schedules; dispatches future schedules via T6 `ExecutionManager` and links `t6_task_id`.
9. `test_persistence_across_restart_and_edit_history`: Verifies edits bump `version` and survive full `SchedulerService` reconstruction against SQLite.
10. `test_missed_run_skip_vs_run_once_vs_bounded_catchup`: Simulates a 5-day outage verifying `SKIP_MISSED`, `RUN_ONCE_AFTER_MISSED`, and bounded `CATCH_UP_BOUNDED(2)` behavior with zero bursts.
11. `test_idempotency_concurrent_claim_prevention`: Spawns concurrent worker threads at a `threading.Barrier` claiming the same slot key; verifies 1 claim succeeds and duplicate triggers `DUPLICATE_DISPATCH_PREVENTED`.
12. `test_crash_recovery_marks_dispatched_as_unknown_outcome_no_blind_replay`: Verifies `DISPATCHED` occurrences left in-flight across restarts reconcile to `UNKNOWN_OUTCOME` without blindly re-executing tools.
13. `test_disabled_paused_deleted_schedules_cannot_execute`: Enforces both scheduler tick filtering and direct `ScheduleDispatcher` guard rejection.
14. `test_high_risk_requires_t6_approval_and_critical_rejected`: Rejects `CRITICAL` risk schedules upfront; pauses `HIGH` risk schedules inside T6 `WAITING_FOR_APPROVAL` with single-use tokens.
15. `test_emergency_stop_blocks_scheduled_dispatch`: Verifies `EmergencyStop.trigger()` halts all scheduled dispatches cleanly.
16. `test_stale_or_tampered_plan_rejection`: Verifies modified/blacklisted `linked_plan_json` snapshots fail dispatch-time revalidation and mark occurrence `FAILED`.
17. `test_interval_recurrence_prohibited_objective_and_worker_lifecycle`: Verifies prohibited keyword blocking, interval recurrence with `LOCAL` timezone, bounded worker `start()`/`stop()`, and deleted schedule safety.

### 2.4 `TestVoiceNLAndAssistantIntegration` (2 tests)
18. `test_nl_schedule_parsing_and_ambiguity_handling`: Verifies natural-language weekday/Sunday parsing and ensures ambiguous prompts request clarification without inventing timestamps.
19. `test_assistant_end_to_end_voice_schedule_lifecycle`: Exercises `JarvisAssistant.process()` end-to-end for create, list, pause, resume, disable, and ambiguous prompts.

### 2.5 `TestSchedulerUI` (2 tests)
20. `test_scheduler_monitor_and_controls`: Headless Qt verification of `SchedulerMonitorDialog` table population, pause/resume/disable, and confirmed deletion.
21. `test_schedule_editor_dialog_save`: Headless Qt verification of `ScheduleEditorDialog` creation and persistence.
