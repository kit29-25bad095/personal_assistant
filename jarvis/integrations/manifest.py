"""Strict validation and safe declarative parsing for Integration Manifests."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Set

from jarvis.integrations.exceptions import ManifestValidationError
from jarvis.integrations.models import (
    AuthType,
    CapabilitySpec,
    IntegrationManifest,
    IntegrationRiskLevel,
    NetworkRequirement,
)

VALID_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")
VALID_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?$")

# Canonical least-privilege permission vocabulary
APPROVED_PERMISSIONS: Set[str] = {
    "apps.discover",
    "apps.launch",
    "apps.focus",
    "apps.status",
    "apps.close",
    "files.list",
    "files.read",
    "files.write",
    "files.mkdir",
    "files.move",
    "files.delete",
    "system.read",
    "service.health",
    "service.trigger",
    "external.read",
    "external.write",
    "external.delete",
    "external.message",
    "credentials.use",
}


class ManifestValidator:
    """Validates integration manifests strictly before any registration or tool exposure."""

    @staticmethod
    def validate(manifest: IntegrationManifest) -> None:
        if not manifest.integration_id or not VALID_ID_RE.match(manifest.integration_id):
            raise ManifestValidationError(
                f"Invalid integration_id '{manifest.integration_id}'. Must match ^[a-z][a-z0-9_.-]{{1,63}}$."
            )
        if not manifest.display_name or not manifest.display_name.strip():
            raise ManifestValidationError("Manifest display_name cannot be empty.")
        if not manifest.version or not VALID_SEMVER_RE.match(manifest.version):
            raise ManifestValidationError(
                f"Invalid version '{manifest.version}'. Expected semver (e.g., 1.0.0)."
            )
        if not manifest.provider or not manifest.provider.strip():
            raise ManifestValidationError("Manifest provider cannot be empty.")

        if manifest.default_timeout_seconds <= 0 or manifest.default_timeout_seconds > 120:
            raise ManifestValidationError(
                f"Invalid default_timeout_seconds={manifest.default_timeout_seconds}; must be in (0, 120]."
            )
        if manifest.rate_limit_per_minute <= 0 or manifest.rate_limit_per_minute > 600:
            raise ManifestValidationError(
                f"Invalid rate_limit_per_minute={manifest.rate_limit_per_minute}; must be in (0, 600]."
            )
        if manifest.max_concurrent_requests <= 0 or manifest.max_concurrent_requests > 16:
            raise ManifestValidationError("max_concurrent_requests must be in [1, 16].")

        # Validate permissions against approved taxonomy
        for perm in manifest.required_permissions:
            if perm not in APPROVED_PERMISSIONS:
                raise ManifestValidationError(f"Unapproved permission '{perm}' in manifest '{manifest.integration_id}'.")

        if manifest.network_requirement == NetworkRequirement.OFFLINE and not manifest.offline_capable:
            raise ManifestValidationError("Offline integration must set offline_capable=True.")

        if not manifest.capabilities:
            raise ManifestValidationError(
                f"Manifest '{manifest.integration_id}' must declare at least one capability."
            )

        seen_tools: Set[str] = set()
        seen_caps: Set[str] = set()
        for cap in manifest.capabilities:
            if not cap.capability_id or not VALID_ID_RE.match(cap.capability_id):
                raise ManifestValidationError(f"Invalid capability_id '{cap.capability_id}'.")
            if cap.capability_id in seen_caps:
                raise ManifestValidationError(f"Duplicate capability_id '{cap.capability_id}'.")
            seen_caps.add(cap.capability_id)

            clean_tool = cap.tool_name.strip().lower()
            if not clean_tool or not re.match(r"^[a-z][a-z0-9_]{1,63}$", clean_tool):
                raise ManifestValidationError(f"Invalid capability tool_name '{cap.tool_name}'.")
            if clean_tool in seen_tools:
                raise ManifestValidationError(f"Duplicate tool_name '{clean_tool}' in manifest.")
            seen_tools.add(clean_tool)

            for perm in cap.required_permissions:
                if perm not in APPROVED_PERMISSIONS:
                    raise ManifestValidationError(
                        f"Unapproved capability permission '{perm}' in '{cap.tool_name}'."
                    )
                if perm not in manifest.required_permissions:
                    raise ManifestValidationError(
                        f"Capability '{cap.tool_name}' requests '{perm}' not declared at manifest level."
                    )
            if cap.timeout_seconds <= 0 or cap.timeout_seconds > 120:
                raise ManifestValidationError(f"Invalid capability timeout {cap.timeout_seconds}s.")

    @classmethod
    def from_json(cls, raw_json: str) -> IntegrationManifest:
        """Parse and validate a declarative custom manifest JSON without executing any code."""
        try:
            data = json.loads(raw_json or "{}")
        except json.JSONDecodeError as exc:
            raise ManifestValidationError(f"Malformed manifest JSON: {exc}") from exc

        if not isinstance(data, dict):
            raise ManifestValidationError("Manifest JSON root must be an object.")

        # Explicitly reject executable fields or arbitrary code references
        for forbidden_key in ("python_module", "entrypoint", "code", "script", "eval", "exec"):
            if forbidden_key in data:
                raise ManifestValidationError(
                    f"Manifest rejects arbitrary executable field '{forbidden_key}' for plugin safety."
                )

        raw_caps = data.get("capabilities")
        if not isinstance(raw_caps, list):
            raise ManifestValidationError("Manifest 'capabilities' must be a list.")

        caps: List[CapabilitySpec] = []
        for item in raw_caps:
            if not isinstance(item, dict):
                raise ManifestValidationError("Each capability must be a JSON object.")
            caps.append(
                CapabilitySpec(
                    capability_id=str(item.get("capability_id") or ""),
                    tool_name=str(item.get("tool_name") or ""),
                    description=str(item.get("description") or ""),
                    operation_category=str(item.get("operation_category") or "read"),
                    risk_level=IntegrationRiskLevel(str(item.get("risk_level") or "READ_ONLY").upper()),
                    required_permissions=list(item.get("required_permissions") or []),
                    input_schema=dict(item.get("input_schema") or {}),
                    output_schema=dict(item.get("output_schema") or {}),
                    is_idempotent=bool(item.get("is_idempotent", True)),
                    is_reversible=bool(item.get("is_reversible", True)),
                    has_external_effects=bool(item.get("has_external_effects", False)),
                    requires_approval=bool(item.get("requires_approval", False)),
                    timeout_seconds=float(item.get("timeout_seconds", 10.0)),
                    rate_limit_per_minute=int(item.get("rate_limit_per_minute", 30)),
                    version=str(item.get("version", "1.0.0")),
                )
            )

        manifest = IntegrationManifest(
            integration_id=str(data.get("integration_id") or ""),
            display_name=str(data.get("display_name") or ""),
            description=str(data.get("description") or ""),
            version=str(data.get("version") or "1.0.0"),
            provider=str(data.get("provider") or ""),
            required_permissions=list(data.get("required_permissions") or []),
            capabilities=caps,
            required_config_keys=list(data.get("required_config_keys") or []),
            auth_type=AuthType(str(data.get("auth_type") or "NONE").upper()),
            network_requirement=NetworkRequirement(
                str(data.get("network_requirement") or "EXTERNAL_OPTIONAL").upper()
            ),
            offline_capable=bool(data.get("offline_capable", False)),
            risk_level=IntegrationRiskLevel(str(data.get("risk_level") or "LOW").upper()),
            default_timeout_seconds=float(data.get("default_timeout_seconds", 10.0)),
            rate_limit_per_minute=int(data.get("rate_limit_per_minute", 60)),
            max_concurrent_requests=int(data.get("max_concurrent_requests", 2)),
            health_check_strategy=str(data.get("health_check_strategy") or "probe"),
            min_jarvis_version=str(data.get("min_jarvis_version") or "1.0.0"),
            supported_platforms=list(data.get("supported_platforms") or ["windows"]),
            is_builtin=False,
        )
        cls.validate(manifest)
        return manifest
