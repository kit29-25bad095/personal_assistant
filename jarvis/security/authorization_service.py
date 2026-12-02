"""Central Authorization Service unifying T1-T10 enforcement, bound approvals, sessions, and audit logs."""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from jarvis.agent.tool_registry import RiskLevel
from jarvis.memory.database import DatabaseManager
from jarvis.security.approval_manager import UnifiedApprovalManager
from jarvis.security.exceptions import ApprovalRequiredSecurityError, AuthorizationDeniedError
from jarvis.security.models import (
    AuthorizationDecision,
    AuthorizationRequest,
    SecurityDecisionType,
    SubjectContext,
    UnifiedApprovalToken,
    UnifiedRiskLevel,
)
from jarvis.security.permission_manager import SecurityPermissionManager
from jarvis.security.policy_engine import SecurityPolicyEngine
from jarvis.security.security_repository import SecurityRepository
from jarvis.security.session_security import SessionSecurityManager

logger = logging.getLogger("jarvis.security.authorization_service")


def map_tool_risk_to_unified(risk: Any, permission_required: bool = False) -> UnifiedRiskLevel:
    raw = getattr(risk, "value", str(risk)).lower()
    if raw == "read_only":
        return UnifiedRiskLevel.READ_ONLY
    if raw == "reversible":
        return UnifiedRiskLevel.LOW
    if raw in ("external_network",):
        return UnifiedRiskLevel.MEDIUM
    if raw in ("file_deletion", "high"):
        return UnifiedRiskLevel.HIGH
    if raw == "system_config":
        return UnifiedRiskLevel.HIGH if permission_required else UnifiedRiskLevel.MEDIUM
    if raw == "critical":
        return UnifiedRiskLevel.CRITICAL
    return UnifiedRiskLevel.MEDIUM


class CentralAuthorizationService:
    """Single enforcement & auditing gateway across ToolRegistry, Orchestrator, Computer, T6, T7, T8, T10."""

    def __init__(
        self,
        *,
        db: Optional[DatabaseManager] = None,
        emergency_stop: Optional[Any] = None,
        security_gate: Optional[Any] = None,
    ) -> None:
        self.db = db or DatabaseManager()
        self.security_gate = security_gate
        self.sessions = SessionSecurityManager()
        self.permissions = SecurityPermissionManager()
        self.approvals = UnifiedApprovalManager()
        self.repository = SecurityRepository(self.db)
        self.engine = SecurityPolicyEngine(
            sessions=self.sessions,
            permissions=self.permissions,
            approvals=self.approvals,
            emergency_stop=emergency_stop,
        )

    def authorize(
        self,
        subject: SubjectContext,
        request: AuthorizationRequest,
        *,
        raise_on_deny: bool = False,
        correlation_id: Optional[str] = None,
    ) -> AuthorizationDecision:
        """Evaluate request via fail-closed policy engine and append tamper-evident audit entry."""
        try:
            decision = self.engine.evaluate(subject, request)
        except Exception as exc:
            # Fail closed on internal security engine exception
            decision = AuthorizationDecision(
                decision_id="sdec_fail_closed",
                decision=SecurityDecisionType.DENY,
                subject_id=subject.subject_id,
                session_id=subject.session_id,
                action=request.action,
                resource=request.resource,
                tool_id=request.tool_name or request.action,
                integration_id=request.integration_id,
                risk_level=UnifiedRiskLevel.CRITICAL,
                policy_rule="FAIL_CLOSED_EXCEPTION",
                reason=f"Authorization subsystem error (fail-closed): {exc}",
            )

        self.repository.append_audit(
            session_id=subject.session_id,
            subject=f"{subject.subject_type}:{subject.subject_id}",
            tool=decision.tool_id,
            integration=decision.integration_id,
            action=decision.action,
            resource=decision.resource,
            risk_level=decision.risk_level.value,
            policy_decision=decision.decision.value,
            approval_ref=request.approval_token or "",
            execution_result="ALLOWED" if decision.allowed else "BLOCKED",
            failure_reason="" if decision.allowed else decision.reason,
            correlation_id=correlation_id or decision.decision_id,
        )

        if raise_on_deny and not decision.allowed:
            if decision.decision in (
                SecurityDecisionType.REQUIRE_APPROVAL,
                SecurityDecisionType.REQUIRE_REAUTHENTICATION,
            ):
                raise ApprovalRequiredSecurityError(decision.prompt_text or decision.reason)
            raise AuthorizationDeniedError(decision.reason)

        return decision

    def issue_approval(
        self,
        *,
        session_id: str = "default",
        subject_id: str = "local_user",
        action: str,
        tool_id: str,
        integration_id: str = "",
        resource: str = "",
        arguments: Optional[Dict[str, Any]] = None,
        risk_level: UnifiedRiskLevel = UnifiedRiskLevel.HIGH,
        plan_id: str = "",
        plan_version: int = 1,
        task_id: str = "",
        ttl_seconds: float = 120.0,
    ) -> UnifiedApprovalToken:
        subj = SubjectContext(
            session_id=session_id,
            subject_id=subject_id,
            plan_id=plan_id,
            plan_version=plan_version,
            task_id=task_id,
        )
        return self.approvals.issue_approval(
            subject=subj,
            action=action,
            tool_id=tool_id,
            integration_id=integration_id,
            resource=resource,
            arguments=arguments,
            risk_level=risk_level,
            ttl_seconds=ttl_seconds,
        )

    def revoke_session(self, session_id: str, reason: str = "User terminated session") -> None:
        self.sessions.terminate_session(session_id)
        revoked_tokens = self.approvals.revoke_session_approvals(session_id, reason=reason)
        for g in self.permissions.list_grants(session_id=session_id):
            self.permissions.revoke_grant(g.grant_id, reason=reason)
        self.repository.append_audit(
            session_id=session_id,
            subject="local_user",
            tool="security",
            integration="security",
            action="session_terminated",
            resource=session_id,
            risk_level=UnifiedRiskLevel.HIGH.value,
            policy_decision=SecurityDecisionType.ALLOW.value,
            execution_result=f"TERMINATED (revoked {revoked_tokens} tokens)",
        )

    def get_security_overview(self, session_id: str = "default") -> Dict[str, Any]:
        sess = self.sessions.get_session(session_id)
        grants = self.permissions.list_grants(session_id=session_id)
        pending = self.approvals.list_pending(session_id=session_id)
        audits = self.repository.list_audits(limit=25)
        denied = [a for a in audits if a["policy_decision"] in ("DENY", "EMERGENCY_STOP", "REQUIRE_APPROVAL")]
        chain_ok, chain_msg = self.repository.verify_audit_chain()
        return {
            "emergency_stopped": self.engine.is_emergency_stopped(),
            "policy_engine_enabled": self.engine.enabled,
            "session_id": session_id,
            "session_active": bool(sess and not sess.terminated and not sess.is_expired()),
            "reauthenticated": bool(sess and sess.is_recently_reauthenticated()),
            "active_grants_count": len(grants),
            "pending_approvals_count": len(pending),
            "recent_denials_count": len(denied),
            "audit_chain_intact": chain_ok,
            "audit_chain_status": chain_msg,
        }
