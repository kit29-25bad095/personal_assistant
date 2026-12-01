"""Custom exceptions for the Personal JARVIS Phase T8 Proactive Monitoring Subsystem."""

from __future__ import annotations


class MonitoringError(Exception):
    """Base exception for all proactive monitoring errors."""


class InvalidMonitorError(MonitoringError):
    """Raised when a monitor definition fails validation."""


class MonitorNotFoundError(MonitoringError):
    """Raised when a target monitor cannot be found."""


class AlertNotFoundError(MonitoringError):
    """Raised when a target alert cannot be found."""


class MonitorStateTransitionError(MonitoringError):
    """Raised when an invalid transition is attempted on monitor or alert state."""


class MonitorPolicyViolationError(MonitoringError):
    """Raised when a monitor configuration or automated action violates safety policy."""


class MetricCollectionError(MonitoringError):
    """Raised when metric collection fails fatally (non-graceful error)."""
