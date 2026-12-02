"""Reliable, authorized integration execution pipeline enforcing timeouts, retries, circuit breaker, and audits."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from typing import Any, Dict, Optional

from jarvis.agent.tool_registry import ToolResult
from jarvis.integrations.circuit_breaker import CircuitBreakerManager
from jarvis.integrations.credential_store import CredentialManager, redact_secrets_recursive
from jarvis.integrations.exceptions import (
    ApprovalInvalidError,
    ApprovalRequiredError,
    CircuitBreakerOpenError,
    PermissionDeniedError,
    RateLimitExceededError,
)
from jarvis.integrations.integration_events import IntegrationAuditEvent, IntegrationEventEmitter
from jarvis.integrations.integration_repository import IntegrationRepository
from jarvis.integrations.models import (
    ErrorCategory,
    IntegrationState,
    NormalizedExecutionOutcome,
    utc_now_iso,
)
from jarvis.integrations.permissions import IntegrationPermissionManager
from jarvis.integrations.rate_limiter import IntegrationRateLimiter
from jarvis.integrations.registry import IntegrationRegistry
from jarvis.integrations.retry_policy import IntegrationRetryPolicy

logger = logging.getLogger("jarvis.integrations.execution")


class IntegrationExecutionAdapter:
    """Executes integration capabilities behind authorization, rate-limit, breaker, retry, and deadline gates."""

    def __init__(
        self,
        *,
        registry: IntegrationRegistry,
        repository: IntegrationRepository,
        permissions: IntegrationPermissionManager,
        credentials: CredentialManager,
        rate_limiter: IntegrationRateLimiter,
        circuit_breaker: CircuitBreakerManager,
        retry_policy: IntegrationRetryPolicy,
        events: IntegrationEventEmitter,
        emergency_stop: Optional[Any] = None,
        authorization_service: Optional[Any] = None,
    ) -> None:
        self.registry = registry
        self.repository = repository
        self.permissions = permissions
        self.credentials = credentials
        self.rate_limiter = rate_limiter
        self.circuit_breaker = circuit_breaker
        self.retry_policy = retry_policy
        self.events = events
        self.emergency_stop = emergency_stop
        self.authorization_service = authorization_service
        self._worker_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="JarvisIntgExec")

    def shutdown(self) -> None:
        self._worker_pool.shutdown(wait=True, cancel_futures=False)

    def _is_emergency_stopped(self) -> bool:
        if self.emergency_stop is None:
            return False
        for attr in ("is_stopped", "is_triggered"):
            val = getattr(self.emergency_stop, attr, None)
            if val is not None:
                if callable(val):
                    if val():
                        return True
                elif bool(val):
                    return True
        return False

    def execute(
        self,
        integration_id: str,
        capability_id: str,
        arguments: Optional[Dict[str, Any]] = None,
        *,
        approval_id: Optional[str] = None,
        session_id: str = "default",
        user_identity: str = "local_user",
        idempotency_key: Optional[str] = None,
        correlation_id: Optional[str] = None,
        timeout_override: Optional[float] = None,
    ) -> NormalizedExecutionOutcome:
        """Execute an integration capability safely with full T10 reliability and audit guarantees."""
        t0 = time.time()
        corr_id = correlation_id or f"corr_{uuid.uuid4().hex[:10]}"
        raw_args = dict(arguments or {})
        # Extract special runtime binding metadata without altering tool arguments hash
        clean_args = {
            k: v
            for k, v in raw_args.items()
            if k not in ("_approval_id", "_session_id", "_idempotency_key", "_central_token")
        }
        eff_approval_id = approval_id or raw_args.get("_approval_id")
        eff_session = raw_args.get("_session_id") or session_id
        eff_idem_key = idempotency_key or raw_args.get("_idempotency_key")
        eff_central_tok = raw_args.get("_central_token")

        manifest = self.registry.get_manifest(integration_id)
        status = self.registry.get_status(integration_id)
        cap = self.registry.find_capability(integration_id, capability_id)
        adapter = self.registry.get_adapter(integration_id)

        # 0. Central Phase T11 Policy & Audit evaluation (for non-ToolRegistry direct callers)
        if self.authorization_service is not None:
            from jarvis.security.models import AuthorizationRequest, SubjectContext, UnifiedRiskLevel

            try:
                u_risk = UnifiedRiskLevel(cap.risk_level.value)
            except ValueError:
                u_risk = UnifiedRiskLevel.MEDIUM

            subj = SubjectContext(
                session_id=eff_session,
                subject_id=user_identity,
                subject_type="user_interactive",
            )
            # Only require central approval token if capability doesn't exclusively use integration BoundApproval
            auth_req = AuthorizationRequest(
                action=cap.capability_id,
                tool_name=cap.tool_name,
                integration_id=integration_id,
                resource=str(clean_args.get("path") or clean_args.get("app") or ""),
                arguments=clean_args,
                declared_risk=u_risk,
                approval_token=eff_central_tok,
                metadata={"requires_approval": bool(cap.requires_approval and eff_approval_id is None)},
            )
            if eff_approval_id is None or eff_central_tok is not None:
                c_dec = self.authorization_service.authorize(subj, auth_req)
                if not c_dec.allowed and not (
                    eff_approval_id is None
                    and c_dec.decision.value in ("REQUIRE_APPROVAL", "REQUIRE_REAUTHENTICATION")
                ):
                    outcome = NormalizedExecutionOutcome(
                        success=False,
                        output=None,
                        error_category=ErrorCategory.EMERGENCY_STOP
                        if c_dec.decision.value == "EMERGENCY_STOP"
                        else ErrorCategory.PERMISSION_DENIED,
                        error_message=c_dec.reason,
                        correlation_id=corr_id,
                    )
                    self._record_audit(manifest, cap, "DENY", "BLOCKED", outcome, corr_id)
                    return outcome

        # 1. EmergencyStop gate
        if self._is_emergency_stopped():
            outcome = NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.EMERGENCY_STOP,
                error_message="EmergencyStop is active; integration execution halted.",
                correlation_id=corr_id,
            )
            self._record_audit(manifest, cap, "DENY", "BLOCKED", outcome, corr_id)
            return outcome

        # 2. Lifecycle gate
        if not status.enabled or status.state in (IntegrationState.DISABLED, IntegrationState.UNINSTALLED):
            outcome = NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.PERMISSION_DENIED,
                error_message=f"Integration '{integration_id}' is disabled.",
                correlation_id=corr_id,
            )
            self._record_audit(manifest, cap, "DENY", "BLOCKED", outcome, corr_id)
            return outcome

        # 3. Least-privilege scope & bound approval checks
        try:
            self.permissions.check_capability_permissions(manifest, cap)
            self.permissions.check_or_require_approval(
                capability=cap,
                integration_id=integration_id,
                arguments=clean_args,
                approval_id=eff_approval_id,
                session_id=eff_session,
                user_identity=user_identity,
            )
            auth_result = "APPROVAL_GRANTED" if self.permissions.requires_user_approval(cap) else "ALLOW"
        except (PermissionDeniedError, ApprovalRequiredError, ApprovalInvalidError) as exc:
            outcome = NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.PERMISSION_DENIED,
                error_message=str(exc),
                correlation_id=corr_id,
            )
            self._record_audit(manifest, cap, "DENY", "BLOCKED", outcome, corr_id)
            return outcome

        # 4. Circuit breaker gate
        try:
            self.circuit_breaker.before_call(integration_id)
        except CircuitBreakerOpenError as exc:
            outcome = NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.PROVIDER_UNAVAILABLE,
                error_message=str(exc),
                correlation_id=corr_id,
            )
            self._record_audit(manifest, cap, auth_result, "BLOCKED", outcome, corr_id)
            return outcome

        # 5. Rate limiter gate
        try:
            self.rate_limiter.acquire(
                integration_id=integration_id,
                tool_name=cap.tool_name,
                provider_limit=manifest.rate_limit_per_minute,
                tool_limit=cap.rate_limit_per_minute,
                max_concurrent=manifest.max_concurrent_requests,
            )
        except RateLimitExceededError as exc:
            outcome = NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.RATE_LIMITED,
                error_message=str(exc),
                correlation_id=corr_id,
            )
            self._record_audit(manifest, cap, auth_result, "BLOCKED", outcome, corr_id)
            return outcome

        # 6. Deadline-bounded attempt loop with strict idempotency & non-retry rules
        deadline = float(timeout_override or cap.timeout_seconds or manifest.default_timeout_seconds)
        cancel_event = threading.Event()
        last_outcome: Optional[NormalizedExecutionOutcome] = None

        try:
            attempt = 0
            while True:
                if self._is_emergency_stopped():
                    cancel_event.set()
                    last_outcome = NormalizedExecutionOutcome(
                        success=False,
                        output=None,
                        error_category=ErrorCategory.EMERGENCY_STOP,
                        error_message="EmergencyStop activated during execution.",
                        correlation_id=corr_id,
                    )
                    break

                fut = self._worker_pool.submit(
                    adapter.execute_capability,
                    cap.capability_id,
                    clean_args,
                    config=status.config,
                    credentials=self.credentials,
                    cancel_event=cancel_event,
                    idempotency_key=eff_idem_key,
                )
                try:
                    last_outcome = fut.result(timeout=deadline)
                    last_outcome.correlation_id = corr_id
                except FutureTimeoutError:
                    cancel_event.set()
                    is_uncertain = cap.has_external_effects or not cap.is_idempotent
                    last_outcome = NormalizedExecutionOutcome(
                        success=False,
                        output=None,
                        error_category=ErrorCategory.UNKNOWN_OUTCOME if is_uncertain else ErrorCategory.TIMEOUT,
                        error_message=(
                            f"Execution exceeded {deadline}s deadline; external outcome is UNKNOWN."
                            if is_uncertain
                            else f"Execution timed out after {deadline}s."
                        ),
                        is_unknown_outcome=is_uncertain,
                        is_verified=False,
                        duration_ms=(time.time() - t0) * 1000.0,
                        correlation_id=corr_id,
                    )
                except Exception as exc:
                    last_outcome = NormalizedExecutionOutcome(
                        success=False,
                        output=None,
                        error_category=ErrorCategory.OPERATION_FAILED,
                        error_message=redact_secrets_recursive(str(exc)),
                        duration_ms=(time.time() - t0) * 1000.0,
                        correlation_id=corr_id,
                    )

                if last_outcome.success:
                    self.circuit_breaker.record_success(integration_id)
                    status.last_success_at = utc_now_iso()
                    status.last_error = ""
                    status.last_error_category = ErrorCategory.NONE
                    if status.state in (IntegrationState.DEGRADED, IntegrationState.ERROR, IntegrationState.CONFIGURED):
                        self.registry.transition_state(integration_id, IntegrationState.CONNECTED, health_status="HEALTHY")
                    else:
                        self.repository.save_status(status)
                    break

                if last_outcome.error_category == ErrorCategory.RATE_LIMITED:
                    ra = last_outcome.metadata.get("retry_after_seconds")
                    if ra:
                        self.rate_limiter.set_retry_after(integration_id, float(ra))

                can_retry = self.retry_policy.can_retry(
                    attempt_index=attempt,
                    error_category=last_outcome.error_category,
                    capability=cap,
                    idempotency_key=eff_idem_key,
                )
                if not can_retry:
                    self.circuit_breaker.record_failure(integration_id, last_outcome.error_message)
                    status.last_failure_at = utc_now_iso()
                    status.last_error = redact_secrets_recursive(last_outcome.error_message)
                    status.last_error_category = last_outcome.error_category
                    if status.state == IntegrationState.CONNECTED:
                        self.registry.transition_state(
                            integration_id,
                            IntegrationState.DEGRADED,
                            health_status="DEGRADED",
                            last_error=status.last_error,
                        )
                    else:
                        self.repository.save_status(status)
                    break

                delay = self.retry_policy.compute_delay(
                    attempt, last_outcome.metadata.get("retry_after_seconds")
                )
                attempt += 1
                time.sleep(delay)
        finally:
            self.rate_limiter.release(integration_id)

        assert last_outcome is not None
        last_outcome.duration_ms = round((time.time() - t0) * 1000.0, 2)
        exec_status = (
            "SUCCESS"
            if last_outcome.success
            else ("UNKNOWN_OUTCOME" if last_outcome.is_unknown_outcome else "FAILED")
        )
        self.repository.record_metric(
            tool_name=cap.tool_name,
            integration_id=integration_id,
            success=last_outcome.success,
            unknown_outcome=last_outcome.is_unknown_outcome,
            duration_ms=last_outcome.duration_ms,
            last_error=last_outcome.error_message,
        )
        self._record_audit(manifest, cap, auth_result, exec_status, last_outcome, corr_id)
        return last_outcome

    def execute_as_tool_result(
        self, integration_id: str, capability_id: str, arguments: Dict[str, Any]
    ) -> ToolResult:
        outcome = self.execute(integration_id, capability_id, arguments)
        return ToolResult(
            success=outcome.success,
            output=outcome.output,
            error=None if outcome.success else outcome.error_message,
            execution_time_seconds=outcome.duration_ms / 1000.0,
            is_verified=outcome.is_verified,
            metadata={
                "integration_id": integration_id,
                "capability_id": capability_id,
                "error_category": outcome.error_category.value,
                "is_unknown_outcome": outcome.is_unknown_outcome,
                "correlation_id": outcome.correlation_id,
            },
        )

    def _record_audit(
        self,
        manifest: Any,
        cap: Any,
        auth_result: str,
        exec_status: str,
        outcome: NormalizedExecutionOutcome,
        corr_id: str,
    ) -> None:
        self.events.emit(
            IntegrationAuditEvent(
                integration_id=manifest.integration_id,
                tool_id=cap.tool_name,
                operation_category=cap.operation_category,
                risk_level=cap.risk_level.value,
                authorization_result=auth_result,
                execution_status=exec_status,
                duration_ms=outcome.duration_ms,
                error_category=outcome.error_category.value,
                correlation_id=corr_id,
                details={"error": outcome.error_message} if outcome.error_message else {},
            )
        )
