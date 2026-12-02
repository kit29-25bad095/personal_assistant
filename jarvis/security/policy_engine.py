"""Deterministic Central Security Policy Engine evaluating every JARVIS operation (fail-closed)."""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Optional

from jarvis.security.approval_manager import UnifiedApprovalManager, format_clear_confirmation_prompt
from jarvis.security.exceptions import SessionSecurityError, TokenSecurityError
from jarvis.security.models import (
    AuthorizationDecision,
    AuthorizationRequest,
    SecurityDecisionType,
    SubjectContext,
    UnifiedRiskLevel,
)
from jarvis.security.permission_manager import SecurityPermissionManager
from jarvis.security.risk_classifier import UnifiedRiskClassifier
from jarvis.security.secret_detection import detect_prompt_injection, detect_secret_in_text
from jarvis.security.session_security import SessionSecurityManager


class SecurityPolicyEngine:
    """Single source of truth for deterministic authorization decisions (fail-closed)."""

    def __init__(
        self,
        *,
        sessions: SessionSecurityManager,
        permissions: SecurityPermissionManager,
        approvals: UnifiedApprovalManager,
        emergency_stop: Optional[Any] = None,
    ) -> None:
        self.sessions = sessions
        self.permissions = permissions
        self.approvals = approvals
        self.emergency_stop = emergency_stop
        self.enabled = True
        self._lock = threading.RLock()

    def is_emergency_stopped(self) -> bool:
        if self.emergency_stop is None:
            return False
        for attr in ("is_stopped", "is_triggered"):
            val = getattr(self.emergency_stop, attr, None)
            if val is not None:
                return bool(val()) if callable(val) else bool(val)
        return False

    def evaluate(
        self,
        subject: SubjectContext,
        request: AuthorizationRequest,
    ) -> AuthorizationDecision:
        """Deterministically evaluate subject + action + resource + arguments + risk."""
        dec_id = f"sdec_{uuid.uuid4().hex[:12]}"
        tool_id = request.tool_name or request.action

        def _make(
            dec: SecurityDecisionType,
            risk: UnifiedRiskLevel,
            rule: str,
            reason: str,
            *,
            expires_at: Optional[float] = None,
            requires_reauth: bool = False,
            prompt_text: str = "",
        ) -> AuthorizationDecision:
            return AuthorizationDecision(
                decision_id=dec_id,
                decision=dec,
                subject_id=subject.subject_id,
                session_id=subject.session_id,
                action=request.action,
                resource=request.resource,
                tool_id=tool_id,
                integration_id=request.integration_id,
                risk_level=risk,
                policy_rule=rule,
                reason=reason,
                expires_at=expires_at,
                requires_reauth=requires_reauth,
                prompt_text=prompt_text,
            )

        # Fail-closed check if policy engine explicitly disabled/faulted
        if not self.enabled:
            return _make(
                SecurityDecisionType.DENY,
                UnifiedRiskLevel.CRITICAL,
                "FAIL_CLOSED_UNAVAILABLE",
                "Central SecurityPolicyEngine unavailable; failing closed.",
            )

        # 1. Compute semantic risk upfront (never trust AI-downgraded risk)
        risk = UnifiedRiskClassifier.classify(
            action=request.action,
            tool_name=request.tool_name,
            arguments=request.arguments,
            declared_risk=request.declared_risk,
            unknown_operation=request.unknown_operation,
        )

        # 2. EmergencyStop takes absolute priority (except reading/triggering emergency stop itself)
        if self.is_emergency_stopped() and request.action not in (
            "desktop_stop_automation",
            "emergency_stop",
            "security_status",
        ):
            return _make(
                SecurityDecisionType.EMERGENCY_STOP,
                risk,
                "EMERGENCY_STOP_ACTIVE",
                "EmergencyStop is active; execution denied.",
            )

        # 3. Validate session state (terminated / idle expired -> DENY)
        try:
            sess = self.sessions.ensure_active(subject.session_id, touch=not request.is_background)
        except SessionSecurityError as exc:
            return _make(
                SecurityDecisionType.DENY,
                risk,
                "SESSION_INVALID",
                str(exc),
            )

        # 4. Reject plaintext secrets or prompt-injection override attempts inside tool arguments
        for k, v in (request.arguments or {}).items():
            if str(k).startswith("_"):
                continue
            sv = str(v)
            sec_hit = detect_secret_in_text(sv)
            if sec_hit:
                return _make(
                    SecurityDecisionType.DENY,
                    UnifiedRiskLevel.CRITICAL,
                    "SECRET_EXPOSURE_BLOCKED",
                    f"Blocked secret pattern ({sec_hit}) inside parameter '{k}'.",
                )
            if (request.requested_by_ai or subject.subject_type == "ai_model") and detect_prompt_injection(sv):
                return _make(
                    SecurityDecisionType.DENY,
                    UnifiedRiskLevel.HIGH,
                    "INJECTION_ARGUMENT_BLOCKED",
                    f"Blocked prompt-injection instruction inside AI-supplied parameter '{k}'.",
                )

        # 5. Autonomous / Monitoring / Scheduled restrictions (Stage 10)
        if subject.subject_type == "monitoring_advisory" and risk in (
            UnifiedRiskLevel.MEDIUM,
            UnifiedRiskLevel.HIGH,
            UnifiedRiskLevel.CRITICAL,
        ):
            return _make(
                SecurityDecisionType.DENY,
                risk,
                "MONITORING_ADVISORY_ONLY",
                "T8 proactive monitoring cannot independently execute state-changing or high-risk actions.",
            )

        # Background / scheduled tasks cannot inherit interactive grants when explicit scopes are checked
        for scope in request.required_scopes:
            if not self.permissions.has_permission(
                session_id=subject.session_id,
                scope=scope,
                resource=request.resource or "*",
                is_background=(request.is_background or subject.subject_type == "scheduled_job"),
            ):
                return _make(
                    SecurityDecisionType.DENY,
                    risk,
                    "MISSING_OR_REVOKED_SCOPE",
                    f"Subject '{subject.subject_id}' lacks active scope '{scope}' (background={request.is_background}).",
                )

        # 6. Unknown operations never pass silently
        if request.unknown_operation and not request.approval_token:
            prompt = format_clear_confirmation_prompt(
                action=request.action,
                tool_name=request.tool_name,
                resource=request.resource,
                risk_level=risk,
                arguments=request.arguments,
            )
            return _make(
                SecurityDecisionType.REQUIRE_APPROVAL,
                risk,
                "UNKNOWN_OPERATION_GATED",
                f"Unknown operation '{tool_id}' blocked pending explicit authorization.",
                prompt_text=prompt,
            )

        # 7. Approval / Step-Up Verification Gate for HIGH, CRITICAL, or explicitly gated actions
        needs_approval = bool(
            risk in (UnifiedRiskLevel.HIGH, UnifiedRiskLevel.CRITICAL)
            or request.metadata.get("permission_required")
            or request.metadata.get("requires_approval")
        )
        if needs_approval:
            if request.approval_token:
                try:
                    tok = self.approvals.validate_and_consume(
                        token_id=request.approval_token,
                        subject=subject,
                        action=request.action,
                        tool_id=tool_id,
                        integration_id=request.integration_id,
                        resource=request.resource,
                        arguments=request.arguments,
                    )
                    # CRITICAL operations initiated via voice alone also check step-up / reauthentication
                    if risk == UnifiedRiskLevel.CRITICAL and subject.is_voice and not (
                        request.reauthenticated or sess.is_recently_reauthenticated()
                    ):
                        return _make(
                            SecurityDecisionType.REQUIRE_REAUTHENTICATION,
                            risk,
                            "VOICE_CRITICAL_STEPUP_REQUIRED",
                            "CRITICAL actions triggered via voice require explicit desktop step-up confirmation.",
                            requires_reauth=True,
                            prompt_text=tok.description,
                        )
                    return _make(
                        SecurityDecisionType.ALLOW,
                        risk,
                        "BOUND_APPROVAL_CONSUMED",
                        f"Authorized with single-use bound approval token '{tok.token_id}'.",
                    )
                except TokenSecurityError as exc:
                    return _make(
                        SecurityDecisionType.DENY,
                        risk,
                        "INVALID_OR_TAMPERED_APPROVAL",
                        str(exc),
                    )

            # No approval token supplied -> reject CRITICAL voice or require explicit approval
            prompt = format_clear_confirmation_prompt(
                action=request.action,
                tool_name=request.tool_name,
                resource=request.resource,
                risk_level=risk,
                arguments=request.arguments,
            )
            if risk == UnifiedRiskLevel.CRITICAL and subject.is_voice and not request.reauthenticated:
                return _make(
                    SecurityDecisionType.REQUIRE_REAUTHENTICATION,
                    risk,
                    "CRITICAL_REAUTH_REQUIRED",
                    "CRITICAL operation requires explicit non-voice confirmation and step-up verification.",
                    requires_reauth=True,
                    prompt_text=prompt,
                )
            return _make(
                SecurityDecisionType.REQUIRE_APPROVAL,
                risk,
                "EXPLICIT_APPROVAL_REQUIRED",
                f"{risk.value} action '{tool_id}' requires explicit user approval.",
                prompt_text=prompt,
            )

        # 8. READ_ONLY / LOW / approved MEDIUM operations pass cleanly
        return _make(
            SecurityDecisionType.ALLOW,
            risk,
            "POLICY_ALLOW_VERIFIED",
            f"Operation '{tool_id}' permitted under {risk.value} policy.",
        )
