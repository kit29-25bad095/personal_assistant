"""Safe bounded retry policy preventing duplicate external side effects and retrying only safe transient failures."""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Optional

from jarvis.integrations.models import CapabilitySpec, ErrorCategory

RETRYABLE_ERROR_CATEGORIES = {
    ErrorCategory.NETWORK_UNAVAILABLE,
    ErrorCategory.TIMEOUT,
    ErrorCategory.RATE_LIMITED,
    ErrorCategory.PROVIDER_UNAVAILABLE,
}

NON_RETRYABLE_ERROR_CATEGORIES = {
    ErrorCategory.AUTHENTICATION_FAILURE,
    ErrorCategory.PERMISSION_DENIED,
    ErrorCategory.INVALID_REQUEST,
    ErrorCategory.INVALID_RESPONSE,
    ErrorCategory.UNKNOWN_OUTCOME,
    ErrorCategory.EMERGENCY_STOP,
}


@dataclass
class IntegrationRetryPolicy:
    """Bounded exponential backoff + idempotency-safe retry classifier."""

    max_retries: int = 2
    base_delay_seconds: float = 0.25
    backoff_factor: float = 2.0
    max_delay_seconds: float = 5.0
    jitter_ratio: float = 0.20

    def can_retry(
        self,
        *,
        attempt_index: int,
        error_category: ErrorCategory,
        capability: CapabilitySpec,
        idempotency_key: Optional[str] = None,
    ) -> bool:
        """Return True ONLY when retries stay within budget and cannot duplicate side effects."""
        if attempt_index >= self.max_retries:
            return False
        if error_category in NON_RETRYABLE_ERROR_CATEGORIES:
            return False
        if error_category not in RETRYABLE_ERROR_CATEGORIES:
            return False

        # Never blindly retry non-idempotent side-effecting operations unless protected by an idempotency key
        if not capability.is_idempotent or (capability.has_external_effects and not idempotency_key):
            return False

        return True

    def compute_delay(self, attempt_index: int, retry_after_seconds: Optional[float] = None) -> float:
        """Compute bounded exponential backoff with small jitter, honoring Retry-After if supplied."""
        exp = self.base_delay_seconds * (self.backoff_factor ** max(0, attempt_index))
        jitter = exp * random.uniform(0.0, self.jitter_ratio)
        delay = min(self.max_delay_seconds, exp + jitter)
        if retry_after_seconds is not None and retry_after_seconds > 0:
            delay = min(self.max_delay_seconds, max(delay, float(retry_after_seconds)))
        return round(delay, 3)
