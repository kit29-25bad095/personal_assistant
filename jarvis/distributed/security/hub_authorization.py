"""Hub-side Fail-Closed Distributed Authorization, Bound Token Management, Leases & EmergencyStop Propagation."""

from __future__ import annotations

import logging
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from cryptography.hazmat.primitives.asymmetric import ed25519

from jarvis.distributed.exceptions import (
    ApprovalTokenSecurityError,
    DistributedAuthorizationError,
    EmergencyStopStateError,
    WorkerLeaseError,
)
from jarvis.distributed.identity.models import (
    FORBIDDEN_REMOTE_CAPABILITY_NAMES,
    DeviceTrustState,
    is_valid_device_uuid,
    utc_now_iso,
)
from jarvis.distributed.registry import DeviceRegistry
from jarvis.distributed.security.audit_repository import DistributedAuditRepository
from jarvis.distributed.security.models import (
    DistributedApprovalToken,
    DistributedAuthorizationResult,
    EmergencyStopAck,
    EmergencyStopEvent,
    RemoteOperationRequest,
    WorkerLease,
    generate_token_id,
    parse_utc,
    safe_compare_hex,
)
from jarvis.distributed.transport.certificates import (
    InMemoryDeviceIdentityBundle,
    LocalCertificateAuthority,
    certificate_fingerprint_sha256,
)
from jarvis.distributed.transport.protocol import MessageType
from jarvis.security.authorization_service import CentralAuthorizationService
from jarvis.security.models import AuthorizationRequest, SecurityDecisionType, SubjectContext, UnifiedRiskLevel
from jarvis.security.risk_classifier import UnifiedRiskClassifier

logger = logging.getLogger("jarvis.distributed.security.hub")


