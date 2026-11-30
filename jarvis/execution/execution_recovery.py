"""Crash recovery, orphaned task reconciliation, and safe restart policy."""

from __future__ import annotations

import logging
import time
from typing import List, Optional

from jarvis.execution.execution_checkpoint import CheckpointManager
from jarvis.execution.execution_events import ExecutionEventEmitter, ExecutionEventType
from jarvis.execution.execution_models import (
    FailureType,
    StepExecutionRecord,
    StepExecutionState,
    TaskExecutionRecord,
    TaskState,
)
from jarvis.execution.execution_repository import ExecutionRepository

logger = logging.getLogger("jarvis.execution.recovery")


class ExecutionRecoveryManager:
    """Detects interrupted tasks across application restarts and reconciles their state."""

    def __init__(
        self,
        repository: ExecutionRepository,
        checkpoint_manager: CheckpointManager,
        events: ExecutionEventEmitter,
    ) -> None:
        self.repository = repository
        self.checkpoint_manager = checkpoint_manager
        self.events = events

    def recover_interrupted_tasks(self) -> List[TaskExecutionRecord]:
        """Scan SQLite for tasks left in RUNNING or RECOVERING state and safely reconcile them."""
        interrupted_states = [TaskState.RUNNING, TaskState.RECOVERING]
        recovered = []

        for state in interrupted_states:
            tasks = self.repository.list_tasks(state=state, limit=100)
            for task in tasks:
                logger.warning(f"Reconciling interrupted task '{task.task_id}' (state: {task.state.value}).")
                chk = self.checkpoint_manager.get_latest_checkpoint(task.task_id)

                steps = self.repository.get_steps_for_task(task.task_id)
                # Find step that was running during shutdown
                for step in steps:
                    if step.state == StepExecutionState.RUNNING:
                        if step.has_external_effects or not step.is_reversible:
                            step.state = StepExecutionState.UNKNOWN_OUTCOME
                            step.failure_type = FailureType.UNKNOWN_OUTCOME
                            step.error_message = "Application interrupted while step was running with external effects."
                        else:
                            step.state = StepExecutionState.FAILED
                            step.failure_type = FailureType.TRANSIENT
                            step.error_message = "Application interrupted while step was running."
                        self.repository.save_step(step)

                # Move task to PAUSED so it does NOT resume blindly
                task.state = TaskState.PAUSED
                task.is_paused = True
                task.error_message = "Task paused following system restart reconciliation."
                task.updated_at = time.time()
                self.repository.save_task(task)

                # Save a recovery checkpoint
                self.checkpoint_manager.create_checkpoint(
                    task=task,
                    steps=steps,
                    last_confirmed_step_id=chk.last_confirmed_step_id if chk else None,
                    recovery_metadata={"recovered_at": time.time(), "reason": "system_restart"},
                )

                self.events.emit(
                    ExecutionEventType.TASK_RECOVERING,
                    task_id=task.task_id,
                    status="RECOVERED",
                    payload={"previous_state": state.value, "new_state": TaskState.PAUSED.value},
                )
                recovered.append(task)

        return recovered
