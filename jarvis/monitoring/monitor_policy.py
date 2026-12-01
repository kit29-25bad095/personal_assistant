"""Safety, privacy, resource limits, and automation boundary policies for Monitoring."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Optional, Set

from jarvis.monitoring.exceptions import MonitorPolicyViolationError
from jarvis.monitoring.models import MonitorDefinition, MonitorType

logger = logging.getLogger("jarvis.monitoring.policy")

HH_MM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

SUPPORTED_SYSTEM_METRICS = {
    "cpu_percent",
    "memory_percent",
    "memory_free_gb",
    "disk_usage_percent",
    "disk_free_gb",
    "battery_percent",
    "battery_charging",
    "ac_power",
    "uptime_seconds",
    "network_connected",
}


@dataclass
class MonitorPolicyConfig:
    """Configurable ceilings, rate limits, privacy rules, and safety defaults."""
    max_monitors: int = 40
    min_sample_interval_seconds: float = 2.0
    max_duration_window_seconds: float = 3600.0
    max_cooldown_seconds: float = 86400.0
    max_alert_history: int = 500
    max_queued_events: int = 100
    max_workers: int = 2
    global_notifications_per_minute: int = 10
    allow_auto_execution_by_default: bool = False
    sensitive_apps_blocklist: Set[str] = field(default_factory=lambda: {
        "lsass", "csrss", "winlogon", "keepass", "1password", "bitwarden",
        "dashlane", "lastpass", "veracrypt", "defender", "msmpeng",
    })
    prohibited_objectives: Set[str] = field(default_factory=lambda: {
        "shutdown", "reboot", "format", "delete system", "kill process",
        "terminate", "disable defender", "disable firewall", "dump credentials",
    })


class MonitorPolicy:
    """Enforces strict privacy, resource limits, opt-ins, and automation boundaries."""

    def __init__(
        self,
        config: Optional[MonitorPolicyConfig] = None,
        allowed_apps: Optional[Set[str]] = None,
    ) -> None:
        self.config = config or MonitorPolicyConfig()
        self.allowed_apps = {a.lower() for a in (allowed_apps or {
            "calc", "calculator", "notepad", "explorer", "chrome",
            "msedge", "edge", "code", "mspaint", "spotify",
        })}

    def validate_monitor_definition(
        self,
        monitor: MonitorDefinition,
        existing_count: int = 0,
        is_update: bool = False,
    ) -> None:
        """Validate bounds, opt-ins, privacy rules, and action safety before storing."""
        if not is_update and existing_count >= self.config.max_monitors:
            raise MonitorPolicyViolationError(
                f"Monitor ceiling reached ({existing_count}/{self.config.max_monitors})."
            )

        if not monitor.name or not monitor.name.strip():
            raise MonitorPolicyViolationError("Monitor name cannot be empty.")

        if monitor.sample_interval_seconds < self.config.min_sample_interval_seconds:
            raise MonitorPolicyViolationError(
                f"sample_interval_seconds ({monitor.sample_interval_seconds}s) cannot be below "
                f"{self.config.min_sample_interval_seconds}s."
            )

        if monitor.duration_seconds < 0 or monitor.duration_seconds > self.config.max_duration_window_seconds:
            raise MonitorPolicyViolationError(
                f"duration_seconds must be within 0..{self.config.max_duration_window_seconds}s."
            )

        if monitor.cooldown_seconds < 0 or monitor.cooldown_seconds > self.config.max_cooldown_seconds:
            raise MonitorPolicyViolationError(
                f"cooldown_seconds must be within 0..{self.config.max_cooldown_seconds}s."
            )

        if monitor.hysteresis < 0:
            raise MonitorPolicyViolationError("hysteresis cannot be negative.")

        # Validate quiet hours format
        for qh in (monitor.quiet_hours_start, monitor.quiet_hours_end):
            if qh is not None and not HH_MM_RE.match(qh.strip()):
                raise MonitorPolicyViolationError(f"Invalid quiet hours '{qh}'. Expected 'HH:MM'.")

        # Enforce metric validity for SYSTEM_METRIC
        if monitor.monitor_type == MonitorType.SYSTEM_METRIC:
            if monitor.metric not in SUPPORTED_SYSTEM_METRICS:
                raise MonitorPolicyViolationError(
                    f"Unsupported system metric '{monitor.metric}'. Supported: {sorted(SUPPORTED_SYSTEM_METRICS)}."
                )
            if monitor.threshold is not None:
                if "percent" in monitor.metric and (monitor.threshold < 0 or monitor.threshold > 100):
                    raise MonitorPolicyViolationError(
                        f"Percentage threshold for '{monitor.metric}' must be between 0 and 100."
                    )
                if "free_gb" in monitor.metric and monitor.threshold < 0:
                    raise MonitorPolicyViolationError("Disk/memory free_gb threshold cannot be negative.")

        # Enforce explicit opt-in & sensitive-app privacy blocklist for APPLICATION monitoring
        if monitor.monitor_type == MonitorType.APPLICATION:
            target = (monitor.target or "").strip().lower()
            if not target:
                raise MonitorPolicyViolationError("Application monitor requires a target application name.")
            if not monitor.opt_in_confirmed:
                raise MonitorPolicyViolationError(
                    "Application monitoring requires explicit user opt-in (opt_in_confirmed=True)."
                )
            base_target = target.replace(".exe", "").replace(".cmd", "")
            if any(blocked in base_target for blocked in self.config.sensitive_apps_blocklist):
                raise MonitorPolicyViolationError(
                    f"Application '{monitor.target}' is restricted by privacy & security policy."
                )
            if base_target not in self.allowed_apps and target not in self.allowed_apps:
                raise MonitorPolicyViolationError(
                    f"Application '{monitor.target}' is not in the authorized monitor allowlist."
                )

        # Validate monitor action policy (Alert & recommend by default, no unrestricted actions)
        if monitor.action_policy not in ("ALERT_ONLY", "PREPARE_PLAN_FOR_REVIEW"):
            raise MonitorPolicyViolationError(
                f"Unsupported monitor action_policy '{monitor.action_policy}'. Monitoring cannot execute arbitrary actions directly."
            )

        if monitor.proposed_objective:
            obj_low = monitor.proposed_objective.lower()
            for kw in self.config.prohibited_objectives:
                if kw in obj_low:
                    raise MonitorPolicyViolationError(
                        f"Proposed monitoring objective contains prohibited destructive instruction: '{kw}'."
                    )
