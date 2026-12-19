"""Canonical models, configuration, state machine & wire schemas for Gate 6 Remote Worker Execution."""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from jarvis.config import JarvisConfig
from jarvis.distributed.exceptions import (
    RemoteTaskStateError,
    RemoteTaskValidationError,
)
from jarvis.distributed.identity.models import CURRENT_PROTOCOL_VERSION, is_valid_device_uuid, utc_now_iso
from jarvis.distributed.security.models import DistributedApprovalToken, RemoteOperationRequest, parse_utc
from jarvis.security.models import UnifiedRiskLevel, canonical_args_digest


class RemoteTaskState(str, Enum):
    """Formal finite state machine states for Gate 6 remote tasks."""

    CREATED = "CREATED"
    RECEIVED = "RECEIVED"
    VALIDATING = "VALIDATING"
    AUTHORIZED = "AUTHORIZED"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"
    REJECTED = "REJECTED"


TERMINAL_REMOTE_STATES: frozenset[RemoteTaskState] = frozenset(
    {
        RemoteTaskState.COMPLETED,
        RemoteTaskState.FAILED,
        RemoteTaskState.CANCELLED,
        RemoteTaskState.TIMED_OUT,
        RemoteTaskState.REJECTED,
    }
)


REMOTE_TASK_TRANSITIONS: Dict[RemoteTaskState, Set[RemoteTaskState]] = {
    RemoteTaskState.CREATED: {
        RemoteTaskState.RECEIVED,
        RemoteTaskState.VALIDATING,
        RemoteTaskState.AUTHORIZED,
        RemoteTaskState.REJECTED,
        RemoteTaskState.FAILED,
        RemoteTaskState.CANCELLED,
    },
    RemoteTaskState.RECEIVED: {
        RemoteTaskState.VALIDATING,
        RemoteTaskState.REJECTED,
        RemoteTaskState.FAILED,
        RemoteTaskState.CANCELLED,
    },
    RemoteTaskState.VALIDATING: {
        RemoteTaskState.AUTHORIZED,
        RemoteTaskState.REJECTED,
        RemoteTaskState.FAILED,
        RemoteTaskState.CANCELLED,
    },
    RemoteTaskState.AUTHORIZED: {
        RemoteTaskState.QUEUED,
        RemoteTaskState.RUNNING,
        RemoteTaskState.REJECTED,
        RemoteTaskState.CANCELLED,
        RemoteTaskState.FAILED,
        RemoteTaskState.UNKNOWN_OUTCOME,
    },
    RemoteTaskState.QUEUED: {
        RemoteTaskState.RUNNING,
        RemoteTaskState.CANCEL_REQUESTED,
        RemoteTaskState.CANCELLED,
        RemoteTaskState.REJECTED,
        RemoteTaskState.TIMED_OUT,
        RemoteTaskState.FAILED,
        RemoteTaskState.UNKNOWN_OUTCOME,
    },
    RemoteTaskState.RUNNING: {
        RemoteTaskState.COMPLETED,
        RemoteTaskState.FAILED,
        RemoteTaskState.REJECTED,
        RemoteTaskState.CANCEL_REQUESTED,
        RemoteTaskState.CANCELLED,
        RemoteTaskState.TIMED_OUT,
        RemoteTaskState.UNKNOWN_OUTCOME,
    },
    RemoteTaskState.CANCEL_REQUESTED: {
        RemoteTaskState.CANCELLED,
        RemoteTaskState.COMPLETED,
        RemoteTaskState.FAILED,
        RemoteTaskState.TIMED_OUT,
        RemoteTaskState.UNKNOWN_OUTCOME,
    },
    RemoteTaskState.UNKNOWN_OUTCOME: {
        RemoteTaskState.COMPLETED,
        RemoteTaskState.FAILED,
        RemoteTaskState.CANCELLED,
        RemoteTaskState.TIMED_OUT,
        RemoteTaskState.REJECTED,
    },
    RemoteTaskState.COMPLETED: set(),
    RemoteTaskState.FAILED: set(),
    RemoteTaskState.CANCELLED: set(),
    RemoteTaskState.TIMED_OUT: set(),
    RemoteTaskState.REJECTED: set(),
}


