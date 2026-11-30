"""Planning policies, boundaries, and safety constraints for task generation."""

from __future__ import annotations

import logging
from typing import List

from jarvis.planner.exceptions import PlanningPolicyViolationError
from jarvis.planner.models import ParsedObjective, StepRiskLevel, TaskPlan

logger = logging.getLogger("jarvis.planner.planning_policy")


class PlanningPolicy:
    """Enforces planner boundaries, maximum steps, and prohibited actions."""

    def __init__(
        self,
        max_steps_per_plan: int = 20,
        max_planning_time_seconds: float = 10.0,
        allow_external_side_effects: bool = False,
    ) -> None:
        self.max_steps_per_plan = max_steps_per_plan
        self.max_planning_time_seconds = max_planning_time_seconds
        self.allow_external_side_effects = allow_external_side_effects

    def validate_objective_policy(self, objective: ParsedObjective) -> None:
        """Reject objectives requesting prohibited operations."""
        raw = objective.raw_objective.lower()
        prohibited = [
            "hack", "bypass security", "disable antivirus", "ddos", "format c",
            "steal password", "export credentials", "send spam",
        ]
        for p in prohibited:
            if p in raw:
                raise PlanningPolicyViolationError(
                    f"Objective violates safety policy by requesting prohibited activity: '{p}'."
                )

    def validate_plan_policy(self, plan: TaskPlan) -> None:
        """Reject plans that violate size limits or unapproved external side effects."""
        if len(plan.steps) > self.max_steps_per_plan:
            raise PlanningPolicyViolationError(
                f"Plan step count {len(plan.steps)} exceeds maximum allowable limit {self.max_steps_per_plan}."
            )

        if not self.allow_external_side_effects:
            for s in plan.steps:
                if s.has_external_effects and s.risk_level == StepRiskLevel.HIGH:
                    raise PlanningPolicyViolationError(
                        f"Step '{s.step_id}' produces external side effects without required authorization."
                    )
