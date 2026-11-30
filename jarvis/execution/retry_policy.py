"""Bounded retry policies, failure classification, and exponential backoff."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Optional

from jarvis.execution.execution_models import FailureType, StepExecutionRecord

logger = logging.getLogger("jarvis.execution.retry")


@dataclass
class RetryPolicy:
    """Configures retry behavior, attempt ceilings, and backoff timing."""
    max_retries: int = 2
    initial_backoff_seconds: float = 1.0
    backoff_multiplier: float = 2.0
    max_backoff_seconds: float = 10.0
    retry_unknown_outcomes: bool = False

    def is_retryable(self, step: StepExecutionRecord) -> bool:
        """Determine whether a failed step is eligible for another attempt."""
        if step.attempt_count >= self.max_retries:
            logger.info(f"Step '{step.step_id}' reached retry limit ({step.attempt_count}/{self.max_retries}).")
            return False

        # Non-retryable failure classes
        if step.failure_type in (
            FailureType.POLICY_VIOLATION,
            FailureType.AUTHORIZATION_REJECTED,
            FailureType.EMERGENCY_STOP,
            FailureType.PERMANENT,
        ):
            logger.info(f"Step '{step.step_id}' failure type '{step.failure_type.value}' is not retryable.")
            return False

        # Irreversible actions with unknown outcomes must NOT be automatically retried
        if step.failure_type == FailureType.UNKNOWN_OUTCOME:
            if not step.is_reversible or step.has_external_effects:
                logger.warning(
                    f"Step '{step.step_id}' has unknown outcome with external effects; rejecting automatic retry."
                )
                return False
            return self.retry_unknown_outcomes

        # Sensitive actions requiring approval cannot be silently retried without reauthorization
        if step.requires_approval and not step.approval_granted:
            return False

        return True

    def calculate_backoff(self, attempt_count: int) -> float:
        """Calculate exponential backoff interval."""
        delay = self.initial_backoff_seconds * (self.backoff_multiplier ** (attempt_count - 1))
        return min(delay, self.max_backoff_seconds)
