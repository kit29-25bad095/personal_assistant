"""Core execution engine orchestrating the PLAN -> VALIDATE -> AUTHORIZE -> EXECUTE -> VERIFY -> CHECKPOINT lifecycle."""

from __future__ import annotations

import logging
import threading
import time
from typing import Dict, List, Optional

from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.execution.execution_authorization import ExecutionAuthorizer
from jarvis.execution.execution_checkpoint import CheckpointManager
from jarvis.execution.execution_events import ExecutionEventEmitter, ExecutionEventType
from jarvis.execution.execution_exceptions import (
    ApprovalExpiredError,
    EmergencyStopTriggeredError,
    ExecutionAuthorizationError,
    ExecutionLimitExceededError,
    InvalidStateTransitionError,
    TaskExecutionError,
    UnknownOutcomeError,
)
from jarvis.execution.execution_models import (
    FailureType,
    StepExecutionRecord,
    StepExecutionState,
    TaskExecutionRecord,
    TaskState,
)
from jarvis.execution.execution_policy import ExecutionPolicy
from jarvis.execution.execution_repository import ExecutionRepository
from jarvis.execution.execution_scheduler import ExecutionScheduler
from jarvis.execution.execution_state_machine import ExecutionStateMachine
from jarvis.execution.execution_verifier import ExecutionVerifier
from jarvis.execution.execution_worker import ExecutionWorker
from jarvis.execution.retry_policy import RetryPolicy
from jarvis.planner.models import TaskPlan

logger = logging.getLogger("jarvis.execution.engine")


