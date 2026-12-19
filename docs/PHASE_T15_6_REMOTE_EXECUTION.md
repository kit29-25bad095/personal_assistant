# Phase T15 Gate 6: Controlled Remote Worker Execution Architecture

## 1. Pre-Implementation Audit Findings & Integration Strategy

Audit of the `790f259` (`main`) codebase verified all 357 baseline tests passing (`exit code 0`):

- **Security & Authorization (`jarvis/distributed/security/`, `jarvis/security/`):** `HubDistributedAuthorizationService` enforces T11 `CentralAuthorizationService`, capability risk-tier floors, and Ed25519-signed node/operation/argument-bound `DistributedApprovalToken`s. `WorkerSecurityBoundary` independently verifies Hub identity, `WorkerLease`, monotonic `EmergencyStop`, replay prevention, `SecurityGate`, and resource prefixes. Gate 6 strictly routes every remote task through both boundaries without creating a parallel authorization engine.
- **Durable Execution Conventions (`jarvis/execution/`):** T6 defines formal FSMs (`execution_state_machine.py`), explicit failure taxonomy (`UNKNOWN_OUTCOME`, `TIMEOUT`, `EMERGENCY_STOP`), idempotency awareness, and SQLite transactional state tracking. Rather than overloading T6 local `TaskPlan` steps with network semantics, Gate 6 introduces a dedicated typed `RemoteTaskRequest` / `RemoteExecutionReceipt` execution package (`jarvis/distributed/execution/`) that reuses T6 FSM and reconciliation guarantees, T8 `SystemMetricsCollector` and `NotificationDispatcher`, and T11 `validate_approved_path` / `redact_text`.
- **Transport & Configuration (`jarvis/distributed/transport/`, `jarvis/config.py`):** `JARVIS-DIST/1.0` frames payloads over mutual TLS 1.3 with bounded frame/depth/string limits (`MAX_FRAME_BYTES = 262_144`, `MAX_STRING_VALUE_CHARS = 4096`) and replay protection. All remote execution and distributed transport settings remain disabled by default.

## 2. Core Principles

1. **Zero Unrestricted Execution:** Arbitrary shell, PowerShell, Python `eval`/`exec`, arbitrary executables, unrestricted file I/O, and privilege escalation remain permanently prohibited.
2. **Worker Explicit Catalog Authority:** Workers execute ONLY capabilities registered in local `RemoteCapabilityRegistry` and enabled in local `RemoteExecutionConfig`; Hub assertions never grant execution rights.
3. **Strict Validation Before Handler Execution:** Workers execute a mandatory 24-step ordered validation pipeline before invoking any registered capability handler.
4. **No Blind Retries:** Non-idempotent tasks preserve `UNKNOWN_OUTCOME` on receipt loss until explicit `TASK_STATUS_QUERY` reconciliation.

## 3. Component Topology

- `jarvis/distributed/execution/models.py`: `RemoteExecutionConfig`, `RemoteTaskState` (13-state FSM), `RemoteCapabilitySpec`, `RemoteTaskRequest`, `RemoteExecutionReceipt`, `RemoteTaskCancelRequest`, `RemoteTaskStatusQuery`, `RemoteTaskStatusResponse`.
- `jarvis/distributed/execution/capability_registry.py`: `RemoteCapabilityRegistry` + initial 5 safe capabilities (`worker.get_status`, `worker.get_resource_snapshot`, `worker.list_allowed_files`, `worker.read_allowed_file`, `worker.show_notification`).
- `jarvis/distributed/execution/repository.py`: `DistributedTaskRepository` backed by SQLite schema `v7` (`distributed_remote_tasks`, `distributed_task_idempotency`).
- `jarvis/distributed/execution/worker_executor.py`: `RemoteWorkerExecutor` enforcing the 24-step validation pipeline, bounded queue & thread pool, cooperative cancellation, lease/EmergencyStop polling, and idempotency/receipt persistence.
- `jarvis/distributed/execution/hub_coordinator.py`: `DistributedTaskCoordinator` targeting an explicit single worker, binding args to Gate 5 `DistributedApprovalToken`, dispatching over mTLS 1.3, cancelling tasks, and reconciling `UNKNOWN_OUTCOME` receipts.
