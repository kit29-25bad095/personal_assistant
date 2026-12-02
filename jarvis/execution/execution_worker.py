"""Execution worker dispatching steps through ToolRegistry with strict boundaries."""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional

from jarvis.agent.tool_registry import ToolRegistry, ToolResult
from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.execution.execution_events import ExecutionEventEmitter, ExecutionEventType
from jarvis.execution.execution_exceptions import (
    EmergencyStopTriggeredError,
    StepExecutionError,
    UnknownOutcomeError,
)
from jarvis.execution.execution_models import (
    FailureType,
    StepExecutionRecord,
    StepExecutionState,
    TaskExecutionRecord,
)
from jarvis.execution.execution_policy import ExecutionPolicy
from jarvis.execution.execution_verifier import ExecutionVerifier

logger = logging.getLogger("jarvis.execution.worker")


class ExecutionWorker:
    """Dispatches a single step through ToolRegistry, validates parameters, and verifies results."""

    def __init__(
        self,
        tool_registry: ToolRegistry,
        verifier: ExecutionVerifier,
        events: ExecutionEventEmitter,
        policy: ExecutionPolicy,
        emergency_stop: Optional[EmergencyStop] = None,
    ) -> None:
        self.tool_registry = tool_registry
        self.verifier = verifier
        self.events = events
        self.policy = policy
        self.emergency_stop = emergency_stop or EmergencyStop()

    def execute_step(
        self,
        task: TaskExecutionRecord,
        step: StepExecutionRecord,
    ) -> StepExecutionRecord:
        """Execute a single step against ToolRegistry with strict pre- and post-flight checks."""
        # 1. Check EmergencyStop before touching anything
        if self.emergency_stop.is_stopped():
            step.state = StepExecutionState.FAILED
            step.failure_type = FailureType.EMERGENCY_STOP
            step.error_message = "Execution halted by EmergencyStop."
            self.events.emit(
                ExecutionEventType.EMERGENCY_STOP,
                task_id=task.task_id,
                step_id=step.step_id,
                payload={"reason": "EmergencyStop active"},
            )
            raise EmergencyStopTriggeredError("EmergencyStop is active. All execution aborted.")

        tool_name = step.tool_name
        if not tool_name:
            step.state = StepExecutionState.FAILED
            step.failure_type = FailureType.POLICY_VIOLATION
            step.error_message = f"Step '{step.step_id}' has no registered tool specified."
            return step

        # 2. Check disallowed tools policy
        if tool_name in self.policy.disallowed_tools:
            step.state = StepExecutionState.FAILED
            step.failure_type = FailureType.POLICY_VIOLATION
            step.error_message = f"Tool '{tool_name}' is forbidden by execution policy."
            return step

        # 3. Resolve tool from registry
        tool_def = self.tool_registry.get(tool_name)
        if not tool_def:
            step.state = StepExecutionState.FAILED
            step.failure_type = FailureType.POLICY_VIOLATION
            step.error_message = f"Tool '{tool_name}' is not registered in ToolRegistry."
            return step

        # 4. Execute tool
        step.state = StepExecutionState.RUNNING
        step.attempt_count += 1
        step.started_at = time.time()
        self.events.emit(
            ExecutionEventType.STEP_STARTED,
            task_id=task.task_id,
            step_id=step.step_id,
            payload={"tool": tool_name, "attempt": step.attempt_count},
        )

        try:
            call_args = dict(step.tool_input or {})
            call_args["_subject_type"] = "autonomous_task"
            call_args["_task_id"] = task.task_id
            call_args["_plan_id"] = task.plan_id
            call_args["_plan_version"] = task.plan_version
            if "_central_approval_token" in step.metadata:
                call_args["_approval_token"] = step.metadata["_central_approval_token"]
            tool_result: ToolResult = self.tool_registry.execute(tool_name, call_args)
            step.completed_at = time.time()
            step.duration_seconds = step.completed_at - step.started_at

            # Check emergency stop right after tool execution
            if self.emergency_stop.is_stopped():
                step.state = StepExecutionState.FAILED
                step.failure_type = FailureType.EMERGENCY_STOP
                step.error_message = "EmergencyStop triggered during tool execution."
                raise EmergencyStopTriggeredError("EmergencyStop active post-tool.")

            # 5. Verify results
            verified, details = self.verifier.verify_step_result(step, tool_result)
            step.verification_passed = verified
            step.verification_details = details
            step.result_data = getattr(tool_result, "output", None) or getattr(tool_result, "data", None)

            if verified:
                step.state = StepExecutionState.SUCCEEDED
                step.failure_type = FailureType.NONE
                self.events.emit(
                    ExecutionEventType.STEP_COMPLETED,
                    task_id=task.task_id,
                    step_id=step.step_id,
                    payload={"duration": step.duration_seconds, "details": details},
                )
            else:
                step.state = StepExecutionState.FAILED
                step.failure_type = FailureType.PERMANENT
                step.error_message = details
                self.events.emit(
                    ExecutionEventType.STEP_FAILED,
                    task_id=task.task_id,
                    step_id=step.step_id,
                    payload={"error": details},
                )

        except EmergencyStopTriggeredError:
            raise
        except Exception as exc:
            step.completed_at = time.time()
            step.duration_seconds = step.completed_at - (step.started_at or step.completed_at)
            step.error_message = str(exc)

            # If action has external effects, do NOT assume clean failure
            if step.has_external_effects or not step.is_reversible:
                step.state = StepExecutionState.UNKNOWN_OUTCOME
                step.failure_type = FailureType.UNKNOWN_OUTCOME
                logger.error(f"Step '{step.step_id}' failed with unknown external outcome: {exc}")
            else:
                step.state = StepExecutionState.FAILED
                step.failure_type = FailureType.TRANSIENT

            self.events.emit(
                ExecutionEventType.STEP_FAILED,
                task_id=task.task_id,
                step_id=step.step_id,
                payload={"error": str(exc), "failure_type": step.failure_type.value},
            )

        return step
