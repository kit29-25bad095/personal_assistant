"""Custom exceptions for the Personal JARVIS Phase T7 Persistent Scheduler."""

from __future__ import annotations


class SchedulerError(Exception):
    """Base exception for all scheduler errors."""


class InvalidScheduleError(SchedulerError):
    """Raised when a schedule definition fails validation."""


class InvalidRecurrenceError(SchedulerError):
    """Raised when a recurrence rule is malformed or violates bounds."""


class TimezoneResolutionError(SchedulerError):
    """Raised when a timezone identifier is invalid or a local time cannot be resolved."""


class ScheduleStateTransitionError(SchedulerError):
    """Raised when an illegal transition is attempted on schedule or occurrence state."""


class SchedulePolicyViolationError(SchedulerError):
    """Raised when creating or dispatching a schedule violates security or resource policies."""


class DuplicateOccurrenceError(SchedulerError):
    """Raised when an occurrence claim conflicts with an existing idempotency key."""


class ScheduleNotFoundError(SchedulerError):
    """Raised when a target schedule does not exist."""


class OccurrenceNotFoundError(SchedulerError):
    """Raised when a target occurrence does not exist."""


class DispatchError(SchedulerError):
    """Raised when dispatching a scheduled occurrence fails."""
