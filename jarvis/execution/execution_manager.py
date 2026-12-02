"""Execution Manager coordinating active tasks, thread management, and lifecycle controls."""

from __future__ import annotations

import logging
import threading
from typing import Callable, Dict, List, Optional

from jarvis.agent.tool_registry import ToolRegistry
from jarvis.automation.permissions import SecurityGate
from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.execution.execution_authorization import ExecutionAuthorizer
from jarvis.execution.execution_checkpoint import CheckpointManager
from jarvis.execution.execution_engine import ExecutionEngine
from jarvis.execution.execution_events import ExecutionEventEmitter, ExecutionEventType
from jarvis.execution.execution_exceptions import ExecutionLimitExceededError
from jarvis.execution.execution_models import (
    ApprovalRequestRecord,
    StepExecutionRecord,
    StepExecutionState,
    TaskExecutionRecord,
    TaskState,
)
from jarvis.execution.execution_policy import ExecutionPolicy
from jarvis.execution.execution_recovery import ExecutionRecoveryManager
from jarvis.execution.execution_repository import ExecutionRepository
from jarvis.execution.execution_state_machine import ExecutionStateMachine
from jarvis.execution.execution_verifier import ExecutionVerifier
from jarvis.execution.execution_worker import ExecutionWorker
from jarvis.execution.retry_policy import RetryPolicy
from jarvis.memory.database import DatabaseManager
from jarvis.planner.models import TaskPlan

logger = logging.getLogger("jarvis.execution.manager")


