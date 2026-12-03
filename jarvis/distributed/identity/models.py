"""Canonical models, validation bounds, compatibility checks, and capabilities for distributed nodes."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Tuple

from jarvis.distributed.exceptions import InvalidCapabilityError, InvalidDeviceIdentityError
from jarvis.security.secret_detection import detect_secret_in_text

CURRENT_PROTOCOL_VERSION = "1.0"
MIN_SUPPORTED_PROTOCOL_VERSION = "1.0"
MAX_SUPPORTED_PROTOCOL_VERSION = "1.0"

MAX_DISPLAY_NAME_CHARS = 64
MAX_HOSTNAME_CHARS = 128
MAX_PLATFORM_CHARS = 64
MAX_CUSTOM_LABELS = 16
MAX_REGION_TAGS = 8
MAX_METADATA_JSON_BYTES = 4096
MAX_CAPABILITIES_PER_DEVICE = 64
MAX_CAPABILITY_CONSTRAINTS_BYTES = 1024

_UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
_PROTOCOL_VER_RE = re.compile(r"^(\d+)\.(\d+)$")
_APP_VER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[+-][A-Za-z0-9._-]+)?$")
_CAPABILITY_NAME_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")

VALID_CAPABILITY_RISK_TIERS = frozenset({"READ_ONLY", "LOW", "MEDIUM", "HIGH", "CRITICAL"})

# Arbitrary shell, script evaluation, or unrestricted filesystem capabilities are permanently blocked.
FORBIDDEN_REMOTE_CAPABILITY_NAMES = frozenset(
    {
        "shell",
        "cmd",
        "powershell",
        "pwsh",
        "bash",
        "sh",
        "zsh",
        "arbitrary_exec",
        "exec",
        "eval",
        "exec_script",
        "run_script",
        "run_command",
        "raw_filesystem",
        "unrestricted_shell",
        "system_exec",
    }
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_valid_device_uuid(node_id: str) -> bool:
    """Validate lowercase canonical RFC 4122 UUID version 4 device identifier."""
    return isinstance(node_id, str) and bool(_UUID4_RE.fullmatch(node_id))


def _assert_no_control_or_secret(value: str, field_name: str) -> str:
    if any(ord(ch) < 32 and ch not in ("\t",) for ch in value):
        raise InvalidDeviceIdentityError(f"Field '{field_name}' contains disallowed control characters.")
    secret_hit = detect_secret_in_text(value)
    if secret_hit:
        raise InvalidDeviceIdentityError(
            f"Field '{field_name}' appears to contain secret material ({secret_hit}); rejected."
        )
    return value


def parse_protocol_version(version_str: str) -> Tuple[int, int]:
    clean = (version_str or "").strip()
    m = _PROTOCOL_VER_RE.fullmatch(clean)
    if not m:
        raise InvalidDeviceIdentityError(
            f"Invalid protocol version '{version_str}'; expected MAJOR.MINOR (e.g. '1.0')."
        )
    return int(m.group(1)), int(m.group(2))


class NodeRole(str, Enum):
    HUB = "hub"
    WORKER = "worker"


class DeviceRegistrationState(str, Enum):
    UNREGISTERED = "UNREGISTERED"
    PENDING = "PENDING"
    REGISTERED = "REGISTERED"
    REMOVED = "REMOVED"


class DeviceTrustState(str, Enum):
    UNTRUSTED = "UNTRUSTED"
    PAIRING_PENDING = "PAIRING_PENDING"
    TRUSTED = "TRUSTED"
    DEGRADED = "DEGRADED"
    INCOMPATIBLE = "INCOMPATIBLE"
    REVOKED = "REVOKED"


class DeviceConnectionState(str, Enum):
    ONLINE = "ONLINE"
    DEGRADED = "DEGRADED"
    OFFLINE = "OFFLINE"
    UNTRUSTED = "UNTRUSTED"
    REVOKED = "REVOKED"
    INCOMPATIBLE = "INCOMPATIBLE"


@dataclass(frozen=True)
class DeviceCompatibility:
    """Protocol and application compatibility metadata advertised by a node."""

    protocol_version: str = CURRENT_PROTOCOL_VERSION
    min_protocol_version: str = MIN_SUPPORTED_PROTOCOL_VERSION
    max_protocol_version: str = MAX_SUPPORTED_PROTOCOL_VERSION
    app_version: str = "1.0.0"
    schema_version: int = 4

    def validate(self) -> None:
        cur = parse_protocol_version(self.protocol_version)
        lo = parse_protocol_version(self.min_protocol_version)
        hi = parse_protocol_version(self.max_protocol_version)
        if lo > hi or not (lo <= cur <= hi):
            raise InvalidDeviceIdentityError(
                f"Inconsistent protocol range: cur={self.protocol_version}, "
                f"range=[{self.min_protocol_version}, {self.max_protocol_version}]."
            )
        if not _APP_VER_RE.fullmatch((self.app_version or "").strip()):
            raise InvalidDeviceIdentityError(f"Invalid app_version '{self.app_version}'.")
        if int(self.schema_version) < 1:
            raise InvalidDeviceIdentityError("schema_version must be >= 1.")

    def is_compatible_with(self, hub_protocol_version: str = CURRENT_PROTOCOL_VERSION) -> bool:
        self.validate()
        hub_maj, hub_min = parse_protocol_version(hub_protocol_version)
        node_maj, _node_min = parse_protocol_version(self.protocol_version)
        lo = parse_protocol_version(self.min_protocol_version)
        hi = parse_protocol_version(self.max_protocol_version)
        if node_maj != hub_maj:
            return False
        return lo <= (hub_maj, hub_min) <= hi


@dataclass(frozen=True)
class DeviceCapability:
    """Validated capability descriptor declared by a device."""

    name: str
    version: str = "1.0.0"
    risk_tier: str = "READ_ONLY"
    requires_local_approval: bool = True
    platform_constraints: Dict[str, Any] = field(default_factory=dict)
    description: str = ""

    def validate(self) -> None:
        clean_name = (self.name or "").strip().lower()
        if not _CAPABILITY_NAME_RE.fullmatch(clean_name):
            raise InvalidCapabilityError(
                f"Capability name '{self.name}' must match [a-z][a-z0-9_.-]{{1,63}}."
            )
        tokens = set(re.split(r"[._-]+", clean_name))
        if clean_name in FORBIDDEN_REMOTE_CAPABILITY_NAMES or bool(
            tokens & FORBIDDEN_REMOTE_CAPABILITY_NAMES
        ):
            raise InvalidCapabilityError(
                f"Capability '{clean_name}' is permanently forbidden for remote execution."
            )
        if not _APP_VER_RE.fullmatch((self.version or "").strip()):
            raise InvalidCapabilityError(f"Invalid capability version '{self.version}'.")
        tier = (self.risk_tier or "").strip().upper()
        if tier not in VALID_CAPABILITY_RISK_TIERS:
            raise InvalidCapabilityError(f"Invalid capability risk_tier '{self.risk_tier}'.")
        if len(self.description or "") > 200:
            raise InvalidCapabilityError("Capability description exceeds 200 chars.")
        _assert_no_control_or_secret(self.description or "", f"capability.{clean_name}.description")
        if not isinstance(self.platform_constraints, dict):
            raise InvalidCapabilityError("platform_constraints must be a dictionary.")
        serialized = json.dumps(self.platform_constraints, sort_keys=True, separators=(",", ":"))
        if len(serialized.encode("utf-8")) > MAX_CAPABILITY_CONSTRAINTS_BYTES:
            raise InvalidCapabilityError("platform_constraints exceeds size limit.")
        secret_hit = detect_secret_in_text(serialized)
        if secret_hit:
            raise InvalidCapabilityError(
                f"Capability '{clean_name}' constraints appear to contain a secret ({secret_hit})."
            )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name.strip().lower(),
            "version": self.version.strip(),
            "risk_tier": self.risk_tier.strip().upper(),
            "requires_local_approval": bool(self.requires_local_approval),
            "platform_constraints": dict(self.platform_constraints),
            "description": self.description.strip(),
        }


def validate_capabilities(capabilities: Iterable[DeviceCapability]) -> Tuple[DeviceCapability, ...]:
    caps = list(capabilities)
    if len(caps) > MAX_CAPABILITIES_PER_DEVICE:
        raise InvalidCapabilityError(
            f"Device declared {len(caps)} capabilities; limit is {MAX_CAPABILITIES_PER_DEVICE}."
        )
    seen: set[str] = set()
    normalized: List[DeviceCapability] = []
    for cap in caps:
        if not isinstance(cap, DeviceCapability):
            raise InvalidCapabilityError("Expected DeviceCapability instance.")
        cap.validate()
        key = cap.name.strip().lower()
        if key in seen:
            raise InvalidCapabilityError(f"Duplicate capability declaration '{key}'.")
        seen.add(key)
        normalized.append(
            DeviceCapability(
                name=key,
                version=cap.version.strip(),
                risk_tier=cap.risk_tier.strip().upper(),
                requires_local_approval=bool(cap.requires_local_approval),
                platform_constraints=dict(cap.platform_constraints),
                description=cap.description.strip(),
            )
        )
    normalized.sort(key=lambda c: c.name)
    return tuple(normalized)


def compute_capabilities_hash(capabilities: Iterable[DeviceCapability]) -> str:
    payload = [c.to_dict() for c in sorted(capabilities, key=lambda x: x.name)]
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class DeviceMetadata:
    """Bounded, non-secret metadata describing a Hub or Worker device."""

    display_name: str
    hostname: str = ""
    platform: str = ""
    arch: str = ""
    os_version: str = ""
    region_tags: Tuple[str, ...] = ()
    custom_labels: Dict[str, str] = field(default_factory=dict)

    def validate(self) -> None:
        name = (self.display_name or "").strip()
        if not name or len(name) > MAX_DISPLAY_NAME_CHARS:
            raise InvalidDeviceIdentityError(
                f"display_name must be 1..{MAX_DISPLAY_NAME_CHARS} chars."
            )
        _assert_no_control_or_secret(name, "display_name")

        for fname, val, limit in (
            ("hostname", self.hostname, MAX_HOSTNAME_CHARS),
            ("platform", self.platform, MAX_PLATFORM_CHARS),
            ("arch", self.arch, 32),
            ("os_version", self.os_version, 96),
        ):
            text = (val or "").strip()
            if len(text) > limit:
                raise InvalidDeviceIdentityError(f"Metadata field '{fname}' exceeds {limit} chars.")
            _assert_no_control_or_secret(text, fname)

        if len(self.region_tags) > MAX_REGION_TAGS:
            raise InvalidDeviceIdentityError(f"region_tags cannot exceed {MAX_REGION_TAGS} entries.")
        for tag in self.region_tags:
            t = str(tag).strip()
            if not t or len(t) > 32:
                raise InvalidDeviceIdentityError("Each region_tag must be 1..32 chars.")
            _assert_no_control_or_secret(t, "region_tags")

        if not isinstance(self.custom_labels, dict) or len(self.custom_labels) > MAX_CUSTOM_LABELS:
            raise InvalidDeviceIdentityError(
                f"custom_labels must be a dict with at most {MAX_CUSTOM_LABELS} entries."
            )
        for k, v in self.custom_labels.items():
            ks, vs = str(k).strip(), str(v).strip()
            if not ks or len(ks) > 32 or len(vs) > 128:
                raise InvalidDeviceIdentityError("custom_labels key (1..32) or value (>128) out of bounds.")
            _assert_no_control_or_secret(ks, "custom_labels.key")
            _assert_no_control_or_secret(vs, f"custom_labels.{ks}")

        encoded = json.dumps(self.to_json_dict(), sort_keys=True, ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_METADATA_JSON_BYTES:
            raise InvalidDeviceIdentityError(
                f"Serialized device metadata exceeds {MAX_METADATA_JSON_BYTES} bytes."
            )

    def to_json_dict(self) -> Dict[str, Any]:
        return {
            "region_tags": list(self.region_tags),
            "custom_labels": {str(k): str(v) for k, v in self.custom_labels.items()},
        }


@dataclass(frozen=True)
class DeviceRevocationInfo:
    """Explicit revocation metadata attached to terminated devices."""

    revoked: bool = False
    revoked_at: Optional[str] = None
    revoked_by: str = ""
    reason: str = ""


@dataclass(frozen=True)
class DeviceCredentialMetadata:
    """Secret-free SQLite metadata referencing an OS credential store target (Gate 3 ready)."""

    cred_id: str
    node_id: str
    credential_kind: str
    credential_target: str
    backend_name: str
    fingerprint_sha256: str = ""
    issued_at: str = field(default_factory=utc_now_iso)
    expires_at: Optional[str] = None
    revoked: bool = False
    revoked_at: Optional[str] = None

    def validate(self) -> None:
        if not is_valid_device_uuid(self.node_id):
            raise InvalidDeviceIdentityError("DeviceCredentialMetadata requires valid UUIDv4 node_id.")
        if not (self.cred_id or "").strip() or len(self.cred_id) > 64:
            raise InvalidDeviceIdentityError("cred_id must be 1..64 chars.")
        if not (self.credential_target or "").strip().startswith("JARVIS_DISTRIBUTED:"):
            raise InvalidDeviceIdentityError(
                "credential_target must use 'JARVIS_DISTRIBUTED:' namespace."
            )
        for text in (self.credential_target, self.fingerprint_sha256, self.credential_kind, self.backend_name):
            _assert_no_control_or_secret(text or "", "credential_metadata")


@dataclass
class DeviceIdentity:
    """Canonical identity record for a JARVIS Hub or Worker device."""

    node_id: str
    role: NodeRole
    metadata: DeviceMetadata
    compatibility: DeviceCompatibility = field(default_factory=DeviceCompatibility)
    capabilities: Tuple[DeviceCapability, ...] = ()
    registration_state: DeviceRegistrationState = DeviceRegistrationState.UNREGISTERED
    trust_state: DeviceTrustState = DeviceTrustState.UNTRUSTED
    connection_state: DeviceConnectionState = DeviceConnectionState.OFFLINE
    revocation: DeviceRevocationInfo = field(default_factory=DeviceRevocationInfo)
    registered_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    last_seen_at: Optional[str] = None

    def validate(self) -> None:
        if not is_valid_device_uuid(self.node_id):
            raise InvalidDeviceIdentityError(
                f"Invalid node_id '{self.node_id}'; expected canonical lowercase UUIDv4."
            )
        if not isinstance(self.role, NodeRole):
            raise InvalidDeviceIdentityError(f"Invalid role '{self.role}'.")
        self.metadata.validate()
        self.compatibility.validate()
        self.capabilities = validate_capabilities(self.capabilities)
        if not isinstance(self.registration_state, DeviceRegistrationState):
            raise InvalidDeviceIdentityError("Invalid registration_state.")
        if not isinstance(self.trust_state, DeviceTrustState):
            raise InvalidDeviceIdentityError("Invalid trust_state.")
        if not isinstance(self.connection_state, DeviceConnectionState):
            raise InvalidDeviceIdentityError("Invalid connection_state.")

    @property
    def capabilities_hash(self) -> str:
        return compute_capabilities_hash(self.capabilities)

    @property
    def is_revoked(self) -> bool:
        return self.revocation.revoked or self.trust_state == DeviceTrustState.REVOKED

    @property
    def is_trusted(self) -> bool:
        return self.trust_state == DeviceTrustState.TRUSTED and not self.is_revoked

    def to_summary_dict(self) -> Dict[str, Any]:
        """Return safe, secret-free diagnostic/UI representation."""
        return {
            "node_id": self.node_id,
            "role": self.role.value,
            "display_name": self.metadata.display_name,
            "platform": self.metadata.platform,
            "app_version": self.compatibility.app_version,
            "protocol_version": self.compatibility.protocol_version,
            "registration_state": self.registration_state.value,
            "trust_state": self.trust_state.value,
            "connection_state": self.connection_state.value,
            "capabilities_count": len(self.capabilities),
            "capabilities_hash": self.capabilities_hash,
            "revoked": self.is_revoked,
            "last_seen_at": self.last_seen_at,
        }
