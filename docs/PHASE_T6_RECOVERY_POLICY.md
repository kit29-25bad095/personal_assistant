# PHASE T6 RECOVERY POLICY & CHECKPOINT RECONCILIATION
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Phase:** T6 — Durable Autonomous Task Execution Engine  
**Date:** December 1, 2026  

---

## 1. Crash Durability & Recovery Philosophy

The Personal J.A.R.V.I.S. execution engine operates on a local Windows 11 machine where power outages, user logoffs, process terminations, or system restarts can interrupt an in-flight autonomous plan.

**Core Recovery Rule:**
*Under no circumstances may the assistant blindly re-execute or replay interrupted actions upon application restart.*

Re-executing an interrupted file write, network request, or desktop keyboard simulation could duplicate destructive operations or corrupt user data.

---

## 2. Checkpoint Structure & Invariants

Checkpoints (`execution_checkpoints` table) are created transactionally:
1. Immediately upon task initialization.
2. After each confirmed, verified step success (`SUCCEEDED`).
3. Immediately when a task pauses or enters `WAITING_FOR_APPROVAL`.
4. Prior to entering a retry backoff sleep.
5. Immediately upon task terminal state (`COMPLETED`, `FAILED`, `CANCELLED`).

Each checkpoint captures:
- `checkpoint_id`: Unique identifier (`chk_<hex>`).
- `task_id` & `plan_id`: Task and plan correlation.
- `plan_version`: Current plan revision number.
- `task_state`: State at checkpoint time.
- `last_confirmed_step_id`: The ID of the last action proven to have completed successfully.
- `completed_step_ids`: JSON array of all succeeded steps.
- `pending_step_ids`: JSON array of un-executed steps.
- `failed_step_ids`: JSON array of failed steps.
- `blocked_step_ids`: JSON array of blocked steps.
- `step_records`: Full serialized state of every step record.
- `recovery_metadata`: Diagnostics detailing reason and context for checkpoint creation.

---

## 3. Reconciliation Algorithm upon Startup

When `ExecutionManager` initializes (or when `recover_interrupted_tasks()` is invoked):

1. **Scan Interrupted Tasks:**
   Query SQLite for any task where `state IN ('RUNNING', 'RECOVERING')`.
2. **Step Classification:**
   For each interrupted task, retrieve all associated step records. For any step currently marked `RUNNING`:
   - **Case A (Reversible / Read-Only):** If `is_reversible == True` and `has_external_effects == False`, mark the step as `FAILED` with failure type `TRANSIENT` and error: `"Application interrupted while step was running."`
   - **Case B (Irreversible / External Effects):** If `is_reversible == False` or `has_external_effects == True`, mark the step as `UNKNOWN_OUTCOME` with failure type `UNKNOWN_OUTCOME` and error: `"Application interrupted while step was running with external effects."`
3. **Task State Quarantine:**
   Transition the task from `RUNNING` to `PAUSED` (`is_paused = True`).
4. **Persist Recovery Checkpoint:**
   Create and persist a recovery checkpoint capturing the reconciled state and metadata `{"recovered_at": <timestamp>, "reason": "system_restart"}`.
5. **Emit Audit Event:**
   Emit `TASK_RECOVERING` event with previous and new states.
6. **User Notification:**
   Display task in the `ExecutionMonitorDialog` as `PAUSED` with recovery notice, requiring user intervention to review, retry, or cancel.
