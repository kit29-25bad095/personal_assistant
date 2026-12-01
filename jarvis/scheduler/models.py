"""Typed data models, enums, and schemas for Personal JARVIS Phase T7 Scheduler."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class ScheduleType(str, Enum):
    """Supported schedule execution modes."""
    ONE_TIME = "ONE_TIME"
    RECURRING = "RECURRING"


class RecurrenceFrequency(str, Enum):
    """Bounded recurrence rules supported by the scheduler."""
    DAILY = "DAILY"
    WEEKLY = "WEEKLY"
    SPECIFIC_WEEKDAYS = "SPECIFIC_WEEKDAYS"
    MONTHLY = "MONTHLY"
    INTERVAL = "INTERVAL"


class ScheduleState(str, Enum):
    """Lifecycle states of a schedule definition (distinct from T6 task state)."""
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    DISABLED = "DISABLED"
    COMPLETED = "COMPLETED"
    EXPIRED = "EXPIRED"
    ERROR = "ERROR"


class OccurrenceState(str, Enum):
    """Execution lifecycle states of a single scheduled occurrence."""
    PENDING = "PENDING"
    DUE = "DUE"
    QUEUED = "QUEUED"
    DISPATCHED = "DISPATCHED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"
    CANCELLED = "CANCELLED"


class MissedRunPolicyType(str, Enum):
    """Configurable policies for handling occurrences missed while offline/stopped."""
    SKIP_MISSED = "SKIP_MISSED"
    RUN_ONCE_AFTER_MISSED = "RUN_ONCE_AFTER_MISSED"
    CATCH_UP_BOUNDED = "CATCH_UP_BOUNDED"


class ScheduleRiskTier(str, Enum):
    """Operational risk tier mapped from planner/tool risk levels."""
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


@dataclass
class RecurrenceRule:
    """Validated bounded recurrence configuration."""
    frequency: RecurrenceFrequency
    interval: int = 1
    interval_unit: str = "days"  # "minutes", "hours", "days", "weeks", "months"
    weekdays: List[int] = field(default_factory=list)  # 0=Monday .. 6=Sunday
    day_of_month: Optional[int] = None  # 1..31
    time_of_day: str = "09:00"  # "HH:MM" or "HH:MM:SS" in schedule's timezone
    end_date_utc: Optional[float] = None
    max_executions: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "frequency": self.frequency.value,
            "interval": self.interval,
            "interval_unit": self.interval_unit,
            "weekdays": list(self.weekdays),
            "day_of_month": self.day_of_month,
            "time_of_day": self.time_of_day,
            "end_date_utc": self.end_date_utc,
            "max_executions": self.max_executions,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> RecurrenceRule:
        return cls(
            frequency=RecurrenceFrequency(data["frequency"]),
            interval=int(data.get("interval", 1)),
            interval_unit=str(data.get("interval_unit", "days")),
            weekdays=[int(d) for d in data.get("weekdays", [])],
            day_of_month=int(data["day_of_month"]) if data.get("day_of_month") is not None else None,
            time_of_day=str(data.get("time_of_day", "09:00")),
            end_date_utc=float(data["end_date_utc"]) if data.get("end_date_utc") is not None else None,
            max_executions=int(data["max_executions"]) if data.get("max_executions") is not None else None,
        )


@dataclass
class ScheduleRecord:
    """Persistent definition and runtime state of a scheduled task or reminder."""
    schedule_id: str = field(default_factory=lambda: f"sched_{uuid.uuid4().hex[:10]}")
    name: str = ""
    description: str = ""
    schedule_type: ScheduleType = ScheduleType.ONE_TIME
    status: ScheduleState = ScheduleState.ACTIVE
    objective: str = ""
    action_type: str = "plan"  # "plan", "reminder", "tool"
    tool_name: Optional[str] = None
    tool_input: Dict[str, Any] = field(default_factory=dict)
    linked_plan_id: Optional[str] = None
    linked_plan_json: Optional[str] = None
    linked_plan_version: int = 1
    recurrence_rule: Optional[RecurrenceRule] = None
    timezone_name: str = "UTC"
    windows_timezone: Optional[str] = None
    missed_run_policy: MissedRunPolicyType = MissedRunPolicyType.SKIP_MISSED
    max_catch_up: int = 3
    execution_policy_meta: Dict[str, Any] = field(default_factory=dict)
    risk_tier: ScheduleRiskTier = ScheduleRiskTier.LOW
    requires_approval: bool = False
    next_run_utc: Optional[float] = None
    last_run_utc: Optional[float] = None
    last_occurrence_id: Optional[str] = None
    last_execution_id: Optional[str] = None
    version: int = 1
    execution_count: int = 0
    missed_count: int = 0
    failure_count: int = 0
    last_error: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    end_date_utc: Optional[float] = None
    execution_limit: Optional[int] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schedule_id": self.schedule_id,
            "name": self.name,
            "description": self.description,
            "schedule_type": self.schedule_type.value,
            "status": self.status.value,
            "objective": self.objective,
            "action_type": self.action_type,
            "tool_name": self.tool_name,
            "tool_input": dict(self.tool_input),
            "linked_plan_id": self.linked_plan_id,
            "linked_plan_version": self.linked_plan_version,
            "recurrence_rule": self.recurrence_rule.to_dict() if self.recurrence_rule else None,
            "timezone_name": self.timezone_name,
            "windows_timezone": self.windows_timezone,
            "missed_run_policy": self.missed_run_policy.value,
            "max_catch_up": self.max_catch_up,
            "execution_policy_meta": dict(self.execution_policy_meta),
            "risk_tier": self.risk_tier.value,
            "requires_approval": self.requires_approval,
            "next_run_utc": self.next_run_utc,
            "last_run_utc": self.last_run_utc,
            "last_occurrence_id": self.last_occurrence_id,
            "last_execution_id": self.last_execution_id,
            "version": self.version,
            "execution_count": self.execution_count,
            "missed_count": self.missed_count,
            "failure_count": self.failure_count,
            "last_error": self.last_error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "end_date_utc": self.end_date_utc,
            "execution_limit": self.execution_limit,
            "metadata": dict(self.metadata),
        }


@dataclass
class ScheduleOccurrence:
    """Durable record of a single scheduled occurrence and its dispatch linkage."""
    occurrence_id: str = field(default_factory=lambda: f"occ_{uuid.uuid4().hex[:12]}")
    schedule_id: str = ""
    schedule_version: int = 1
    idempotency_key: str = ""
    scheduled_for_utc: float = 0.0
    scheduled_local_iso: str = ""
    timezone_name: str = "UTC"
    state: OccurrenceState = OccurrenceState.PENDING
    is_missed: bool = False
    missed_reason: Optional[str] = None
    claimed_by: Optional[str] = None
    claimed_at: Optional[float] = None
    dispatched_at: Optional[float] = None
    completed_at: Optional[float] = None
    t6_task_id: Optional[str] = None
    plan_id: Optional[str] = None
    plan_version: Optional[int] = None
    approval_required: bool = False
    approval_token: Optional[str] = None
    error_message: Optional[str] = None
    outcome_summary: Optional[str] = None
    retry_count: int = 0
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "occurrence_id": self.occurrence_id,
            "schedule_id": self.schedule_id,
            "schedule_version": self.schedule_version,
            "idempotency_key": self.idempotency_key,
            "scheduled_for_utc": self.scheduled_for_utc,
            "scheduled_local_iso": self.scheduled_local_iso,
            "timezone_name": self.timezone_name,
            "state": self.state.value,
            "is_missed": self.is_missed,
            "missed_reason": self.missed_reason,
            "claimed_by": self.claimed_by,
            "claimed_at": self.claimed_at,
            "dispatched_at": self.dispatched_at,
            "completed_at": self.completed_at,
            "t6_task_id": self.t6_task_id,
            "plan_id": self.plan_id,
            "plan_version": self.plan_version,
            "approval_required": self.approval_required,
            "approval_token": self.approval_token,
            "error_message": self.error_message,
            "outcome_summary": self.outcome_summary,
            "retry_count": self.retry_count,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "metadata": dict(self.metadata),
        }
