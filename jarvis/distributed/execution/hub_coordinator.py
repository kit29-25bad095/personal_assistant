"""Hub-side DistributedTaskCoordinator managing explicit worker targeting, Gate 5 binding, mTLS dispatch & reconciliation."""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Dict, Optional

from jarvis.distributed.exceptions import (
    RemoteExecutionDisabledError,
    RemoteTaskRejectedError,
    RemoteTaskValidationError,
    TransportDisconnectedError,
    TransportTimeoutError,
)
from jarvis.distributed.execution.models import (
    RemoteExecutionConfig,
    RemoteExecutionReceipt,
    RemoteTaskCancelRequest,
    RemoteTaskRequest,
    RemoteTaskState,
    RemoteTaskStatusQuery,
    RemoteTaskStatusResponse,
    TERMINAL_REMOTE_STATES,
    generate_remote_task_id,
)
from jarvis.distributed.execution.repository import DistributedTaskRepository
from jarvis.distributed.execution.worker_executor import RemoteWorkerExecutor
from jarvis.distributed.identity.models import DeviceTrustState, is_valid_device_uuid, utc_now_iso
from jarvis.distributed.registry import DeviceRegistry
from jarvis.distributed.security.audit_repository import DistributedAuditRepository
from jarvis.distributed.security.hub_authorization import HubDistributedAuthorizationService
from jarvis.distributed.transport.protocol import MessageType, ProtocolEnvelope
from jarvis.security.models import SecurityDecisionType, UnifiedRiskLevel
from jarvis.security.secret_detection import redact_text

logger = logging.getLogger("jarvis.distributed.execution.hub")


def make_worker_protocol_handler(
    executor: RemoteWorkerExecutor,
) -> Callable[[Any, ProtocolEnvelope], Optional[ProtocolEnvelope]]:
    """Create a MtlsTransportServer-compatible message handler for worker Gate 6 frames."""

    def _handler(channel: Any, env: ProtocolEnvelope) -> Optional[ProtocolEnvelope]:
        if env.message_type == MessageType.PING:
            return ProtocolEnvelope.create(
                message_type=MessageType.PONG,
                sender_node_id=executor.worker_node_id,
                recipient_node_id=env.sender_node_id,
                sequence_no=env.sequence_no,
                correlation_id=env.correlation_id,
                payload={"echo_id": env.message_id},
            )
        if env.message_type == MessageType.TASK_SUBMIT:
            try:
                req = RemoteTaskRequest.from_wire_dict(env.payload)
                receipt = executor.execute_sync(req, sender_node_id=env.sender_node_id)
            except Exception as exc:
                clean = redact_text(str(exc) or exc.__class__.__name__)[:220]
                receipt = RemoteExecutionReceipt(
                    task_id=str(env.payload.get("task_id", "unknown")),
                    operation_id=str(env.payload.get("operation_id", "unknown")),
                    worker_node_id=executor.worker_node_id,
                    capability_id=str(env.payload.get("capability_id", "")),
                    capability_version=str(env.payload.get("capability_version", "1.0.0")),
                    final_state=RemoteTaskState.REJECTED,
                    completed_at_utc=utc_now_iso(),
                    error_code="TASK_PAYLOAD_ERROR",
                    error_message=clean,
                    correlation_id=env.correlation_id,
                )
            return ProtocolEnvelope.create(
                message_type=MessageType.TASK_RECEIPT,
                sender_node_id=executor.worker_node_id,
                recipient_node_id=env.sender_node_id,
                sequence_no=env.sequence_no,
                correlation_id=env.correlation_id,
                payload=receipt.to_wire_dict(),
            )
        if env.message_type == MessageType.TASK_CANCEL:
            c_req = RemoteTaskCancelRequest.from_wire_dict(env.payload)
            resp = executor.request_cancel(c_req, sender_node_id=env.sender_node_id)
            return ProtocolEnvelope.create(
                message_type=MessageType.TASK_STATUS_RESPONSE,
                sender_node_id=executor.worker_node_id,
                recipient_node_id=env.sender_node_id,
                sequence_no=env.sequence_no,
                correlation_id=env.correlation_id,
                payload=resp.to_wire_dict(),
            )
        if env.message_type == MessageType.TASK_STATUS_QUERY:
            q_req = RemoteTaskStatusQuery.from_wire_dict(env.payload)
            resp = executor.query_task_status(q_req, sender_node_id=env.sender_node_id)
            return ProtocolEnvelope.create(
                message_type=MessageType.TASK_STATUS_RESPONSE,
                sender_node_id=executor.worker_node_id,
                recipient_node_id=env.sender_node_id,
                sequence_no=env.sequence_no,
                correlation_id=env.correlation_id,
                payload=resp.to_wire_dict(),
            )
        return None

    return _handler


