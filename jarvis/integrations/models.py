"""Typed data models and enumerations for Phase T10 Tool Ecosystem & Integrations."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional


class IntegrationState(str, Enum):
    """Explicit lifecycle states for integrations."""

    DISCOVERED = "DISCOVERED"
    INSTALLED = "INSTALLED"
    DISABLED = "DISABLED"
    CONFIGURED = "CONFIGURED"
    CONNECTED = "CONNECTED"
    DEGRADED = "DEGRADED"
    ERROR = "ERROR"
    DISCONNECTED = "DISCONNECTED"
    UNINSTALLED = "UNINSTALLED"


class IntegrationRiskLevel(str, Enum):
    """Fine-grained integration capability risk tiers."""

    READ_ONLY = "READ_ONLY"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class AuthType(str, Enum):
    """Supported authentication mechanisms."""

    NONE = "NONE"
    LOCAL_TRUSTED = "LOCAL_TRUSTED"
    API_KEY = "API_KEY"
    OAUTH2_PKCE = "OAUTH2_PKCE"
    WEBHOOK_SECRET = "WEBHOOK_SECRET"


class NetworkRequirement(str, Enum):
    """Network connectivity requirements declaring offline capability."""

    OFFLINE = "OFFLINE"
    LOCALHOST_ONLY = "LOCALHOST_ONLY"
    EXTERNAL_OPTIONAL = "EXTERNAL_OPTIONAL"


class ErrorCategory(str, Enum):
    """Normalized integration error classification."""

    NONE = "NONE"
    AUTHENTICATION_FAILURE = "AUTHENTICATION_FAILURE"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    RATE_LIMITED = "RATE_LIMITED"
    NETWORK_UNAVAILABLE = "NETWORK_UNAVAILABLE"
    TIMEOUT = "TIMEOUT"
    INVALID_REQUEST = "INVALID_REQUEST"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    INVALID_RESPONSE = "INVALID_RESPONSE"
    OPERATION_FAILED = "OPERATION_FAILED"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"
    EMERGENCY_STOP = "EMERGENCY_STOP"


class CircuitState(str, Enum):
    """Circuit breaker states protecting assistant responsiveness."""

    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_args_hash(arguments: Dict[str, Any]) -> str:
    """Produce a deterministic SHA-256 hash binding arguments to an approval token."""
    serialized = json.dumps(arguments or {}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


@dataclass
class CapabilitySpec:
    """Declaration of a single tool/operation exposed by an integration."""

    capability_id: str
    tool_name: str
    description: str
    operation_category: str = "read"  # read | write | delete | execute | external_message
    risk_level: IntegrationRiskLevel = IntegrationRiskLevel.READ_ONLY
    required_permissions: List[str] = field(default_factory=list)
    input_schema: Dict[str, Any] = field(default_factory=dict)
    output_schema: Dict[str, Any] = field(default_factory=dict)
    is_idempotent: bool = True
    is_reversible: bool = True
    has_external_effects: bool = False
    requires_approval: bool = False
    timeout_seconds: float = 10.0
    rate_limit_per_minute: int = 30
    version: str = "1.0.0"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "capability_id": self.capability_id,
            "tool_name": self.tool_name,
            "description": self.description,
            "operation_category": self.operation_category,
            "risk_level": self.risk_level.value,
            "required_permissions": list(self.required_permissions),
            "input_schema": dict(self.input_schema),
            "output_schema": dict(self.output_schema),
            "is_idempotent": self.is_idempotent,
            "is_reversible": self.is_reversible,
            "has_external_effects": self.has_external_effects,
            "requires_approval": self.requires_approval,
            "timeout_seconds": self.timeout_seconds,
            "rate_limit_per_minute": self.rate_limit_per_minute,
            "version": self.version,
        }


@dataclass
class IntegrationManifest:
    """Declarative metadata and safety contract for an integration."""

    integration_id: str
    display_name: str
    description: str
    version: str
    provider: str
    required_permissions: List[str] = field(default_factory=list)
    capabilities: List[CapabilitySpec] = field(default_factory=list)
    required_config_keys: List[str] = field(default_factory=list)
    auth_type: AuthType = AuthType.NONE
    network_requirement: NetworkRequirement = NetworkRequirement.OFFLINE
    offline_capable: bool = True
    risk_level: IntegrationRiskLevel = IntegrationRiskLevel.LOW
    default_timeout_seconds: float = 10.0
    rate_limit_per_minute: int = 60
    max_concurrent_requests: int = 2
    health_check_strategy: str = "probe"
    min_jarvis_version: str = "1.0.0"
    supported_platforms: List[str] = field(default_factory=lambda: ["windows"])
    is_builtin: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "integration_id": self.integration_id,
            "display_name": self.display_name,
            "description": self.description,
            "version": self.version,
            "provider": self.provider,
            "required_permissions": list(self.required_permissions),
            "capabilities": [c.to_dict() for c in self.capabilities],
            "required_config_keys": list(self.required_config_keys),
            "auth_type": self.auth_type.value,
            "network_requirement": self.network_requirement.value,
            "offline_capable": self.offline_capable,
            "risk_level": self.risk_level.value,
            "default_timeout_seconds": self.default_timeout_seconds,
            "rate_limit_per_minute": self.rate_limit_per_minute,
            "max_concurrent_requests": self.max_concurrent_requests,
            "health_check_strategy": self.health_check_strategy,
            "min_jarvis_version": self.min_jarvis_version,
            "supported_platforms": list(self.supported_platforms),
            "is_builtin": self.is_builtin,
        }


@dataclass
class IntegrationStatusRecord:
    """Persisted operational state for a registered integration."""

    integration_id: str
    state: IntegrationState = IntegrationState.INSTALLED
    enabled: bool = True
    config: Dict[str, Any] = field(default_factory=dict)  # Never stores secrets
    granted_scopes: List[str] = field(default_factory=list)
    health_status: str = "UNKNOWN"
    last_error: str = ""
    last_error_category: ErrorCategory = ErrorCategory.NONE
    last_success_at: Optional[str] = None
    last_failure_at: Optional[str] = None
    last_health_check_at: Optional[str] = None
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)


@dataclass
class BoundApproval:
    """Single-use approval cryptographically bound to integration, tool, action, args, and session."""

    approval_id: str
    integration_id: str
    tool_id: str
    action: str
    args_hash: str
    session_id: str = "default"
    user_identity: str = "local_user"
    created_at: float = field(default_factory=time.time)
    expires_at: float = field(default_factory=lambda: time.time() + 120.0)
    consumed: bool = False
    consumed_at: Optional[float] = None
    reason: str = ""

    def is_expired(self, now: Optional[float] = None) -> bool:
        return (now if now is not None else time.time()) > self.expires_at


@dataclass
class ExecutionMetrics:
    """Per-tool runtime observability metrics."""

    tool_name: str
    integration_id: str
    total_calls: int = 0
    success_count: int = 0
    failure_count: int = 0
    unknown_outcome_count: int = 0
    total_duration_ms: float = 0.0
    last_error: str = ""
    last_executed_at: Optional[str] = None

    @property
    def avg_duration_ms(self) -> float:
        return round(self.total_duration_ms / self.total_calls, 2) if self.total_calls > 0 else 0.0


@dataclass
class NormalizedExecutionOutcome:
    """Standardized result produced by integration adapters and execution pipeline."""

    success: bool
    output: Any
    error_category: ErrorCategory = ErrorCategory.NONE
    error_message: str = ""
    is_unknown_outcome: bool = False
    is_verified: bool = True
    duration_ms: float = 0.0
    correlation_id: str = field(default_factory=lambda: f"corr_{uuid.uuid4().hex[:12]}")
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class HealthReport:
    """Result of an integration health probe or connection test."""

    integration_id: str
    healthy: bool
    state: IntegrationState
    message: str
    latency_ms: float = 0.0
    checked_at: str = field(default_factory=utc_now_iso)
    details: Dict[str, Any] = field(default_factory=dict)
