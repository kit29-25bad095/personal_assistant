"""Hub & Worker incremental selective synchronization engine (Gate 7)."""

from __future__ import annotations

import logging
import random
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from jarvis.distributed.exceptions import (
    SyncDisabledError,
    SyncPolicyDeniedError,
    SyncPrivacyViolationError,
    SyncSecurityError,
    SyncValidationError,
    TransportDisconnectedError,
    TransportTimeoutError,
)
from jarvis.distributed.identity.models import CURRENT_PROTOCOL_VERSION, DeviceTrustState, utc_now_iso
from jarvis.distributed.registry import DeviceRegistry
from jarvis.distributed.security.audit_repository import DistributedAuditRepository
from jarvis.distributed.security.hub_authorization import HubDistributedAuthorizationService
from jarvis.distributed.security.models import RemoteOperationRequest
from jarvis.distributed.security.worker_enforcement import WorkerSecurityBoundary
from jarvis.distributed.sync.sync_conflict_resolver import ConflictAction, SyncConflictResolver
from jarvis.distributed.sync.sync_models import (
    SyncAcknowledgement,
    SyncConfig,
    SyncConflict,
    SyncConflictStatus,
    SyncConflictStrategy,
    SyncDeviceStatus,
    SyncEnvelope,
    SyncRecord,
    SyncRecordCategory,
    SyncResult,
    SyncState,
)
from jarvis.distributed.sync.sync_policy import SyncPolicyEngine
from jarvis.distributed.sync.sync_repository import DistributedSyncRepository
from jarvis.distributed.sync.sync_security import SyncSecurityValidator
from jarvis.distributed.transport.protocol import MessageType, ProtocolEnvelope
from jarvis.memory.models import MemoryRecord
from jarvis.security.secret_detection import redact_text

logger = logging.getLogger("jarvis.distributed.sync.engine")


