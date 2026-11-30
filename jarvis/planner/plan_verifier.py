"""Quality and completeness verification for generated task plans."""

from __future__ import annotations

import logging
from typing import List, Tuple

from jarvis.planner.models import PlanStatus, TaskPlan

logger = logging.getLogger("jarvis.planner.plan_verifier")


class PlanVerifier:
    """Evaluates plan quality, relevance, feasibility, and verification strategies."""

    def verify_plan(self, plan: TaskPlan) -> Tuple[bool, List[str]]:
        """Verify whether the plan is complete, feasible, and verifiable."""
        issues: List[str] = []

        # 1. Relevance check
        obj_text = plan.objective.normalized_objective.lower()
        if not any(e.lower() in obj_text for e in plan.objective.target_entities) and plan.objective.target_entities:
            issues.append("Plan targets entities that do not appear in the original objective.")

        # 2. Feasibility & verification strategies
        for s in plan.steps:
            if not s.verification_strategy or s.verification_strategy == "none":
                issues.append(f"Step '{s.step_id}' lacks a defined verification strategy.")
            if not s.expected_outcome:
                issues.append(f"Step '{s.step_id}' has no defined expected outcome.")

        # 3. Minimization of irreversible operations
        irreversible_steps = [s for s in plan.steps if not s.is_reversible]
        if len(irreversible_steps) > 3:
            issues.append(f"Plan contains an excessive number ({len(irreversible_steps)}) of irreversible operations.")

        is_verified = (len(issues) == 0)
        return is_verified, issues
