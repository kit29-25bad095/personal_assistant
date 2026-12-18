"""Canonical models, state machine & canonical transcript helpers for Gate 4 device pairing."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional, Sequence, Set, Tuple

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from jarvis.distributed.exceptions import InvalidDeviceIdentityError, PairingError, PairingStateTransitionError
from jarvis.distributed.identity.models import (
    CURRENT_PROTOCOL_VERSION,
    DeviceCapability,
    NodeRole,
    is_valid_device_uuid,
    utc_now_iso,
)

MAX_PAIRING_REQUEST_BYTES = 16_384
PAIRING_TRANSCRIPT_DOMAIN = "JARVIS-PAIR-POP/1.0"
SAS_DOMAIN = "JARVIS-PAIR-SAS/1.0"


class PairingSessionState(str, Enum):
    CREATED = "CREATED"
    CHALLENGE_ISSUED = "CHALLENGE_ISSUED"
    RESPONSE_VERIFIED = "RESPONSE_VERIFIED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


TERMINAL_PAIRING_STATES: Set[PairingSessionState] = {
    PairingSessionState.APPROVED,
    PairingSessionState.REJECTED,
    PairingSessionState.EXPIRED,
    PairingSessionState.CANCELLED,
    PairingSessionState.FAILED,
}

ACTIVE_PAIRING_STATES: Set[PairingSessionState] = {
    PairingSessionState.CREATED,
    PairingSessionState.CHALLENGE_ISSUED,
    PairingSessionState.RESPONSE_VERIFIED,
    PairingSessionState.AWAITING_APPROVAL,
}

ALLOWED_PAIRING_TRANSITIONS: Dict[PairingSessionState, Set[PairingSessionState]] = {
    PairingSessionState.CREATED: {
        PairingSessionState.CHALLENGE_ISSUED,
        PairingSessionState.REJECTED,
        PairingSessionState.EXPIRED,
        PairingSessionState.CANCELLED,
        PairingSessionState.FAILED,
    },
    PairingSessionState.CHALLENGE_ISSUED: {
        PairingSessionState.RESPONSE_VERIFIED,
        PairingSessionState.REJECTED,
        PairingSessionState.EXPIRED,
        PairingSessionState.CANCELLED,
        PairingSessionState.FAILED,
    },
    PairingSessionState.RESPONSE_VERIFIED: {
        PairingSessionState.AWAITING_APPROVAL,
        PairingSessionState.REJECTED,
        PairingSessionState.EXPIRED,
        PairingSessionState.CANCELLED,
        PairingSessionState.FAILED,
    },
    PairingSessionState.AWAITING_APPROVAL: {
        PairingSessionState.APPROVED,
        PairingSessionState.REJECTED,
        PairingSessionState.EXPIRED,
        PairingSessionState.CANCELLED,
        PairingSessionState.FAILED,
    },
    PairingSessionState.APPROVED: set(),
    PairingSessionState.REJECTED: set(),
    PairingSessionState.EXPIRED: set(),
    PairingSessionState.CANCELLED: set(),
    PairingSessionState.FAILED: set(),
}


def validate_pairing_transition(current: PairingSessionState, target: PairingSessionState) -> None:
    if current in TERMINAL_PAIRING_STATES:
        raise PairingStateTransitionError(
            f"Pairing session is in terminal state '{current.value}'; cannot transition to '{target.value}'."
        )
    allowed = ALLOWED_PAIRING_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise PairingStateTransitionError(
            f"Illegal pairing transition '{current.value}' -> '{target.value}'."
        )


def encode_ed25519_pubkey_b64(pubkey: ed25519.Ed25519PublicKey) -> str:
    raw = pubkey.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


def decode_ed25519_pubkey_b64(pubkey_b64: str) -> Tuple[ed25519.Ed25519PublicKey, str]:
    """Decode raw 32-byte Ed25519 public key from base64 and return (key_obj, sha256_fingerprint)."""
    if not isinstance(pubkey_b64, str) or not pubkey_b64.strip() or len(pubkey_b64) > 128:
        raise PairingError("Invalid base64 candidate public key.")
    try:
        raw = base64.b64decode(pubkey_b64.strip(), validate=True)
    except Exception as exc:
        raise PairingError("Malformed base64 encoding for candidate public key.") from exc
    if len(raw) != 32:
        raise PairingError(f"Expected 32-byte raw Ed25519 public key, got {len(raw)} bytes.")
    try:
        key_obj = ed25519.Ed25519PublicKey.from_public_bytes(raw)
    except Exception as exc:
        raise PairingError("Invalid Ed25519 public key bytes.") from exc
    fp = hashlib.sha256(raw).hexdigest()
    return key_obj, fp


def hash_bootstrap_code(salt_hex: str, bootstrap_code: str) -> str:
    clean = (bootstrap_code or "").strip()
    return hashlib.sha256(f"{salt_hex}:{clean}".encode("utf-8")).hexdigest()


def hash_challenge(challenge_hex: str) -> str:
    return hashlib.sha256((challenge_hex or "").encode("utf-8")).hexdigest()


def compute_sas_code(
    *,
    hub_id: str,
    session_id: str,
    candidate_node_id: str,
    candidate_pubkey_fingerprint: str,
    challenge_hash: str,
) -> str:
    """Compute a 6-digit Short Authentication String (SAS) binding Hub, Session, Pubkey & Challenge."""
    material = "|".join(
        (
            SAS_DOMAIN,
            hub_id,
            session_id,
            candidate_node_id,
            candidate_pubkey_fingerprint,
            challenge_hash,
        )
    ).encode("utf-8")
    digest = hashlib.sha256(material).digest()
    val = int.from_bytes(digest[:4], "big") % 1_000_000
    return f"{val:06d}"


def build_pairing_transcript(
    *,
    protocol_version: str,
    hub_id: str,
    session_id: str,
    candidate_node_id: str,
    candidate_pubkey_fingerprint: str,
    challenge_id: str,
    challenge: str,
    expires_at: str,
) -> bytes:
    """Produce deterministic canonical JSON bytes verified by Ed25519 proof-of-possession."""
    obj = {
        "domain": PAIRING_TRANSCRIPT_DOMAIN,
        "protocol_version": protocol_version,
        "hub_id": hub_id,
        "session_id": session_id,
        "candidate_node_id": candidate_node_id,
        "candidate_pubkey_fingerprint": candidate_pubkey_fingerprint,
        "challenge_id": challenge_id,
        "challenge": challenge,
        "expires_at": expires_at,
    }
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


@dataclass(frozen=True)
class PairingInitiationRequest:
    """Candidate's initial request to start challenge-response against an active Hub invitation."""

    session_id: str
    hub_id: str
    bootstrap_code: str
    candidate_node_id: str
    candidate_display_name: str
    candidate_pubkey_b64: str
    requested_role: NodeRole = NodeRole.WORKER
    requested_capabilities: Tuple[DeviceCapability, ...] = ()
    protocol_version: str = CURRENT_PROTOCOL_VERSION

    def validate(self) -> None:
        if not is_valid_device_uuid(self.hub_id):
            raise InvalidDeviceIdentityError("Invalid hub_id in pairing request.")
        if not is_valid_device_uuid(self.candidate_node_id):
            raise InvalidDeviceIdentityError("Invalid candidate_node_id in pairing request.")
        if self.hub_id == self.candidate_node_id:
            raise PairingError("Candidate node_id cannot equal hub_id.")
        if self.requested_role != NodeRole.WORKER:
            raise PairingError("Remote pairing only permits requested_role='worker'.")
        if not (self.bootstrap_code or "").strip() or len(self.bootstrap_code) > 128:
            raise PairingError("Missing or oversized bootstrap_code.")
        if not (self.session_id or "").strip() or len(self.session_id) > 64:
            raise PairingError("Invalid session_id.")
        encoded_size = len(
            json.dumps(
                {
                    "session_id": self.session_id,
                    "hub_id": self.hub_id,
                    "candidate_node_id": self.candidate_node_id,
                    "candidate_display_name": self.candidate_display_name,
                    "candidate_pubkey_b64": self.candidate_pubkey_b64,
                    "caps": [c.to_dict() for c in self.requested_capabilities],
                },
                separators=(",", ":"),
            ).encode("utf-8")
        )
        if encoded_size > MAX_PAIRING_REQUEST_BYTES:
            raise PairingError(f"Pairing request exceeds {MAX_PAIRING_REQUEST_BYTES} bytes.")