class WorkerSyncApplier:
    """Worker-side fail-closed receiver enforcing policy, privacy, conflict detection & acks."""

    def __init__(
        self,
        *,
        worker_node_id: str,
        hub_id: str,
        config: SyncConfig,
        security_boundary: WorkerSecurityBoundary,
        repository: DistributedSyncRepository,
        policy_engine: SyncPolicyEngine,
        audit_repo: DistributedAuditRepository,
        registry: Optional[DeviceRegistry] = None,
        conflict_resolver: Optional[SyncConflictResolver] = None,
        validator: Optional[SyncSecurityValidator] = None,
    ) -> None:
        config.validate()
        self.worker_node_id = worker_node_id
        self.hub_id = hub_id
        self.config = config
        self.security_boundary = security_boundary
        self.repository = repository
        self.policy_engine = policy_engine
        self.audit = audit_repo
        self.registry = registry
        self.conflict_resolver = conflict_resolver or SyncConflictResolver()
        self.validator = validator or SyncSecurityValidator()
        self._lock = threading.RLock()
        self._seen_batch_ids: Set[str] = set()
        self.repository.recover_on_startup(role="WORKER")

    def apply_batch(
        self,
        envelope: SyncEnvelope,
        *,
        sender_node_id: str,
        strategy: SyncConflictStrategy = SyncConflictStrategy.PRESERVE_FOR_REVIEW,
        now: Optional[datetime] = None,
    ) -> SyncAcknowledgement:
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

        with self._lock:
            # Idempotent ACK on already processed batch_id (unless EmergencyStop blocks or replay guard)
            ok_batch, code, reason = self.validator.validate_incoming_batch(
                envelope,
                sender_node_id=sender_node_id,
                hub_id=self.hub_id,
                target_worker_node_id=self.worker_node_id,
                boundary=self.security_boundary,
                registry=self.registry,
                policy_engine=self.policy_engine,
                config=self.config,
                seen_batch_ids=self._seen_batch_ids,
                now=cur,
            )
            if not ok_batch:
                self.audit.append_event(
                    hub_id=self.hub_id,
                    node_id=self.worker_node_id,
                    operation_id=envelope.batch_id,
                    event_type="sync.batch_rejected",
                    decision="DENY",
                    reason_code=code,
                    details=reason,
                    correlation_id=envelope.correlation_id,
                )
                raise SyncSecurityError(f"[{code}] {reason}")

            self._seen_batch_ids.add(envelope.batch_id)

            # Consume Gate 5 approval token on WorkerSecurityBoundary so token replay fails closed
            op_req = RemoteOperationRequest(
                operation_id=envelope.batch_id,
                operation_type=f"sync_batch:{envelope.category.value}",
                worker_node_id=self.worker_node_id,
                capability=f"sync.{envelope.category.value.lower()}",
                resource=f"sync:{envelope.category.value}",
                arguments=envelope.batch_arguments_summary(),
                created_at_utc=envelope.created_at_utc,
                expires_at_utc=envelope.expires_at_utc,
                correlation_id=envelope.correlation_id,
            )
            ok_gate5, g5_code, g5_reason = self.security_boundary.authorize_incoming_operation(
                op_req,
                envelope.approval_token,
                sender_node_id=sender_node_id,
                now=cur,
            )
            if not ok_gate5:
                self.audit.append_event(
                    hub_id=self.hub_id,
                    node_id=self.worker_node_id,
                    operation_id=envelope.batch_id,
                    event_type="sync.gate5_rejected",
                    decision="DENY",
                    reason_code=g5_code,
                    details=g5_reason,
                    correlation_id=envelope.correlation_id,
                )
                raise SyncSecurityError(f"[{g5_code}] {g5_reason}")

            applied_ids: List[str] = []
            duplicate_ids: List[str] = []
            rejected_ids: List[str] = []
            conflict_ids: List[str] = []
            highest_seq = int(envelope.from_cursor_seq)

            for rec in envelope.records:
                # Re-verify EmergencyStop before each record application!
                if self.security_boundary.emergency_stop_state != "CLEAR":
                    self.repository.update_cursor(
                        peer_device_id=self.hub_id,
                        category=envelope.category,
                        sync_state=SyncState.BLOCKED_EMERGENCY_STOP,
                        last_error="EmergencyStop halted sync batch mid-application",
                        role="WORKER",
                    )
                    raise SyncSecurityError("EmergencyStop activated mid-batch; halting sync application cleanly.")

                ok_pol, p_code, _p_reason = self.policy_engine.evaluate_policy(
                    device_id=self.worker_node_id,
                    category=envelope.category,
                    record=rec,
                )
                ok_priv, priv_code = self.validator.validate_record_privacy_and_eligibility(rec)
                if not ok_pol or not ok_priv:
                    rejected_ids.append(rec.record_id)
                    self.audit.append_event(
                        hub_id=self.hub_id,
                        node_id=self.worker_node_id,
                        operation_id=rec.record_id,
                        event_type="sync.record_rejected",
                        decision="DENY",
                        reason_code=priv_code if not ok_priv else p_code,
                        details=f"batch={envelope.batch_id}",
                        correlation_id=envelope.correlation_id,
                    )
                    continue

                existing = self.repository.get_record(rec.record_id, role="WORKER")
                local_rec = existing[0] if existing else None
                local_dirty = existing[1] if existing else False
                hub_rec_seq = int(rec.change_seq)
                dec = self.conflict_resolver.evaluate(
                    local_record=local_rec,
                    incoming=rec,
                    local_dirty=local_dirty,
                    strategy=strategy,
                )
                if dec.action in (ConflictAction.APPLY_INSERT, ConflictAction.APPLY_UPDATE) and dec.winner_record is not None:
                    self.repository.upsert_record(dec.winner_record, role="WORKER", local_dirty=False)
                    applied_ids.append(rec.record_id)
                    highest_seq = max(highest_seq, min(hub_rec_seq, int(envelope.to_cursor_seq)))
                    if dec.conflict is not None:
                        self.repository.save_conflict(dec.conflict, role="WORKER")
                elif dec.action == ConflictAction.DUPLICATE_NOOP:
                    duplicate_ids.append(rec.record_id)
                    highest_seq = max(highest_seq, min(hub_rec_seq, int(envelope.to_cursor_seq)))
                elif dec.action == ConflictAction.REJECT_STALE:
                    rejected_ids.append(rec.record_id)
                elif dec.conflict is not None:
                    self.repository.save_conflict(dec.conflict, role="WORKER")
                    conflict_ids.append(dec.conflict.conflict_id)
                    self.audit.append_event(
                        hub_id=self.hub_id,
                        node_id=self.worker_node_id,
                        operation_id=rec.record_id,
                        event_type="sync.conflict_detected",
                        decision="DENY",
                        reason_code="SYNC_CONFLICT_PRESERVED",
                        details=dec.reason,
                        correlation_id=envelope.correlation_id,
                    )

            ack = SyncAcknowledgement(
                ack_id=f"sack_{uuid.uuid4().hex[:12]}",
                batch_id=envelope.batch_id,
                hub_id=self.hub_id,
                peer_device_id=self.worker_node_id,
                cursor_seq=max(highest_seq, int(envelope.to_cursor_seq)) if not rejected_ids and not conflict_ids else highest_seq,
                applied_record_ids=tuple(applied_ids),
                duplicate_record_ids=tuple(duplicate_ids),
                rejected_record_ids=tuple(rejected_ids),
                conflict_ids=tuple(conflict_ids),
            )
            self.repository.record_acknowledgement(ack, role="WORKER")
            self.repository.update_cursor(
                peer_device_id=self.hub_id,
                category=envelope.category,
                last_acked_seq=ack.cursor_seq,
                last_batch_id=envelope.batch_id,
                sync_state=SyncState.CONFLICTED if conflict_ids else SyncState.ACKED,
                retry_count=0,
                role="WORKER",
            )
            self.audit.append_event(
                hub_id=self.hub_id,
                node_id=self.worker_node_id,
                operation_id=envelope.batch_id,
                event_type="sync.batch_acknowledged",
                decision="ALLOW",
                reason_code=f"APPLIED_{len(applied_ids)}",
                details=f"applied={len(applied_ids)} dup={len(duplicate_ids)} rej={len(rejected_ids)} conf={len(conflict_ids)}",
                correlation_id=envelope.correlation_id,
            )
            return ack


