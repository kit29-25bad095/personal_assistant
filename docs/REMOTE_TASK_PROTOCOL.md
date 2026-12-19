# Remote Task Protocol (`JARVIS-DIST/1.0` Gate 6)

## 1. Protocol Message Types

Extended inside `jarvis/distributed/transport/protocol.py` (`MessageType`):
- `TASK_SUBMIT`: Hub -> Worker carrying `RemoteTaskRequest` + embedded Gate 5 `DistributedApprovalToken` wire payload.
- `TASK_RECEIPT`: Worker -> Hub carrying structured `RemoteExecutionReceipt` (sanitized error/output, SHA-256 `result_digest`, audit event ID, timestamps).
- `TASK_CANCEL`: Hub -> Worker carrying `RemoteTaskCancelRequest` (`hub_id`, `worker_node_id`, `task_id`, `reason`).
- `TASK_STATUS_QUERY`: Hub -> Worker carrying `RemoteTaskStatusQuery` for crash/`UNKNOWN_OUTCOME` reconciliation.
- `TASK_STATUS_RESPONSE`: Worker -> Hub carrying `RemoteTaskStatusResponse` (`found`, `state`, optional recovered `RemoteExecutionReceipt`).

## 2. Typed `RemoteTaskRequest`

Fields validated before dispatch (`validate_structure()`):
`protocol_version`, `task_id`, `correlation_id`, `hub_id`, `worker_node_id`, `capability_id`, `capability_version`, `operation_id`, `resource`, `arguments`, `args_digest` (must equal `canonical_args_digest(arguments)`), `approval_token`, `created_at_utc`, `expires_at_utc`, `requested_timeout_seconds`, `idempotency_key`.

## 3. Execution State Machine (`RemoteTaskState`)

All transitions are validated centrally via `validate_remote_task_transition()` and persisted transactionally in SQLite (`distributed_remote_tasks`):
- Pre-execution & Active states: `CREATED`, `RECEIVED`, `VALIDATING`, `AUTHORIZED`, `QUEUED`, `RUNNING`, `CANCEL_REQUESTED`
- Reconciliation state: `UNKNOWN_OUTCOME` -> transitions ONLY to `COMPLETED`, `FAILED`, `CANCELLED`, `TIMED_OUT`, or `REJECTED` after `TASK_STATUS_QUERY` reconciliation
- Terminal states: `COMPLETED`, `FAILED`, `CANCELLED`, `TIMED_OUT`, `REJECTED`

## 4. Configuration Defaults (`RemoteExecutionConfig` / `JarvisConfig`)

- `remote_execution_enabled = False` (disabled by default; offline single-device mode unchanged)
- `remote_execution_allowed_workers_str = ""` (explicit UUID allowlist required)
- `remote_execution_enabled_capabilities_str = "worker.get_status,worker.get_resource_snapshot"`
- `remote_execution_max_concurrent = 2` (max 8)
- `remote_execution_max_queue_size = 8` (max 64)
- `remote_execution_default_timeout = 10.0s`, `max_timeout = 30.0s`
- `remote_execution_max_input_bytes = 16384`, `max_output_bytes = 32768`
- `remote_execution_allowed_roots_str = ""` (fail-closed until configured)
- `remote_execution_allowed_extensions_str = ".txt,.md,.json,.log,.csv"`
