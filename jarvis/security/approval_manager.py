"""Unified cryptographic single-use approval binding manager (Stage 4)."""

from __future__ import annotations

import secrets
import threading
import time
from typing import Any, Dict, List, Optional

from jarvis.security.exceptions import TokenSecurityError
from jarvis.security.models import (
    SubjectContext,
    UnifiedApprovalToken,
    UnifiedRiskLevel,
    canonical_args_digest,
)


def format_clear_confirmation_prompt(
    *,
    action: str,
    tool_name: str,
    resource: str,
    risk_level: UnifiedRiskLevel,
    arguments: Dict[str, Any],
) -> str:
    """Format an explicit human-readable approval prompt naming action, resource, and consequence."""
    target = resource or str(arguments.get("path") or arguments.get("app") or arguments.get("target") or "target resource")
    irreversible = (
        " This action may be irreversible."
        if risk_level in (UnifiedRiskLevel.HIGH, UnifiedRiskLevel.CRITICAL)
        else ""
    )
    verb = (tool_name or action or "operation").replace("_", " ")
    return (
        f"J.A.R.V.I.S. wants to execute '{verb}' ({risk_level.value}) on '{target}'.{irreversible} "
        "Do you approve?"
    )


class UnifiedApprovalManager:
    """Issues, validates, consumes, and revokes single-use context-bound approval tokens."""

    def __init__(self, default_ttl_seconds: float = 120.0) -> None:
        self.default_ttl_seconds = float(default_ttl_seconds)
        self._lock = threading.RLock()
        self._tokens: Dict[str, UnifiedApprovalToken] = {}

    def issue_approval(
        self,
        *,
        subject: SubjectContext,
        action: str,
        tool_id: str,
        integration_id: str = "",
        resource: str = "",
        arguments: Optional[Dict[str, Any]] = None,
        risk_level: UnifiedRiskLevel = UnifiedRiskLevel.HIGH,
        ttl_seconds: Optional[float] = None,
        description: str = "",
    ) -> UnifiedApprovalToken:
        now = time.time()
        ttl = max(1.0, float(ttl_seconds or self.default_ttl_seconds))
        clean_args = dict(arguments or {})
        tok = UnifiedApprovalToken(
            token_id=f"uappr_{secrets.token_hex(12)}",
            session_id=subject.session_id,
            subject_id=subject.subject_id,
            tool_id=tool_id or action,
            integration_id=integration_id,
            action=action,
            args_hash=canonical_args_digest(clean_args),
            resource=resource,
            risk_level=risk_level,
            plan_id=subject.plan_id,
            plan_version=int(subject.plan_version),
            task_id=subject.task_id,
            description=description
            or format_clear_confirmation_prompt(
                action=action,
                tool_name=tool_id,
                resource=resource,
                risk_level=risk_level,
                arguments=clean_args,
            ),
            created_at=now,
            expires_at=now + ttl,
        )
        with self._lock:
            self._tokens[tok.token_id] = tok
        return tok

    def validate_and_consume(
        self,
        *,
        token_id: str,
        subject: SubjectContext,
        action: str,
        tool_id: str,
        integration_id: str = "",
        resource: str = "",
        arguments: Optional[Dict[str, Any]] = None,
    ) -> UnifiedApprovalToken:
        """Enforce all 10 binding checks: replay, args, tool, integration, task/plan_version, session, expiry, revocation."""
        with self._lock:
            tok = self._tokens.get(token_id)
            if tok is None:
                raise TokenSecurityError(f"Unknown security approval token '{token_id}'.")
            if tok.revoked:
                raise TokenSecurityError(f"Approval token '{token_id}' was revoked ({tok.revoked_reason}).")
            if tok.consumed:
                raise TokenSecurityError(f"Approval token '{token_id}' already consumed (replay blocked).")
            if tok.is_expired():
                raise TokenSecurityError(f"Approval token '{token_id}' has expired.")
            if tok.session_id != subject.session_id or tok.subject_id != subject.subject_id:
                raise TokenSecurityError("Approval binding violation: session or subject substitution detected.")
            if tok.tool_id != (tool_id or action) or tok.integration_id != integration_id or tok.action != action:
                raise TokenSecurityError("Approval binding violation: tool, integration, or action substituted.")
            if tok.resource != resource:
                raise TokenSecurityError("Approval binding violation: target resource mismatch.")
            if tok.task_id != subject.task_id or tok.plan_id != subject.plan_id or tok.plan_version != int(subject.plan_version):
                raise TokenSecurityError("Approval binding violation: task ID, plan ID, or plan version changed.")
            if tok.args_hash != canonical_args_digest(arguments or {}):
                raise TokenSecurityError("Approval binding violation: arguments modified after approval.")

            tok.consumed = True
            return tok

    def revoke_token(self, token_id: str, reason: str = "User or policy revoked") -> bool:
        with self._lock:
            tok = self._tokens.get(token_id)
            if not tok:
                return False
            tok.revoked = True
            tok.revoked_reason = reason
            return True

    def revoke_session_approvals(self, session_id: str, reason: str = "Session terminated/revoked") -> int:
        count = 0
        with self._lock:
            for tok in self._tokens.values():
                if tok.session_id == session_id and not tok.consumed and not tok.revoked:
                    tok.revoked = True
                    tok.revoked_reason = reason
                    count += 1
        return count

    def list_pending(self, session_id: Optional[str] = None) -> List[UnifiedApprovalToken]:
        now = time.time()
        with self._lock:
            return [
                t
                for t in self._tokens.values()
                if not t.consumed
                and not t.revoked
                and not t.is_expired(now)
                and (session_id is None or t.session_id == session_id)
            ]
