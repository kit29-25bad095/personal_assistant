# Remote Task Idempotency & `UNKNOWN_OUTCOME` Recovery

## 1. Idempotency Enforcement (`distributed_task_idempotency`)

Implemented across `DistributedTaskRepository` (SQLite schema v7), `DistributedTaskCoordinator` (Hub), and `RemoteWorkerExecutor` (Worker):

- Unique key: `(scope_key, idempotency_key)` where `scope_key = "{role}:{hub_id}:{worker_node_id}:{capability_id}"`.
- **Idempotent Operations (`is_idempotent=True`):**
  - If a previously `COMPLETED` verified receipt exists for the same `(scope_key, idempotency_key)` and exact `args_digest`, both Hub and Worker return the cached verified `RemoteExecutionReceipt` after security validation without re-executing the capability handler.
  - Reusing the same `idempotency_key` with different `arguments` (`args_digest` mismatch) is rejected with `IDEMPOTENCY_ARGS_MISMATCH`.
- **Non-Idempotent Operations (`is_idempotent=False`, e.g., `worker.show_notification`):**
  - Duplicate submissions on Hub or Worker are rejected with `DUPLICATE_NON_IDEMPOTENT_REQUEST` / `RemoteTaskRejectedError`.
  - Records survive Hub and Worker restarts via SQLite `distributed_task_idempotency`.

## 2. Connection Failure & `UNKNOWN_OUTCOME` Reconciliation

Never infer that a dropped socket or timeout meant the operation did not run:

1. **Network Drop / Timeout During Dispatch (`DistributedTaskCoordinator`):**
   - Catches `TransportDisconnectedError`, `TransportTimeoutError`, `TimeoutError`, `ConnectionError`, `OSError`.
   - Transitions Hub task -> `UNKNOWN_OUTCOME` (`needs_reconciliation=1`), audits `remote_exec.unknown_outcome`, and refuses blind retries.
2. **Process Crash / Restart (`recover_incomplete_on_startup()`):**
   - In-flight `AUTHORIZED`/`QUEUED`/`RUNNING`/`CANCEL_REQUESTED` rows transition cleanly to `UNKNOWN_OUTCOME` (`PROCESS_INTERRUPTED`) on startup.
3. **Explicit Reconciliation (`reconcile_task(task_id)` -> `TASK_STATUS_QUERY`):**
   - Hub queries `RemoteWorkerExecutor.query_task_status()`.
   - If worker reports `TASK_NOT_FOUND`: task dropped *before* worker ingestion -> Hub transitions `UNKNOWN_OUTCOME -> FAILED` (`LOST_BEFORE_WORKER_RECEIPT`).
   - If worker reports terminal receipt (e.g., `COMPLETED` because connection dropped after execution before receipt delivery): Hub recovers exact `RemoteExecutionReceipt` -> `COMPLETED` **without re-executing**.