def validate_remote_task_transition(
    current: RemoteTaskState,
    target: RemoteTaskState,
    *,
    task_id: str = "",
) -> RemoteTaskState:
    """Enforce legal remote task state transitions centrally."""
    if current == target:
        return current
    allowed = REMOTE_TASK_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise RemoteTaskStateError(
            f"Illegal remote task state transition '{current.value}' -> '{target.value}' for task '{task_id}'."
        )
    return target


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


@dataclass(frozen=True)
class RemoteExecutionConfig:
    """Secure-by-default remote execution configuration (disabled until explicitly opted in)."""

    enabled: bool = False
    enabled_worker_nodes: Tuple[str, ...] = ()
    enabled_capabilities: Tuple[str, ...] = (
        "worker.get_status",
        "worker.get_resource_snapshot",
    )
    max_concurrent_tasks: int = 2
    max_queue_size: int = 8
    default_timeout_seconds: float = 10.0
    max_timeout_seconds: float = 30.0
    max_input_bytes: int = 16_384
    max_output_bytes: int = 32_768
    allowed_roots: Tuple[Path, ...] = ()
    allowed_extensions: Tuple[str, ...] = (".txt", ".md", ".json", ".log", ".csv")
    cancellation_grace_seconds: float = 2.0
    history_retention: int = 200

    def validate(self) -> None:
        if self.max_concurrent_tasks < 1 or self.max_concurrent_tasks > 8:
            raise RemoteTaskValidationError("max_concurrent_tasks must be within 1..8.")
        if self.max_queue_size < 1 or self.max_queue_size > 64:
            raise RemoteTaskValidationError("max_queue_size must be within 1..64.")
        if self.default_timeout_seconds <= 0 or self.default_timeout_seconds > self.max_timeout_seconds:
            raise RemoteTaskValidationError("default_timeout_seconds must be > 0 and <= max_timeout_seconds.")
        if self.max_timeout_seconds <= 0 or self.max_timeout_seconds > 300.0:
            raise RemoteTaskValidationError("max_timeout_seconds must be within (0, 300].")
        if self.max_input_bytes < 256 or self.max_input_bytes > 131_072:
            raise RemoteTaskValidationError("max_input_bytes must be within 256..131072.")
        if self.max_output_bytes < 256 or self.max_output_bytes > 200_000:
            raise RemoteTaskValidationError("max_output_bytes must be within 256..200000.")
        if self.cancellation_grace_seconds <= 0:
            raise RemoteTaskValidationError("cancellation_grace_seconds must be > 0.")
        if self.history_retention < 10:
            raise RemoteTaskValidationError("history_retention must be >= 10.")

    def is_worker_enabled(self, worker_node_id: str) -> bool:
        if not self.enabled:
            return False
        if not self.enabled_worker_nodes:
            return False
        return worker_node_id in self.enabled_worker_nodes

    def is_capability_enabled(self, capability_id: str) -> bool:
        if not self.enabled:
            return False
        clean = (capability_id or "").strip().lower()
        return clean in {c.strip().lower() for c in self.enabled_capabilities}

    @classmethod
    def from_jarvis_config(cls, cfg: JarvisConfig) -> "RemoteExecutionConfig":
        workers = tuple(
            w.strip()
            for w in (getattr(cfg, "remote_execution_allowed_workers_str", "") or "").split(",")
            if w.strip()
        )
        caps = tuple(
            c.strip().lower()
            for c in (getattr(cfg, "remote_execution_enabled_capabilities_str", "") or "").split(",")
            if c.strip()
        )
        roots = tuple(
            Path(p.strip()).resolve()
            for p in (getattr(cfg, "remote_execution_allowed_roots_str", "") or "").split(";")
            if p.strip()
        )
        exts = tuple(
            (e.strip().lower() if e.strip().startswith(".") else f".{e.strip().lower()}")
            for e in (getattr(cfg, "remote_execution_allowed_extensions_str", "") or "").split(",")
            if e.strip()
        )
        out = cls(
            enabled=bool(getattr(cfg, "remote_execution_enabled", False)),
            enabled_worker_nodes=workers,
            enabled_capabilities=caps,
            max_concurrent_tasks=int(getattr(cfg, "remote_execution_max_concurrent", 2)),
            max_queue_size=int(getattr(cfg, "remote_execution_max_queue_size", 8)),
            default_timeout_seconds=float(getattr(cfg, "remote_execution_default_timeout", 10.0)),
            max_timeout_seconds=float(getattr(cfg, "remote_execution_max_timeout", 30.0)),
            max_input_bytes=int(getattr(cfg, "remote_execution_max_input_bytes", 16_384)),
            max_output_bytes=int(getattr(cfg, "remote_execution_max_output_bytes", 32_768)),
            allowed_roots=roots,
            allowed_extensions=exts or (".txt", ".md", ".json", ".log", ".csv"),
            cancellation_grace_seconds=float(getattr(cfg, "remote_execution_cancellation_grace", 2.0)),
            history_retention=int(getattr(cfg, "remote_execution_history_retention", 200)),
        )
        out.validate()
        return out


