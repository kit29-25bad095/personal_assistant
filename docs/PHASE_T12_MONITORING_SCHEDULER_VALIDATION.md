# Phase T12 — Monitoring & Persistent Scheduler Validation

## 1. Scheduler Integration (`T7 -> T6 -> T11`)

- `SchedulerService` coordinates timezone-aware one-time and recurring schedules with idempotency keys and missed-run policies (`SKIP_MISSED`, `RUN_ONCE_AFTER_MISSED`, `CATCH_UP_BOUNDED`).
- Background execution via `ScheduleDispatcher` re-evaluates `CentralAuthorizationService` at fire time with `is_background=True`.
- Verified in E2E tests:
  - Approved background schedules (`tool:tell_time` with `allow_background=True`) dispatch and complete cleanly on tick (`execution_count >= 1`).
  - Destructive tools (`system_shutdown`) are rejected fail-closed at creation time by `SchedulePolicy`.
- **Diagnostics Fix Applied in T12:** `collect_system_diagnostics()` inspects `engine.is_running` / `_accepting_dispatches` cleanly, fixing the earlier false `STOPPED` status report when `SchedulerService` was active.

## 2. Proactive Monitoring -> HUD Integration (`T8 -> UI`)

- `MonitoringService` evaluates `SYSTEM_METRIC`, `APPLICATION`, `TASK_EXECUTION`, and `SCHEDULER_HEALTH` rules in bounded ticks without independent authority to execute `MEDIUM`/`HIGH`/`CRITICAL` state-changing actions.
- **Alert Routing Fix Applied in T12:**
  - `JarvisAssistant._handle_monitoring_notification()` tags forwarded monitoring payloads with `kind="monitoring_alert"`, and `_handle_reminder_due()` tags `kind="reminder"`.
  - Both `JarvisMainWindow._on_reminder_triggered` and `JarvisCompanionWindow._on_reminder_triggered` render monitoring alerts accurately (`JARVIS // MONITOR` and `MON [SEVERITY]`) rather than mislabeling them as reminders.
  - Both GUI windows cleanly unregister their listeners on close (`unregister_notification_listener`).
