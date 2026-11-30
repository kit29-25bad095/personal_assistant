# PHASE T6 ARCHITECTURE SPECIFICATION
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Phase:** T6 — Durable Autonomous Task Execution Engine  
**Date:** December 1, 2026  

---

## 1. Architectural Principles

1. **Plan Invariance:** Execution never creates, amends, or invents tasks on the fly via LLM prompt generation. It executes solely validated `TaskPlan` structures produced by Phase T5.
2. **Explicit Finite State Machines:** All task and step states are governed by formal transition tables. Invalid jumps raise `InvalidStateTransitionError` immediately.
3. **Point-of-Action Reauthorization:** Approvals are not global permissions. Every sensitive step requires a cryptographically unique approval token bound to `(task_id, step_id, plan_id, plan_version)`.
4. **Crash Durability via Checkpointing:** Every meaningful state change and successful step execution commits an immutable snapshot to SQLite Write-Ahead Logging.
5. **No Blind Replay:** If an action with external side effects is interrupted by crash or shutdown, it is marked `UNKNOWN_OUTCOME` and placed into `PAUSED` requiring explicit human or verification intervention before retrying.

---

## 2. Component Architecture & Data Flow

```
+---------------------------------------------------------------------------------------------------+
|                                        USER INTERFACES                                            |
|   +-------------------------------------+           +-----------------------------------------+   |
|   |         PySide6 Companion           |           |         Execution Monitor Dialog        |   |
|   |  - QuickActionTray ("⚡ TASKS")      |           |  - Real-time task progress table        |   |
|   |  - Emergency Stop Button ("🛑 ABORT")|           |  - Pause / Resume / Cancel controls     |   |
|   +-------------------------------------+           |  - Approve / Reject pending actions     |   |
|                                                     +-----------------------------------------+   |
+---------------------------------------------------------------------------------------------------+
                                                  |
                                                  v
+---------------------------------------------------------------------------------------------------+
|                                        JarvisAssistant                                            |
|                               (Facilitates execute_plan API)                                      |
+---------------------------------------------------------------------------------------------------+
                                                  |
                                                  v
+---------------------------------------------------------------------------------------------------+
|                                       ExecutionManager                                            |
|       - Thread lifecycle coordination (max 5 active tasks, max 2 concurrent workers)              |
|       - Task recovery on startup                                                                  |
|       - API Facade: pause_task(), resume_task(), cancel_task(), approve_action(), reject_action() |
+---------------------------------------------------------------------------------------------------+
                                                  |
                                                  v
+---------------------------------------------------------------------------------------------------+
|                                        ExecutionEngine                                            |
|  Loop:                                                                                            |
|   1. Check EmergencyStop -> if active, abort.                                                     |
|   2. Check Pause/Cancel flags -> suspend or terminate.                                            |
|   3. Query ExecutionScheduler for eligible steps (prereqs == SUCCEEDED).                          |
|   4. If no eligible steps: verify all completed -> mark COMPLETED or FAILED.                      |
|   5. Validate Authorization via ExecutionAuthorizer:                                              |
|      - If requires approval: create token, pause task, transition to WAITING_FOR_APPROVAL.        |
|      - If approved: consume token, verify binding integrity.                                      |
|   6. Dispatch to ExecutionWorker:                                                                 |
|      - Check disallowed tools policy.                                                             |
|      - Invoke ToolRegistry.execute(tool_name, tool_input).                                        |
|   7. Verify step result via ExecutionVerifier:                                                    |
|      - If valid: mark SUCCEEDED, create checkpoint via CheckpointManager.                          |
|      - If failed: evaluate RetryPolicy (backoff, attempt ceilings, reject unknown outcomes).      |
|      - If permanent failure: mark task FAILED, mark dependent steps BLOCKED.                      |
+---------------------------------------------------------------------------------------------------+
         |                         |                         |                         |
         v                         v                         v                         v
+------------------+     +-------------------+     +-------------------+     +------------------+
| ExecutionWorker  |     |ExecutionAuthorizer|     | CheckpointManager |     |ExecutionScheduler|
| - Tool execution |     | - SecurityGate    |     | - Snapshots       |     | - DAG traversal  |
| - Emergency stop |     | - Token lifecycle |     | - SQLite WAL      |     | - Kahn's sort    |
| - Latency track  |     | - Expiration      |     | - Recovery meta   |     | - Auto-blocking  |
+------------------+     +-------------------+     +-------------------+     +------------------+
         |                         |                         |                         |
         +-------------------------+-------------------------+-------------------------+
                                                  |
                                                  v
+---------------------------------------------------------------------------------------------------+
|                                       ExecutionRepository                                         |
|  - execution_tasks (Master lifecycle, status, timestamps, outcome)                                |
|  - execution_steps (Step status, attempts, duration, results, failure type)                       |
|  - execution_checkpoints (Immutable state snapshots, step index lists)                           |
|  - execution_approvals (Cryptographic tokens, bindings, status, expiration)                       |
|  - execution_events (Audit log with recursive [REDACTED] credential masking)                      |
+---------------------------------------------------------------------------------------------------+
```

---

## 3. Explicit Lifecycle State Machines

### 3.1 Task Lifecycle (`TaskState`)
- `CREATED`: Task instantiated in SQLite from validated plan.
- `VALIDATING`: Pre-flight consistency and limit checks.
- `QUEUED`: Ready to begin execution loop.
- `RUNNING`: Actively executing eligible steps.
- `WAITING_FOR_APPROVAL`: Paused awaiting user confirmation for a sensitive step.
- `PAUSED`: User or recovery requested execution hold.
- `RECOVERING`: Reconciling interrupted task state after crash.
- `COMPLETED`: Terminal state. All required steps succeeded and final verification passed.
- `FAILED`: Terminal state (unless manually retried). One or more steps failed permanently.
- `CANCELLED`: Terminal state. Aborted by user request.
- `EXPIRED`: Terminal state. Approval window or execution duration ceiling timed out.

### 3.2 Step Lifecycle (`StepExecutionState`)
- `PENDING`: Awaiting prerequisites or sequence turn.
- `READY`: All DAG dependencies satisfied; ready for execution.
- `RUNNING`: Currently invoking tool in worker.
- `WAITING_FOR_APPROVAL`: Sensitive action awaiting user approval token.
- `SUCCEEDED`: Executed and verified successfully.
- `FAILED`: Execution or verification failed.
- `SKIPPED`: Explicitly bypassed by conditional execution or replanning.
- `BLOCKED`: Upstream prerequisite failed; cannot execute.
- `CANCELLED`: Aborted due to plan or task cancellation.
- `UNKNOWN_OUTCOME`: Interrupted action with potential external side effects; cannot determine if executed.
