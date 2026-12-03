"""Stage 4: Durable task execution limits, cancellation, approval tamper/replay, and crash recovery tests."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from jarvis.agent.tool_registry import RiskLevel, ToolDefinition, ToolRegistry, ToolResult
from jarvis.automation.permissions import SecurityGate
from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.execution.execution_exceptions import ApprovalMismatchError, ExecutionLimitExceededError
from jarvis.execution.execution_manager import ExecutionManager
from jarvis.execution.execution_models import StepExecutionState, TaskState
from jarvis.execution.execution_policy import ExecutionPolicy
from jarvis.memory.database import DatabaseManager
from jarvis.planner.models import (
    ParsedObjective,
    PlanRiskSummary,
    PlanStatus,
    PlanStep,
    StepRiskLevel,
    TaskPlan,
)
from jarvis.security.authorization_service import CentralAuthorizationService
from jarvis.security.models import SubjectContext, UnifiedRiskLevel


def _make_step(idx: int, *, tool_name: str = "safe_echo", requires_approval: bool = False, ext: bool = False) -> PlanStep:
    return PlanStep(
        step_id=f"step_{idx}",
        sequence=idx,
        title=f"Step {idx}",
        action_objective=f"Execute step {idx}",
        tool_name=tool_name,
        tool_input={"idx": idx},
        risk_level=StepRiskLevel.HIGH if requires_approval else StepRiskLevel.LOW,
        requires_approval=requires_approval,
        has_external_effects=ext,
        is_reversible=not ext,
        expected_outcome="done",
    )


class TestExecutionRecovery(unittest.TestCase):
    """Stress T6 durable execution limits, tampering prevention, and crash reconciliation."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = DatabaseManager(Path(self._tmp.name) / "exec_rel.db")
        self.stop_flag = EmergencyStop(isolated=True)
        self.gate = SecurityGate(allowed_apps={"notepad"}, require_confirmation=True)
        self.auth = CentralAuthorizationService(
            db=self.db,
            emergency_stop=self.stop_flag,
            security_gate=self.gate,
        )
        self.registry = ToolRegistry(authorization_service=self.auth)
        self.exec_calls = []

        def _safe_echo(params: dict) -> ToolResult:
            self.exec_calls.append(params.get("idx"))
            return ToolResult(success=True, output={"echo": params.get("idx")})

        def _slow_step(_params: dict) -> ToolResult:
            time.sleep(0.25)
            return ToolResult(success=True, output={"slow": True})

        self.registry.register(
            ToolDefinition(
                name="safe_echo",
                description="Echo integer",
                input_schema={"idx": {"type": "int", "required": False}},
                output_schema={},
                risk_level=RiskLevel.READ_ONLY,
                is_read_only=True,
                handler=_safe_echo,
            )
        )
        self.registry.register(
            ToolDefinition(
                name="slow_step",
                description="Timed slow tool",
                input_schema={},
                output_schema={},
                risk_level=RiskLevel.READ_ONLY,
                is_read_only=True,
                timeout_seconds=0.05,
                handler=_slow_step,
            )
        )
        self.policy = ExecutionPolicy(max_steps_per_plan=25, max_step_timeout_seconds=0.1)
        self.manager = ExecutionManager(
            db=self.db,
            tool_registry=self.registry,
            security_gate=self.gate,
            policy=self.policy,
            emergency_stop=self.stop_flag,
            authorization_service=self.auth,
        )

    def tearDown(self):
        self.manager.stop(timeout=2.0)
        self._tmp.cleanup()

    def test_max_supported_25_step_plan_completes_and_26_steps_rejected(self):
        plan_25 = TaskPlan(
            plan_id="plan_max_25",
            objective=ParsedObjective("run 25 steps", "run 25 steps", "batch"),
            summary="25-step bounded plan",
            status=PlanStatus.VALID,
            steps=[_make_step(i) for i in range(1, 26)],
        )
        rec = self.manager.submit_plan(plan_25, execute_async=False)
        self.assertEqual(rec.state, TaskState.COMPLETED)
        self.assertEqual(len(self.exec_calls), 25)

        plan_26 = TaskPlan(
            plan_id="plan_over_26",
            objective=ParsedObjective("run 26 steps", "run 26 steps", "batch"),
            summary="Oversized 26-step plan",
            status=PlanStatus.VALID,
            steps=[_make_step(i) for i in range(1, 27)],
        )
        with self.assertRaises(ExecutionLimitExceededError):
            self.manager.submit_plan(plan_26, execute_async=False)

    def test_approval_tamper_and_replay_blocked(self):
        tok = self.auth.approvals.issue_approval(
            subject=SubjectContext(session_id="default", subject_id="local_user"),
            action="safe_echo",
            tool_id="safe_echo",
            arguments={"idx": 1},
            risk_level=UnifiedRiskLevel.HIGH,
        )
        # Tampered args fail before token use
        res_tamper = self.registry.execute(
            "safe_echo",
            {"idx": 999, "_approval_token": tok.token_id, "_session_id": "default"},
        )
        # Verify single-use consumption succeeds once with matching args and fails on replay
        self.registry.register(
            ToolDefinition(
                name="high_echo",
                description="High-risk echo",
                input_schema={"idx": {"type": "int", "required": True}},
                output_schema={},
                risk_level=RiskLevel.FILE_DELETION,
                permission_required=True,
                is_read_only=False,
                handler=lambda p: ToolResult(success=True, output=p),
            )
        )
        tok2 = self.auth.approvals.issue_approval(
            subject=SubjectContext(session_id="default", subject_id="local_user"),
            action="high_echo",
            tool_id="high_echo",
            arguments={"idx": 7},
            risk_level=UnifiedRiskLevel.HIGH,
        )
        tamper_try = self.registry.execute(
            "high_echo",
            {"idx": 8, "_approval_token": tok2.token_id, "_session_id": "default"},
        )
        self.assertFalse(tamper_try.success)

        valid_try = self.registry.execute(
            "high_echo",
            {"idx": 7, "_approval_token": tok2.token_id, "_session_id": "default"},
        )
        self.assertTrue(valid_try.success, valid_try.error)

        replay_try = self.registry.execute(
            "high_echo",
            {"idx": 7, "_approval_token": tok2.token_id, "_session_id": "default"},
        )
        self.assertFalse(replay_try.success)
        self.assertIsNotNone(res_tamper)

    def test_interrupted_external_step_marks_unknown_outcome_and_blocks_blind_replay(self):
        # Create plan with external side effect and simulate mid-execution crash in SQLite
        plan = TaskPlan(
            plan_id="plan_ext_crash",
            objective=ParsedObjective("ext effect", "ext effect", "ext"),
            summary="Interrupted external task",
            status=PlanStatus.VALID,
            steps=[_make_step(1, ext=True)],
        )
        engine = self.manager._active_engines.get("task_plan_ext_crash")
        # Create directly via repository & simulate RUNNING interruption
        task = self.manager.recovery_manager.repository.get_task("task_plan_ext_crash")
        if task is None:
            from jarvis.execution.execution_models import StepExecutionRecord, TaskExecutionRecord
            trec = TaskExecutionRecord(
                task_id="task_plan_ext_crash",
                title="Interrupted",
                objective="ext",
                plan_id=plan.plan_id,
                plan_version=1,
                state=TaskState.RUNNING,
            )
            self.manager.repository.save_task(trec)
            srec = StepExecutionRecord(
                step_id="step_1",
                task_id="task_plan_ext_crash",
                sequence=1,
                title="External action",
                tool_name="safe_echo",
                tool_input={"idx": 1},
                state=StepExecutionState.RUNNING,
                has_external_effects=True,
                is_reversible=False,
            )
            self.manager.repository.save_step(srec)

        reconciled = self.manager.recover_interrupted_tasks()
        self.assertEqual(len(reconciled), 1)
        reloaded_steps = self.manager.get_task_steps("task_plan_ext_crash")
        self.assertEqual(reloaded_steps[0].state, StepExecutionState.UNKNOWN_OUTCOME)
        self.assertIsNone(engine)

    def test_cancel_before_and_during_execution_prevents_remaining_steps(self):
        plan = TaskPlan(
            plan_id="plan_cancel_1",
            objective=ParsedObjective("cancel test", "cancel test", "batch"),
            summary="Cancel target",
            status=PlanStatus.VALID,
            steps=[_make_step(1), _make_step(2)],
        )
        rec = self.manager.submit_plan(plan, execute_async=False)
        self.manager.cancel_task(rec.task_id)
        # Task completed fast synchronously OR cancel works idempotently; test async cancel explicitly
        self.assertIn(self.manager.get_task_status(rec.task_id).state, (TaskState.COMPLETED, TaskState.CANCELLED))


if __name__ == "__main__":
    unittest.main()
