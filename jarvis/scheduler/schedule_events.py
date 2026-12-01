"""Structured audit events and sensitive data redaction for the Scheduler subsystem."""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from jarvis.execution.execution_events import redact_sensitive_data

logger = logging.getLogger("jarvis.scheduler.events")


class ScheduleEventType(str, Enum):
    """Structured audit event types required across the scheduler lifecycle."""
    SCHEDULE_CREATED = "SCHEDULE_CREATED"
    SCHEDULE_EDITED = "SCHEDULE_EDITED"
    SCHEDULE_ACTIVATED = "SCHEDULE_ACTIVATED"
    SCHEDULE_DISABLED = "SCHEDULE_DISABLED"
    SCHEDULE_PAUSED = "SCHEDULE_PAUSED"
    SCHEDULE_RESUMED = "SCHEDULE_RESUMED"
    SCHEDULE_DELETED = "SCHEDULE_DELETED"
    SCHEDULE_COMPLETED = "SCHEDULE_COMPLETED"
    SCHEDULE_EXPIRED = "SCHEDULE_EXPIRED"
    OCCURRENCE_GENERATED = "OCCURRENCE_GENERATED"
    OCCURRENCE_MISSED = "OCCURRENCE_MISSED"
    OCCURRENCE_SKIPPED = "OCCURRENCE_SKIPPED"
    OCCURRENCE_CLAIMED = "OCCURRENCE_CLAIMED"
    DISPATCH_ATTEMPT = "DISPATCH_ATTEMPT"
    DISPATCH_SUCCESS = "DISPATCH_SUCCESS"
    EXECUTION_LINKED = "EXECUTION_LINKED"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    APPROVAL_GRANTED = "APPROVAL_GRANTED"
    APPROVAL_REJECTED = "APPROVAL_REJECTED"
    EXECUTION_COMPLETED = "EXECUTION_COMPLETED"
    EXECUTION_FAILED = "EXECUTION_FAILED"
    RECOVERY_PERFORMED = "RECOVERY_PERFORMED"
    SCHEDULER_SHUTDOWN = "SCHEDULER_SHUTDOWN"
    SCHEDULER_RESTART = "SCHEDULER_RESTART"
    POLICY_REJECTED = "POLICY_REJECTED"
    DUPLICATE_DISPATCH_PREVENTED = "DUPLICATE_DISPATCH_PREVENTED"


@dataclass
class ScheduleEvent:
    """Immutable audit record emitted by the scheduler subsystem."""
    event_id: str = field(default_factory=lambda: f"sevt_{uuid.uuid4().hex[:12]}")
    schedule_id: str = ""
    occurrence_id: Optional[str] = None
    t6_task_id: Optional[str] = None
    event_type: ScheduleEventType = ScheduleEventType.SCHEDULE_CREATED
    outcome: str = "INFO"
    timestamp: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)
    correlation_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "schedule_id": self.schedule_id,
            "occurrence_id": self.occurrence_id,
            "t6_task_id": self.t6_task_id,
            "event_type": self.event_type.value,
            "outcome": self.outcome,
            "timestamp": self.timestamp,
            "metadata": redact_sensitive_data(self.metadata),
            "correlation_id": self.correlation_id,
        }


class ScheduleEventEmitter:
    """Publishes redacted audit events to registered listeners and repository."""

    def __init__(self, on_persist: Optional[Callable[[ScheduleEvent], None]] = None) -> None:
        self._listeners: List[Callable[[ScheduleEvent], None]] = []
        self._on_persist = on_persist

    def set_persist_callback(self, callback: Callable[[ScheduleEvent], None]) -> None:
        self._on_persist = callback

    def add_listener(self, listener: Callable[[ScheduleEvent], None]) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def remove_listener(self, listener: Callable[[ScheduleEvent], None]) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def emit(
        self,
        event_type: ScheduleEventType,
        schedule_id: str,
        occurrence_id: Optional[str] = None,
        t6_task_id: Optional[str] = None,
        outcome: str = "INFO",
        metadata: Optional[Dict[str, Any]] = None,
        correlation_id: Optional[str] = None,
    ) -> ScheduleEvent:
        safe_meta = redact_sensitive_data(metadata or {})
        evt = ScheduleEvent(
            schedule_id=schedule_id,
            occurrence_id=occurrence_id,
            t6_task_id=t6_task_id,
            event_type=event_type,
            outcome=outcome,
            metadata=safe_meta,
            correlation_id=correlation_id or occurrence_id or schedule_id,
        )
        if self._on_persist:
            try:
                self._on_persist(evt)
            except Exception as exc:
                logger.warning(f"Failed to persist schedule event {evt.event_type.value}: {exc}")

        for listener in list(self._listeners):
            try:
                listener(evt)
            except Exception as exc:
                logger.warning(f"Error in schedule event listener: {exc}")

        return evt