def make_sync_protocol_handler(
    applier: WorkerSyncApplier,
) -> Callable[[Any, ProtocolEnvelope], Optional[ProtocolEnvelope]]:
    """Build MtlsTransportServer/client handler bridging JARVIS-DIST/1.0 sync frames cleanly."""

    def _handler(channel: Any, env: ProtocolEnvelope) -> Optional[ProtocolEnvelope]:
        if env.message_type == MessageType.SYNC_BATCH:
            try:
                batch = SyncEnvelope.from_wire_dict(env.payload)
                ack = applier.apply_batch(batch, sender_node_id=env.sender_node_id)
                return ProtocolEnvelope.create(
                    message_type=MessageType.SYNC_ACK,
                    sender_node_id=applier.worker_node_id,
                    recipient_node_id=env.sender_node_id,
                    sequence_no=env.sequence_no,
                    correlation_id=env.correlation_id,
                    payload=ack.to_wire_dict(),
                )
            except Exception as exc:
                safe_msg = redact_text(str(exc) or exc.__class__.__name__)[:220]
                return ProtocolEnvelope.create(
                    message_type=MessageType.ERROR_NOTICE,
                    sender_node_id=applier.worker_node_id,
                    recipient_node_id=env.sender_node_id,
                    sequence_no=env.sequence_no,
                    correlation_id=env.correlation_id,
                    payload={"error_code": "SYNC_REJECTED", "message": safe_msg},
                )
        if env.message_type == MessageType.SYNC_STATUS_QUERY:
            cat = SyncRecordCategory(str(env.payload["category"]))
            cur = applier.repository.get_cursor(applier.hub_id, cat, role="WORKER")
            confs = applier.repository.list_conflicts(status=SyncConflictStatus.PENDING_USER_REVIEW, role="WORKER")
            return ProtocolEnvelope.create(
                message_type=MessageType.SYNC_STATUS_RESPONSE,
                sender_node_id=applier.worker_node_id,
                recipient_node_id=env.sender_node_id,
                sequence_no=env.sequence_no,
                correlation_id=env.correlation_id,
                payload={
                    "worker_node_id": applier.worker_node_id,
                    "category": cat.value,
                    "last_acked_seq": cur.last_acked_seq,
                    "sync_state": cur.sync_state.value,
                    "pending_conflicts": len(confs),
                    "emergency_stop_state": applier.security_boundary.emergency_stop_state,
                },
            )
        return None

    return _handler


