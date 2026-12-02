"""High-level Coordinator for the Phase T10 Integration Ecosystem."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from jarvis.agent.tool_registry import ToolRegistry
from jarvis.automation.permissions import SecurityGate
from jarvis.automation.windows_actions import WindowsActionManager
from jarvis.integrations.circuit_breaker import CircuitBreakerManager
from jarvis.integrations.credential_store import CredentialBackend, CredentialManager
from jarvis.integrations.exceptions import IntegrationNotFoundError
from jarvis.integrations.execution_adapter import IntegrationExecutionAdapter
from jarvis.integrations.integration_base import (
    BaseIntegrationAdapter,
    OAuth2PKCEHelper,
    RestApiIntegrationAdapter,
)
from jarvis.integrations.integration_events import IntegrationAuditEvent, IntegrationEventEmitter
from jarvis.integrations.integration_repository import IntegrationRepository, _strip_secret_keys
from jarvis.integrations.local_integrations import (
    LocalDesktopAppsAdapter,
    LocalFilesystemAdapter,
    LocalN8nServiceAdapter,
    LocalSystemInfoAdapter,
)
from jarvis.integrations.manifest import ManifestValidator
from jarvis.integrations.models import (
    BoundApproval,
    CircuitState,
    ExecutionMetrics,
    HealthReport,
    IntegrationManifest,
    IntegrationState,
    IntegrationStatusRecord,
    NormalizedExecutionOutcome,
    utc_now_iso,
)
from jarvis.integrations.permissions import IntegrationPermissionManager
from jarvis.integrations.rate_limiter import IntegrationRateLimiter
from jarvis.integrations.registry import IntegrationRegistry
from jarvis.integrations.retry_policy import IntegrationRetryPolicy
from jarvis.memory.database import DatabaseManager

logger = logging.getLogger("jarvis.integrations.service")


class IntegrationService:
    """Unified service managing discovery, lifecycle, credentials, approvals, execution, and health."""

    def __init__(
        self,
        *,
        db: Optional[DatabaseManager] = None,
        tool_registry: Optional[ToolRegistry] = None,
        security_gate: Optional[SecurityGate] = None,
        emergency_stop: Optional[Any] = None,
        windows_actions: Optional[WindowsActionManager] = None,
        monitoring_service: Optional[Any] = None,
        memory_service: Optional[Any] = None,
        credential_backend: Optional[CredentialBackend] = None,
        approved_roots: Optional[List[Path]] = None,
        n8n_base_url: str = "http://localhost:5678",
        n8n_enabled: bool = False,
        allowed_apps: Optional[set[str]] = None,
        authorization_service: Optional[Any] = None,
    ) -> None:
        self.db = db or DatabaseManager()
        self.authorization_service = authorization_service
        self.repository = IntegrationRepository(self.db)
        self.events = IntegrationEventEmitter(on_persist=self.repository.save_audit_event)
        self.credentials = CredentialManager(backend=credential_backend)
        self.permissions = IntegrationPermissionManager(security_gate=security_gate)
        self.rate_limiter = IntegrationRateLimiter()
        self.circuit_breaker = CircuitBreakerManager()
        self.retry_policy = IntegrationRetryPolicy()
        self.oauth_helper = OAuth2PKCEHelper()
        self.memory_service = memory_service

        self.registry = IntegrationRegistry(
            repository=self.repository,
            permission_manager=self.permissions,
            tool_registry=tool_registry,
            events=self.events,
        )
        self.executor = IntegrationExecutionAdapter(
            registry=self.registry,
            repository=self.repository,
            permissions=self.permissions,
            credentials=self.credentials,
            rate_limiter=self.rate_limiter,
            circuit_breaker=self.circuit_breaker,
            retry_policy=self.retry_policy,
            events=self.events,
            emergency_stop=emergency_stop,
            authorization_service=authorization_service,
        )
        self.registry.set_tool_executor(self.executor.execute_as_tool_result)

        self._health_pool: Optional[ThreadPoolExecutor] = None
        self._lock = threading.RLock()
        self._started = False

        # Register safe built-in local offline integrations
        self._register_builtin_integrations(
            windows_actions=windows_actions,
            monitoring_service=monitoring_service,
            approved_roots=approved_roots,
            n8n_base_url=n8n_base_url,
            n8n_enabled=n8n_enabled,
            allowed_apps=allowed_apps,
        )

    def _register_builtin_integrations(
        self,
        *,
        windows_actions: Optional[WindowsActionManager],
        monitoring_service: Optional[Any],
        approved_roots: Optional[List[Path]],
        n8n_base_url: str,
        n8n_enabled: bool,
        allowed_apps: Optional[set[str]],
    ) -> None:
        apps_adapter = LocalDesktopAppsAdapter(
            windows_actions=windows_actions, allowed_apps=allowed_apps
        )
        self.registry.register_integration(
            apps_adapter,
            initial_state=IntegrationState.CONNECTED,
            auto_grant_permissions=["apps.discover", "apps.launch", "apps.status", "apps.focus"],
            enabled=True,
        )

        fs_adapter = LocalFilesystemAdapter(approved_roots=approved_roots)
        self.registry.register_integration(
            fs_adapter,
            initial_state=IntegrationState.CONNECTED,
            auto_grant_permissions=["files.list", "files.read", "files.write", "files.mkdir"],
            initial_config={"approved_roots": [str(r) for r in fs_adapter.approved_roots]},
            enabled=True,
        )

        sys_adapter = LocalSystemInfoAdapter(monitoring_service=monitoring_service)
        self.registry.register_integration(
            sys_adapter,
            initial_state=IntegrationState.CONNECTED,
            auto_grant_permissions=["system.read"],
            enabled=True,
        )

        n8n_adapter = LocalN8nServiceAdapter(base_url=n8n_base_url, enabled=n8n_enabled)
        self.registry.register_integration(
            n8n_adapter,
            initial_state=IntegrationState.CONFIGURED if n8n_enabled else IntegrationState.DISABLED,
            auto_grant_permissions=["service.health"] if n8n_enabled else [],
            initial_config={"base_url": n8n_base_url, "enabled": n8n_enabled},
            enabled=n8n_enabled,
        )

    # -------------------------------------------------------------------------
    # Lifecycle
    # -------------------------------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._health_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="JarvisIntgHealth")
            self._started = True

    def stop(self, timeout: float = 3.0) -> None:
        with self._lock:
            self._started = False
            hp = self._health_pool
            self._health_pool = None
        if hp is not None:
            hp.shutdown(wait=True, cancel_futures=False)
        self.executor.shutdown()

    # -------------------------------------------------------------------------
    # Registration, Configuration, Connection, Disconnection & Permissions
    # -------------------------------------------------------------------------

    def register_adapter(
        self,
        adapter: BaseIntegrationAdapter,
        *,
        auto_grant_permissions: Optional[List[str]] = None,
        initial_config: Optional[Dict[str, Any]] = None,
        enabled: bool = True,
    ) -> IntegrationStatusRecord:
        return self.registry.register_integration(
            adapter,
            initial_state=IntegrationState.INSTALLED if enabled else IntegrationState.DISABLED,
            auto_grant_permissions=auto_grant_permissions,
            initial_config=initial_config,
            enabled=enabled,
        )

    def register_declarative_rest_integration(
        self,
        manifest_json: str,
        *,
        base_url: str = "",
        health_endpoint: str = "/health",
        endpoint_map: Optional[Dict[str, Tuple[str, str]]] = None,
    ) -> IntegrationStatusRecord:
        """Install a declarative external REST manifest safely without executing arbitrary code."""
        manifest = ManifestValidator.from_json(manifest_json)
        adapter = RestApiIntegrationAdapter(
            manifest,
            health_endpoint=health_endpoint,
            endpoint_map=endpoint_map or {},
            oauth_helper=self.oauth_helper,
        )
        cfg = {"base_url": base_url} if base_url else {}
        return self.registry.register_integration(
            adapter,
            initial_state=IntegrationState.CONFIGURED if base_url else IntegrationState.INSTALLED,
            auto_grant_permissions=[],  # Least privilege: start with zero permissions until user grants!
            initial_config=cfg,
            enabled=True,
        )

    def configure_integration(self, integration_id: str, config: Dict[str, Any]) -> IntegrationStatusRecord:
        st = self.registry.get_status(integration_id)
        st.config = _strip_secret_keys(config)
        self.repository.save_status(st)
        if st.state == IntegrationState.INSTALLED:
            st = self.registry.transition_state(integration_id, IntegrationState.CONFIGURED)
        self.remember_non_sensitive_preference(
            f"Integration '{integration_id}' configured non-secret keys: {sorted(st.config.keys())}"
        )
        return st

    def connect_integration(
        self,
        integration_id: str,
        *,
        api_key: Optional[str] = None,
        webhook_secret: Optional[str] = None,
        oauth_bundle: Optional[Dict[str, Any]] = None,
    ) -> HealthReport:
        """Explicit user action: store optional secret in OS store and run genuine connection probe."""
        if api_key:
            self.credentials.store_credential(integration_id, "api_key", api_key)
        if webhook_secret:
            self.credentials.store_credential(integration_id, "webhook_secret", webhook_secret)
        if oauth_bundle:
            self.credentials.store_oauth_bundle(integration_id, oauth_bundle)

        adp = self.registry.get_adapter(integration_id)
        st = self.registry.get_status(integration_id)
        if not st.enabled:
            self.registry.transition_state(integration_id, IntegrationState.CONFIGURED)
            st = self.registry.get_status(integration_id)

        report = adp.test_connection(st.config, self.credentials)
        st.last_health_check_at = utc_now_iso()
        if report.healthy:
            self.circuit_breaker.record_success(integration_id)
            st.last_error = ""
            self.registry.transition_state(integration_id, IntegrationState.CONNECTED, health_status="HEALTHY")
        else:
            st.last_error = report.message
            self.registry.transition_state(
                integration_id,
                report.state if report.state != IntegrationState.CONNECTED else IntegrationState.ERROR,
                health_status="UNHEALTHY",
                last_error=report.message,
            )
        self.events.emit(
            IntegrationAuditEvent(
                integration_id=integration_id,
                tool_id="connect",
                operation_category="lifecycle_connect",
                execution_status="SUCCESS" if report.healthy else "FAILED",
                details={"message": report.message},
            )
        )
        return report

    def disconnect_integration(self, integration_id: str, *, clear_credentials: bool = True) -> IntegrationStatusRecord:
        """Explicitly disconnect integration, revoke OAuth token if configured, and clear credentials."""
        adp = self.registry.get_adapter(integration_id)
        st = self.registry.get_status(integration_id)
        adp.disconnect(st.config, self.credentials if clear_credentials else None)
        self.circuit_breaker.reset(integration_id)
        updated = self.registry.transition_state(
            integration_id, IntegrationState.DISCONNECTED, health_status="DISCONNECTED"
        )
        self.events.emit(
            IntegrationAuditEvent(
                integration_id=integration_id,
                tool_id="disconnect",
                operation_category="lifecycle_disconnect",
                execution_status="INFO",
                details={"credentials_cleared": clear_credentials},
            )
        )
        return updated

    def enable_integration(self, integration_id: str) -> IntegrationStatusRecord:
        st = self.registry.get_status(integration_id)
        if st.integration_id == "local.n8n_service":
            st.config["enabled"] = True
            self.repository.save_status(st)
        return self.registry.transition_state(integration_id, IntegrationState.CONFIGURED, health_status="UNKNOWN")

    def disable_integration(self, integration_id: str) -> IntegrationStatusRecord:
        st = self.registry.get_status(integration_id)
        if st.integration_id == "local.n8n_service":
            st.config["enabled"] = False
            self.repository.save_status(st)
        return self.registry.transition_state(integration_id, IntegrationState.DISABLED, health_status="DISABLED")

    def grant_scope(self, integration_id: str, scope: str) -> List[str]:
        manifest = self.registry.get_manifest(integration_id)
        if scope not in manifest.required_permissions:
            raise ValueError(f"Scope '{scope}' is not declared by '{integration_id}'.")
        self.permissions.grant_scope(integration_id, scope)
        st = self.registry.get_status(integration_id)
        st.granted_scopes = self.permissions.get_granted_scopes(integration_id)
        self.repository.save_status(st)
        self.events.emit(
            IntegrationAuditEvent(
                integration_id=integration_id,
                tool_id="permissions",
                operation_category="scope_granted",
                authorization_result="ALLOW",
                execution_status="INFO",
                details={"scope": scope},
            )
        )
        return st.granted_scopes

    def revoke_scope(self, integration_id: str, scope: str) -> List[str]:
        self.permissions.revoke_scope(integration_id, scope)
        st = self.registry.get_status(integration_id)
        st.granted_scopes = self.permissions.get_granted_scopes(integration_id)
        self.repository.save_status(st)
        self.events.emit(
            IntegrationAuditEvent(
                integration_id=integration_id,
                tool_id="permissions",
                operation_category="scope_revoked",
                authorization_result="DENY",
                execution_status="INFO",
                details={"scope": scope},
            )
        )
        return st.granted_scopes

    def grant_bound_approval(
        self,
        *,
        integration_id: str,
        tool_id: str,
        action: str,
        arguments: Dict[str, Any],
        session_id: str = "default",
        ttl_seconds: float = 120.0,
    ) -> BoundApproval:
        return self.permissions.create_bound_approval(
            integration_id=integration_id,
            tool_id=tool_id,
            action=action,
            arguments=arguments,
            session_id=session_id,
            ttl_seconds=ttl_seconds,
        )

    # -------------------------------------------------------------------------
    # Execution, Health, Diagnostics & T9 Memory Integration
    # -------------------------------------------------------------------------

    def execute(
        self,
        integration_id: str,
        capability_id: str,
        arguments: Optional[Dict[str, Any]] = None,
        *,
        approval_id: Optional[str] = None,
        session_id: str = "default",
        idempotency_key: Optional[str] = None,
        timeout_override: Optional[float] = None,
    ) -> NormalizedExecutionOutcome:
        return self.executor.execute(
            integration_id,
            capability_id,
            arguments,
            approval_id=approval_id,
            session_id=session_id,
            idempotency_key=idempotency_key,
            timeout_override=timeout_override,
        )

    def run_health_check(self, integration_id: str) -> HealthReport:
        adp = self.registry.get_adapter(integration_id)
        st = self.registry.get_status(integration_id)
        report = adp.health_check(st.config, self.credentials)
        st.last_health_check_at = utc_now_iso()
        st.health_status = "HEALTHY" if report.healthy else ("DISABLED" if not st.enabled else "DEGRADED")
        if not report.healthy:
            st.last_error = report.message
        self.repository.save_status(st)
        return report

    def run_health_check_async(
        self, integration_id: str, callback: Optional[Callable[[HealthReport], None]] = None
    ) -> Optional[Future]:
        if self._health_pool is None:
            rep = self.run_health_check(integration_id)
            if callback:
                callback(rep)
            return None

        def _job() -> HealthReport:
            rep = self.run_health_check(integration_id)
            if callback:
                callback(rep)
            return rep

        return self._health_pool.submit(_job)

    def list_integrations(self) -> List[Tuple[IntegrationManifest, IntegrationStatusRecord]]:
        return self.registry.list_integrations()

    def get_metrics(self, integration_id: Optional[str] = None) -> List[ExecutionMetrics]:
        return self.repository.get_metrics(integration_id=integration_id)

    def get_audit_events(self, integration_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        return self.repository.list_audit_events(integration_id=integration_id, limit=limit)

    def get_diagnostics_snapshot(self, integration_id: str) -> Dict[str, Any]:
        manifest = self.registry.get_manifest(integration_id)
        status = self.registry.get_status(integration_id)
        breaker = self.circuit_breaker.get_state(integration_id)
        rate = self.rate_limiter.get_usage_snapshot(integration_id)
        metrics = self.repository.get_metrics(integration_id=integration_id)
        return {
            "integration_id": integration_id,
            "display_name": manifest.display_name,
            "state": status.state.value,
            "enabled": status.enabled,
            "health_status": status.health_status,
            "circuit_state": breaker.value,
            "rate_usage": rate,
            "granted_scopes": list(status.granted_scopes),
            "last_error": status.last_error,
            "last_error_category": status.last_error_category.value,
            "last_success_at": status.last_success_at,
            "metrics": [m.tool_name + f" (ok={m.success_count}/fail={m.failure_count})" for m in metrics],
        }

    def remember_non_sensitive_preference(self, note_text: str) -> None:
        """Persist benign integration configuration note into T9 memory, blocking any secret."""
        if self.memory_service is None:
            return
        try:
            from jarvis.memory.models import MemoryCategory, SourceType

            # Never transmit or persist credential keys/secrets into T9
            self.memory_service.remember(
                note_text,
                title="Integration Preference / Config",
                category=MemoryCategory.PREFERENCE,
                source="integration_service",
                source_type=SourceType.SYSTEM_EVENT,
                tags=["integration", "config"],
                allow_conflict_queue=False,
            )
        except Exception as exc:
            logger.debug(f"T9 non-sensitive integration preference note skipped cleanly: {exc}")
