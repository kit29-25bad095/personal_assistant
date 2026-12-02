"""Offline-capable local integrations: Windows apps, sandboxed filesystem, system info, and local n8n."""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import psutil

from jarvis.automation.windows_actions import WindowsActionManager
from jarvis.integrations.credential_store import CredentialManager
from jarvis.integrations.integration_base import BaseIntegrationAdapter
from jarvis.integrations.models import (
    AuthType,
    CapabilitySpec,
    ErrorCategory,
    HealthReport,
    IntegrationManifest,
    IntegrationRiskLevel,
    IntegrationState,
    NetworkRequirement,
    NormalizedExecutionOutcome,
)
from jarvis.integrations.n8n_client import N8nClient
from jarvis.monitoring.system_metrics import SystemMetricsCollector
from jarvis.utils.diagnostics import get_system_vitals

logger = logging.getLogger("jarvis.integrations.local")


# =============================================================================
# A. Local Windows Desktop Applications Integration
# =============================================================================


class LocalDesktopAppsAdapter(BaseIntegrationAdapter):
    """Discover, inspect status, launch, focus, and safely close allowlisted Windows applications."""

    def __init__(self, windows_actions: Optional[WindowsActionManager] = None, allowed_apps: Optional[set[str]] = None) -> None:
        self.windows_actions = windows_actions or WindowsActionManager()
        self.allowed_apps = {a.lower() for a in (allowed_apps or self.windows_actions.APP_CANDIDATES.keys())}
        self._manifest = IntegrationManifest(
            integration_id="local.windows_apps",
            display_name="Windows Desktop Applications",
            description="Discover, verify status, launch, focus, and safely close allowlisted Windows applications.",
            version="1.0.0",
            provider="Microsoft Windows 11",
            required_permissions=["apps.discover", "apps.launch", "apps.status", "apps.focus", "apps.close"],
            auth_type=AuthType.LOCAL_TRUSTED,
            network_requirement=NetworkRequirement.OFFLINE,
            offline_capable=True,
            risk_level=IntegrationRiskLevel.MEDIUM,
            capabilities=[
                CapabilitySpec(
                    capability_id="discover_apps",
                    tool_name="app_discover",
                    description="List allowlisted Windows desktop applications and whether their binaries exist.",
                    operation_category="read",
                    risk_level=IntegrationRiskLevel.READ_ONLY,
                    required_permissions=["apps.discover"],
                    output_schema={"apps": {"type": "list"}},
                ),
                CapabilitySpec(
                    capability_id="app_status",
                    tool_name="app_status",
                    description="Check whether an allowlisted application is currently running and read PID/memory.",
                    operation_category="read",
                    risk_level=IntegrationRiskLevel.READ_ONLY,
                    required_permissions=["apps.status"],
                    input_schema={"app": {"type": "str", "required": True}},
                ),
                CapabilitySpec(
                    capability_id="launch_app",
                    tool_name="app_launch",
                    description="Launch an allowlisted Windows application safely without shell execution.",
                    operation_category="execute",
                    risk_level=IntegrationRiskLevel.LOW,
                    required_permissions=["apps.launch"],
                    input_schema={"app": {"type": "str", "required": True}},
                    is_idempotent=True,
                ),
                CapabilitySpec(
                    capability_id="focus_app",
                    tool_name="app_focus",
                    description="Bring a running allowlisted application window to the foreground.",
                    operation_category="execute",
                    risk_level=IntegrationRiskLevel.LOW,
                    required_permissions=["apps.focus"],
                    input_schema={"app": {"type": "str", "required": True}},
                ),
                CapabilitySpec(
                    capability_id="close_app",
                    tool_name="app_close",
                    description="Close an allowlisted running application (requires explicit HIGH approval).",
                    operation_category="execute",
                    risk_level=IntegrationRiskLevel.HIGH,
                    required_permissions=["apps.close"],
                    input_schema={"app": {"type": "str", "required": True}},
                    requires_approval=True,
                    is_reversible=False,
                    is_idempotent=False,
                ),
            ],
        )

    @property
    def manifest(self) -> IntegrationManifest:
        return self._manifest

    def test_connection(self, config: Dict[str, Any], credentials: Optional[CredentialManager] = None) -> HealthReport:
        return HealthReport(
            integration_id=self._manifest.integration_id,
            healthy=True,
            state=IntegrationState.CONNECTED,
            message=f"{len(self.allowed_apps)} allowlisted desktop app aliases available offline.",
        )

    def health_check(self, config: Dict[str, Any], credentials: Optional[CredentialManager] = None) -> HealthReport:
        return self.test_connection(config, credentials)

    def _check_allowlist(self, app_alias: str) -> str:
        clean = (app_alias or "").strip().lower()
        if clean not in self.allowed_apps:
            return ""
        return clean

    def _find_matching_procs(self, alias: str) -> List[psutil.Process]:
        candidates = {c.lower() for c in self.windows_actions.APP_CANDIDATES.get(alias, [f"{alias}.exe"])}
        matched: List[psutil.Process] = []
        for proc in psutil.process_iter(attrs=["pid", "name"]):
            try:
                pname = (proc.info.get("name") or "").lower()
                if pname in candidates:
                    matched.append(proc)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return matched

    def execute_capability(
        self,
        capability_id: str,
        arguments: Dict[str, Any],
        *,
        config: Dict[str, Any],
        credentials: Optional[CredentialManager] = None,
        cancel_event: Optional[threading.Event] = None,
        idempotency_key: Optional[str] = None,
    ) -> NormalizedExecutionOutcome:
        if capability_id == "discover_apps":
            items = []
            for alias in sorted(self.allowed_apps):
                resolved = self.windows_actions.resolve_application(alias)
                items.append({"alias": alias, "executable": resolved})
            return NormalizedExecutionOutcome(success=True, output=items)

        raw_app = str(arguments.get("app") or "").strip()
        alias = self._check_allowlist(raw_app)
        if not alias:
            return NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.PERMISSION_DENIED,
                error_message=f"Application '{raw_app}' is not in the JARVIS approved allowlist.",
            )

        if capability_id == "app_status":
            procs = self._find_matching_procs(alias)
            return NormalizedExecutionOutcome(
                success=True,
                output={
                    "app": alias,
                    "running": len(procs) > 0,
                    "pids": [p.pid for p in procs[:10]],
                },
            )

        if capability_id == "launch_app":
            ok, msg = self.windows_actions.launch_application(alias)
            return NormalizedExecutionOutcome(
                success=ok,
                output=msg if ok else None,
                error_category=ErrorCategory.NONE if ok else ErrorCategory.OPERATION_FAILED,
                error_message="" if ok else msg,
            )

        if capability_id == "focus_app":
            procs = self._find_matching_procs(alias)
            if not procs:
                return NormalizedExecutionOutcome(
                    success=False,
                    output=None,
                    error_category=ErrorCategory.PROVIDER_UNAVAILABLE,
                    error_message=f"Application '{alias}' is not currently running.",
                )
            focused = self._focus_pids({p.pid for p in procs})
            return NormalizedExecutionOutcome(
                success=focused,
                output=f"Focused '{alias}'." if focused else None,
                error_category=ErrorCategory.NONE if focused else ErrorCategory.OPERATION_FAILED,
                error_message="" if focused else f"No foreground window found for '{alias}'.",
            )

        if capability_id == "close_app":
            procs = self._find_matching_procs(alias)
            if not procs:
                return NormalizedExecutionOutcome(
                    success=True,
                    output=f"Application '{alias}' is already closed.",
                )
            closed_count = 0
            for p in procs:
                try:
                    p.terminate()
                    closed_count += 1
                except Exception:
                    pass
            return NormalizedExecutionOutcome(
                success=closed_count > 0,
                output=f"Terminated {closed_count} allowlisted process(es) for '{alias}'.",
                error_category=ErrorCategory.NONE if closed_count > 0 else ErrorCategory.OPERATION_FAILED,
            )

        return NormalizedExecutionOutcome(
            success=False,
            output=None,
            error_category=ErrorCategory.INVALID_REQUEST,
            error_message=f"Unsupported capability '{capability_id}'.",
        )

    @staticmethod
    def _focus_pids(pids: set[int]) -> bool:
        if os.name != "nt":
            return False
        try:
            import ctypes
            import ctypes.wintypes as wt

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            found_hwnd: List[int] = []

            @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
            def _enum_cb(hwnd, _lp):
                if user32.IsWindowVisible(hwnd):
                    pid = wt.DWORD()
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if pid.value in pids:
                        found_hwnd.append(hwnd)
                        return False
                return True

            user32.EnumWindows(_enum_cb, 0)
            if not found_hwnd:
                return False
            user32.SetForegroundWindow(found_hwnd[0])
            return True
        except Exception:
            return False


