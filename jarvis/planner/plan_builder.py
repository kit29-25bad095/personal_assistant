"""Decomposes parsed objectives into structured, dependency-ordered PlanSteps."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from jarvis.planner.dependency_resolver import DependencyResolver
from jarvis.planner.models import (
    ParsedObjective,
    PlanDependencyGraph,
    PlanRiskSummary,
    PlanStatus,
    PlanStep,
    StepRiskLevel,
    StepStatus,
    TaskPlan,
)
from jarvis.planner.risk_analyzer import RiskAnalyzer
from jarvis.planner.tool_selector import ToolSelector

logger = logging.getLogger("jarvis.planner.plan_builder")


class PlanBuilder:
    """Converts high-level goals into fine-grained atomic steps with tools and dependencies."""

    def __init__(
        self,
        tool_selector: ToolSelector,
        risk_analyzer: RiskAnalyzer,
        dependency_resolver: Optional[DependencyResolver] = None,
    ) -> None:
        self.tool_selector = tool_selector
        self.risk_analyzer = risk_analyzer
        self.dependency_resolver = dependency_resolver or DependencyResolver()

    def build_plan(
        self,
        objective: ParsedObjective,
        context: Optional[Dict[str, Any]] = None,
    ) -> TaskPlan:
        """Construct a full TaskPlan from a parsed objective."""
        steps = self._decompose_objective_into_steps(objective)

        # Assign tools and analyze step-level risks
        for s in steps:
            tool_def = self.tool_selector.find_tool_for_action(s.action_objective, s.tool_name)
            if tool_def:
                s.tool_name = tool_def.name
                s.status = StepStatus.READY
            else:
                s.status = StepStatus.UNSUPPORTED

            s.risk_level = self.risk_analyzer.analyze_step_risk(s, tool_def)
            if s.risk_level == StepRiskLevel.HIGH:
                s.status = StepStatus.REQUIRES_APPROVAL

        # Build dependency graph and order steps
        graph = self.dependency_resolver.build_graph(steps)
        risk_summary = self.risk_analyzer.summarize_plan_risk(steps)

        summary = f"Plan to {objective.normalized_objective} ({len(steps)} steps, risk: {risk_summary.overall_risk.value})"

        plan = TaskPlan(
            objective=objective,
            summary=summary,
            steps=steps,
            dependency_graph=graph,
            risk_summary=risk_summary,
            expected_final_outcome=objective.expected_outcome,
            status=PlanStatus.DRAFT,
        )
        return plan

    def _decompose_objective_into_steps(self, objective: ParsedObjective) -> List[PlanStep]:
        """Heuristic and pattern-based decomposition of common desktop automation goals."""
        intent = objective.detected_intent
        steps: List[PlanStep] = []

        if intent == "document_creation":
            # Step 1: Open Notepad
            s1 = PlanStep(
                step_id="step_1",
                sequence=1,
                title="Launch text editor",
                action_objective="Open Notepad application",
                tool_name="open_notepad",
                expected_outcome="Notepad application launched on desktop.",
                verification_strategy="window_focus",
            )
            # Step 2: Verify Notepad window
            s2 = PlanStep(
                step_id="step_2",
                sequence=2,
                title="Verify active editor window",
                action_objective="Verify active window is Notepad",
                tool_name="desktop_get_active_window",
                dependencies=["step_1"],
                expected_outcome="Confirmed foreground window is Notepad.",
                verification_strategy="observation",
            )
            # Step 3: Enter text content
            s3 = PlanStep(
                step_id="step_3",
                sequence=3,
                title="Enter document content",
                action_objective="Type user notes into document field",
                tool_name="desktop_type_text",
                tool_input={"text": "Meeting Notes: Action items and project status.\n"},
                dependencies=["step_2"],
                expected_outcome="Text entered into document window.",
                verification_strategy="observation",
            )
            # Step 4: Save document shortcut
            s4 = PlanStep(
                step_id="step_4",
                sequence=4,
                title="Trigger save dialog",
                action_objective="Press keyboard shortcut to save document",
                tool_name="desktop_press_combination",
                tool_input={"keys": ["ctrl", "s"]},
                dependencies=["step_3"],
                expected_outcome="Save dialog opened.",
                verification_strategy="observation",
            )
            steps.extend([s1, s2, s3, s4])

        elif intent == "state_inspection":
            s1 = PlanStep(
                step_id="step_1",
                sequence=1,
                title="Observe desktop state",
                action_objective="Observe desktop windows and displays",
                tool_name="desktop_observe",
                expected_outcome="Snapshot of open applications captured.",
                verification_strategy="observation",
            )
            s2 = PlanStep(
                step_id="step_2",
                sequence=2,
                title="List visible windows",
                action_objective="Enumerate and list open windows",
                tool_name="desktop_list_windows",
                dependencies=["step_1"],
                expected_outcome="List of active application windows retrieved.",
                verification_strategy="observation",
            )
            steps.extend([s1, s2])

        elif intent == "reminder_scheduling":
            s1 = PlanStep(
                step_id="step_1",
                sequence=1,
                title="Schedule persistent reminder",
                action_objective="Register reminder in scheduler and database",
                tool_name="set_reminder",
                tool_input={"expression": objective.raw_objective},
                expected_outcome="Reminder committed to database.",
                verification_strategy="database_lookup",
            )
            steps.append(s1)

        else:
            # General fallback decomposition
            s1 = PlanStep(
                step_id="step_1",
                sequence=1,
                title="Inspect initial desktop environment",
                action_objective="Observe desktop environment",
                tool_name="desktop_observe",
                expected_outcome="Environment verified.",
            )
            steps.append(s1)

        return steps
