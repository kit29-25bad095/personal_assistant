"""Worker-side Fail-Closed SecurityGate & Monotonic EmergencyStop / Lease Enforcer (Gate 5)."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Dict, Iterable, Optional, Set, Tuple

from cryptography.hazmat.primitives.asymmetric import ed25519

from jarvis.automation.permissions import SecurityGate
from jarvis.distributed.exceptions import (
    ApprovalTokenSecurityError,
    DistributedAuthorizationError,
    EmergencyStopStateError,
    WorkerLeaseError,
)
from jarvis.distributed.identity.models import FORBIDDEN_REMOTE_CAPABILITY_NAMES, is_valid_device_uuid
from jarvis.distributed.security.models import (
    DistributedApprovalToken,
    EmergencyStopAck,
    EmergencyStopEvent,
    RemoteOperationRequest,
    WorkerLease,
    safe_compare_hex,
)

logger = logging.getLogger("jarvis.distributed.security.worker")


class WorkerSecurityBoundary:
    """Independent worker-side fail-closed security gate. Never trusts remote assertions blindly."""

    def __init__(
        self,
        *,
        worker_node_id: str,
        worker_cert_fingerprint: str,
        hub_id: str,
        hub_public_key: Optional[ed25519.Ed25519PublicKey],
        hub_cert_fingerprint: Optional[str] = None,
        security_gate: Optional[SecurityGate] = None,
        allowed_capabilities: Iterable[str] = (),
        allowed_resource_prefixes: Iterable[str] = (),
        local_policy_available: bool = True,
    ) -> None:
        if not is_valid_device_uuid(worker_node_id) or not is_valid_device_uuid(hub_id):
            raise DistributedAuthorizationError("WorkerSecurityBoundary requires valid UUIDv4 worker & hub IDs.")
        self.worker_node_id = worker_node_id
        self.worker_cert_fingerprint = worker_cert_fingerprint.strip().lower()
        self.hub_id = hub_id
        self.hub_public_key = hub_public_key
        self.hub_cert_fingerprint = (hub_cert_fingerprint or "").strip().lower()
        self.security_gate = security_gate
        self.local_policy_available = local_policy_available
        self.allowed_capabilities: Set[str] = {
            c.strip().lower()
            for c in allowed_capabilities
            if c.strip() and c.strip().lower() not in FORBIDDEN_REMOTE_CAPABILITY_NAMES
        }
        self.allowed_resource_prefixes: Tuple[str, ...] = tuple(
            p.strip().lower() for p in allowed_resource_prefixes if str(p).strip()
        )

        self._lock = threading.RLock()
        self._lease: Optional[WorkerLease] = None
        self._lease_version: int = 0
        self._emergency_stop_state: str = "UNKNOWN"  # Fail closed until synced!
        self._current_generation: int = 0
        self._last_stop_generation: int = 0
        self._seen_event_ids: Set[str] = set()
        self._consumed_tokens: Set[str] = set()

    @property
    def emergency_stop_state(self) -> str:
        with self._lock:
            return self._emergency_stop_state

    @property
    def current_generation(self) -> int:
        with self._lock:
            return self._current_generation

    def apply_worker_lease(
        self,
        lease: WorkerLease,
        *,
        sender_node_id: str,
        now: Optional[datetime] = None,
    ) -> None:
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if sender_node_id != self.hub_id or lease.hub_id != self.hub_id:
            raise WorkerLeaseError("Untrusted sender or Hub ID mismatch on WorkerLease.")
        if self.hub_public_key is None:
            raise WorkerLeaseError("Hub public key unavailable; cannot verify WorkerLease.")
        lease.verify_signature(self.hub_public_key)

        if lease.worker_node_id != self.worker_node_id:
            raise WorkerLeaseError("WorkerLease bound to a different worker node ID.")
        if not safe_compare_hex(lease.worker_cert_fingerprint, self.worker_cert_fingerprint):
            raise WorkerLeaseError("WorkerLease certificate fingerprint mismatch.")
        if lease.is_expired(now=cur) or lease.revoked:
            raise WorkerLeaseError("WorkerLease is expired or revoked.")

        with self._lock:
            if lease.lease_version <= self._lease_version:
                raise WorkerLeaseError(
                    f"Stale WorkerLease version {lease.lease_version} <= {self._lease_version} rejected."
                )

            # A reconnect / lease sync MUST NEVER silently clear an active or newer EmergencyStop!
            if lease.emergency_stop_state == "STOPPED":
                if lease.emergency_stop_generation >= self._current_generation:
                    self._current_generation = lease.emergency_stop_generation
                    self._last_stop_generation = max(self._last_stop_generation, lease.emergency_stop_generation)
                    self._emergency_stop_state = "STOPPED"
                self._lease = None
                self._lease_version = lease.lease_version
                return

            if self._emergency_stop_state == "STOPPED" and lease.emergency_stop_generation <= self._last_stop_generation:
                raise EmergencyStopStateError(
                    "Reconnect lease cannot implicitly clear EmergencyStop without newer authorized recovery generation."
                )

            if lease.emergency_stop_generation < self._current_generation:
                raise WorkerLeaseError("WorkerLease carries stale EmergencyStop generation.")

            self._lease = lease
            self._lease_version = lease.lease_version
            self._current_generation = max(self._current_generation, lease.emergency_stop_generation)
            if lease.emergency_stop_state == "CLEAR" and self._emergency_stop_state == "UNKNOWN":
                self._emergency_stop_state = "CLEAR"

    def receive_emergency_stop_event(
        self,
        event: EmergencyStopEvent,
        *,
        sender_node_id: str,
        now: Optional[datetime] = None,
    ) -> EmergencyStopAck:
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if sender_node_id != self.hub_id or event.hub_id != self.hub_id:
            raise EmergencyStopStateError("EmergencyStop event rejected: untrusted sender or hub_id mismatch.")
        if self.hub_public_key is None:
            raise EmergencyStopStateError("Hub public key unavailable; cannot verify EmergencyStop event.")
        if self.hub_cert_fingerprint and event.signer_cert_fingerprint:
            if not safe_compare_hex(event.signer_cert_fingerprint, self.hub_cert_fingerprint):
                raise EmergencyStopStateError("EmergencyStop signer cert fingerprint mismatch.")

        event.verify_signature(self.hub_public_key)
        if event.is_expired(now=cur):
            raise EmergencyStopStateError("Expired EmergencyStop event rejected.")
        if event.state not in ("STOPPED", "CLEAR"):
            raise EmergencyStopStateError(f"Unsupported EmergencyStop state '{event.state}'.")

        with self._lock:
            # Stale / lower-generation protection
            if event.generation < self._current_generation:
                raise EmergencyStopStateError(
                    f"Stale/out-of-order EmergencyStop event gen={event.generation} < current={self._current_generation} rejected."
                )

            # Duplicate replay check
            if event.event_id in self._seen_event_ids:
                if event.state == "STOPPED" and event.generation == self._current_generation:
                    # Idempotent STOPPED delivery stays stopped and emits ACK cleanly
                    return EmergencyStopAck(
                        hub_id=self.hub_id,
                        worker_node_id=self.worker_node_id,
                        event_id=event.event_id,
                        generation=self._current_generation,
                        enforced_state=self._emergency_stop_state,
                    )
                raise EmergencyStopStateError(f"Replayed EmergencyStop event_id '{event.event_id}' rejected.")

            if event.state == "STOPPED":
                self._seen_event_ids.add(event.event_id)
                self._current_generation = event.generation
                self._last_stop_generation = max(self._last_stop_generation, event.generation)
                self._emergency_stop_state = "STOPPED"
                self._lease = None  # Immediately invalidate active lease on EmergencyStop
                return EmergencyStopAck(
                    hub_id=self.hub_id,
                    worker_node_id=self.worker_node_id,
                    event_id=event.event_id,
                    generation=self._current_generation,
                    enforced_state="STOPPED",
                )

            # Recovery ('CLEAR'): requires strictly newer generation > _last_stop_generation AND recovery_authorized
            if not event.recovery_authorized or event.generation <= self._last_stop_generation:
                raise EmergencyStopStateError(
                    f"Unauthorized or stale recovery rejected (gen={event.generation}, last_stop_gen={self._last_stop_generation})."
                )
            self._seen_event_ids.add(event.event_id)
            self._current_generation = event.generation
            self._emergency_stop_state = "CLEAR"
            return EmergencyStopAck(
                hub_id=self.hub_id,
                worker_node_id=self.worker_node_id,
                event_id=event.event_id,
                generation=self._current_generation,
                enforced_state="CLEAR",
            )

    def authorize_incoming_operation(
        self,
        request: RemoteOperationRequest,
        token: Optional[DistributedApprovalToken],
        *,
        sender_node_id: str,
        hub_cert_fingerprint: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Tuple[bool, str, str]:
        """Fail-closed worker-side enforcement gate checking ALL cryptographic & local policy invariants."""
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

        # 1. Policy & SecurityGate availability
        if not self.local_policy_available or self.security_gate is None or self.hub_public_key is None:
            return False, "FAIL_CLOSED_POLICY_UNAVAILABLE", "Local SecurityGate or policy metadata unavailable."

        # 2. Hub authenticated identity verification
        if sender_node_id != self.hub_id:
            return False, "INVALID_HUB_IDENTITY", f"Unexpected Hub sender '{sender_node_id}'."
        if hub_cert_fingerprint is not None and self.hub_cert_fingerprint:
            if not safe_compare_hex(hub_cert_fingerprint, self.hub_cert_fingerprint):
                return False, "INVALID_HUB_CERT", "Hub certificate fingerprint mismatch."

        # 3. Request target & expiry validation
        if request.worker_node_id != self.worker_node_id:
            return False, "RECIPIENT_MISMATCH", "Operation targets a different worker node."
        if request.is_expired(now=cur):
            return False, "REQUEST_EXPIRED", "Remote operation request expired."

        with self._lock:
            # 4. EmergencyStop state & Unknown state fail-closed
            if self._emergency_stop_state != "CLEAR":
                return (
                    False,
                    "EMERGENCY_STOP_BLOCKED",
                    f"Worker EmergencyStop state is '{self._emergency_stop_state}'; protected operations blocked.",
                )

            # 5. Bounded authorization lease check (no indefinite offline authorization!)
            if self._lease is None or self._lease.revoked or self._lease.is_expired(now=cur):
                return (
                    False,
                    "LEASE_MISSING_OR_EXPIRED",
                    "Worker lacks an active, non-expired Hub authorization lease.",
                )

            # 6. Token presence, type & signature check
            if token is None or not isinstance(token, DistributedApprovalToken):
                return False, "MISSING_OR_MALFORMED_TOKEN", "DistributedApprovalToken is required."
            try:
                token.verify_signature(self.hub_public_key)
            except ApprovalTokenSecurityError as exc:
                return False, "INVALID_TOKEN_SIGNATURE", str(exc)

            # 7. Token expiration, revocation by EmergencyStop & single-use replay check
            if token.is_expired(now=cur):
                return False, "TOKEN_EXPIRED", "Distributed approval token has expired."
            if int(token.emergency_stop_generation) <= self._last_stop_generation:
                return (
                    False,
                    "TOKEN_INVALIDATED_BY_STOP",
                    "Approval token was issued before an EmergencyStop event and is invalid.",
                )
            if token.token_id in self._consumed_tokens:
                return False, "TOKEN_REPLAY", f"Token '{token.token_id}' already consumed on worker."

            # 8. Strict cryptographic binding checks
            if token.hub_id != self.hub_id:
                return False, "TOKEN_HUB_MISMATCH", "Token hub_id mismatch."
            if token.worker_node_id != self.worker_node_id or not safe_compare_hex(
                token.worker_cert_fingerprint, self.worker_cert_fingerprint
            ):
                return False, "TOKEN_WORKER_MISMATCH", "Token is not bound to this worker identity/certificate."
            if token.operation_id != request.operation_id or token.operation_type != request.operation_type:
                return False, "TOKEN_OPERATION_MISMATCH", "Token is bound to another operation."
            clean_cap = request.capability.strip().lower()
            if token.approved_capability != clean_cap:
                return False, "TOKEN_CAPABILITY_MISMATCH", f"Token capability '{token.approved_capability}' != '{clean_cap}'."
            if token.resource_scope != request.resource:
                return False, "TOKEN_RESOURCE_MISMATCH", "Token resource scope does not match requested resource."
            if not safe_compare_hex(token.args_digest, request.args_digest()):
                return False, "TOKEN_ARGS_TAMPERED", "Arguments digest mismatch against signed token."

            # 9. Local worker capability & SecurityGate policy enforcement
            if clean_cap in FORBIDDEN_REMOTE_CAPABILITY_NAMES or clean_cap not in self.allowed_capabilities:
                return False, "LOCAL_CAPABILITY_DENIED", f"Local worker policy forbids capability '{clean_cap}'."

            # Enforce local SecurityGate app allowlist if operation references an application
            app_arg = str(request.arguments.get("app") or request.arguments.get("app_name") or "").strip()
            if clean_cap.startswith("app.") and app_arg and not self.security_gate.is_app_allowed(app_arg):
                return False, "LOCAL_SECURITY_GATE_DENIED", f"Local SecurityGate denied application '{app_arg}'."

            # Enforce local resource scope restriction if configured
            if self.allowed_resource_prefixes and request.resource not in ("*", ""):
                norm_res = request.resource.strip().lower()
                if not any(norm_res.startswith(pfx) for pfx in self.allowed_resource_prefixes):
                    return False, "LOCAL_RESOURCE_SCOPE_DENIED", f"Resource '{request.resource}' outside local worker scope."

            # Mark token consumed locally on acceptance
            self._consumed_tokens.add(token.token_id)
            if len(self._consumed_tokens) > 4096:
                self._consumed_tokens.clear()
            return True, "ALLOWED", "Verified Hub token, lease, EmergencyStop, and local SecurityGate."
