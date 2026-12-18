"""Canonical data models and Ed25519 signatures for Gate 5 Distributed Authorization & EmergencyStop."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ed25519

from jarvis.distributed.exceptions import ApprovalTokenSecurityError, EmergencyStopStateError, WorkerLeaseError
from jarvis.distributed.identity.models import CURRENT_PROTOCOL_VERSION, is_valid_device_uuid, utc_now_iso
from jarvis.security.models import SecurityDecisionType, UnifiedRiskLevel, canonical_args_digest

DIST_TOKEN_DOMAIN = "JARVIS-DIST-AUTH-TOKEN/1.0"
DIST_STOP_DOMAIN = "JARVIS-DIST-EMERGENCY-STOP/1.0"
DIST_LEASE_DOMAIN = "JARVIS-DIST-WORKER-LEASE/1.0"
GENESIS_DIST_AUDIT_HASH = "0" * 64


def _canonical_json_bytes(obj: Dict[str, Any]) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def parse_utc(ts: str) -> datetime:
    clean = (ts or "").strip()
    if clean.endswith("Z"):
        clean = clean[:-1] + "+00:00"
    dt = datetime.fromisoformat(clean)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass
class RemoteOperationRequest:
    """Proposed remote capability operation evaluated by Hub and validated by Worker."""

    operation_id: str
    operation_type: str
    worker_node_id: str
    capability: str
    resource: str = "*"
    arguments: Dict[str, Any] = field(default_factory=dict)
    declared_risk: Optional[UnifiedRiskLevel] = None
    requested_by: str = "hub_user"
    requested_by_ai: bool = False
    is_voice: bool = False
    session_id: str = "default"
    created_at_utc: str = field(default_factory=utc_now_iso)
    expires_at_utc: str = field(
        default_factory=lambda: (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
    )
    correlation_id: str = field(default_factory=lambda: f"dcorr_{uuid.uuid4().hex[:12]}")

    def args_digest(self) -> str:
        return canonical_args_digest(self.arguments)

    def is_expired(self, now: Optional[datetime] = None) -> bool:
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        return cur > parse_utc(self.expires_at_utc)


@dataclass
class DistributedApprovalToken:
    """Cryptographically signed, node-bound & operation-bound single-use distributed approval token."""

    token_id: str
    hub_id: str
    worker_node_id: str
    worker_cert_fingerprint: str
    operation_id: str
    operation_type: str
    approved_capability: str
    resource_scope: str
    args_digest: str
    risk_level: UnifiedRiskLevel
    issuing_authority: str
    emergency_stop_generation: int
    created_at_utc: str
    expires_at_utc: str
    t11_approval_ref: str = ""
    max_uses: int = 1
    signing_cert_fingerprint: str = ""
    signature_b64: str = ""

    def canonical_payload(self) -> Dict[str, Any]:
        return {
            "domain": DIST_TOKEN_DOMAIN,
            "token_id": self.token_id,
            "t11_approval_ref": self.t11_approval_ref,
            "hub_id": self.hub_id,
            "worker_node_id": self.worker_node_id,
            "worker_cert_fingerprint": self.worker_cert_fingerprint,
            "operation_id": self.operation_id,
            "operation_type": self.operation_type,
            "approved_capability": self.approved_capability,
            "resource_scope": self.resource_scope,
            "args_digest": self.args_digest,
            "risk_level": self.risk_level.value,
            "issuing_authority": self.issuing_authority,
            "emergency_stop_generation": int(self.emergency_stop_generation),
            "created_at_utc": self.created_at_utc,
            "expires_at_utc": self.expires_at_utc,
            "max_uses": int(self.max_uses),
            "signing_cert_fingerprint": self.signing_cert_fingerprint,
        }

    def canonical_bytes(self) -> bytes:
        return _canonical_json_bytes(self.canonical_payload())

    def digest_sha256(self) -> str:
        return hashlib.sha256(self.canonical_bytes() + self.signature_b64.encode("ascii")).hexdigest()

    def sign(self, hub_private_key: ed25519.Ed25519PrivateKey) -> None:
        sig = hub_private_key.sign(self.canonical_bytes())
        self.signature_b64 = base64.b64encode(sig).decode("ascii")

    def verify_signature(self, hub_public_key: ed25519.Ed25519PublicKey) -> None:
        if not self.signature_b64:
            raise ApprovalTokenSecurityError("Distributed approval token missing Hub signature.")
        try:
            sig = base64.b64decode(self.signature_b64.encode("ascii"), validate=True)
        except Exception as exc:
            raise ApprovalTokenSecurityError("Malformed base64 signature on distributed approval token.") from exc
        try:
            hub_public_key.verify(sig, self.canonical_bytes())
        except InvalidSignature as exc:
            raise ApprovalTokenSecurityError("Invalid Hub signature on distributed approval token.") from exc

    def is_expired(self, now: Optional[datetime] = None) -> bool:
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        return cur > parse_utc(self.expires_at_utc)

    def to_wire_dict(self) -> Dict[str, Any]:
        d = self.canonical_payload()
        d["signature_b64"] = self.signature_b64
        return d

    @classmethod
    def from_wire_dict(cls, data: Dict[str, Any]) -> "DistributedApprovalToken":
        if not isinstance(data, dict):
            raise ApprovalTokenSecurityError("Malformed distributed token payload: expected dict.")
        required = {
            "token_id",
            "hub_id",
            "worker_node_id",
            "worker_cert_fingerprint",
            "operation_id",
            "operation_type",
            "approved_capability",
            "resource_scope",
            "args_digest",
            "risk_level",
            "issuing_authority",
            "emergency_stop_generation",
            "created_at_utc",
            "expires_at_utc",
            "signature_b64",
        }
        missing = required - set(data.keys())
        if missing:
            raise ApprovalTokenSecurityError(f"Malformed token missing fields: {', '.join(sorted(missing))}.")
        try:
            risk = UnifiedRiskLevel(str(data["risk_level"]))
        except ValueError as exc:
            raise ApprovalTokenSecurityError(f"Invalid token risk_level '{data['risk_level']}'.") from exc
        return cls(
            token_id=str(data["token_id"]),
            t11_approval_ref=str(data.get("t11_approval_ref", "")),
            hub_id=str(data["hub_id"]),
            worker_node_id=str(data["worker_node_id"]),
            worker_cert_fingerprint=str(data["worker_cert_fingerprint"]),
            operation_id=str(data["operation_id"]),
            operation_type=str(data["operation_type"]),
            approved_capability=str(data["approved_capability"]),
            resource_scope=str(data["resource_scope"]),
            args_digest=str(data["args_digest"]),
            risk_level=risk,
            issuing_authority=str(data["issuing_authority"]),
            emergency_stop_generation=int(data["emergency_stop_generation"]),
            created_at_utc=str(data["created_at_utc"]),
            expires_at_utc=str(data["expires_at_utc"]),
            max_uses=int(data.get("max_uses", 1)),
            signing_cert_fingerprint=str(data.get("signing_cert_fingerprint", "")),
            signature_b64=str(data["signature_b64"]),
        )


@dataclass(frozen=True)
class DistributedAuthorizationResult:
    """Structured authorization decision emitted by HubDistributedAuthorizationService."""

    allowed: bool
    decision: SecurityDecisionType
    reason_code: str
    reason: str
    operation_id: str
    worker_node_id: str
    risk_level: UnifiedRiskLevel
    requires_approval: bool = False
    token: Optional[DistributedApprovalToken] = None
    audit_event_id: str = ""


@dataclass
class EmergencyStopEvent:
    """Signed monotonic EmergencyStop propagation/recovery event from authoritative Hub."""

    hub_id: str
    event_id: str
    generation: int
    state: str  # "STOPPED" | "CLEAR"
    issued_at_utc: str
    expires_at_utc: str
    issued_by: str
    reason: str = ""
    recovery_authorized: bool = False
    protocol_version: str = CURRENT_PROTOCOL_VERSION
    signer_cert_fingerprint: str = ""
    signature_b64: str = ""

    def canonical_bytes(self) -> bytes:
        return _canonical_json_bytes(
            {
                "domain": DIST_STOP_DOMAIN,
                "protocol_version": self.protocol_version,
                "hub_id": self.hub_id,
                "event_id": self.event_id,
                "generation": int(self.generation),
                "state": self.state,
                "issued_at_utc": self.issued_at_utc,
                "expires_at_utc": self.expires_at_utc,
                "issued_by": self.issued_by,
                "reason": self.reason,
                "recovery_authorized": bool(self.recovery_authorized),
                "signer_cert_fingerprint": self.signer_cert_fingerprint,
            }
        )

    def sign(self, hub_private_key: ed25519.Ed25519PrivateKey) -> None:
        self.signature_b64 = base64.b64encode(hub_private_key.sign(self.canonical_bytes())).decode("ascii")

    def verify_signature(self, hub_public_key: ed25519.Ed25519PublicKey) -> None:
        if not self.signature_b64:
            raise EmergencyStopStateError("EmergencyStopEvent missing Hub signature.")
        try:
            sig = base64.b64decode(self.signature_b64.encode("ascii"), validate=True)
            hub_public_key.verify(sig, self.canonical_bytes())
        except Exception as exc:
            raise EmergencyStopStateError("Invalid Hub signature on EmergencyStopEvent.") from exc

    def is_expired(self, now: Optional[datetime] = None) -> bool:
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        return cur > parse_utc(self.expires_at_utc)

    def to_payload_dict(self) -> Dict[str, Any]:
        return {
            "protocol_version": self.protocol_version,
            "hub_id": self.hub_id,
            "event_id": self.event_id,
            "generation": self.generation,
            "state": self.state,
            "issued_at_utc": self.issued_at_utc,
            "expires_at_utc": self.expires_at_utc,
            "issued_by": self.issued_by,
            "reason": self.reason,
            "recovery_authorized": self.recovery_authorized,
            "signer_cert_fingerprint": self.signer_cert_fingerprint,
            "signature_b64": self.signature_b64,
        }

    @classmethod
    def from_payload_dict(cls, data: Dict[str, Any]) -> "EmergencyStopEvent":
        if not isinstance(data, dict):
            raise EmergencyStopStateError("Malformed EmergencyStopEvent payload: expected dict.")
        required = {"hub_id", "event_id", "generation", "state", "issued_at_utc", "expires_at_utc", "issued_by"}
        missing = required - set(data.keys())
        if missing:
            raise EmergencyStopStateError(f"EmergencyStopEvent missing fields: {', '.join(sorted(missing))}.")
        return cls(
            hub_id=str(data["hub_id"]),
            event_id=str(data["event_id"]),
            generation=int(data["generation"]),
            state=str(data["state"]),
            issued_at_utc=str(data["issued_at_utc"]),
            expires_at_utc=str(data["expires_at_utc"]),
            issued_by=str(data["issued_by"]),
            reason=str(data.get("reason", "")),
            recovery_authorized=bool(data.get("recovery_authorized", False)),
            protocol_version=str(data.get("protocol_version", CURRENT_PROTOCOL_VERSION)),
            signer_cert_fingerprint=str(data.get("signer_cert_fingerprint", "")),
            signature_b64=str(data.get("signature_b64", "")),
        )


@dataclass(frozen=True)
class EmergencyStopAck:
    hub_id: str
    worker_node_id: str
    event_id: str
    generation: int
    enforced_state: str
    ack_at_utc: str = field(default_factory=utc_now_iso)

    def to_payload_dict(self) -> Dict[str, Any]:
        return {
            "hub_id": self.hub_id,
            "worker_node_id": self.worker_node_id,
            "event_id": self.event_id,
            "generation": int(self.generation),
            "enforced_state": self.enforced_state,
            "ack_at_utc": self.ack_at_utc,
        }

    @classmethod
    def from_payload_dict(cls, data: Dict[str, Any]) -> "EmergencyStopAck":
        if not isinstance(data, dict):
            raise EmergencyStopStateError("Malformed EmergencyStopAck payload: expected dict.")
        return cls(
            hub_id=str(data["hub_id"]),
            worker_node_id=str(data["worker_node_id"]),
            event_id=str(data["event_id"]),
            generation=int(data["generation"]),
            enforced_state=str(data["enforced_state"]),
            ack_at_utc=str(data.get("ack_at_utc") or utc_now_iso()),
        )


@dataclass
class WorkerLease:
    """Bounded, Hub-signed authorization lease required by workers for protected operations."""

    lease_id: str
    hub_id: str
    worker_node_id: str
    worker_cert_fingerprint: str
    lease_version: int
    emergency_stop_generation: int
    emergency_stop_state: str
    issued_at_utc: str
    expires_at_utc: str
    revoked: bool = False
    signature_b64: str = ""

    def canonical_bytes(self) -> bytes:
        return _canonical_json_bytes(
            {
                "domain": DIST_LEASE_DOMAIN,
                "lease_id": self.lease_id,
                "hub_id": self.hub_id,
                "worker_node_id": self.worker_node_id,
                "worker_cert_fingerprint": self.worker_cert_fingerprint,
                "lease_version": int(self.lease_version),
                "emergency_stop_generation": int(self.emergency_stop_generation),
                "emergency_stop_state": self.emergency_stop_state,
                "issued_at_utc": self.issued_at_utc,
                "expires_at_utc": self.expires_at_utc,
            }
        )

    def sign(self, hub_private_key: ed25519.Ed25519PrivateKey) -> None:
        self.signature_b64 = base64.b64encode(hub_private_key.sign(self.canonical_bytes())).decode("ascii")

    def verify_signature(self, hub_public_key: ed25519.Ed25519PublicKey) -> None:
        if not self.signature_b64:
            raise WorkerLeaseError("WorkerLease missing Hub signature.")
        try:
            sig = base64.b64decode(self.signature_b64.encode("ascii"), validate=True)
            hub_public_key.verify(sig, self.canonical_bytes())
        except Exception as exc:
            raise WorkerLeaseError("Invalid Hub signature on WorkerLease.") from exc

    def is_expired(self, now: Optional[datetime] = None) -> bool:
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        return cur > parse_utc(self.expires_at_utc)


@dataclass(frozen=True)
class DistributedAuditRecord:
    """Hash-chained distributed security audit record."""

    event_id: str
    timestamp_utc: str
    hub_id: str
    node_id: str
    operation_id: str
    event_type: str
    decision: str
    reason_code: str
    details: str
    correlation_id: str
    prev_hash: str
    entry_hash: str

    @staticmethod
    def compute_hash(
        *,
        event_id: str,
        timestamp_utc: str,
        hub_id: str,
        node_id: str,
        operation_id: str,
        event_type: str,
        decision: str,
        reason_code: str,
        details: str,
        correlation_id: str,
        prev_hash: str,
    ) -> str:
        payload = "|".join(
            [
                event_id,
                timestamp_utc,
                hub_id,
                node_id,
                operation_id,
                event_type,
                decision,
                reason_code,
                details,
                correlation_id,
                prev_hash,
            ]
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def safe_compare_hex(a: str, b: str) -> bool:
    return hmac.compare_digest((a or "").strip().lower(), (b or "").strip().lower())


def generate_token_id() -> str:
    return f"dtok_{secrets.token_hex(12)}"