@dataclass
class RemoteExecutionContext:
    """Runtime execution guard context passed to registered capability handlers."""

    task_id: str
    hub_id: str
    worker_node_id: str
    deadline_monotonic: float
    cancel_event: threading.Event
    is_safe_check: Callable[[], Tuple[bool, str, str]]

    def remaining_seconds(self) -> float:
        return max(0.0, self.deadline_monotonic - time.monotonic())

    def check_safe_to_continue(self) -> Tuple[bool, str, str]:
        if self.cancel_event.is_set():
            return False, "CANCELLED", "Task cancelled cleanly by Hub request."
        if time.monotonic() >= self.deadline_monotonic:
            return False, "TIMED_OUT", "Task exceeded configured execution timeout."
        ok, code, reason = self.is_safe_check()
        if not ok:
            return False, code, reason
        return True, "OK", ""


@dataclass(frozen=True)
class RemoteCapabilitySpec:
    """Explicit worker-side typed capability declaration & handler binding."""

    capability_id: str
    name: str
    description: str
    version: str
    input_schema: Dict[str, Dict[str, Any]]
    output_schema: Dict[str, Dict[str, Any]]
    risk_level: UnifiedRiskLevel
    required_permissions: Tuple[str, ...]
    allowed_resource_scope: str
    timeout_seconds: float
    max_output_bytes: int
    requires_approval: bool
    is_idempotent: bool
    supports_cancellation: bool
    has_external_effects: bool
    handler: Callable[[Dict[str, Any], RemoteExecutionContext], Dict[str, Any]]
    enabled: bool = True

    def summary_dict(self) -> Dict[str, Any]:
        return {
            "capability_id": self.capability_id,
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "risk_level": self.risk_level.value,
            "required_permissions": list(self.required_permissions),
            "allowed_resource_scope": self.allowed_resource_scope,
            "timeout_seconds": self.timeout_seconds,
            "max_output_bytes": self.max_output_bytes,
            "requires_approval": self.requires_approval,
            "is_idempotent": self.is_idempotent,
            "supports_cancellation": self.supports_cancellation,
            "has_external_effects": self.has_external_effects,
            "enabled": self.enabled,
        }


