"""Typed domain models, enums, and schemas for Personal JARVIS Phase T8 Monitoring."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class MonitorType(str, Enum):
    """Supported monitoring source categories."""
    SYSTEM_METRIC = "SYSTEM_METRIC"
    APPLICATION = "APPLICATION"
    EXECUTION_TASK = "EXECUTION_TASK"
    SCHEDULER = "SCHEDULER"


class MonitorState(str, Enum):
    """Lifecycle states of a monitor definition (distinct from AlertState)."""
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    DISABLED = "DISABLED"
    TRIGGERED = "TRIGGERED"
    RECOVERING = "RECOVERING"
    ERROR = "ERROR"


class AlertState(str, Enum):
    """Lifecycle states of an emitted monitoring alert."""
    DETECTED = "DETECTED"
    PENDING_NOTIFICATION = "PENDING_NOTIFICATION"
    NOTIFIED = "NOTIFIED"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    RESOLVED = "RESOLVED"
    DISMISSED = "DISMISSED"
    SUPPRESSED = "SUPPRESSED"


class AlertSeverity(str, Enum):
    """Operational severity tiers for proactive alerts."""
    INFO = "INFO"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class ConditionOperator(str, Enum):
    """Supported condition operators for threshold/status evaluation."""
    GT = "GT"
    GTE = "GTE"
    LT = "LT"
    LTE = "LTE"
    EQ = "EQ"
    NEQ = "NEQ"
    ABSENT = "ABSENT"
    UNRESPONSIVE = "UNRESPONSIVE"
    FAILED = "FAILED"


@dataclass
class MetricSample:
    """Point-in-time observation explicitly distinguishing availability from numeric zero."""
    metric_name: str
    value: Any = None
    available: bool = True
    unit: str = ""
    collected_at: float = field(default_factory=time.time)
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "metric_name": self.metric_name,
            "value": self.value,
            "available": self.available,
            "unit": self.unit,
            "collected_at": self.collected_at,
            "error": self.error,
            "metadata": dict(self.metadata),
        }


@dataclass
class ProcessIdentity:
    """Validated process identity guarding against PID reuse."""
    app_name: str
    pid: int
    create_time: float
    exe_path: str = ""
    status: str = "running"
    is_responsive: Optional[bool] = None
    uptime_seconds: float = 0.0


@dataclass
class MonitorDefinition:
    """Persistent definition and runtime tracking of a single monitor."""
    monitor_id: str = field(default_factory=lambda: f"mon_{uuid.uuid4().hex[:10]}")
    name: str = ""
    description: str = ""
    monitor_type: MonitorType = MonitorType.SYSTEM_METRIC
    metric: str = "cpu_percent"
    target: str = ""  # App alias / executable for APPLICATION; task/schedule pattern otherwise
    operator: ConditionOperator = ConditionOperator.GT
    threshold: Optional[float] = None
    duration_seconds: float = 0.0  # Sustained condition window before trigger
    sample_interval_seconds: float = 5.0
    hysteresis: float = 0.0  # Margin required before returning to healthy state
    severity: AlertSeverity = AlertSeverity.MEDIUM
    cooldown_seconds: float = 300.0
    enabled: bool = True
    state: MonitorState = MonitorState.ACTIVE
    notify_on_trigger: bool = True
    notify_on_recovery: bool = True
    voice_alert: bool = False
    quiet_hours_start: Optional[str] = None  # "22:00"
    quiet_hours_end: Optional[str] = None    # "07:00"
    opt_in_confirmed: bool = False  # Mandatory explicit opt-in for application monitoring
    action_policy: str = "ALERT_ONLY"  # "ALERT_ONLY", "PREPARE_PLAN_FOR_REVIEW"
    proposed_objective: Optional[str] = None
    version: int = 1
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_trigger_at: Optional[float] = None
    last_observed_value: Optional[str] = None
    last_status: str = "UNKNOWN"
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "monitor_id": self.monitor_id,
            "name": self.name,
            "description": self.description,
            "monitor_type": self.monitor_type.value,
            "metric": self.metric,
            "target": self.target,
            "operator": self.operator.value,
            "threshold": self.threshold,
            "duration_seconds": self.duration_seconds,
            "sample_interval_seconds": self.sample_interval_seconds,
            "hysteresis": self.hysteresis,
            "severity": self.severity.value,
            "cooldown_seconds": self.cooldown_seconds,
            "enabled": self.enabled,
            "state": self.state.value,
            "notify_on_trigger": self.notify_on_trigger,
            "notify_on_recovery": self.notify_on_recovery,
            "voice_alert": self.voice_alert,
            "quiet_hours_start": self.quiet_hours_start,
            "quiet_hours_end": self.quiet_hours_end,
            "opt_in_confirmed": self.opt_in_confirmed,
            "action_policy": self.action_policy,
            "proposed_objective": self.proposed_objective,
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_trigger_at": self.last_trigger_at,
            "last_observed_value": self.last_observed_value,
            "last_status": self.last_status,
            "metadata": dict(self.metadata),
        }


@dataclass
class AlertRecord:
    """Durable proactive alert record with deduplication, recovery, and advisory links."""
    alert_id: str = field(default_factory=lambda: f"alt_{uuid.uuid4().hex[:12]}")
    monitor_id: str = ""
    severity: AlertSeverity = AlertSeverity.MEDIUM
    title: str = ""
    description: str = ""
    observed_value: str = ""
    expected_condition: str = ""
    timestamp: float = field(default_factory=time.time)
    status: AlertState = AlertState.DETECTED
    dedup_key: str = ""
    is_recovered: bool = False
    recovered_at: Optional[float] = None
    related_task_id: Optional[str] = None
    related_schedule_id: Optional[str] = None
    acknowledged_at: Optional[float] = None
    dismissed_at: Optional[float] = None
    notification_count: int = 0
    ai_explanation: Optional[str] = None
    ai_recommendation: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "monitor_id": self.monitor_id,
            "severity": self.severity.value,
            "title": self.title,
            "description": self.description,
            "observed_value": self.observed_value,
            "expected_condition": self.expected_condition,
            "timestamp": self.timestamp,
            "status": self.status.value,
            "dedup_key": self.dedup_key,
            "is_recovered": self.is_recovered,
            "recovered_at": self.recovered_at,
            "related_task_id": self.related_task_id,
            "related_schedule_id": self.related_schedule_id,
            "acknowledged_at": self.acknowledged_at,
            "dismissed_at": self.dismissed_at,
            "notification_count": self.notification_count,
            "ai_explanation": self.ai_explanation,
            "ai_recommendation": self.ai_recommendation,
            "metadata": dict(self.metadata),
        }


@dataclass
class AdvisorySuggestion:
    """Grounded advisory output separating observed facts from inferred AI suggestions."""
    alert_id: str
    observed_facts: List[str] = field(default_factory=list)
    inferred_explanation: str = ""
    suggested_actions: List[str] = field(default_factory=list)
    proposed_plan_id: Optional[str] = None
    proposed_plan_summary: Optional[str] = None
    requires_approval: bool = True
    is_advisory_only: bool = True
