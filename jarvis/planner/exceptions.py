"""Exceptions for Personal JARVIS Intelligent Task Planning Engine."""

from __future__ import annotations


class TaskPlanningError(Exception):
    """Base exception for all planning errors."""
    pass


class ObjectiveParsingError(TaskPlanningError):
    """Raised when a user goal or objective cannot be parsed or understood."""
    pass


class AmbiguousObjectiveError(ObjectiveParsingError):
    """Raised when an objective has multiple conflicting interpretations or missing parameters."""
    pass


class UnsupportedStepError(TaskPlanningError):
    """Raised when a plan requires capabilities or tools not available in the ToolRegistry."""
    pass


class DependencyCycleError(TaskPlanningError):
    """Raised when circular or unresolvable dependencies are detected between plan steps."""
    pass


class PlanValidationError(TaskPlanningError):
    """Raised when a generated plan fails structural, policy, or safety validation."""
    pass


class PlanVerificationError(TaskPlanningError):
    """Raised when plan completeness, feasibility, or verification strategies fail quality checks."""
    pass


class ReplanningLimitExceededError(TaskPlanningError):
    """Raised when replanning attempts exceed configured safety boundaries."""
    pass


class PlanningPolicyViolationError(TaskPlanningError):
    """Raised when an objective or step violates planning bounds or authorization rules."""
    pass
