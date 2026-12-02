"""Unified Phase T11 Central Security, Permissions, Approval Binding, and Chained Audit Subsystem."""

from jarvis.security.approval_manager import UnifiedApprovalManager, format_clear_confirmation_prompt
from jarvis.security.authorization_service import CentralAuthorizationService, map_tool_risk_to_unified
from jarvis.security.exceptions import (
    ApprovalRequiredSecurityError,
    AuditIntegrityError,
    AuthorizationDeniedError,
    JarvisSecurityError,
    PathSecurityError,
    ProcessSecurityError,
    SecretExposureError,
    SessionSecurityError,
    TokenSecurityError,
)
from jarvis.security.models import (
    AuthorizationDecision,
    AuthorizationRequest,
    PermissionGrantRecord,
    SecurityAuditRecord,
    SecurityDecisionType,
    SubjectContext,
    UnifiedApprovalToken,
    UnifiedRiskLevel,
    UserSession,
)
from jarvis.security.path_security import validate_approved_path
from jarvis.security.permission_manager import SecurityPermissionManager
from jarvis.security.policy_engine import SecurityPolicyEngine
from jarvis.security.risk_classifier import UnifiedRiskClassifier
from jarvis.security.secret_detection import (
    detect_prompt_injection,
    detect_secret_in_text,
    neutralize_untrusted_text,
    redact_data,
    redact_text,
    wrap_untrusted_content,
)
from jarvis.security.security_repository import SecurityRepository
from jarvis.security.session_security import SessionSecurityManager

__all__ = [
    "ApprovalRequiredSecurityError",
    "AuditIntegrityError",
    "AuthorizationDecision",
    "AuthorizationDeniedError",
    "AuthorizationRequest",
    "CentralAuthorizationService",
    "JarvisSecurityError",
    "PathSecurityError",
    "PermissionGrantRecord",
    "ProcessSecurityError",
    "SecretExposureError",
    "SecurityAuditRecord",
    "SecurityDecisionType",
    "SecurityPermissionManager",
    "SecurityPolicyEngine",
    "SecurityRepository",
    "SessionSecurityError",
    "SessionSecurityManager",
    "SubjectContext",
    "TokenSecurityError",
    "UnifiedApprovalManager",
    "UnifiedApprovalToken",
    "UnifiedRiskClassifier",
    "UnifiedRiskLevel",
    "UserSession",
    "detect_prompt_injection",
    "detect_secret_in_text",
    "format_clear_confirmation_prompt",
    "map_tool_risk_to_unified",
    "neutralize_untrusted_text",
    "redact_data",
    "redact_text",
    "validate_approved_path",
    "wrap_untrusted_content",
]
