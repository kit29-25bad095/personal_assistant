"""Thread-safe per-integration Circuit Breaker (CLOSED / OPEN / HALF_OPEN)."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Dict

from jarvis.integrations.exceptions import CircuitBreakerOpenError
from jarvis.integrations.models import CircuitState


@dataclass
class BreakerSnapshot:
    state: CircuitState
    consecutive_failures: int
    opened_at: float
    last_failure_reason: str = ""


class CircuitBreakerManager:
    """Prevents repeatedly failing providers from stalling assistant execution."""

    def __init__(
        self,
        failure_threshold: int = 3,
        recovery_timeout_seconds: float = 30.0,
    ) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.recovery_timeout_seconds = max(1.0, float(recovery_timeout_seconds))
        self._lock = threading.Lock()
        self._breakers: Dict[str, BreakerSnapshot] = {}

    def _get(self, integration_id: str) -> BreakerSnapshot:
        return self._breakers.setdefault(
            integration_id,
            BreakerSnapshot(state=CircuitState.CLOSED, consecutive_failures=0, opened_at=0.0),
        )

    def before_call(self, integration_id: str) -> CircuitState:
        """Evaluate circuit state and transition OPEN -> HALF_OPEN when recovery cooldown elapses."""
        now = time.monotonic()
        with self._lock:
            snap = self._get(integration_id)
            if snap.state == CircuitState.OPEN:
                if (now - snap.opened_at) >= self.recovery_timeout_seconds:
                    snap.state = CircuitState.HALF_OPEN
                    return CircuitState.HALF_OPEN
                remaining = round(self.recovery_timeout_seconds - (now - snap.opened_at), 1)
                raise CircuitBreakerOpenError(
                    f"Circuit breaker OPEN for '{integration_id}' ({remaining}s remaining; last error: {snap.last_failure_reason})."
                )
            return snap.state

    def record_success(self, integration_id: str) -> CircuitState:
        with self._lock:
            snap = self._get(integration_id)
            snap.state = CircuitState.CLOSED
            snap.consecutive_failures = 0
            snap.opened_at = 0.0
            snap.last_failure_reason = ""
            return snap.state

    def record_failure(self, integration_id: str, reason: str = "") -> CircuitState:
        now = time.monotonic()
        with self._lock:
            snap = self._get(integration_id)
            snap.consecutive_failures += 1
            snap.last_failure_reason = reason[:200]
            if snap.state == CircuitState.HALF_OPEN or snap.consecutive_failures >= self.failure_threshold:
                snap.state = CircuitState.OPEN
                snap.opened_at = now
            return snap.state

    def get_state(self, integration_id: str) -> CircuitState:
        now = time.monotonic()
        with self._lock:
            snap = self._get(integration_id)
            if snap.state == CircuitState.OPEN and (now - snap.opened_at) >= self.recovery_timeout_seconds:
                return CircuitState.HALF_OPEN
            return snap.state

    def reset(self, integration_id: str) -> None:
        with self._lock:
            self._breakers[integration_id] = BreakerSnapshot(
                state=CircuitState.CLOSED, consecutive_failures=0, opened_at=0.0
            )
