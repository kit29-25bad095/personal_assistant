"""Local notification routing, aggregation, quiet-hour respect, and voice dispatch."""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from jarvis.monitoring.cooldown_manager import CooldownManager
from jarvis.monitoring.models import AlertRecord, AlertSeverity, MonitorDefinition

logger = logging.getLogger("jarvis.monitoring.notifications")


class NotificationDispatcher:
    """Dispatches local HUD, desktop companion, and voice alerts without storms."""

    def __init__(
        self,
        cooldown_manager: CooldownManager,
        on_hud_notify: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_voice_speak: Optional[Callable[[str], None]] = None,
        is_voice_speaking: Optional[Callable[[], bool]] = None,
        local_time_provider: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.cooldown = cooldown_manager
        self.on_hud_notify = on_hud_notify
        self.on_voice_speak = on_voice_speak
        self.is_voice_speaking = is_voice_speaking
        self.local_time_provider = local_time_provider or datetime.now
        self._listeners: List[Callable[[AlertRecord], None]] = []
        self._aggregated_suppressed: List[AlertRecord] = []
        self._lock = threading.Lock()

    def add_listener(self, listener: Callable[[AlertRecord], None]) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def dispatch(
        self,
        alert: AlertRecord,
        monitor: Optional[MonitorDefinition],
        now_ts: float,
        is_recovery: bool = False,
    ) -> bool:
        """Send alert through local notification channels if permitted by quiet hours and rate limit."""
        now_local = self.local_time_provider()
        q_start = monitor.quiet_hours_start if monitor else None
        q_end = monitor.quiet_hours_end if monitor else None
        in_quiet = self.cooldown.is_within_quiet_hours(q_start, q_end, now_local)

        # Rate limit check
        if not self.cooldown.check_global_rate_limit(alert.severity, now_ts):
            with self._lock:
                self._aggregated_suppressed.append(alert)
            logger.info(f"Alert '{alert.alert_id}' aggregated due to global notification rate limit.")
            return False

        # Quiet hours suppress voice notifications and low-severity popups
        payload = {
            "id": alert.alert_id,
            "monitor_id": alert.monitor_id,
            "severity": alert.severity.value,
            "message": f"[{alert.severity.value}] {alert.title}: {alert.description}",
            "is_recovery": is_recovery,
            "is_quiet_hours": in_quiet,
            "timestamp": alert.timestamp,
        }

        if not (in_quiet and alert.severity in (AlertSeverity.INFO, AlertSeverity.LOW)):
            if self.on_hud_notify:
                try:
                    self.on_hud_notify(payload)
                except Exception as exc:
                    logger.warning(f"HUD notification callback failed: {exc}")

            with self._lock:
                listeners = list(self._listeners)
            for cb in listeners:
                try:
                    cb(alert)
                except Exception as exc:
                    logger.warning(f"Notification listener error: {exc}")

        # Voice alerts: strict opt-in + NOT during quiet hours + do not interrupt ongoing voice speech
        allow_voice = bool(monitor and monitor.voice_alert) and not in_quiet
        if allow_voice and self.on_voice_speak:
            speaking_now = bool(self.is_voice_speaking()) if self.is_voice_speaking else False
            if not speaking_now:
                try:
                    prefix = "Recovery notice" if is_recovery else "System alert"
                    self.on_voice_speak(f"Sir, {prefix}: {alert.title}.")
                except Exception as exc:
                    logger.warning(f"Voice alert dispatch failed: {exc}")

        if monitor:
            self.cooldown.record_notification(monitor.monitor_id, now_ts)
        return True

    def drain_aggregated_summary(self) -> List[AlertRecord]:
        """Return and clear alerts that were held/aggregated under rate limits."""
        with self._lock:
            items = list(self._aggregated_suppressed)
            self._aggregated_suppressed.clear()
            return items