class HubDistributedAuthorizationService:
    """Authoritative Hub engine unifying T11 authorization, node-bound tokens, leases & EmergencyStop."""

    DEFAULT_TOKEN_TTL_SECONDS = 90.0
    DEFAULT_LEASE_TTL_SECONDS = 60.0

    def __init__(
        self,
        *,
        hub_id: str,
        registry: DeviceRegistry,
        ca: LocalCertificateAuthority,
        authorization_service: Optional[CentralAuthorizationService],
        audit_repo: Optional[DistributedAuditRepository] = None,
    ) -> None:
        if not is_valid_device_uuid(hub_id):
            raise DistributedAuthorizationError(f"HubDistributedAuthorizationService requires valid UUIDv4 hub_id, got '{hub_id}'.")
        self.hub_id = hub_id
        self.registry = registry
        self.ca = ca
        self.authorization_service = authorization_service
        self.audit = audit_repo or DistributedAuditRepository(
            registry.db,
            t11_repo=authorization_service.repository if authorization_service else None,
        )
        self._lock = threading.RLock()
        self._ensure_emergency_stop_state_initialized()

    def _get_hub_signing_material(self) -> Tuple[ed25519.Ed25519PrivateKey, str]:
        bundle: InMemoryDeviceIdentityBundle = self.ca.load_in_memory_identity_bundle(self.hub_id)
        return bundle.private_key, bundle.fingerprint_sha256

    def _ensure_emergency_stop_state_initialized(self) -> None:
        now = utc_now_iso()
        with self.registry.db._lock:
            conn = self.registry.db.get_connection()
            try:
                with conn:
                    row = conn.execute(
                        "SELECT * FROM distributed_emergency_stop_state WHERE hub_id = ?",
                        (self.hub_id,),
                    ).fetchone()
                    if row is None:
                        conn.execute(
                            """
                            INSERT INTO distributed_emergency_stop_state (
                                hub_id, generation, state, reason, activated_by, activated_at, updated_at
                            ) VALUES (?, 1, 'CLEAR', '', '', NULL, ?)
                            """,
                            (self.hub_id, now),
                        )
                    elif row["state"] == "STOPPED" and self.authorization_service is not None:
                        # Persisted EmergencyStop survives restart safely!
                        est = getattr(self.authorization_service.engine, "emergency_stop", None)
                        if est is not None and hasattr(est, "trigger"):
                            est.trigger(f"Restored persisted EmergencyStop state: {row['reason']}")
            finally:
                conn.close()

    def get_emergency_stop_snapshot(self) -> Dict[str, Any]:
        with self.registry.db._lock:
            conn = self.registry.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM distributed_emergency_stop_state WHERE hub_id = ?",
                    (self.hub_id,),
                ).fetchone()
                if row is None:
                    return {"hub_id": self.hub_id, "generation": 1, "state": "STOPPED", "reason": "Missing state"}
                d = dict(row)
            finally:
                conn.close()

        # Reconcile if local EmergencyStop primitive is active directly (e.g. local UI ABORT)
        if d["state"] == "CLEAR" and self._is_local_emergency_stopped():
            return self.activate_emergency_stop(
                actor="local_emergency_stop",
                reason="Synchronized with active T4/T11 EmergencyStop",
            )
        return d

    def _is_local_emergency_stopped(self) -> bool:
        if self.authorization_service is None:
            return True
        return self.authorization_service.engine.is_emergency_stopped()

    def _is_stopped(self) -> bool:
        snap = self.get_emergency_stop_snapshot()
        return snap["state"] == "STOPPED" or self._is_local_emergency_stopped()

    def _verify_worker_cert_and_capability(
        self,
        worker_node_id: str,
        capability: str,
    ) -> Tuple[bool, str, str]:
        ok, reg_reason = self.registry.verify_registration(worker_node_id, require_trusted=True)
        if not ok:
            return False, "WORKER_UNTRUSTED_OR_REVOKED", reg_reason

        dev = self.registry.get_device(worker_node_id)
        if dev is None or dev.trust_state != DeviceTrustState.TRUSTED or dev.is_revoked:
            return False, "WORKER_UNTRUSTED_OR_REVOKED", "Worker is missing, untrusted, or revoked."

        clean_cap = (capability or "").strip().lower()
        if not clean_cap or clean_cap in FORBIDDEN_REMOTE_CAPABILITY_NAMES or any(
            bad in clean_cap for bad in ("shell", "powershell", "pwsh", "arbitrary_exec")
        ):
            return False, "FORBIDDEN_CAPABILITY", f"Capability '{capability}' is permanently forbidden."

        if not any(c.name == clean_cap for c in dev.capabilities):
            return False, "INSUFFICIENT_CAPABILITY", f"Worker '{worker_node_id}' has not declared capability '{clean_cap}'."

        active_metas = [
            m
            for m in self.registry.list_credential_metadata(worker_node_id, include_revoked=False)
            if m.credential_kind == "mtls_device_cert"
        ]
        if not active_metas:
            return False, "MISSING_WORKER_CERT", f"No active mTLS certificate metadata for worker '{worker_node_id}'."

        cert_obj = self.ca.get_public_certificate(worker_node_id)
        if cert_obj is not None:
            self.ca.verify_device_certificate(cert_obj, expected_node_id=worker_node_id)
            cert_fp = certificate_fingerprint_sha256(cert_obj)
        else:
            cert_fp = active_metas[-1].fingerprint_sha256
        return True, "OK", cert_fp

    def evaluate_operation(
        self,
        request: RemoteOperationRequest,
        *,
        interactive_confirmed: bool = False,
        t11_approval_token: Optional[str] = None,
        token_ttl_seconds: float = DEFAULT_TOKEN_TTL_SECONDS,
        now: Optional[datetime] = None,
    ) -> DistributedAuthorizationResult:
        """Fail-closed Hub authorization check; mints signed node-bound token ONLY when authorized."""
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

        # 1. Fail closed if T11 authorization service is missing or disabled
        if self.authorization_service is None or not getattr(self.authorization_service.engine, "enabled", False):
            ev = self.audit.append_event(
                hub_id=self.hub_id,
                node_id=request.worker_node_id,
                operation_id=request.operation_id,
                event_type="auth.denied",
                decision="DENY",
                reason_code="AUTH_SERVICE_UNAVAILABLE",
                details="T11 CentralAuthorizationService unavailable; failing closed.",
                correlation_id=request.correlation_id,
            )
            return DistributedAuthorizationResult(
                allowed=False,
                decision=SecurityDecisionType.DENY,
                reason_code="AUTH_SERVICE_UNAVAILABLE",
                reason="T11 CentralAuthorizationService unavailable; fail closed.",
                operation_id=request.operation_id,
                worker_node_id=request.worker_node_id,
                risk_level=UnifiedRiskLevel.CRITICAL,
                audit_event_id=ev.event_id,
            )

        # 2. Validate operation ID & request expiry
        if not (request.operation_id or "").strip() or len(request.operation_id) > 64:
            ev = self.audit.append_event(
                hub_id=self.hub_id,
                node_id=request.worker_node_id,
                operation_id=str(request.operation_id),
                event_type="auth.denied",
                decision="DENY",
                reason_code="INVALID_OPERATION_ID",
                details="Invalid or empty operation_id.",
                correlation_id=request.correlation_id,
            )
            return DistributedAuthorizationResult(
                allowed=False,
                decision=SecurityDecisionType.DENY,
                reason_code="INVALID_OPERATION_ID",
                reason="Invalid operation_id.",
                operation_id=str(request.operation_id),
                worker_node_id=request.worker_node_id,
                risk_level=UnifiedRiskLevel.CRITICAL,
                audit_event_id=ev.event_id,
            )

        if request.is_expired(now=cur):
            ev = self.audit.append_event(
                hub_id=self.hub_id,
                node_id=request.worker_node_id,
                operation_id=request.operation_id,
                event_type="auth.denied",
                decision="DENY",
                reason_code="REQUEST_EXPIRED",
                details="Remote authorization request expired before Hub evaluation.",
                correlation_id=request.correlation_id,
            )
            return DistributedAuthorizationResult(
                allowed=False,
                decision=SecurityDecisionType.DENY,
                reason_code="REQUEST_EXPIRED",
                reason="Authorization request expired.",
                operation_id=request.operation_id,
                worker_node_id=request.worker_node_id,
                risk_level=UnifiedRiskLevel.HIGH,
                audit_event_id=ev.event_id,
            )

        # 3. EmergencyStop precedence check
        stop_snap = self.get_emergency_stop_snapshot()
        if stop_snap["state"] == "STOPPED" or self._is_local_emergency_stopped():
            ev = self.audit.append_event(
                hub_id=self.hub_id,
                node_id=request.worker_node_id,
                operation_id=request.operation_id,
                event_type="auth.denied",
                decision="EMERGENCY_STOP",
                reason_code="EMERGENCY_STOP_ACTIVE",
                details="EmergencyStop blocks distributed authorization and token issuance.",
                correlation_id=request.correlation_id,
            )
            return DistributedAuthorizationResult(
                allowed=False,
                decision=SecurityDecisionType.EMERGENCY_STOP,
                reason_code="EMERGENCY_STOP_ACTIVE",
                reason="EmergencyStop active on Hub.",
                operation_id=request.operation_id,
                worker_node_id=request.worker_node_id,
                risk_level=UnifiedRiskLevel.CRITICAL,
                audit_event_id=ev.event_id,
            )

        # 4. Worker trust, revocation, certificate & capability check
        ok_wrk, code, detail_or_fp = self._verify_worker_cert_and_capability(
            request.worker_node_id,
            request.capability,
        )
        if not ok_wrk:
            ev = self.audit.append_event(
                hub_id=self.hub_id,
                node_id=request.worker_node_id,
                operation_id=request.operation_id,
                event_type="auth.denied",
                decision="DENY",
                reason_code=code,
                details=detail_or_fp,
                correlation_id=request.correlation_id,
            )
            return DistributedAuthorizationResult(
                allowed=False,
                decision=SecurityDecisionType.DENY,
                reason_code=code,
                reason=detail_or_fp,
                operation_id=request.operation_id,
                worker_node_id=request.worker_node_id,
                risk_level=UnifiedRiskLevel.HIGH,
                audit_event_id=ev.event_id,
            )
        worker_cert_fp = detail_or_fp

        # 5. Classify semantic risk using authoritative registered capability tier (never allow client downgrade)
        dev = self.registry.get_device(request.worker_node_id)
        cap_obj = next(
            (c for c in (dev.capabilities if dev else ()) if c.name == request.capability.strip().lower()),
            None,
        )
        effective_floor = (
            UnifiedRiskLevel(cap_obj.risk_tier)
            if cap_obj is not None
            else UnifiedRiskLevel.HIGH
        )
        if request.declared_risk is not None:
            effective_floor = UnifiedRiskClassifier.max_risk(effective_floor, request.declared_risk)

        risk = UnifiedRiskClassifier.classify(
            action=request.capability,
            tool_name=request.capability,
            arguments=request.arguments,
            declared_risk=effective_floor,
        )

        # Enforce explicit Hub owner approval for MEDIUM/HIGH/CRITICAL operations or when requested
        if risk in (UnifiedRiskLevel.MEDIUM, UnifiedRiskLevel.HIGH, UnifiedRiskLevel.CRITICAL):
            if request.is_voice or not interactive_confirmed or not t11_approval_token:
                ev = self.audit.append_event(
                    hub_id=self.hub_id,
                    node_id=request.worker_node_id,
                    operation_id=request.operation_id,
                    event_type="auth.approval_required",
                    decision="REQUIRE_APPROVAL",
                    reason_code="EXPLICIT_HUB_APPROVAL_REQUIRED",
                    details=f"{risk.value} capability '{request.capability}' requires explicit Hub owner confirmation (voice_only={request.is_voice}).",
                    correlation_id=request.correlation_id,
                )
                return DistributedAuthorizationResult(
                    allowed=False,
                    decision=SecurityDecisionType.REQUIRE_APPROVAL,
                    reason_code="EXPLICIT_HUB_APPROVAL_REQUIRED",
                    reason=f"{risk.value} distributed operation requires explicit Hub owner approval.",
                    operation_id=request.operation_id,
                    worker_node_id=request.worker_node_id,
                    risk_level=risk,
                    requires_approval=True,
                    audit_event_id=ev.event_id,
                )

        subj = SubjectContext(
            session_id=request.session_id,
            subject_id=request.requested_by,
            subject_type="ai_model" if request.requested_by_ai else "user_interactive",
            is_voice=request.is_voice,
            is_authenticated=True,
            task_id=request.operation_id,
        )
        t11_req = AuthorizationRequest(
            action=request.capability,
            tool_name=request.capability,
            integration_id=f"distributed:{request.worker_node_id}",
            resource=request.resource,
            arguments=request.arguments,
            declared_risk=risk,
            requested_by_ai=request.requested_by_ai,
            approval_token=t11_approval_token,
        )
        t11_dec = self.authorization_service.authorize(subj, t11_req, correlation_id=request.correlation_id)
        if not t11_dec.allowed:
            ev = self.audit.append_event(
                hub_id=self.hub_id,
                node_id=request.worker_node_id,
                operation_id=request.operation_id,
                event_type="auth.denied",
                decision=t11_dec.decision.value,
                reason_code=t11_dec.policy_rule,
                details=t11_dec.reason,
                correlation_id=request.correlation_id,
            )
            return DistributedAuthorizationResult(
                allowed=False,
                decision=t11_dec.decision,
                reason_code=t11_dec.policy_rule,
                reason=t11_dec.reason,
                operation_id=request.operation_id,
                worker_node_id=request.worker_node_id,
                risk_level=t11_dec.risk_level,
                requires_approval=t11_dec.decision in (
                    SecurityDecisionType.REQUIRE_APPROVAL,
                    SecurityDecisionType.REQUIRE_REAUTHENTICATION,
                ),
                audit_event_id=ev.event_id,
            )

        # 6. Issue cryptographically signed, durable node-bound token
        self.audit.append_event(
            hub_id=self.hub_id,
            node_id=request.worker_node_id,
            operation_id=request.operation_id,
            event_type="auth.allowed",
            decision="ALLOW",
            reason_code="POLICY_VERIFIED",
            details=f"cap={request.capability} risk={t11_dec.risk_level.value}",
            correlation_id=request.correlation_id,
        )
        tok = self._mint_and_persist_token(
            request=request,
            worker_cert_fp=worker_cert_fp,
            risk=t11_dec.risk_level,
            t11_approval_ref=t11_approval_token or "",
            generation=int(stop_snap["generation"]),
            ttl_seconds=token_ttl_seconds,
            now=cur,
        )
        ev = self.audit.append_event(
            hub_id=self.hub_id,
            node_id=request.worker_node_id,
            operation_id=request.operation_id,
            event_type="token.issued",
            decision="ALLOW",
            reason_code="TOKEN_MINTED",
            details=f"token_id={tok.token_id} cap={request.capability} gen={tok.emergency_stop_generation}",
            correlation_id=request.correlation_id,
        )
        return DistributedAuthorizationResult(
            allowed=True,
            decision=SecurityDecisionType.ALLOW,
            reason_code="AUTHORIZED",
            reason="Authorized under Hub policy and node-bound token issued.",
            operation_id=request.operation_id,
            worker_node_id=request.worker_node_id,
            risk_level=t11_dec.risk_level,
            token=tok,
            audit_event_id=ev.event_id,
        )

    def _mint_and_persist_token(
        self,
        *,
        request: RemoteOperationRequest,
        worker_cert_fp: str,
        risk: UnifiedRiskLevel,
        t11_approval_ref: str,
        generation: int,
        ttl_seconds: float,
        now: datetime,
    ) -> DistributedApprovalToken:
        hub_key, hub_fp = self._get_hub_signing_material()
        exp = now + timedelta(seconds=max(1.0, min(float(ttl_seconds), 300.0)))
        tok = DistributedApprovalToken(
            token_id=generate_token_id(),
            t11_approval_ref=t11_approval_ref,
            hub_id=self.hub_id,
            worker_node_id=request.worker_node_id,
            worker_cert_fingerprint=worker_cert_fp,
            operation_id=request.operation_id,
            operation_type=request.operation_type,
            approved_capability=request.capability.strip().lower(),
            resource_scope=request.resource,
            args_digest=request.args_digest(),
            risk_level=risk,
            issuing_authority=f"hub:{self.hub_id}:{request.requested_by}",
            emergency_stop_generation=generation,
            created_at_utc=now.isoformat(),
            expires_at_utc=exp.isoformat(),
            max_uses=1,
            signing_cert_fingerprint=hub_fp,
        )
        tok.sign(hub_key)
        digest = tok.digest_sha256()

        with self._lock, self.registry.db._lock:
            conn = self.registry.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    INSERT INTO distributed_auth_tokens (
                        token_id, t11_approval_ref, hub_id, worker_node_id, worker_cert_fingerprint,
                        operation_id, operation_type, approved_capability, resource_scope, args_digest,
                        risk_level, issuing_authority, emergency_stop_generation, signature_digest_sha256,
                        created_at, expires_at, max_uses, use_count, status, revoked_reason, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'ACTIVE', '', ?)
                    """,
                    (
                        tok.token_id,
                        tok.t11_approval_ref,
                        tok.hub_id,
                        tok.worker_node_id,
                        tok.worker_cert_fingerprint,
                        tok.operation_id,
                        tok.operation_type,
                        tok.approved_capability,
                        tok.resource_scope,
                        tok.args_digest,
                        tok.risk_level.value,
                        tok.issuing_authority,
                        tok.emergency_stop_generation,
                        digest,
                        tok.created_at_utc,
                        tok.expires_at_utc,
                        tok.max_uses,
                        now.isoformat(),
                    ),
                )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()
        return tok

    def consume_token(
        self,
        token: DistributedApprovalToken,
        request: RemoteOperationRequest,
        *,
        now: Optional[datetime] = None,
    ) -> None:
        """Authoritative Hub-side durable token validation & atomic single-use consumption."""
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if self._is_stopped():
            raise EmergencyStopStateError("Cannot consume distributed token while EmergencyStop is active.")

        _, hub_fp = self._get_hub_signing_material()
        hub_cert = self.ca.get_public_certificate(self.hub_id)
        if hub_cert is None:
            raise ApprovalTokenSecurityError("Hub public certificate unavailable.")
        token.verify_signature(hub_cert.public_key())  # type: ignore[arg-type]

        # Validate live worker trust, capability & certificate outside registry.db._lock (Lock is non-reentrant)
        ok_wrk, _c, wrk_fp = self._verify_worker_cert_and_capability(
            request.worker_node_id, request.capability
        )

        audit_event_args: Optional[Dict[str, str]] = None
        exc_to_raise: Optional[ApprovalTokenSecurityError] = None

        with self._lock, self.registry.db._lock:
            conn = self.registry.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT * FROM distributed_auth_tokens WHERE token_id = ?",
                    (token.token_id,),
                ).fetchone()
                if row is None:
                    raise ApprovalTokenSecurityError(f"Unknown distributed token '{token.token_id}'.")
                if row["status"] == "REVOKED":
                    raise ApprovalTokenSecurityError(
                        f"Distributed token '{token.token_id}' was revoked ({row['revoked_reason']})."
                    )
                if row["status"] == "CONSUMED" or int(row["use_count"]) >= int(row["max_uses"]):
                    conn.rollback()
                    audit_event_args = {
                        "event_type": "token.replay_detected",
                        "decision": "DENY",
                        "reason_code": "TOKEN_REPLAY",
                        "details": f"token_id={token.token_id}",
                    }
                    exc_to_raise = ApprovalTokenSecurityError(
                        f"Token '{token.token_id}' already consumed (replay rejected)."
                    )
                elif cur > parse_utc(row["expires_at"]) or token.is_expired(now=cur):
                    conn.execute(
                        "UPDATE distributed_auth_tokens SET status = 'EXPIRED', updated_at = ? WHERE token_id = ?",
                        (cur.isoformat(), token.token_id),
                    )
                    conn.commit()
                    audit_event_args = {
                        "event_type": "token.expired",
                        "decision": "DENY",
                        "reason_code": "TOKEN_EXPIRED",
                        "details": f"token_id={token.token_id}",
                    }
                    exc_to_raise = ApprovalTokenSecurityError(f"Distributed token '{token.token_id}' has expired.")
                elif not safe_compare_hex(token.digest_sha256(), row["signature_digest_sha256"]):
                    raise ApprovalTokenSecurityError("Token digest mismatch (modified payload).")
                elif row["worker_node_id"] != request.worker_node_id:
                    raise ApprovalTokenSecurityError("Token bound to another worker node.")
                elif row["operation_id"] != request.operation_id or row["operation_type"] != request.operation_type:
                    raise ApprovalTokenSecurityError("Token bound to another operation.")
                elif row["approved_capability"] != request.capability.strip().lower():
                    raise ApprovalTokenSecurityError("Token bound to another capability.")
                elif row["resource_scope"] != request.resource:
                    raise ApprovalTokenSecurityError("Token resource scope mismatch.")
                elif not safe_compare_hex(row["args_digest"], request.args_digest()):
                    raise ApprovalTokenSecurityError("Token arguments digest mismatch.")
                elif not ok_wrk or not safe_compare_hex(wrk_fp, row["worker_cert_fingerprint"]):
                    raise ApprovalTokenSecurityError("Worker trust or certificate binding invalidated.")
                else:
                    next_uses = int(row["use_count"]) + 1
                    next_status = "CONSUMED" if next_uses >= int(row["max_uses"]) else "ACTIVE"
                    conn.execute(
                        "UPDATE distributed_auth_tokens SET use_count = ?, status = ?, updated_at = ? WHERE token_id = ?",
                        (next_uses, next_status, cur.isoformat(), token.token_id),
                    )
                    conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        if audit_event_args is not None:
            self.audit.append_event(
                hub_id=self.hub_id,
                node_id=request.worker_node_id,
                operation_id=request.operation_id,
                correlation_id=request.correlation_id,
                **audit_event_args,
            )
            if exc_to_raise is not None:
                raise exc_to_raise

        self.audit.append_event(
            hub_id=self.hub_id,
            node_id=request.worker_node_id,
            operation_id=request.operation_id,
            event_type="token.consumed",
            decision="ALLOW",
            reason_code="TOKEN_CONSUMED",
            details=f"token_id={token.token_id} cert_fp={hub_fp[:12]}",
            correlation_id=request.correlation_id,
        )

    def revoke_token(self, token_id: str, *, reason: str = "Explicitly revoked") -> bool:
        now = utc_now_iso()
        with self._lock, self.registry.db._lock:
            conn = self.registry.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        "UPDATE distributed_auth_tokens SET status = 'REVOKED', revoked_reason = ?, updated_at = ? WHERE token_id = ? AND status = 'ACTIVE'",
                        (reason, now, token_id),
                    )
                    changed = cur.rowcount > 0
            finally:
                conn.close()
        if changed:
            self.audit.append_event(
                hub_id=self.hub_id,
                event_type="token.revoked",
                decision="DENY",
                reason_code="TOKEN_REVOKED",
                details=f"token_id={token_id} reason={reason}",
            )
        return changed

    def revoke_worker_authorization(self, worker_node_id: str, *, reason: str = "Worker revoked") -> int:
        now = utc_now_iso()
        with self._lock, self.registry.db._lock:
            conn = self.registry.db.get_connection()
            try:
                with conn:
                    c1 = conn.execute(
                        "UPDATE distributed_auth_tokens SET status = 'REVOKED', revoked_reason = ?, updated_at = ? WHERE worker_node_id = ? AND status = 'ACTIVE'",
                        (reason, now, worker_node_id),
                    ).rowcount
                    conn.execute(
                        "UPDATE worker_leases SET revoked = 1 WHERE worker_node_id = ?",
                        (worker_node_id,),
                    )
            finally:
                conn.close()
        self.audit.append_event(
            hub_id=self.hub_id,
            node_id=worker_node_id,
            event_type="worker.trust_revoked",
            decision="DENY",
            reason_code="WORKER_REVOKED",
            details=f"Revoked {c1} active token(s) and lease: {reason}",
        )
        return int(c1)

    def issue_worker_lease(
        self,
        worker_node_id: str,
        *,
        ttl_seconds: float = DEFAULT_LEASE_TTL_SECONDS,
        now: Optional[datetime] = None,
    ) -> WorkerLease:
        """Issue a monotonic, short-lived Hub-signed authorization lease carrying current EmergencyStop state."""
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ok, reg_reason = self.registry.verify_registration(worker_node_id, require_trusted=True)
        if not ok:
            raise WorkerLeaseError(f"Cannot issue lease for untrusted/revoked worker: {reg_reason}")

        stop_snap = self.get_emergency_stop_snapshot()
        active_metas = [
            m
            for m in self.registry.list_credential_metadata(worker_node_id, include_revoked=False)
            if m.credential_kind == "mtls_device_cert"
        ]
        if not active_metas:
            raise WorkerLeaseError(f"No active cert metadata for worker '{worker_node_id}'.")
        wrk_fp = active_metas[-1].fingerprint_sha256

        exp = cur + timedelta(seconds=max(5.0, min(float(ttl_seconds), 300.0)))
        hub_key, _ = self._get_hub_signing_material()

        with self._lock, self.registry.db._lock:
            conn = self.registry.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                prev = conn.execute(
                    "SELECT lease_version FROM worker_leases WHERE worker_node_id = ?",
                    (worker_node_id,),
                ).fetchone()
                next_ver = (int(prev["lease_version"]) + 1) if prev else 1
                lease = WorkerLease(
                    lease_id=f"lease_{uuid.uuid4().hex[:14]}",
                    hub_id=self.hub_id,
                    worker_node_id=worker_node_id,
                    worker_cert_fingerprint=wrk_fp,
                    lease_version=next_ver,
                    emergency_stop_generation=int(stop_snap["generation"]),
                    emergency_stop_state=str(stop_snap["state"]),
                    issued_at_utc=cur.isoformat(),
                    expires_at_utc=exp.isoformat(),
                    revoked=False,
                )
                lease.sign(hub_key)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO worker_leases (
                        worker_node_id, hub_id, lease_id, lease_version,
                        emergency_stop_generation, emergency_stop_state,
                        issued_at, expires_at, last_ack_at, revoked
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        worker_node_id,
                        self.hub_id,
                        lease.lease_id,
                        lease.lease_version,
                        lease.emergency_stop_generation,
                        lease.emergency_stop_state,
                        lease.issued_at_utc,
                        lease.expires_at_utc,
                        cur.isoformat(),
                    ),
                )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()
        return lease

    def activate_emergency_stop(
        self,
        *,
        actor: str = "hub_user",
        reason: str = "Distributed EmergencyStop triggered",
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Activate authoritative cluster EmergencyStop, increment generation, invalidate tokens & trigger T11."""
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        now_iso = cur.isoformat()

        if self.authorization_service is not None:
            est = getattr(self.authorization_service.engine, "emergency_stop", None)
            if est is not None and hasattr(est, "trigger") and not est.is_stopped():
                est.trigger(reason)

        with self._lock, self.registry.db._lock:
            conn = self.registry.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT generation FROM distributed_emergency_stop_state WHERE hub_id = ?",
                    (self.hub_id,),
                ).fetchone()
                next_gen = (int(row["generation"]) + 1) if row else 2
                conn.execute(
                    """
                    INSERT OR REPLACE INTO distributed_emergency_stop_state (
                        hub_id, generation, state, reason, activated_by, activated_at, updated_at
                    ) VALUES (?, ?, 'STOPPED', ?, ?, ?, ?)
                    """,
                    (self.hub_id, next_gen, reason, actor, now_iso, now_iso),
                )
                conn.execute(
                    """
                    UPDATE distributed_auth_tokens
                    SET status = 'REVOKED', revoked_reason = ?, updated_at = ?
                    WHERE status = 'ACTIVE'
                    """,
                    (f"EmergencyStop generation {next_gen}: {reason}", now_iso),
                )
                conn.execute(
                    "UPDATE worker_leases SET revoked = 1, emergency_stop_generation = ?, emergency_stop_state = 'STOPPED'",
                    (next_gen,),
                )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        self.audit.append_event(
            hub_id=self.hub_id,
            event_type="emergency_stop.activated",
            decision="EMERGENCY_STOP",
            reason_code=f"GEN_{next_gen}",
            details=f"actor={actor} reason={reason}",
        )
        return {
            "hub_id": self.hub_id,
            "generation": next_gen,
            "state": "STOPPED",
            "reason": reason,
            "activated_by": actor,
            "activated_at": now_iso,
        }

    def authorize_emergency_stop_recovery(
        self,
        *,
        actor: str = "hub_user",
        reason: str = "Verified safe reset",
        confirmation_ref: str = "",
        workflow_confirmed: bool = False,
        is_voice_only: bool = False,
        now: Optional[datetime] = None,
    ) -> EmergencyStopEvent:
        """Explicit Hub owner authorized recovery raising generation cleanly."""
        if not workflow_confirmed or not (confirmation_ref or "").strip() or is_voice_only:
            raise EmergencyStopStateError(
                "EmergencyStop recovery requires explicit non-voice interactive confirmation and confirmation_ref."
            )
        clean_actor = (actor or "").strip()
        if not clean_actor or clean_actor.lower().startswith("worker"):
            raise EmergencyStopStateError("Workers cannot authorize Hub EmergencyStop recovery.")

        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        now_iso = cur.isoformat()

        if self.authorization_service is not None:
            est = getattr(self.authorization_service.engine, "emergency_stop", None)
            if est is not None and hasattr(est, "reset"):
                est.reset()

        with self._lock, self.registry.db._lock:
            conn = self.registry.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT generation FROM distributed_emergency_stop_state WHERE hub_id = ?",
                    (self.hub_id,),
                ).fetchone()
                next_gen = (int(row["generation"]) + 1) if row else 2
                conn.execute(
                    """
                    INSERT OR REPLACE INTO distributed_emergency_stop_state (
                        hub_id, generation, state, reason, activated_by, activated_at, updated_at
                    ) VALUES (?, ?, 'CLEAR', ?, ?, NULL, ?)
                    """,
                    (self.hub_id, next_gen, reason, clean_actor, now_iso),
                )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        hub_key, hub_fp = self._get_hub_signing_material()
        ev_msg = EmergencyStopEvent(
            hub_id=self.hub_id,
            event_id=f"est_rec_{uuid.uuid4().hex[:12]}",
            generation=next_gen,
            state="CLEAR",
            issued_at_utc=now_iso,
            expires_at_utc=(cur + timedelta(seconds=60)).isoformat(),
            issued_by=clean_actor,
            reason=reason,
            recovery_authorized=True,
            signer_cert_fingerprint=hub_fp,
        )
        ev_msg.sign(hub_key)

        self.audit.append_event(
            hub_id=self.hub_id,
            event_type="emergency_stop.recovery_authorized",
            decision="ALLOW",
            reason_code=f"GEN_{next_gen}",
            details=f"actor={clean_actor} ref={confirmation_ref}",
        )
        return ev_msg

    def build_emergency_stop_event(self, *, now: Optional[datetime] = None) -> EmergencyStopEvent:
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        snap = self.get_emergency_stop_snapshot()
        hub_key, hub_fp = self._get_hub_signing_material()
        ev = EmergencyStopEvent(
            hub_id=self.hub_id,
            event_id=f"est_{uuid.uuid4().hex[:12]}",
            generation=int(snap["generation"]),
            state=str(snap["state"]),
            issued_at_utc=cur.isoformat(),
            expires_at_utc=(cur + timedelta(seconds=45)).isoformat(),
            issued_by=str(snap.get("activated_by") or "hub"),
            reason=str(snap.get("reason") or ""),
            recovery_authorized=(snap["state"] == "CLEAR"),
            signer_cert_fingerprint=hub_fp,
        )
        ev.sign(hub_key)
        return ev

    def broadcast_emergency_stop_over_transport(self, server: Any) -> Dict[str, Any]:
        """Deliver signed EmergencyStop event across currently connected mTLS sessions without infinite retries."""
        ev = self.build_emergency_stop_event()
        delivered: List[str] = []
        failed: Dict[str, str] = {}

        sessions_by_node: Dict[str, Sequence[Any]] = {}
        with server._lock:
            for nid, group in server._active_sessions.items():
                sessions_by_node[nid] = list(group)

        for nid, channels in sessions_by_node.items():
            for ch in channels:
                try:
                    ch.send_message(MessageType.EMERGENCY_STOP, ev.to_payload_dict(), timeout=1.5)
                    delivered.append(nid)
                    self.audit.append_event(
                        hub_id=self.hub_id,
                        node_id=nid,
                        event_type="emergency_stop.delivered",
                        decision="ALLOW",
                        reason_code=f"GEN_{ev.generation}",
                        details=f"event_id={ev.event_id}",
                    )
                except Exception as exc:
                    failed[nid] = str(exc)
                    self.audit.append_event(
                        hub_id=self.hub_id,
                        node_id=nid,
                        event_type="emergency_stop.delivery_failed",
                        decision="DENY",
                        reason_code="TRANSPORT_UNREACHABLE",
                        details=str(exc),
                    )
                break  # One delivery attempt per node; lease expiry backs up unreachable nodes

        return {"event": ev, "delivered": delivered, "failed": failed}

    def record_emergency_stop_ack(self, ack: EmergencyStopAck) -> None:
        now = utc_now_iso()
        with self.registry.db._lock:
            conn = self.registry.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        "UPDATE worker_leases SET last_ack_at = ?, emergency_stop_generation = ?, emergency_stop_state = ? WHERE worker_node_id = ?",
                        (now, int(ack.generation), ack.enforced_state, ack.worker_node_id),
                    )
            finally:
                conn.close()
        self.audit.append_event(
            hub_id=self.hub_id,
            node_id=ack.worker_node_id,
            event_type="emergency_stop.acknowledged",
            decision="ALLOW",
            reason_code=f"GEN_{ack.generation}_{ack.enforced_state}",
            details=f"event_id={ack.event_id}",
        )

    def record_worker_validation_failure(
        self,
        *,
        worker_node_id: str,
        operation_id: str,
        reason_code: str,
        details: str,
        correlation_id: Optional[str] = None,
    ) -> None:
        self.audit.append_event(
            hub_id=self.hub_id,
            node_id=worker_node_id,
            operation_id=operation_id,
            event_type="worker.validation_failed",
            decision="DENY",
            reason_code=reason_code,
            details=details,
            correlation_id=correlation_id,
        )

    def record_lease_expired(self, worker_node_id: str, lease_id: str) -> None:
        self.audit.append_event(
            hub_id=self.hub_id,
            node_id=worker_node_id,
            event_type="worker.lease_expired",
            decision="DENY",
            reason_code="LEASE_EXPIRED",
            details=f"lease_id={lease_id}",
        )
