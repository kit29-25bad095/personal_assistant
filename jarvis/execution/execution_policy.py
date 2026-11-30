"""Execution policy configuration, limits, and runtime constraints."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Set


@dataclass
class ExecutionPolicy:
    """Configurable ceilings, boundaries, and safety policies for autonomous execution."""
    max_active_tasks: int = 5
    max_steps_per_plan: int = 25
    max_retries_per_step: int = 2
    max_total_execution_seconds: float = 300.0  # 5 minutes maximum runtime
    max_step_timeout_seconds: float = 30.0
    max_recovery_attempts: int = 3
    approval_timeout_seconds: float = 60.0
    max_concurrent_workers: int = 2
    allow_parallel_execution: bool = False  # Strict default: sequential execution only
    require_reauthorization_on_resume: bool = True
    safe_retry_on_unknown_outcome: bool = False  # Never blindly retry irreversible actions
    disallowed_tools: Set[str] = field(default_factory=lambda: {
        "format_disk", "delete_system32", "shutdown_system", "kill_security_agent"
    })