# =============================================================================
# B. Scoped Local Filesystem Integration (Traversal Protected)
# =============================================================================


class LocalFilesystemAdapter(BaseIntegrationAdapter):
    """Strict root-jailed file and folder operations with traversal rejection."""

    MAX_READ_BYTES = 16384

    def __init__(self, approved_roots: Optional[List[Path]] = None, legacy_memory: Optional[Any] = None) -> None:
        self.approved_roots = [Path(p).resolve() for p in (approved_roots or [Path.cwd()])]
        self.legacy_memory = legacy_memory
        self._manifest = IntegrationManifest(
            integration_id="local.filesystem",
            display_name="Approved Local Files & Folders",
            description="Safely list, search, read, create, move, and authorized-delete inside approved folders.",
            version="1.0.0",
            provider="Windows Filesystem",
            required_permissions=[
                "files.list",
                "files.read",
                "files.write",
                "files.mkdir",
                "files.move",
                "files.delete",
            ],
            auth_type=AuthType.LOCAL_TRUSTED,
            network_requirement=NetworkRequirement.OFFLINE,
            offline_capable=True,
            risk_level=IntegrationRiskLevel.MEDIUM,
            capabilities=[
                CapabilitySpec(
                    capability_id="list_files",
                    tool_name="fs_list",
                    description="List files inside an approved directory.",
                    operation_category="read",
                    risk_level=IntegrationRiskLevel.READ_ONLY,
                    required_permissions=["files.list"],
                    input_schema={"path": {"type": "str", "required": True}, "pattern": {"type": "str", "required": False}},
                ),
                CapabilitySpec(
                    capability_id="search_files",
                    tool_name="fs_search",
                    description="Search for files matching a query inside an approved directory.",
                    operation_category="read",
                    risk_level=IntegrationRiskLevel.READ_ONLY,
                    required_permissions=["files.list"],
                    input_schema={"path": {"type": "str", "required": True}, "query": {"type": "str", "required": True}},
                ),
                CapabilitySpec(
                    capability_id="read_text_file",
                    tool_name="fs_read_text",
                    description="Read bounded UTF-8 text from an approved file.",
                    operation_category="read",
                    risk_level=IntegrationRiskLevel.READ_ONLY,
                    required_permissions=["files.read"],
                    input_schema={"path": {"type": "str", "required": True}},
                ),
                CapabilitySpec(
                    capability_id="create_folder",
                    tool_name="fs_mkdir",
                    description="Create a folder inside an approved directory.",
                    operation_category="write",
                    risk_level=IntegrationRiskLevel.LOW,
                    required_permissions=["files.mkdir"],
                    input_schema={"path": {"type": "str", "required": True}},
                ),
                CapabilitySpec(
                    capability_id="create_note_file",
                    tool_name="fs_create_note",
                    description="Create a plain-text note file inside an approved directory.",
                    operation_category="write",
                    risk_level=IntegrationRiskLevel.LOW,
                    required_permissions=["files.write"],
                    input_schema={"path": {"type": "str", "required": True}, "content": {"type": "str", "required": True}},
                    is_idempotent=True,
                ),
                CapabilitySpec(
                    capability_id="copy_or_move_file",
                    tool_name="fs_move_or_copy",
                    description="Copy or move a file between approved paths (requires authorization).",
                    operation_category="write",
                    risk_level=IntegrationRiskLevel.MEDIUM,
                    required_permissions=["files.move"],
                    input_schema={
                        "src": {"type": "str", "required": True},
                        "dst": {"type": "str", "required": True},
                        "mode": {"type": "str", "required": False},
                    },
                    requires_approval=True,
                    is_idempotent=False,
                ),
                CapabilitySpec(
                    capability_id="delete_file",
                    tool_name="fs_delete",
                    description="Delete a file inside an approved directory (HIGH risk, requires explicit approval).",
                    operation_category="delete",
                    risk_level=IntegrationRiskLevel.HIGH,
                    required_permissions=["files.delete"],
                    input_schema={"path": {"type": "str", "required": True}},
                    requires_approval=True,
                    is_reversible=False,
                    is_idempotent=False,
                ),
            ],
        )

    @property
    def manifest(self) -> IntegrationManifest:
        return self._manifest

    def resolve_approved_path(self, raw_path: str, config: Dict[str, Any]) -> Optional[Path]:
        """Canonicalize and verify path stays strictly within approved roots (blocking .. and outside paths)."""
        if not raw_path or "\x00" in raw_path:
            return None
        roots = [Path(p).resolve() for p in config.get("approved_roots", [])] or self.approved_roots
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = roots[0] / candidate
        try:
            resolved = candidate.resolve(strict=False)
        except Exception:
            return None
        for root in roots:
            try:
                resolved.relative_to(root)
                return resolved
            except ValueError:
                continue
        return None

    def test_connection(self, config: Dict[str, Any], credentials: Optional[CredentialManager] = None) -> HealthReport:
        roots = [Path(p).resolve() for p in config.get("approved_roots", [])] or self.approved_roots
        existing = [str(r) for r in roots if r.exists()]
        return HealthReport(
            integration_id=self._manifest.integration_id,
            healthy=len(existing) > 0,
            state=IntegrationState.CONNECTED if existing else IntegrationState.DEGRADED,
            message=f"Approved directory scope active ({len(existing)} root(s) present).",
        )

    def health_check(self, config: Dict[str, Any], credentials: Optional[CredentialManager] = None) -> HealthReport:
        return self.test_connection(config, credentials)

    def execute_capability(
        self,
        capability_id: str,
        arguments: Dict[str, Any],
        *,
        config: Dict[str, Any],
        credentials: Optional[CredentialManager] = None,
        cancel_event: Optional[threading.Event] = None,
        idempotency_key: Optional[str] = None,
    ) -> NormalizedExecutionOutcome:
        if capability_id == "copy_or_move_file":
            src = self.resolve_approved_path(str(arguments.get("src") or ""), config)
            dst = self.resolve_approved_path(str(arguments.get("dst") or ""), config)
            if not src or not dst:
                return NormalizedExecutionOutcome(
                    success=False,
                    output=None,
                    error_category=ErrorCategory.PERMISSION_DENIED,
                    error_message="Path traversal or unapproved directory rejected.",
                )
            if not src.exists() or not src.is_file():
                return NormalizedExecutionOutcome(
                    success=False,
                    output=None,
                    error_category=ErrorCategory.INVALID_REQUEST,
                    error_message=f"Source file '{src}' does not exist.",
                )
            mode = str(arguments.get("mode") or "copy").lower()
            dst.parent.mkdir(parents=True, exist_ok=True)
            if mode == "move":
                shutil.move(str(src), str(dst))
                return NormalizedExecutionOutcome(success=True, output=f"Moved file to {dst}.")
            shutil.copy2(str(src), str(dst))
            return NormalizedExecutionOutcome(success=True, output=f"Copied file to {dst}.")

        target = self.resolve_approved_path(str(arguments.get("path") or ""), config)
        if target is None:
            return NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.PERMISSION_DENIED,
                error_message="Path traversal attempt or access outside approved directories blocked.",
            )

        if capability_id == "list_files":
            if not target.is_dir():
                return NormalizedExecutionOutcome(
                    success=False,
                    output=None,
                    error_category=ErrorCategory.INVALID_REQUEST,
                    error_message=f"'{target}' is not a directory.",
                )
            pat = str(arguments.get("pattern") or "*")
            entries = sorted(
                [{"name": p.name, "is_dir": p.is_dir(), "path": str(p)} for p in target.glob(pat)][:50],
                key=lambda x: x["name"],
            )
            return NormalizedExecutionOutcome(success=True, output=entries)

        if capability_id == "search_files":
            if not target.is_dir():
                return NormalizedExecutionOutcome(
                    success=False,
                    output=None,
                    error_category=ErrorCategory.INVALID_REQUEST,
                    error_message=f"'{target}' is not a directory.",
                )
            q = str(arguments.get("query") or "").strip()
            matches: List[Dict[str, Any]] = []
            for p in target.rglob(f"*{q}*"):
                if p.is_file():
                    matches.append({"name": p.name, "path": str(p), "mtime": p.stat().st_mtime})
                    if len(matches) >= 25:
                        break
            matches.sort(key=lambda x: x["mtime"], reverse=True)
            return NormalizedExecutionOutcome(success=True, output=matches)

        if capability_id == "read_text_file":
            if not target.is_file():
                return NormalizedExecutionOutcome(
                    success=False,
                    output=None,
                    error_category=ErrorCategory.INVALID_REQUEST,
                    error_message=f"File '{target}' does not exist.",
                )
            raw = target.read_bytes()[: self.MAX_READ_BYTES]
            text = raw.decode("utf-8", errors="replace")
            return NormalizedExecutionOutcome(success=True, output={"path": str(target), "content": text})

        if capability_id == "create_folder":
            target.mkdir(parents=True, exist_ok=True)
            return NormalizedExecutionOutcome(success=True, output=f"Folder ready: {target}")

        if capability_id == "create_note_file":
            target.parent.mkdir(parents=True, exist_ok=True)
            content = str(arguments.get("content") or "")
            target.write_text(content, encoding="utf-8")
            return NormalizedExecutionOutcome(success=True, output=f"Saved note file at {target}")

        if capability_id == "delete_file":
            if not target.exists() or not target.is_file():
                return NormalizedExecutionOutcome(
                    success=False,
                    output=None,
                    error_category=ErrorCategory.INVALID_REQUEST,
                    error_message=f"Target file '{target}' does not exist.",
                )
            target.unlink()
            return NormalizedExecutionOutcome(success=True, output=f"Deleted approved file {target}")

        return NormalizedExecutionOutcome(
            success=False,
            output=None,
            error_category=ErrorCategory.INVALID_REQUEST,
            error_message=f"Unsupported filesystem capability '{capability_id}'.",
        )


