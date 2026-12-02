"""Extensible Tool Ecosystem, Local Integrations, External API Framework & n8n client."""

from jarvis.integrations.circuit_breaker import CircuitBreakerManager
from jarvis.integrations.credential_store import (
    CredentialManager,
    EphemeralTestCredentialBackend,
    WindowsCredentialManagerBackend,
)
from jarvis.integrations.integration_base import (
    BaseIntegrationAdapter,
    OAuth2PKCEHelper,
    RestApiIntegrationAdapter,
)
from jarvis.integrations.integration_service import IntegrationService
from jarvis.integrations.manifest import ManifestValidator
from jarvis.integrations.models import (
    AuthType,
    BoundApproval,
    CapabilitySpec,
    CircuitState,
    ErrorCategory,
    HealthReport,
    IntegrationManifest,
    IntegrationRiskLevel,
    IntegrationState,
    IntegrationStatusRecord,
    NetworkRequirement,
    NormalizedExecutionOutcome,
)
from jarvis.integrations.n8n_client import N8nClient, N8nResult

__all__ = [
    "AuthType",
    "BaseIntegrationAdapter",
    "BoundApproval",
    "CapabilitySpec",
    "CircuitBreakerManager",
    "CircuitState",
    "CredentialManager",
    "EphemeralTestCredentialBackend",
    "ErrorCategory",
    "HealthReport",
    "IntegrationManifest",
    "IntegrationRiskLevel",
    "IntegrationService",
    "IntegrationState",
    "IntegrationStatusRecord",
    "ManifestValidator",
    "N8nClient",
    "N8nResult",
    "NetworkRequirement",
    "NormalizedExecutionOutcome",
    "OAuth2PKCEHelper",
    "RestApiIntegrationAdapter",
    "WindowsCredentialManagerBackend",
]
