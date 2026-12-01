# PHASE T7 ARCHITECTURE SPECIFICATION
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Phase:** T7 — Advanced Persistent Scheduler  
**Date:** December 1, 2026  

---

## 1. Architectural Overview

`jarvis/scheduler/` implements a bounded, timezone-aware, idempotent persistent scheduler integrated with T5 Planning, T6 Durable Execution, `EmergencyStop`, SQLite WAL persistence, Multilingual Voice/NL Intent Routing, and the PySide6 Desktop UI.

```
+-------------------------------------------------------------------------------------------------+
|                                  INTERFACES & ENTRY POINTS                                      |
|   +------------------------------------+     +----------------------------------------------+   |
|   |   PySide6 UI (scheduler_panel.py)  |     |  Voice / Chat Orchestrator (NL + Multilingual)|   |
|   | - SchedulerMonitorDialog           |     | - IntentRouter -> create_schedule / lifecycle|   |
|   | - ScheduleEditorDialog             |     | - nl_scheduler.parse_natural_schedule()      |   |
|   | - Companion Tray & MainWindow      |     | - Clarifies ambiguity; never invents times   |   |
|   +------------------------------------+     +----------------------------------------------+   |
+-------------------------------------------------------------------------------------------------+
                                                |
                                                v
+-------------------------------------------------------------------------------------------------+
|                                        SchedulerService                                         |
|  Public API: create_one_time_schedule(), create_recurring_schedule(), edit_schedule(),          |
|              pause_schedule(), resume_schedule(), disable_schedule(), delete_schedule(),        |
|              list_schedules(), get_schedule_history(), get_schedule_events()                    |
+-------------------------------------------------------------------------------------------------+
                                                |
         +--------------------------------------+--------------------------------------+
         |                                      |                                      |
         v                                      v                                      v
+--------------------+              +-----------------------+              +----------------------+
|  TimezoneService   |              |    SchedulerEngine    |              |    SchedulePolicy    |
| - Canonical UTC    |              | - Bounded Poll Thread |              | - Active caps (100)  |
| - IANA & Windows   |              | - Bounded Queue (50)  |              | - Catch-up cap (<=5) |
| - Spring/Fall DST  |              | - Bounded Pool (2)    |              | - Prohibited tools   |
| - Dynamic LOCAL TZ |              | - Injectable Clock    |              | - Risk enforcement   |
+--------------------+              +-----------------------+              +----------------------+
                                                |
                         +----------------------+----------------------+
                         |                                             |
                         v                                             v
              +---------------------+                       +---------------------+
              |  RecurrenceEngine   |                       | MissedRunEvaluator  |
              | - Daily/Weekly/Mon  |                       | - SKIP_MISSED       |
              | - Weekdays/Interval |                       | - RUN_ONCE_AFTER... |
              | - End date / Max    |                       | - CATCH_UP_BOUNDED  |
              +---------------------+                       +---------------------+
                                                |
                                                v
+-------------------------------------------------------------------------------------------------+
|                        IdempotencyGuard & OccurrenceManager                                     |
|  - Deterministic idempotency key: idem_<schedule_id>_<slot_utc_sec>_<sha256_prefix>             |
|  - Atomic SQLite BEGIN IMMEDIATE claim enforcing UNIQUE(idempotency_key)                        |
|  - Reconciles crash-interrupted QUEUED/DISPATCHED occurrences conservatively (UNKNOWN_OUTCOME)   |
+-------------------------------------------------------------------------------------------------+
                                                |
                                                v
+-------------------------------------------------------------------------------------------------+
|                                     ScheduleDispatcher                                          |
|  1. Check EmergencyStop -> abort immediately if triggered                                       |
|  2. Reload latest ScheduleRecord from SQLite -> enforce ACTIVE & SchedulePolicy                 |
|  3. T5 TaskPlanner -> plan/deserialize & revalidate TaskPlan + PlanValidator                    |
|  4. Enforce approval flags on HIGH risk steps; prohibit CRITICAL risk                           |
|  5. Mark occurrence DISPATCHED -> Submit occurrence-scoped TaskPlan to T6 ExecutionManager      |
|  6. Link T6 task_id, approval_token & track verified outcome onto ScheduleOccurrence             |
+-------------------------------------------------------------------------------------------------+
                                                |
                                                v
+-------------------------------------------------------------------------------------------------+
|                               ScheduleRepository (SQLite WAL)                                   |
|  - schedules | schedule_occurrences (UNIQUE idempotency_key) | schedule_events (Redacted)       |
+-------------------------------------------------------------------------------------------------+
```

---

## 2. State Machines (Separated from T6 TaskState)

### 2.1 `ScheduleState` Lifecycle
- `ACTIVE` ↔ `PAUSED` / `DISABLED`
- `ACTIVE` → `COMPLETED` (after one-time execution or `execution_limit` reached)
- `ACTIVE` / `PAUSED` / `DISABLED` / `ERROR` → `EXPIRED` (after `end_date_utc` passed or no valid future occurrences)
- `ACTIVE` → `ERROR`
- Terminal states: `COMPLETED`, `EXPIRED`

### 2.2 `OccurrenceState` Lifecycle
- `PENDING` → `DUE` → `QUEUED` (atomically claimed) → `DISPATCHED` → `COMPLETED` / `FAILED` / `UNKNOWN_OUTCOME` / `CANCELLED`
- `PENDING` / `DUE` / `QUEUED` → `SKIPPED` (missed-run policy evaluation)
- `FAILED` → `QUEUED` (explicit bounded/manual retry only)
- `UNKNOWN_OUTCOME` → `COMPLETED` / `FAILED` / `CANCELLED` (conservative manual/verification resolution; never silently converted to `COMPLETED`)
