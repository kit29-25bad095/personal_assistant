"""Custom exceptions for the Personal JARVIS Execution Subsystem."""

from __future__ import annotations


class ExecutionError(Exception):
    """Base exception for all execution-related failures."""


class InvalidStateTransitionError(ExecutionError):
    """Raised when an illegal transition is attempted on task or step state."""


class TaskExecutionError(ExecutionError):
    """Raised when a task fails during execution."""


class StepExecutionError(ExecutionError):
    """Raised when a specific step fails during execution."""


class ExecutionAuthorizationError(ExecutionError):
    """Raised when a step or task is not authorized to execute."""


class ApprovalExpiredError(ExecutionAuthorizationError):
    """Raised when an approval token has expired."""


class ApprovalReusedError(ExecutionAuthorizationError):
    """Raised when an approval token is attempted to be reused."""


class ApprovalMismatchError(ExecutionAuthorizationError):
    """Raised when approval parameters or plan version mismatch the pending request."""


class ExecutionLimitExceededError(ExecutionError):
    """Raised when execution limits (steps, retries, depth, duration) are exceeded."""


class ExecutionRecoveryError(ExecutionError):
    """Raised when task state or checkpoint recovery fails."""


class UnknownOutcomeError(ExecutionError):
    """Raised when a step with external side-effects has an indeterminable outcome."""


class EmergencyStopTriggeredError(ExecutionError):
    """Raised when execution is abruptly interrupted by the global EmergencyStop."""
