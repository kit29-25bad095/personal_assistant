"""Controlled replanning engine for revising plans when observations or constraints change."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from jarvis.planner.exceptions import ReplanningLimitExceededError
from jarvis.planner.models import PlanStatus, TaskPlan
from jarvis.planner.plan_builder import PlanBuilder
from jarvis.planner.plan_validator import PlanValidator

logger = logging.getLogger("jarvis.planner.replanner")


class Replanner:
    """Produces revised plans within strict revision limits without executing recovery."""

    def __init__(
        self,
        plan_builder: PlanBuilder,
        plan_validator: PlanValidator,
        max_revisions: int = 3,
    ) -> None:
        self.plan_builder = plan_builder
        self.plan_validator = plan_validator
        self.max_revisions = max_revisions

    def replan(
        self,
        existing_plan: TaskPlan,
        reason: str,
        updated_constraints: Optional[List[str]] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> TaskPlan:
        """Produce a revised plan version incorporating updated constraints."""
        if existing_plan.revision_count >= self.max_revisions:
            raise ReplanningLimitExceededError(
                f"Maximum replanning revisions ({self.max_revisions}) exceeded for plan {existing_plan.plan_id}."
            )

        # Update constraints on the parsed objective
        if updated_constraints:
            existing_plan.objective.user_constraints.extend(updated_constraints)

        # Re-build plan steps
        new_plan = self.plan_builder.build_plan(existing_plan.objective, context)
        new_plan.plan_id = existing_plan.plan_id
        new_plan.version = existing_plan.version + 1
        new_plan.revision_count = existing_plan.revision_count + 1
        new_plan.reasons_for_revision = list(existing_plan.reasons_for_revision) + [reason]
        new_plan.status = PlanStatus.REVISED

        # Re-validate
        val_res = self.plan_validator.validate(new_plan)
        # Preserve REVISED status if plan is structurally valid
        if val_res.is_valid:
            new_plan.status = PlanStatus.REVISED
        logger.info(f"Replanned {new_plan.plan_id} -> version {new_plan.version} (reason: {reason})")
        return new_plan
