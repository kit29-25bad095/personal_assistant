"""Worker-side explicit RemoteCapabilityRegistry & initial 5 safe capabilities (Gate 6)."""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from jarvis.__version__ import __version__ as JARVIS_APP_VERSION
from jarvis.distributed.exceptions import RemoteCapabilityError, RemoteTaskValidationError
from jarvis.distributed.execution.models import (
    RemoteCapabilitySpec,
    RemoteExecutionConfig,
    RemoteExecutionContext,
)
from jarvis.distributed.identity.models import FORBIDDEN_REMOTE_CAPABILITY_NAMES
from jarvis.monitoring.models import AlertRecord, AlertSeverity
from jarvis.monitoring.system_metrics import SystemMetricsCollector
from jarvis.security.exceptions import PathSecurityError
from jarvis.security.models import UnifiedRiskLevel
from jarvis.security.path_security import validate_approved_path
from jarvis.security.secret_detection import redact_text

logger = logging.getLogger("jarvis.distributed.execution.capabilities")

_VALID_SCHEMA_TYPES = {"str", "int", "float", "bool", "list", "dict"}
_FORBIDDEN_CAP_SUBSTRINGS = (
    "shell",
    "powershell",
    "pwsh",
    "arbitrary_exec",
    "eval",
    "exec",
    "python_code",
    "script_exec",
    "write_file",
    "delete_file",
    "move_file",
    "registry",
)
_DANGEROUS_ARG_KEYS = frozenset(
    {
        "code",
        "eval",
        "exec",
        "script",
        "python_code",
        "shell_command",
        "powershell_script",
        "raw_command",
        "__import__",
    }
)
_DANGEROUS_ARG_RE = re.compile(
    r"(?:<\s*script\b|javascript:|__import__\s*\(|\beval\s*\(|\bexec\s*\(|subprocess\.(?:run|Popen|call)|os\.system\s*\()",
    re.IGNORECASE,
)
_FORBIDDEN_READ_FILENAMES = (
    ".env",
    "id_rsa",
    "id_ed25519",
    ".pem",
    ".key",
    ".pfx",
    ".p12",
    "secret",
    "credential",
    "password",
    "token",
)
_DISALLOWED_URL_SCHEME_RE = re.compile(r"(?:https?|file|ms-settings|cmd|javascript):", re.IGNORECASE)


def _python_type_matches(value: Any, expected: str) -> bool:
    if expected == "str":
        return isinstance(value, str)
    if expected == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "float":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "bool":
        return isinstance(value, bool)
    if expected == "list":
        return isinstance(value, list)
    if expected == "dict":
        return isinstance(value, dict)
    return False


