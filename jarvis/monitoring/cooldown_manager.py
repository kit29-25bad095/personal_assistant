"""Per-monitor cooldown enforcement, quiet hours checking, and global rate limiting."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from datetime import datetime, time as dtime
from typing import Deque, Dict, Optional

from jarvis.monitoring.models import AlertSeverity, MonitorDefinition

logger = logging.getLogger("jarvis.monitoring.cooldown")


class CooldownManager:
    """Controls alert cooldowns, quiet hours, and global notification rate ceilings."""

    def __init__(self, global_max_per_minute: int = 10) -> None:
        self.global_max_per_minute = max(1, global_max_per_minute)
        self._last_monitor_notification: Dict[str, float] = {}
        self._global_notification_timestamps: Deque[float] = deque(maxlen=max(20, global_max_per_minute * 2))
        self._lock = threading.Lock()

    def restore_cooldown(self, monitor_id: str, last_notified_at: float) -> None:
        with self._lock:
            self._last_monitor_notification[monitor_id] = last_notified_at

    def is_in_cooldown(self, monitor: MonitorDefinition, now_ts: float) -> bool:
        """Check whether monitor is inside its configured cooldown window."""
        if monitor.cooldown_seconds <= 0:
            return False
        with self._lock:
            last_ts = self._last_monitor_notification.get(monitor.monitor_id)
        if last_ts is None:
            return False
        return (now_ts - last_ts) < monitor.cooldown_seconds

    def is_within_quiet_hours(
        self,
        quiet_start: Optional[str],
        quiet_end: Optional[str],
        now_local: Optional[datetime] = None,
    ) -> bool:
        """Check if current local wall-clock time falls inside configured quiet hours (supports midnight wrap)."""
        if not quiet_start or not quiet_end:
            return False
        try:
            sh, sm = [int(p) for p in quiet_start.split(":")]
            eh, em = [int(p) for p in quiet_end.split(":")]
            start_t = dtime(sh, sm)
            end_t = dtime(eh, em)
        except Exception:
            return False

        cur_t = (now_local or datetime.now()).time().replace(second=0, microsecond=0)
        if start_t <= end_t:
            return start_t <= cur_t < end_t
        # Midnight wrap (e.g. 22:00 -> 07:00)
        return cur_t >= start_t or cur_t < end_t

    def check_global_rate_limit(self, severity: AlertSeverity, now_ts: float) -> bool:
        """Return True if sending notification is permitted under global rate limit.

        CRITICAL alerts bypass non-security noise suppression caps if explicitly urgent.
        """
        with self._lock:
            cutoff = now_ts - 60.0
            while self._global_notification_timestamps and self._global_notification_timestamps[0] < cutoff:
                self._global_notification_timestamps.popleft()

            if len(self._global_notification_timestamps) >= self.global_max_per_minute:
                if severity == AlertSeverity.CRITICAL and len(self._global_notification_timestamps) < (
                    self.global_max_per_minute * 2
                ):
                    return True
                return False
            return True

    def record_notification(self, monitor_id: str, now_ts: float) -> None:
        with self._lock:
            self._last_monitor_notification[monitor_id] = now_ts
            self._global_notification_timestamps.append(now_ts)
