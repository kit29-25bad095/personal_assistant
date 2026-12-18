"""Gate 4 Device Pairing & Controlled Local Discovery package."""

from jarvis.distributed.pairing.discovery import (
    ControlledDiscoveryService,
    DiscoveredDeviceCandidate,
    DiscoveryConfig,
)
from jarvis.distributed.pairing.models import (
    ACTIVE_PAIRING_STATES,
    ALLOWED_PAIRING_TRANSITIONS,
    MAX_PAIRING_REQUEST_BYTES,
    TERMINAL_PAIRING_STATES,
    PairingChallengePayload,
    PairingInitiationRequest,
    PairingResponsePayload,
    PairingSession,
    PairingSessionState,
    build_pairing_transcript,
    compute_sas_code,
    decode_ed25519_pubkey_b64,
    encode_ed25519_pubkey_b64,
    hash_bootstrap_code,
    hash_challenge,
    validate_pairing_transition,
)
from jarvis.distributed.pairing.pairing_service import (
    CandidatePairingClient,
    PairingRepository,
    PairingService,
)

__all__ = [
    "ACTIVE_PAIRING_STATES",
    "ALLOWED_PAIRING_TRANSITIONS",
    "CandidatePairingClient",
    "ControlledDiscoveryService",
    "DiscoveredDeviceCandidate",
    "DiscoveryConfig",
    "MAX_PAIRING_REQUEST_BYTES",
    "PairingChallengePayload",
    "PairingInitiationRequest",
    "PairingRepository",
    "PairingResponsePayload",
    "PairingService",
    "PairingSession",
    "PairingSessionState",
    "TERMINAL_PAIRING_STATES",
    "build_pairing_transcript",
    "compute_sas_code",
    "decode_ed25519_pubkey_b64",
    "encode_ed25519_pubkey_b64",
    "hash_bootstrap_code",
    "hash_challenge",
    "validate_pairing_transition",
]
