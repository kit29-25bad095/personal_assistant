"""Checkpoint creation, state recovery, and snapshot coordination."""

from __future__ import annotations

import logging
import time
import uuid
from typing import Dict, List, Optional

from jarvis.execution.execution_events import ExecutionEventEmitter, ExecutionEventType
from jarvis.execution.execution_models import (
    ExecutionCheckpoint,
    StepExecutionRecord,
    StepExecutionState,
    TaskExecutionRecord,
    TaskState,
)
from jarvis.execution.execution_repository import ExecutionRepository

logger = logging.getLogger("jarvis.execution.checkpoint")


class CheckpointManager:
    """Manages creation, persistence, and retrieval of execution checkpoints."""

    def __init__(self, repository: ExecutionRepository, event_emitter: ExecutionEventEmitter) -> None:
        self.repository = repository
        self.events = event_emitter

    def create_checkpoint(
        self,
        task: TaskExecutionRecord,
        steps: List[StepExecutionRecord],
        last_confirmed_step_id: Optional[str] = None,
        recovery_metadata: Optional[Dict] = None,
    ) -> ExecutionCheckpoint:
        """Capture and persist an immutable execution checkpoint."""
        completed_step_ids = [s.step_id for s in steps if s.state == StepExecutionState.SUCCEEDED]
        pending_step_ids = [s.step_id for s in steps if s.state in (StepExecutionState.PENDING, StepExecutionState.READY)]
        failed_step_ids = [s.step_id for s in steps if s.state == StepExecutionState.FAILED]
        blocked_step_ids = [s.step_id for s in steps if s.state == StepExecutionState.BLOCKED]

        step_records_dict = {s.step_id: s.to_dict() for s in steps}

        checkpoint = ExecutionCheckpoint(
            checkpoint_id=f"chk_{uuid.uuid4().hex[:12]}",
            task_id=task.task_id,
            plan_id=task.plan_id,
            plan_version=task.plan_version,
            task_state=task.state,
            last_confirmed_step_id=last_confirmed_step_id,
            completed_step_ids=completed_step_ids,
            pending_step_ids=pending_step_ids,
            failed_step_ids=failed_step_ids,
            blocked_step_ids=blocked_step_ids,
            step_records=step_records_dict,
            timestamp=time.time(),
            recovery_metadata=recovery_metadata or {},
        )

        self.repository.save_checkpoint(checkpoint)
        task.checkpoint_id = checkpoint.checkpoint_id
        self.repository.save_task(task)

        self.events.emit(
            event_type=ExecutionEventType.CHECKPOINT_SAVED,
            task_id=task.task_id,
            step_id=last_confirmed_step_id,
            payload={
                "checkpoint_id": checkpoint.checkpoint_id,
                "task_state": task.state.value,
                "completed_count": len(completed_step_ids),
                "pending_count": len(pending_step_ids),
            },
        )
        logger.debug(f"Saved checkpoint '{checkpoint.checkpoint_id}' for task '{task.task_id}'.")
        return checkpoint

    def get_latest_checkpoint(self, task_id: str) -> Optional[ExecutionCheckpoint]:
        """Retrieve most recent checkpoint for a task."""
        return self.repository.get_latest_checkpoint(task_id)