class HubSyncEngine:
    """Authoritative Hub incremental selective synchronization orchestrator (Gate 7)."""

    def __init__(
        self,
        *,
        hub_id: str,
        config: SyncConfig,
        registry: DeviceRegistry,
        hub_auth: HubDistributedAuthorizationService,
        policy_engine: SyncPolicyEngine,
        repository: DistributedSyncRepository,
        audit_repo: DistributedAuditRepository,
        send_batch_fn: Optional[Callable[[str, SyncEnvelope], SyncAcknowledgement]] = None,
        conflict_resolver: Optional[SyncConflictResolver] = None,
        validator: Optional[SyncSecurityValidator] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        config.validate()
        self.hub_id = hub_id
        self.config = config
        self.registry = registry
        self.hub_auth = hub_auth
        self.policy_engine = policy_engine
        self.repository = repository
        self.audit = audit_repo
        self._send_batch_fn = send_batch_fn
        self.conflict_resolver = conflict_resolver or SyncConflictResolver()
        self.validator = validator or SyncSecurityValidator()
        self._sleep = sleep_fn
        self._lock = threading.RLock()
        self.repository.recover_on_startup(role="HUB")

    def publish_record(self, record: SyncRecord) -> SyncRecord:
        """Validate privacy & eligibility, then assign monotonic change_seq on Hub repository."""
        ok_priv, priv_code = self.validator.validate_record_privacy_and_eligibility(record)
        if not ok_priv:
            self.audit.append_event(
                hub_id=self.hub_id,
                operation_id=record.record_id,
                event_type="sync.publish_blocked",
                decision="DENY",
                reason_code=priv_code,
                details=f"category={record.category.value}",
            )
            raise SyncPrivacyViolationError(f"Record '{record.record_id}' blocked by Gate 7 privacy policy ({priv_code}).")
        return self.repository.upsert_record(record, role="HUB", local_dirty=False)

    def publish_memory_record(
        self,
        memory_record: MemoryRecord,
        *,
        consent_granted: bool,
        local_only: bool = False,
        base_version: int = 0,
    ) -> SyncRecord:
        rec = self.validator.memory_to_sync_record(
            memory_record,
            source_device_id=self.hub_id,
            consent_granted=consent_granted,
            local_only=local_only,
            base_version=base_version,
        )
        return self.publish_record(rec)

    def sync_device_category(
        self,
        target_device_id: str,
        category: SyncRecordCategory,
        *,
        interactive_confirmed: bool = False,
        t11_approval_token: Optional[str] = None,
        strategy: SyncConflictStrategy = SyncConflictStrategy.PRESERVE_FOR_REVIEW,
    ) -> SyncResult:
        if not self.config.enabled:
            raise SyncDisabledError("Distributed synchronization is disabled by configuration.")

        if self.config.allowed_workers and target_device_id not in self.config.allowed_workers:
            raise SyncPolicyDeniedError(f"Worker '{target_device_id}' not in SyncConfig.allowed_workers.")
        if self.config.allowed_categories and category not in self.config.allowed_categories:
            raise SyncPolicyDeniedError(f"Category '{category.value}' not in SyncConfig.allowed_categories.")

        # EmergencyStop check before sync
        stop_snap = self.hub_auth.get_emergency_stop_snapshot()
        if stop_snap["state"] == "STOPPED" or self.hub_auth._is_local_emergency_stopped():
            self.repository.update_cursor(
                peer_device_id=target_device_id,
                category=category,
                sync_state=SyncState.BLOCKED_EMERGENCY_STOP,
                last_error="EmergencyStop active on Hub",
                role="HUB",
            )
            raise SyncSecurityError("EmergencyStop active on Hub; synchronization blocked.")

        ok_reg, reg_reason = self.registry.verify_registration(target_device_id, require_trusted=True)
        if not ok_reg:
            raise SyncSecurityError(f"Target device '{target_device_id}' is untrusted or revoked: {reg_reason}")

        ok_pol, pol_code, pol_reason = self.policy_engine.evaluate_policy(
            device_id=target_device_id,
            category=category,
        )
        if not ok_pol:
            self.audit.append_event(
                hub_id=self.hub_id,
                node_id=target_device_id,
                event_type="sync.policy_denied",
                decision="DENY",
                reason_code=pol_code,
                details=pol_reason,
            )
            raise SyncPolicyDeniedError(f"[{pol_code}] {pol_reason}")

        pol = self.policy_engine.get_policy(target_device_id)
        cursor = self.repository.get_cursor(target_device_id, category, role="HUB")
        candidates = self.repository.list_changed_since(
            category,
            after_seq=cursor.last_acked_seq,
            limit=self.config.max_batch_size,
            role="HUB",
        )
        eligible_batch: List[SyncRecord] = []
        skipped_seq = cursor.last_acked_seq
        for rec in candidates:
            ok_r, _rc, _rr = self.policy_engine.evaluate_policy(
                device_id=target_device_id,
                category=category,
                record=rec,
            )
            ok_p, _pc = self.validator.validate_record_privacy_and_eligibility(rec)
            if ok_r and ok_p:
                eligible_batch.append(rec)
            else:
                skipped_seq = max(skipped_seq, int(rec.change_seq))

        if not eligible_batch:
            if skipped_seq > cursor.last_acked_seq:
                cursor = self.repository.update_cursor(
                    peer_device_id=target_device_id,
                    category=category,
                    last_acked_seq=skipped_seq,
                    sync_state=SyncState.ACKED,
                    role="HUB",
                )
            return SyncResult(
                success=True,
                batch_id="noop",
                peer_device_id=target_device_id,
                category=category,
                sent_count=0,
                new_cursor_seq=cursor.last_acked_seq,
            )

        batch_id = f"sbatch_{uuid.uuid4().hex[:14]}"
        to_seq = max(skipped_seq, max(int(r.change_seq) for r in eligible_batch))
        envelope = SyncEnvelope(
            batch_id=batch_id,
            hub_id=self.hub_id,
            target_device_id=target_device_id,
            source_device_id=self.hub_id,
            category=category,
            from_cursor_seq=cursor.last_acked_seq,
            to_cursor_seq=to_seq,
            records=eligible_batch,
            policy_version=pol.policy_version,
        )

        # Bind batch metadata into Gate 5 DistributedApprovalToken
        op_req = RemoteOperationRequest(
            operation_id=batch_id,
            operation_type=f"sync_batch:{category.value}",
            worker_node_id=target_device_id,
            capability=f"sync.{category.value.lower()}",
            resource=f"sync:{category.value}",
            arguments=envelope.batch_arguments_summary(),
            created_at_utc=envelope.created_at_utc,
            expires_at_utc=envelope.expires_at_utc,
            correlation_id=envelope.correlation_id,
        )
        auth_res = self.hub_auth.evaluate_operation(
            op_req,
            interactive_confirmed=interactive_confirmed,
            t11_approval_token=t11_approval_token,
            token_ttl_seconds=90.0,
        )
        if not auth_res.allowed or auth_res.token is None:
            raise SyncSecurityError(f"Gate 5 rejected synchronization batch: [{auth_res.reason_code}] {auth_res.reason}")
        envelope.approval_token = auth_res.token

        if self._send_batch_fn is None:
            raise SyncSecurityError("Synchronization transport dispatcher not configured on Hub.")

        self.repository.update_cursor(
            peer_device_id=target_device_id,
            category=category,
            last_batch_id=batch_id,
            sync_state=SyncState.SYNCING,
            role="HUB",
        )

        ack: Optional[SyncAcknowledgement] = None
        last_exc: Optional[Exception] = None
        attempts = 0
        max_attempts = 1 + int(self.config.max_retries)

        for attempt in range(1, max_attempts + 1):
            attempts = attempt
            if self.hub_auth._is_stopped():
                self.repository.update_cursor(
                    peer_device_id=target_device_id,
                    category=category,
                    sync_state=SyncState.BLOCKED_EMERGENCY_STOP,
                    last_error="EmergencyStop triggered before retry",
                    role="HUB",
                )
                raise SyncSecurityError("EmergencyStop blocked synchronization retry.")

            try:
                ack = self._send_batch_fn(target_device_id, envelope)
                break
            except (TransportTimeoutError, TransportDisconnectedError, TimeoutError, ConnectionError, OSError) as exc:
                last_exc = exc
                self.repository.update_cursor(
                    peer_device_id=target_device_id,
                    category=category,
                    sync_state=SyncState.INTERRUPTED,
                    retry_count=attempt,
                    last_error=str(exc),
                    role="HUB",
                )
                self.repository.append_history(
                    batch_id=batch_id,
                    peer_device_id=target_device_id,
                    operation="SYNC_RETRY",
                    status="INTERRUPTED",
                    details=f"attempt={attempt}/{max_attempts} err={exc}",
                    role="HUB",
                )
                if attempt < max_attempts:
                    delay = self.config.backoff_base_seconds * (2 ** (attempt - 1)) * (0.85 + 0.3 * random.random())
                    self._sleep(delay)

        if ack is None:
            self.repository.update_cursor(
                peer_device_id=target_device_id,
                category=category,
                sync_state=SyncState.FAILED,
                retry_count=attempts,
                last_error=str(last_exc or "Synchronization batch delivery failed"),
                role="HUB",
            )
            return SyncResult(
                success=False,
                batch_id=batch_id,
                peer_device_id=target_device_id,
                category=category,
                sent_count=len(eligible_batch),
                new_cursor_seq=cursor.last_acked_seq,
                error_code="SYNC_DELIVERY_FAILED",
                error_message=redact_text(str(last_exc or "Delivery failed")),
                attempts=attempts,
            )

        self.repository.record_acknowledgement(ack, role="HUB")
        new_cursor = self.repository.update_cursor(
            peer_device_id=target_device_id,
            category=category,
            last_acked_seq=ack.cursor_seq,
            last_batch_id=batch_id,
            sync_state=SyncState.CONFLICTED if ack.conflict_ids else SyncState.ACKED,
            retry_count=0,
            role="HUB",
        )
        try:
            self.hub_auth.consume_token(auth_res.token, op_req)
        except Exception:
            pass
        self.repository.append_history(
            batch_id=batch_id,
            peer_device_id=target_device_id,
            operation="SYNC_BATCH",
            status="ACKED",
            details=f"applied={len(ack.applied_record_ids)} conf={len(ack.conflict_ids)}",
            role="HUB",
        )
        self.audit.append_event(
            hub_id=self.hub_id,
            node_id=target_device_id,
            operation_id=batch_id,
            event_type="sync.hub_completed",
            decision="ALLOW",
            reason_code=f"CURSOR_{new_cursor.last_acked_seq}",
            details=f"cat={category.value} applied={len(ack.applied_record_ids)} conf={len(ack.conflict_ids)}",
            correlation_id=envelope.correlation_id,
        )
        return SyncResult(
            success=True,
            batch_id=batch_id,
            peer_device_id=target_device_id,
            category=category,
            sent_count=len(eligible_batch),
            applied_count=len(ack.applied_record_ids),
            duplicate_count=len(ack.duplicate_record_ids),
            rejected_count=len(ack.rejected_record_ids),
            conflict_count=len(ack.conflict_ids),
            new_cursor_seq=new_cursor.last_acked_seq,
            attempts=attempts,
        )

    def get_device_sync_status(self, device_id: str) -> SyncDeviceStatus:
        dev = self.registry.get_device(device_id)
        pol = self.policy_engine.get_policy(device_id)
        cursors = {
            c.value: self.repository.get_cursor(device_id, c, role="HUB").last_acked_seq
            for c in SyncRecordCategory
        }
        confs = self.repository.list_conflicts(status=SyncConflictStatus.PENDING_USER_REVIEW, role="HUB")
        stop_snap = self.hub_auth.get_emergency_stop_snapshot()
        return SyncDeviceStatus(
            device_id=device_id,
            display_name=dev.display_name if dev else "unknown",
            trust_state=dev.trust_state.value if dev else "UNKNOWN",
            sync_enabled=pol.enabled and not pol.revoked and self.config.enabled,
            policy_version=pol.policy_version,
            allowed_categories=tuple(c.value for c in pol.allowed_categories),
            cursors=cursors,
            pending_conflicts=len(confs),
            emergency_stop_state=str(stop_snap.get("state", "UNKNOWN")),
            revoked=pol.revoked,
        )