@dataclass(frozen=True)
class PairingChallengePayload:
    """Single-use unpredictable CSPRNG challenge returned to candidate."""

    session_id: str
    hub_id: str
    candidate_node_id: str
    candidate_pubkey_fingerprint: str
    challenge_id: str
    challenge: str
    sas_verification_code: str
    protocol_version: str
    expires_at: str


@dataclass(frozen=True)
class PairingResponsePayload:
    """Signed proof-of-possession submitted by candidate."""

    session_id: str
    hub_id: str
    candidate_node_id: str
    candidate_pubkey_b64: str
    challenge_id: str
    challenge: str
    protocol_version: str
    expires_at: str
    signature_b64: str

    def validate_bounds(self) -> None:
        encoded = json.dumps(
            {
                "session_id": self.session_id,
                "hub_id": self.hub_id,
                "candidate_node_id": self.candidate_node_id,
                "candidate_pubkey_b64": self.candidate_pubkey_b64,
                "challenge_id": self.challenge_id,
                "challenge": self.challenge,
                "protocol_version": self.protocol_version,
                "expires_at": self.expires_at,
                "signature_b64": self.signature_b64,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        if len(encoded) > MAX_PAIRING_REQUEST_BYTES:
            raise PairingError("Pairing challenge response exceeds maximum allowed size.")


@dataclass
class PairingSession:
    """Persistent Hub pairing session record (never holds private keys or raw secrets)."""

    session_id: str
    hub_id: str
    candidate_node_id: str
    candidate_display_name: str
    requested_role: NodeRole
    candidate_pubkey_b64: str
    candidate_pubkey_fingerprint: str
    requested_capabilities: Tuple[DeviceCapability, ...]
    bootstrap_code_hash: str
    bootstrap_salt: str
    sas_verification_code: str
    challenge_id: str
    challenge_hash: str
    state: PairingSessionState
    attempt_count: int
    max_attempts: int
    created_at: str
    expires_at: str
    updated_at: str
    approval_ref: str = ""
    approved_by: str = ""
    approved_at: Optional[str] = None
    termination_reason: str = ""
    terminated_by: str = ""

    def is_expired(self, now: Optional[datetime] = None) -> bool:
        cur = now or datetime.now(timezone.utc)
        exp = datetime.fromisoformat(self.expires_at)
        return cur > exp

    def to_inspection_dict(self) -> Dict[str, Any]:
        """Return safe, secret-free inspection view for Hub owner / Companion UI."""
        return {
            "session_id": self.session_id,
            "hub_id": self.hub_id,
            "candidate_node_id": self.candidate_node_id,
            "candidate_display_name": self.candidate_display_name,
            "requested_role": self.requested_role.value,
            "candidate_pubkey_fingerprint": self.candidate_pubkey_fingerprint,
            "requested_capabilities": [c.name for c in self.requested_capabilities],
            "sas_verification_code": self.sas_verification_code,
            "state": self.state.value,
            "attempt_count": self.attempt_count,
            "max_attempts": self.max_attempts,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "approval_ref": self.approval_ref,
            "termination_reason": self.termination_reason,
        }
