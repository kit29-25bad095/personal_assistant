"""Canonical typed models, finite state machines & wire schemas for T15 Gate 8 Distributed Scheduling."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Set

from jarvis.config import JarvisConfig
from jarvis.distributed.exceptions import (
    DistributedScheduleStateError,
    DistributedScheduleValidationError,
)
from jarvis.distributed.execution.models import (
    RemoteExecutionReceipt,
    RemoteTaskRequest,
    RemoteTaskState,
    RemoteTaskStatusResponse,
)
from jarvis.distributed.identity.models import is_valid_device_uuid, utc_now_iso
from jarvis.distributed.security.models import parse_utc
from jarvis.scheduler.models import RecurrenceRule, ScheduleType
from jarvis.scheduler.timezone_service import TimezoneService
from jarvis.security.models import UnifiedRiskLevel, canonical_args_digest


class DistributedScheduleStatus(str, Enum):
    """Authoritative Hub schedule status values."""

    SCHEDULED = "SCHEDULED"
    DUE = "DUE"
    DISPATCHING = "DISPATCHING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    PAUSED = "PAUSED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"


class DistributedOccurrenceStatus(str, Enum):
    """Granular per-occurrence execution & certainty lifecycle."""

    NOT_DISPATCHED = "NOT_DISPATCHED"
    DISPATCH_PENDING = "DISPATCH_PENDING"
    RECEIPT_RECEIVED = "RECEIPT_RECEIVED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    SKIPPED = "SKIPPED"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"


class DistributedMisfirePolicy(str, Enum):
    """Explicit misfire handling policies (no unbounded catch-up bursts)."""

    SKIP = "SKIP"
    RUN_ONCE = "RUN_ONCE"
    EXPIRE = "EXPIRE"


TERMINAL_DISTRIBUTED_SCHEDULE_STATUSES: frozenset[DistributedScheduleStatus] = frozenset(
    {
        DistributedScheduleStatus.COMPLETED,
        DistributedScheduleStatus.FAILED,
        DistributedScheduleStatus.CANCELLED,
        DistributedScheduleStatus.EXPIRED,
    }
)

TERMINAL_DISTRIBUTED_OCCURRENCE_STATUSES: frozenset[DistributedOccurrenceStatus] = frozenset(
    {
        DistributedOccurrenceStatus.COMPLETED,
        DistributedOccurrenceStatus.FAILED,
        DistributedOccurrenceStatus.CANCELLED,
        DistributedOccurrenceStatus.EXPIRED,
        DistributedOccurrenceStatus.SKIPPED,
    }
)

SCHEDULE_TRANSITIONS: Dict[DistributedScheduleStatus, Set[DistributedScheduleStatus]] = {
    DistributedScheduleStatus.SCHEDULED: {
        DistributedScheduleStatus.DUE,
        DistributedScheduleStatus.DISPATCHING,
        DistributedScheduleStatus.PAUSED,
        DistributedScheduleStatus.CANCELLED,
        DistributedScheduleStatus.EXPIRED,
        DistributedScheduleStatus.COMPLETED,
        DistributedScheduleStatus.FAILED,
    },
    DistributedScheduleStatus.DUE: {
        DistributedScheduleStatus.DISPATCHING,
        DistributedScheduleStatus.PAUSED,
        DistributedScheduleStatus.CANCELLED,
        DistributedScheduleStatus.EXPIRED,
        DistributedScheduleStatus.COMPLETED,
        DistributedScheduleStatus.FAILED,
        DistributedScheduleStatus.UNKNOWN_OUTCOME,
        DistributedScheduleStatus.SCHEDULED,
    },
    DistributedScheduleStatus.DISPATCHING: {
        DistributedScheduleStatus.RUNNING,
        DistributedScheduleStatus.COMPLETED,
        DistributedScheduleStatus.FAILED,
        DistributedScheduleStatus.CANCELLED,
        DistributedScheduleStatus.EXPIRED,
        DistributedScheduleStatus.UNKNOWN_OUTCOME,
        DistributedScheduleStatus.SCHEDULED,
    },
    DistributedScheduleStatus.RUNNING: {
        DistributedScheduleStatus.COMPLETED,
        DistributedScheduleStatus.FAILED,
        DistributedScheduleStatus.CANCELLED,
        DistributedScheduleStatus.UNKNOWN_OUTCOME,
        DistributedScheduleStatus.SCHEDULED,
    },
    DistributedScheduleStatus.UNKNOWN_OUTCOME: {
        DistributedScheduleStatus.COMPLETED,
        DistributedScheduleStatus.FAILED,
        DistributedScheduleStatus.CANCELLED,
        DistributedScheduleStatus.EXPIRED,
        DistributedScheduleStatus.SCHEDULED,
    },
    DistributedScheduleStatus.PAUSED: {
        DistributedScheduleStatus.SCHEDULED,
        DistributedScheduleStatus.DUE,
        DistributedScheduleStatus.CANCELLED,
        DistributedScheduleStatus.EXPIRED,
    },
    DistributedScheduleStatus.COMPLETED: {
        DistributedScheduleStatus.SCHEDULED,
    },
    DistributedScheduleStatus.FAILED: {
        DistributedScheduleStatus.SCHEDULED,
    },
    DistributedScheduleStatus.CANCELLED: set(),
    DistributedScheduleStatus.EXPIRED: set(),
}

OCCURRENCE_TRANSITIONS: Dict[DistributedOccurrenceStatus, Set[DistributedOccurrenceStatus]] = {
    DistributedOccurrenceStatus.NOT_DISPATCHED: {
        DistributedOccurrenceStatus.DISPATCH_PENDING,
        DistributedOccurrenceStatus.SKIPPED,
        DistributedOccurrenceStatus.EXPIRED,
        DistributedOccurrenceStatus.CANCELLED,
        DistributedOccurrenceStatus.FAILED,
    },
    DistributedOccurrenceStatus.DISPATCH_PENDING: {
        DistributedOccurrenceStatus.RECEIPT_RECEIVED,
        DistributedOccurrenceStatus.RUNNING,
        DistributedOccurrenceStatus.COMPLETED,
        DistributedOccurrenceStatus.FAILED,
        DistributedOccurrenceStatus.CANCELLED,
        DistributedOccurrenceStatus.UNKNOWN_OUTCOME,
    },
    DistributedOccurrenceStatus.RECEIPT_RECEIVED: {
        DistributedOccurrenceStatus.RUNNING,
        DistributedOccurrenceStatus.COMPLETED,
        DistributedOccurrenceStatus.FAILED,
        DistributedOccurrenceStatus.CANCELLED,
        DistributedOccurrenceStatus.UNKNOWN_OUTCOME,
    },
    DistributedOccurrenceStatus.RUNNING: {
        DistributedOccurrenceStatus.COMPLETED,
        DistributedOccurrenceStatus.FAILED,
        DistributedOccurrenceStatus.CANCELLED,
        DistributedOccurrenceStatus.UNKNOWN_OUTCOME,
    },
    DistributedOccurrenceStatus.UNKNOWN_OUTCOME: {
        DistributedOccurrenceStatus.COMPLETED,
        DistributedOccurrenceStatus.FAILED,
        DistributedOccurrenceStatus.CANCELLED,
        DistributedOccurrenceStatus.DISPATCH_PENDING,
    },
    DistributedOccurrenceStatus.COMPLETED: set(),
    DistributedOccurrenceStatus.FAILED: set(),
    DistributedOccurrenceStatus.CANCELLED: set(),
    DistributedOccurrenceStatus.EXPIRED: set(),
    DistributedOccurrenceStatus.SKIPPED: set(),
}


class DistributedScheduleStateMachine:
    """Enforces centralized valid schedule & occurrence status transitions."""

    @staticmethod
    def transition_schedule(
        current: DistributedScheduleStatus,
        target: DistributedScheduleStatus,
        *,
        schedule_id: str = "",
    ) -> DistributedScheduleStatus:
        if current == target:
            return current
        if target not in SCHEDULE_TRANSITIONS.get(current, set()):
            raise DistributedScheduleStateError(
                f"Illegal distributed schedule transition '{current.value}' -> '{target.value}' for '{schedule_id}'."
            )
        return target

    @staticmethod
    def transition_occurrence(
        current: DistributedOccurrenceStatus,
        target: DistributedOccurrenceStatus,
        *,
        occurrence_id: str = "",
    ) -> DistributedOccurrenceStatus:
        if current == target:
            return current
        if target not in OCCURRENCE_TRANSITIONS.get(current, set()):
            raise DistributedScheduleStateError(
                f"Illegal distributed occurrence transition '{current.value}' -> '{target.value}' for '{occurrence_id}'."
            )
        return target


def build_occurrence_idempotency_key(schedule_id: str, scheduled_for_utc: float) -> str:
    """Create deterministic per-occurrence idempotency key anchored to scheduled second."""
    bucket = int(round(float(scheduled_for_utc)))
    raw = f"dsched_occ:{schedule_id}:{bucket}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:40]


@dataclass(frozen=True)
class DistributedSchedulingConfig:
    """Disabled-by-default Hub distributed scheduling configuration."""

    enabled: bool = False
    max_active_schedules: int = 64
    max_retries: int = 2
    default_dispatch_timeout_seconds: float = 15.0
    grace_window_seconds: float = 60.0
    require_worker_online_for_dispatch: bool = True

    def validate(self) -> None:
        if self.max_active_schedules < 1 or self.max_active_schedules > 500:
            raise DistributedScheduleValidationError("max_active_schedules must be within 1..500.")
        if self.max_retries < 0 or self.max_retries > 5:
            raise DistributedScheduleValidationError("max_retries must be within 0..5.")
        if self.default_dispatch_timeout_seconds <= 0 or self.default_dispatch_timeout_seconds > 300.0:
            raise DistributedScheduleValidationError(
                "default_dispatch_timeout_seconds must be within (0, 300]."
            )
        if self.grace_window_seconds < 0:
            raise DistributedScheduleValidationError("grace_window_seconds must be >= 0.")

    @classmethod
    def from_jarvis_config(cls, cfg: JarvisConfig) -> "DistributedSchedulingConfig":
        inst = cls(
            enabled=bool(getattr(cfg, "distributed_scheduling_enabled", False)),
            max_active_schedules=int(getattr(cfg, "distributed_scheduling_max_active", 64)),
            max_retries=int(getattr(cfg, "distributed_scheduling_max_retries", 2)),
            default_dispatch_timeout_seconds=float(
                getattr(cfg, "distributed_scheduling_default_timeout", 15.0)
            ),
            require_worker_online_for_dispatch=bool(
                getattr(cfg, "distributed_scheduling_require_online", True)
            ),
        )
        inst.validate()
        return inst


@dataclass
class DistributedScheduleRetryPolicy:
    """Bounded dispatch retry settings for verified pre-receipt failures only."""

    max_retries: int = 2
    backoff_base_seconds: float = 0.25
    backoff_max_seconds: float = 10.0

    def validate(self) -> None:
        if self.max_retries < 0 or self.max_retries > 5:
            raise DistributedScheduleValidationError("retry_policy.max_retries must be within 0..5.")
        if self.backoff_base_seconds <= 0 or self.backoff_max_seconds < self.backoff_base_seconds:
            raise DistributedScheduleValidationError("Invalid retry backoff parameters.")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "max_retries": self.max_retries,
            "backoff_base_seconds": self.backoff_base_seconds,
            "backoff_max_seconds": self.backoff_max_seconds,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DistributedScheduleRetryPolicy":
        p = cls(
            max_retries=int(data.get("max_retries", 2)),
            backoff_base_seconds=float(data.get("backoff_base_seconds", 0.25)),
            backoff_max_seconds=float(data.get("backoff_max_seconds", 10.0)),
        )
        p.validate()
        return p


@dataclass
class DistributedSchedule:
    """Persistent Hub-owned distributed schedule definition."""

    schedule_id: str = field(default_factory=lambda: f"dsched_{uuid.uuid4().hex[:12]}")
    task_id: str = field(default_factory=lambda: f"dtask_{uuid.uuid4().hex[:10]}")
    name: str = ""
    description: str = ""
    hub_id: str = ""
    target_worker_id: str = ""
    capability_id: str = ""
    capability_version: str = "1.0.0"
    arguments: Dict[str, Any] = field(default_factory=dict)
    args_digest: str = ""
    resource: str = "*"
    schedule_type: ScheduleType = ScheduleType.ONE_TIME
    recurrence_rule: Optional[RecurrenceRule] = None
    timezone_name: str = "UTC"
    windows_timezone: Optional[str] = None
    scheduled_for_utc: float = 0.0
    next_run_utc: Optional[float] = None
    expires_at_utc: Optional[float] = None
    execution_limit: Optional[int] = None
    misfire_policy: DistributedMisfirePolicy = DistributedMisfirePolicy.SKIP
    retry_policy: DistributedScheduleRetryPolicy = field(default_factory=DistributedScheduleRetryPolicy)
    status: DistributedScheduleStatus = DistributedScheduleStatus.SCHEDULED
    requires_approval: bool = False
    declared_risk: UnifiedRiskLevel = UnifiedRiskLevel.LOW
    requested_by: str = "hub_user"
    requested_by_ai: bool = False
    version: int = 1
    execution_count: int = 0
    missed_count: int = 0
    failure_count: int = 0
    last_run_utc: Optional[float] = None
    last_occurrence_id: Optional[str] = None
    last_remote_task_id: Optional[str] = None
    last_error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at_utc: str = field(default_factory=utc_now_iso)
    updated_at_utc: str = field(default_factory=utc_now_iso)

    def __post_init__(self) -> None:
        if not self.args_digest:
            self.args_digest = canonical_args_digest(self.arguments or {})

    def validate(self) -> None:
        if not self.schedule_id or not self.schedule_id.strip():
            raise DistributedScheduleValidationError("schedule_id cannot be empty.")
        if not self.name or not self.name.strip():
            raise DistributedScheduleValidationError("Schedule name cannot be empty.")
        if not is_valid_device_uuid(self.hub_id):
            raise DistributedScheduleValidationError("Valid UUIDv4 hub_id required.")
        if not is_valid_device_uuid(self.target_worker_id):
            raise DistributedScheduleValidationError(
                "Explicit valid UUIDv4 target_worker_id is required (no auto-selection)."
            )
        if not self.capability_id or not self.capability_id.strip():
            raise DistributedScheduleValidationError("capability_id cannot be empty.")
        TimezoneService.get_tzinfo(self.timezone_name)
        if self.schedule_type == ScheduleType.RECURRING and self.recurrence_rule is None:
            raise DistributedScheduleValidationError("RECURRING schedule requires recurrence_rule.")
        if self.expires_at_utc is not None and self.expires_at_utc <= 0:
            raise DistributedScheduleValidationError("expires_at_utc must be positive when set.")
        if self.execution_limit is not None and self.execution_limit < 1:
            raise DistributedScheduleValidationError("execution_limit must be >= 1.")
        self.retry_policy.validate()
        if self.args_digest != canonical_args_digest(self.arguments or {}):
            raise DistributedScheduleValidationError("Schedule arguments digest mismatch.")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schedule_id": self.schedule_id,
            "task_id": self.task_id,
            "name": self.name,
            "description": self.description,
            "hub_id": self.hub_id,
            "target_worker_id": self.target_worker_id,
            "capability_id": self.capability_id,
            "capability_version": self.capability_version,
            "arguments": dict(self.arguments),
            "args_digest": self.args_digest,
            "resource": self.resource,
            "schedule_type": self.schedule_type.value,
            "recurrence_rule": self.recurrence_rule.to_dict() if self.recurrence_rule else None,
            "timezone_name": self.timezone_name,
            "windows_timezone": self.windows_timezone,
            "scheduled_for_utc": self.scheduled_for_utc,
            "next_run_utc": self.next_run_utc,
            "expires_at_utc": self.expires_at_utc,
            "execution_limit": self.execution_limit,
            "misfire_policy": self.misfire_policy.value,
            "retry_policy": self.retry_policy.to_dict(),
            "status": self.status.value,
            "requires_approval": self.requires_approval,
            "declared_risk": self.declared_risk.value,
            "requested_by": self.requested_by,
            "requested_by_ai": self.requested_by_ai,
            "version": self.version,
            "execution_count": self.execution_count,
            "missed_count": self.missed_count,
            "failure_count": self.failure_count,
            "last_run_utc": self.last_run_utc,
            "last_occurrence_id": self.last_occurrence_id,
            "last_remote_task_id": self.last_remote_task_id,
            "last_error": self.last_error,
            "metadata": dict(self.metadata),
            "created_at_utc": self.created_at_utc,
            "updated_at_utc": self.updated_at_utc,
        }


@dataclass
class DistributedScheduledOccurrence:
    """Persistent execution instance of a single scheduled occurrence."""

    occurrence_id: str = field(default_factory=lambda: f"docc_{uuid.uuid4().hex[:12]}")
    schedule_id: str = ""
    schedule_version: int = 1
    hub_id: str = ""
    target_worker_id: str = ""
    capability_id: str = ""
    arguments: Dict[str, Any] = field(default_factory=dict)
    args_digest: str = ""
    idempotency_key: str = ""
    scheduled_for_utc: float = 0.0
    scheduled_local_iso: str = ""
    timezone_name: str = "UTC"
    status: DistributedOccurrenceStatus = DistributedOccurrenceStatus.NOT_DISPATCHED
    attempt_count: int = 0
    max_retries: int = 2
    is_misfire: bool = False
    misfire_policy_applied: str = ""
    remote_task_id: Optional[str] = None
    operation_id: Optional[str] = None
    approval_token_id: Optional[str] = None
    dispatched_at_utc: Optional[float] = None
    receipt_received_at_utc: Optional[float] = None
    completed_at_utc: Optional[float] = None
    error_code: str = ""
    error_message: str = ""
    outcome_summary: str = ""
    needs_reconciliation: bool = False
    created_at_utc: str = field(default_factory=utc_now_iso)
    updated_at_utc: str = field(default_factory=utc_now_iso)

    def __post_init__(self) -> None:
        if not self.args_digest:
            self.args_digest = canonical_args_digest(self.arguments or {})
        if not self.idempotency_key and self.schedule_id:
            self.idempotency_key = build_occurrence_idempotency_key(
                self.schedule_id, self.scheduled_for_utc
            )


@dataclass
class DistributedDispatchAttempt:
    """Durable attempt telemetry tied to one scheduled occurrence."""

    attempt_id: str = field(default_factory=lambda: f"datt_{uuid.uuid4().hex[:12]}")
    occurrence_id: str = ""
    schedule_id: str = ""
    attempt_no: int = 1
    remote_task_id: str = ""
    target_worker_id: str = ""
    idempotency_key: str = ""
    status: str = "DISPATCH_PENDING"
    error_code: str = ""
    error_message: str = ""
    dispatched_at_utc: str = field(default_factory=utc_now_iso)
    finished_at_utc: Optional[str] = None


@dataclass
class ScheduleDispatchRequest:
    """JARVIS-DIST/1.0 wire payload for SCHEDULE_DISPATCH."""

    schedule_id: str
    occurrence_id: str
    hub_id: str
    target_worker_id: str
    schedule_version: int
    scheduled_for_utc: float
    task_request: RemoteTaskRequest
    sent_at_utc: str = field(default_factory=utc_now_iso)
    expires_at_utc: str = ""

    def __post_init__(self) -> None:
        if not self.expires_at_utc:
            self.expires_at_utc = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "schedule_id": self.schedule_id,
            "occurrence_id": self.occurrence_id,
            "hub_id": self.hub_id,
            "target_worker_id": self.target_worker_id,
            "schedule_version": int(self.schedule_version),
            "scheduled_for_utc": float(self.scheduled_for_utc),
            "task_request": self.task_request.to_wire_dict(),
            "sent_at_utc": self.sent_at_utc,
            "expires_at_utc": self.expires_at_utc,
        }

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "ScheduleDispatchRequest":
        req = cls(
            schedule_id=str(data["schedule_id"]),
            occurrence_id=str(data["occurrence_id"]),
            hub_id=str(data["hub_id"]),
            target_worker_id=str(data["target_worker_id"]),
            schedule_version=int(data["schedule_version"]),
            scheduled_for_utc=float(data["scheduled_for_utc"]),
            task_request=RemoteTaskRequest.from_wire_dict(data["task_request"]),
            sent_at_utc=str(data.get("sent_at_utc") or utc_now_iso()),
            expires_at_utc=str(data.get("expires_at_utc") or ""),
        )
        if not req.schedule_id or not req.occurrence_id:
            raise DistributedScheduleValidationError("Missing schedule_id/occurrence_id on dispatch frame.")
        if not is_valid_device_uuid(req.hub_id) or not is_valid_device_uuid(req.target_worker_id):
            raise DistributedScheduleValidationError("Invalid Hub/Worker UUIDv4 on schedule dispatch frame.")
        if req.task_request.hub_id != req.hub_id or req.task_request.worker_node_id != req.target_worker_id:
            raise DistributedScheduleValidationError("Envelope Hub/Worker mismatch with inner task_request.")
        if req.expires_at_utc and parse_utc(req.expires_at_utc) < datetime.now(timezone.utc):
            raise DistributedScheduleValidationError("ScheduleDispatchRequest expired.")
        return req


@dataclass
class ScheduleReceiptMessage:
    """JARVIS-DIST/1.0 wire payload for SCHEDULE_RECEIPT."""

    schedule_id: str
    occurrence_id: str
    worker_node_id: str
    receipt: RemoteExecutionReceipt
    received_at_utc: str = field(default_factory=utc_now_iso)

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "schedule_id": self.schedule_id,
            "occurrence_id": self.occurrence_id,
            "worker_node_id": self.worker_node_id,
            "receipt": self.receipt.to_wire_dict(),
            "received_at_utc": self.received_at_utc,
        }

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "ScheduleReceiptMessage":
        return cls(
            schedule_id=str(data["schedule_id"]),
            occurrence_id=str(data["occurrence_id"]),
            worker_node_id=str(data["worker_node_id"]),
            receipt=RemoteExecutionReceipt.from_wire_dict(data["receipt"]),
            received_at_utc=str(data.get("received_at_utc") or utc_now_iso()),
        )


@dataclass
class ScheduleStatusQueryMessage:
    """JARVIS-DIST/1.0 wire payload for SCHEDULE_STATUS_QUERY."""

    hub_id: str
    worker_node_id: str
    schedule_id: str
    occurrence_id: str
    remote_task_id: str

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "hub_id": self.hub_id,
            "worker_node_id": self.worker_node_id,
            "schedule_id": self.schedule_id,
            "occurrence_id": self.occurrence_id,
            "remote_task_id": self.remote_task_id,
        }

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "ScheduleStatusQueryMessage":
        return cls(
            hub_id=str(data["hub_id"]),
            worker_node_id=str(data["worker_node_id"]),
            schedule_id=str(data["schedule_id"]),
            occurrence_id=str(data["occurrence_id"]),
            remote_task_id=str(data["remote_task_id"]),
        )


@dataclass
class ScheduleStatusResponseMessage:
    """JARVIS-DIST/1.0 wire payload for SCHEDULE_STATUS_RESPONSE."""

    hub_id: str
    worker_node_id: str
    schedule_id: str
    occurrence_id: str
    remote_task_id: str
    task_status: RemoteTaskStatusResponse

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "hub_id": self.hub_id,
            "worker_node_id": self.worker_node_id,
            "schedule_id": self.schedule_id,
            "occurrence_id": self.occurrence_id,
            "remote_task_id": self.remote_task_id,
            "task_status": self.task_status.to_wire_dict(),
        }

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "ScheduleStatusResponseMessage":
        return cls(
            hub_id=str(data["hub_id"]),
            worker_node_id=str(data["worker_node_id"]),
            schedule_id=str(data["schedule_id"]),
            occurrence_id=str(data["occurrence_id"]),
            remote_task_id=str(data["remote_task_id"]),
            task_status=RemoteTaskStatusResponse.from_wire_dict(data["task_status"]),
        )


@dataclass
class ScheduleCancelMessage:
    """JARVIS-DIST/1.0 wire payload for SCHEDULE_CANCEL."""

    hub_id: str
    worker_node_id: str
    schedule_id: str
    occurrence_id: str
    remote_task_id: str
    reason: str = "Hub schedule cancelled"
    requested_at_utc: str = field(default_factory=utc_now_iso)

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "hub_id": self.hub_id,
            "worker_node_id": self.worker_node_id,
            "schedule_id": self.schedule_id,
            "occurrence_id": self.occurrence_id,
            "remote_task_id": self.remote_task_id,
            "reason": self.reason,
            "requested_at_utc": self.requested_at_utc,
        }

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "ScheduleCancelMessage":
        return cls(
            hub_id=str(data["hub_id"]),
            worker_node_id=str(data["worker_node_id"]),
            schedule_id=str(data["schedule_id"]),
            occurrence_id=str(data["occurrence_id"]),
            remote_task_id=str(data["remote_task_id"]),
            reason=str(data.get("reason", "Hub schedule cancelled")),
            requested_at_utc=str(data.get("requested_at_utc") or utc_now_iso()),
        )


@dataclass
class ScheduleCancelAckMessage:
    """JARVIS-DIST/1.0 wire payload for SCHEDULE_CANCEL_ACK."""

    hub_id: str
    worker_node_id: str
    schedule_id: str
    occurrence_id: str
    remote_task_id: str
    cancelled: bool
    state: Optional[RemoteTaskState] = None
    message: str = ""
    acked_at_utc: str = field(default_factory=utc_now_iso)

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "hub_id": self.hub_id,
            "worker_node_id": self.worker_node_id,
            "schedule_id": self.schedule_id,
            "occurrence_id": self.occurrence_id,
            "remote_task_id": self.remote_task_id,
            "cancelled": bool(self.cancelled),
            "state": self.state.value if self.state else None,
            "message": self.message,
            "acked_at_utc": self.acked_at_utc,
        }

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "ScheduleCancelAckMessage":
        st_raw = data.get("state")
        return cls(
            hub_id=str(data["hub_id"]),
            worker_node_id=str(data["worker_node_id"]),
            schedule_id=str(data["schedule_id"]),
            occurrence_id=str(data["occurrence_id"]),
            remote_task_id=str(data["remote_task_id"]),
            cancelled=bool(data["cancelled"]),
            state=RemoteTaskState(st_raw) if st_raw else None,
            message=str(data.get("message", "")),
            acked_at_utc=str(data.get("acked_at_utc") or utc_now_iso()),
        )
