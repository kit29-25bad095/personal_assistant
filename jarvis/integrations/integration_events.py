"""Structured audit events and privacy-safe logging for Phase T10 integrations."""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from jarvis.integrations.credential_store import redact_secrets_recursive
from jarvis.integrations.models import ErrorCategory, IntegrationRiskLevel

logger = logging.getLogger("jarvis.integrations.events")


@dataclass
class IntegrationAuditEvent:
    """Immutable auditable event emitted on lifecycle changes and capability invocations."""

    event_id: str = field(default_factory=lambda: f"ievt_{uuid.uuid4().hex[:12]}")
    timestamp: float = field(default_factory=time.time)
    integration_id: str = ""
    tool_id: str = ""
    operation_category: str = "lifecycle"
    risk_level: str = IntegrationRiskLevel.READ_ONLY.value
    authorization_result: str = "ALLOW"  # ALLOW | DENY | APPROVAL_GRANTED | APPROVAL_REJECTED
    execution_status: str = "SUCCESS"  # SUCCESS | FAILED | UNKNOWN_OUTCOME | BLOCKED | INFO
    duration_ms: float = 0.0
    error_category: str = ErrorCategory.NONE.value
    correlation_id: str = field(default_factory=lambda: f"corr_{uuid.uuid4().hex[:10]}")
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "timestamp": self.timestamp,
            "integration_id": self.integration_id,
            "tool_id": self.tool_id,
            "operation_category": self.operation_category,
            "risk_level": self.risk_level,
            "authorization_result": self.authorization_result,
            "execution_status": self.execution_status,
            "duration_ms": round(self.duration_ms, 2),
            "error_category": self.error_category,
            "correlation_id": self.correlation_id,
            "details": redact_secrets_recursive(self.details),
        }


class IntegrationEventEmitter:
    """Publishes redacted audit events to SQLite persistence and listeners."""

    def __init__(self, on_persist: Optional[Callable[[IntegrationAuditEvent], None]] = None) -> None:
        self._listeners: List[Callable[[IntegrationAuditEvent], None]] = []
        self._on_persist = on_persist

    def set_persist_callback(self, cb: Callable[[IntegrationAuditEvent], None]) -> None:
        self._on_persist = cb

    def add_listener(self, listener: Callable[[IntegrationAuditEvent], None]) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def emit(self, event: IntegrationAuditEvent) -> IntegrationAuditEvent:
        event.details = redact_secrets_recursive(event.details)
        if self._on_persist:
            try:
                self._on_persist(event)
            except Exception as exc:
                logger.warning(f"Failed to persist integration event {event.event_id}: {exc}")
        for cb in list(self._listeners):
            try:
                cb(event)
            except Exception as exc:
                logger.warning(f"Integration listener error (isolated): {exc}")
        return event