class ExecutionManager:
    """High-level API for task lifecycle management, background threads, and UI coordination."""

    def __init__(
        self,
        db: DatabaseManager,
        tool_registry: ToolRegistry,
        security_gate: SecurityGate,
        policy: Optional[ExecutionPolicy] = None,
        emergency_stop: Optional[EmergencyStop] = None,
        authorization_service: Optional[Any] = None,
    ) -> None:
        self.db = db
        self.tool_registry = tool_registry
        self.security_gate = security_gate
        self.policy = policy or ExecutionPolicy()
        self.emergency_stop = emergency_stop or EmergencyStop()
        self.authorization_service = authorization_service

        self.events = ExecutionEventEmitter()
        self.state_machine = ExecutionStateMachine()
        self.repository = ExecutionRepository(self.db)
        self.checkpoint_manager = CheckpointManager(self.repository, self.events)
        self.authorizer = ExecutionAuthorizer(
            self.security_gate,
            self.repository,
            self.events,
            authorization_service=authorization_service,
        )
        self.verifier = ExecutionVerifier()
        self.retry_policy = RetryPolicy(max_retries=self.policy.max_retries_per_step)
        self.worker = ExecutionWorker(
            tool_registry=self.tool_registry,
            verifier=self.verifier,
            events=self.events,
            policy=self.policy,
            emergency_stop=self.emergency_stop,
        )
        self.recovery_manager = ExecutionRecoveryManager(
            self.repository, self.checkpoint_manager, self.events
        )

        self._active_engines: Dict[str, ExecutionEngine] = {}
        self._active_threads: Dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

        # Run crash recovery upon startup
        self.recover_interrupted_tasks()

    def recover_interrupted_tasks(self) -> List[TaskExecutionRecord]:
        """Reconcile tasks interrupted by previous crashes."""
        return self.recovery_manager.recover_interrupted_tasks()

    def submit_plan(self, plan: TaskPlan, execute_async: bool = False) -> TaskExecutionRecord:
        """Submit a validated TaskPlan for durable execution."""
        with self._lock:
            active_count = len(self._active_threads)
            if active_count >= self.policy.max_active_tasks:
                raise ExecutionLimitExceededError(
                    f"Active task count ({active_count}) reached maximum limit ({self.policy.max_active_tasks})."
                )

            engine = ExecutionEngine(
                repository=self.repository,
                checkpoint_manager=self.checkpoint_manager,
                authorizer=self.authorizer,
                worker=self.worker,
                verifier=self.verifier,
                events=self.events,
                state_machine=self.state_machine,
                policy=self.policy,
                retry_policy=self.retry_policy,
                emergency_stop=self.emergency_stop,
            )
            # Check if task already exists
            existing_task = self.repository.get_task(f"task_{plan.plan_id}")
            if existing_task:
                task = existing_task
            else:
                task = engine.create_task_from_plan(plan)
            self._active_engines[task.task_id] = engine

        if execute_async:
            thread = threading.Thread(
                target=self._run_async,
                args=(engine, plan, task.task_id),
                name=f"exec_{task.task_id}",
                daemon=True,
            )
            self._active_threads[task.task_id] = thread
            thread.start()
            return task
        else:
            return engine.execute_plan(plan)

    def _run_async(self, engine: ExecutionEngine, plan: TaskPlan, task_id: str) -> None:
        """Execute plan inside a background worker thread."""
        try:
            engine.execute_plan(plan)
        except Exception as exc:
            logger.error(f"Error executing plan for task '{task_id}' asynchronously: {exc}")
        finally:
            with self._lock:
                self._active_threads.pop(task_id, None)

    def pause_task(self, task_id: str) -> None:
        """Pause execution of a running task."""
        engine = self._active_engines.get(task_id)
        if engine:
            engine.pause()
        task = self.repository.get_task(task_id)
        if task and task.state == TaskState.RUNNING:
            task.state = TaskState.PAUSED
            task.is_paused = True
            self.repository.save_task(task)

    def resume_task(self, task_id: str) -> None:
        """Resume execution of a paused task."""
        engine = self._active_engines.get(task_id)
        if engine:
            engine.resume()
        task = self.repository.get_task(task_id)
        if task and task.state == TaskState.PAUSED:
            task.state = TaskState.RUNNING
            task.is_paused = False
            self.repository.save_task(task)

    def cancel_task(self, task_id: str) -> None:
        """Cancel an active or queued task."""
        engine = self._active_engines.get(task_id)
        if engine:
            engine.cancel()
        task = self.repository.get_task(task_id)
        if task and task.state not in (TaskState.COMPLETED, TaskState.CANCELLED):
            task.state = TaskState.CANCELLED
            task.is_cancelled = True
            self.repository.save_task(task)
            self.events.emit(ExecutionEventType.TASK_CANCELLED, task_id=task_id)

    def approve_action(self, token: str, reason: str = "User confirmed via interface") -> ApprovalRequestRecord:
        """Approve a pending action and resume the paused task if appropriate."""
        approval = self.authorizer.grant_approval(token, reason)
        task = self.repository.get_task(approval.task_id)
        if task and task.state == TaskState.WAITING_FOR_APPROVAL:
            # Mark step approved and ready
            steps = self.repository.get_steps_for_task(task.task_id)
            for s in steps:
                if s.step_id == approval.step_id:
                    s.approval_granted = True
                    s.state = StepExecutionState.READY
                    self.repository.save_step(s)
                    break
            task.state = TaskState.QUEUED
            task.requires_approval = False
            task.pending_approval_token = None
            self.repository.save_task(task)
        return approval

    def reject_action(self, token: str, reason: str = "User rejected via interface") -> ApprovalRequestRecord:
        """Reject a pending action."""
        approval = self.authorizer.reject_approval(token, reason)
        task = self.repository.get_task(approval.task_id)
        if task:
            task.state = TaskState.FAILED
            task.error_message = f"Approval rejected: {reason}"
            self.repository.save_task(task)
        return approval

    def get_task_status(self, task_id: str) -> Optional[TaskExecutionRecord]:
        """Fetch current task execution record."""
        return self.repository.get_task(task_id)

    def get_task_steps(self, task_id: str) -> List[StepExecutionRecord]:
        """Fetch steps for task."""
        return self.repository.get_steps_for_task(task_id)

    def list_tasks(self, state: Optional[TaskState] = None, limit: int = 50) -> List[TaskExecutionRecord]:
        """List tasks with optional state filter."""
        return self.repository.list_tasks(state=state, limit=limit)

    def stop(self, timeout: float = 3.0) -> None:
        """Gracefully pause active engines and join background execution threads."""
        with self._lock:
            engines = list(self._active_engines.values())
            threads = list(self._active_threads.values())

        for engine in engines:
            try:
                if hasattr(engine, "pause"):
                    engine.pause()
            except Exception as exc:
                logger.debug(f"ExecutionEngine pause note during stop: {exc}")

        for t in threads:
            if t.is_alive():
                t.join(timeout=max(0.1, timeout))
