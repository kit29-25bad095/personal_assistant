"""Worker-side RemoteWorkerExecutor enforcing 24-step validation, bounded pools, timeouts, cancellation & idempotency."""

from __future__ import annotations

import concurrent.futures
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from jarvis.distributed.exceptions import (
    RemoteCapabilityError,
    RemoteExecutionDisabledError,
    RemoteQueueFullError,
    RemoteTaskStateError,
    RemoteTaskValidationError,
)
from jarvis.distributed.execution.capability_registry import RemoteCapabilityRegistry
from jarvis.distributed.execution.models import (
    RemoteCapabilitySpec,
    RemoteExecutionConfig,
    RemoteExecutionContext,
    RemoteExecutionReceipt,
    RemoteTaskCancelRequest,
    RemoteTaskRequest,
    RemoteTaskState,
    RemoteTaskStatusQuery,
    RemoteTaskStatusResponse,
    TERMINAL_REMOTE_STATES,
)
from jarvis.distributed.execution.repository import DistributedTaskRepository
from jarvis.distributed.identity.models import DeviceTrustState, utc_now_iso
from jarvis.distributed.registry import DeviceRegistry
from jarvis.distributed.security.audit_repository import DistributedAuditRepository
from jarvis.distributed.security.worker_enforcement import WorkerSecurityBoundary
from jarvis.security.secret_detection import redact_text

logger = logging.getLogger("jarvis.distributed.execution.worker")


