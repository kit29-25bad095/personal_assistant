"""Integration lifecycle registry and dynamic ToolRegistry bridge."""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from jarvis.agent.tool_registry import RiskLevel, ToolDefinition, ToolRegistry, ToolResult
from jarvis.integrations.exceptions import (
    DuplicateIntegrationError,
    IntegrationLifecycleError,
    IntegrationNotFoundError,
)
from jarvis.integrations.integration_base import BaseIntegrationAdapter
from jarvis.integrations.integration_events import IntegrationAuditEvent, IntegrationEventEmitter
from jarvis.integrations.integration_repository import IntegrationRepository
from jarvis.integrations.manifest import ManifestValidator
from jarvis.integrations.models import (
    CapabilitySpec,
    IntegrationManifest,
    IntegrationRiskLevel,
    IntegrationState,
    IntegrationStatusRecord,
)
from jarvis.integrations.permissions import IntegrationPermissionManager

logger = logging.getLogger("jarvis.integrations.registry")

VALID_INTEGRATION_TRANSITIONS: Dict[IntegrationState, set[IntegrationState]] = {
    IntegrationState.DISCOVERED: {IntegrationState.INSTALLED, IntegrationState.UNINSTALLED},
    IntegrationState.INSTALLED: {
        IntegrationState.CONFIGURED,
        IntegrationState.CONNECTED,
        IntegrationState.DISABLED,
        IntegrationState.ERROR,
        IntegrationState.UNINSTALLED,
    },
    IntegrationState.CONFIGURED: {
        IntegrationState.CONNECTED,
        IntegrationState.DEGRADED,
        IntegrationState.ERROR,
        IntegrationState.DISABLED,
        IntegrationState.DISCONNECTED,
        IntegrationState.UNINSTALLED,
    },
    IntegrationState.CONNECTED: {
        IntegrationState.DEGRADED,
        IntegrationState.ERROR,
        IntegrationState.DISCONNECTED,
        IntegrationState.DISABLED,
        IntegrationState.CONFIGURED,
        IntegrationState.UNINSTALLED,
    },
    IntegrationState.DEGRADED: {
        IntegrationState.CONNECTED,
        IntegrationState.ERROR,
        IntegrationState.DISCONNECTED,
        IntegrationState.DISABLED,
        IntegrationState.UNINSTALLED,
    },
    IntegrationState.ERROR: {
        IntegrationState.CONFIGURED,
        IntegrationState.CONNECTED,
        IntegrationState.DISCONNECTED,
        IntegrationState.DISABLED,
        IntegrationState.UNINSTALLED,
    },
    IntegrationState.DISCONNECTED: {
        IntegrationState.CONFIGURED,
        IntegrationState.CONNECTED,
        IntegrationState.DISABLED,
        IntegrationState.ERROR,
        IntegrationState.UNINSTALLED,
    },
    IntegrationState.DISABLED: {
        IntegrationState.INSTALLED,
        IntegrationState.CONFIGURED,
        IntegrationState.CONNECTED,
        IntegrationState.DISCONNECTED,
        IntegrationState.UNINSTALLED,
    },
    IntegrationState.UNINSTALLED: {IntegrationState.INSTALLED},
}


def map_risk_level(risk: IntegrationRiskLevel) -> RiskLevel:
    return {
        IntegrationRiskLevel.READ_ONLY: RiskLevel.READ_ONLY,
        IntegrationRiskLevel.LOW: RiskLevel.REVERSIBLE,
        IntegrationRiskLevel.MEDIUM: RiskLevel.REVERSIBLE,
        IntegrationRiskLevel.HIGH: RiskLevel.SYSTEM_CONFIG,
        IntegrationRiskLevel.CRITICAL: RiskLevel.CRITICAL,
    }.get(risk, RiskLevel.SYSTEM_CONFIG)


