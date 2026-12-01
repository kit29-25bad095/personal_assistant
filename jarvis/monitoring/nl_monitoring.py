"""Natural-language and multilingual monitoring command parser."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from jarvis.monitoring.models import (
    AlertSeverity,
    ConditionOperator,
    MonitorType,
)


@dataclass
class NaturalMonitorParseResult:
    """Structured parse output for voice/chat monitor creation requests."""
    is_valid: bool
    is_ambiguous: bool = False
    clarification_prompt: Optional[str] = None
    name: str = ""
    monitor_type: MonitorType = MonitorType.SYSTEM_METRIC
    metric: str = ""
    target: str = ""
    operator: ConditionOperator = ConditionOperator.GT
    threshold: Optional[float] = None
    severity: AlertSeverity = AlertSeverity.MEDIUM
    opt_in_confirmed: bool = False
    summary: str = ""


DEFAULT_METRIC_THRESHOLDS = {
    "cpu_percent": (ConditionOperator.GT, 85.0, "High CPU Usage", AlertSeverity.MEDIUM),
    "memory_percent": (ConditionOperator.GT, 85.0, "High Memory Usage", AlertSeverity.MEDIUM),
    "disk_free_gb": (ConditionOperator.LT, 10.0, "Low Disk Space", AlertSeverity.HIGH),
    "battery_percent": (ConditionOperator.LT, 20.0, "Low Battery", AlertSeverity.MEDIUM),
    "network_connected": (ConditionOperator.EQ, 0.0, "Network Disconnected", AlertSeverity.HIGH),
}


def parse_natural_monitor(text: str, use_safe_defaults: bool = True) -> NaturalMonitorParseResult:
    """Parse natural-language monitor requests while clarifying ambiguous targets."""
    raw = (text or "").strip()
    if not raw:
        return NaturalMonitorParseResult(
            is_valid=False,
            is_ambiguous=True,
            clarification_prompt="What system metric or application would you like me to monitor?",
        )

    lower = raw.lower()

    # Check explicit numeric percentage or GB threshold if stated
    num_match = re.search(r"(\d+(?:\.\d+)?)\s*(%|percent|gb)\b", lower)
    explicit_threshold = float(num_match.group(1)) if num_match else None

    # 1. CPU
    if re.search(r"\bcpu\b|processor", lower):
        op, def_t, name, sev = DEFAULT_METRIC_THRESHOLDS["cpu_percent"]
        t = explicit_threshold if explicit_threshold is not None else (def_t if use_safe_defaults else None)
        if t is None:
            return NaturalMonitorParseResult(
                is_valid=False, is_ambiguous=True,
                clarification_prompt="At what CPU usage percentage should I alert you (for example, above 85%)?",
            )
        return NaturalMonitorParseResult(
            is_valid=True, name=name, monitor_type=MonitorType.SYSTEM_METRIC,
            metric="cpu_percent", operator=op, threshold=t, severity=sev,
            summary=f"Monitor CPU usage > {t}%",
        )

    # 2. Memory / RAM
    if re.search(r"\b(?:memory|ram)\b|நினைவகம்|मेमोरी", lower):
        op, def_t, name, sev = DEFAULT_METRIC_THRESHOLDS["memory_percent"]
        t = explicit_threshold if explicit_threshold is not None else (def_t if use_safe_defaults else None)
        return NaturalMonitorParseResult(
            is_valid=True, name=name, monitor_type=MonitorType.SYSTEM_METRIC,
            metric="memory_percent", operator=op, threshold=t, severity=sev,
            summary=f"Monitor RAM utilization > {t}%",
        )

    # 3. Disk / Storage
    if re.search(r"\b(?:disk|storage|drive)\b|வட்டு|डिस्क", lower):
        op, def_t, name, sev = DEFAULT_METRIC_THRESHOLDS["disk_free_gb"]
        t = explicit_threshold if explicit_threshold is not None else (def_t if use_safe_defaults else None)
        return NaturalMonitorParseResult(
            is_valid=True, name=name, monitor_type=MonitorType.SYSTEM_METRIC,
            metric="disk_free_gb", operator=op, threshold=t, severity=sev,
            summary=f"Alert when free disk space < {t} GB",
        )

    # 4. Battery
    if re.search(r"\bbattery\b|பேட்டரி|बैटरी", lower):
        op, def_t, name, sev = DEFAULT_METRIC_THRESHOLDS["battery_percent"]
        t = explicit_threshold if explicit_threshold is not None else (def_t if use_safe_defaults else None)
        return NaturalMonitorParseResult(
            is_valid=True, name=name, monitor_type=MonitorType.SYSTEM_METRIC,
            metric="battery_percent", operator=op, threshold=t, severity=sev,
            summary=f"Alert when battery < {t}%",
        )

    # 5. Network
    if re.search(r"\b(?:network|internet|wifi|connectivity)\b", lower):
        op, def_t, name, sev = DEFAULT_METRIC_THRESHOLDS["network_connected"]
        return NaturalMonitorParseResult(
            is_valid=True, name=name, monitor_type=MonitorType.SYSTEM_METRIC,
            metric="network_connected", operator=op, threshold=def_t, severity=sev,
            summary="Alert when network connectivity is unavailable",
        )

    # 6. Explicit Application Monitoring
    app_match = re.search(
        r"\b(?:monitor|watch)\s+(?:application\s+|app\s+)?([a-zA-Z0-9_\-\.]+)\b|"
        r"\btell\s+me\s+if\s+([a-zA-Z0-9_\-\.]+)\s+(?:stops\s+responding|freezes|crashes|exits)\b",
        lower,
    )
    if app_match:
        app_target = (app_match.group(1) or app_match.group(2) or "").strip()
        if app_target in ("this", "application", "app", "my", "system"):
            return NaturalMonitorParseResult(
                is_valid=False,
                is_ambiguous=True,
                clarification_prompt="Which specific allowed application name would you like me to monitor (e.g., 'notepad' or 'code')?",
            )
        is_unresp = "responding" in lower or "freezes" in lower
        return NaturalMonitorParseResult(
            is_valid=True,
            name=f"App Monitor: {app_target}",
            monitor_type=MonitorType.APPLICATION,
            metric="app_responsive" if is_unresp else "app_running",
            target=app_target,
            operator=ConditionOperator.UNRESPONSIVE if is_unresp else ConditionOperator.ABSENT,
            severity=AlertSeverity.MEDIUM,
            opt_in_confirmed=True,
            summary=f"Monitor '{app_target}' ({'responsiveness' if is_unresp else 'running status'})",
        )

    # Ambiguous generic request ("monitor this", "alert me when something happens")
    return NaturalMonitorParseResult(
        is_valid=False,
        is_ambiguous=True,
        clarification_prompt=(
            "What condition should I monitor? Please specify a metric (CPU, memory, disk, battery, network) "
            "or a specific application name (e.g., 'Monitor my CPU usage' or 'Monitor notepad')."
        ),
    )