class ExecutionEngine:
    """Master orchestrator executing a single TaskPlan sequentially with full verification and checkpoints."""

    def __init__(
        self,
        repository: ExecutionRepository,
        checkpoint_manager: CheckpointManager,
        authorizer: ExecutionAuthorizer,
        worker: ExecutionWorker,
        verifier: ExecutionVerifier,
        events: ExecutionEventEmitter,
        state_machine: ExecutionStateMachine,
        policy: ExecutionPolicy,
        retry_policy: Optional[RetryPolicy] = None,
        emergency_stop: Optional[EmergencyStop] = None,
    ) -> None:
        self.repository = repository
        self.checkpoints = checkpoint_manager
        self.authorizer = authorizer
        self.worker = worker
        self.verifier = verifier
        self.events = events
        self.state_machine = state_machine
        self.policy = policy
        self.retry_policy = retry_policy or RetryPolicy()
        self.emergency_stop = emergency_stop or EmergencyStop()

        self._pause_event = threading.Event()
        self._pause_event.set()  # Set means NOT paused
        self._cancel_flag = False

    def create_task_from_plan(self, plan: TaskPlan) -> TaskExecutionRecord:
        """Initialize task and step records in SQLite from a validated TaskPlan."""
        if len(plan.steps) > self.policy.max_steps_per_plan:
            raise ExecutionLimitExceededError(
                f"Plan step count ({len(plan.steps)}) exceeds policy maximum ({self.policy.max_steps_per_plan})."
            )

        task = TaskExecutionRecord(
            task_id=f"task_{plan.plan_id}",
            title=plan.summary or plan.objective.normalized_objective,
            objective=plan.objective.normalized_objective,
            plan_id=plan.plan_id,
            plan_version=plan.version,
            state=TaskState.CREATED,
            created_at=time.time(),
            updated_at=time.time(),
            attempt_count=0,
            metadata={"overall_risk": plan.risk_summary.overall_risk.value},
        )
        self.repository.save_task(task)

        # Create step execution records
        for step in plan.steps:
            step_record = StepExecutionRecord(
                step_id=step.step_id,
                task_id=task.task_id,
                sequence=step.sequence,
                title=step.title,
                tool_name=step.tool_name,
                tool_input=dict(step.tool_input),
                state=StepExecutionState.PENDING,
                attempt_count=0,
                max_retries=self.policy.max_retries_per_step,
                requires_approval=step.requires_approval,
                is_reversible=step.is_reversible,
                has_external_effects=step.has_external_effects,
                metadata={
                    "expected_outcome": step.expected_outcome,
                    "risk_level": step.risk_level.value,
                    "approval_reason": step.approval_reason,
                },
            )
            self.repository.save_step(step_record)

        self.events.emit(
            ExecutionEventType.TASK_CREATED,
            task_id=task.task_id,
            payload={"plan_id": plan.plan_id, "step_count": len(plan.steps)},
        )
        return task

    def execute_plan(self, plan: TaskPlan) -> TaskExecutionRecord:
        """Run the end-to-end execution loop for a validated plan."""
        task = self.repository.get_task(f"task_{plan.plan_id}")
        if not task:
            task = self.create_task_from_plan(plan)

        # Transition task to RUNNING along legal paths
        if task.state == TaskState.CREATED:
            task.state = self.state_machine.transition_task(task.state, TaskState.VALIDATING, task.task_id)
            self.repository.save_task(task)
            task.state = self.state_machine.transition_task(task.state, TaskState.QUEUED, task.task_id)
            self.repository.save_task(task)

        if task.state in (TaskState.QUEUED, TaskState.PAUSED, TaskState.WAITING_FOR_APPROVAL, TaskState.RECOVERING):
            task.state = self.state_machine.transition_task(task.state, TaskState.RUNNING, task.task_id)
            if not task.started_at:
                task.started_at = time.time()
            task.updated_at = time.time()
            self.repository.save_task(task)

        self.events.emit(
            ExecutionEventType.EXECUTION_STARTED,
            task_id=task.task_id,
            payload={"started_at": task.started_at},
        )

        scheduler = ExecutionScheduler(dependency_graph=plan.dependency_graph)
        last_confirmed_step_id: Optional[str] = None

        while True:
            # 1. Emergency stop check
            if self.emergency_stop.is_stopped():
                task.state = TaskState.FAILED
                task.error_message = "Execution halted by EmergencyStop."
                task.completed_at = time.time()
                self.repository.save_task(task)
                raise EmergencyStopTriggeredError("EmergencyStop is active. Halting plan execution.")

            # 2. Check cancellation
            if self._cancel_flag or task.is_cancelled:
                task.state = TaskState.CANCELLED
                task.completed_at = time.time()
                self.repository.save_task(task)
                self.events.emit(ExecutionEventType.TASK_CANCELLED, task_id=task.task_id)
                return task

            # 3. Check pause
            if not self._pause_event.is_set():
                task.state = TaskState.PAUSED
                task.is_paused = True
                self.repository.save_task(task)
                self.events.emit(ExecutionEventType.TASK_PAUSED, task_id=task.task_id)
                logger.info(f"Task '{task.task_id}' paused. Waiting for resume signal.")
                self._pause_event.wait()
                if self._cancel_flag:
                    continue
                task.state = TaskState.RUNNING
                task.is_paused = False
                self.repository.save_task(task)
                self.events.emit(ExecutionEventType.TASK_RESUMED, task_id=task.task_id)

            # 4. Check total execution duration ceiling
            if (time.time() - task.started_at) > self.policy.max_total_execution_seconds:
                task.state = TaskState.FAILED
                task.error_message = f"Execution exceeded maximum duration ({self.policy.max_total_execution_seconds}s)."
                task.completed_at = time.time()
                self.repository.save_task(task)
                raise ExecutionLimitExceededError(task.error_message)

            # 5. Determine eligible steps
            steps = self.repository.get_steps_for_task(task.task_id)
            eligible_steps = scheduler.get_eligible_steps(steps)
            # Persist any state changes made by scheduler (e.g. marking blocked steps)
            for s in steps:
                if s.state == StepExecutionState.BLOCKED:
                    self.repository.save_step(s)

            if not eligible_steps:
                # No steps ready. Are all finished?
                all_succeeded = all(s.state == StepExecutionState.SUCCEEDED for s in steps)
                any_failed = any(
                    s.state in (StepExecutionState.FAILED, StepExecutionState.UNKNOWN_OUTCOME) for s in steps
                )
                any_blocked = any(s.state == StepExecutionState.BLOCKED for s in steps)

                if all_succeeded:
                    # Final task verification
                    verified, details = self.verifier.verify_final_task(
                        steps, plan.expected_final_outcome
                    )
                    if verified:
                        task.state = self.state_machine.transition_task(
                            task.state, TaskState.COMPLETED, task.task_id
                        )
                        task.completed_at = time.time()
                        task.progress_percentage = 100.0
                        task.final_outcome = details
                        self.repository.save_task(task)

                        self.checkpoints.create_checkpoint(
                            task=task,
                            steps=steps,
                            last_confirmed_step_id=last_confirmed_step_id,
                        )
                        self.events.emit(
                            ExecutionEventType.TASK_COMPLETED,
                            task_id=task.task_id,
                            payload={"outcome": details},
                        )
                        return task
                    else:
                        task.state = self.state_machine.transition_task(
                            task.state, TaskState.FAILED, task.task_id
                        )
                        task.error_message = f"Final verification failed: {details}"
                        task.completed_at = time.time()
                        self.repository.save_task(task)
                        self.events.emit(
                            ExecutionEventType.TASK_FAILED,
                            task_id=task.task_id,
                            payload={"error": task.error_message},
                        )
                        return task

                if any_failed or any_blocked:
                    task.state = self.state_machine.transition_task(
                        task.state, TaskState.FAILED, task.task_id
                    )
                    task.error_message = "One or more dependent steps failed or became blocked."
                    task.completed_at = time.time()
                    self.repository.save_task(task)
                    self.events.emit(
                        ExecutionEventType.TASK_FAILED,
                        task_id=task.task_id,
                        payload={"error": task.error_message},
                    )
                    return task

                break

            # 6. Execute next eligible step sequentially
            current_step = eligible_steps[0]
            task.current_step_id = current_step.step_id
            self.repository.save_task(task)

            # Check authorization / approval requirement
            is_authorized = self.authorizer.check_authorization(
                task, current_step, current_step.tool_name or "", current_step.tool_input
            )
            if not is_authorized:
                # Transition to WAITING_FOR_APPROVAL
                task.state = self.state_machine.transition_task(
                    task.state, TaskState.WAITING_FOR_APPROVAL, task.task_id
                )
                current_step.state = StepExecutionState.WAITING_FOR_APPROVAL
                self.repository.save_task(task)
                self.repository.save_step(current_step)

                # Create approval request
                risk_lvl = current_step.metadata.get("risk_level", "HIGH")
                desc = current_step.title
                consequence = current_step.metadata.get("expected_outcome", "Executes sensitive desktop action")
                self.authorizer.create_approval_request(
                    task=task,
                    step=current_step,
                    action_description=desc,
                    risk_level=risk_lvl,
                    expected_consequence=consequence,
                    timeout_seconds=self.policy.approval_timeout_seconds,
                )
                logger.info(f"Task '{task.task_id}' paused awaiting approval for step '{current_step.step_id}'.")
                return task

            # Consume approval token if one was granted
            if current_step.approval_token and current_step.approval_granted:
                self.authorizer.consume_approval(current_step.approval_token, task, current_step)

            # Execute step through worker
            step_record = self.worker.execute_step(task, current_step)
            self.repository.save_step(step_record)

            if step_record.state == StepExecutionState.SUCCEEDED:
                last_confirmed_step_id = step_record.step_id
                # Checkpoint after confirmed successful step
                self.checkpoints.create_checkpoint(
                    task=task,
                    steps=self.repository.get_steps_for_task(task.task_id),
                    last_confirmed_step_id=last_confirmed_step_id,
                )
            else:
                # Step failed or has unknown outcome. Evaluate retry policy.
                if self.retry_policy.is_retryable(step_record):
                    backoff = self.retry_policy.calculate_backoff(step_record.attempt_count)
                    logger.info(
                        f"Retrying step '{step_record.step_id}' (attempt {step_record.attempt_count}) in {backoff}s."
                    )
                    self.events.emit(
                        ExecutionEventType.STEP_RETRY,
                        task_id=task.task_id,
                        step_id=step_record.step_id,
                        payload={"attempt": step_record.attempt_count, "backoff": backoff},
                    )
                    time.sleep(backoff)
                    step_record.state = StepExecutionState.READY
                    self.repository.save_step(step_record)
                    continue
                else:
                    logger.error(f"Step '{step_record.step_id}' failed permanently or unknown outcome.")
                    # Mark any dependent steps blocked
                    remaining_steps = self.repository.get_steps_for_task(task.task_id)
                    scheduler.get_eligible_steps(remaining_steps)
                    for s in remaining_steps:
                        if s.state == StepExecutionState.BLOCKED:
                            self.repository.save_step(s)

                    task.state = self.state_machine.transition_task(task.state, TaskState.FAILED, task.task_id)
                    task.error_message = step_record.error_message
                    task.completed_at = time.time()
                    self.repository.save_task(task)
                    self.checkpoints.create_checkpoint(
                        task=task,
                        steps=self.repository.get_steps_for_task(task.task_id),
                        last_confirmed_step_id=last_confirmed_step_id,
                    )
                    self.events.emit(
                        ExecutionEventType.TASK_FAILED,
                        task_id=task.task_id,
                        payload={"error": task.error_message},
                    )
                    return task

            # Update progress
            all_steps = self.repository.get_steps_for_task(task.task_id)
            done_count = sum(1 for s in all_steps if s.state == StepExecutionState.SUCCEEDED)
            task.progress_percentage = (done_count / len(all_steps)) * 100.0 if all_steps else 0.0
            task.updated_at = time.time()
            self.repository.save_task(task)

        return task

    def pause(self) -> None:
        """Signal cooperative pause."""
        self._pause_event.clear()

    def resume(self) -> None:
        """Signal cooperative resume."""
        self._pause_event.set()

    def cancel(self) -> None:
        """Signal cooperative cancellation."""
        self._cancel_flag = True
        self._pause_event.set()
