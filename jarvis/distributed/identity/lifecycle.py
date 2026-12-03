"""Cryptographically secure device UUID creation and trust/registration lifecycle guards."""

from __future__ import annotations

import os
import platform as py_platform
import socket
import uuid
from typing import Dict, Iterable, Optional, Set

from jarvis.distributed.exceptions import UnauthorizedTrustTransitionError
from jarvis.distributed.identity.models import (
    DeviceCapability,
    DeviceCompatibility,
    DeviceConnectionState,
    DeviceIdentity,
    DeviceMetadata,
    DeviceRegistrationState,
    DeviceTrustState,
    NodeRole,
    utc_now_iso,
    validate_capabilities,
)

# New devices may only enter the registry in non-trusted initial states.
ALLOWED_INITIAL_TRUST_STATES: Set[DeviceTrustState] = {
    DeviceTrustState.UNTRUSTED,
    DeviceTrustState.PAIRING_PENDING,
}

# Explicit fail-closed state machine for device trust transitions.
ALLOWED_TRUST_TRANSITIONS: Dict[DeviceTrustState, Set[DeviceTrustState]] = {
    DeviceTrustState.UNTRUSTED: {
        DeviceTrustState.PAIRING_PENDING,
        DeviceTrustState.REVOKED,
    },
    DeviceTrustState.PAIRING_PENDING: {
        DeviceTrustState.TRUSTED,
        DeviceTrustState.UNTRUSTED,
        DeviceTrustState.INCOMPATIBLE,
        DeviceTrustState.REVOKED,
    },
    DeviceTrustState.TRUSTED: {
        DeviceTrustState.DEGRADED,
        DeviceTrustState.INCOMPATIBLE,
        DeviceTrustState.UNTRUSTED,
        DeviceTrustState.REVOKED,
    },
    DeviceTrustState.DEGRADED: {
        DeviceTrustState.TRUSTED,
        DeviceTrustState.INCOMPATIBLE,
        DeviceTrustState.UNTRUSTED,
        DeviceTrustState.REVOKED,
    },
    DeviceTrustState.INCOMPATIBLE: {
        DeviceTrustState.PAIRING_PENDING,
        DeviceTrustState.UNTRUSTED,
        DeviceTrustState.REVOKED,
    },
    # REVOKED is terminal for an enrolled node ID; re-enrollment requires explicit removal + fresh registration.
    DeviceTrustState.REVOKED: set(),
}


def generate_device_uuid() -> str:
    """Generate a cryptographically random RFC 4122 UUIDv4 device identifier.

    Note: A device UUID is an identifier, NOT a secret or authentication token.
    """
    raw = bytearray(os.urandom(16))
    raw[6] = (raw[6] & 0x0F) | 0x40  # UUID version 4
    raw[8] = (raw[8] & 0x3F) | 0x80  # RFC 4122 variant
    return str(uuid.UUID(bytes=bytes(raw)))


def create_device_identity(
    *,
    display_name: str,
    role: NodeRole = NodeRole.WORKER,
    capabilities: Iterable[DeviceCapability] = (),
    compatibility: Optional[DeviceCompatibility] = None,
    node_id: Optional[str] = None,
    hostname: Optional[str] = None,
    platform_name: Optional[str] = None,
    arch: Optional[str] = None,
    os_version: Optional[str] = None,
    initial_trust_state: DeviceTrustState = DeviceTrustState.UNTRUSTED,
) -> DeviceIdentity:
    """Construct and validate a new DeviceIdentity defaulting to UNTRUSTED."""
    if initial_trust_state not in ALLOWED_INITIAL_TRUST_STATES:
        raise UnauthorizedTrustTransitionError(
            f"New device cannot start in '{initial_trust_state.value}'; must be UNTRUSTED or PAIRING_PENDING."
        )
    now = utc_now_iso()
    meta = DeviceMetadata(
        display_name=display_name,
        hostname=(hostname if hostname is not None else socket.gethostname())[:128],
        platform=(platform_name if platform_name is not None else py_platform.system())[:64],
        arch=(arch if arch is not None else py_platform.machine())[:32],
        os_version=(os_version if os_version is not None else py_platform.version())[:96],
    )
    identity = DeviceIdentity(
        node_id=node_id or generate_device_uuid(),
        role=role,
        metadata=meta,
        compatibility=compatibility or DeviceCompatibility(),
        capabilities=validate_capabilities(capabilities),
        registration_state=DeviceRegistrationState.UNREGISTERED,
        trust_state=initial_trust_state,
        connection_state=DeviceConnectionState.OFFLINE,
        registered_at=now,
        updated_at=now,
    )
    identity.validate()
    return identity


def validate_trust_transition(
    current: DeviceTrustState,
    target: DeviceTrustState,
    *,
    approved_by_workflow: bool = False,
    approval_ref: str = "",
    actor: str = "hub_user",
) -> None:
    """Validate trust-state transition rules fail-closed."""
    if current == DeviceTrustState.REVOKED:
        raise UnauthorizedTrustTransitionError(
            f"Cannot transition REVOKED device to '{target.value}'; explicit removal and re-registration required."
        )
    allowed = ALLOWED_TRUST_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise UnauthorizedTrustTransitionError(
            f"Trust transition '{current.value}' -> '{target.value}' is not permitted."
        )
    if target == DeviceTrustState.TRUSTED:
        clean_actor = (actor or "").strip().lower()
        if clean_actor.startswith("worker") or clean_actor in ("auto", "discovery", "untrusted"):
            raise UnauthorizedTrustTransitionError(
                f"Actor '{actor}' is unauthorized to grant TRUSTED status."
            )
        if not approved_by_workflow or not (approval_ref or "").strip():
            raise UnauthorizedTrustTransitionError(
                "Transition to TRUSTED requires explicit approved_by_workflow=True and a non-empty approval_ref."
            )
