"""Typed security domain exceptions (fail-closed enforcement)."""

from __future__ import annotations


class JarvisSecurityError(Exception):
    """Base exception for all Phase T11 unified security failures."""


class AuthorizationDeniedError(JarvisSecurityError):
    """Raised when the central policy engine explicitly denies an action."""


class ApprovalRequiredSecurityError(JarvisSecurityError):
    """Raised when an operation requires explicit user approval or reauthentication."""


class TokenSecurityError(JarvisSecurityError):
    """Raised on approval token replay, expiration, revocation, or binding mismatch."""


class PathSecurityError(JarvisSecurityError):
    """Raised on path traversal, ADS stream, symlink/junction escape, or size limit violation."""


class ProcessSecurityError(JarvisSecurityError):
    """Raised on unsafe process launch, PID reuse mismatch, or disallowed executable."""


class SecretExposureError(JarvisSecurityError):
    """Raised when credentials or secrets are detected in logs, prompts, or exports."""


class SessionSecurityError(JarvisSecurityError):
    """Raised when a user session is missing, terminated, idle-expired, or unauthenticated."""


class AuditIntegrityError(JarvisSecurityError):
    """Raised when hash-chained security audit verification detects tampering or corruption."""
