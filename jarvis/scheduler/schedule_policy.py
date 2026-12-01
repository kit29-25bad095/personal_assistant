"""Resource ceilings, safety boundaries, and dispatch authorization policy for Scheduler."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional, Set

from jarvis.planner.models import PlanStatus, StepRiskLevel, TaskPlan
from jarvis.scheduler.exceptions import SchedulePolicyViolationError
from jarvis.scheduler.models import (
    MissedRunPolicyType,
    ScheduleRecord,
    ScheduleRiskTier,
    ScheduleState,
)

logger = logging.getLogger("jarvis.scheduler.policy")


@dataclass
class SchedulePolicyConfig:
    """Configurable ceilings and safety thresholds for scheduled operations."""
    max_active_schedules: int = 100
    max_queued_occurrences: int = 50
    max_concurrent_dispatches: int = 2
    max_catch_up_limit: int = 5
    min_interval_seconds: int = 60
    grace_window_seconds: float = 60.0
    max_past_tolerance_seconds: float = 5.0
    poll_interval_seconds: float = 1.0
    allow_critical_autonomous_execution: bool = False
    prohibited_tools: Set[str] = field(default_factory=lambda: {
        "format_disk",
        "delete_system32",
        "shutdown_system",
        "system_shutdown",
        "system_restart",
        "kill_security_agent",
        "exec_shell",
        "eval_code",
    })
    prohibited_objective_keywords: Set[str] = field(default_factory=lambda: {
        "disable defender",
        "disable firewall",
        "disable antivirus",
        "bypass security",
        "format c:",
        "rmdir /s",
        "del /f /s /q",
        "dump credentials",
        "extract passwords",
        "privilege escalation",
    })


class SchedulePolicy:
    """Enforces safety rules at schedule creation time and immediately before dispatch."""

    def __init__(self, config: Optional[SchedulePolicyConfig] = None) -> None:
        self.config = config or SchedulePolicyConfig()

    def validate_schedule_creation(
        self,
        schedule: ScheduleRecord,
        current_active_count: int,
    ) -> None:
        """Validate resource limits, prohibited patterns, and safe defaults before storing."""
        if schedule.status == ScheduleState.ACTIVE and current_active_count >= self.config.max_active_schedules:
            raise SchedulePolicyViolationError(
                f"Active schedule limit reached ({current_active_count}/{self.config.max_active_schedules})."
            )

        self._check_objective_and_tool_safety(schedule)

        if schedule.max_catch_up < 0 or schedule.max_catch_up > self.config.max_catch_up_limit:
            raise SchedulePolicyViolationError(
                f"max_catch_up ({schedule.max_catch_up}) exceeds allowed limit ({self.config.max_catch_up_limit})."
            )

        if schedule.risk_tier == ScheduleRiskTier.CRITICAL and not self.config.allow_critical_autonomous_execution:
            raise SchedulePolicyViolationError(
                "CRITICAL risk operations are prohibited from autonomous scheduling."
            )

        # Enforce safe missed-run default for unsafe / non-LOW schedules
        if schedule.risk_tier != ScheduleRiskTier.LOW and schedule.missed_run_policy == MissedRunPolicyType.CATCH_UP_BOUNDED:
            raise SchedulePolicyViolationError(
                "CATCH_UP_BOUNDED is prohibited for MEDIUM/HIGH/CRITICAL risk scheduled tasks; use SKIP_MISSED."
            )

    def validate_dispatch(
        self,
        schedule: ScheduleRecord,
        plan: Optional[TaskPlan] = None,
    ) -> None:
        """Revalidate schedule state, policy rules, and plan safety immediately prior to dispatch."""
        if schedule.status != ScheduleState.ACTIVE:
            raise SchedulePolicyViolationError(
                f"Cannot dispatch schedule '{schedule.schedule_id}' in state '{schedule.status.value}'."
            )

        self._check_objective_and_tool_safety(schedule)

        if schedule.risk_tier == ScheduleRiskTier.CRITICAL and not self.config.allow_critical_autonomous_execution:
            raise SchedulePolicyViolationError(
                "CRITICAL risk schedule blocked at dispatch time."
            )

        if plan is not None:
            if plan.status in (PlanStatus.INVALID, PlanStatus.UNSUPPORTED, PlanStatus.NEEDS_CLARIFICATION, PlanStatus.DRAFT):
                raise SchedulePolicyViolationError(
                    f"Cannot execute unvalidated or invalid plan '{plan.plan_id}' (status={plan.status.value})."
                )
            if plan.risk_summary.overall_risk == StepRiskLevel.CRITICAL and not self.config.allow_critical_autonomous_execution:
                raise SchedulePolicyViolationError(
                    f"Plan '{plan.plan_id}' classified as CRITICAL risk; autonomous dispatch prohibited."
                )
            for step in plan.steps:
                if step.tool_name and step.tool_name.strip().lower() in self.config.prohibited_tools:
                    raise SchedulePolicyViolationError(
                        f"Plan step '{step.step_id}' uses prohibited tool '{step.tool_name}'."
                    )

    def _check_objective_and_tool_safety(self, schedule: ScheduleRecord) -> None:
        obj_lower = (schedule.objective or "").lower()
        for kw in self.config.prohibited_objective_keywords:
            if kw in obj_lower:
                raise SchedulePolicyViolationError(
                    f"Schedule objective contains prohibited instruction pattern: '{kw}'."
                )
        if schedule.tool_name and schedule.tool_name.strip().lower() in self.config.prohibited_tools:
            raise SchedulePolicyViolationError(
                f"Tool '{schedule.tool_name}' is prohibited for scheduled execution."
            )