@dataclass
class RemoteTaskRequest:
    """Typed, immutable-intent remote execution request bound to a Gate 5 approval token."""

    task_id: str
    correlation_id: str
    hub_id: str
    worker_node_id: str
    capability_id: str
    capability_version: str
    operation_id: str
    resource: str = "*"
    arguments: Dict[str, Any] = field(default_factory=dict)
    args_digest: str = ""
    approval_token: Optional[DistributedApprovalToken] = None
    protocol_version: str = CURRENT_PROTOCOL_VERSION
    created_at_utc: str = field(default_factory=utc_now_iso)
    expires_at_utc: str = field(
        default_factory=lambda: (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
    )
    requested_timeout_seconds: float = 10.0
    idempotency_key: str = ""

    def __post_init__(self) -> None:
        self.capability_id = (self.capability_id or "").strip().lower()
        if not self.args_digest:
            self.args_digest = canonical_args_digest(self.arguments)

    def computed_args_digest(self) -> str:
        return canonical_args_digest(self.arguments)

    def is_expired(self, now: Optional[datetime] = None) -> bool:
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        return cur > parse_utc(self.expires_at_utc)

    def validate_structure(self, *, max_input_bytes: int = 16_384) -> None:
        if self.protocol_version != CURRENT_PROTOCOL_VERSION:
            raise RemoteTaskValidationError(f"Unsupported task protocol version '{self.protocol_version}'.")
        for label, val in (
            ("task_id", self.task_id),
            ("operation_id", self.operation_id),
            ("capability_id", self.capability_id),
            ("capability_version", self.capability_version),
            ("correlation_id", self.correlation_id),
        ):
            if not isinstance(val, str) or not val.strip() or len(val) > 96:
                raise RemoteTaskValidationError(f"Invalid or oversized '{label}'.")
        if not is_valid_device_uuid(self.hub_id) or not is_valid_device_uuid(self.worker_node_id):
            raise RemoteTaskValidationError("RemoteTaskRequest requires valid UUIDv4 hub_id & worker_node_id.")
        if not isinstance(self.arguments, dict):
            raise RemoteTaskValidationError("RemoteTaskRequest arguments must be a dictionary.")
        encoded_size = len(_canonical_json_bytes(self.arguments))
        if encoded_size > max_input_bytes:
            raise RemoteTaskValidationError(
                f"RemoteTaskRequest arguments size ({encoded_size} bytes) exceeds max ({max_input_bytes} bytes)."
            )
        if self.requested_timeout_seconds <= 0 or self.requested_timeout_seconds > 300.0:
            raise RemoteTaskValidationError("requested_timeout_seconds must be within (0, 300].")
        if len(self.idempotency_key) > 128:
            raise RemoteTaskValidationError("idempotency_key exceeds 128 characters.")
        if len(self.args_digest) != 64 or self.args_digest.lower() != self.computed_args_digest():
            raise RemoteTaskValidationError("RemoteTaskRequest args_digest does not match canonical arguments.")

    def to_remote_operation_request(
        self,
        *,
        declared_risk: Optional[UnifiedRiskLevel] = None,
        requested_by: str = "hub_user",
        requested_by_ai: bool = False,
        is_voice: bool = False,
        session_id: str = "default",
    ) -> RemoteOperationRequest:
        return RemoteOperationRequest(
            operation_id=self.operation_id,
            operation_type=f"remote_task:{self.capability_id}",
            worker_node_id=self.worker_node_id,
            capability=self.capability_id,
            resource=self.resource,
            arguments=dict(self.arguments),
            declared_risk=declared_risk,
            requested_by=requested_by,
            requested_by_ai=requested_by_ai,
            is_voice=is_voice,
            session_id=session_id,
            created_at_utc=self.created_at_utc,
            expires_at_utc=self.expires_at_utc,
            correlation_id=self.correlation_id,
        )

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "protocol_version": self.protocol_version,
            "task_id": self.task_id,
            "correlation_id": self.correlation_id,
            "hub_id": self.hub_id,
            "worker_node_id": self.worker_node_id,
            "capability_id": self.capability_id,
            "capability_version": self.capability_version,
            "operation_id": self.operation_id,
            "resource": self.resource,
            "arguments": dict(self.arguments),
            "args_digest": self.args_digest,
            "approval_token": self.approval_token.to_wire_dict() if self.approval_token else None,
            "created_at_utc": self.created_at_utc,
            "expires_at_utc": self.expires_at_utc,
            "requested_timeout_seconds": float(self.requested_timeout_seconds),
            "idempotency_key": self.idempotency_key,
        }

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "RemoteTaskRequest":
        if not isinstance(data, dict):
            raise RemoteTaskValidationError("Malformed RemoteTaskRequest payload: expected dict.")
        required = {
            "protocol_version",
            "task_id",
            "correlation_id",
            "hub_id",
            "worker_node_id",
            "capability_id",
            "capability_version",
            "operation_id",
            "arguments",
            "args_digest",
            "created_at_utc",
            "expires_at_utc",
            "requested_timeout_seconds",
        }
        missing = required - set(data.keys())
        if missing:
            raise RemoteTaskValidationError(f"RemoteTaskRequest missing fields: {', '.join(sorted(missing))}.")
        raw_tok = data.get("approval_token")
        tok = DistributedApprovalToken.from_wire_dict(raw_tok) if raw_tok is not None else None
        return cls(
            protocol_version=str(data["protocol_version"]),
            task_id=str(data["task_id"]),
            correlation_id=str(data["correlation_id"]),
            hub_id=str(data["hub_id"]),
            worker_node_id=str(data["worker_node_id"]),
            capability_id=str(data["capability_id"]),
            capability_version=str(data["capability_version"]),
            operation_id=str(data["operation_id"]),
            resource=str(data.get("resource", "*")),
            arguments=dict(data["arguments"]) if isinstance(data["arguments"], dict) else data["arguments"],
            args_digest=str(data["args_digest"]),
            approval_token=tok,
            created_at_utc=str(data["created_at_utc"]),
            expires_at_utc=str(data["expires_at_utc"]),
            requested_timeout_seconds=float(data["requested_timeout_seconds"]),
            idempotency_key=str(data.get("idempotency_key", "")),
        )