class IntegrationRegistry:
    """Manages integration manifests, persisted lifecycle states, and validated ToolRegistry registrations."""

    def __init__(
        self,
        *,
        repository: IntegrationRepository,
        permission_manager: IntegrationPermissionManager,
        tool_registry: Optional[ToolRegistry] = None,
        events: Optional[IntegrationEventEmitter] = None,
    ) -> None:
        self.repository = repository
        self.permissions = permission_manager
        self.tool_registry = tool_registry
        self.events = events or IntegrationEventEmitter()
        self._lock = threading.RLock()
        self._adapters: Dict[str, BaseIntegrationAdapter] = {}
        self._manifests: Dict[str, IntegrationManifest] = {}
        self._statuses: Dict[str, IntegrationStatusRecord] = {}
        self._registered_tools: Dict[str, List[str]] = {}
        self._executor_fn: Optional[Callable[[str, str, Dict[str, Any]], ToolResult]] = None

    def set_tool_executor(self, fn: Callable[[str, str, Dict[str, Any]], ToolResult]) -> None:
        """Bind ToolRegistry invocations to IntegrationExecutionAdapter."""
        self._executor_fn = fn

    def register_integration(
        self,
        adapter: BaseIntegrationAdapter,
        *,
        initial_state: IntegrationState = IntegrationState.INSTALLED,
        auto_grant_permissions: Optional[List[str]] = None,
        initial_config: Optional[Dict[str, Any]] = None,
        enabled: bool = True,
    ) -> IntegrationStatusRecord:
        manifest = adapter.manifest
        ManifestValidator.validate(manifest)

        with self._lock:
            if manifest.integration_id in self._manifests:
                raise DuplicateIntegrationError(
                    f"Integration '{manifest.integration_id}' is already registered."
                )
            if self.tool_registry is not None:
                for cap in manifest.capabilities:
                    if self.tool_registry.get(cap.tool_name) is not None:
                        raise DuplicateIntegrationError(
                            f"Tool '{cap.tool_name}' collides with an already registered tool."
                        )

            persisted = self.repository.get_status(manifest.integration_id)
            if persisted is None:
                scopes = list(auto_grant_permissions) if auto_grant_permissions is not None else []
                status = IntegrationStatusRecord(
                    integration_id=manifest.integration_id,
                    state=initial_state if enabled else IntegrationState.DISABLED,
                    enabled=enabled,
                    config=dict(initial_config or {}),
                    granted_scopes=scopes,
                )
            else:
                status = persisted
                if initial_config:
                    merged = dict(status.config)
                    for k, v in initial_config.items():
                        merged.setdefault(k, v)
                    status.config = merged
                if auto_grant_permissions and not status.granted_scopes:
                    status.granted_scopes = list(auto_grant_permissions)

            self._adapters[manifest.integration_id] = adapter
            self._manifests[manifest.integration_id] = manifest
            self._statuses[manifest.integration_id] = status
            self.permissions.set_granted_scopes(manifest.integration_id, status.granted_scopes)
            self.repository.save_status(status)

            if status.enabled and status.state not in (IntegrationState.DISABLED, IntegrationState.UNINSTALLED):
                self._expose_tools(manifest)

            self.events.emit(
                IntegrationAuditEvent(
                    integration_id=manifest.integration_id,
                    tool_id="*",
                    operation_category="lifecycle_register",
                    risk_level=manifest.risk_level.value,
                    execution_status="INFO",
                    details={"state": status.state.value, "capabilities": len(manifest.capabilities)},
                )
            )
            return status

    def transition_state(
        self,
        integration_id: str,
        new_state: IntegrationState,
        *,
        health_status: Optional[str] = None,
        last_error: str = "",
    ) -> IntegrationStatusRecord:
        with self._lock:
            status = self.get_status(integration_id)
            if status.state != new_state:
                allowed = VALID_INTEGRATION_TRANSITIONS.get(status.state, set())
                if new_state not in allowed:
                    raise IntegrationLifecycleError(
                        f"Illegal integration transition '{status.state.value}' -> '{new_state.value}'."
                    )
                status.state = new_state

            status.enabled = new_state not in (IntegrationState.DISABLED, IntegrationState.UNINSTALLED)
            if health_status is not None:
                status.health_status = health_status
            if last_error:
                status.last_error = last_error
            self.repository.save_status(status)

            manifest = self._manifests[integration_id]
            if status.enabled and new_state != IntegrationState.UNINSTALLED:
                self._expose_tools(manifest)
            else:
                self._hide_tools(integration_id)

            return status

    def uninstall(self, integration_id: str) -> None:
        with self._lock:
            if integration_id not in self._manifests:
                raise IntegrationNotFoundError(f"Integration '{integration_id}' is not registered.")
            self._hide_tools(integration_id)
            self._adapters.pop(integration_id, None)
            self._manifests.pop(integration_id, None)
            self._statuses.pop(integration_id, None)
            self.repository.delete_status(integration_id)

    def _expose_tools(self, manifest: IntegrationManifest) -> None:
        if self.tool_registry is None:
            return
        exposed: List[str] = []
        for cap in manifest.capabilities:
            tname = cap.tool_name.strip().lower()
            if self.tool_registry.get(tname) is None:
                self.tool_registry.register(self._build_tool_def(manifest, cap))
                exposed.append(tname)
        self._registered_tools[manifest.integration_id] = exposed

    def _hide_tools(self, integration_id: str) -> None:
        if self.tool_registry is None:
            return
        for tname in self._registered_tools.pop(integration_id, []):
            self.tool_registry.unregister(tname)

    def _build_tool_def(self, manifest: IntegrationManifest, cap: CapabilitySpec) -> ToolDefinition:
        int_id = manifest.integration_id
        cap_id = cap.capability_id

        def _handler(params: Dict[str, Any]) -> ToolResult:
            if self._executor_fn is None:
                return ToolResult(success=False, output=None, error="Integration executor not bound.")
            return self._executor_fn(int_id, cap_id, dict(params or {}))

        return ToolDefinition(
            name=cap.tool_name,
            description=f"[{manifest.display_name}] {cap.description}",
            input_schema=dict(cap.input_schema),
            output_schema=dict(cap.output_schema),
            risk_level=map_risk_level(cap.risk_level),
            permission_required=(
                cap.requires_approval or cap.risk_level in (IntegrationRiskLevel.HIGH, IntegrationRiskLevel.CRITICAL)
            ),
            timeout_seconds=cap.timeout_seconds,
            is_read_only=(cap.risk_level == IntegrationRiskLevel.READ_ONLY),
            is_reversible=cap.is_reversible,
            handler=_handler,
        )

    def get_adapter(self, integration_id: str) -> BaseIntegrationAdapter:
        with self._lock:
            adp = self._adapters.get(integration_id)
            if not adp:
                raise IntegrationNotFoundError(f"Integration '{integration_id}' not found.")
            return adp

    def get_manifest(self, integration_id: str) -> IntegrationManifest:
        with self._lock:
            m = self._manifests.get(integration_id)
            if not m:
                raise IntegrationNotFoundError(f"Integration '{integration_id}' not found.")
            return m

    def get_status(self, integration_id: str) -> IntegrationStatusRecord:
        with self._lock:
            st = self._statuses.get(integration_id)
            if not st:
                raise IntegrationNotFoundError(f"Integration '{integration_id}' not found.")
            return st

    def list_integrations(self) -> List[Tuple[IntegrationManifest, IntegrationStatusRecord]]:
        with self._lock:
            return [(self._manifests[k], self._statuses[k]) for k in sorted(self._manifests.keys())]

    def find_capability(self, integration_id: str, capability_id: str) -> CapabilitySpec:
        manifest = self.get_manifest(integration_id)
        for cap in manifest.capabilities:
            if cap.capability_id == capability_id or cap.tool_name == capability_id:
                return cap
        raise IntegrationNotFoundError(
            f"Capability '{capability_id}' not found in integration '{integration_id}'."
        )
