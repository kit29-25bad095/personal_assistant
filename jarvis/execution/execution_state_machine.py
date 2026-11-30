"""Formal finite state machines for tasks and steps."""

from __future__ import annotations

import logging
from typing import Callable, Dict, List, Optional, Set

from jarvis.execution.execution_exceptions import InvalidStateTransitionError
from jarvis.execution.execution_models import StepExecutionState, TaskState

logger = logging.getLogger("jarvis.execution.state_machine")


# Valid legal transitions for TaskState
TASK_STATE_TRANSITIONS: Dict[TaskState, Set[TaskState]] = {
    TaskState.CREATED: {TaskState.VALIDATING, TaskState.CANCELLED},
    TaskState.VALIDATING: {TaskState.QUEUED, TaskState.FAILED, TaskState.CANCELLED},
    TaskState.QUEUED: {TaskState.RUNNING, TaskState.PAUSED, TaskState.CANCELLED, TaskState.EXPIRED},
    TaskState.RUNNING: {
        TaskState.WAITING_FOR_APPROVAL,
        TaskState.PAUSED,
        TaskState.COMPLETED,
        TaskState.FAILED,
        TaskState.CANCELLED,
        TaskState.RECOVERING,
    },
    TaskState.WAITING_FOR_APPROVAL: {
        TaskState.RUNNING,
        TaskState.PAUSED,
        TaskState.FAILED,
        TaskState.CANCELLED,
        TaskState.EXPIRED,
    },
    TaskState.PAUSED: {TaskState.RUNNING, TaskState.QUEUED, TaskState.CANCELLED},
    TaskState.RECOVERING: {TaskState.RUNNING, TaskState.PAUSED, TaskState.FAILED, TaskState.CANCELLED},
    TaskState.COMPLETED: set(),  # Terminal state
    TaskState.FAILED: {TaskState.RECOVERING, TaskState.QUEUED},  # May be retried or recovered
    TaskState.CANCELLED: set(),  # Terminal state
    TaskState.EXPIRED: set(),    # Terminal state
}


# Valid legal transitions for StepExecutionState
STEP_STATE_TRANSITIONS: Dict[StepExecutionState, Set[StepExecutionState]] = {
    StepExecutionState.PENDING: {StepExecutionState.READY, StepExecutionState.BLOCKED, StepExecutionState.CANCELLED, StepExecutionState.SKIPPED},
    StepExecutionState.READY: {StepExecutionState.RUNNING, StepExecutionState.WAITING_FOR_APPROVAL, StepExecutionState.BLOCKED, StepExecutionState.CANCELLED, StepExecutionState.SKIPPED},
    StepExecutionState.WAITING_FOR_APPROVAL: {StepExecutionState.RUNNING, StepExecutionState.BLOCKED, StepExecutionState.CANCELLED, StepExecutionState.FAILED},
    StepExecutionState.RUNNING: {
        StepExecutionState.SUCCEEDED,
        StepExecutionState.FAILED,
        StepExecutionState.CANCELLED,
        StepExecutionState.UNKNOWN_OUTCOME,
        StepExecutionState.WAITING_FOR_APPROVAL,
    },
    StepExecutionState.SUCCEEDED: set(),  # Terminal for this attempt
    StepExecutionState.FAILED: {StepExecutionState.READY, StepExecutionState.RUNNING},  # May be retried
    StepExecutionState.SKIPPED: set(),
    StepExecutionState.BLOCKED: {StepExecutionState.READY, StepExecutionState.CANCELLED},
    StepExecutionState.CANCELLED: set(),
    StepExecutionState.UNKNOWN_OUTCOME: {StepExecutionState.READY, StepExecutionState.FAILED},  # Requires human or verification intervention
}


class ExecutionStateMachine:
    """Enforces deterministic, legal state transitions across tasks and steps."""

    def __init__(self, on_transition: Optional[Callable[[str, Any, Any], None]] = None) -> None:
        self._on_transition = on_transition

    def transition_task(self, current: TaskState, target: TaskState, task_id: str = "") -> TaskState:
        """Validate and execute a task state transition."""
        if current == target:
            return current

        allowed = TASK_STATE_TRANSITIONS.get(current, set())
        if target not in allowed:
            msg = f"Invalid TaskState transition: '{current.value}' -> '{target.value}' for task '{task_id}'."
            logger.error(msg)
            raise InvalidStateTransitionError(msg)

        logger.debug(f"Task '{task_id}' transitioned: {current.value} -> {target.value}")
        if self._on_transition:
            try:
                self._on_transition(task_id, current, target)
            except Exception as exc:
                logger.warning(f"Error in task transition listener: {exc}")

        return target

    def transition_step(
        self,
        current: StepExecutionState,
        target: StepExecutionState,
        step_id: str = "",
        task_id: str = "",
    ) -> StepExecutionState:
        """Validate and execute an individual step state transition."""
        if current == target:
            return current

        allowed = STEP_STATE_TRANSITIONS.get(current, set())
        if target not in allowed:
            msg = (
                f"Invalid StepExecutionState transition: '{current.value}' -> '{target.value}' "
                f"for step '{step_id}' in task '{task_id}'."
            )
            logger.error(msg)
            raise InvalidStateTransitionError(msg)

        logger.debug(f"Step '{step_id}' ({task_id}) transitioned: {current.value} -> {target.value}")
        return target
