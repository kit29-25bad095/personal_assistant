# Phase T13 — Scheduler & Monitoring Reliability Validation

## 1. Scheduler Reliability (`test_scheduler_reliability.py`)

- **Simultaneous Due Schedules & Idempotency:** 8 simultaneous due schedules fired cleanly on first `tick()` (`8/8` executed once); immediate repeat `tick()` yielded 0 duplicate dispatches.
- **DST & Bounded Catch-Up:** Scheduled daily `America/New_York` 02:30 job across Spring-Forward jump of 4+ days bounded catch-up strictly to `max_catch_up=2` instead of triggering an unbounded burst.
- **Fire-Time Policy & EmergencyStop Enforcement:**
  - Background schedules requiring approval paused safely in `WAITING_FOR_APPROVAL` with 0 unapproved tool executions.
  - Active `EmergencyStop` halted scheduler evaluation immediately (`tick()` returned `[]`).

## 2. Monitoring Reliability (`test_monitoring_reliability.py`)

- **Configured Bounds Enforced:** Creating 40 monitors succeeded; 41st monitor rejected (`MonitorPolicyViolationError`); `sample_interval_seconds=0.1` (< `2.0s` min) rejected.
- **Sensor Exception Isolation:** Raising `OSError` inside `SystemMetricsCollector` degraded cleanly without crashing evaluation loop or triggering false alerts.
- **Sustained Threshold, Hysteresis & Cooldown:** Short spike did not trigger prematurely; sustained violation across `duration_seconds=5.0` triggered once; subsequent ticks inside `cooldown_seconds=60.0` suppressed alert flood cleanly.
- **Restart Continuity & Privilege Boundary:** Recreated `MonitoringService` loaded existing rules and alert history from SQLite WAL; `monitoring_advisory` attempts on destructive tools (`fs_delete`) denied fail-closed by `CentralAuthorizationService`.
