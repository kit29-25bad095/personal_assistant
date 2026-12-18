"""Durable SQLite PairingService, challenge-response verification, rate limiting & UI approval workflow."""

from __future__ import annotations

import base64
import hmac
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ed25519

from jarvis.distributed.exceptions import (
    DeviceRevokedError,
    InvalidCapabilityError,
    InvalidDeviceIdentityError,
    PairingApprovalDeniedError,
    PairingChallengeError,
    PairingError,
    PairingRateLimitError,
    PairingSessionNotFoundError,
    PairingStateTransitionError,
)
from jarvis.distributed.identity.lifecycle import create_device_identity
from jarvis.distributed.identity.models import (
    CURRENT_PROTOCOL_VERSION,
    DeviceCapability,
    DeviceCompatibility,
    DeviceTrustState,
    NodeRole,
    is_valid_device_uuid,
    validate_capabilities,
)
from jarvis.distributed.pairing.models import (
    ACTIVE_PAIRING_STATES,
    TERMINAL_PAIRING_STATES,
    PairingChallengePayload,
    PairingInitiationRequest,
    PairingResponsePayload,
    PairingSession,
    PairingSessionState,
    build_pairing_transcript,
    compute_sas_code,
    decode_ed25519_pubkey_b64,
    encode_ed25519_pubkey_b64,
    hash_bootstrap_code,
    hash_challenge,
    validate_pairing_transition,
)
from jarvis.distributed.registry import DeviceRegistry
from jarvis.distributed.transport.certificates import LocalCertificateAuthority
from jarvis.integrations.credential_store import DistributedCredentialStore
from jarvis.memory.database import DatabaseManager
from jarvis.security.models import AuthorizationRequest, SubjectContext, UnifiedRiskLevel
from jarvis.security.secret_detection import detect_secret_in_text, redact_text

logger = logging.getLogger("jarvis.distributed.pairing")