class DistributedTaskCoordinator:
    """Hub-side coordinator dispatching typed, single-target, Gate 5-authorized remote tasks."""

    def __init__(
        self,
        *,
        hub_id: str,
        config: RemoteExecutionConfig,
        registry: DeviceRegistry,
        hub_auth: HubDistributedAuthorizationService,
        repository: DistributedTaskRepository,
        audit_repo: DistributedAuditRepository,
        send_task_fn: Optional[Callable[[str, RemoteTaskRequest], RemoteExecutionReceipt]] = None,
        send_cancel_fn: Optional[Callable[[str, RemoteTaskCancelRequest], RemoteTaskStatusResponse]] = None,
        send_status_fn: Optional[Callable[[str, RemoteTaskStatusQuery], RemoteTaskStatusResponse]] = None,
    ) -> None:
        config.validate()
        self.hub_id = hub_id
        self.config = config
        self.registry = registry
        self.hub_auth = hub_auth
        self.repository = repository
        self.audit = audit_repo
        self._send_task_fn = send_task_fn
        self._send_cancel_fn = send_cancel_fn
        self._send_status_fn = send_status_fn
        self._lock = threading.RLock()

        # Reconcile/mark incomplete tasks left on Hub startup cleanly
        self.repository.recover_incomplete_on_startup(role="HUB")

    def attach_mtls_channel_provider(
        self,
        channel_provider: Callable[[str], Any],
    ) -> None:
        """Bind live Gate 3 mTLS client channel lookup for task submission, cancel & reconciliation."""

        def _send_task(worker_id: str, req: RemoteTaskRequest) -> RemoteExecutionReceipt:
            ch = channel_provider(worker_id)
            ch.send_message(MessageType.TASK_SUBMIT, req.to_wire_dict(), correlation_id=req.correlation_id)
            env = ch.receive_envelope(timeout=float(req.requested_timeout_seconds) + 5.0)
            if env.message_type != MessageType.TASK_RECEIPT:
                raise RemoteTaskValidationError(f"Expected TASK_RECEIPT, received '{env.message_type.value}'.")
            return RemoteExecutionReceipt.from_wire_dict(env.payload)

        def _send_cancel(worker_id: str, req: RemoteTaskCancelRequest) -> RemoteTaskStatusResponse:
            ch = channel_provider(worker_id)
            ch.send_message(MessageType.TASK_CANCEL, req.to_wire_dict(), correlation_id=req.correlation_id)
            env = ch.receive_envelope(timeout=5.0)
            return RemoteTaskStatusResponse.from_wire_dict(env.payload)

        def _send_status(worker_id: str, req: RemoteTaskStatusQuery) -> RemoteTaskStatusResponse:
            ch = channel_provider(worker_id)
            ch.send_message(MessageType.TASK_STATUS_QUERY, req.to_wire_dict(), correlation_id=req.correlation_id)
            env = ch.receive_envelope(timeout=5.0)
            return RemoteTaskStatusResponse.from_wire_dict(env.payload)

        self._send_task_fn = _send_task
        self._send_cancel_fn = _send_cancel
        self._send_status_fn = _send_status

    def submit_task(
        self,
        *,
        worker_node_id: str,
        capability_id: str,
        arguments: Optional[Dict[str, Any]] = None,
        capability_version: str = "1.0.0",
        resource: str = "*",
        requested_timeout_seconds: Optional[float] = None,
        idempotency_key: str = "",
        interactive_confirmed: bool = False,
        t11_approval_token: Optional[str] = None,
        declared_risk: Optional[UnifiedRiskLevel] = None,
        requested_by: str = "hub_user",
        requested_by_ai: bool = False,
        is_voice: bool = False,
        session_id: str = "default",
        is_idempotent: bool = True,
        supports_cancellation: bool = False,
        has_external_effects: bool = False,
        task_id: Optional[str] = None,
        operation_id: Optional[str] = None,
    ) -> RemoteExecutionReceipt:
        """Authorize, bind, persist, dispatch, and reconcile a single explicit-worker remote task."""
        if not self.config.enabled:
            raise RemoteExecutionDisabledError("Remote worker execution is disabled by configuration.")

        if not is_valid_device_uuid(worker_node_id):
            raise RemoteTaskValidationError(f"Explicit valid UUIDv4 worker_node_id required; got '{worker_node_id}'.")

        if not self.config.is_worker_enabled(worker_node_id):
            raise RemoteExecutionDisabledError(f"Worker '{worker_node_id}' is not enabled for remote execution.")

        clean_cap = (capability_id or "").strip().lower()
        if not self.config.is_capability_enabled(clean_cap):
            raise RemoteExecutionDisabledError(
                f"Capability '{clean_cap}' is not enabled in Hub RemoteExecutionConfig."
            )

        ok_reg, reg_reason = self.registry.verify_registration(worker_node_id, require_trusted=True)
        if not ok_reg:
            raise RemoteTaskRejectedError(f"Target worker '{worker_node_id}' untrusted or revoked: {reg_reason}")

        dev = self.registry.get_device(worker_node_id)
        assert dev is not None
        if not any(c.name == clean_cap for c in dev.capabilities):
            raise RemoteTaskRejectedError(f"Target worker '{worker_node_id}' does not declare '{clean_cap}'.")

        timeout_s = min(
            float(requested_timeout_seconds or self.config.default_timeout_seconds),
            float(self.config.max_timeout_seconds),
        )
        tid = task_id or generate_remote_task_id()
        oid = operation_id or f"rop_{tid}"
        req = RemoteTaskRequest(
            task_id=tid,
            correlation_id=f"rcorr_{tid}",
            hub_id=self.hub_id,
            worker_node_id=worker_node_id,
            capability_id=clean_cap,
            capability_version=capability_version,
            operation_id=oid,
            resource=resource,
            arguments=dict(arguments or {}),
            requested_timeout_seconds=timeout_s,
            idempotency_key=idempotency_key,
        )
        req.validate_structure(max_input_bytes=self.config.max_input_bytes)

        # Idempotency check & safety guard BEFORE dispatch
        if idempotency_key:
            prior = self.repository.lookup_idempotency(
                role="HUB",
                hub_id=self.hub_id,
                worker_node_id=worker_node_id,
                capability_id=clean_cap,
                idempotency_key=idempotency_key,
            )
            if prior is not None:
                prior_rec: RemoteExecutionReceipt = prior["receipt"]
                if not is_idempotent or prior_rec.final_state == RemoteTaskState.UNKNOWN_OUTCOME:
                    raise RemoteTaskRejectedError(
                        f"Refusing blind retry of non-idempotent/uncertain task '{prior['task_id']}'; reconcile first."
                    )
                if prior["args_digest"] != req.args_digest:
                    raise RemoteTaskValidationError("Idempotency key reused on Hub with different arguments.")
                return prior_rec

        # Obtain Hub Gate 5 authorization + signed node/operation/args-bound approval token
        op_req = req.to_remote_operation_request(
            declared_risk=declared_risk,
            requested_by=requested_by,
            requested_by_ai=requested_by_ai,
            is_voice=is_voice,
            session_id=session_id,
        )
        auth_res = self.hub_auth.evaluate_operation(
            op_req,
            interactive_confirmed=interactive_confirmed,
            t11_approval_token=t11_approval_token,
            token_ttl_seconds=max(30.0, timeout_s + 20.0),
        )
        if not auth_res.allowed or auth_res.token is None:
            self.repository.create_task(
                request=req,
                role="HUB",
                initial_state=RemoteTaskState.CREATED,
                supports_cancellation=supports_cancellation,
                is_idempotent=is_idempotent,
                has_external_effects=has_external_effects,
            )
            rec = RemoteExecutionReceipt(
                task_id=req.task_id,
                operation_id=req.operation_id,
                worker_node_id=worker_node_id,
                capability_id=clean_cap,
                capability_version=req.capability_version,
                final_state=RemoteTaskState.REJECTED,
                completed_at_utc=utc_now_iso(),
                error_code=auth_res.reason_code,
                error_message=auth_res.reason,
                correlation_id=req.correlation_id,
                audit_event_id=auth_res.audit_event_id,
                idempotency_key=req.idempotency_key,
                is_idempotent=is_idempotent,
            )
            self.repository.transition_task(
                req.task_id,
                RemoteTaskState.REJECTED,
                completed_at=rec.completed_at_utc,
                receipt=rec,
                error_code=auth_res.reason_code,
                sanitized_error=auth_res.reason,
                audit_event_id=auth_res.audit_event_id,
            )
            return rec

        req.approval_token = auth_res.token

        self.repository.create_task(
            request=req,
            role="HUB",
            initial_state=RemoteTaskState.CREATED,
            supports_cancellation=supports_cancellation,
            is_idempotent=is_idempotent,
            has_external_effects=has_external_effects,
        )
        self.repository.transition_task(req.task_id, RemoteTaskState.VALIDATING)
        self.repository.transition_task(req.task_id, RemoteTaskState.AUTHORIZED)
        self.repository.transition_task(req.task_id, RemoteTaskState.QUEUED)
        self.repository.transition_task(req.task_id, RemoteTaskState.RUNNING, started_at=utc_now_iso())

        if self._send_task_fn is None:
            rec_unavail = RemoteExecutionReceipt(
                task_id=req.task_id,
                operation_id=req.operation_id,
                worker_node_id=worker_node_id,
                capability_id=clean_cap,
                capability_version=req.capability_version,
                final_state=RemoteTaskState.FAILED,
                completed_at_utc=utc_now_iso(),
                error_code="TRANSPORT_NOT_CONFIGURED",
                error_message="No worker transport dispatcher configured on Hub coordinator.",
                correlation_id=req.correlation_id,
            )
            self.repository.transition_task(
                req.task_id,
                RemoteTaskState.FAILED,
                completed_at=rec_unavail.completed_at_utc,
                receipt=rec_unavail,
                error_code="TRANSPORT_NOT_CONFIGURED",
                sanitized_error=rec_unavail.error_message,
            )
            return rec_unavail

        try:
            receipt = self._send_task_fn(worker_node_id, req)
        except (TransportTimeoutError, TransportDisconnectedError, TimeoutError, ConnectionError, OSError) as exc:
            # Connection failure or timeout: DO NOT BLINDLY RETRY; record UNKNOWN_OUTCOME for reconciliation!
            clean_err = redact_text(str(exc) or exc.__class__.__name__)[:220]
            ev = self.audit.append_event(
                hub_id=self.hub_id,
                node_id=worker_node_id,
                operation_id=req.operation_id,
                event_type="remote_exec.unknown_outcome",
                decision="DENY",
                reason_code="TRANSPORT_LOST_OR_TIMEOUT",
                details=f"task={req.task_id} idempotent={is_idempotent} err={clean_err}",
                correlation_id=req.correlation_id,
            )
            uncertain = RemoteExecutionReceipt(
                task_id=req.task_id,
                operation_id=req.operation_id,
                worker_node_id=worker_node_id,
                capability_id=clean_cap,
                capability_version=req.capability_version,
                final_state=RemoteTaskState.UNKNOWN_OUTCOME,
                error_code="TRANSPORT_LOST_OR_TIMEOUT",
                error_message=clean_err,
                correlation_id=req.correlation_id,
                audit_event_id=ev.event_id,
                idempotency_key=req.idempotency_key,
                is_idempotent=is_idempotent,
            )
            self.repository.transition_task(
                req.task_id,
                RemoteTaskState.UNKNOWN_OUTCOME,
                receipt=uncertain,
                error_code="TRANSPORT_LOST_OR_TIMEOUT",
                sanitized_error=clean_err,
                audit_event_id=ev.event_id,
                needs_reconciliation=True,
            )
            if req.idempotency_key and not is_idempotent:
                self.repository.save_idempotency_record(role="HUB", request=req, receipt=uncertain)
            return uncertain

        # Receipt received cleanly from worker: finalize Hub persistence & consume token durably
        if receipt.final_state == RemoteTaskState.COMPLETED:
            try:
                self.hub_auth.consume_token(auth_res.token, op_req)
            except Exception:
                pass
        ev_done = self.audit.append_event(
            hub_id=self.hub_id,
            node_id=worker_node_id,
            operation_id=req.operation_id,
            event_type=f"remote_exec.hub_{receipt.final_state.value.lower()}",
            decision="ALLOW" if receipt.final_state == RemoteTaskState.COMPLETED else "DENY",
            reason_code=receipt.error_code or receipt.final_state.value,
            details=f"task={req.task_id} dur={receipt.duration_seconds}s",
            correlation_id=req.correlation_id,
        )
        self.repository.transition_task(
            req.task_id,
            receipt.final_state,
            started_at=receipt.started_at_utc,
            completed_at=receipt.completed_at_utc or utc_now_iso(),
            duration_seconds=receipt.duration_seconds,
            receipt=receipt,
            error_code=receipt.error_code,
            sanitized_error=receipt.error_message,
            audit_event_id=ev_done.event_id,
            needs_reconciliation=False,
        )
        if req.idempotency_key and (
            (is_idempotent and receipt.final_state == RemoteTaskState.COMPLETED) or (not is_idempotent)
        ):
            self.repository.save_idempotency_record(role="HUB", request=req, receipt=receipt)
        return receipt

    def reconcile_task(self, task_id: str) -> RemoteExecutionReceipt:
        """Query worker for authoritative outcome of an UNKNOWN_OUTCOME or in-flight task."""
        row = self.repository.get_task(task_id)
        if row is None:
            raise RemoteTaskValidationError(f"Unknown Hub task '{task_id}'.")
        cur_state = RemoteTaskState(row["state"])
        if cur_state in TERMINAL_REMOTE_STATES and row.get("receipt") is not None:
            return row["receipt"]
        if self._send_status_fn is None:
            raise RemoteTaskRejectedError("Status query transport unavailable for reconciliation.")

        q = RemoteTaskStatusQuery(
            hub_id=self.hub_id,
            worker_node_id=row["worker_node_id"],
            task_id=task_id,
        )
        resp = self._send_status_fn(row["worker_node_id"], q)
        if not resp.found and resp.error_code == "TASK_NOT_FOUND":
            # Worker never received/persisted task -> connection failed BEFORE execution!
            failed_rec = RemoteExecutionReceipt(
                task_id=task_id,
                operation_id=row["operation_id"],
                worker_node_id=row["worker_node_id"],
                capability_id=row["capability_id"],
                capability_version=row["capability_version"],
                final_state=RemoteTaskState.FAILED,
                completed_at_utc=utc_now_iso(),
                error_code="LOST_BEFORE_WORKER_RECEIPT",
                error_message="Worker confirmed task never arrived; safe to re-submit explicitly if desired.",
                correlation_id=row["correlation_id"],
                idempotency_key=row["idempotency_key"],
                is_idempotent=bool(row["is_idempotent"]),
            )
            ev = self.audit.append_event(
                hub_id=self.hub_id,
                node_id=row["worker_node_id"],
                operation_id=row["operation_id"],
                event_type="remote_exec.reconciled",
                decision="DENY",
                reason_code="LOST_BEFORE_WORKER_RECEIPT",
                details=f"task={task_id} resolved UNKNOWN_OUTCOME -> FAILED (never executed)",
                correlation_id=row["correlation_id"],
            )
            self.repository.transition_task(
                task_id,
                RemoteTaskState.FAILED,
                completed_at=failed_rec.completed_at_utc,
                receipt=failed_rec,
                error_code="LOST_BEFORE_WORKER_RECEIPT",
                sanitized_error=failed_rec.error_message,
                audit_event_id=ev.event_id,
                needs_reconciliation=False,
            )
            return failed_rec

        if resp.receipt is not None and resp.state in TERMINAL_REMOTE_STATES:
            assert resp.state is not None
            ev = self.audit.append_event(
                hub_id=self.hub_id,
                node_id=row["worker_node_id"],
                operation_id=row["operation_id"],
                event_type="remote_exec.reconciled",
                decision="ALLOW" if resp.state == RemoteTaskState.COMPLETED else "DENY",
                reason_code=f"RECONCILED_{resp.state.value}",
                details=f"task={task_id} reconciled terminal worker state={resp.state.value}",
                correlation_id=row["correlation_id"],
            )
            self.repository.transition_task(
                task_id,
                resp.state,
                started_at=resp.receipt.started_at_utc,
                completed_at=resp.receipt.completed_at_utc or utc_now_iso(),
                duration_seconds=resp.receipt.duration_seconds,
                receipt=resp.receipt,
                error_code=resp.receipt.error_code,
                sanitized_error=resp.receipt.error_message,
                audit_event_id=ev.event_id,
                needs_reconciliation=False,
            )
            return resp.receipt

        return row.get("receipt") or RemoteExecutionReceipt(
            task_id=task_id,
            operation_id=row["operation_id"],
            worker_node_id=row["worker_node_id"],
            capability_id=row["capability_id"],
            capability_version=row["capability_version"],
            final_state=resp.state or cur_state,
            error_code=resp.error_code,
            error_message=resp.message,
        )

    def cancel_task(self, task_id: str, *, reason: str = "Hub requested cancellation") -> RemoteTaskStatusResponse:
        row = self.repository.get_task(task_id)
        if row is None:
            raise RemoteTaskValidationError(f"Unknown Hub task '{task_id}'.")
        if self._send_cancel_fn is None:
            raise RemoteTaskRejectedError("Cancellation transport unavailable.")
        c_req = RemoteTaskCancelRequest(
            hub_id=self.hub_id,
            worker_node_id=row["worker_node_id"],
            task_id=task_id,
            reason=reason,
        )
        resp = self._send_cancel_fn(row["worker_node_id"], c_req)
        if resp.state is not None and RemoteTaskState(row["state"]) not in TERMINAL_REMOTE_STATES:
            if resp.state in TERMINAL_REMOTE_STATES and resp.receipt is not None:
                self.repository.transition_task(
                    task_id,
                    resp.state,
                    completed_at=resp.receipt.completed_at_utc or utc_now_iso(),
                    receipt=resp.receipt,
                    error_code=resp.receipt.error_code,
                    sanitized_error=resp.receipt.error_message,
                )
        return resp
