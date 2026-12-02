"""Canonical security data models, decisions, risk levels, sessions, and chained audits."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional


class SecurityDecisionType(str, Enum):
    """Unified authorization outcomes produced by SecurityPolicyEngine."""

    ALLOW = "ALLOW"
    DENY = "DENY"
    REQUIRE_APPROVAL = "REQUIRE_APPROVAL"
    REQUIRE_REAUTHENTICATION = "REQUIRE_REAUTHENTICATION"
    DEFER = "DEFER"
    EMERGENCY_STOP = "EMERGENCY_STOP"


class UnifiedRiskLevel(str, Enum):
    """Consistent 5-tier operational risk taxonomy across all T0-T11 subsystems."""

    READ_ONLY = "READ_ONLY"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


RISK_ORDER: Dict[UnifiedRiskLevel, int] = {
    UnifiedRiskLevel.READ_ONLY: 0,
    UnifiedRiskLevel.LOW: 1,
    UnifiedRiskLevel.MEDIUM: 2,
    UnifiedRiskLevel.HIGH: 3,
    UnifiedRiskLevel.CRITICAL: 4,
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_args_digest(arguments: Dict[str, Any]) -> str:
    """Deterministic SHA-256 hash of canonicalized tool/action arguments."""
    clean = {
        k: v
        for k, v in (arguments or {}).items()
        if not str(k).startswith("_")
    }
    serialized = json.dumps(clean, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


@dataclass
class SubjectContext:
    """Identifies who/what is requesting execution and under which session."""

    session_id: str = "default"
    subject_id: str = "local_user"
    subject_type: str = "user_interactive"  # user_interactive | scheduled_job | monitoring_advisory | autonomous_task | ai_model
    is_voice: bool = False
    is_authenticated: bool = True
    plan_id: str = ""
    plan_version: int = 1
    task_id: str = ""


@dataclass
class AuthorizationRequest:
    """Unified authorization request evaluated at every execution boundary."""

    action: str
    tool_name: str = ""
    integration_id: str = ""
    resource: str = ""
    arguments: Dict[str, Any] = field(default_factory=dict)
    declared_risk: Optional[UnifiedRiskLevel] = None
    required_scopes: List[str] = field(default_factory=list)
    is_background: bool = False
    requested_by_ai: bool = False
    approval_token: Optional[str] = None
    reauthenticated: bool = False
    unknown_operation: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class AuthorizationDecision:
    """Explicit auditable decision emitted by SecurityPolicyEngine."""

    decision_id: str
    decision: SecurityDecisionType
    subject_id: str
    session_id: str
    action: str
    resource: str
    tool_id: str
    integration_id: str
    risk_level: UnifiedRiskLevel
    policy_rule: str
    reason: str
    timestamp: float = field(default_factory=time.time)
    expires_at: Optional[float] = None
    requires_reauth: bool = False
    prompt_text: str = ""

    @property
    def allowed(self) -> bool:
        return self.decision == SecurityDecisionType.ALLOW


@dataclass
class UserSession:
    """Single-user Windows desktop security session with idle timeout and reauth state."""

    session_id: str
    user_identity: str = "local_user"
    created_at: float = field(default_factory=time.time)
    last_active_at: float = field(default_factory=time.time)
    idle_timeout_seconds: float = 3600.0
    terminated: bool = False
    reauthenticated_at: Optional[float] = None
    reauth_ttl_seconds: float = 120.0

    def is_expired(self, now: Optional[float] = None) -> bool:
        cur = now if now is not None else time.time()
        return (cur - self.last_active_at) > self.idle_timeout_seconds

    def is_recently_reauthenticated(self, now: Optional[float] = None) -> bool:
        if self.reauthenticated_at is None:
            return False
        cur = now if now is not None else time.time()
        return (cur - self.reauthenticated_at) <= self.reauth_ttl_seconds


@dataclass
class PermissionGrantRecord:
    """Explicit permission grant (interactive or temporary/background-scoped)."""

    grant_id: str
    session_id: str
    scope: str
    resource_pattern: str = "*"
    allow_background: bool = False
    granted_at: float = field(default_factory=time.time)
    expires_at: Optional[float] = None
    revoked: bool = False
    revoked_reason: str = ""

    def is_active(self, now: Optional[float] = None) -> bool:
        if self.revoked:
            return False
        cur = now if now is not None else time.time()
        if self.expires_at is not None and cur > self.expires_at:
            return False
        return True


@dataclass
class UnifiedApprovalToken:
    """Single-use cryptographic approval bound tightly to full execution context."""

    token_id: str
    session_id: str
    subject_id: str
    tool_id: str
    integration_id: str
    action: str
    args_hash: str
    resource: str
    risk_level: UnifiedRiskLevel
    plan_id: str = ""
    plan_version: int = 1
    task_id: str = ""
    description: str = ""
    created_at: float = field(default_factory=time.time)
    expires_at: float = field(default_factory=lambda: time.time() + 120.0)
    consumed: bool = False
    revoked: bool = False
    revoked_reason: str = ""

    def is_expired(self, now: Optional[float] = None) -> bool:
        return (now if now is not None else time.time()) > self.expires_at


@dataclass
class SecurityAuditRecord:
    """Hash-chained security audit entry."""

    event_id: str
    timestamp: float
    session_id: str
    subject: str
    tool: str
    integration: str
    action: str
    resource: str
    risk_level: str
    policy_decision: str
    approval_ref: str
    execution_result: str
    failure_reason: str
    correlation_id: str
    prev_hash: str
    entry_hash: str

    @staticmethod
    def compute_hash(
        *,
        event_id: str,
        timestamp: float,
        session_id: str,
        subject: str,
        tool: str,
        integration: str,
        action: str,
        resource: str,
        risk_level: str,
        policy_decision: str,
        approval_ref: str,
        execution_result: str,
        failure_reason: str,
        correlation_id: str,
        prev_hash: str,
    ) -> str:
        payload = "|".join(
            [
                event_id,
                f"{timestamp:.6f}",
                session_id,
                subject,
                tool,
                integration,
                action,
                resource,
                risk_level,
                policy_decision,
                approval_ref,
                execution_result,
                failure_reason,
                correlation_id,
                prev_hash,
            ]
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
