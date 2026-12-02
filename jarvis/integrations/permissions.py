"""Least-privilege integration permissions and single-use cryptographically bound approvals."""

from __future__ import annotations

import logging
import secrets
import time
from typing import Any, Dict, List, Optional, Set

from jarvis.integrations.exceptions import (
    ApprovalInvalidError,
    ApprovalRequiredError,
    PermissionDeniedError,
)
from jarvis.integrations.models import (
    BoundApproval,
    CapabilitySpec,
    IntegrationManifest,
    IntegrationRiskLevel,
    canonical_args_hash,
)

logger = logging.getLogger("jarvis.integrations.permissions")


class IntegrationPermissionManager:
    """Enforces least-privilege scopes and argument/action-bound single-use user approvals."""

    def __init__(self, security_gate: Optional[Any] = None, default_ttl_seconds: float = 120.0) -> None:
        self.security_gate = security_gate
        self.default_ttl_seconds = float(default_ttl_seconds)
        self._granted_scopes: Dict[str, Set[str]] = {}
        self._approvals: Dict[str, BoundApproval] = {}

    # -------------------------------------------------------------------------
    # Scope / Permission Grants
    # -------------------------------------------------------------------------

    def set_granted_scopes(self, integration_id: str, scopes: List[str]) -> None:
        self._granted_scopes[integration_id] = set(scopes)

    def grant_scope(self, integration_id: str, scope: str) -> None:
        self._granted_scopes.setdefault(integration_id, set()).add(scope)

    def revoke_scope(self, integration_id: str, scope: str) -> None:
        if integration_id in self._granted_scopes:
            self._granted_scopes[integration_id].discard(scope)

    def get_granted_scopes(self, integration_id: str) -> List[str]:
        return sorted(self._granted_scopes.get(integration_id, set()))

    def check_capability_permissions(
        self,
        manifest: IntegrationManifest,
        capability: CapabilitySpec,
    ) -> None:
        """Verify all capability permissions are explicitly granted for this integration."""
        granted = self._granted_scopes.get(manifest.integration_id, set())
        missing = [p for p in capability.required_permissions if p not in granted]
        if missing:
            raise PermissionDeniedError(
                f"Integration '{manifest.integration_id}' tool '{capability.tool_name}' lacks granted scopes: {', '.join(missing)}."
            )

    # -------------------------------------------------------------------------
    # Bound Single-Use Approvals
    # -------------------------------------------------------------------------

    def requires_user_approval(self, capability: CapabilitySpec) -> bool:
        """Determine whether this operation mandates explicit user approval."""
        if capability.requires_approval:
            return True
        return capability.risk_level in (IntegrationRiskLevel.HIGH, IntegrationRiskLevel.CRITICAL)

    def create_bound_approval(
        self,
        *,
        integration_id: str,
        tool_id: str,
        action: str,
        arguments: Dict[str, Any],
        session_id: str = "default",
        user_identity: str = "local_user",
        ttl_seconds: Optional[float] = None,
        reason: str = "User granted bound integration approval",
    ) -> BoundApproval:
        """Issue a single-use approval bound tightly to exact action, tool, arguments, and session."""
        now = time.time()
        ttl = ttl_seconds if ttl_seconds is not None else self.default_ttl_seconds
        token = BoundApproval(
            approval_id=f"iappr_{secrets.token_hex(12)}",
            integration_id=integration_id,
            tool_id=tool_id,
            action=action,
            args_hash=canonical_args_hash(arguments),
            session_id=session_id,
            user_identity=user_identity,
            created_at=now,
            expires_at=now + max(1.0, float(ttl)),
            consumed=False,
            reason=reason,
        )
        self._approvals[token.approval_id] = token
        return token

    def validate_and_consume_approval(
        self,
        *,
        approval_id: str,
        integration_id: str,
        tool_id: str,
        action: str,
        arguments: Dict[str, Any],
        session_id: str = "default",
        user_identity: str = "local_user",
    ) -> BoundApproval:
        """Strictly validate binding, expiry, and single-use replay prevention."""
        if not approval_id or approval_id not in self._approvals:
            raise ApprovalInvalidError("Invalid or unknown integration approval token.")

        appr = self._approvals[approval_id]
        if appr.consumed:
            raise ApprovalInvalidError(f"Approval token '{approval_id}' was already used (replay blocked).")
        if appr.is_expired():
            raise ApprovalInvalidError(f"Approval token '{approval_id}' has expired.")

        if appr.integration_id != integration_id or appr.tool_id != tool_id or appr.action != action:
            raise ApprovalInvalidError(
                "Approval mismatch: integration, tool, or action changed after approval."
            )
        if appr.args_hash != canonical_args_hash(arguments):
            raise ApprovalInvalidError(
                "Approval mismatch: tool arguments changed after approval was granted."
            )
        if appr.session_id != session_id or appr.user_identity != user_identity:
            raise ApprovalInvalidError("Approval mismatch: session or user identity differs.")

        appr.consumed = True
        appr.consumed_at = time.time()
        return appr

    def check_or_require_approval(
        self,
        *,
        capability: CapabilitySpec,
        integration_id: str,
        arguments: Dict[str, Any],
        approval_id: Optional[str] = None,
        session_id: str = "default",
        user_identity: str = "local_user",
    ) -> Optional[BoundApproval]:
        """Enforce bound approval when required by capability risk/policy."""
        if not self.requires_user_approval(capability):
            return None

        if not approval_id:
            raise ApprovalRequiredError(
                f"Explicit user approval required for {capability.risk_level.value} action "
                f"'{capability.tool_name}' on '{integration_id}'."
            )

        return self.validate_and_consume_approval(
            approval_id=approval_id,
            integration_id=integration_id,
            tool_id=capability.tool_name,
            action=capability.capability_id,
            arguments=arguments,
            session_id=session_id,
            user_identity=user_identity,
        )
