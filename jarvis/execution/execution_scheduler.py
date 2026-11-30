"""DAG execution scheduling, eligible step determination, and dependency resolution."""

from __future__ import annotations

import logging
from typing import Dict, List, Optional, Set

from jarvis.execution.execution_models import StepExecutionRecord, StepExecutionState
from jarvis.planner.models import PlanDependencyGraph

logger = logging.getLogger("jarvis.execution.scheduler")


class ExecutionScheduler:
    """Evaluates DAG dependencies to determine which steps are ready for sequential execution."""

    def __init__(self, dependency_graph: Optional[PlanDependencyGraph] = None) -> None:
        self.dependency_graph = dependency_graph or PlanDependencyGraph()

    def get_eligible_steps(self, steps: List[StepExecutionRecord]) -> List[StepExecutionRecord]:
        """Return steps whose prerequisites have all SUCCEEDED and are currently PENDING or READY."""
        step_map: Dict[str, StepExecutionRecord] = {s.step_id: s for s in steps}
        eligible: List[StepExecutionRecord] = []

        for step in steps:
            # Only consider pending or ready steps
            if step.state not in (StepExecutionState.PENDING, StepExecutionState.READY):
                continue

            prereqs: Set[str] = self.dependency_graph.get_prerequisites(step.step_id)
            if not prereqs:
                eligible.append(step)
                continue

            # Check if all prereqs are SUCCEEDED
            prereqs_satisfied = True
            for pid in prereqs:
                parent = step_map.get(pid)
                if not parent or parent.state != StepExecutionState.SUCCEEDED:
                    prereqs_satisfied = False
                    # If parent failed or cancelled, mark child as BLOCKED
                    if parent and parent.state in (
                        StepExecutionState.FAILED,
                        StepExecutionState.CANCELLED,
                        StepExecutionState.UNKNOWN_OUTCOME,
                    ):
                        step.state = StepExecutionState.BLOCKED
                        step.error_message = f"Blocked by prerequisite step '{pid}' failure ({parent.state.value})."
                    break

            if prereqs_satisfied:
                eligible.append(step)

        # Sort eligible steps by sequence
        eligible.sort(key=lambda s: s.sequence)
        return eligible
