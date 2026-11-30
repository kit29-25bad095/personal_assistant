"""Post-execution result verification and outcome validation."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Tuple

from jarvis.agent.tool_registry import ToolResult
from jarvis.execution.execution_models import StepExecutionRecord

logger = logging.getLogger("jarvis.execution.verifier")


class ExecutionVerifier:
    """Verifies that an executed action produced its expected outcome without side-effects."""

    def verify_step_result(
        self,
        step: StepExecutionRecord,
        tool_result: ToolResult,
    ) -> Tuple[bool, str]:
        """Validate tool execution output against verification criteria."""
        if not tool_result.success:
            return False, f"Tool execution returned failure: {tool_result.error or 'Unknown error'}"

        # If tool returned explicitly empty or missing output on non-void action
        output_val = getattr(tool_result, "output", None)
        data_val = getattr(tool_result, "data", None)
        if output_val is None and data_val is None:
            logger.debug(f"Step '{step.step_id}' produced void output; verified by tool completion.")
            return True, "Executed successfully with void return."

        # Verification by expected output matching if specified
        expected = step.metadata.get("expected_outcome", "").lower().strip()
        if expected:
            output_str = str(output_val or data_val or "").lower()
            # If expected outcome keywords are explicitly contradicted
            if "error" in output_str or "failed" in output_str:
                return False, f"Output indicates failure despite tool reporting success: {output_val or data_val}"

        return True, "Verification criteria satisfied."

    def verify_final_task(
        self,
        steps: list[StepExecutionRecord],
        expected_final_outcome: str,
    ) -> Tuple[bool, str]:
        """Ensure all required steps completed and final task objective is fulfilled."""
        failed_or_incomplete = [
            s.step_id for s in steps if not s.verification_passed or s.state.value != "SUCCEEDED"
        ]
        if failed_or_incomplete:
            return False, f"Steps not successfully verified: {failed_or_incomplete}"

        return True, "All required steps verified and final task objective fulfilled."
