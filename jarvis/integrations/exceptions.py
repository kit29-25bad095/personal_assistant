"""Domain exceptions for the Phase T10 Tool Ecosystem & Integrations subsystem."""

from __future__ import annotations


class IntegrationError(Exception):
    """Base exception for integration framework errors."""


class ManifestValidationError(IntegrationError):
    """Raised when an integration manifest fails structural or security validation."""


class DuplicateIntegrationError(IntegrationError):
    """Raised when registering an integration or capability ID that already exists."""


class IntegrationNotFoundError(IntegrationError):
    """Raised when referencing an unregistered integration."""


class IntegrationLifecycleError(IntegrationError):
    """Raised on an invalid lifecycle state transition."""


class PermissionDeniedError(IntegrationError):
    """Raised when an integration or tool lacks required granted permissions or violates least privilege."""


class ApprovalRequiredError(IntegrationError):
    """Raised when an action requires an explicit user approval token."""


class ApprovalInvalidError(IntegrationError):
    """Raised when an approval token is expired, replayed, or bound to different arguments/actions."""


class CredentialStoreError(IntegrationError):
    """Raised for secure credential lookup/storage failures."""


class CredentialStoreUnavailableError(CredentialStoreError):
    """Raised when no secure OS-backed credential store is available."""


class RateLimitExceededError(IntegrationError):
    """Raised when provider or tool rate limits / queue bounds are exceeded."""


class CircuitBreakerOpenError(IntegrationError):
    """Raised when a failing integration's circuit breaker is OPEN."""


class IntegrationTimeoutError(IntegrationError):
    """Raised when an integration call exceeds connection, read, or overall execution deadlines."""


class IntegrationCancelledError(IntegrationError):
    """Raised when an execution deadline or user/EmergencyStop cancels an integration call."""


class ProviderUnavailableError(IntegrationError):
    """Raised when a local service or external provider is offline or unreachable."""


class InvalidProviderResponseError(IntegrationError):
    """Raised when a provider returns malformed, unparseable, or invalid response payloads."""


class UnknownOutcomeError(IntegrationError):
    """Raised when a side-effecting call's remote outcome cannot be verified safely."""
