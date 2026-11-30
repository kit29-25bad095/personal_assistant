"""Master TaskPlanner interface coordinating goal parsing, planning, validation, and replanning."""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

from jarvis.agent.tool_registry import ToolRegistry
from jarvis.planner.dependency_resolver import DependencyResolver
from jarvis.planner.models import (
    ParsedObjective,
    PlanStatus,
    PlanValidationResult,
    TaskPlan,
)
from jarvis.planner.objective_parser import ObjectiveParser
from jarvis.planner.plan_builder import PlanBuilder
from jarvis.planner.plan_validator import PlanValidator
from jarvis.planner.plan_verifier import PlanVerifier
from jarvis.planner.planning_policy import PlanningPolicy
from jarvis.planner.replanner import Replanner
from jarvis.planner.risk_analyzer import RiskAnalyzer
from jarvis.planner.tool_selector import ToolSelector

logger = logging.getLogger("jarvis.planner.task_planner")


class TaskPlanner:
    """Master coordinator for understanding goals, decomposing steps, and validating plans."""

    def __init__(
        self,
        tool_registry: ToolRegistry,
        policy: Optional[PlanningPolicy] = None,
    ) -> None:
        self.tool_registry = tool_registry
        self.policy = policy or PlanningPolicy()

        self.objective_parser = ObjectiveParser()
        self.tool_selector = ToolSelector(self.tool_registry)
        self.risk_analyzer = RiskAnalyzer(self.tool_registry)
        self.dependency_resolver = DependencyResolver()
        self.plan_builder = PlanBuilder(
            tool_selector=self.tool_selector,
            risk_analyzer=self.risk_analyzer,
            dependency_resolver=self.dependency_resolver,
        )
        self.plan_validator = PlanValidator(
            tool_registry=self.tool_registry,
            dependency_resolver=self.dependency_resolver,
            max_steps=self.policy.max_steps_per_plan,
        )
        self.plan_verifier = PlanVerifier()
        self.replanner = Replanner(
            plan_builder=self.plan_builder,
            plan_validator=self.plan_validator,
        )

    def plan_objective(
        self,
        raw_objective: str,
        context: Optional[Dict[str, Any]] = None,
        language_code: str = "en",
        is_code_switched: bool = False,
    ) -> TaskPlan:
        """End-to-end plan generation: parse -> validate policy -> build -> validate -> verify."""
        t0 = time.time()

        # 1. Parse Objective
        parsed: ParsedObjective = self.objective_parser.parse(
            raw_objective=raw_objective,
            context=context,
            language_code=language_code,
            is_code_switched=is_code_switched,
        )

        # 2. Check Planning Policy for Prohibited Goals
        self.policy.validate_objective_policy(parsed)

        # If goal is ambiguous, return early with clarification plan
        if parsed.is_ambiguous:
            plan = TaskPlan(
                objective=parsed,
                summary=f"Clarification required: {parsed.raw_objective}",
                status=PlanStatus.NEEDS_CLARIFICATION,
            )
            plan.validation_result = PlanValidationResult(
                is_valid=False,
                status=PlanStatus.NEEDS_CLARIFICATION,
                warnings=parsed.ambiguity_reasons,
            )
            return plan

        # 3. Build Plan Steps & Dependencies
        plan: TaskPlan = self.plan_builder.build_plan(parsed, context)

        # 4. Enforce Plan Policy Limits
        self.policy.validate_plan_policy(plan)

        # 5. Validate Plan (DAG cycle detection, tool schemas, missing steps)
        val_res: PlanValidationResult = self.plan_validator.validate(plan)

        # 6. Verify Plan Quality & Completeness
        is_verified, issues = self.plan_verifier.verify_plan(plan)
        if not is_verified and plan.status == PlanStatus.VALID:
            plan.status = PlanStatus.VALID_WITH_LIMITATIONS
            if plan.validation_result:
                plan.validation_result.limitations.extend(issues)

        logger.info(
            f"Planned objective '{parsed.normalized_objective[:30]}...' -> {len(plan.steps)} steps (Status: {plan.status.value}, {time.time()-t0:.3f}s)"
        )
        return plan

    def replan(
        self,
        existing_plan: TaskPlan,
        reason: str,
        updated_constraints: Optional[List[str]] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> TaskPlan:
        """Produce a revised version of an existing plan."""
        return self.replanner.replan(
            existing_plan=existing_plan,
            reason=reason,
            updated_constraints=updated_constraints,
            context=context,
        )
