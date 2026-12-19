# Remote Task Cancellation & EmergencyStop Preemption

## 1. Cooperative Cancellation (`TASK_CANCEL`)

Implemented via `DistributedTaskCoordinator.cancel_task()` and `RemoteWorkerExecutor.request_cancel()`:

1. Worker verifies `sender_node_id == hub_id` and `task.hub_id == hub_id` (`INVALID_HUB_IDENTITY` otherwise).
2. If task already reached a terminal state (`COMPLETED`, `FAILED`, `CANCELLED`, `TIMED_OUT`, `REJECTED`), worker returns `ALREADY_TERMINAL` and **never** claims `CANCELLED`.
3. If `supports_cancellation == False` (e.g., non-interruptible short operation or side-effect notification), worker returns `CANCELLATION_UNSUPPORTED` rather than fabricating cancellation.
4. For cancellable tasks, worker transitions `QUEUED`/`RUNNING` -> `CANCEL_REQUESTED`, sets `ctx.cancel_event`, waits up to `cancellation_grace_seconds`, transitions cleanly to `CANCELLED`, and records audit event `remote_exec.cancel_requested` + `remote_exec.cancelled`.

## 2. EmergencyStop Precedence

- `EmergencyStop` overrides all queued, running, and cancelling tasks immediately:
  - Worker refuses to accept queued tasks once `boundary.emergency_stop_state != "CLEAR"`.
  - Worker thread exits cleanly (`REJECTED` / `CANCELLED`, `EMERGENCY_STOP_ABORTED`) if `EmergencyStop` activates while waiting in queue or during execution.
  - Long-running handlers poll `ctx.check_safe_to_continue()`, checking `cancel_event`, execution deadline, `WorkerSecurityBoundary.emergency_stop_state`, and `WorkerLease` expiration simultaneously.
  - Reconnecting or presenting a lease whose `emergency_stop_generation <= _last_stop_generation` never clears a halted worker (`EmergencyStopStateError`).
