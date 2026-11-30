"""Exceptions for JARVIS Computer-Use & Desktop Automation Engine."""

from __future__ import annotations


class ComputerUseError(Exception):
    """Base exception for all computer automation and observation errors."""
    pass


class ObservationError(ComputerUseError):
    """Raised when desktop, display, or window observation fails."""
    pass


class ScreenshotError(ObservationError):
    """Raised when capturing, encoding, or persisting a desktop screenshot fails."""
    pass


class WindowNotFoundError(ComputerUseError):
    """Raised when an active, foreground, or target window cannot be located."""
    pass


class TargetResolutionError(ComputerUseError):
    """Raised when a UI target element or coordinate cannot be resolved."""
    pass


class AmbiguousTargetError(TargetResolutionError):
    """Raised when multiple candidate UI targets match with equal confidence."""
    pass


class StaleTargetError(TargetResolutionError):
    """Raised when target coordinates are rejected due to window movement or layout changes."""
    pass


class InputExecutionError(ComputerUseError):
    """Raised when mouse or keyboard synthesis fails."""
    pass


class CoordinatesOutOfBoundsError(InputExecutionError):
    """Raised when requested coordinates lie outside verified screen boundaries."""
    pass


class ActionAuthorizationError(ComputerUseError):
    """Raised when an action is rejected by the SecurityGate or SafetyPolicy."""
    pass


class ActionVerificationError(ComputerUseError):
    """Raised when post-action verification detects that the intended state change failed."""
    pass


class AutomationCancelledError(ComputerUseError):
    """Raised when an in-flight automation sequence is aborted by the user or emergency stop."""
    pass


class AutomationTimeoutError(ComputerUseError):
    """Raised when an automation action or observation exceeds its permitted time ceiling."""
    pass
