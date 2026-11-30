"""Structured execution events and audit logging."""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("jarvis.execution.events")


class ExecutionEventType(str, Enum):
    """Categorized event types emitted during execution."""
    TASK_CREATED = "TASK_CREATED"
    PLAN_ACCEPTED = "PLAN_ACCEPTED"
    EXECUTION_STARTED = "EXECUTION_STARTED"
    STEP_STARTED = "STEP_STARTED"
    STEP_COMPLETED = "STEP_COMPLETED"
    STEP_FAILED = "STEP_FAILED"
    STEP_SKIPPED = "STEP_SKIPPED"
    STEP_BLOCKED = "STEP_BLOCKED"
    APPROVAL_REQUESTED = "APPROVAL_REQUESTED"
    APPROVAL_GRANTED = "APPROVAL_GRANTED"
    APPROVAL_REJECTED = "APPROVAL_REJECTED"
    APPROVAL_EXPIRED = "APPROVAL_EXPIRED"
    TASK_PAUSED = "TASK_PAUSED"
    TASK_RESUMED = "TASK_RESUMED"
    TASK_CANCELLED = "TASK_CANCELLED"
    TASK_RECOVERING = "TASK_RECOVERING"
    STEP_RETRY = "STEP_RETRY"
    VERIFICATION_PASSED = "VERIFICATION_PASSED"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    EMERGENCY_STOP = "EMERGENCY_STOP"
    CHECKPOINT_SAVED = "CHECKPOINT_SAVED"
    TASK_COMPLETED = "TASK_COMPLETED"
    TASK_FAILED = "TASK_FAILED"


SENSITIVE_FIELD_NAMES = {
    "password", "secret", "token", "api_key", "credential", "auth", "private_key"
}


def redact_sensitive_data(data: Any) -> Any:
    """Recursively redact sensitive field values from dictionaries and collections."""
    if isinstance(data, dict):
        clean = {}
        for k, v in data.items():
            if any(s in str(k).lower() for s in SENSITIVE_FIELD_NAMES):
                clean[k] = "[REDACTED]"
            else:
                clean[k] = redact_sensitive_data(v)
        return clean
    elif isinstance(data, list):
        return [redact_sensitive_data(item) for item in data]
    return data


@dataclass
class ExecutionEvent:
    """Immutable audit record representing an event in the execution pipeline."""
    event_id: str = field(default_factory=lambda: f"evt_{uuid.uuid4().hex[:12]}")
    task_id: str = ""
    step_id: Optional[str] = None
    event_type: ExecutionEventType = ExecutionEventType.TASK_CREATED
    timestamp: float = field(default_factory=time.time)
    status: str = "INFO"
    payload: Dict[str, Any] = field(default_factory=dict)
    correlation_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "task_id": self.task_id,
            "step_id": self.step_id,
            "event_type": self.event_type.value,
            "timestamp": self.timestamp,
            "status": self.status,
            "payload": redact_sensitive_data(self.payload),
            "correlation_id": self.correlation_id,
        }


class ExecutionEventEmitter:
    """Dispatches execution events to listeners and audit logs."""

    def __init__(self) -> None:
        self._listeners: List[Callable[[ExecutionEvent], None]] = []

    def add_listener(self, listener: Callable[[ExecutionEvent], None]) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def remove_listener(self, listener: Callable[[ExecutionEvent], None]) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def emit(
        self,
        event_type: ExecutionEventType,
        task_id: str,
        step_id: Optional[str] = None,
        status: str = "INFO",
        payload: Optional[Dict[str, Any]] = None,
        correlation_id: Optional[str] = None,
    ) -> ExecutionEvent:
        event = ExecutionEvent(
            task_id=task_id,
            step_id=step_id,
            event_type=event_type,
            status=status,
            payload=payload or {},
            correlation_id=correlation_id,
        )
        logger.debug(f"ExecutionEvent: [{event.event_type.value}] task={task_id} step={step_id}")
        for listener in list(self._listeners):
            try:
                listener(event)
            except Exception as exc:
                logger.warning(f"Error in execution event listener: {exc}")
        return event