class RemoteWorkerExecutor:
    """Fail-closed worker execution engine integrating Gate 5 security + T6 state/idempotency guarantees."""

    def __init__(
        self,
        *,
        worker_node_id: str,
        hub_id: str,
        config: RemoteExecutionConfig,
        capability_registry: RemoteCapabilityRegistry,
        security_boundary: WorkerSecurityBoundary,
        repository: DistributedTaskRepository,
        audit_repo: DistributedAuditRepository,
        device_registry: Optional[DeviceRegistry] = None,
    ) -> None:
        config.validate()
        self.worker_node_id = worker_node_id
        self.hub_id = hub_id
        self.config = config
        self.capability_registry = capability_registry
        self.security_boundary = security_boundary
        self.repository = repository
        self.audit = audit_repo
        self.device_registry = device_registry

        self._lock = threading.RLock()
        self._stopping = False
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=config.max_concurrent_tasks,
            thread_name_prefix="jarvis-remote-exec",
        )
        self._pending_count = 0
        self._active_contexts: Dict[str, RemoteExecutionContext] = {}
        self._active_futures: Dict[str, concurrent.futures.Future[RemoteExecutionReceipt]] = {}
        self._seen_non_idempotent_ops: set[str] = set()

        # Recover any incomplete tasks left from a prior crashed worker process
        self.repository.recover_incomplete_on_startup(role="WORKER")

    def _reject_receipt(
        self,
        *,
        request: RemoteTaskRequest,
        state: RemoteTaskState,
        error_code: str,
        reason: str,
        spec: Optional[RemoteCapabilitySpec] = None,
        now_utc: Optional[str] = None,
    ) -> RemoteExecutionReceipt:
        ts = now_utc or utc_now_iso()
        clean_reason = redact_text(str(reason or error_code))[:240]
        ev = self.audit.append_event(
            hub_id=self.hub_id,
            node_id=self.worker_node_id,
            operation_id=request.operation_id or request.task_id,
            event_type="remote_exec.rejected",
            decision="DENY",
            reason_code=error_code,
            details=f"task={request.task_id} cap={request.capability_id} reason={clean_reason}",
            correlation_id=request.correlation_id,
        )
        # Persist rejected audit record if task row does not yet exist safely
        if self.repository.get_task(request.task_id) is None:
            try:
                self.repository.create_task(
                    request=request,
                    role="WORKER",
                    initial_state=RemoteTaskState.RECEIVED,
                    supports_cancellation=bool(spec.supports_cancellation if spec else False),
                    is_idempotent=bool(spec.is_idempotent if spec else True),
                    has_external_effects=bool(spec.has_external_effects if spec else False),
                )
            except Exception:
                pass
        receipt = RemoteExecutionReceipt(
            task_id=request.task_id,
            operation_id=request.operation_id,
            worker_node_id=self.worker_node_id,
            capability_id=request.capability_id,
            capability_version=request.capability_version,
            final_state=state,
            completed_at_utc=ts,
            duration_seconds=0.0,
            error_code=error_code,
            error_message=clean_reason,
            correlation_id=request.correlation_id,
            audit_event_id=ev.event_id,
            idempotency_key=request.idempotency_key,
            is_idempotent=bool(spec.is_idempotent if spec else True),
        )
        try:
            cur = self.repository.get_task(request.task_id)
            if cur is not None and RemoteTaskState(cur["state"]) not in TERMINAL_REMOTE_STATES:
                self.repository.transition_task(
                    request.task_id,
                    state,
                    completed_at=ts,
                    receipt=receipt,
                    error_code=error_code,
                    sanitized_error=clean_reason,
                    audit_event_id=ev.event_id,
                )
        except Exception:
            pass
        return receipt

    def _is_execution_safe_now(self, deadline_mono: float) -> Tuple[bool, str, str]:
        if time.monotonic() >= deadline_mono:
            return False, "TIMED_OUT", "Remote task exceeded execution timeout."
        if self.security_boundary.emergency_stop_state != "CLEAR":
            return (
                False,
                "EMERGENCY_STOP_BLOCKED",
                f"Worker EmergencyStop state is '{self.security_boundary.emergency_stop_state}'.",
            )
        cur_utc = datetime.now(timezone.utc)
        with self.security_boundary._lock:
            lease = self.security_boundary._lease
            if lease is None or lease.revoked or lease.is_expired(now=cur_utc):
                return False, "LEASE_MISSING_OR_EXPIRED", "Worker authorization lease expired or revoked."
        return True, "OK", ""

    def submit_task(
        self,
        request: RemoteTaskRequest,
        *,
        sender_node_id: str,
        hub_cert_fingerprint: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Tuple[Optional[RemoteExecutionReceipt], Optional[concurrent.futures.Future[RemoteExecutionReceipt]]]:
        """Validate all 24 mandatory steps before queuing or executing a remote capability."""
        cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

        with self._lock:
            if self._stopping:
                return (
                    self._reject_receipt(
                        request=request,
                        state=RemoteTaskState.REJECTED,
                        error_code="WORKER_STOPPING",
                        reason="Worker executor is shutting down.",
                    ),
                    None,
                )

        # Fail closed when remote execution disabled
        if not self.config.enabled:
            return (
                self._reject_receipt(
                    request=request,
                    state=RemoteTaskState.REJECTED,
                    error_code="REMOTE_EXECUTION_DISABLED",
                    reason="Remote execution is disabled by worker configuration.",
                ),
                None,
            )

        # Steps 1 & 2: Protocol version, structure, input size & expiry
        try:
            request.validate_structure(max_input_bytes=self.config.max_input_bytes)
        except RemoteTaskValidationError as exc:
            return (
                self._reject_receipt(
                    request=request,
                    state=RemoteTaskState.REJECTED,
                    error_code="INVALID_TASK_STRUCTURE",
                    reason=str(exc),
                ),
                None,
            )

        if request.is_expired(now=cur):
            return (
                self._reject_receipt(
                    request=request,
                    state=RemoteTaskState.REJECTED,
                    error_code="REQUEST_EXPIRED",
                    reason="Remote task request expired before validation.",
                ),
                None,
            )

        # Steps 3 & 4: Authenticated Hub identity & sender/recipient IDs
        if sender_node_id != self.hub_id or request.hub_id != self.hub_id:
            return (
                self._reject_receipt(
                    request=request,
                    state=RemoteTaskState.REJECTED,
                    error_code="INVALID_HUB_IDENTITY",
                    reason="Sender node or hub_id does not match authoritative Hub.",
                ),
                None,
            )
        if request.worker_node_id != self.worker_node_id:
            return (
                self._reject_receipt(
                    request=request,
                    state=RemoteTaskState.REJECTED,
                    error_code="RECIPIENT_MISMATCH",
                    reason="Remote task targets a different worker node.",
                ),
                None,
            )

        # Step 5: Worker registration & trust state
        if self.device_registry is not None:
            dev = self.device_registry.get_device(self.worker_node_id)
            if dev is None or dev.trust_state != DeviceTrustState.TRUSTED or dev.is_revoked:
                return (
                    self._reject_receipt(
                        request=request,
                        state=RemoteTaskState.REJECTED,
                        error_code="WORKER_UNTRUSTED_OR_REVOKED",
                        reason="Worker registration missing, untrusted, or revoked.",
                    ),
                    None,
                )

        # Steps 6 & 7: EmergencyStop & worker lease pre-check (before token checks)
        if self.security_boundary.emergency_stop_state != "CLEAR":
            return (
                self._reject_receipt(
                    request=request,
                    state=RemoteTaskState.REJECTED,
                    error_code="EMERGENCY_STOP_BLOCKED",
                    reason=f"Worker EmergencyStop state is '{self.security_boundary.emergency_stop_state}'.",
                ),
                None,
            )
        with self.security_boundary._lock:
            lease = self.security_boundary._lease
            if lease is None or lease.revoked or lease.is_expired(now=cur):
                return (
                    self._reject_receipt(
                        request=request,
                        state=RemoteTaskState.REJECTED,
                        error_code="LEASE_MISSING_OR_EXPIRED",
                        reason="Worker authorization lease is missing, revoked, or expired.",
                    ),
                    None,
                )

        # Steps 8-12: Capability lookup, version, schema & args digest validation
        try:
            spec = self.capability_registry.require(request.capability_id, require_enabled=True)
        except RemoteCapabilityError as exc:
            return (
                self._reject_receipt(
                    request=request,
                    state=RemoteTaskState.REJECTED,
                    error_code="CAPABILITY_REJECTED",
                    reason=str(exc),
                ),
                None,
            )

        if not self.config.is_capability_enabled(spec.capability_id):
            return (
                self._reject_receipt(
                    request=request,
                    state=RemoteTaskState.REJECTED,
                    error_code="CAPABILITY_DISABLED_BY_CONFIG",
                    reason=f"Capability '{spec.capability_id}' is not enabled in RemoteExecutionConfig.",
                    spec=spec,
                ),
                None,
            )

        if request.capability_version != spec.version:
            return (
                self._reject_receipt(
                    request=request,
                    state=RemoteTaskState.REJECTED,
                    error_code="CAPABILITY_VERSION_MISMATCH",
                    reason=f"Requested version '{request.capability_version}' != worker '{spec.version}'.",
                    spec=spec,
                ),
                None,
            )

        try:
            self.capability_registry.validate_arguments(spec, request.arguments)
        except RemoteTaskValidationError as exc:
            return (
                self._reject_receipt(
                    request=request,
                    state=RemoteTaskState.REJECTED,
                    error_code="INVALID_ARGUMENTS",
                    reason=str(exc),
                    spec=spec,
                ),
                None,
            )

        if spec.allowed_resource_scope != "*" and not (request.resource or "").startswith(
            spec.allowed_resource_scope.rstrip("*")
        ):
            return (
                self._reject_receipt(
                    request=request,
                    state=RemoteTaskState.REJECTED,
                    error_code="INVALID_RESOURCE_SCOPE",
                    reason=f"Resource '{request.resource}' disallowed by capability '{spec.capability_id}'.",
                    spec=spec,
                ),
                None,
            )

        # Idempotency lookup BEFORE token consumption when Hub retries same idempotency_key cleanly?
        # Security: MUST verify Hub signature/binding FIRST (Steps 13-19) so unauthenticated peers cannot probe cache!
        op_req = request.to_remote_operation_request(declared_risk=spec.risk_level)
        ok_auth, auth_code, auth_reason = self.security_boundary.authorize_incoming_operation(
            op_req,
            request.approval_token,
            sender_node_id=sender_node_id,
            hub_cert_fingerprint=hub_cert_fingerprint,
            now=cur,
        )
        if not ok_auth:
            return (
                self._reject_receipt(
                    request=request,
                    state=RemoteTaskState.REJECTED,
                    error_code=auth_code,
                    reason=auth_reason,
                    spec=spec,
                ),
                None,
            )

        # Step 19b: Post-authorization idempotency & duplicate protection
        if spec.is_idempotent and request.idempotency_key:
            prior = self.repository.lookup_idempotency(
                role="WORKER",
                hub_id=self.hub_id,
                worker_node_id=self.worker_node_id,
                capability_id=spec.capability_id,
                idempotency_key=request.idempotency_key,
            )
            if prior is not None:
                if prior["args_digest"] != request.args_digest:
                    return (
                        self._reject_receipt(
                            request=request,
                            state=RemoteTaskState.REJECTED,
                            error_code="IDEMPOTENCY_ARGS_MISMATCH",
                            reason="Idempotency key reused with mismatched arguments.",
                            spec=spec,
                        ),
                        None,
                    )
                cached_receipt: RemoteExecutionReceipt = prior["receipt"]
                self.audit.append_event(
                    hub_id=self.hub_id,
                    node_id=self.worker_node_id,
                    operation_id=request.operation_id,
                    event_type="remote_exec.idempotent_hit",
                    decision="ALLOW",
                    reason_code="IDEMPOTENT_CACHED_RECEIPT",
                    details=f"task={prior['task_id']} key={request.idempotency_key}",
                    correlation_id=request.correlation_id,
                )
                return cached_receipt, None
        elif not spec.is_idempotent:
            dup_key = request.idempotency_key or request.operation_id
            with self._lock:
                if dup_key in self._seen_non_idempotent_ops or (
                    request.idempotency_key
                    and self.repository.lookup_idempotency(
                        role="WORKER",
                        hub_id=self.hub_id,
                        worker_node_id=self.worker_node_id,
                        capability_id=spec.capability_id,
                        idempotency_key=request.idempotency_key,
                    )
                    is not None
                ):
                    return (
                        self._reject_receipt(
                            request=request,
                            state=RemoteTaskState.REJECTED,
                            error_code="DUPLICATE_NON_IDEMPOTENT_REQUEST",
                            reason="Duplicate non-idempotent remote execution request rejected cleanly.",
                            spec=spec,
                        ),
                        None,
                    )
                self._seen_non_idempotent_ops.add(dup_key)

        # Bounded pending queue check
        with self._lock:
            if self._pending_count >= self.config.max_queue_size:
                return (
                    self._reject_receipt(
                        request=request,
                        state=RemoteTaskState.REJECTED,
                        error_code="REMOTE_QUEUE_FULL",
                        reason=f"Worker pending queue limit ({self.config.max_queue_size}) exceeded.",
                        spec=spec,
                    ),
                    None,
                )
            self._pending_count += 1

        try:
            self.repository.create_task(
                request=request,
                role="WORKER",
                initial_state=RemoteTaskState.RECEIVED,
                supports_cancellation=spec.supports_cancellation,
                is_idempotent=spec.is_idempotent,
                has_external_effects=spec.has_external_effects,
            )
            self.repository.transition_task(request.task_id, RemoteTaskState.VALIDATING)
            self.repository.transition_task(request.task_id, RemoteTaskState.AUTHORIZED)
            self.repository.transition_task(request.task_id, RemoteTaskState.QUEUED)
        except Exception as exc:
            with self._lock:
                self._pending_count = max(0, self._pending_count - 1)
            return (
                self._reject_receipt(
                    request=request,
                    state=RemoteTaskState.REJECTED,
                    error_code="TASK_PERSIST_ERROR",
                    reason=str(exc),
                    spec=spec,
                ),
                None,
            )

        effective_timeout = min(
            float(request.requested_timeout_seconds),
            float(spec.timeout_seconds),
            float(self.config.max_timeout_seconds),
        )
        deadline_mono = time.monotonic() + max(0.05, effective_timeout)
        ctx = RemoteExecutionContext(
            task_id=request.task_id,
            hub_id=self.hub_id,
            worker_node_id=self.worker_node_id,
            deadline_monotonic=deadline_mono,
            cancel_event=threading.Event(),
            is_safe_check=lambda d=deadline_mono: self._is_execution_safe_now(d),
        )

        with self._lock:
            self._active_contexts[request.task_id] = ctx
            future = self._pool.submit(self._run_task_worker, request, spec, ctx, effective_timeout)
            self._active_futures[request.task_id] = future
            future.add_done_callback(lambda _f, tid=request.task_id: self._active_futures.pop(tid, None))
        return None, future

    def execute_sync(
        self,
        request: RemoteTaskRequest,
        *,
        sender_node_id: str,
        hub_cert_fingerprint: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> RemoteExecutionReceipt:
        """Convenience synchronous execution returning finalized RemoteExecutionReceipt."""
        immediate, fut = self.submit_task(
            request,
            sender_node_id=sender_node_id,
            hub_cert_fingerprint=hub_cert_fingerprint,
            now=now,
        )
        if immediate is not None:
            return immediate
        assert fut is not None
        return fut.result(timeout=float(self.config.max_timeout_seconds) + 5.0)

    def _run_task_worker(
        self,
        request: RemoteTaskRequest,
        spec: RemoteCapabilitySpec,
        ctx: RemoteExecutionContext,
        effective_timeout: float,
    ) -> RemoteExecutionReceipt:
        t_start_mono = time.monotonic()
        started_iso: Optional[str] = None
        try:
            # Queue-exit EmergencyStop / Cancellation / Lease check BEFORE calling handler!
            if ctx.cancel_event.is_set():
                return self._finalize_outcome(
                    request=request,
                    spec=spec,
                    final_state=RemoteTaskState.CANCELLED,
                    started_iso=None,
                    t_start_mono=t_start_mono,
                    error_code="CANCELLED_BEFORE_START",
                    error_msg="Task cancelled while queued before execution started.",
                )
            ok_safe, safe_code, safe_reason = self._is_execution_safe_now(ctx.deadline_monotonic)
            if not ok_safe:
                st = (
                    RemoteTaskState.TIMED_OUT
                    if safe_code == "TIMED_OUT"
                    else RemoteTaskState.REJECTED
                )
                return self._finalize_outcome(
                    request=request,
                    spec=spec,
                    final_state=st,
                    started_iso=None,
                    t_start_mono=t_start_mono,
                    error_code=safe_code,
                    error_msg=safe_reason,
                )

            started_iso = utc_now_iso()
            try:
                self.repository.transition_task(request.task_id, RemoteTaskState.RUNNING, started_at=started_iso)
            except RemoteTaskStateError:
                if ctx.cancel_event.is_set():
                    return self._finalize_outcome(
                        request=request,
                        spec=spec,
                        final_state=RemoteTaskState.CANCELLED,
                        started_iso=None,
                        t_start_mono=t_start_mono,
                        error_code="CANCELLED_BEFORE_START",
                        error_msg="Task cancelled cleanly while queued.",
                    )
                raise

            # Run handler inside bounded helper thread only if cancellation/timeout needs hard wait guard
            handler_box: Dict[str, Any] = {}
            done_evt = threading.Event()

            def _invoke() -> None:
                try:
                    handler_box["output"] = spec.handler(dict(request.arguments), ctx)
                except Exception as exc:
                    handler_box["exception"] = exc
                finally:
                    done_evt.set()

            runner = threading.Thread(target=_invoke, name=f"jarvis-cap-{request.task_id[:10]}", daemon=True)
            runner.start()

            while not done_evt.wait(timeout=0.05):
                if time.monotonic() >= ctx.deadline_monotonic:
                    ctx.cancel_event.set()
                    return self._finalize_outcome(
                        request=request,
                        spec=spec,
                        final_state=RemoteTaskState.TIMED_OUT,
                        started_iso=started_iso,
                        t_start_mono=t_start_mono,
                        error_code="EXECUTION_TIMEOUT",
                        error_msg=f"Capability '{spec.capability_id}' timed out after {effective_timeout:.2f}s.",
                    )
                if self.security_boundary.emergency_stop_state != "CLEAR":
                    ctx.cancel_event.set()
                    return self._finalize_outcome(
                        request=request,
                        spec=spec,
                        final_state=RemoteTaskState.CANCELLED,
                        started_iso=started_iso,
                        t_start_mono=t_start_mono,
                        error_code="EMERGENCY_STOP_ABORTED",
                        error_msg="Task aborted due to EmergencyStop activation during execution.",
                    )

            if "exception" in handler_box:
                exc = handler_box["exception"]
                if self.security_boundary.emergency_stop_state != "CLEAR":
                    return self._finalize_outcome(
                        request=request,
                        spec=spec,
                        final_state=RemoteTaskState.CANCELLED,
                        started_iso=started_iso,
                        t_start_mono=t_start_mono,
                        error_code="EMERGENCY_STOP_ABORTED",
                        error_msg="Task aborted due to EmergencyStop activation during execution.",
                    )
                if ctx.cancel_event.is_set() and spec.supports_cancellation:
                    if time.monotonic() >= ctx.deadline_monotonic:
                        return self._finalize_outcome(
                            request=request,
                            spec=spec,
                            final_state=RemoteTaskState.TIMED_OUT,
                            started_iso=started_iso,
                            t_start_mono=t_start_mono,
                            error_code="EXECUTION_TIMEOUT",
                            error_msg="Execution timed out.",
                        )
                    return self._finalize_outcome(
                        request=request,
                        spec=spec,
                        final_state=RemoteTaskState.CANCELLED,
                        started_iso=started_iso,
                        t_start_mono=t_start_mono,
                        error_code="TASK_CANCELLED",
                        error_msg="Task cancelled cooperatively during execution.",
                    )
                safe_msg = redact_text(str(exc) or exc.__class__.__name__)[:220]
                return self._finalize_outcome(
                    request=request,
                    spec=spec,
                    final_state=RemoteTaskState.FAILED,
                    started_iso=started_iso,
                    t_start_mono=t_start_mono,
                    error_code="HANDLER_ERROR",
                    error_msg=f"Execution failed cleanly: {safe_msg}",
                )

            if time.monotonic() >= ctx.deadline_monotonic:
                return self._finalize_outcome(
                    request=request,
                    spec=spec,
                    final_state=RemoteTaskState.TIMED_OUT,
                    started_iso=started_iso,
                    t_start_mono=t_start_mono,
                    error_code="EXECUTION_TIMEOUT",
                    error_msg="Task completed past deadline and was marked timed out.",
                )

            # Check if cancellation succeeded vs already finished cleanly
            raw_out = handler_box.get("output")
            validated_out = self.capability_registry.validate_and_bound_output(
                spec,
                raw_out,
                max_output_bytes=self.config.max_output_bytes,
            )
            return self._finalize_outcome(
                request=request,
                spec=spec,
                final_state=RemoteTaskState.COMPLETED,
                started_iso=started_iso,
                t_start_mono=t_start_mono,
                output=validated_out,
            )
        except RemoteTaskValidationError as exc:
            return self._finalize_outcome(
                request=request,
                spec=spec,
                final_state=RemoteTaskState.FAILED,
                started_iso=started_iso,
                t_start_mono=t_start_mono,
                error_code="OUTPUT_VALIDATION_ERROR",
                error_msg=str(exc),
            )
        finally:
            with self._lock:
                self._pending_count = max(0, self._pending_count - 1)
                self._active_contexts.pop(request.task_id, None)

    def _finalize_outcome(
        self,
        *,
        request: RemoteTaskRequest,
        spec: RemoteCapabilitySpec,
        final_state: RemoteTaskState,
        started_iso: Optional[str],
        t_start_mono: float,
        output: Optional[Dict[str, Any]] = None,
        error_code: str = "",
        error_msg: str = "",
    ) -> RemoteExecutionReceipt:
        completed_iso = utc_now_iso()
        dur = round(max(0.0, time.monotonic() - t_start_mono), 4)
        clean_err = redact_text(error_msg)[:240] if error_msg else ""

        decision = "ALLOW" if final_state == RemoteTaskState.COMPLETED else "DENY"
        ev = self.audit.append_event(
            hub_id=self.hub_id,
            node_id=self.worker_node_id,
            operation_id=request.operation_id,
            event_type=f"remote_exec.{final_state.value.lower()}",
            decision=decision,
            reason_code=error_code or final_state.value,
            details=f"task={request.task_id} cap={spec.capability_id} dur={dur}s err={clean_err}",
            correlation_id=request.correlation_id,
        )

        receipt = RemoteExecutionReceipt(
            task_id=request.task_id,
            operation_id=request.operation_id,
            worker_node_id=self.worker_node_id,
            capability_id=spec.capability_id,
            capability_version=spec.version,
            final_state=final_state,
            started_at_utc=started_iso,
            completed_at_utc=completed_iso,
            duration_seconds=dur,
            output=output or {},
            output_metadata={"capability_version": spec.version, "keys": sorted((output or {}).keys())},
            error_code=error_code,
            error_message=clean_err,
            correlation_id=request.correlation_id,
            audit_event_id=ev.event_id,
            idempotency_key=request.idempotency_key,
            is_idempotent=spec.is_idempotent,
        )
        receipt.result_digest = receipt.compute_result_digest()

        self.repository.transition_task(
            request.task_id,
            final_state,
            completed_at=completed_iso,
            duration_seconds=dur,
            receipt=receipt,
            error_code=error_code,
            sanitized_error=clean_err,
            audit_event_id=ev.event_id,
        )

        if request.idempotency_key and (
            (spec.is_idempotent and final_state == RemoteTaskState.COMPLETED) or (not spec.is_idempotent)
        ):
            self.repository.save_idempotency_record(role="WORKER", request=request, receipt=receipt)

        return receipt

    def request_cancel(
        self,
        cancel_req: RemoteTaskCancelRequest,
        *,
        sender_node_id: str,
    ) -> RemoteTaskStatusResponse:
        if sender_node_id != self.hub_id or cancel_req.hub_id != self.hub_id:
            self.audit.append_event(
                hub_id=self.hub_id,
                node_id=self.worker_node_id,
                operation_id=cancel_req.task_id,
                event_type="remote_exec.cancel_rejected",
                decision="DENY",
                reason_code="INVALID_HUB_IDENTITY",
                details="Untrusted sender attempted task cancellation.",
                correlation_id=cancel_req.correlation_id,
            )
            return RemoteTaskStatusResponse(
                task_id=cancel_req.task_id,
                worker_node_id=self.worker_node_id,
                found=False,
                error_code="INVALID_HUB_IDENTITY",
                message="Untrusted cancellation caller rejected.",
            )

        rec = self.repository.get_task(cancel_req.task_id)
        if rec is None or rec["hub_id"] != self.hub_id:
            return RemoteTaskStatusResponse(
                task_id=cancel_req.task_id,
                worker_node_id=self.worker_node_id,
                found=False,
                error_code="TASK_NOT_FOUND",
                message=f"Unknown task '{cancel_req.task_id}' on worker.",
            )

        cur_state = RemoteTaskState(rec["state"])
        if cur_state in TERMINAL_REMOTE_STATES:
            return RemoteTaskStatusResponse(
                task_id=cancel_req.task_id,
                worker_node_id=self.worker_node_id,
                found=True,
                state=cur_state,
                receipt=rec.get("receipt"),
                error_code="ALREADY_TERMINAL",
                message=f"Task already reached terminal state '{cur_state.value}'.",
            )

        if not bool(rec["supports_cancellation"]):
            return RemoteTaskStatusResponse(
                task_id=cancel_req.task_id,
                worker_node_id=self.worker_node_id,
                found=True,
                state=cur_state,
                error_code="CANCELLATION_UNSUPPORTED",
                message=f"Capability '{rec['capability_id']}' does not support cooperative cancellation.",
            )

        with self._lock:
            ctx = self._active_contexts.get(cancel_req.task_id)
            if ctx is not None:
                ctx.cancel_event.set()
            fut = self._active_futures.get(cancel_req.task_id)

        try:
            self.repository.transition_task(cancel_req.task_id, RemoteTaskState.CANCEL_REQUESTED)
        except RemoteTaskStateError:
            pass

        self.audit.append_event(
            hub_id=self.hub_id,
            node_id=self.worker_node_id,
            operation_id=rec["operation_id"],
            event_type="remote_exec.cancel_requested",
            decision="ALLOW",
            reason_code="CANCEL_REQUESTED",
            details=f"task={cancel_req.task_id} reason={cancel_req.reason}",
            correlation_id=cancel_req.correlation_id,
        )

        if fut is not None:
            try:
                fut.result(timeout=self.config.cancellation_grace_seconds)
            except Exception:
                pass

        latest = self.repository.get_task(cancel_req.task_id)
        assert latest is not None
        return RemoteTaskStatusResponse(
            task_id=cancel_req.task_id,
            worker_node_id=self.worker_node_id,
            found=True,
            state=RemoteTaskState(latest["state"]),
            receipt=latest.get("receipt"),
        )

    def query_task_status(
        self,
        query: RemoteTaskStatusQuery,
        *,
        sender_node_id: str,
    ) -> RemoteTaskStatusResponse:
        if sender_node_id != self.hub_id or query.hub_id != self.hub_id:
            return RemoteTaskStatusResponse(
                task_id=query.task_id,
                worker_node_id=self.worker_node_id,
                found=False,
                error_code="INVALID_HUB_IDENTITY",
                message="Untrusted status query sender rejected.",
            )
        rec = self.repository.get_task(query.task_id)
        if rec is None or rec["hub_id"] != self.hub_id:
            return RemoteTaskStatusResponse(
                task_id=query.task_id,
                worker_node_id=self.worker_node_id,
                found=False,
                error_code="TASK_NOT_FOUND",
                message=f"Unknown task '{query.task_id}'.",
            )
        return RemoteTaskStatusResponse(
            task_id=query.task_id,
            worker_node_id=self.worker_node_id,
            found=True,
            state=RemoteTaskState(rec["state"]),
            receipt=rec.get("receipt"),
        )

    def stop(self, *, timeout: float = 2.0) -> None:
        with self._lock:
            self._stopping = True
            for ctx in self._active_contexts.values():
                ctx.cancel_event.set()
            futures = list(self._active_futures.values())
        for fut in futures:
            try:
                fut.result(timeout=max(0.1, timeout))
            except Exception:
                pass
        self._pool.shutdown(wait=True, cancel_futures=True)
