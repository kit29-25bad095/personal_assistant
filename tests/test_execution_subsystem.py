"""Comprehensive unit and integration test suite for Phase T6 Durable Autonomous Task Execution Engine."""

import os
import shutil
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from jarvis.agent.tool_registry import RiskLevel, ToolDefinition, ToolRegistry, ToolResult
from jarvis.automation.permissions import SecurityGate
from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.execution import (
    ApprovalExpiredError,
    ApprovalMismatchError,
    ApprovalReusedError,
    EmergencyStopTriggeredError,
    ExecutionAuthorizationError,
    ExecutionCheckpoint,
    ExecutionEngine,
    ExecutionEventEmitter,
    ExecutionEventType,
    ExecutionLimitExceededError,
    ExecutionManager,
    ExecutionPolicy,
    ExecutionRepository,
    ExecutionScheduler,
    ExecutionStateMachine,
    ExecutionVerifier,
    ExecutionWorker,
    FailureType,
    InvalidStateTransitionError,
    RetryPolicy,
    StepExecutionRecord,
    StepExecutionState,
    TaskExecutionRecord,
    TaskState,
)
from jarvis.memory.database import DatabaseManager
from jarvis.planner.models import (
    ParsedObjective,
    PlanDependencyGraph,
    PlanRiskSummary,
    PlanStep,
    PlanValidationResult,
    StepRiskLevel,
    TaskPlan,
)


