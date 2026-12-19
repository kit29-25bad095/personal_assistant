"""Typed synchronization data models, cursors, conflicts & wire contracts for Gate 7."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Tuple

from jarvis.config import JarvisConfig
from jarvis.distributed.exceptions import SyncValidationError
from jarvis.distributed.identity.models import CURRENT_PROTOCOL_VERSION, is_valid_device_uuid, utc_now_iso
from jarvis.distributed.security.models import DistributedApprovalToken, parse_utc

SUPPORTED_SYNC_RECORD_SCHEMA_VERSION = 1


class SyncRecordCategory(str, Enum):
    """Explicit allowlisted synchronization categories (everything else is excluded)."""

    APPROVED_PREFERENCES = "APPROVED_PREFERENCES"
    APPROVED_CONFIGURATION = "APPROVED_CONFIGURATION"
    REMINDER_METADATA = "REMINDER_METADATA"
    TASK_METADATA = "TASK_METADATA"
    APPROVED_MEMORY = "APPROVED_MEMORY"
    SYNC_METADATA = "SYNC_METADATA"


class SyncOperation(str, Enum):
    UPSERT = "UPSERT"
    DELETE = "DELETE"
    REVOKE = "REVOKE"


class SyncConflictStatus(str, Enum):
    PENDING_USER_REVIEW = "PENDING_USER_REVIEW"
    RESOLVED_HUB_WINS = "RESOLVED_HUB_WINS"
    RESOLVED_WORKER_WINS = "RESOLVED_WORKER_WINS"
    DISMISSED = "DISMISSED"


class SyncConflictStrategy(str, Enum):
    PRESERVE_FOR_REVIEW = "PRESERVE_FOR_REVIEW"
    HUB_AUTHORITATIVE = "HUB_AUTHORITATIVE"
    REJECT_STALE = "REJECT_STALE"


class SyncState(str, Enum):
    IDLE = "IDLE"
    SYNCING = "SYNCING"
    ACKED = "ACKED"
    CONFLICTED = "CONFLICTED"
    INTERRUPTED = "INTERRUPTED"
    BLOCKED_EMERGENCY_STOP = "BLOCKED_EMERGENCY_STOP"
    FAILED = "FAILED"


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


@dataclass(frozen=True)
class SyncConfig:
    """Secure-by-default Gate 7 synchronization settings (disabled until explicitly authorized)."""

    enabled: bool = False
    allowed_workers: Tuple[str, ...] = ()
    allowed_categories: Tuple[SyncRecordCategory, ...] = ()
    max_batch_size: int = 20
    max_payload_bytes: int = 65_536
    max_retries: int = 3
    backoff_base_seconds: float = 0.25

    def validate(self) -> None:
        if self.max_batch_size < 1 or self.max_batch_size > 100:
            raise SyncValidationError("max_batch_size must be within 1..100.")
        if self.max_payload_bytes < 512 or self.max_payload_bytes > 200_000:
            raise SyncValidationError("max_payload_bytes must be within 512..200000.")
        if self.max_retries < 0 or self.max_retries > 10:
            raise SyncValidationError("max_retries must be within 0..10.")
        if self.backoff_base_seconds <= 0:
            raise SyncValidationError("backoff_base_seconds must be > 0.")

    @classmethod
    def from_jarvis_config(cls, cfg: JarvisConfig) -> "SyncConfig":
        workers = tuple(
            w.strip()
            for w in (getattr(cfg, "distributed_sync_allowed_workers_str", "") or "").split(",")
            if w.strip()
        )
        raw_cats = [
            c.strip().upper()
            for c in (getattr(cfg, "distributed_sync_allowed_categories_str", "") or "").split(",")
            if c.strip()
        ]
        cats: List[SyncRecordCategory] = []
        for rc in raw_cats:
            cats.append(SyncRecordCategory(rc))
        out = cls(
            enabled=bool(getattr(cfg, "distributed_sync_enabled", False)),
            allowed_workers=workers,
            allowed_categories=tuple(cats),
            max_batch_size=int(getattr(cfg, "distributed_sync_max_batch_size", 20)),
            max_payload_bytes=int(getattr(cfg, "distributed_sync_max_payload_bytes", 65_536)),
            max_retries=int(getattr(cfg, "distributed_sync_max_retries", 3)),
            backoff_base_seconds=float(getattr(cfg, "distributed_sync_backoff_base_seconds", 0.25)),
        )
        out.validate()
        return out


@dataclass(frozen=True)
class SyncVersion:
    version: int = 1
    base_version: int = 0
    schema_version: int = SUPPORTED_SYNC_RECORD_SCHEMA_VERSION


@dataclass
class SyncRecord:
    """Strongly typed selective synchronization record with digest & consent flags."""

    record_id: str
    category: SyncRecordCategory
    source_device_id: str
    version: int = 1
    base_version: int = 0
    schema_version: int = SUPPORTED_SYNC_RECORD_SCHEMA_VERSION
    created_at_utc: str = field(default_factory=utc_now_iso)
    updated_at_utc: str = field(default_factory=utc_now_iso)
    payload: Dict[str, Any] = field(default_factory=dict)
    content_digest: str = ""
    sync_eligible: bool = False
    consent_granted: bool = False
    local_only: bool = True
    deleted: bool = False
    revoked: bool = False
    operation: SyncOperation = SyncOperation.UPSERT
    integrity: Dict[str, Any] = field(default_factory=dict)
    change_seq: int = 0

    def __post_init__(self) -> None:
        if not self.content_digest:
            self.content_digest = self.compute_content_digest()

    def compute_content_digest(self) -> str:
        canonical = _canonical_json_bytes(
            {
                "record_id": self.record_id,
                "category": self.category.value,
                "source_device_id": self.source_device_id,
                "version": int(self.version),
                "base_version": int(self.base_version),
                "schema_version": int(self.schema_version),
                "deleted": bool(self.deleted),
                "revoked": bool(self.revoked),
                "operation": self.operation.value,
                "payload": self.payload,
            }
        )
        return hashlib.sha256(canonical).hexdigest()

    def validate_structure(self) -> None:
        if not isinstance(self.record_id, str) or not self.record_id.strip() or len(self.record_id) > 128:
            raise SyncValidationError("SyncRecord requires a non-empty record_id <= 128 chars.")
        if not isinstance(self.category, SyncRecordCategory):
            raise SyncValidationError("Invalid SyncRecord category.")
        if not is_valid_device_uuid(self.source_device_id):
            raise SyncValidationError(f"SyncRecord requires valid UUIDv4 source_device_id, got '{self.source_device_id}'.")
        if int(self.version) < 1 or int(self.base_version) < 0:
            raise SyncValidationError("SyncRecord version must be >= 1 and base_version >= 0.")
        if int(self.schema_version) != SUPPORTED_SYNC_RECORD_SCHEMA_VERSION:
            raise SyncValidationError(
                f"Unsupported SyncRecord schema_version {self.schema_version}; expected {SUPPORTED_SYNC_RECORD_SCHEMA_VERSION}."
            )
        if not isinstance(self.payload, dict):
            raise SyncValidationError("SyncRecord payload must be a dict.")
        if len(self.content_digest) != 64 or self.content_digest.lower() != self.compute_content_digest():
            raise SyncValidationError(f"SyncRecord '{self.record_id}' content_digest mismatch.")

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "record_id": self.record_id,
            "category": self.category.value,
            "source_device_id": self.source_device_id,
            "version": int(self.version),
            "base_version": int(self.base_version),
            "schema_version": int(self.schema_version),
            "created_at_utc": self.created_at_utc,
            "updated_at_utc": self.updated_at_utc,
            "payload": dict(self.payload),
            "content_digest": self.content_digest,
            "sync_eligible": bool(self.sync_eligible),
            "consent_granted": bool(self.consent_granted),
            "local_only": bool(self.local_only),
            "deleted": bool(self.deleted),
            "revoked": bool(self.revoked),
            "operation": self.operation.value,
            "integrity": dict(self.integrity),
            "change_seq": int(self.change_seq),
        }

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "SyncRecord":
        if not isinstance(data, dict):
            raise SyncValidationError("Malformed SyncRecord: expected dict.")
        try:
            cat = SyncRecordCategory(str(data["category"]))
            op = SyncOperation(str(data.get("operation", SyncOperation.UPSERT.value)))
        except Exception as exc:
            raise SyncValidationError(f"Malformed SyncRecord enum: {exc}") from exc
        rec = cls(
            record_id=str(data["record_id"]),
            category=cat,
            source_device_id=str(data["source_device_id"]),
            version=int(data["version"]),
            base_version=int(data.get("base_version", 0)),
            schema_version=int(data["schema_version"]),
            created_at_utc=str(data["created_at_utc"]),
            updated_at_utc=str(data["updated_at_utc"]),
            payload=dict(data["payload"]) if isinstance(data.get("payload"), dict) else data.get("payload"),
            content_digest=str(data["content_digest"]),
            sync_eligible=bool(data.get("sync_eligible", False)),
            consent_granted=bool(data.get("consent_granted", False)),
            local_only=bool(data.get("local_only", True)),
            deleted=bool(data.get("deleted", False)),
            revoked=bool(data.get("revoked", False)),
            operation=op,
            integrity=dict(data.get("integrity") or {}),
            change_seq=int(data.get("change_seq", 0)),
        )
        rec.validate_structure()
        return rec


@dataclass(frozen=True)
class SyncPolicy:
    """Central Hub-owned selective synchronization policy record."""

    policy_id: str
    device_id: str
    policy_version: int = 1
    enabled: bool = False
    default_deny: bool = True
    allowed_categories: Tuple[SyncRecordCategory, ...] = ()
    excluded_record_ids: Tuple[str, ...] = ()
    revoked: bool = False
    revocation_reason: str = ""
    updated_by: str = "hub_user"
    updated_at_utc: str = field(default_factory=utc_now_iso)

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "policy_id": self.policy_id,
            "device_id": self.device_id,
            "policy_version": int(self.policy_version),
            "enabled": bool(self.enabled),
            "default_deny": bool(self.default_deny),
            "allowed_categories": [c.value for c in self.allowed_categories],
            "excluded_record_ids": list(self.excluded_record_ids),
            "revoked": bool(self.revoked),
            "revocation_reason": self.revocation_reason,
            "updated_by": self.updated_by,
            "updated_at_utc": self.updated_at_utc,
        }


@dataclass(frozen=True)
class SyncCursor:
    peer_device_id: str
    category: str
    last_acked_seq: int = 0
    last_batch_id: str = ""
    sync_state: SyncState = SyncState.IDLE
    retry_count: int = 0
    last_error: str = ""
    updated_at_utc: str = field(default_factory=utc_now_iso)


@dataclass
class SyncEnvelope:
    """Authenticated incremental synchronization batch transmitted Hub -> Worker or reconciled cleanly."""

    batch_id: str
    hub_id: str
    target_device_id: str
    source_device_id: str
    category: SyncRecordCategory
    from_cursor_seq: int
    to_cursor_seq: int
    records: List[SyncRecord]
    policy_version: int
    approval_token: Optional[DistributedApprovalToken] = None
    protocol_version: str = CURRENT_PROTOCOL_VERSION
    created_at_utc: str = field(default_factory=utc_now_iso)
    expires_at_utc: str = field(
        default_factory=lambda: (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
    )
    correlation_id: str = field(default_factory=lambda: f"scorr_{uuid.uuid4().hex[:12]}")

    def is_expired(self, now: Optional[datetime] = None) -> bool:
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        return cur > parse_utc(self.expires_at_utc)

    def batch_arguments_summary(self) -> Dict[str, Any]:
        """Bounded canonical summary bound directly into Gate 5 approval token args_digest."""
        return {
            "batch_id": self.batch_id,
            "category": self.category.value,
            "from_cursor_seq": int(self.from_cursor_seq),
            "to_cursor_seq": int(self.to_cursor_seq),
            "policy_version": int(self.policy_version),
            "record_digests": [
                {"id": r.record_id, "v": int(r.version), "d": r.content_digest}
                for r in self.records
            ],
        }

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "protocol_version": self.protocol_version,
            "batch_id": self.batch_id,
            "hub_id": self.hub_id,
            "target_device_id": self.target_device_id,
            "source_device_id": self.source_device_id,
            "category": self.category.value,
            "from_cursor_seq": int(self.from_cursor_seq),
            "to_cursor_seq": int(self.to_cursor_seq),
            "records": [r.to_wire_dict() for r in self.records],
            "policy_version": int(self.policy_version),
            "approval_token": self.approval_token.to_wire_dict() if self.approval_token else None,
            "created_at_utc": self.created_at_utc,
            "expires_at_utc": self.expires_at_utc,
            "correlation_id": self.correlation_id,
        }

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "SyncEnvelope":
        if not isinstance(data, dict):
            raise SyncValidationError("Malformed SyncEnvelope payload: expected dict.")
        cat = SyncRecordCategory(str(data["category"]))
        raw_recs = data.get("records")
        if not isinstance(raw_recs, list):
            raise SyncValidationError("SyncEnvelope records must be a list.")
        recs = [SyncRecord.from_wire_dict(r) for r in raw_recs]
        raw_tok = data.get("approval_token")
        tok = DistributedApprovalToken.from_wire_dict(raw_tok) if raw_tok is not None else None
        return cls(
            protocol_version=str(data["protocol_version"]),
            batch_id=str(data["batch_id"]),
            hub_id=str(data["hub_id"]),
            target_device_id=str(data["target_device_id"]),
            source_device_id=str(data["source_device_id"]),
            category=cat,
            from_cursor_seq=int(data["from_cursor_seq"]),
            to_cursor_seq=int(data["to_cursor_seq"]),
            records=recs,
            policy_version=int(data["policy_version"]),
            approval_token=tok,
            created_at_utc=str(data["created_at_utc"]),
            expires_at_utc=str(data["expires_at_utc"]),
            correlation_id=str(data.get("correlation_id", "")),
        )


@dataclass(frozen=True)
class SyncConflict:
    conflict_id: str
    record_id: str
    category: SyncRecordCategory
    conflict_reason: str
    local_record: Optional[Dict[str, Any]]
    remote_record: Optional[Dict[str, Any]]
    resolution_strategy: SyncConflictStrategy = SyncConflictStrategy.PRESERVE_FOR_REVIEW
    status: SyncConflictStatus = SyncConflictStatus.PENDING_USER_REVIEW
    detected_at_utc: str = field(default_factory=utc_now_iso)
    resolved_at_utc: Optional[str] = None
    resolved_by: str = ""

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "conflict_id": self.conflict_id,
            "record_id": self.record_id,
            "category": self.category.value,
            "conflict_reason": self.conflict_reason,
            "local_record": dict(self.local_record or {}),
            "remote_record": dict(self.remote_record or {}),
            "resolution_strategy": self.resolution_strategy.value,
            "status": self.status.value,
            "detected_at_utc": self.detected_at_utc,
            "resolved_at_utc": self.resolved_at_utc,
            "resolved_by": self.resolved_by,
        }


@dataclass(frozen=True)
class SyncAcknowledgement:
    ack_id: str
    batch_id: str
    hub_id: str
    peer_device_id: str
    cursor_seq: int
    applied_record_ids: Tuple[str, ...] = ()
    duplicate_record_ids: Tuple[str, ...] = ()
    rejected_record_ids: Tuple[str, ...] = ()
    conflict_ids: Tuple[str, ...] = ()
    error_summary: str = ""
    acked_at_utc: str = field(default_factory=utc_now_iso)

    def to_wire_dict(self) -> Dict[str, Any]:
        return {
            "ack_id": self.ack_id,
            "batch_id": self.batch_id,
            "hub_id": self.hub_id,
            "peer_device_id": self.peer_device_id,
            "cursor_seq": int(self.cursor_seq),
            "applied_record_ids": list(self.applied_record_ids),
            "duplicate_record_ids": list(self.duplicate_record_ids),
            "rejected_record_ids": list(self.rejected_record_ids),
            "conflict_ids": list(self.conflict_ids),
            "error_summary": self.error_summary[:240],
            "acked_at_utc": self.acked_at_utc,
        }

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "SyncAcknowledgement":
        return cls(
            ack_id=str(data["ack_id"]),
            batch_id=str(data["batch_id"]),
            hub_id=str(data["hub_id"]),
            peer_device_id=str(data["peer_device_id"]),
            cursor_seq=int(data["cursor_seq"]),
            applied_record_ids=tuple(str(x) for x in data.get("applied_record_ids", ())),
            duplicate_record_ids=tuple(str(x) for x in data.get("duplicate_record_ids", ())),
            rejected_record_ids=tuple(str(x) for x in data.get("rejected_record_ids", ())),
            conflict_ids=tuple(str(x) for x in data.get("conflict_ids", ())),
            error_summary=str(data.get("error_summary", "")),
            acked_at_utc=str(data.get("acked_at_utc", utc_now_iso())),
        )


@dataclass(frozen=True)
class SyncResult:
    success: bool
    batch_id: str
    peer_device_id: str
    category: SyncRecordCategory
    sent_count: int = 0
    applied_count: int = 0
    duplicate_count: int = 0
    rejected_count: int = 0
    conflict_count: int = 0
    new_cursor_seq: int = 0
    conflicts: Tuple[SyncConflict, ...] = ()
    error_code: str = ""
    error_message: str = ""
    attempts: int = 1


@dataclass(frozen=True)
class SyncDeviceStatus:
    device_id: str
    display_name: str
    trust_state: str
    sync_enabled: bool
    policy_version: int
    allowed_categories: Tuple[str, ...]
    cursors: Dict[str, int]
    pending_conflicts: int
    emergency_stop_state: str
    revoked: bool = False