class PairingRepository:
    """Thread-safe transactional persistence for `pairing_sessions` (zero plaintext secrets)."""

    MAX_RETAINED_SESSIONS = 200

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self._lock = threading.RLock()

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> PairingSession:
        caps_raw = json.loads(row["requested_capabilities_json"] or "[]")
        caps = tuple(
            DeviceCapability(
                name=c["name"],
                version=c.get("version", "1.0.0"),
                risk_tier=c.get("risk_tier", "READ_ONLY"),
                requires_local_approval=bool(c.get("requires_local_approval", True)),
                platform_constraints=dict(c.get("platform_constraints", {})),
                description=c.get("description", ""),
            )
            for c in caps_raw
        )
        return PairingSession(
            session_id=row["session_id"],
            hub_id=row["hub_id"],
            candidate_node_id=row["candidate_node_id"],
            candidate_display_name=row["candidate_display_name"],
            requested_role=NodeRole(row["requested_role"]),
            candidate_pubkey_b64=row["candidate_pubkey_b64"],
            candidate_pubkey_fingerprint=row["candidate_pubkey_fingerprint"],
            requested_capabilities=caps,
            bootstrap_code_hash=row["bootstrap_code_hash"],
            bootstrap_salt=row["bootstrap_salt"],
            sas_verification_code=row["sas_verification_code"],
            challenge_id=row["challenge_id"],
            challenge_hash=row["challenge_hash"],
            state=PairingSessionState(row["state"]),
            attempt_count=int(row["attempt_count"]),
            max_attempts=int(row["max_attempts"]),
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            updated_at=row["updated_at"],
            approval_ref=row["approval_ref"],
            approved_by=row["approved_by"],
            approved_at=row["approved_at"],
            termination_reason=row["termination_reason"],
            terminated_by=row["terminated_by"],
        )

    def insert_session(self, session: PairingSession) -> PairingSession:
        caps_json = json.dumps(
            [c.to_dict() for c in session.requested_capabilities],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO pairing_sessions (
                        session_id, hub_id, candidate_node_id, candidate_display_name,
                        requested_role, candidate_pubkey_b64, candidate_pubkey_fingerprint,
                        requested_capabilities_json, bootstrap_code_hash, bootstrap_salt,
                        sas_verification_code, challenge_id, challenge_hash, state,
                        attempt_count, max_attempts, created_at, expires_at, updated_at,
                        approval_ref, approved_by, approved_at, termination_reason, terminated_by
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session.session_id,
                        session.hub_id,
                        session.candidate_node_id,
                        session.candidate_display_name,
                        session.requested_role.value,
                        session.candidate_pubkey_b64,
                        session.candidate_pubkey_fingerprint,
                        caps_json,
                        session.bootstrap_code_hash,
                        session.bootstrap_salt,
                        session.sas_verification_code,
                        session.challenge_id,
                        session.challenge_hash,
                        session.state.value,
                        session.attempt_count,
                        session.max_attempts,
                        session.created_at,
                        session.expires_at,
                        session.updated_at,
                        session.approval_ref,
                        session.approved_by,
                        session.approved_at,
                        session.termination_reason,
                        session.terminated_by,
                    ),
                )
                # Keep retained history bounded by trimming oldest terminal sessions above MAX_RETAINED_SESSIONS
                cnt = conn.execute("SELECT COUNT(*) AS c FROM pairing_sessions").fetchone()["c"]
                if cnt > self.MAX_RETAINED_SESSIONS:
                    excess = int(cnt) - self.MAX_RETAINED_SESSIONS
                    conn.execute(
                        """
                        DELETE FROM pairing_sessions WHERE session_id IN (
                            SELECT session_id FROM pairing_sessions
                            WHERE state IN ('APPROVED','REJECTED','EXPIRED','CANCELLED','FAILED')
                            ORDER BY updated_at ASC LIMIT ?
                        )
                        """,
                        (excess,),
                    )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()
        return session

    def get_session(self, session_id: str) -> Optional[PairingSession]:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM pairing_sessions WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
                return self._row_to_session(row) if row else None
            finally:
                conn.close()

    def count_active_sessions(self) -> int:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT COUNT(*) AS c FROM pairing_sessions WHERE state IN ('CREATED','CHALLENGE_ISSUED','RESPONSE_VERIFIED','AWAITING_APPROVAL')"
                ).fetchone()
                return int(row["c"]) if row else 0
            finally:
                conn.close()

    def list_sessions(
        self,
        *,
        state: Optional[PairingSessionState] = None,
        limit: int = 50,
    ) -> List[PairingSession]:
        bounded = max(1, min(int(limit), 200))
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                if state is not None:
                    rows = conn.execute(
                        "SELECT * FROM pairing_sessions WHERE state = ? ORDER BY created_at DESC LIMIT ?",
                        (state.value, bounded),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM pairing_sessions ORDER BY created_at DESC LIMIT ?",
                        (bounded,),
                    ).fetchall()
                return [self._row_to_session(r) for r in rows]
            finally:
                conn.close()

    def update_session(self, session: PairingSession) -> None:
        caps_json = json.dumps(
            [c.to_dict() for c in session.requested_capabilities],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    UPDATE pairing_sessions
                    SET candidate_node_id = ?, candidate_display_name = ?,
                        candidate_pubkey_b64 = ?, candidate_pubkey_fingerprint = ?,
                        requested_capabilities_json = ?, sas_verification_code = ?,
                        challenge_id = ?, challenge_hash = ?, state = ?,
                        attempt_count = ?, updated_at = ?,
                        approval_ref = ?, approved_by = ?, approved_at = ?,
                        termination_reason = ?, terminated_by = ?
                    WHERE session_id = ?
                    """,
                    (
                        session.candidate_node_id,
                        session.candidate_display_name,
                        session.candidate_pubkey_b64,
                        session.candidate_pubkey_fingerprint,
                        caps_json,
                        session.sas_verification_code,
                        session.challenge_id,
                        session.challenge_hash,
                        session.state.value,
                        session.attempt_count,
                        session.updated_at,
                        session.approval_ref,
                        session.approved_by,
                        session.approved_at,
                        session.termination_reason,
                        session.terminated_by,
                        session.session_id,
                    ),
                )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()


class CandidatePairingClient:
    """Candidate-side pairing identity holder keeping its Ed25519 pairing private key out of plaintext JSON/DB."""

    KEY_SECRET_KIND = "device_private_key"

    def __init__(
        self,
        *,
        node_id: str,
        display_name: str,
        credential_store: DistributedCredentialStore,
        hub_id: str,
        capabilities: Sequence[DeviceCapability] = (),
    ) -> None:
        if not is_valid_device_uuid(node_id) or not is_valid_device_uuid(hub_id):
            raise InvalidDeviceIdentityError("CandidatePairingClient requires valid UUIDv4 node_id & hub_id.")
        self.node_id = node_id
        self.display_name = display_name
        self.credential_store = credential_store
        self.hub_id = hub_id
        self.capabilities = validate_capabilities(capabilities)
        self._private_key = self._load_or_create_pairing_key()
        self.public_key = self._private_key.public_key()
        self.public_key_b64 = encode_ed25519_pubkey_b64(self.public_key)
        _, self.public_key_fingerprint = decode_ed25519_pubkey_b64(self.public_key_b64)

    def _load_or_create_pairing_key(self) -> ed25519.Ed25519PrivateKey:
        from cryptography.hazmat.primitives import serialization

        self.credential_store.require_available()
        existing = self.credential_store.get_node_secret(self.hub_id, self.node_id, self.KEY_SECRET_KIND)
        if existing:
            loaded = serialization.load_pem_private_key(existing.encode("ascii"), password=None)
            assert isinstance(loaded, ed25519.Ed25519PrivateKey)
            return loaded
        key = ed25519.Ed25519PrivateKey.generate()
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("ascii")
        self.credential_store.store_node_secret(self.hub_id, self.node_id, self.KEY_SECRET_KIND, pem)
        return key

    def build_initiation_request(
        self,
        *,
        session_id: str,
        bootstrap_code: str,
        requested_role: NodeRole = NodeRole.WORKER,
    ) -> PairingInitiationRequest:
        return PairingInitiationRequest(
            session_id=session_id,
            hub_id=self.hub_id,
            bootstrap_code=bootstrap_code,
            candidate_node_id=self.node_id,
            candidate_display_name=self.display_name,
            candidate_pubkey_b64=self.public_key_b64,
            requested_role=requested_role,
            requested_capabilities=self.capabilities,
            protocol_version=CURRENT_PROTOCOL_VERSION,
        )

    def sign_challenge(self, challenge_payload: PairingChallengePayload) -> PairingResponsePayload:
        transcript = build_pairing_transcript(
            protocol_version=challenge_payload.protocol_version,
            hub_id=challenge_payload.hub_id,
            session_id=challenge_payload.session_id,
            candidate_node_id=self.node_id,
            candidate_pubkey_fingerprint=self.public_key_fingerprint,
            challenge_id=challenge_payload.challenge_id,
            challenge=challenge_payload.challenge,
            expires_at=challenge_payload.expires_at,
        )
        sig_bytes = self._private_key.sign(transcript)
        return PairingResponsePayload(
            session_id=challenge_payload.session_id,
            hub_id=challenge_payload.hub_id,
            candidate_node_id=self.node_id,
            candidate_pubkey_b64=self.public_key_b64,
            challenge_id=challenge_payload.challenge_id,
            challenge=challenge_payload.challenge,
            protocol_version=challenge_payload.protocol_version,
            expires_at=challenge_payload.expires_at,
            signature_b64=base64.b64encode(sig_bytes).decode("ascii"),
        )


class PairingService:
    """Authoritative Hub pairing coordinator integrating T11 authorization, DeviceRegistry & CA."""

    DEFAULT_TTL_SECONDS = 120.0
    MAX_TTL_SECONDS = 600.0
    DEFAULT_MAX_ATTEMPTS = 5
    DEFAULT_MAX_ACTIVE_SESSIONS = 4

    def __init__(
        self,
        *,
        hub_id: str,
        registry: DeviceRegistry,
        ca: LocalCertificateAuthority,
        authorization_service: Optional[Any] = None,
        emergency_stop: Optional[Any] = None,
        max_active_sessions: int = DEFAULT_MAX_ACTIVE_SESSIONS,
        max_attempts_per_session: int = DEFAULT_MAX_ATTEMPTS,
        rate_limit_max_requests: int = 8,
        rate_limit_window_seconds: float = 120.0,
        on_awaiting_approval: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        if not is_valid_device_uuid(hub_id):
            raise InvalidDeviceIdentityError(f"PairingService requires canonical UUIDv4 hub_id, got '{hub_id}'.")
        self.hub_id = hub_id
        self.registry = registry
        self.ca = ca
        self.authorization_service = authorization_service or registry.authorization_service
        self.emergency_stop = emergency_stop or (
            getattr(self.authorization_service.engine, "emergency_stop", None)
            if self.authorization_service is not None
            else None
        )
        self.repo = PairingRepository(registry.db)
        self.max_active_sessions = max(1, int(max_active_sessions))
        self.max_attempts_per_session = max(1, int(max_attempts_per_session))
        self.rate_limit_max_requests = max(1, int(rate_limit_max_requests))
        self.rate_limit_window_seconds = max(1.0, float(rate_limit_window_seconds))
        self.on_awaiting_approval = on_awaiting_approval

        self._lock = threading.RLock()
        self._consumed_challenges: set[str] = set()
        self._candidate_rate_hits: Dict[str, Deque[float]] = {}
        self._stopped = False

    def _is_emergency_stopped(self) -> bool:
        if self.emergency_stop is None:
            return False
        for attr in ("is_stopped", "is_triggered"):
            val = getattr(self.emergency_stop, attr, None)
            if val is not None:
                return bool(val()) if callable(val) else bool(val)
        return False

    def _audit(
        self,
        *,
        actor: str,
        node_id: str,
        action: str,
        decision: str,
        result: str,
        reason: str = "",
        risk_level: str = "MEDIUM",
        approval_ref: str = "",
        session_id: str = "default",
    ) -> None:
        safe_id = node_id if is_valid_device_uuid(node_id) else self.hub_id
        self.registry._audit(
            actor=actor,
            node_id=safe_id,
            action=action,
            decision=decision,
            execution_result=result,
            reason=reason,
            risk_level=risk_level,
            approval_ref=approval_ref,
            session_id=session_id,
        )

    def _check_candidate_rate_limit(self, key: str, *, now_monotonic: Optional[float] = None) -> None:
        now_m = now_monotonic if now_monotonic is not None else time.monotonic()
        hits = self._candidate_rate_hits.setdefault(key, deque())
        cutoff = now_m - self.rate_limit_window_seconds
        while hits and hits[0] < cutoff:
            hits.popleft()
        if len(hits) >= self.rate_limit_max_requests:
            raise PairingRateLimitError(
                f"Rate limit exceeded for candidate '{key}' ({self.rate_limit_max_requests} attempts/{self.rate_limit_window_seconds}s)."
            )
        hits.append(now_m)

    def create_pairing_invitation(
        self,
        *,
        expected_candidate_node_id: Optional[str] = None,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        actor: str = "hub_user",
        now: Optional[datetime] = None,
    ) -> Tuple[PairingSession, str]:
        """Hub-initiated bootstrap: creates an UNTRUSTED session + one-time high-entropy pairing code."""
        with self._lock:
            if self._stopped:
                raise PairingError("PairingService is stopped.")
            if self._is_emergency_stopped():
                raise PairingApprovalDeniedError("Cannot create pairing invitation while EmergencyStop is active.")

            if expected_candidate_node_id is not None:
                if not is_valid_device_uuid(expected_candidate_node_id):
                    raise InvalidDeviceIdentityError("Invalid expected_candidate_node_id.")
                existing_dev = self.registry.get_device(expected_candidate_node_id)
                if existing_dev is not None and existing_dev.is_revoked:
                    raise DeviceRevokedError(
                        f"Revoked candidate '{expected_candidate_node_id}' cannot initiate pairing."
                    )

            cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
            self.expire_stale_sessions(now=cur)

            if self.repo.count_active_sessions() >= self.max_active_sessions:
                raise PairingRateLimitError(
                    f"Maximum concurrent active pairing sessions ({self.max_active_sessions}) reached."
                )

            bounded_ttl = max(10.0, min(float(ttl_seconds), self.MAX_TTL_SECONDS))
            exp = cur + timedelta(seconds=bounded_ttl)
            session_id = f"pair_{uuid.uuid4().hex[:16]}"
            bootstrap_code = secrets.token_urlsafe(18)  # >= 144 bits entropy
            bootstrap_salt = os.urandom(16).hex()
            code_hash = hash_bootstrap_code(bootstrap_salt, bootstrap_code)

            sess = PairingSession(
                session_id=session_id,
                hub_id=self.hub_id,
                candidate_node_id=expected_candidate_node_id or "",
                candidate_display_name="",
                requested_role=NodeRole.WORKER,
                candidate_pubkey_b64="",
                candidate_pubkey_fingerprint="",
                requested_capabilities=(),
                bootstrap_code_hash=code_hash,
                bootstrap_salt=bootstrap_salt,
                sas_verification_code="",
                challenge_id="",
                challenge_hash="",
                state=PairingSessionState.CREATED,
                attempt_count=0,
                max_attempts=self.max_attempts_per_session,
                created_at=cur.isoformat(),
                expires_at=exp.isoformat(),
                updated_at=cur.isoformat(),
            )
            self.repo.insert_session(sess)
            self._audit(
                actor=actor,
                node_id=expected_candidate_node_id or self.hub_id,
                action="pairing.invite",
                decision="ALLOW",
                result="CREATED",
                reason=f"session={session_id} ttl={bounded_ttl:.0f}s",
                risk_level="MEDIUM",
            )
            return sess, bootstrap_code

    def request_challenge(
        self,
        request: PairingInitiationRequest,
        *,
        now: Optional[datetime] = None,
    ) -> PairingChallengePayload:
        """Validate bootstrap token + candidate identity, bind session, and issue CSPRNG challenge."""
        request.validate()
        validated_caps = validate_capabilities(request.requested_capabilities)
        _pub_obj, pub_fp = decode_ed25519_pubkey_b64(request.candidate_pubkey_b64)
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

        if request.hub_id != self.hub_id:
            raise PairingChallengeError("Pairing request hub_id does not match this Hub.")
        if detect_secret_in_text(request.candidate_display_name or ""):
            raise PairingError("Candidate display_name contains prohibited secret-like pattern.")

        # Check candidate revocation BEFORE admitting challenge
        existing = self.registry.get_device(request.candidate_node_id)
        if existing is not None and existing.is_revoked:
            self._audit(
                actor="candidate",
                node_id=request.candidate_node_id,
                action="pairing.challenge_request",
                decision="DENY",
                result="REVOKED",
                reason=f"Rejected revoked candidate session={request.session_id}",
                risk_level="HIGH",
            )
            raise DeviceRevokedError(f"Candidate '{request.candidate_node_id}' is permanently revoked.")

        with self._lock:
            self._check_candidate_rate_limit(request.candidate_node_id)
            sess = self.repo.get_session(request.session_id)
            if sess is None:
                raise PairingSessionNotFoundError(f"Pairing session '{request.session_id}' not found.")

            if sess.is_expired(now=cur):
                self._transition_terminal(sess, PairingSessionState.EXPIRED, "Session expired before challenge", "system", cur)
                raise PairingChallengeError("Pairing session has expired.")

            validate_pairing_transition(sess.state, PairingSessionState.CHALLENGE_ISSUED)

            if sess.candidate_node_id and sess.candidate_node_id != request.candidate_node_id:
                raise PairingChallengeError("Candidate node_id does not match pre-bound pairing invitation.")

            if sess.attempt_count >= sess.max_attempts:
                self._transition_terminal(sess, PairingSessionState.FAILED, "Maximum bootstrap attempts exceeded", "system", cur)
                raise PairingRateLimitError("Maximum pairing attempts exceeded.")

            # Verify one-time bootstrap code in constant time
            submitted_hash = hash_bootstrap_code(sess.bootstrap_salt, request.bootstrap_code)
            if not hmac.compare_digest(submitted_hash, sess.bootstrap_code_hash):
                sess.attempt_count += 1
                sess.updated_at = cur.isoformat()
                if sess.attempt_count >= sess.max_attempts:
                    validate_pairing_transition(sess.state, PairingSessionState.FAILED)
                    sess.state = PairingSessionState.FAILED
                    sess.termination_reason = "Too many invalid bootstrap codes"
                    sess.terminated_by = "security_guard"
                self.repo.update_session(sess)
                self._audit(
                    actor="candidate",
                    node_id=request.candidate_node_id,
                    action="pairing.challenge_request",
                    decision="DENY",
                    result="INVALID_BOOTSTRAP_CODE",
                    reason=f"session={sess.session_id} attempts={sess.attempt_count}/{sess.max_attempts}",
                    risk_level="HIGH",
                )
                if sess.state == PairingSessionState.FAILED:
                    raise PairingRateLimitError("Session terminated after repeated invalid pairing codes.")
                raise PairingChallengeError("Invalid pairing bootstrap code.")

            challenge_id = f"chg_{uuid.uuid4().hex[:14]}"
            challenge = os.urandom(32).hex()  # 256-bit unpredictable CSPRNG nonce
            chg_hash = hash_challenge(challenge)
            sas = compute_sas_code(
                hub_id=self.hub_id,
                session_id=sess.session_id,
                candidate_node_id=request.candidate_node_id,
                candidate_pubkey_fingerprint=pub_fp,
                challenge_hash=chg_hash,
            )

            sess.candidate_node_id = request.candidate_node_id
            sess.candidate_display_name = (request.candidate_display_name or "").strip()[:64] or "Worker"
            sess.requested_role = request.requested_role
            sess.candidate_pubkey_b64 = request.candidate_pubkey_b64.strip()
            sess.candidate_pubkey_fingerprint = pub_fp
            sess.requested_capabilities = validated_caps
            sess.sas_verification_code = sas
            sess.challenge_id = challenge_id
            sess.challenge_hash = chg_hash
            sess.state = PairingSessionState.CHALLENGE_ISSUED
            sess.updated_at = cur.isoformat()
            self.repo.update_session(sess)

            self._audit(
                actor="candidate",
                node_id=sess.candidate_node_id,
                action="pairing.challenge_issued",
                decision="ALLOW",
                result="CHALLENGE_ISSUED",
                reason=f"session={sess.session_id} fp={pub_fp[:12]}",
                risk_level="MEDIUM",
            )
            return PairingChallengePayload(
                session_id=sess.session_id,
                hub_id=sess.hub_id,
                candidate_node_id=sess.candidate_node_id,
                candidate_pubkey_fingerprint=pub_fp,
                challenge_id=challenge_id,
                challenge=challenge,
                sas_verification_code=sas,
                protocol_version=CURRENT_PROTOCOL_VERSION,
                expires_at=sess.expires_at,
            )

    def submit_challenge_response(
        self,
        response: PairingResponsePayload,
        *,
        now: Optional[datetime] = None,
    ) -> PairingSession:
        """Verify canonical Ed25519 proof-of-possession, consume single-use challenge, enter AWAITING_APPROVAL."""
        response.validate_bounds()
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

        with self._lock:
            if response.challenge_id in self._consumed_challenges:
                raise PairingChallengeError("Pairing challenge-response replay rejected (single-use challenge).")

            sess = self.repo.get_session(response.session_id)
            if sess is None:
                raise PairingSessionNotFoundError(f"Pairing session '{response.session_id}' not found.")

            if sess.is_expired(now=cur):
                self._transition_terminal(sess, PairingSessionState.EXPIRED, "Challenge expired before response", "system", cur)
                raise PairingChallengeError("Pairing session challenge has expired.")

            validate_pairing_transition(sess.state, PairingSessionState.RESPONSE_VERIFIED)

            if sess.attempt_count >= sess.max_attempts:
                self._transition_terminal(sess, PairingSessionState.FAILED, "Maximum verification attempts exceeded", "system", cur)
                raise PairingRateLimitError("Maximum pairing verification attempts exceeded.")

            def _record_failure(reason: str) -> None:
                sess.attempt_count += 1
                sess.updated_at = cur.isoformat()
                if sess.attempt_count >= sess.max_attempts:
                    validate_pairing_transition(sess.state, PairingSessionState.FAILED)
                    sess.state = PairingSessionState.FAILED
                    sess.termination_reason = reason
                    sess.terminated_by = "challenge_verifier"
                self.repo.update_session(sess)
                self._audit(
                    actor="candidate",
                    node_id=sess.candidate_node_id or self.hub_id,
                    action="pairing.challenge_verify",
                    decision="DENY",
                    result="FAILED",
                    reason=f"session={sess.session_id}: {reason}",
                    risk_level="HIGH",
                )

            # Bind verification checks strictly to Hub ID, candidate ID, session ID, pubkey, challenge, expiry
            if response.hub_id != sess.hub_id:
                _record_failure("Hub ID mismatch")
                raise PairingChallengeError("Response hub_id does not match pairing session.")
            if response.candidate_node_id != sess.candidate_node_id:
                _record_failure("Candidate node ID mismatch")
                raise PairingChallengeError("Response candidate_node_id does not match bound session.")
            if response.expires_at != sess.expires_at:
                _record_failure("Expiration timestamp mismatch")
                raise PairingChallengeError("Response expiration timestamp does not match session.")
            if not hmac.compare_digest(response.challenge_id, sess.challenge_id):
                _record_failure("Challenge ID mismatch")
                raise PairingChallengeError("Response challenge_id does not match issued challenge.")
            if not hmac.compare_digest(hash_challenge(response.challenge), sess.challenge_hash):
                _record_failure("Challenge digest mismatch")
                raise PairingChallengeError("Modified or incorrect challenge value in response.")
            if response.protocol_version != CURRENT_PROTOCOL_VERSION:
                _record_failure("Protocol version mismatch")
                raise PairingChallengeError("Protocol version mismatch in challenge response.")

            try:
                pubkey_obj, resp_fp = decode_ed25519_pubkey_b64(response.candidate_pubkey_b64)
            except PairingError as exc:
                _record_failure(str(exc))
                raise PairingChallengeError(str(exc)) from exc

            if not hmac.compare_digest(resp_fp, sess.candidate_pubkey_fingerprint):
                # Candidate key swap mid-session invalidates session immediately!
                self._transition_terminal(
                    sess,
                    PairingSessionState.FAILED,
                    "Candidate public key fingerprint changed mid-session",
                    "security_guard",
                    cur,
                )
                raise PairingChallengeError("Candidate public key identity changed; session invalidated.")

            try:
                sig_bytes = base64.b64decode(response.signature_b64.strip(), validate=True)
            except Exception as exc:
                _record_failure("Malformed base64 signature")
                raise PairingChallengeError("Malformed base64 signature.") from exc

            transcript = build_pairing_transcript(
                protocol_version=response.protocol_version,
                hub_id=sess.hub_id,
                session_id=sess.session_id,
                candidate_node_id=sess.candidate_node_id,
                candidate_pubkey_fingerprint=sess.candidate_pubkey_fingerprint,
                challenge_id=sess.challenge_id,
                challenge=response.challenge,
                expires_at=sess.expires_at,
            )
            try:
                pubkey_obj.verify(sig_bytes, transcript)
            except InvalidSignature as exc:
                _record_failure("Ed25519 signature verification failed")
                raise PairingChallengeError("Invalid proof-of-possession signature.") from exc

            # Single-use challenge consumption before transitioning states
            self._consumed_challenges.add(sess.challenge_id)
            if len(self._consumed_challenges) > 4096:
                self._consumed_challenges.clear()

            # Valid proof-of-possession -> RESPONSE_VERIFIED -> AWAITING_APPROVAL (still UNTRUSTED!)
            sess.state = PairingSessionState.RESPONSE_VERIFIED
            sess.updated_at = cur.isoformat()
            self.repo.update_session(sess)

            validate_pairing_transition(sess.state, PairingSessionState.AWAITING_APPROVAL)
            sess.state = PairingSessionState.AWAITING_APPROVAL
            sess.updated_at = cur.isoformat()
            self.repo.update_session(sess)

            self._audit(
                actor="candidate",
                node_id=sess.candidate_node_id,
                action="pairing.challenge_verified",
                decision="ALLOW",
                result="AWAITING_APPROVAL",
                reason=f"session={sess.session_id} sas={sess.sas_verification_code}",
                risk_level="MEDIUM",
            )

            if self.on_awaiting_approval is not None:
                try:
                    self.on_awaiting_approval(sess.to_inspection_dict())
                except Exception as exc:
                    logger.debug(f"Pairing awaiting_approval listener note: {exc}")

            return sess

    def approve_pairing(
        self,
        session_id: str,
        *,
        actor: str = "hub_user",
        expected_fingerprint: Optional[str] = None,
        workflow_confirmed: bool = True,
        session_security_id: str = "default",
        is_voice_only: bool = False,
        issue_certificate: bool = True,
        now: Optional[datetime] = None,
    ) -> Tuple[PairingSession, Optional[x509.Certificate]]:
        """Explicit Hub owner approval: checks policy/EmergencyStop, transitions TRUSTED, then issues cert."""
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

        if not workflow_confirmed:
            raise PairingApprovalDeniedError("Pairing approval requires explicit interactive confirmation.")
        if is_voice_only:
            raise PairingApprovalDeniedError("Voice-only confirmation is prohibited for device pairing approval.")
        clean_actor = (actor or "").strip()
        if not clean_actor or clean_actor.lower().startswith("worker") or clean_actor.lower() in ("auto", "discovery"):
            raise PairingApprovalDeniedError(f"Actor '{actor}' cannot approve device pairing.")

        with self._lock:
            sess = self.repo.get_session(session_id)
            if sess is None:
                raise PairingSessionNotFoundError(f"Pairing session '{session_id}' not found.")

            if sess.is_expired(now=cur) and sess.state in ACTIVE_PAIRING_STATES:
                self._transition_terminal(sess, PairingSessionState.EXPIRED, "Session expired before approval", "system", cur)
                raise PairingApprovalDeniedError("Pairing session has expired; cannot approve.")

            validate_pairing_transition(sess.state, PairingSessionState.APPROVED)

            if self._is_emergency_stopped():
                self._audit(
                    actor=clean_actor,
                    node_id=sess.candidate_node_id,
                    action="pairing.approve",
                    decision="EMERGENCY_STOP",
                    result="BLOCKED",
                    reason=f"EmergencyStop active for session={sess.session_id}",
                    risk_level="HIGH",
                )
                raise PairingApprovalDeniedError("Pairing approval blocked while EmergencyStop is active.")

            if expected_fingerprint is not None and not hmac.compare_digest(
                expected_fingerprint.strip().lower(), sess.candidate_pubkey_fingerprint
            ):
                self._transition_terminal(
                    sess,
                    PairingSessionState.FAILED,
                    "Expected fingerprint mismatch at approval",
                    clean_actor,
                    cur,
                )
                raise PairingApprovalDeniedError("Candidate public key fingerprint mismatch; approval aborted.")

            # Verify T11 CentralAuthorizationService when attached
            if self.authorization_service is not None:
                subj = SubjectContext(
                    session_id=session_security_id,
                    subject_id=clean_actor,
                    subject_type="user_interactive",
                    is_voice=is_voice_only,
                    is_authenticated=True,
                )
                # Authorize against bound session & candidate node
                req = AuthorizationRequest(
                    action="distributed.pair_approve",
                    tool_name="pairing_service",
                    integration_id=f"distributed:{sess.candidate_node_id}",
                    resource=f"node://{sess.candidate_node_id}",
                    arguments={
                        "session_id": sess.session_id,
                        "fingerprint": sess.candidate_pubkey_fingerprint,
                        "role": sess.requested_role.value,
                    },
                    declared_risk=UnifiedRiskLevel.HIGH,
                )
                tok = self.authorization_service.issue_approval(
                    session_id=session_security_id,
                    subject_id=clean_actor,
                    action=req.action,
                    tool_id=req.tool_name,
                    integration_id=req.integration_id,
                    resource=req.resource,
                    arguments=req.arguments,
                    risk_level=UnifiedRiskLevel.HIGH,
                )
                req.approval_token = tok.token_id
                decision = self.authorization_service.authorize(subj, req)
                if not decision.allowed:
                    raise PairingApprovalDeniedError(decision.reason)
                approval_ref = tok.token_id
            else:
                approval_ref = f"pair_appr_{uuid.uuid4().hex[:12]}"

            existing = self.registry.get_device(sess.candidate_node_id)
            if existing is not None:
                if existing.is_revoked:
                    self._transition_terminal(sess, PairingSessionState.REJECTED, "Candidate is revoked in registry", clean_actor, cur)
                    raise DeviceRevokedError(f"Candidate '{sess.candidate_node_id}' is revoked.")
                if existing.trust_state == DeviceTrustState.UNTRUSTED:
                    self.registry.update_trust_status(
                        sess.candidate_node_id,
                        DeviceTrustState.PAIRING_PENDING,
                        actor=clean_actor,
                        reason=f"Pairing approval session={sess.session_id}",
                        session_id=session_security_id,
                    )
                self.registry.update_capabilities(
                    sess.candidate_node_id,
                    list(sess.requested_capabilities),
                    actor=clean_actor,
                )
            else:
                identity = create_device_identity(
                    display_name=sess.candidate_display_name,
                    role=sess.requested_role,
                    capabilities=sess.requested_capabilities,
                    compatibility=DeviceCompatibility(protocol_version=CURRENT_PROTOCOL_VERSION),
                    node_id=sess.candidate_node_id,
                    initial_trust_state=DeviceTrustState.PAIRING_PENDING,
                )
                self.registry.register_device(identity, actor=clean_actor)

            # Transition strictly to TRUSTED with workflow approval ref
            self.registry.update_trust_status(
                sess.candidate_node_id,
                DeviceTrustState.TRUSTED,
                actor=clean_actor,
                reason=f"Approved pairing session={sess.session_id} fp={sess.candidate_pubkey_fingerprint[:12]}",
                approved_by_workflow=True,
                approval_ref=approval_ref,
                session_id=session_security_id,
            )

            issued_cert: Optional[x509.Certificate] = None
            if issue_certificate:
                issued_cert = self.ca.issue_device_certificate(sess.candidate_node_id, now=cur)

            sess.state = PairingSessionState.APPROVED
            sess.approval_ref = approval_ref
            sess.approved_by = clean_actor
            sess.approved_at = cur.isoformat()
            sess.updated_at = cur.isoformat()
            self.repo.update_session(sess)

            self._audit(
                actor=clean_actor,
                node_id=sess.candidate_node_id,
                action="pairing.approve",
                decision="ALLOW",
                result="APPROVED",
                reason=f"session={sess.session_id} cert_issued={issued_cert is not None}",
                risk_level="HIGH",
                approval_ref=approval_ref,
                session_id=session_security_id,
            )
            return sess, issued_cert

    def reject_pairing(
        self,
        session_id: str,
        *,
        actor: str = "hub_user",
        reason: str = "Rejected by Hub owner",
        now: Optional[datetime] = None,
    ) -> PairingSession:
        return self._terminate_session(
            session_id,
            target_state=PairingSessionState.REJECTED,
            actor=actor,
            reason=reason,
            now=now,
        )

    def cancel_pairing(
        self,
        session_id: str,
        *,
        actor: str = "hub_user",
        reason: str = "Cancelled by user",
        now: Optional[datetime] = None,
    ) -> PairingSession:
        return self._terminate_session(
            session_id,
            target_state=PairingSessionState.CANCELLED,
            actor=actor,
            reason=reason,
            now=now,
        )

    def _transition_terminal(
        self,
        sess: PairingSession,
        target: PairingSessionState,
        reason: str,
        actor: str,
        cur: datetime,
    ) -> PairingSession:
        validate_pairing_transition(sess.state, target)
        if sess.challenge_id:
            self._consumed_challenges.add(sess.challenge_id)
        sess.state = target
        sess.termination_reason = redact_text(reason)[:240]
        sess.terminated_by = redact_text(actor)[:64]
        sess.updated_at = cur.isoformat()
        self.repo.update_session(sess)
        return sess

    def _terminate_session(
        self,
        session_id: str,
        *,
        target_state: PairingSessionState,
        actor: str,
        reason: str,
        now: Optional[datetime] = None,
    ) -> PairingSession:
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with self._lock:
            sess = self.repo.get_session(session_id)
            if sess is None:
                raise PairingSessionNotFoundError(f"Pairing session '{session_id}' not found.")
            updated = self._transition_terminal(sess, target_state, reason, actor, cur)
            self._audit(
                actor=actor,
                node_id=updated.candidate_node_id or self.hub_id,
                action=f"pairing.{target_state.value.lower()}",
                decision="ALLOW",
                result=target_state.value,
                reason=f"session={updated.session_id}: {updated.termination_reason}",
                risk_level="MEDIUM",
            )
            return updated

    def expire_stale_sessions(self, *, now: Optional[datetime] = None) -> int:
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        expired = 0
        with self._lock:
            for st in ACTIVE_PAIRING_STATES:
                for sess in self.repo.list_sessions(state=st, limit=100):
                    if sess.is_expired(now=cur):
                        self._transition_terminal(sess, PairingSessionState.EXPIRED, "Session TTL elapsed", "system", cur)
                        expired += 1
        return expired

    def invalidate_for_revoked_node(self, node_id: str, *, reason: str = "Node revoked") -> int:
        cur = datetime.now(timezone.utc)
        count = 0
        with self._lock:
            for st in ACTIVE_PAIRING_STATES:
                for sess in self.repo.list_sessions(state=st, limit=100):
                    if sess.candidate_node_id == node_id:
                        self._transition_terminal(sess, PairingSessionState.CANCELLED, reason, "revocation_guard", cur)
                        count += 1
        return count

    def stop(self) -> int:
        """Invalidate all in-flight pairing sessions cleanly on application shutdown."""
        cur = datetime.now(timezone.utc)
        cancelled = 0
        with self._lock:
            self._stopped = True
            for st in ACTIVE_PAIRING_STATES:
                for sess in self.repo.list_sessions(state=st, limit=100):
                    self._transition_terminal(
                        sess,
                        PairingSessionState.CANCELLED,
                        "Invalidated during Hub shutdown",
                        "lifecycle_shutdown",
                        cur,
                    )
                    cancelled += 1
        return cancelled

    def list_awaiting_approval(self) -> List[PairingSession]:
        self.expire_stale_sessions()
        return self.repo.list_sessions(state=PairingSessionState.AWAITING_APPROVAL, limit=50)