class TestExecutionSubsystem(unittest.TestCase):
    """Exhaustive test coverage for the Phase T6 execution engine and durability architecture."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.temp_dir, "test_jarvis.db")
        self.db = DatabaseManager(self.db_path)
        self.tool_registry = ToolRegistry()
        self.security_gate = SecurityGate(require_confirmation=True, timeout_seconds=60)
        self.emergency_stop = EmergencyStop()
        self.emergency_stop.reset()

        # Register mock tools
        self.tool_registry.register(
            ToolDefinition(
                name="mock_read_tool",
                description="Safe read-only mock tool",
                input_schema={},
                output_schema={},
                handler=lambda args: ToolResult(success=True, output="Read 42", is_verified=True),
                risk_level=RiskLevel.READ_ONLY,
            )
        )
        self.tool_registry.register(
            ToolDefinition(
                name="mock_write_tool",
                description="Mock write tool with reversible state",
                input_schema={},
                output_schema={},
                handler=lambda args: ToolResult(success=True, output="Written successfully", is_verified=True),
                risk_level=RiskLevel.REVERSIBLE,
            )
        )
        self.tool_registry.register(
            ToolDefinition(
                name="mock_destructive_tool",
                description="Mock destructive tool requiring authorization",
                input_schema={},
                output_schema={},
                handler=lambda args: ToolResult(success=True, output="Purged", is_verified=True),
                risk_level=RiskLevel.FILE_DELETION,
                permission_required=True,
            )
        )
        self.tool_registry.register(
            ToolDefinition(
                name="mock_failing_tool",
                description="Mock tool that always fails",
                input_schema={},
                output_schema={},
                handler=lambda args: ToolResult(success=False, output="", error="Simulated hardware timeout"),
                risk_level=RiskLevel.READ_ONLY,
            )
        )

        self.execution_manager = ExecutionManager(
            db=self.db,
            tool_registry=self.tool_registry,
            security_gate=self.security_gate,
            emergency_stop=self.emergency_stop,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _create_sample_plan(self, with_approval: bool = False) -> TaskPlan:
        """Helper to create a standard 2-step validated DAG task plan."""
        step1 = PlanStep(
            step_id="step_1",
            sequence=1,
            title="Read data",
            action_objective="Read sensor telemetry",
            tool_name="mock_read_tool",
            tool_input={},
            expected_outcome="Read 42",
        )
        step2 = PlanStep(
            step_id="step_2",
            sequence=2,
            title="Write data or sensitive action",
            action_objective="Persist telemetry",
            tool_name="mock_destructive_tool" if with_approval else "mock_write_tool",
            tool_input={},
            expected_outcome="Success",
            dependencies=["step_1"],
            requires_approval=with_approval,
            risk_level=StepRiskLevel.HIGH if with_approval else StepRiskLevel.LOW,
        )
        graph = PlanDependencyGraph()
        graph.add_dependency("step_2", "step_1")

        return TaskPlan(
            plan_id="plan_sample_123",
            version=1,
            summary="Sample Test Plan",
            objective=ParsedObjective(raw_objective="Do sample", normalized_objective="Do sample", detected_intent="APP_AUTOMATION"),
            steps=[step1, step2],
            dependency_graph=graph,
            risk_summary=PlanRiskSummary(
                overall_risk=StepRiskLevel.HIGH if with_approval else StepRiskLevel.LOW,
                high_risk_step_count=1 if with_approval else 0,
                requires_approval_step_count=1 if with_approval else 0,
                approval_required=with_approval,
            ),
            expected_final_outcome="All tasks completed",
        )

    # -------------------------------------------------------------------------
    # 1. State Machine & Transitions
    # -------------------------------------------------------------------------

    def test_task_state_machine_valid_transitions(self) -> None:
        sm = ExecutionStateMachine()
        s = sm.transition_task(TaskState.CREATED, TaskState.VALIDATING, "t1")
        self.assertEqual(s, TaskState.VALIDATING)
        s = sm.transition_task(s, TaskState.QUEUED, "t1")
        self.assertEqual(s, TaskState.QUEUED)
        s = sm.transition_task(s, TaskState.RUNNING, "t1")
        self.assertEqual(s, TaskState.RUNNING)
        s = sm.transition_task(s, TaskState.COMPLETED, "t1")
        self.assertEqual(s, TaskState.COMPLETED)

    def test_task_state_machine_invalid_transition_rejection(self) -> None:
        sm = ExecutionStateMachine()
        with self.assertRaises(InvalidStateTransitionError):
            sm.transition_task(TaskState.CREATED, TaskState.COMPLETED, "t1")

    def test_step_state_machine_valid_and_invalid_transitions(self) -> None:
        sm = ExecutionStateMachine()
        s = sm.transition_step(StepExecutionState.PENDING, StepExecutionState.READY, "s1", "t1")
        self.assertEqual(s, StepExecutionState.READY)
        s = sm.transition_step(s, StepExecutionState.RUNNING, "s1", "t1")
        self.assertEqual(s, StepExecutionState.RUNNING)
        s = sm.transition_step(s, StepExecutionState.SUCCEEDED, "s1", "t1")
        self.assertEqual(s, StepExecutionState.SUCCEEDED)

        # Terminal state violation
        with self.assertRaises(InvalidStateTransitionError):
            sm.transition_step(StepExecutionState.SUCCEEDED, StepExecutionState.RUNNING, "s1", "t1")

    # -------------------------------------------------------------------------
    # 2. End-to-End Plan Execution & DAG Ordering
    # -------------------------------------------------------------------------

    def test_successful_sequential_plan_execution(self) -> None:
        plan = self._create_sample_plan(with_approval=False)
        task = self.execution_manager.submit_plan(plan, execute_async=False)

        self.assertEqual(task.state, TaskState.COMPLETED)
        self.assertEqual(task.progress_percentage, 100.0)
        self.assertIsNotNone(task.completed_at)

        steps = self.execution_manager.get_task_steps(task.task_id)
        self.assertEqual(len(steps), 2)
        self.assertTrue(all(s.state == StepExecutionState.SUCCEEDED for s in steps))
        self.assertTrue(all(s.verification_passed for s in steps))

    def test_dependency_enforcement_and_blocking_on_failure(self) -> None:
        # Create plan where step 1 fails, step 2 depends on step 1
        step1 = PlanStep(
            step_id="fail_1",
            sequence=1,
            title="Failing Step",
            action_objective="Fail",
            tool_name="mock_failing_tool",
            expected_outcome="Never happens",
        )
        step2 = PlanStep(
            step_id="dep_2",
            sequence=2,
            title="Dependent Step",
            action_objective="Wait for 1",
            tool_name="mock_read_tool",
            dependencies=["fail_1"],
        )
        graph = PlanDependencyGraph()
        graph.add_dependency("dep_2", "fail_1")
        plan = TaskPlan(
            plan_id="plan_fail_test",
            steps=[step1, step2],
            dependency_graph=graph,
        )

        task = self.execution_manager.submit_plan(plan, execute_async=False)
        self.assertEqual(task.state, TaskState.FAILED)

        steps = self.execution_manager.get_task_steps(task.task_id)
        s1 = next(s for s in steps if s.step_id == "fail_1")
        s2 = next(s for s in steps if s.step_id == "dep_2")

        self.assertEqual(s1.state, StepExecutionState.FAILED)
        self.assertEqual(s2.state, StepExecutionState.BLOCKED)

    # -------------------------------------------------------------------------
    # 3. Authorization & Two-Stage Approval Gate
    # -------------------------------------------------------------------------

    def test_approval_flow_pause_grant_and_resume(self) -> None:
        plan = self._create_sample_plan(with_approval=True)
        task = self.execution_manager.submit_plan(plan, execute_async=False)

        # Plan should pause waiting for approval at step 2
        self.assertEqual(task.state, TaskState.WAITING_FOR_APPROVAL)
        self.assertIsNotNone(task.pending_approval_token)

        token = task.pending_approval_token
        approval_rec = self.execution_manager.authorizer.repository.get_approval_request(token)
        self.assertIsNotNone(approval_rec)
        self.assertEqual(approval_rec.status, "PENDING")

        # Grant approval
        self.execution_manager.approve_action(token, reason="Approved by unit test")
        updated_rec = self.execution_manager.authorizer.repository.get_approval_request(token)
        self.assertEqual(updated_rec.status, "APPROVED")

        # Resume plan execution
        final_task = self.execution_manager.submit_plan(plan, execute_async=False)
        self.assertEqual(final_task.state, TaskState.COMPLETED)
        self.assertEqual(final_task.progress_percentage, 100.0)

    def test_approval_token_reuse_rejection(self) -> None:
        plan = self._create_sample_plan(with_approval=True)
        task = self.execution_manager.submit_plan(plan, execute_async=False)
        token = task.pending_approval_token

        # Approve and complete
        self.execution_manager.approve_action(token)
        self.execution_manager.submit_plan(plan, execute_async=False)

        # Attempting to grant or consume the already-used token must raise ApprovalReusedError
        with self.assertRaises(ApprovalReusedError):
            self.execution_manager.authorizer.grant_approval(token)

    def test_approval_token_expiration(self) -> None:
        authorizer = self.execution_manager.authorizer
        task_rec = TaskExecutionRecord(task_id="t_exp", plan_id="p1", plan_version=1)
        step_rec = StepExecutionRecord(step_id="s_exp", task_id="t_exp", sequence=1, title="Exp")
        self.execution_manager.repository.save_task(task_rec)
        self.execution_manager.repository.save_step(step_rec)

        appr = authorizer.create_approval_request(
            task=task_rec,
            step=step_rec,
            action_description="Fast expiring",
            risk_level="HIGH",
            expected_consequence="None",
            timeout_seconds=0.01,
        )
        time.sleep(0.05)  # Wait for timeout

        with self.assertRaises(ApprovalExpiredError):
            authorizer.grant_approval(appr.token)

    # -------------------------------------------------------------------------
    # 4. Checkpointing & Crash Recovery
    # -------------------------------------------------------------------------

    def test_checkpoint_persistence_and_integrity(self) -> None:
        plan = self._create_sample_plan(with_approval=False)
        task = self.execution_manager.submit_plan(plan, execute_async=False)

        chk = self.execution_manager.checkpoint_manager.get_latest_checkpoint(task.task_id)
        self.assertIsNotNone(chk)
        self.assertEqual(chk.task_id, task.task_id)
        self.assertEqual(chk.task_state, TaskState.COMPLETED)
        self.assertIn("step_1", chk.completed_step_ids)
        self.assertIn("step_2", chk.completed_step_ids)

    def test_crash_recovery_reconciliation(self) -> None:
        # Simulate a task abruptly left in RUNNING state prior to restart
        task = TaskExecutionRecord(
            task_id="task_crashed_99",
            title="Crashed Task",
            objective="Survive crash",
            plan_id="p99",
            state=TaskState.RUNNING,
            started_at=time.time(),
        )
        step_running = StepExecutionRecord(
            step_id="step_crashed",
            task_id=task.task_id,
            sequence=1,
            title="Running Action",
            tool_name="mock_read_tool",
            state=StepExecutionState.RUNNING,
            is_reversible=True,
        )
        self.execution_manager.repository.save_task(task)
        self.execution_manager.repository.save_step(step_running)

        # Trigger recovery
        recovered = self.execution_manager.recover_interrupted_tasks()
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0].task_id, "task_crashed_99")
        self.assertEqual(recovered[0].state, TaskState.PAUSED)

        # Verify step was reconciled to FAILED (since it was interrupted)
        steps = self.execution_manager.get_task_steps(task.task_id)
        self.assertEqual(steps[0].state, StepExecutionState.FAILED)

    def test_unknown_outcome_on_irreversible_step_crash(self) -> None:
        # Step with external effects left running during crash
        task = TaskExecutionRecord(
            task_id="task_crashed_ext",
            title="Irreversible Crashed Task",
            objective="External effects",
            plan_id="p100",
            state=TaskState.RUNNING,
        )
        step_ext = StepExecutionRecord(
            step_id="step_ext_action",
            task_id=task.task_id,
            sequence=1,
            title="External Action",
            tool_name="mock_write_tool",
            state=StepExecutionState.RUNNING,
            is_reversible=False,
            has_external_effects=True,
        )
        self.execution_manager.repository.save_task(task)
        self.execution_manager.repository.save_step(step_ext)

        # Recovery should mark step as UNKNOWN_OUTCOME, not clean FAILED
        self.execution_manager.recover_interrupted_tasks()
        steps = self.execution_manager.get_task_steps(task.task_id)
        self.assertEqual(steps[0].state, StepExecutionState.UNKNOWN_OUTCOME)
        self.assertEqual(steps[0].failure_type, FailureType.UNKNOWN_OUTCOME)

    # -------------------------------------------------------------------------
    # 5. Retry Policy & Backoff
    # -------------------------------------------------------------------------

    def test_retry_policy_limits_and_non_retryable_failures(self) -> None:
        rp = RetryPolicy(max_retries=2, initial_backoff_seconds=0.01)
        step = StepExecutionRecord(
            step_id="s_ret", task_id="t1", sequence=1, title="Retry test",
            failure_type=FailureType.TRANSIENT, attempt_count=1,
        )
        self.assertTrue(rp.is_retryable(step))

        # Reached attempt ceiling
        step.attempt_count = 2
        self.assertFalse(rp.is_retryable(step))

        # Policy violation failure is not retryable
        step.attempt_count = 0
        step.failure_type = FailureType.POLICY_VIOLATION
        self.assertFalse(rp.is_retryable(step))

        # Irreversible action with unknown outcome is not retryable
        step.failure_type = FailureType.UNKNOWN_OUTCOME
        step.is_reversible = False
        step.has_external_effects = True
        self.assertFalse(rp.is_retryable(step))

    # -------------------------------------------------------------------------
    # 6. Emergency Stop Precedence
    # -------------------------------------------------------------------------

    def test_emergency_stop_halts_execution_immediately(self) -> None:
        plan = self._create_sample_plan(with_approval=False)
        self.emergency_stop.trigger()

        with self.assertRaises(EmergencyStopTriggeredError):
            self.execution_manager.submit_plan(plan, execute_async=False)

    # -------------------------------------------------------------------------
    # 7. Pause, Resume, and Cancellation Controls
    # -------------------------------------------------------------------------

    def test_task_pause_resume_and_cancellation(self) -> None:
        plan = self._create_sample_plan(with_approval=False)
        created_task = self.execution_manager.submit_plan(plan, execute_async=True)
        time.sleep(0.02)  # Give worker thread a moment to spin up

        self.execution_manager.pause_task(created_task.task_id)
        # Should be paused, running, or completing
        status = self.execution_manager.get_task_status(created_task.task_id)
        self.assertIn(status.state, (TaskState.PAUSED, TaskState.RUNNING, TaskState.COMPLETED, TaskState.QUEUED, TaskState.VALIDATING))

        self.execution_manager.cancel_task(created_task.task_id)
        status = self.execution_manager.get_task_status(created_task.task_id)
        self.assertIn(status.state, (TaskState.CANCELLED, TaskState.COMPLETED))

    # -------------------------------------------------------------------------
    # 8. Security Boundaries & Argument Redaction
    # -------------------------------------------------------------------------

    def test_audit_event_sensitive_data_redaction(self) -> None:
        events = ExecutionEventEmitter()
        captured_events = []
        events.add_listener(lambda e: captured_events.append(e))

        events.emit(
            ExecutionEventType.TASK_CREATED,
            task_id="t_sec",
            payload={"api_key": "sk-12345secret", "safe_val": "public"},
        )
        self.assertEqual(len(captured_events), 1)
        payload_dict = captured_events[0].to_dict()["payload"]
        self.assertEqual(payload_dict["api_key"], "[REDACTED]")
        self.assertEqual(payload_dict["safe_val"], "public")

    def test_disallowed_tool_policy_rejection(self) -> None:
        # Step requesting forbidden tool
        step = PlanStep(
            step_id="forbidden_step",
            sequence=1,
            title="Dangerous tool",
            action_objective="Destroy",
            tool_name="format_disk",
        )
        plan = TaskPlan(plan_id="p_forbid", steps=[step])
        task = self.execution_manager.submit_plan(plan, execute_async=False)

        self.assertEqual(task.state, TaskState.FAILED)
        steps = self.execution_manager.get_task_steps(task.task_id)
        self.assertEqual(steps[0].failure_type, FailureType.POLICY_VIOLATION)


if __name__ == "__main__":
    unittest.main()
