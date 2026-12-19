"""Secure Gate 8 dispatcher connecting validated Hub schedules to Gate 5 auth & Gate 6 execution."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Tuple

from jarvis.distributed.exceptions import TransportDisconnectedError, TransportTimeoutError
from jarvis.distributed.execution.hub_coordinator import DistributedTaskCoordinator
from jarvis.distributed.execution.models import (
    RemoteExecutionReceipt,
    RemoteTaskRequest,
    RemoteTaskState,
    generate_remote_task_id,
)
from jarvis.distributed.identity.models import utc_now_iso
from jarvis.distributed.scheduling.schedule_audit import DistributedScheduleAudit
from jarvis.distributed.scheduling.schedule_models import (
    DistributedDispatchAttempt,
    DistributedOccurrenceStatus,
    DistributedSchedule,
    DistributedScheduleStateMachine,
    DistributedScheduleStatus,
    DistributedScheduledOccurrence,
    ScheduleCancelAckMessage,
    ScheduleCancelMessage,
    ScheduleDispatchRequest,
    ScheduleReceiptMessage,
    TERMINAL_DISTRIBUTED_OCCURRENCE_STATUSES,
)
from jarvis.distributed.scheduling.schedule_policy import DistributedSchedulePolicy
from jarvis.distributed.scheduling.schedule_repository import DistributedScheduleRepository
from jarvis.security.models import SecurityDecisionType
from jarvis.security.secret_detection import redact_text


@dataclass
class DistributedDispatchResult:
    """Typed outcome of attempting to dispatch one claimed distributed occurrence."""

    success: bool
    occurrence_status: DistributedOccurrenceStatus
    schedule_id: str
    occurrence_id: str
    remote_task_id: Optional[str] = None
    approval_required: bool = False
    error_code: str = ""
    error_message: str = ""
    receipt: Optional[RemoteExecutionReceipt] = None


class DistributedScheduleDispatcher:
    """Executes the strict 12-step Gate 8 authorization + idempotent remote dispatch pipeline."""

    def __init__(
        self,
        *,
        hub_id: str,
        repository: DistributedScheduleRepository,
        policy: DistributedSchedulePolicy,
        task_coordinator: DistributedTaskCoordinator,
        audit: DistributedScheduleAudit,
        state_machine: Optional[DistributedScheduleStateMachine] = None,
        send_dispatch_fn: Optional[Callable[[str, ScheduleDispatchRequest], ScheduleReceiptMessage]] = None,
        send_cancel_fn: Optional[Callable[[str, ScheduleCancelMessage], ScheduleCancelAckMessage]] = None,
    ) -> None:
        self.hub_id = hub_id
        self.repository = repository
        self.policy = policy
        self.task_coordinator = task_coordinator
        self.audit = audit
        self.state_machine = state_machine or DistributedScheduleStateMachine()
        self._send_dispatch_fn = send_dispatch_fn
        self._send_cancel_fn = send_cancel_fn

    def _fail_occurrence(
        self,
        occ: DistributedScheduledOccurrence,
        *,
        target_status: DistributedOccurrenceStatus = DistributedOccurrenceStatus.FAILED,
        error_code: str,
        error_message: str,
        event_type: str = "dist_sched.dispatch_rejected",
    ) -> DistributedDispatchResult:
        clean_err = redact_text(str(error_message or error_code))[:240]
        if occ.status not in TERMINAL_DISTRIBUTED_OCCURRENCE_STATUSES:
            occ.status = self.state_machine.transition_occurrence(
                occ.status, target_status, occurrence_id=occ.occurrence_id
            )
            occ.completed_at_utc = time.time()
            occ.error_code = error_code
            occ.error_message = clean_err
            occ.outcome_summary = clean_err
            occ.needs_reconciliation = False
            self.repository.save_occurrence(occ)
        self.audit.record(
            schedule_id=occ.schedule_id,
            occurrence_id=occ.occurrence_id,
            worker_node_id=occ.target_worker_id,
            event_type=event_type,
            decision="DENY" if error_code != "EMERGENCY_STOP_ACTIVE" else "EMERGENCY_STOP",
            reason_code=error_code,
            details=clean_err,
        )
        return DistributedDispatchResult(
            success=False,
            occurrence_status=occ.status,
            schedule_id=occ.schedule_id,
            occurrence_id=occ.occurrence_id,
            remote_task_id=occ.remote_task_id,
            approval_required=(error_code == "EXPLICIT_HUB_APPROVAL_REQUIRED"),
            error_code=error_code,
            error_message=clean_err,
        )

    def apply_receipt(
        self,
        occ: DistributedScheduledOccurrence,
        receipt: RemoteExecutionReceipt,
    ) -> DistributedDispatchResult:
        """Idempotently map a verified worker RemoteExecutionReceipt onto occurrence & Hub Gate 6 repo."""
        if occ.status in TERMINAL_DISTRIBUTED_OCCURRENCE_STATUSES:
            return DistributedDispatchResult(
                success=(occ.status == DistributedOccurrenceStatus.COMPLETED),
                occurrence_status=occ.status,
                schedule_id=occ.schedule_id,
                occurrence_id=occ.occurrence_id,
                remote_task_id=occ.remote_task_id,
                error_code=occ.error_code,
                error_message=occ.error_message,
                receipt=receipt,
            )

        if occ.status == DistributedOccurrenceStatus.DISPATCH_PENDING:
            occ.status = self.state_machine.transition_occurrence(
                occ.status, DistributedOccurrenceStatus.RECEIPT_RECEIVED, occurrence_id=occ.occurrence_id
            )
            occ.receipt_received_at_utc = time.time()

        final_map = {
            RemoteTaskState.COMPLETED: DistributedOccurrenceStatus.COMPLETED,
            RemoteTaskState.FAILED: DistributedOccurrenceStatus.FAILED,
            RemoteTaskState.REJECTED: DistributedOccurrenceStatus.FAILED,
            RemoteTaskState.TIMED_OUT: DistributedOccurrenceStatus.FAILED,
            RemoteTaskState.CANCELLED: DistributedOccurrenceStatus.CANCELLED,
            RemoteTaskState.UNKNOWN_OUTCOME: DistributedOccurrenceStatus.UNKNOWN_OUTCOME,
            RemoteTaskState.RUNNING: DistributedOccurrenceStatus.RUNNING,
            RemoteTaskState.QUEUED: DistributedOccurrenceStatus.RUNNING,
        }
        mapped = final_map.get(receipt.final_state, DistributedOccurrenceStatus.FAILED)
        occ.status = self.state_machine.transition_occurrence(
            occ.status, mapped, occurrence_id=occ.occurrence_id
        )
        occ.remote_task_id = receipt.task_id
        occ.error_code = receipt.error_code or ""
        occ.error_message = redact_text(receipt.error_message or "")[:240]
        occ.needs_reconciliation = (mapped == DistributedOccurrenceStatus.UNKNOWN_OUTCOME)
        if mapped in TERMINAL_DISTRIBUTED_OCCURRENCE_STATUSES:
            occ.completed_at_utc = time.time()
        if mapped == DistributedOccurrenceStatus.COMPLETED:
            occ.outcome_summary = "Remote worker completed scheduled capability cleanly."
        else:
            occ.outcome_summary = occ.error_message or mapped.value

        self.repository.save_occurrence(occ)
        self.audit.record(
            schedule_id=occ.schedule_id,
            occurrence_id=occ.occurrence_id,
            worker_node_id=occ.target_worker_id,
            event_type=f"dist_sched.outcome_{mapped.value.lower()}",
            decision="ALLOW" if mapped == DistributedOccurrenceStatus.COMPLETED else "DENY",
            reason_code=occ.error_code or mapped.value,
            details=f"remote_task={receipt.task_id} worker_state={receipt.final_state.value}",
        )
        return DistributedDispatchResult(
            success=(mapped == DistributedOccurrenceStatus.COMPLETED),
            occurrence_status=occ.status,
            schedule_id=occ.schedule_id,
            occurrence_id=occ.occurrence_id,
            remote_task_id=receipt.task_id,
            error_code=occ.error_code,
            error_message=occ.error_message,
            receipt=receipt,
        )

    def dispatch_occurrence(
        self,
        schedule: DistributedSchedule,
        occ: DistributedScheduledOccurrence,
        *,
        now_utc: Optional[datetime] = None,
        approval_context: Optional[Dict[str, Any]] = None,
    ) -> DistributedDispatchResult:
        """Run the strict 12-step Gate 8 authorization, binding, persistence, and dispatch flow."""
        cur = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)

        # Already completed / terminal / in-flight duplicate check
        if occ.status in TERMINAL_DISTRIBUTED_OCCURRENCE_STATUSES:
            return DistributedDispatchResult(
                success=(occ.status == DistributedOccurrenceStatus.COMPLETED),
                occurrence_status=occ.status,
                schedule_id=occ.schedule_id,
                occurrence_id=occ.occurrence_id,
                remote_task_id=occ.remote_task_id,
                error_code="DUPLICATE_OCCURRENCE_TERMINAL",
                error_message="Occurrence already in terminal state; refusing duplicate execution.",
            )
        if occ.status in (
            DistributedOccurrenceStatus.DISPATCH_PENDING,
            DistributedOccurrenceStatus.RECEIPT_RECEIVED,
            DistributedOccurrenceStatus.RUNNING,
        ):
            return DistributedDispatchResult(
                success=False,
                occurrence_status=occ.status,
                schedule_id=occ.schedule_id,
                occurrence_id=occ.occurrence_id,
                remote_task_id=occ.remote_task_id,
                error_code="DISPATCH_ALREADY_IN_FLIGHT",
                error_message="Occurrence already dispatched or awaiting reconciliation.",
            )

        # Re-read freshest persisted schedule state right before authorization & dispatch
        fresh = self.repository.get_schedule(schedule.schedule_id)
        if fresh is None:
            return self._fail_occurrence(
                occ, error_code="SCHEDULE_MISSING", error_message="Schedule no longer exists on Hub."
            )
        schedule = fresh

        # Steps 1-6: Schedule status, EmergencyStop, worker trust, capability, expiry, arguments digest
        ok_pol, code, reason = self.policy.validate_dispatch(schedule, now_utc=cur)
        if not ok_pol:
            target = DistributedOccurrenceStatus.EXPIRED if code == "SCHEDULE_EXPIRED" else (
                DistributedOccurrenceStatus.CANCELLED if code == "SCHEDULE_CANCELLED" else DistributedOccurrenceStatus.FAILED
            )
            return self._fail_occurrence(occ, target_status=target, error_code=code, error_message=reason)

        # Recompute canonical task request & verify argument integrity matches occurrence
        timeout_s = min(
            float(self.policy.config.default_dispatch_timeout_seconds),
            float(self.task_coordinator.config.max_timeout_seconds),
        )
        remote_task_id = occ.remote_task_id or generate_remote_task_id()
        if occ.operation_id:
            operation_id = occ.operation_id
        elif schedule.schedule_type.value == "ONE_TIME" and occ.attempt_count == 0:
            operation_id = schedule.task_id
        else:
            operation_id = f"dsop_{occ.occurrence_id}"
        req = RemoteTaskRequest(
            task_id=remote_task_id,
            correlation_id=f"dscorr_{occ.occurrence_id}",
            hub_id=self.hub_id,
            worker_node_id=schedule.target_worker_id,
            capability_id=schedule.capability_id.strip().lower(),
            capability_version=schedule.capability_version,
            operation_id=operation_id,
            resource=schedule.resource,
            arguments=dict(schedule.arguments or {}),
            requested_timeout_seconds=timeout_s,
            idempotency_key=occ.idempotency_key,
        )
        req.validate_structure(max_input_bytes=self.task_coordinator.config.max_input_bytes)
        if req.args_digest != occ.args_digest or req.args_digest != schedule.args_digest:
            return self._fail_occurrence(
                occ,
                error_code="ARGUMENT_DIGEST_MISMATCH",
                error_message="Dispatch aborted: schedule argument digest tampered or inconsistent.",
            )

        # Steps 7-9: Re-evaluate Gate 5 + T11 authorization AT DISPATCH TIME & bind single-use token
        # A scheduled time or AI flag NEVER counts as approval!
        ap = approval_context or {}
        interactive_confirmed = bool(ap.get("interactive_confirmed", False))
        t11_approval_token = ap.get("t11_approval_token")
        # For AI-requested schedules or schedules flagged requires_approval, require explicit Hub owner approval
        is_explicit_approved = bool(interactive_confirmed and t11_approval_token)
        if (schedule.requires_approval or schedule.requested_by_ai) and not is_explicit_approved:
            if schedule.requested_by_ai or schedule.requires_approval:
                return self._fail_occurrence(
                    occ,
                    error_code="EXPLICIT_HUB_APPROVAL_REQUIRED",
                    error_message=(
                        "Scheduled execution requires explicit fresh Hub owner confirmation & bound approval token."
                    ),
                )

        op_req = req.to_remote_operation_request(
            declared_risk=schedule.declared_risk,
            requested_by=schedule.requested_by,
            requested_by_ai=schedule.requested_by_ai,
            is_voice=False,
            session_id=str(ap.get("session_id", "default")),
        )
        auth_res = self.policy.hub_auth.evaluate_operation(
            op_req,
            interactive_confirmed=interactive_confirmed,
            t11_approval_token=t11_approval_token,
            token_ttl_seconds=max(30.0, timeout_s + 20.0),
        )
        if not auth_res.allowed or auth_res.token is None:
            return self._fail_occurrence(
                occ,
                error_code=auth_res.reason_code,
                error_message=auth_res.reason,
                event_type="dist_sched.auth_denied",
            )
        req.approval_token = auth_res.token

        # Persist Gate 6 Hub task tracking + DISPATCH_PENDING + dispatch attempt BEFORE sending frame!
        if self.task_coordinator.repository.get_task(req.task_id) is None:
            self.task_coordinator.repository.create_task(
                request=req,
                role="HUB",
                initial_state=RemoteTaskState.CREATED,
                supports_cancellation=True,
                is_idempotent=bool(schedule.metadata.get("is_idempotent", True)),
                has_external_effects=bool(schedule.metadata.get("has_external_effects", False)),
            )
            self.task_coordinator.repository.transition_task(req.task_id, RemoteTaskState.VALIDATING)
            self.task_coordinator.repository.transition_task(req.task_id, RemoteTaskState.AUTHORIZED)
            self.task_coordinator.repository.transition_task(req.task_id, RemoteTaskState.QUEUED)
            self.task_coordinator.repository.transition_task(
                req.task_id, RemoteTaskState.RUNNING, started_at=utc_now_iso()
            )

        occ.attempt_count += 1
        occ.remote_task_id = req.task_id
        occ.operation_id = req.operation_id
        occ.approval_token_id = auth_res.token.token_id
        occ.dispatched_at_utc = time.time()
        occ.status = self.state_machine.transition_occurrence(
            occ.status, DistributedOccurrenceStatus.DISPATCH_PENDING, occurrence_id=occ.occurrence_id
        )
        self.repository.save_occurrence(occ)

        attempt = DistributedDispatchAttempt(
            occurrence_id=occ.occurrence_id,
            schedule_id=schedule.schedule_id,
            attempt_no=occ.attempt_count,
            remote_task_id=req.task_id,
            target_worker_id=schedule.target_worker_id,
            idempotency_key=occ.idempotency_key,
            status="DISPATCH_PENDING",
        )
        self.repository.record_dispatch_attempt(attempt)

        # Re-check cancellation & EmergencyStop immediately before socket write
        fresh_before_send = self.repository.get_schedule(schedule.schedule_id)
        if fresh_before_send is not None and fresh_before_send.status == DistributedScheduleStatus.CANCELLED:
            attempt.status = "CANCELLED"
            attempt.finished_at_utc = utc_now_iso()
            self.repository.record_dispatch_attempt(attempt)
            return self._fail_occurrence(
                occ,
                target_status=DistributedOccurrenceStatus.CANCELLED,
                error_code="SCHEDULE_CANCELLED",
                error_message="Schedule cancelled before wire send.",
            )

        # Step 10: Dispatch using explicit Gate 8 SCHEDULE_DISPATCH or fallback Gate 6 transport
        try:
            if self._send_dispatch_fn is not None:
                s_frame = ScheduleDispatchRequest(
                    schedule_id=schedule.schedule_id,
                    occurrence_id=occ.occurrence_id,
                    hub_id=self.hub_id,
                    target_worker_id=schedule.target_worker_id,
                    schedule_version=schedule.version,
                    scheduled_for_utc=occ.scheduled_for_utc,
                    task_request=req,
                )
                msg = self._send_dispatch_fn(schedule.target_worker_id, s_frame)
                receipt = msg.receipt
            elif self.task_coordinator._send_task_fn is not None:
                receipt = self.task_coordinator._send_task_fn(schedule.target_worker_id, req)
            else:
                raise ConnectionError("No worker transport configured for distributed schedule dispatch.")
        except (TransportTimeoutError, TransportDisconnectedError, TimeoutError, ConnectionError, OSError) as exc:
            # Critical idempotency safety: timeout/disconnect is NEVER assumed to be failure!
            clean_err = redact_text(str(exc) or exc.__class__.__name__)[:220]
            occ.status = self.state_machine.transition_occurrence(
                occ.status, DistributedOccurrenceStatus.UNKNOWN_OUTCOME, occurrence_id=occ.occurrence_id
            )
            occ.error_code = "TRANSPORT_LOST_OR_TIMEOUT"
            occ.error_message = clean_err
            occ.outcome_summary = clean_err
            occ.needs_reconciliation = True
            self.repository.save_occurrence(occ)
            attempt.status = "UNKNOWN_OUTCOME"
            attempt.error_code = "TRANSPORT_LOST_OR_TIMEOUT"
            attempt.error_message = clean_err
            attempt.finished_at_utc = utc_now_iso()
            self.repository.record_dispatch_attempt(attempt)

            try:
                self.task_coordinator.repository.transition_task(
                    req.task_id,
                    RemoteTaskState.UNKNOWN_OUTCOME,
                    error_code="TRANSPORT_LOST_OR_TIMEOUT",
                    sanitized_error=clean_err,
                    needs_reconciliation=True,
                )
            except Exception:
                pass

            self.audit.record(
                schedule_id=schedule.schedule_id,
                occurrence_id=occ.occurrence_id,
                worker_node_id=schedule.target_worker_id,
                event_type="dist_sched.unknown_outcome",
                decision="DENY",
                reason_code="TRANSPORT_LOST_OR_TIMEOUT",
                details=clean_err,
            )
            return DistributedDispatchResult(
                success=False,
                occurrence_status=occ.status,
                schedule_id=schedule.schedule_id,
                occurrence_id=occ.occurrence_id,
                remote_task_id=req.task_id,
                error_code="TRANSPORT_LOST_OR_TIMEOUT",
                error_message=clean_err,
            )

        # Receipt received cleanly: finalize Gate 5 token consumption, Gate 6 Hub repo & occurrence
        if receipt.final_state == RemoteTaskState.COMPLETED:
            try:
                self.policy.hub_auth.consume_token(auth_res.token, op_req)
            except Exception:
                pass

        attempt.status = receipt.final_state.value
        attempt.error_code = receipt.error_code or ""
        attempt.error_message = redact_text(receipt.error_message or "")[:220]
        attempt.finished_at_utc = utc_now_iso()
        self.repository.record_dispatch_attempt(attempt)

        try:
            self.task_coordinator.repository.transition_task(
                req.task_id,
                receipt.final_state,
                started_at=receipt.started_at_utc,
                completed_at=receipt.completed_at_utc or utc_now_iso(),
                duration_seconds=receipt.duration_seconds,
                receipt=receipt,
                error_code=receipt.error_code,
                sanitized_error=receipt.error_message,
                needs_reconciliation=False,
            )
        except Exception:
            pass

        return self.apply_receipt(occ, receipt)
