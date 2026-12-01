"""Persistent alert deduplication preventing repeat alert storms for sustained conditions."""

from __future__ import annotations

import hashlib
import logging
from typing import Optional

from jarvis.monitoring.models import AlertRecord, MonitorDefinition
from jarvis.monitoring.monitor_repository import MonitorRepository

logger = logging.getLogger("jarvis.monitoring.dedup")


class AlertDeduplicator:
    """Computes stable deduplication keys and manages SQLite-backed active alert state."""

    def __init__(self, repository: MonitorRepository) -> None:
        self.repository = repository

    @staticmethod
    def build_dedup_key(
        monitor: MonitorDefinition,
        related_task_id: Optional[str] = None,
        related_schedule_id: Optional[str] = None,
    ) -> str:
        """Build a stable deterministic deduplication key for a monitor condition."""
        raw = (
            f"{monitor.monitor_id}:{monitor.monitor_type.value}:{monitor.metric}:"
            f"{monitor.target}:{related_task_id or ''}:{related_schedule_id or ''}"
        )
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
        return f"dedup_{monitor.monitor_id}_{digest}"

    def is_duplicate_active_alert(self, dedup_key: str) -> Optional[str]:
        """Return existing active alert_id if an unresolved alert exists for dedup_key."""
        state = self.repository.get_dedup_state(dedup_key)
        if state and not state.get("resolved"):
            return state.get("active_alert_id")
        return None

    def register_active_alert(self, alert: AlertRecord, now_ts: float) -> None:
        self.repository.save_dedup_state(
            dedup_key=alert.dedup_key,
            monitor_id=alert.monitor_id,
            active_alert_id=alert.alert_id,
            last_triggered_at=now_ts,
            last_notified_at=now_ts,
            resolved=False,
        )

    def mark_resolved(self, dedup_key: str, monitor_id: str, now_ts: float) -> None:
        self.repository.save_dedup_state(
            dedup_key=dedup_key,
            monitor_id=monitor_id,
            active_alert_id=None,
            last_triggered_at=now_ts,
            last_notified_at=None,
            resolved=True,
        )
