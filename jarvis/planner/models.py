"""Data contracts and schemas for Personal JARVIS Intelligent Task Planning Engine."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Set


class PlanStatus(str, Enum):
    """Overall status of a generated task plan."""
    DRAFT = "DRAFT"
    VALID = "VALID"
    VALID_WITH_LIMITATIONS = "VALID_WITH_LIMITATIONS"
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
    UNSUPPORTED = "UNSUPPORTED"
    INVALID = "INVALID"
    REVISED = "REVISED"


class StepStatus(str, Enum):
    """Static planning-time status of individual plan steps."""
    PLANNED = "PLANNED"
    READY = "READY"
    REQUIRES_APPROVAL = "REQUIRES_APPROVAL"
    REQUIRES_CLARIFICATION = "REQUIRES_CLARIFICATION"
    BLOCKED = "BLOCKED"
    UNSUPPORTED = "UNSUPPORTED"
    INVALID = "INVALID"


class StepRiskLevel(str, Enum):
    """Operational risk level of an individual step."""
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


@dataclass
class PlanStep:
    """Detailed specification of a single discrete action in a task plan."""
    step_id: str
    sequence: int
    title: str
    action_objective: str
    tool_name: Optional[str] = None
    tool_input: Dict[str, Any] = field(default_factory=dict)
    expected_outcome: str = ""
    preconditions: List[str] = field(default_factory=list)
    dependencies: List[str] = field(default_factory=list)
    risk_level: StepRiskLevel = StepRiskLevel.LOW
    permission_required: bool = False
    requires_approval: bool = False
    approval_reason: Optional[str] = None
    verification_strategy: str = "observation"
    failure_conditions: List[str] = field(default_factory=list)
    timeout_seconds: float = 15.0
    is_reversible: bool = True
    has_external_effects: bool = False
    status: StepStatus = StepStatus.PLANNED
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_id": self.step_id,
            "sequence": self.sequence,
            "title": self.title,
            "action_objective": self.action_objective,
            "tool_name": self.tool_name,
            "tool_input": self.tool_input,
            "expected_outcome": self.expected_outcome,
            "dependencies": self.dependencies,
            "risk_level": self.risk_level.value,
            "requires_approval": self.requires_approval,
            "approval_reason": self.approval_reason,
            "verification_strategy": self.verification_strategy,
            "status": self.status.value,
        }


@dataclass
class PlanDependencyGraph:
    """Directed dependency graph representing step prerequisites and ordering."""
    nodes: Set[str] = field(default_factory=set)
    edges: Dict[str, Set[str]] = field(default_factory=dict)  # step_id -> set of prerequisite step_ids

    def add_node(self, step_id: str) -> None:
        self.nodes.add(step_id)
        if step_id not in self.edges:
            self.edges[step_id] = set()

    def add_dependency(self, step_id: str, depends_on: str) -> None:
        self.add_node(step_id)
        self.add_node(depends_on)
        self.edges[step_id].add(depends_on)

    def get_prerequisites(self, step_id: str) -> Set[str]:
        return self.edges.get(step_id, set())

    def get_topological_order(self) -> List[str]:
        """Kahn's algorithm for topological sorting and cycle detection."""
        in_degree: Dict[str, int] = {n: 0 for n in self.nodes}
        reverse_adj: Dict[str, Set[str]] = {n: set() for n in self.nodes}

        for node, prereqs in self.edges.items():
            in_degree[node] = len(prereqs)
            for p in prereqs:
                reverse_adj[p].add(node)

        queue = [n for n, deg in in_degree.items() if deg == 0]
        order: List[str] = []

        while queue:
            curr = queue.pop(0)
            order.append(curr)
            for neighbor in reverse_adj[curr]:
                in_degree[neighbor] -= 1
                if in_degree[neighbor] == 0:
                    queue.append(neighbor)

        if len(order) != len(self.nodes):
            from jarvis.planner.exceptions import DependencyCycleError
            raise DependencyCycleError("Circular dependency detected in plan graph.")

        return order


@dataclass
class PlanRiskSummary:
    """Aggregated risk assessment for an entire plan."""
    overall_risk: StepRiskLevel
    high_risk_step_count: int
    requires_approval_step_count: int
    approval_required: bool
    approval_reasons: List[str] = field(default_factory=list)
    irreversible_step_count: int = 0
    external_effect_count: int = 0


@dataclass
class ParsedObjective:
    """Interpreted intent and structured constraints of a user goal."""
    raw_objective: str
    normalized_objective: str
    detected_intent: str
    target_entities: List[str] = field(default_factory=list)
    user_constraints: List[str] = field(default_factory=list)
    expected_outcome: str = ""
    is_ambiguous: bool = False
    ambiguity_reasons: List[str] = field(default_factory=list)
    missing_information: List[str] = field(default_factory=list)
    language_code: str = "en"
    is_code_switched: bool = False
    confidence: float = 1.0


@dataclass
class PlanValidationResult:
    """Outcome of structural, policy, and safety checks on a plan."""
    is_valid: bool
    status: PlanStatus
    violations: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    limitations: List[str] = field(default_factory=list)


@dataclass
class TaskPlan:
    """Comprehensive typed data structure for an intelligent task plan."""
    plan_id: str = field(default_factory=lambda: f"plan_{uuid.uuid4().hex[:8]}")
    version: int = 1
    objective: ParsedObjective = field(default_factory=lambda: ParsedObjective("", "", ""))
    summary: str = ""
    steps: List[PlanStep] = field(default_factory=list)
    dependency_graph: PlanDependencyGraph = field(default_factory=PlanDependencyGraph)
    risk_summary: PlanRiskSummary = field(
        default_factory=lambda: PlanRiskSummary(StepRiskLevel.LOW, 0, 0, False)
    )
    constraints: List[str] = field(default_factory=list)
    expected_final_outcome: str = ""
    validation_result: Optional[PlanValidationResult] = None
    created_at: float = field(default_factory=time.time)
    revision_count: int = 0
    reasons_for_revision: List[str] = field(default_factory=list)
    status: PlanStatus = PlanStatus.DRAFT

    def get_step(self, step_id: str) -> Optional[PlanStep]:
        for s in self.steps:
            if s.step_id == step_id:
                return s
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "version": self.version,
            "status": self.status.value,
            "summary": self.summary,
            "objective": self.objective.normalized_objective,
            "step_count": len(self.steps),
            "steps": [s.to_dict() for s in self.steps],
            "overall_risk": self.risk_summary.overall_risk.value,
            "requires_approval": self.risk_summary.approval_required,
            "expected_outcome": self.expected_final_outcome,
            "created_at": self.created_at,
        }
