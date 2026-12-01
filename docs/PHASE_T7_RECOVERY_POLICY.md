# PHASE T7 RECOVERY, TIMEZONE & MISSED-RUN POLICY
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Phase:** T7 — Advanced Persistent Scheduler  
**Date:** December 1, 2026  

---

## 1. Timezone & Daylight-Saving Time (DST) Policy

1. **Canonical UTC Storage:** All persisted instants (`next_run_utc`, `last_run_utc`, `scheduled_for_utc`, `end_date_utc`, timestamps) are stored as canonical UTC epoch floats.
2. **Timezone Metadata Preservation:** Each schedule stores its original canonical timezone identifier (`timezone_name`, e.g., `America/New_York`, `Asia/Kolkata`, `UTC`, `LOCAL`) plus any original Windows timezone display identifier (`windows_timezone`).
3. **Dynamic Local Timezone:** When `timezone_name == "LOCAL"`, `TimezoneService` queries OS local tzinfo dynamically rather than caching a fixed offset at startup, adapting cleanly if the Windows system timezone changes.
4. **Windows Compatibility:** Maps Windows timezone names (e.g., `India Standard Time`, `Eastern Standard Time`, `Pacific Standard Time`) to IANA names and includes deterministic DST rules even when Python `tzdata` is not installed.
5. **DST Spring-Forward (Nonexistent Local Time):** If a recurring wall-clock time falls inside a skipped spring-forward gap (e.g., `02:30` in `America/New_York`), `resolve_local_datetime` detects the round-trip mismatch and shifts forward cleanly (`03:30 EDT`) without failing or corrupting the recurrence chain.
6. **DST Fall-Back (Ambiguous Local Time):** If a wall-clock time occurs twice (`01:30 EDT` `fold=0` and `01:30 EST` `fold=1`), `TimezoneService` resolves deterministically using `fold=0`, and `RecurrenceEngine` advances strictly to the next calendar day (`Nov 2`) so an event never double-fires during the repeated hour.

---

## 2. Missed-Run Policies

| Policy | Behavior After Outage | Safe Defaults & Constraints |
| :--- | :--- | :--- |
| **`SKIP_MISSED`** *(Default)* | Marks all overdue missed occurrences as `SKIPPED` with explicit reason and advances `next_run_utc` to next future occurrence. | Mandatory default for `MEDIUM`/`HIGH` risk or unattended automation tasks. Prevents unexpected delayed bursts. |
| **`RUN_ONCE_AFTER_MISSED`** | Executes at most **1** occurrence (the most recent missed instant) if risk policy permits; marks older missed slots as `SKIPPED`. | Blocked for `CRITICAL` risk tasks. |
| **`CATCH_UP_BOUNDED`** | Processes up to `min(schedule.max_catch_up, 5)` most recent missed occurrences; marks excess older backlog `SKIPPED`. | Permitted only for `LOW` risk tasks; automatically downgraded to `SKIP_MISSED` if risk tier escalates. |

---

## 3. Crash & Restart Recovery Protocol

Upon `SchedulerEngine.start()` / `recover_on_startup()`:
1. Query `schedule_occurrences` for any records still in `QUEUED` or `DISPATCHED`.
2. **If `QUEUED`:** The worker crashed before calling T6. Mark occurrence `FAILED` (`"Application interrupted while occurrence was queued prior to dispatch."`) without automatically re-running potentially stale actions.
3. **If `DISPATCHED`:** The worker dispatched into T6/external subsystems prior to crash. Conservatively transition the occurrence to `UNKNOWN_OUTCOME` (`"Application crashed or stopped after dispatch; outcome cannot be verified automatically."`). Do **not** blindly replay.
4. Linked T6 tasks are independently reconciled by T6 `ExecutionRecoveryManager` (`RUNNING -> PAUSED`).
5. Emit `RECOVERY_PERFORMED` and `SCHEDULER_RESTART` audit events, then evaluate `MissedRunEvaluator` for overdue `ACTIVE` schedules.
