"""Domain exceptions for JARVIS Phase T15 Distributed Execution & Device Identity."""

from __future__ import annotations


class DistributedError(Exception):
    """Base exception for all distributed execution and multi-device errors."""


class InvalidDeviceIdentityError(DistributedError):
    """Raised when a device UUID, metadata, or compatibility payload fails validation."""


class DuplicateDeviceError(DistributedError):
    """Raised when attempting to register a device ID that already exists."""


class DeviceNotFoundError(DistributedError):
    """Raised when referencing an unregistered or missing device."""


class DeviceRevokedError(DistributedError):
    """Raised when a revoked device attempts to register, update, or connect."""


class UnauthorizedTrustTransitionError(DistributedError):
    """Raised when a caller attempts an invalid or unapproved trust-state transition."""


class InvalidCapabilityError(DistributedError):
    """Raised when a declared device capability is malformed, forbidden, or exceeds limits."""


class RegistryCapacityExceededError(DistributedError):
    """Raised when device registration exceeds the configured max_registered_devices ceiling."""


class CertificateAuthorityError(DistributedError):
    """Raised when Hub CA initialization, loading, or signing fails."""


class CertificateValidationError(DistributedError):
    """Raised when an X.509 certificate fails chain, EKU, fingerprint, or identity verification."""


class CertificateExpiredError(CertificateValidationError):
    """Raised when a device or CA certificate is not yet valid or has expired."""


class CertificateRevokedError(CertificateValidationError):
    """Raised when a device or certificate has been revoked."""


class PrivateKeyStorageError(DistributedError):
    """Raised when private key persistence or loading violates fail-closed security policy."""


class ProtocolError(DistributedError):
    """Base error for JARVIS-DIST/1.0 wire framing and envelope validation failures."""


class FramingError(ProtocolError):
    """Raised on malformed, truncated, or corrupted wire frames."""


class OversizedFrameError(FramingError):
    """Raised when a frame length header or payload exceeds MAX_FRAME_BYTES."""


class ProtocolVersionError(ProtocolError):
    """Raised on unsupported JARVIS-DIST protocol major/minor versions."""


class ReplayDetectedError(ProtocolError):
    """Raised on duplicate nonce, duplicate message_id, or non-monotonic sequence numbers."""


class TransportError(DistributedError):
    """Base error for mutual TLS 1.3 transport failures."""


class TransportConfigurationError(TransportError):
    """Raised on invalid listener bindings or insecure TLS policy settings."""


class TransportTimeoutError(TransportError):
    """Raised when connection, handshake, read, or write exceeds configured deadlines."""


class TransportDisconnectedError(TransportError):
    """Raised when a peer disconnects or closes cleanly before message completion."""


class TransportQueueFullError(TransportError):
    """Raised when bounded send/receive queues reach configured backpressure limits."""


class PairingError(DistributedError):
    """Base error for device pairing workflow, validation, and bootstrap authentication."""


class PairingSessionNotFoundError(PairingError):
    """Raised when referencing a missing or unknown pairing session."""


class PairingStateTransitionError(PairingError):
    """Raised when an invalid pairing session state transition is attempted."""


class PairingChallengeError(PairingError):
    """Raised on invalid, tampered, expired, or replayed pairing challenge-responses."""


class PairingRateLimitError(PairingError):
    """Raised when pairing attempts or concurrent active pairing sessions exceed limits."""


class PairingApprovalDeniedError(PairingError):
    """Raised when Hub approval fails policy, EmergencyStop, revocation, or authorization checks."""


class DiscoveryError(DistributedError):
    """Raised on invalid discovery configuration, unauthorized bind, or rate-limited scan."""


class DistributedAuthorizationError(DistributedError):
    """Raised when Hub or Worker distributed authorization fails closed."""


class ApprovalTokenSecurityError(DistributedAuthorizationError):
    """Raised on invalid, unbound, expired, consumed, revoked, or tampered approval tokens."""


class WorkerLeaseError(DistributedAuthorizationError):
    """Raised when a worker lacks a valid, non-expired Hub authorization lease."""


class EmergencyStopStateError(DistributedAuthorizationError):
    """Raised when EmergencyStop blocks an operation or recovery/event state is invalid."""


class RemoteExecutionError(DistributedError):
    """Base error for Phase T15 Gate 6 controlled remote worker execution."""


class RemoteExecutionDisabledError(RemoteExecutionError):
    """Raised when remote execution or targeted worker/capability is disabled by configuration."""


class RemoteCapabilityError(RemoteExecutionError):
    """Raised on duplicate, unknown, forbidden, disabled, or invalid capability specs."""


class RemoteTaskValidationError(RemoteExecutionError):
    """Raised when a remote task request, argument schema, digest, or output fails validation."""


class RemoteTaskStateError(RemoteExecutionError):
    """Raised on illegal remote task state transitions or invalid cancellation requests."""


class RemoteTaskTimeoutError(RemoteExecutionError):
    """Raised when a remote task exceeds its execution deadline."""


class RemoteTaskRejectedError(RemoteExecutionError):
    """Raised when Hub coordinator or worker boundary rejects a remote execution task."""


class RemoteQueueFullError(RemoteExecutionError):
    """Raised when a worker's bounded pending task queue is full."""


class SyncError(DistributedError):
    """Base error for Phase T15 Gate 7 selective distributed state & memory synchronization."""


class SyncDisabledError(SyncError):
    """Raised when selective distributed synchronization is disabled by configuration or policy."""


class SyncPolicyDeniedError(SyncError):
    """Raised when synchronization violates default-deny device, category, or consent policy."""


class SyncValidationError(SyncError):
    """Raised when a sync record, cursor, digest, schema version, or batch payload fails validation."""


class SyncSecurityError(SyncError):
    """Raised when sync authorization, Hub identity, EmergencyStop, replay, or lease checks fail."""


class SyncConflictError(SyncError):
    """Raised when a deterministic sync conflict blocks blind overwrite."""


class SyncPrivacyViolationError(SyncError):
    """Raised when local-only, secret, credential, or unapproved personal data attempts synchronization."""


class DistributedSchedulingError(DistributedError):
    """Base error for Phase T15 Gate 8 distributed scheduling and coordination."""


class DistributedScheduleValidationError(DistributedSchedulingError):
    """Raised when a distributed schedule definition, worker selection, or occurrence payload is invalid."""


class DistributedScheduleNotFoundError(DistributedSchedulingError):
    """Raised when referencing an unknown distributed schedule or occurrence."""


class DistributedScheduleStateError(DistributedSchedulingError):
    """Raised on illegal distributed schedule or occurrence state transitions."""


class DistributedSchedulePolicyError(DistributedSchedulingError):
    """Raised when distributed scheduling policy, security, or worker authority rules deny an action."""


class DistributedScheduleConflictError(DistributedSchedulingError):
    """Raised on duplicate occurrence dispatch or concurrent schedule version conflict."""
