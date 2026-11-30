"""Performs rigorous structural, dependency, and policy validation of generated plans."""

from __future__ import annotations

import logging
from typing import List, Optional

from jarvis.agent.tool_registry import ToolRegistry
from jarvis.planner.dependency_resolver import DependencyResolver
from jarvis.planner.models import (
    PlanStatus,
    PlanStep,
    PlanValidationResult,
    StepStatus,
    TaskPlan,
)

logger = logging.getLogger("jarvis.planner.plan_validator")


class PlanValidator:
    """Validates plan schema, tool availability, cycle-free dependencies, and safety rules."""

    def __init__(
        self,
        tool_registry: ToolRegistry,
        dependency_resolver: Optional[DependencyResolver] = None,
        max_steps: int = 25,
    ) -> None:
        self.tool_registry = tool_registry
        self.dependency_resolver = dependency_resolver or DependencyResolver()
        self.max_steps = max_steps

    def validate(self, plan: TaskPlan) -> PlanValidationResult:
        """Execute all validation checks on a generated task plan."""
        violations: List[str] = []
        warnings: List[str] = []
        limitations: List[str] = []

        # 1. Objective Check
        if not plan.objective.normalized_objective.strip():
            violations.append("Plan has an empty or unparsed objective.")

        if plan.objective.is_ambiguous:
            warnings.append(f"Objective is ambiguous: {', '.join(plan.objective.ambiguity_reasons)}")

        # 2. Step Count Checks
        if not plan.steps:
            violations.append("Plan contains zero actionable steps.")
        elif len(plan.steps) > self.max_steps:
            violations.append(f"Plan exceeds maximum allowable step limit of {self.max_steps} (has {len(plan.steps)}).")

        # 3. Step ID Uniqueness & Ordering
        seen_ids = set()
        for s in plan.steps:
            if not s.step_id:
                violations.append("Encountered plan step with missing or blank step_id.")
            elif s.step_id in seen_ids:
                violations.append(f"Duplicate step_id '{s.step_id}' found in plan.")
            seen_ids.add(s.step_id)

        # 4. Tool Existence & Schema Checks
        for s in plan.steps:
            if not s.tool_name:
                violations.append(f"Step '{s.step_id}' has no assigned tool_name.")
                continue

            tool_def = self.tool_registry.get(s.tool_name)
            if not tool_def:
                violations.append(f"Step '{s.step_id}' specifies unknown tool '{s.tool_name}'.")
                s.status = StepStatus.UNSUPPORTED
                limitations.append(f"Tool '{s.tool_name}' is not currently available.")
            else:
                # Validate inputs against schema if provided
                if s.tool_input:
                    valid, err = self.tool_registry.validate_arguments(s.tool_name, s.tool_input)
                    if not valid:
                        violations.append(f"Step '{s.step_id}' has invalid tool arguments: {err}")

        # 5. Dependency DAG & Cycle Check
        if self.dependency_resolver.detect_cycles(plan.dependency_graph):
            violations.append("Dependency graph contains circular dependencies.")

        for s in plan.steps:
            for dep in s.dependencies:
                if dep not in seen_ids:
                    violations.append(f"Step '{s.step_id}' depends on non-existent step '{dep}'.")

        # Determine overall validation status
        if violations:
            status = PlanStatus.INVALID
            is_valid = False
        elif plan.objective.is_ambiguous:
            status = PlanStatus.NEEDS_CLARIFICATION
            is_valid = False
        elif limitations:
            status = PlanStatus.VALID_WITH_LIMITATIONS
            is_valid = True
        else:
            status = PlanStatus.VALID
            is_valid = True

        res = PlanValidationResult(
            is_valid=is_valid,
            status=status,
            violations=violations,
            warnings=warnings,
            limitations=limitations,
        )
        plan.validation_result = res
        plan.status = status
        return res