@dataclass
class RemoteExecutionReceipt:
    """Structured, secret-scrubbed execution receipt returned by worker and stored on Hub."""

    task_id: str
    operation_id: str
    worker_node_id: str
    capability_id: str
    capability_version: str
    final_state: RemoteTaskState
    started_at_utc: Optional[str] = None
    completed_at_utc: Optional[str] = None
    duration_seconds: float = 0.0
    result_digest: str = ""
    output: Dict[str, Any] = field(default_factory=dict)
    output_metadata: Dict[str, Any] = field(default_factory=dict)
    error_code: str = ""
    error_message: str = ""
    correlation_id: str = ""
    audit_event_id: str = ""
    idempotency_key: str = ""
    is_idempotent: bool = True

    def compute_result_digest(self) -> str:
        return hashlib.sha256(_canonical_json_bytes(self.output)).hexdigest()

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "operation_id": self.operation_id,
            "worker_node_id": self.worker_node_id,
            "capability_id": self.capability_id,
            "capability_version": self.capability_version,
            "final_state": self.final_state.value,
            "started_at_utc": self.started_at_utc,
            "completed_at_utc": self.completed_at_utc,
            "duration_seconds": round(float(self.duration_seconds), 4),
            "result_digest": self.result_digest,
            "output": dict(self.output),
            "output_metadata": dict(self.output_metadata),
            "error_code": self.error_code,
            "error_message": self.error_message,
            "correlation_id": self.correlation_id,
            "audit_event_id": self.audit_event_id,
            "idempotency_key": self.idempotency_key,
            "is_idempotent": bool(self.is_idempotent),
        }

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "RemoteExecutionReceipt":
        if not isinstance(data, dict):
            raise RemoteTaskValidationError("Malformed RemoteExecutionReceipt payload.")
        try:
            state = RemoteTaskState(str(data["final_state"]))
        except Exception as exc:
            raise RemoteTaskValidationError(f"Unknown receipt final_state '{data.get('final_state')}'.") from exc
        return cls(
            task_id=str(data["task_id"]),
            operation_id=str(data["operation_id"]),
            worker_node_id=str(data["worker_node_id"]),
            capability_id=str(data["capability_id"]),
            capability_version=str(data.get("capability_version", "1.0.0")),
            final_state=state,
            started_at_utc=data.get("started_at_utc"),
            completed_at_utc=data.get("completed_at_utc"),
            duration_seconds=float(data.get("duration_seconds", 0.0)),
            result_digest=str(data.get("result_digest", "")),
            output=dict(data.get("output") or {}),
            output_metadata=dict(data.get("output_metadata") or {}),
            error_code=str(data.get("error_code", "")),
            error_message=str(data.get("error_message", "")),
            correlation_id=str(data.get("correlation_id", "")),
            audit_event_id=str(data.get("audit_event_id", "")),
            idempotency_key=str(data.get("idempotency_key", "")),
            is_idempotent=bool(data.get("is_idempotent", True)),
        )


