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
