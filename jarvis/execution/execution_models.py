"""Data models, enums, and schemas for Personal JARVIS Execution Subsystem."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class TaskState(str, Enum):
    """Explicit lifecycle states for an execution task."""
    CREATED = "CREATED"
    VALIDATING = "VALIDATING"
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    PAUSED = "PAUSED"
    RECOVERING = "RECOVERING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"


class StepExecutionState(str, Enum):
    """Explicit lifecycle states for an individual step within an executing plan."""
    PENDING = "PENDING"
    READY = "READY"
    RUNNING = "RUNNING"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"


class FailureType(str, Enum):
    """Classification of step or task failure."""
    NONE = "NONE"
    TRANSIENT = "TRANSIENT"
    PERMANENT = "PERMANENT"
    POLICY_VIOLATION = "POLICY_VIOLATION"
    AUTHORIZATION_REJECTED = "AUTHORIZATION_REJECTED"
    TIMEOUT = "TIMEOUT"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"
    EMERGENCY_STOP = "EMERGENCY_STOP"


@dataclass
class StepExecutionRecord:
    """Record tracking the real-time execution state of a single step."""
    step_id: str
    task_id: str
    sequence: int
    title: str
    tool_name: Optional[str] = None
    tool_input: Dict[str, Any] = field(default_factory=dict)
    state: StepExecutionState = StepExecutionState.PENDING
    attempt_count: int = 0
    max_retries: int = 2
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    duration_seconds: float = 0.0
    result_data: Optional[Any] = None
    error_message: Optional[str] = None
    failure_type: FailureType = FailureType.NONE
    verification_passed: bool = False
    verification_details: str = ""
    requires_approval: bool = False
    approval_token: Optional[str] = None
    approval_granted: bool = False
    is_reversible: bool = True
    has_external_effects: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_id": self.step_id,
            "task_id": self.task_id,
            "sequence": self.sequence,
            "title": self.title,
            "tool_name": self.tool_name,
            "tool_input": self.tool_input,
            "state": self.state.value,
            "attempt_count": self.attempt_count,
            "max_retries": self.max_retries,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "duration_seconds": self.duration_seconds,
            "result_data": self.result_data,
            "error_message": self.error_message,
            "failure_type": self.failure_type.value,
            "verification_passed": self.verification_passed,
            "verification_details": self.verification_details,
            "requires_approval": self.requires_approval,
            "approval_token": self.approval_token,
            "approval_granted": self.approval_granted,
            "is_reversible": self.is_reversible,
            "has_external_effects": self.has_external_effects,
            "metadata": self.metadata,
        }


@dataclass
class ExecutionCheckpoint:
    """Immutable state snapshot persisted at critical state transitions."""
    checkpoint_id: str = field(default_factory=lambda: f"chk_{uuid.uuid4().hex[:12]}")
    task_id: str = ""
    plan_id: str = ""
    plan_version: int = 1
    task_state: TaskState = TaskState.CREATED
    last_confirmed_step_id: Optional[str] = None
    completed_step_ids: List[str] = field(default_factory=list)
    pending_step_ids: List[str] = field(default_factory=list)
    failed_step_ids: List[str] = field(default_factory=list)
    blocked_step_ids: List[str] = field(default_factory=list)
    step_records: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)
    recovery_metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "task_id": self.task_id,
            "plan_id": self.plan_id,
            "plan_version": self.plan_version,
            "task_state": self.task_state.value,
            "last_confirmed_step_id": self.last_confirmed_step_id,
            "completed_step_ids": self.completed_step_ids,
            "pending_step_ids": self.pending_step_ids,
            "failed_step_ids": self.failed_step_ids,
            "blocked_step_ids": self.blocked_step_ids,
            "step_records": self.step_records,
            "timestamp": self.timestamp,
            "recovery_metadata": self.recovery_metadata,
        }


@dataclass
class ApprovalRequestRecord:
    """Formal audit record of an approval request bound to task, step, and plan version."""
    token: str
    task_id: str
    step_id: str
    plan_id: str
    plan_version: int
    tool_name: str
    tool_input: Dict[str, Any]
    action_description: str
    risk_level: str
    expected_consequence: str
    created_at: float = field(default_factory=time.time)
    timeout_seconds: float = 60.0
    status: str = "PENDING"  # PENDING, APPROVED, REJECTED, EXPIRED, CANCELLED
    decision_timestamp: Optional[float] = None
    decision_reason: Optional[str] = None
    used: bool = False

    def is_expired(self) -> bool:
        return (time.time() - self.created_at) > self.timeout_seconds


@dataclass
class TaskExecutionRecord:
    """Master audit and lifecycle record for a planned task."""
    task_id: str = field(default_factory=lambda: f"task_{uuid.uuid4().hex[:10]}")
    title: str = ""
    objective: str = ""
    plan_id: str = ""
    plan_version: int = 1
    state: TaskState = TaskState.CREATED
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    updated_at: float = field(default_factory=time.time)
    attempt_count: int = 0
    current_step_id: Optional[str] = None
    progress_percentage: float = 0.0
    error_message: Optional[str] = None
    final_outcome: Optional[str] = None
    requires_approval: bool = False
    pending_approval_token: Optional[str] = None
    is_paused: bool = False
    is_cancelled: bool = False
    checkpoint_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "title": self.title,
            "objective": self.objective,
            "plan_id": self.plan_id,
            "plan_version": self.plan_version,
            "state": self.state.value,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "updated_at": self.updated_at,
            "attempt_count": self.attempt_count,
            "current_step_id": self.current_step_id,
            "progress_percentage": self.progress_percentage,
            "error_message": self.error_message,
            "final_outcome": self.final_outcome,
            "requires_approval": self.requires_approval,
            "pending_approval_token": self.pending_approval_token,
            "is_paused": self.is_paused,
            "is_cancelled": self.is_cancelled,
            "checkpoint_id": self.checkpoint_id,
            "metadata": self.metadata,
        }