# =============================================================================
# C. Windows System Integration (Read-Only Vitals & T8 Summary)
# =============================================================================


class LocalSystemInfoAdapter(BaseIntegrationAdapter):
    """Read-only Windows system vitals, battery, disk, uptime, network, and T8 health bridge."""

    def __init__(self, monitoring_service: Optional[Any] = None) -> None:
        self.metrics_collector = SystemMetricsCollector()
        self.monitoring_service = monitoring_service
        self._manifest = IntegrationManifest(
            integration_id="local.windows_system",
            display_name="Windows System Telemetry",
            description="Read hardware vitals, battery/AC power, disk space, uptime, network summary, and T8 health.",
            version="1.0.0",
            provider="Microsoft Windows 11",
            required_permissions=["system.read"],
            auth_type=AuthType.LOCAL_TRUSTED,
            network_requirement=NetworkRequirement.OFFLINE,
            offline_capable=True,
            risk_level=IntegrationRiskLevel.READ_ONLY,
            capabilities=[
                CapabilitySpec(
                    capability_id="system_snapshot",
                    tool_name="win_system_snapshot",
                    description="Read current CPU, RAM, disk, battery/AC, network, and uptime telemetry.",
                    operation_category="read",
                    risk_level=IntegrationRiskLevel.READ_ONLY,
                    required_permissions=["system.read"],
                ),
            ],
        )

    @property
    def manifest(self) -> IntegrationManifest:
        return self._manifest

    def test_connection(self, config: Dict[str, Any], credentials: Optional[CredentialManager] = None) -> HealthReport:
        return HealthReport(
            integration_id=self._manifest.integration_id,
            healthy=True,
            state=IntegrationState.CONNECTED,
            message="Local Windows telemetry sensors active offline.",
        )

    def health_check(self, config: Dict[str, Any], credentials: Optional[CredentialManager] = None) -> HealthReport:
        return self.test_connection(config, credentials)

    def execute_capability(
        self,
        capability_id: str,
        arguments: Dict[str, Any],
        *,
        config: Dict[str, Any],
        credentials: Optional[CredentialManager] = None,
        cancel_event: Optional[threading.Event] = None,
        idempotency_key: Optional[str] = None,
    ) -> NormalizedExecutionOutcome:
        if capability_id != "system_snapshot":
            return NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.INVALID_REQUEST,
                error_message=f"Unsupported capability '{capability_id}'.",
            )
        vitals = get_system_vitals()
        samples = self.metrics_collector.collect_all()
        snapshot = {
            "os": vitals.get("os"),
            "cpu_percent": vitals.get("cpu_percent"),
            "memory_free_gb": vitals.get("memory_free_gb"),
            "memory_percent": vitals.get("memory_percent"),
            "disk_free_gb": vitals.get("disk_free_gb"),
            "battery": samples.get("battery_percent").to_dict() if "battery_percent" in samples else None,
            "power_plugged": samples.get("power_plugged").to_dict() if "power_plugged" in samples else None,
            "uptime_hours": samples.get("uptime_hours").to_dict() if "uptime_hours" in samples else None,
            "network_up": samples.get("network_up").to_dict() if "network_up" in samples else None,
            "active_alerts": len(self.monitoring_service.list_alerts(limit=10))
            if self.monitoring_service is not None
            else 0,
        }
        return NormalizedExecutionOutcome(success=True, output=snapshot)


