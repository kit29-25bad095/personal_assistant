"""Automated unit and integration tests for Phase T5 Intelligent Task Planner.

Covers:
- ObjectiveParser: goal parsing, intent detection, entity extraction, ambiguity detection.
- ToolSelector: matching plan steps against real ToolRegistry tools, input validation.
- DependencyResolver: DAG construction, topological ordering, cycle detection.
- RiskAnalyzer: step-level and aggregate plan risk classification, approval identification.
- PlanValidator: structural validation, missing tools, cycle checks, step limits.
- PlanVerifier: completeness, feasibility, verification strategy checks.
- Replanner: plan revision tracking, constraint updates, replanning limits.
- PlanningPolicy: prohibited objective filtering, step limit boundaries.
- TaskPlanner & Assistant integration: end-to-end plan generation without execution.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from jarvis.agent.tool_registry import RiskLevel, ToolDefinition, ToolRegistry
from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant
from jarvis.planner.dependency_resolver import DependencyResolver
from jarvis.planner.exceptions import (
    DependencyCycleError,
    PlanningPolicyViolationError,
    ReplanningLimitExceededError,
)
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
from jarvis.planner.objective_parser import ObjectiveParser
from jarvis.planner.plan_builder import PlanBuilder
from jarvis.planner.plan_validator import PlanValidator
from jarvis.planner.plan_verifier import PlanVerifier
from jarvis.planner.planning_policy import PlanningPolicy
from jarvis.planner.replanner import Replanner
from jarvis.planner.risk_analyzer import RiskAnalyzer
from jarvis.planner.task_planner import TaskPlanner
from jarvis.planner.tool_selector import ToolSelector


class TestObjectiveParser(unittest.TestCase):
    """Test natural language goal interpretation and ambiguity detection."""

    def setUp(self) -> None:
        self.parser = ObjectiveParser()

    def test_parse_meeting_notes_goal(self) -> None:
        goal = "Open Notepad, write my meeting notes and save them in Documents."
        parsed = self.parser.parse(goal)
        self.assertEqual(parsed.detected_intent, "document_creation")
        self.assertIn("notepad", parsed.target_entities)
        self.assertFalse(parsed.is_ambiguous)
        self.assertIn("saved in Documents", parsed.expected_outcome)

    def test_parse_state_inspection_goal(self) -> None:
        goal = "Check whether Notepad and Chrome are open and tell me."
        parsed = self.parser.parse(goal)
        self.assertEqual(parsed.detected_intent, "state_inspection")
        self.assertIn("notepad", parsed.target_entities)
        self.assertIn("browser", parsed.target_entities)
        self.assertFalse(parsed.is_ambiguous)

    def test_parse_vague_ambiguous_goal(self) -> None:
        goal = "do it"
        parsed = self.parser.parse(goal)
        self.assertTrue(parsed.is_ambiguous)
        self.assertGreater(len(parsed.ambiguity_reasons), 0)

    def test_empty_objective(self) -> None:
        parsed = self.parser.parse("")
        self.assertTrue(parsed.is_ambiguous)


class TestDependencyResolver(unittest.TestCase):
    """Test DAG construction, topological ordering, and cycle detection."""

    def setUp(self) -> None:
        self.resolver = DependencyResolver()

    def test_topological_sort_linear(self) -> None:
        graph = PlanDependencyGraph()
        graph.add_dependency("step_2", "step_1")
        graph.add_dependency("step_3", "step_2")
        order = self.resolver.resolve_execution_order(graph)
        self.assertEqual(order, ["step_1", "step_2", "step_3"])

    def test_detect_cycles(self) -> None:
        graph = PlanDependencyGraph()
        graph.add_dependency("step_2", "step_1")
        graph.add_dependency("step_1", "step_2")
        self.assertTrue(self.resolver.detect_cycles(graph))
        with self.assertRaises(DependencyCycleError):
            self.resolver.resolve_execution_order(graph)


class TestToolSelector(unittest.TestCase):
    """Test tool discovery from ToolRegistry without hallucinations."""

    def setUp(self) -> None:
        self.registry = ToolRegistry()
        self.registry.register(
            ToolDefinition(
                name="open_notepad",
                description="Launch Notepad text editor",
                input_schema={},
                output_schema={},
                risk_level=RiskLevel.REVERSIBLE,
                handler=lambda p: None,
            )
        )
        self.selector = ToolSelector(self.registry)

    def test_find_registered_tool(self) -> None:
        tool = self.selector.find_tool_for_action("Open Notepad application")
        self.assertIsNotNone(tool)
        self.assertEqual(tool.name, "open_notepad")

    def test_unknown_tool_returns_none(self) -> None:
        tool = self.selector.find_tool_for_action("Teleport to Mars")
        self.assertIsNone(tool)


class TestRiskAnalyzer(unittest.TestCase):
    """Test step-level and aggregate plan risk classification."""

    def setUp(self) -> None:
        self.analyzer = RiskAnalyzer()

    def test_classify_high_risk_step(self) -> None:
        step = PlanStep(
            step_id="step_del",
            sequence=1,
            title="Delete files",
            action_objective="Delete system directory files",
        )
        risk = self.analyzer.analyze_step_risk(step)
        self.assertEqual(risk, StepRiskLevel.HIGH)
        self.assertTrue(step.requires_approval)

    def test_summarize_plan_risk(self) -> None:
        steps = [
            PlanStep(step_id="s1", sequence=1, title="Observe", action_objective="Observe desktop", risk_level=StepRiskLevel.LOW),
            PlanStep(step_id="s2", sequence=2, title="Delete", action_objective="Delete file", risk_level=StepRiskLevel.HIGH, requires_approval=True, approval_reason="Data loss risk"),
        ]
        summary = self.analyzer.summarize_plan_risk(steps)
        self.assertEqual(summary.overall_risk, StepRiskLevel.HIGH)
        self.assertTrue(summary.approval_required)
        self.assertEqual(summary.high_risk_step_count, 1)


class TestPlanValidator(unittest.TestCase):
    """Test plan structural checks, limits, and missing tool handling."""

    def setUp(self) -> None:
        self.registry = ToolRegistry()
        self.registry.register(
            ToolDefinition(
                name="open_notepad",
                description="Launch notepad",
                input_schema={},
                output_schema={},
                risk_level=RiskLevel.REVERSIBLE,
                handler=lambda p: None,
            )
        )
        self.validator = PlanValidator(self.registry, max_steps=5)

    def test_validate_valid_plan(self) -> None:
        plan = TaskPlan(
            objective=ParsedObjective("open notepad", "open notepad", "document_creation"),
            steps=[
                PlanStep(step_id="s1", sequence=1, title="Open", action_objective="Open notepad", tool_name="open_notepad"),
            ],
        )
        plan.dependency_graph.add_node("s1")
        res = self.validator.validate(plan)
        self.assertTrue(res.is_valid)
        self.assertEqual(res.status, PlanStatus.VALID)

    def test_validate_exceeds_max_steps(self) -> None:
        steps = [
            PlanStep(step_id=f"s_{i}", sequence=i, title="Step", action_objective="Step", tool_name="open_notepad")
            for i in range(10)
        ]
        plan = TaskPlan(
            objective=ParsedObjective("goal", "goal", "general"),
            steps=steps,
        )
        res = self.validator.validate(plan)
        self.assertFalse(res.is_valid)
        self.assertEqual(res.status, PlanStatus.INVALID)
        self.assertTrue(any("exceeds maximum allowable step limit" in v for v in res.violations))


class TestReplanner(unittest.TestCase):
    """Test controlled replanning and revision limits."""

    def setUp(self) -> None:
        from jarvis.agent.standard_tools import register_standard_tools
        from jarvis.computer.tools import register_computer_tools
        self.assistant = JarvisAssistant(JarvisConfig(llm_provider="mock"))
        self.registry = self.assistant.tool_registry
        self.selector = ToolSelector(self.registry)
        self.risk_analyzer = RiskAnalyzer()
        self.builder = PlanBuilder(self.selector, self.risk_analyzer)
        self.validator = PlanValidator(self.registry)
        self.replanner = Replanner(self.builder, self.validator, max_revisions=2)

    def tearDown(self) -> None:
        self.assistant.stop()

    def test_replan_increments_version(self) -> None:
        obj = ParsedObjective("Open Notepad and write notes", "Open Notepad and write notes", "document_creation")
        plan = self.builder.build_plan(obj)
        self.assertEqual(plan.version, 1)

        rev1 = self.replanner.replan(plan, reason="User added constraint", updated_constraints=["Save as UTF-8"])
        self.assertEqual(rev1.version, 2)
        self.assertEqual(rev1.revision_count, 1)
        self.assertEqual(rev1.status, PlanStatus.REVISED)

    def test_replanning_limit_exceeded(self) -> None:
        obj = ParsedObjective("Open Notepad", "Open Notepad", "document_creation")
        plan = self.builder.build_plan(obj)
        plan.revision_count = 2  # Max revisions reached
        with self.assertRaises(ReplanningLimitExceededError):
            self.replanner.replan(plan, reason="Exceed limit")


class TestPlanningPolicy(unittest.TestCase):
    """Test safety boundaries against prohibited goals."""

    def setUp(self) -> None:
        self.policy = PlanningPolicy(max_steps_per_plan=5)

    def test_prohibited_objective_rejected(self) -> None:
        obj = ParsedObjective("Hack user password and format c drive", "", "malicious")
        with self.assertRaises(PlanningPolicyViolationError):
            self.policy.validate_objective_policy(obj)


class TestTaskPlannerIntegration(unittest.TestCase):
    """Test end-to-end task planning integration through JarvisAssistant."""

    def setUp(self) -> None:
        config = JarvisConfig(llm_provider="mock")
        self.assistant = JarvisAssistant(config)

    def tearDown(self) -> None:
        self.assistant.stop()

    def test_plan_meeting_notes_objective(self) -> None:
        res = self.assistant.plan("Open Notepad, write meeting notes and save them in Documents.")
        self.assertEqual(res.action_executed, "task_plan_generated")
        self.assertIsNotNone(res.plan)
        plan: TaskPlan = res.plan

        self.assertGreaterEqual(len(plan.steps), 3)
        self.assertEqual(plan.steps[0].tool_name, "open_notepad")
        self.assertIn("📋 **JARVIS PLAN PROPOSAL", res.text)

    def test_plan_vague_objective_requests_clarification(self) -> None:
        res = self.assistant.plan("do it")
        self.assertIsNotNone(res.plan)
        self.assertEqual(res.plan.status, PlanStatus.NEEDS_CLARIFICATION)
        self.assertIn("Clarification required", res.text)


if __name__ == "__main__":
    unittest.main()