@dataclass(frozen=True)
class RemoteTaskCancelRequest:
    hub_id: str
    worker_node_id: str
    task_id: str
    reason: str = "Hub requested cancellation"
    correlation_id: str = field(default_factory=lambda: f"ccorr_{uuid.uuid4().hex[:10]}")
    requested_at_utc: str = field(default_factory=utc_now_iso)

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "hub_id": self.hub_id,
            "worker_node_id": self.worker_node_id,
            "task_id": self.task_id,
            "reason": self.reason[:240],
            "correlation_id": self.correlation_id,
            "requested_at_utc": self.requested_at_utc,
        }

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "RemoteTaskCancelRequest":
        return cls(
            hub_id=str(data["hub_id"]),
            worker_node_id=str(data["worker_node_id"]),
            task_id=str(data["task_id"]),
            reason=str(data.get("reason", "Hub requested cancellation")),
            correlation_id=str(data.get("correlation_id", "")),
            requested_at_utc=str(data.get("requested_at_utc", utc_now_iso())),
        )


@dataclass(frozen=True)
class RemoteTaskStatusQuery:
    hub_id: str
    worker_node_id: str
    task_id: str
    correlation_id: str = field(default_factory=lambda: f"qcorr_{uuid.uuid4().hex[:10]}")

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "hub_id": self.hub_id,
            "worker_node_id": self.worker_node_id,
            "task_id": self.task_id,
            "correlation_id": self.correlation_id,
        }

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "RemoteTaskStatusQuery":
        return cls(
            hub_id=str(data["hub_id"]),
            worker_node_id=str(data["worker_node_id"]),
            task_id=str(data["task_id"]),
            correlation_id=str(data.get("correlation_id", "")),
        )


@dataclass(frozen=True)
class RemoteTaskStatusResponse:
    task_id: str
    worker_node_id: str
    found: bool
    state: Optional[RemoteTaskState] = None
    receipt: Optional[RemoteExecutionReceipt] = None
    error_code: str = ""
    message: str = ""

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "worker_node_id": self.worker_node_id,
            "found": bool(self.found),
            "state": self.state.value if self.state else None,
            "receipt": self.receipt.to_wire_dict() if self.receipt else None,
            "error_code": self.error_code,
            "message": self.message,
        }

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "RemoteTaskStatusResponse":
        raw_state = data.get("state")
        st = RemoteTaskState(str(raw_state)) if raw_state else None
        raw_rec = data.get("receipt")
        rec = RemoteExecutionReceipt.from_wire_dict(raw_rec) if raw_rec else None
        return cls(
            task_id=str(data["task_id"]),
            worker_node_id=str(data["worker_node_id"]),
            found=bool(data.get("found", False)),
            state=st,
            receipt=rec,
            error_code=str(data.get("error_code", "")),
            message=str(data.get("message", "")),
        )


def generate_remote_task_id() -> str:
    return f"rtask_{uuid.uuid4().hex[:14]}"
