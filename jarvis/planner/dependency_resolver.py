"""Validates topological order, resolves prerequisites, and detects dependency cycles."""

from __future__ import annotations

import logging
from typing import Dict, List, Set

from jarvis.planner.exceptions import DependencyCycleError
from jarvis.planner.models import PlanDependencyGraph, PlanStep

logger = logging.getLogger("jarvis.planner.dependency_resolver")


class DependencyResolver:
    """Manages prerequisite resolution and directed acyclic graph (DAG) ordering."""

    def build_graph(self, steps: List[PlanStep]) -> PlanDependencyGraph:
        """Construct a validated dependency graph from step definitions."""
        graph = PlanDependencyGraph()
        step_ids: Set[str] = {s.step_id for s in steps}

        for s in steps:
            graph.add_node(s.step_id)
            for dep in s.dependencies:
                if dep not in step_ids:
                    logger.warning(f"Step '{s.step_id}' references unknown dependency '{dep}'.")
                graph.add_dependency(s.step_id, dep)

        return graph

    def resolve_execution_order(self, graph: PlanDependencyGraph) -> List[str]:
        """Compute valid linear execution sequence respecting all prerequisites."""
        return graph.get_topological_order()

    def detect_cycles(self, graph: PlanDependencyGraph) -> bool:
        """Return True if the dependency graph contains circular dependencies."""
        try:
            graph.get_topological_order()
            return False
        except DependencyCycleError:
            return True
