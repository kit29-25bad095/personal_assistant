# PHASE T7 SECURITY REVIEW & THREAT ANALYSIS
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Phase:** T7 — Advanced Persistent Scheduler  
**Date:** December 1, 2026  

---

## 1. Security Invariant: Scheduling Is Not Authorization

Creating a schedule persists a future intent to attempt a task; it **never** grants pre-authorization to bypass T4 `ComputerSafetyPolicy`, T5 `PlanningPolicy`, or T6 `ExecutionAuthorizer`.

---

## 2. Threat Controls Implemented

| Threat Vector | Mitigation Implemented in T7 | Verification |
| :--- | :--- | :--- |
| **Bypassing Approval via Recurring Schedule** | `ScheduleDispatcher` checks risk tier & `requires_approval`, flags HIGH-risk steps, and dispatches to T6 `ExecutionManager` which pauses in `WAITING_FOR_APPROVAL` and creates a single-use bound `ApprovalRequestRecord`. | Verified by `test_high_risk_requires_t6_approval_and_critical_rejected`. |
| **Critical / Destructive Unattended Actions** | `SchedulePolicy` prohibits `CRITICAL` risk schedules (`system_shutdown`, `system_restart`, `format_disk`, etc.) both at creation time and at dispatch time. | Verified by `test_high_risk_requires_t6_approval_and_critical_rejected`. |
| **Executing Disabled / Paused / Deleted Schedules** | `SchedulerEngine` checks `status = 'ACTIVE'`, and `ScheduleDispatcher.dispatch_occurrence` reloads the latest `ScheduleRecord` from SQLite and enforces `ScheduleState == ACTIVE` before calling T5/T6. | Verified by `test_disabled_paused_deleted_schedules_cannot_execute`. |
| **Tampered / Stale Stored Plans** | `ScheduleDispatcher` deserializes `linked_plan_json` and re-runs `TaskPlanner.plan_validator.validate(plan)` + `SchedulePolicy.validate_dispatch()` immediately prior to T6 submission; editing objective invalidates old plan snapshots and increments `version`. | Verified by `test_stale_or_tampered_plan_rejection`. |
| **Duplicate Occurrence Execution / Race Conditions** | `IdempotencyGuard` computes canonical slot keys and executes an atomic `BEGIN IMMEDIATE` claim enforcing SQLite `UNIQUE(idempotency_key)` constraint. | Verified by `test_idempotency_concurrent_claim_prevention`. |
| **Unbounded Catch-Up / DoS After Long Outage** | `MissedRunEvaluator` caps missed scan count, defaults non-LOW schedules to `SKIP_MISSED`, and bounds `CATCH_UP_BOUNDED` to `<= 5` (`max_catch_up_limit`). | Verified by `test_missed_run_skip_vs_run_once_vs_bounded_catchup`. |
| **Voice Time Hallucination** | `parse_natural_schedule()` explicitly marks requests lacking date or time as `is_ambiguous=True` and prompts the user instead of inventing execution timestamps. | Verified by `test_nl_schedule_parsing_and_ambiguity_handling`. |
| **Emergency Stop Bypass** | `SchedulerEngine.tick()`, worker threads, and `ScheduleDispatcher` check `EmergencyStop.is_stopped()` at every stage before touching T5 or T6. | Verified by `test_emergency_stop_blocks_scheduled_dispatch`. |
| **Credential / Token Leakage in Audit Logs** | `ScheduleEventEmitter` and `ScheduleRepository` pass metadata & tool inputs through `redact_sensitive_data()` prior to SQLite serialization. | Inherited & enforced across all persisted payloads. |

---

## 3. Delivery Guarantee Statement
J.A.R.V.I.S. provides **at-most-once occurrence claim & dispatch per slot** within SQLite transactional boundaries, and **conservative `UNKNOWN_OUTCOME` recovery** if a crash occurs after external side-effect dispatch begins. True exactly-once external physical UI/desktop execution cannot be guaranteed across sudden hardware power loss; uncertain executions require explicit human review before retry.