# =============================================================================
# D. Local Configurable Service Integration (n8n Wrapper)
# =============================================================================


class LocalN8nServiceAdapter(BaseIntegrationAdapter):
    """Integrates optional locally hosted n8n server without assuming availability."""

    def __init__(self, base_url: str = "http://localhost:5678", enabled: bool = False) -> None:
        self.default_base_url = base_url
        self.default_enabled = enabled
        self._manifest = IntegrationManifest(
            integration_id="local.n8n_service",
            display_name="Local n8n Workflow Engine",
            description="Optional local n8n webhook service health check and approved workflow trigger.",
            version="1.0.0",
            provider="n8n Local",
            required_permissions=["service.health", "service.trigger"],
            auth_type=AuthType.WEBHOOK_SECRET,
            network_requirement=NetworkRequirement.LOCALHOST_ONLY,
            offline_capable=False,
            risk_level=IntegrationRiskLevel.MEDIUM,
            capabilities=[
                CapabilitySpec(
                    capability_id="service_health",
                    tool_name="n8n_service_health",
                    description="Probe whether configured local n8n instance is reachable.",
                    operation_category="read",
                    risk_level=IntegrationRiskLevel.READ_ONLY,
                    required_permissions=["service.health"],
                    is_idempotent=True,
                ),
                CapabilitySpec(
                    capability_id="trigger_workflow",
                    tool_name="n8n_trigger_workflow",
                    description="Send an approved trigger payload to local n8n (requires confirmation).",
                    operation_category="execute",
                    risk_level=IntegrationRiskLevel.MEDIUM,
                    required_permissions=["service.trigger"],
                    input_schema={
                        "task_id": {"type": "int", "required": True},
                        "message": {"type": "str", "required": True},
                        "remind_at_iso": {"type": "str", "required": True},
                    },
                    is_idempotent=False,
                    has_external_effects=True,
                    requires_approval=True,
                ),
            ],
        )

    @property
    def manifest(self) -> IntegrationManifest:
        return self._manifest

    def _make_client(self, config: Dict[str, Any], credentials: Optional[CredentialManager]) -> N8nClient:
        secret = credentials.get_credential(self._manifest.integration_id, "webhook_secret") if credentials else None
        return N8nClient(
            base_url=str(config.get("base_url") or self.default_base_url),
            webhook_secret=secret,
            enabled=bool(config.get("enabled", self.default_enabled)),
        )

    def test_connection(self, config: Dict[str, Any], credentials: Optional[CredentialManager] = None) -> HealthReport:
        client = self._make_client(config, credentials)
        if not client.enabled:
            return HealthReport(
                integration_id=self._manifest.integration_id,
                healthy=False,
                state=IntegrationState.DISABLED,
                message="Local n8n integration is explicitly disabled.",
            )
        ok = client.is_reachable()
        return HealthReport(
            integration_id=self._manifest.integration_id,
            healthy=ok,
            state=IntegrationState.CONNECTED if ok else IntegrationState.DISCONNECTED,
            message="Local n8n reachable." if ok else f"Local n8n unreachable at {client.base_url}.",
        )

    def health_check(self, config: Dict[str, Any], credentials: Optional[CredentialManager] = None) -> HealthReport:
        return self.test_connection(config, credentials)

    def execute_capability(
        self,
        capability_id: str,
        arguments: Dict[str, Any],
        *,
        config: Dict[str, Any],
        credentials: Optional[CredentialManager] = None,
        cancel_event: Optional[threading.Event] = None,
        idempotency_key: Optional[str] = None,
    ) -> NormalizedExecutionOutcome:
        client = self._make_client(config, credentials)
        if capability_id == "service_health":
            reachable = client.is_reachable()
            return NormalizedExecutionOutcome(
                success=True,
                output={"enabled": client.enabled, "base_url": client.base_url, "reachable": reachable},
            )
        if capability_id == "trigger_workflow":
            res = client.trigger_reminder_workflow(
                task_id=int(arguments["task_id"]),
                message=str(arguments["message"]),
                remind_at_iso=str(arguments["remind_at_iso"]),
                correlation_id=idempotency_key,
            )
            if res.success:
                return NormalizedExecutionOutcome(success=True, output=res.response_data)
            err = res.error or "n8n dispatch failed"
            cat = ErrorCategory.UNKNOWN_OUTCOME if "timed out" in err.lower() else ErrorCategory.PROVIDER_UNAVAILABLE
            return NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=cat,
                error_message=err,
                is_unknown_outcome=(cat == ErrorCategory.UNKNOWN_OUTCOME),
                is_verified=False,
            )
        return NormalizedExecutionOutcome(
            success=False,
            output=None,
            error_category=ErrorCategory.INVALID_REQUEST,
            error_message=f"Unsupported n8n capability '{capability_id}'.",
        )
