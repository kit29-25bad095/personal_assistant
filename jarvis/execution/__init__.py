"""Top-level package for Personal JARVIS Durable Autonomous Task Execution Subsystem."""

from __future__ import annotations

from jarvis.execution.execution_authorization import ExecutionAuthorizer
from jarvis.execution.execution_checkpoint import CheckpointManager
from jarvis.execution.execution_engine import ExecutionEngine
from jarvis.execution.execution_events import ExecutionEvent, ExecutionEventEmitter, ExecutionEventType
from jarvis.execution.execution_exceptions import (
    ApprovalExpiredError,
    ApprovalMismatchError,
    ApprovalReusedError,
    EmergencyStopTriggeredError,
    ExecutionAuthorizationError,
    ExecutionError,
    ExecutionLimitExceededError,
    InvalidStateTransitionError,
    StepExecutionError,
    TaskExecutionError,
    UnknownOutcomeError,
)
from jarvis.execution.execution_manager import ExecutionManager
from jarvis.execution.execution_models import (
    ApprovalRequestRecord,
    ExecutionCheckpoint,
    FailureType,
    StepExecutionRecord,
    StepExecutionState,
    TaskExecutionRecord,
    TaskState,
)
from jarvis.execution.execution_policy import ExecutionPolicy
from jarvis.execution.execution_recovery import ExecutionRecoveryManager
from jarvis.execution.execution_repository import ExecutionRepository
from jarvis.execution.execution_scheduler import ExecutionScheduler
from jarvis.execution.execution_state_machine import ExecutionStateMachine
from jarvis.execution.execution_verifier import ExecutionVerifier
from jarvis.execution.execution_worker import ExecutionWorker
from jarvis.execution.retry_policy import RetryPolicy

__all__ = [
    "ExecutionManager",
    "ExecutionEngine",
    "ExecutionWorker",
    "ExecutionScheduler",
    "ExecutionStateMachine",
    "ExecutionCheckpoint",
    "CheckpointManager",
    "ExecutionRepository",
    "ExecutionRecoveryManager",
    "ExecutionVerifier",
    "ExecutionAuthorizer",
    "ExecutionPolicy",
    "RetryPolicy",
    "ExecutionEvent",
    "ExecutionEventEmitter",
    "ExecutionEventType",
    "TaskState",
    "StepExecutionState",
    "FailureType",
    "TaskExecutionRecord",
    "StepExecutionRecord",
    "ApprovalRequestRecord",
    "ExecutionError",
    "InvalidStateTransitionError",
    "TaskExecutionError",
    "StepExecutionError",
    "ExecutionAuthorizationError",
    "ApprovalExpiredError",
    "ApprovalReusedError",
    "ApprovalMismatchError",
    "ExecutionLimitExceededError",
    "EmergencyStopTriggeredError",
    "UnknownOutcomeError",
]