class RemoteCapabilityRegistry:
    """Explicit worker-side registry refusing duplicate, unknown, forbidden, or unvalidated capabilities."""

    def __init__(self, *, allowed_policy_capabilities: Optional[Iterable[str]] = None) -> None:
        self._specs: Dict[str, RemoteCapabilitySpec] = {}
        self._policy_allow: Optional[set[str]] = (
            {c.strip().lower() for c in allowed_policy_capabilities if str(c).strip()}
            if allowed_policy_capabilities is not None
            else None
        )
        self._lock = threading.RLock()

    @staticmethod
    def validate_capability_spec(spec: RemoteCapabilitySpec) -> str:
        clean_id = (spec.capability_id or "").strip().lower()
        if not clean_id or len(clean_id) > 64 or not re.match(r"^[a-z][a-z0-9._-]{1,63}$", clean_id):
            raise RemoteCapabilityError(f"Invalid remote capability ID '{spec.capability_id}'.")
        if clean_id in FORBIDDEN_REMOTE_CAPABILITY_NAMES or any(
            sub in clean_id for sub in _FORBIDDEN_CAP_SUBSTRINGS
        ):
            raise RemoteCapabilityError(f"Forbidden remote capability '{clean_id}' rejected.")
        if not callable(spec.handler):
            raise RemoteCapabilityError(f"Capability '{clean_id}' requires a callable Python handler.")
        if not spec.allowed_resource_scope or ".." in spec.allowed_resource_scope:
            raise RemoteCapabilityError(f"Invalid resource scope on capability '{clean_id}'.")
        if spec.timeout_seconds <= 0 or spec.timeout_seconds > 300.0:
            raise RemoteCapabilityError(f"Invalid timeout_seconds on capability '{clean_id}'.")
        if spec.max_output_bytes < 64 or spec.max_output_bytes > 200_000:
            raise RemoteCapabilityError(f"Invalid max_output_bytes on capability '{clean_id}'.")
        if not isinstance(spec.input_schema, dict) or not isinstance(spec.output_schema, dict):
            raise RemoteCapabilityError(f"Schemas for '{clean_id}' must be dictionaries.")

        for field_name, rules in spec.input_schema.items():
            if not isinstance(rules, dict):
                raise RemoteCapabilityError(f"Malformed input schema rule for '{clean_id}.{field_name}'.")
            ftype = str(rules.get("type", "")).strip()
            if ftype not in _VALID_SCHEMA_TYPES:
                raise RemoteCapabilityError(
                    f"Unsupported input schema type '{ftype}' for '{clean_id}.{field_name}'."
                )
        return clean_id

    def register(self, spec: RemoteCapabilitySpec) -> None:
        clean_id = self.validate_capability_spec(spec)
        with self._lock:
            if clean_id in self._specs:
                raise RemoteCapabilityError(f"Duplicate remote capability registration '{clean_id}' rejected.")
            if self._policy_allow is not None and clean_id not in self._policy_allow:
                raise RemoteCapabilityError(f"Capability '{clean_id}' denied by local worker allowlist policy.")
            self._specs[clean_id] = spec

    def get(self, capability_id: str) -> Optional[RemoteCapabilitySpec]:
        clean = (capability_id or "").strip().lower()
        with self._lock:
            return self._specs.get(clean)

    def require(self, capability_id: str, *, require_enabled: bool = True) -> RemoteCapabilitySpec:
        spec = self.get(capability_id)
        if spec is None:
            raise RemoteCapabilityError(f"Unknown remote capability '{capability_id}'.")
        if require_enabled and not spec.enabled:
            raise RemoteCapabilityError(f"Remote capability '{spec.capability_id}' is disabled.")
        if self._policy_allow is not None and spec.capability_id not in self._policy_allow:
            raise RemoteCapabilityError(f"Remote capability '{spec.capability_id}' disallowed by local policy.")
        return spec

    def list_capabilities(self, *, enabled_only: bool = False) -> List[RemoteCapabilitySpec]:
        with self._lock:
            items = list(self._specs.values())
        return [s for s in items if (not enabled_only or s.enabled)]

    @staticmethod
    def validate_arguments(spec: RemoteCapabilitySpec, arguments: Dict[str, Any]) -> None:
        if not isinstance(arguments, dict):
            raise RemoteTaskValidationError("Task arguments must be a dictionary.")

        # Scan recursively for dynamically supplied executable code, callables, or dangerous keys
        def _scan_node(node: Any, depth: int = 0) -> None:
            if depth > 6:
                raise RemoteTaskValidationError("Arguments nesting depth exceeds maximum allowed.")
            if callable(node):
                raise RemoteTaskValidationError("Executable callables prohibited in remote arguments.")
            if isinstance(node, str):
                if _DANGEROUS_ARG_RE.search(node):
                    raise RemoteTaskValidationError("Executable/script pattern rejected in remote arguments.")
                return
            if isinstance(node, list):
                for item in node[:128]:
                    _scan_node(item, depth + 1)
                return
            if isinstance(node, dict):
                for k, v in node.items():
                    if str(k).strip().lower() in _DANGEROUS_ARG_KEYS:
                        raise RemoteTaskValidationError(f"Prohibited code/execution argument key '{k}'.")
                    _scan_node(v, depth + 1)

        _scan_node(arguments)

        allowed_keys = set(spec.input_schema.keys())
        unknown_keys = set(arguments.keys()) - allowed_keys
        if unknown_keys:
            raise RemoteTaskValidationError(
                f"Unexpected arguments for '{spec.capability_id}': {', '.join(sorted(unknown_keys))}."
            )

        for key, rules in spec.input_schema.items():
            if rules.get("required") and key not in arguments:
                raise RemoteTaskValidationError(f"Missing required argument '{key}' for '{spec.capability_id}'.")
            if key not in arguments:
                continue
            val = arguments[key]
            ftype = str(rules["type"])
            if not _python_type_matches(val, ftype):
                raise RemoteTaskValidationError(
                    f"Argument '{key}' expected type '{ftype}', got '{type(val).__name__}'."
                )
            if ftype == "str":
                max_len = int(rules.get("max_length", 512))
                min_len = int(rules.get("min_length", 0))
                if len(val) < min_len or len(val) > max_len:
                    raise RemoteTaskValidationError(
                        f"String argument '{key}' length {len(val)} outside [{min_len}, {max_len}]."
                    )
            if ftype in ("int", "float"):
                if "min" in rules and val < rules["min"]:
                    raise RemoteTaskValidationError(f"Argument '{key}' below minimum {rules['min']}.")
                if "max" in rules and val > rules["max"]:
                    raise RemoteTaskValidationError(f"Argument '{key}' above maximum {rules['max']}.")
            if "allowed_values" in rules and val not in rules["allowed_values"]:
                raise RemoteTaskValidationError(f"Argument '{key}' not in allowed values.")

    @staticmethod
    def validate_and_bound_output(
        spec: RemoteCapabilitySpec,
        output: Any,
        *,
        max_output_bytes: int,
    ) -> Dict[str, Any]:
        if not isinstance(output, dict):
            raise RemoteTaskValidationError(f"Capability '{spec.capability_id}' output must be a dictionary.")
        cap_limit = min(int(spec.max_output_bytes), int(max_output_bytes))
        raw = json.dumps(output, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")
        if len(raw) > cap_limit:
            raise RemoteTaskValidationError(
                f"Output size ({len(raw)} bytes) exceeds capability/config limit ({cap_limit} bytes)."
            )
        return output


def _is_sensitive_filename(path: Path) -> bool:
    name_low = path.name.lower()
    if any(tok in name_low for tok in _FORBIDDEN_READ_FILENAMES):
        return True
    return False


def build_default_safe_capabilities(
    *,
    worker_node_id: str,
    display_name: str,
    config: RemoteExecutionConfig,
    status_provider: Optional[Callable[[], Dict[str, Any]]] = None,
    metrics_collector: Optional[SystemMetricsCollector] = None,
    notification_dispatcher: Optional[Any] = None,
    on_notification: Optional[Callable[[Dict[str, Any]], None]] = None,
    notification_requires_approval: bool = False,
) -> List[RemoteCapabilitySpec]:
    """Create the initial 5 strict, non-shell, typed capabilities for a Gate 6 worker."""
    collector = metrics_collector or SystemMetricsCollector()
    allowed_roots = tuple(Path(r).resolve() for r in config.allowed_roots)
    allowed_exts = tuple(e.lower() for e in config.allowed_extensions)

    # A. worker.get_status
    def _handle_status(args: Dict[str, Any], ctx: RemoteExecutionContext) -> Dict[str, Any]:
        include_caps = bool(args.get("include_capabilities", True))
        snap = status_provider() if status_provider is not None else {}
        out: Dict[str, Any] = {
            "node_id": worker_node_id,
            "display_name": display_name,
            "os_name": platform.system(),
            "os_release": platform.release(),
            "architecture": platform.machine(),
            "app_version": JARVIS_APP_VERSION,
            "connection_state": str(snap.get("connection_state", "CONNECTED")),
            "lease_state": str(snap.get("lease_state", "ACTIVE")),
            "emergency_stop_state": str(snap.get("emergency_stop_state", "CLEAR")),
        }
        if include_caps:
            out["available_capabilities"] = list(snap.get("available_capabilities", []))
        return out

    # B. worker.get_resource_snapshot
    def _handle_resources(args: Dict[str, Any], ctx: RemoteExecutionContext) -> Dict[str, Any]:
        samples = collector.collect_all()

        def _val(key: str) -> Any:
            s = samples.get(key)
            return s.value if (s is not None and s.available) else None

        cpu = _val("cpu_percent")
        mem = _val("memory_percent")
        disk = _val("disk_usage_percent") if args.get("include_disk", True) else None
        disk_free = _val("disk_free_gb") if args.get("include_disk", True) else None
        health = "HEALTHY"
        if (cpu is not None and cpu >= 95.0) or (mem is not None and mem >= 95.0):
            health = "HIGH_LOAD"
        elif cpu is None and mem is None:
            health = "PARTIAL"
        return {
            "cpu_percent": cpu,
            "memory_percent": mem,
            "memory_free_gb": _val("memory_free_gb"),
            "disk_usage_percent": disk,
            "disk_free_gb": disk_free,
            "network_online": _val("network_online"),
            "health": health,
        }

    # C. worker.list_allowed_files (metadata only, zero symlink/reparse escape)
    def _handle_list_files(args: Dict[str, Any], ctx: RemoteExecutionContext) -> Dict[str, Any]:
        if not allowed_roots:
            raise RemoteTaskValidationError("No allowed filesystem roots configured on worker.")
        raw_dir = str(args.get("directory") or allowed_roots[0])
        try:
            target_dir = validate_approved_path(raw_dir, allowed_roots, must_exist=True)
        except PathSecurityError as exc:
            raise RemoteTaskValidationError(str(exc)) from exc

        if target_dir.is_symlink() or not target_dir.is_dir():
            raise RemoteTaskValidationError("Target path must be a non-symlink directory within allowed roots.")

        max_depth = int(args.get("max_depth", 1))
        max_results = int(args.get("max_results", 25))

        root_base = next((r for r in allowed_roots if target_dir == r or r in target_dir.parents), allowed_roots[0])
        entries: List[Dict[str, Any]] = []
        queue_dirs: List[Tuple[Path, int]] = [(target_dir, 0)]

        while queue_dirs and len(entries) < max_results:
            ok, _c, reason = ctx.check_safe_to_continue()
            if not ok:
                raise RemoteTaskValidationError(reason)
            cur_dir, depth = queue_dirs.pop(0)
            try:
                children = sorted(cur_dir.iterdir(), key=lambda p: p.name.lower())
            except OSError as exc:
                raise RemoteTaskValidationError(f"Unable to list directory safely: {exc}") from exc

            for child in children:
                ok2, _c2, reason2 = ctx.check_safe_to_continue()
                if not ok2:
                    raise RemoteTaskValidationError(reason2)
                # Never follow symlinks or Windows reparse points
                if child.is_symlink():
                    continue
                if os.name == "nt":
                    try:
                        st_l = child.lstat()
                        if getattr(st_l, "st_file_attributes", 0) & 0x0400:  # FILE_ATTRIBUTE_REPARSE_POINT
                            continue
                    except OSError:
                        continue
                if child.is_dir():
                    if depth + 1 < max_depth:
                        queue_dirs.append((child, depth + 1))
                    continue
                if not child.is_file() or _is_sensitive_filename(child):
                    continue
                st = child.stat()
                rel = str(child.relative_to(root_base)).replace("\\", "/")
                entries.append(
                    {
                        "name": child.name,
                        "relative_path": rel,
                        "size_bytes": int(st.st_size),
                        "modified_utc": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                        "extension": child.suffix.lower(),
                    }
                )
                if len(entries) >= max_results:
                    break

        return {
            "root": str(root_base.name),
            "count": len(entries),
            "entries": entries,
        }

    # D. worker.read_allowed_file (read-only, canonicalized, extension & size bounded)
    def _handle_read_file(args: Dict[str, Any], ctx: RemoteExecutionContext) -> Dict[str, Any]:
        if not allowed_roots:
            raise RemoteTaskValidationError("No allowed filesystem roots configured on worker.")
        raw_path = str(args["path"])
        max_bytes = min(int(args.get("max_bytes", 2048)), 3072)
        try:
            resolved = validate_approved_path(raw_path, allowed_roots, must_exist=True)
        except PathSecurityError as exc:
            raise RemoteTaskValidationError(str(exc)) from exc

        if resolved.is_symlink() or not resolved.is_file():
            raise RemoteTaskValidationError("Target path must be a regular, non-symlink file inside allowed roots.")
        if os.name == "nt":
            st_l = resolved.lstat()
            if getattr(st_l, "st_file_attributes", 0) & 0x0400:
                raise RemoteTaskValidationError("Reparse-point targets are forbidden for remote file read.")
        if resolved.suffix.lower() not in allowed_exts:
            raise RemoteTaskValidationError(
                f"File extension '{resolved.suffix.lower()}' is not in worker allowed extensions."
            )
        if _is_sensitive_filename(resolved):
            raise RemoteTaskValidationError("Access to credential or sensitive files is prohibited.")

        file_size = resolved.stat().st_size
        if file_size > max_bytes:
            raise RemoteTaskValidationError(
                f"File size ({file_size} bytes) exceeds allowed remote read limit ({max_bytes} bytes)."
            )

        ok, _c, reason = ctx.check_safe_to_continue()
        if not ok:
            raise RemoteTaskValidationError(reason)

        with open(resolved, "rb") as fh:
            raw_bytes = fh.read(max_bytes + 1)
        if len(raw_bytes) > max_bytes:
            raise RemoteTaskValidationError("File exceeded maximum read size during read.")
        text = redact_text(raw_bytes.decode("utf-8", errors="replace"))
        return {
            "file_name": resolved.name,
            "size_bytes": len(raw_bytes),
            "content": text,
        }

    # E. worker.show_notification (bounded text, no HTML/script/links, non-idempotent side effect)
    def _handle_notification(args: Dict[str, Any], ctx: RemoteExecutionContext) -> Dict[str, Any]:
        title = str(args.get("title", "J.A.R.V.I.S. Hub Notice")).strip() or "J.A.R.V.I.S. Hub Notice"
        msg = str(args["message"]).strip()
        if not msg:
            raise RemoteTaskValidationError("Notification message cannot be empty.")
        if "<" in msg or ">" in msg or _DISALLOWED_URL_SCHEME_RE.search(msg) or _DISALLOWED_URL_SCHEME_RE.search(title):
            raise RemoteTaskValidationError("HTML tags, scripts, and executable URLs are blocked in notifications.")

        ok, _c, reason = ctx.check_safe_to_continue()
        if not ok:
            raise RemoteTaskValidationError(reason)

        payload = {
            "title": title,
            "message": redact_text(msg),
            "worker_node_id": worker_node_id,
            "task_id": ctx.task_id,
            "delivered_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        if on_notification is not None:
            on_notification(payload)
        elif notification_dispatcher is not None:
            alert = AlertRecord(
                alert_id=f"ralert_{ctx.task_id}",
                monitor_id="distributed.remote_notification",
                severity=AlertSeverity.INFO,
                title=title,
                description=payload["message"],
                timestamp=time.time(),
            )
            notification_dispatcher.dispatch(alert, None, time.time(), is_recovery=False)
        return {
            "displayed": True,
            "title": title,
            "character_count": len(payload["message"]),
        }

    return [
        RemoteCapabilitySpec(
            capability_id="worker.get_status",
            name="Worker Node Status",
            description="Read sanitized worker status, OS metadata, lease state, and enabled capability summaries.",
            version="1.0.0",
            input_schema={
                "include_capabilities": {"type": "bool", "required": False},
            },
            output_schema={
                "node_id": {"type": "str"},
                "display_name": {"type": "str"},
                "os_name": {"type": "str"},
                "app_version": {"type": "str"},
                "emergency_stop_state": {"type": "str"},
            },
            risk_level=UnifiedRiskLevel.READ_ONLY,
            required_permissions=("remote.status.read",),
            allowed_resource_scope="*",
            timeout_seconds=5.0,
            max_output_bytes=min(8192, config.max_output_bytes),
            requires_approval=False,
            is_idempotent=True,
            supports_cancellation=False,
            has_external_effects=False,
            handler=_handle_status,
            enabled=config.is_capability_enabled("worker.get_status") if config.enabled else False,
        ),
        RemoteCapabilitySpec(
            capability_id="worker.get_resource_snapshot",
            name="System Resource Snapshot",
            description="Read bounded worker CPU, memory, and disk utilization metrics via T8 collector.",
            version="1.0.0",
            input_schema={
                "include_disk": {"type": "bool", "required": False},
            },
            output_schema={
                "cpu_percent": {"type": "float"},
                "memory_percent": {"type": "float"},
                "health": {"type": "str"},
            },
            risk_level=UnifiedRiskLevel.READ_ONLY,
            required_permissions=("remote.metrics.read",),
            allowed_resource_scope="*",
            timeout_seconds=5.0,
            max_output_bytes=min(4096, config.max_output_bytes),
            requires_approval=False,
            is_idempotent=True,
            supports_cancellation=False,
            has_external_effects=False,
            handler=_handle_resources,
            enabled=config.is_capability_enabled("worker.get_resource_snapshot") if config.enabled else False,
        ),
        RemoteCapabilitySpec(
            capability_id="worker.list_allowed_files",
            name="List Allowed Files Metadata",
            description="List bounded non-sensitive file metadata inside explicitly allowlisted worker directories.",
            version="1.0.0",
            input_schema={
                "directory": {"type": "str", "required": False, "max_length": 512},
                "max_depth": {"type": "int", "required": False, "min": 1, "max": 3},
                "max_results": {"type": "int", "required": False, "min": 1, "max": 50},
            },
            output_schema={
                "root": {"type": "str"},
                "count": {"type": "int"},
                "entries": {"type": "list"},
            },
            risk_level=UnifiedRiskLevel.READ_ONLY,
            required_permissions=("remote.files.list",),
            allowed_resource_scope="workspace:*",
            timeout_seconds=10.0,
            max_output_bytes=min(16_384, config.max_output_bytes),
            requires_approval=False,
            is_idempotent=True,
            supports_cancellation=True,
            has_external_effects=False,
            handler=_handle_list_files,
            enabled=config.is_capability_enabled("worker.list_allowed_files") if config.enabled else False,
        ),
        RemoteCapabilitySpec(
            capability_id="worker.read_allowed_file",
            name="Read Allowed File",
            description="Read small non-credential UTF-8 files from allowlisted worker directories.",
            version="1.0.0",
            input_schema={
                "path": {"type": "str", "required": True, "min_length": 1, "max_length": 512},
                "max_bytes": {"type": "int", "required": False, "min": 1, "max": 3072},
            },
            output_schema={
                "file_name": {"type": "str"},
                "size_bytes": {"type": "int"},
                "content": {"type": "str"},
            },
            risk_level=UnifiedRiskLevel.READ_ONLY,
            required_permissions=("remote.files.read",),
            allowed_resource_scope="workspace:*",
            timeout_seconds=10.0,
            max_output_bytes=min(8192, config.max_output_bytes),
            requires_approval=False,
            is_idempotent=True,
            supports_cancellation=True,
            has_external_effects=False,
            handler=_handle_read_file,
            enabled=config.is_capability_enabled("worker.read_allowed_file") if config.enabled else False,
        ),
        RemoteCapabilitySpec(
            capability_id="worker.show_notification",
            name="Show Worker Notification",
            description="Display a bounded plain-text notification banner on the worker.",
            version="1.0.0",
            input_schema={
                "title": {"type": "str", "required": False, "min_length": 1, "max_length": 64},
                "message": {"type": "str", "required": True, "min_length": 1, "max_length": 240},
            },
            output_schema={
                "displayed": {"type": "bool"},
                "title": {"type": "str"},
                "character_count": {"type": "int"},
            },
            risk_level=UnifiedRiskLevel.LOW,
            required_permissions=("remote.ui.notify",),
            allowed_resource_scope="*",
            timeout_seconds=5.0,
            max_output_bytes=min(2048, config.max_output_bytes),
            requires_approval=notification_requires_approval,
            is_idempotent=False,
            supports_cancellation=False,
            has_external_effects=True,
            handler=_handle_notification,
            enabled=config.is_capability_enabled("worker.show_notification") if config.enabled else False,
        ),
    ]
