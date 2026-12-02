"""Per-provider and per-tool bounded rate limiting with Retry-After and concurrency caps."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Deque, Dict, Optional

from jarvis.integrations.exceptions import RateLimitExceededError


class IntegrationRateLimiter:
    """Thread-safe sliding-window rate limiter & bounded concurrency controller."""

    def __init__(self, window_seconds: float = 60.0) -> None:
        self.window_seconds = float(window_seconds)
        self._lock = threading.Lock()
        self._provider_calls: Dict[str, Deque[float]] = {}
        self._tool_calls: Dict[str, Deque[float]] = {}
        self._provider_backoff_until: Dict[str, float] = {}
        self._in_flight: Dict[str, int] = {}

    def set_retry_after(self, integration_id: str, delay_seconds: float) -> None:
        """Apply explicit provider Retry-After cooldown ceiling."""
        bounded_delay = max(0.1, min(float(delay_seconds), 300.0))
        with self._lock:
            self._provider_backoff_until[integration_id] = max(
                self._provider_backoff_until.get(integration_id, 0.0),
                time.monotonic() + bounded_delay,
            )

    def acquire(
        self,
        *,
        integration_id: str,
        tool_name: str,
        provider_limit: int,
        tool_limit: int,
        max_concurrent: int = 2,
    ) -> None:
        """Reserve execution quota or raise RateLimitExceededError immediately."""
        now = time.monotonic()
        with self._lock:
            backoff_until = self._provider_backoff_until.get(integration_id, 0.0)
            if now < backoff_until:
                wait_rem = round(backoff_until - now, 2)
                raise RateLimitExceededError(
                    f"Provider '{integration_id}' rate-limited by Retry-After ({wait_rem}s remaining)."
                )

            cur_in_flight = self._in_flight.get(integration_id, 0)
            if cur_in_flight >= max_concurrent:
                raise RateLimitExceededError(
                    f"Provider '{integration_id}' concurrent queue limit ({max_concurrent}) reached."
                )

            cutoff = now - self.window_seconds

            p_q = self._provider_calls.setdefault(integration_id, deque())
            while p_q and p_q[0] <= cutoff:
                p_q.popleft()
            if len(p_q) >= max(1, provider_limit):
                raise RateLimitExceededError(
                    f"Provider '{integration_id}' per-minute rate limit ({provider_limit}) exceeded."
                )

            t_key = f"{integration_id}:{tool_name}"
            t_q = self._tool_calls.setdefault(t_key, deque())
            while t_q and t_q[0] <= cutoff:
                t_q.popleft()
            if len(t_q) >= max(1, tool_limit):
                raise RateLimitExceededError(
                    f"Tool '{tool_name}' per-minute rate limit ({tool_limit}) exceeded."
                )

            p_q.append(now)
            t_q.append(now)
            self._in_flight[integration_id] = cur_in_flight + 1

    def release(self, integration_id: str) -> None:
        with self._lock:
            cur = self._in_flight.get(integration_id, 0)
            if cur > 0:
                self._in_flight[integration_id] = cur - 1

    def get_usage_snapshot(self, integration_id: str) -> Dict[str, int]:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            p_q = self._provider_calls.get(integration_id)
            recent = sum(1 for ts in p_q if ts > cutoff) if p_q else 0
            return {
                "calls_in_window": recent,
                "in_flight": self._in_flight.get(integration_id, 0),
                "retry_after_active": 1 if now < self._provider_backoff_until.get(integration_id, 0.0) else 0,
            }
