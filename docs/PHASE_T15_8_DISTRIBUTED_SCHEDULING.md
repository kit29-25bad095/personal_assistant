# Phase T15 Gate 8: Distributed Scheduling and Multi-Device Task Coordination

## 1. Architecture & Hub–Worker Authority Model

Gate 8 adds Hub-authoritative, default-deny distributed scheduling (`jarvis/distributed/scheduling/`) on top of **T7 Scheduler**, **T11 CentralAuthorizationService**, **T15 Gate 5 Hub/Worker Security**, **T15 Gate 6 Remote Execution**, and **T15 Gate 3 mTLS Transport (`JARVIS-DIST/1.0`)**.

- **Authoritative Hub (`DistributedScheduleEngine` + `DistributedScheduleRepository`):**
  - Owns all `DistributedSchedule` definitions, recurrence progression, execution occurrences, dispatch attempts, misfire policies, approval checks, and audit trails.
  - Explicitly requires the user to choose a registered, `TRUSTED`, non-revoked worker node with the target declared capability. No automatic load balancing, autonomous worker selection, or silent fallback to alternate workers is permitted.
  - Rides on T7's single `SchedulerEngine` tick loop (optional tick hook) while reusing `TimezoneService` (Windows/IANA + DST resolution) and `RecurrenceEngine` (validated rules & bounded missed occurrence calculation).
- **Fail-Closed Worker (`make_distributed_schedule_worker_handler` -> `RemoteWorkerExecutor`):**
  - Never holds Hub schedule authority and cannot create, edit, pause, resume, or cancel Hub schedules.
  - Validates every incoming `SCHEDULE_DISPATCH` through Gate 3 mTLS peer identity, `EmergencyStop == CLEAR`, active `WorkerLease`, Gate 5 node/operation/args-bound `DistributedApprovalToken`, and registered `RemoteCapabilityRegistry` capabilities.

## 2. Schedule & Occurrence Lifecycle State Machines

### Schedule Status (`DistributedScheduleStatus`)
- `SCHEDULED` -> `DUE`, `PAUSED`, `CANCELLED`, `EXPIRED`
- `DUE` -> `DISPATCHING`, `PAUSED`, `CANCELLED`, `EXPIRED`
- `DISPATCHING` -> `RUNNING`, `COMPLETED`, `FAILED`, `CANCELLED`, `UNKNOWN_OUTCOME`, `SCHEDULED`
- `RUNNING` -> `COMPLETED`, `FAILED`, `CANCELLED`, `UNKNOWN_OUTCOME`, `SCHEDULED`
- `PAUSED` -> `SCHEDULED`, `CANCELLED`, `EXPIRED`
- `UNKNOWN_OUTCOME` -> `COMPLETED`, `FAILED`, `CANCELLED`, `SCHEDULED`
- Terminal states: `COMPLETED`, `FAILED`, `CANCELLED`, `EXPIRED` (`COMPLETED`/`FAILED`/`UNKNOWN_OUTCOME` transition back to `SCHEDULED` when recurring has next future occurrence).

### Occurrence Status (`DistributedOccurrenceStatus`)
Tracks exact execution certainty per scheduled run:
- `NOT_DISPATCHED` -> `DISPATCH_PENDING`, `SKIPPED`, `EXPIRED`, `CANCELLED`
- `DISPATCH_PENDING` -> `RECEIPT_RECEIVED`, `RUNNING`, `COMPLETED`, `FAILED`, `CANCELLED`, `UNKNOWN_OUTCOME`
- `RECEIPT_RECEIVED` -> `RUNNING`, `COMPLETED`, `FAILED`, `CANCELLED`, `UNKNOWN_OUTCOME`
- `RUNNING` -> `COMPLETED`, `FAILED`, `CANCELLED`, `UNKNOWN_OUTCOME`
- `UNKNOWN_OUTCOME` -> `COMPLETED`, `FAILED`, `CANCELLED`, `DISPATCH_PENDING` (only when reconciliation proves `TASK_NOT_FOUND` before worker receipt and retries remain!)

## 3. Idempotency, Misfire Policy, & Startup Recovery

- **Idempotency:** Each occurrence carries a unique deterministic `idempotency_key` (`sha256(schedule_id, scheduled_for_utc)`) enforced by `UNIQUE(idempotency_key)` in SQLite and passed cleanly into Gate 6 `RemoteTaskRequest.idempotency_key`.
- **Lost Receipts / Network Timeouts:** A dispatch timeout or disconnect transitions the occurrence to `UNKNOWN_OUTCOME` (`needs_reconciliation = 1`), **never** assuming failure or blindly retrying.
- **Reconciliation (`DistributedScheduleRecovery`):** Queries `SCHEDULE_STATUS_QUERY` on startup or explicit reconciliation. Terminal worker outcomes finalize Hub state cleanly without re-executing; `TASK_NOT_FOUND` confirms the request never reached worker durable storage.
- **Misfire Policies (`DistributedMisfirePolicy`):**
  - `SKIP`: Record missed occurrences as `SKIPPED` cleanly and advance to the next future run.
  - `RUN_ONCE`: Dispatch at most the latest valid missed occurrence when policy/deadline permits (never catches up multiple older runs in a burst).
  - `EXPIRE`: Mark missed occurrences `EXPIRED` and expire past-deadline schedules.

## 4. Security Boundaries

1. Disabled by default (`JarvisConfig.distributed_scheduling_enabled = False`).
2. A schedule definition is **never** an authorization token: authorization is re-evaluated at **dispatch time** via `HubDistributedAuthorizationService.evaluate_operation()` with `is_background=True` unless explicit fresh approval (`interactive_confirmed` + valid `t11_approval_token`) was bound.
3. Worker schedule mutations are permanently forbidden (`WORKER_SCHEDULE_MUTATION_FORBIDDEN`).
4. Any mismatch between persisted schedule `args_digest` and dispatch arguments aborts dispatch fail-closed.
5. `EmergencyStop` (`STOPPED` or `UNKNOWN`) immediately blocks schedule creation (when triggered if enforced), dispatch, and worker execution.

## 5. SQLite v8 -> v9 Migration & JARVIS-DIST/1.0 Wire Additions

- **Tables Added in `_apply_v9_migration_unlocked()`:**
  - `distributed_schedules`
  - `distributed_schedule_occurrences` (with `UNIQUE(idempotency_key)` and FK -> `distributed_schedules`)
  - `distributed_schedule_dispatch_attempts` (FK -> `distributed_schedule_occurrences`)
  - `distributed_schedule_history` (FK -> `distributed_schedules`)
- **Wire Message Types (`MessageType`):**
  - `SCHEDULE_DISPATCH`, `SCHEDULE_RECEIPT`, `SCHEDULE_STATUS_QUERY`, `SCHEDULE_STATUS_RESPONSE`, `SCHEDULE_CANCEL`, `SCHEDULE_CANCEL_ACK`.
