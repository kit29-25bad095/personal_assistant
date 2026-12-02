"""Fine-grained approval lifecycle, cryptographic token binding, and SecurityGate integration."""

from __future__ import annotations

import logging
import secrets
import time
from typing import Any, Dict, Optional

from jarvis.automation.permissions import SecurityGate
from jarvis.execution.execution_events import ExecutionEventEmitter, ExecutionEventType
from jarvis.execution.execution_exceptions import (
    ApprovalExpiredError,
    ApprovalMismatchError,
    ApprovalReusedError,
    ExecutionAuthorizationError,
)
from jarvis.execution.execution_models import (
    ApprovalRequestRecord,
    StepExecutionRecord,
    TaskExecutionRecord,
)
from jarvis.execution.execution_repository import ExecutionRepository

logger = logging.getLogger("jarvis.execution.authorization")


class ExecutionAuthorizer:
    """Manages authorization gates, approval tokens, and SecurityGate integration."""

    def __init__(
        self,
        security_gate: SecurityGate,
        repository: ExecutionRepository,
        events: ExecutionEventEmitter,
        default_timeout_seconds: float = 60.0,
        authorization_service: Optional[Any] = None,
    ) -> None:
        self.security_gate = security_gate
        self.repository = repository
        self.events = events
        self.default_timeout_seconds = default_timeout_seconds
        self.authorization_service = authorization_service

    def check_authorization(
        self,
        task: TaskExecutionRecord,
        step: StepExecutionRecord,
        tool_name: str,
        tool_input: Dict[str, Any],
    ) -> bool:
        """Verify whether an action is pre-authorized or requires explicit user approval."""
        # If already explicitly approved for this token
        if step.approval_granted and step.approval_token:
            approval = self.repository.get_approval_request(step.approval_token)
            if approval and approval.status == "APPROVED" and not approval.used:
                return True

        # If step metadata or risk level mandates approval
        if step.requires_approval:
            return False

        # Check central Phase T11 policy engine when attached (fail-closed)
        if self.authorization_service is not None:
            from jarvis.security.models import AuthorizationRequest, SubjectContext, UnifiedRiskLevel

            raw_risk = (step.metadata or {}).get("risk_level", "HIGH")
            try:
                declared = UnifiedRiskLevel(str(getattr(raw_risk, "value", raw_risk)).upper())
            except Exception:
                declared = UnifiedRiskLevel.HIGH

            subj = SubjectContext(
                session_id="default",
                subject_id="t6_executor",
                subject_type="autonomous_task",
                plan_id=task.plan_id,
                plan_version=task.plan_version,
                task_id=task.task_id,
            )
            req = AuthorizationRequest(
                action=tool_name or step.title,
                tool_name=tool_name,
                resource=str(tool_input.get("path") or tool_input.get("app") or ""),
                arguments=tool_input,
                declared_risk=declared,
                is_background=False,
                metadata={"requires_approval": bool(step.requires_approval)},
            )
            dec = self.authorization_service.authorize(subj, req)
            if not dec.allowed:
                return False

        # Check if SecurityGate requires confirmation
        if not self.security_gate.require_confirmation:
            return True

        return True

    def create_approval_request(
        self,
        task: TaskExecutionRecord,
        step: StepExecutionRecord,
        action_description: str,
        risk_level: str,
        expected_consequence: str,
        timeout_seconds: Optional[float] = None,
    ) -> ApprovalRequestRecord:
        """Generate and persist a cryptographically bound approval token."""
        token = f"appr_{secrets.token_hex(16)}"
        timeout = timeout_seconds or self.default_timeout_seconds

        record = ApprovalRequestRecord(
            token=token,
            task_id=task.task_id,
            step_id=step.step_id,
            plan_id=task.plan_id,
            plan_version=task.plan_version,
            tool_name=step.tool_name or "",
            tool_input=step.tool_input,
            action_description=action_description,
            risk_level=risk_level,
            expected_consequence=expected_consequence,
            created_at=time.time(),
            timeout_seconds=timeout,
            status="PENDING",
            decision_timestamp=None,
            decision_reason=None,
            used=False,
        )

        step.approval_token = token
        task.pending_approval_token = token
        task.requires_approval = True

        self.repository.save_approval_request(record)
        self.repository.save_step(step)
        self.repository.save_task(task)

        self.events.emit(
            event_type=ExecutionEventType.APPROVAL_REQUESTED,
            task_id=task.task_id,
            step_id=step.step_id,
            payload={
                "token": token,
                "tool_name": step.tool_name,
                "risk_level": risk_level,
                "action_description": action_description,
                "expected_consequence": expected_consequence,
                "timeout_seconds": timeout,
            },
        )
        logger.info(f"Created approval request '{token}' for step '{step.step_id}' in task '{task.task_id}'.")
        return record

    def grant_approval(self, token: str, reason: str = "User confirmed via interface") -> ApprovalRequestRecord:
        """Explicitly approve a pending request."""
        approval = self.repository.get_approval_request(token)
        if not approval:
            raise ExecutionAuthorizationError(f"Approval request '{token}' does not exist.")

        if approval.used:
            raise ApprovalReusedError(f"Approval token '{token}' has already been consumed.")

        if approval.is_expired():
            approval.status = "EXPIRED"
            self.repository.save_approval_request(approval)
            self.events.emit(
                event_type=ExecutionEventType.APPROVAL_EXPIRED,
                task_id=approval.task_id,
                step_id=approval.step_id,
                payload={"token": token},
            )
            raise ApprovalExpiredError(f"Approval token '{token}' has expired.")

        approval.status = "APPROVED"
        approval.decision_timestamp = time.time()
        approval.decision_reason = reason
        self.repository.save_approval_request(approval)

        self.events.emit(
            event_type=ExecutionEventType.APPROVAL_GRANTED,
            task_id=approval.task_id,
            step_id=approval.step_id,
            payload={"token": token, "reason": reason},
        )
        logger.info(f"Approval granted for token '{token}' on step '{approval.step_id}'.")
        return approval

    def reject_approval(self, token: str, reason: str = "User rejected via interface") -> ApprovalRequestRecord:
        """Explicitly reject a pending approval request."""
        approval = self.repository.get_approval_request(token)
        if not approval:
            raise ExecutionAuthorizationError(f"Approval request '{token}' does not exist.")

        approval.status = "REJECTED"
        approval.decision_timestamp = time.time()
        approval.decision_reason = reason
        self.repository.save_approval_request(approval)

        self.events.emit(
            event_type=ExecutionEventType.APPROVAL_REJECTED,
            task_id=approval.task_id,
            step_id=approval.step_id,
            payload={"token": token, "reason": reason},
        )
        logger.info(f"Approval rejected for token '{token}' on step '{approval.step_id}'.")
        return approval

    def consume_approval(
        self,
        token: str,
        task: TaskExecutionRecord,
        step: StepExecutionRecord,
    ) -> None:
        """Validate, verify bindings, and consume an approval token upon step execution."""
        approval = self.repository.get_approval_request(token)
        if not approval:
            raise ExecutionAuthorizationError(f"Approval token '{token}' not found.")

        if approval.used:
            raise ApprovalReusedError(f"Approval token '{token}' was already used.")

        if approval.status != "APPROVED":
            raise ExecutionAuthorizationError(
                f"Approval token '{token}' is in state '{approval.status}', not 'APPROVED'."
            )

        if approval.is_expired():
            approval.status = "EXPIRED"
            self.repository.save_approval_request(approval)
            raise ApprovalExpiredError(f"Approval token '{token}' expired before execution.")

        # Strict parameter, argument digest, and plan version binding
        if approval.task_id != task.task_id:
            raise ApprovalMismatchError("Approval task ID mismatch.")
        if approval.step_id != step.step_id:
            raise ApprovalMismatchError("Approval step ID mismatch.")
        if approval.plan_id != task.plan_id or approval.plan_version != task.plan_version:
            raise ApprovalMismatchError("Approval plan version mismatch.")

        from jarvis.security.models import canonical_args_digest

        if canonical_args_digest(approval.tool_input) != canonical_args_digest(step.tool_input):
            raise ApprovalMismatchError("Approval arguments tampering detected: step input changed after approval.")

        # Bind single-use central UnifiedApprovalToken for downstream ToolRegistry verification
        if self.authorization_service is not None and step.tool_name:
            from jarvis.security.models import UnifiedRiskLevel

            risk_val = str(step.metadata.get("risk_level") or "HIGH").upper()
            try:
                u_risk = UnifiedRiskLevel(risk_val)
            except ValueError:
                u_risk = UnifiedRiskLevel.HIGH
            utok = self.authorization_service.issue_approval(
                session_id="default",
                subject_id="t6_executor",
                action=step.tool_name,
                tool_id=step.tool_name,
                resource=str(step.tool_input.get("path") or step.tool_input.get("app") or ""),
                arguments=step.tool_input,
                risk_level=u_risk,
                plan_id=task.plan_id,
                plan_version=task.plan_version,
                task_id=task.task_id,
            )
            step.metadata["_central_approval_token"] = utok.token_id

        approval.used = True
        self.repository.save_approval_request(approval)
        step.approval_granted = True
        task.pending_approval_token = None
        task.requires_approval = False
        self.repository.save_step(step)
        self.repository.save_task(task)
        logger.debug(f"Consumed approval token '{token}' for step '{step.step_id}'.")
