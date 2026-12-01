"""Structured monitoring audit events with automatic sensitive data redaction."""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from jarvis.execution.execution_events import redact_sensitive_data

logger = logging.getLogger("jarvis.monitoring.events")


class MonitorEventType(str, Enum):
    """Categorized events emitted by the proactive monitoring subsystem."""
    MONITOR_CREATED = "MONITOR_CREATED"
    MONITOR_EDITED = "MONITOR_EDITED"
    MONITOR_PAUSED = "MONITOR_PAUSED"
    MONITOR_RESUMED = "MONITOR_RESUMED"
    MONITOR_DISABLED = "MONITOR_DISABLED"
    MONITOR_DELETED = "MONITOR_DELETED"
    MONITOR_TRIGGERED = "MONITOR_TRIGGERED"
    MONITOR_RECOVERED = "MONITOR_RECOVERED"
    MONITOR_ERROR = "MONITOR_ERROR"
    ALERT_CREATED = "ALERT_CREATED"
    ALERT_DEDUPLICATED = "ALERT_DEDUPLICATED"
    ALERT_SUPPRESSED = "ALERT_SUPPRESSED"
    ALERT_NOTIFIED = "ALERT_NOTIFIED"
    ALERT_ACKNOWLEDGED = "ALERT_ACKNOWLEDGED"
    ALERT_DISMISSED = "ALERT_DISMISSED"
    ALERT_RESOLVED = "ALERT_RESOLVED"
    ADVISORY_GENERATED = "ADVISORY_GENERATED"
    PLAN_PREPARED = "PLAN_PREPARED"
    POLICY_REJECTED = "POLICY_REJECTED"
    MONITORING_STARTED = "MONITORING_STARTED"
    MONITORING_STOPPED = "MONITORING_STOPPED"
    RECOVERY_RESTORED = "RECOVERY_RESTORED"


@dataclass
class MonitorEvent:
    """Immutable monitoring audit event."""
    event_id: str = field(default_factory=lambda: f"mevt_{uuid.uuid4().hex[:12]}")
    monitor_id: str = ""
    alert_id: Optional[str] = None
    event_type: MonitorEventType = MonitorEventType.MONITOR_CREATED
    outcome: str = "INFO"
    timestamp: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "monitor_id": self.monitor_id,
            "alert_id": self.alert_id,
            "event_type": self.event_type.value,
            "outcome": self.outcome,
            "timestamp": self.timestamp,
            "metadata": redact_sensitive_data(self.metadata),
        }


class MonitorEventEmitter:
    """Publishes redacted monitoring events to listeners and SQLite persistence."""

    def __init__(self, on_persist: Optional[Callable[[MonitorEvent], None]] = None) -> None:
        self._listeners: List[Callable[[MonitorEvent], None]] = []
        self._on_persist = on_persist

    def set_persist_callback(self, callback: Callable[[MonitorEvent], None]) -> None:
        self._on_persist = callback

    def add_listener(self, listener: Callable[[MonitorEvent], None]) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def emit(
        self,
        event_type: MonitorEventType,
        monitor_id: str,
        alert_id: Optional[str] = None,
        outcome: str = "INFO",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> MonitorEvent:
        evt = MonitorEvent(
            monitor_id=monitor_id,
            alert_id=alert_id,
            event_type=event_type,
            outcome=outcome,
            metadata=redact_sensitive_data(metadata or {}),
        )
        if self._on_persist:
            try:
                self._on_persist(evt)
            except Exception as exc:
                logger.warning(f"Failed to persist monitor event {evt.event_type.value}: {exc}")
        for cb in list(self._listeners):
            try:
                cb(evt)
            except Exception as exc:
                logger.warning(f"Error in monitor event listener: {exc}")
        return evt
