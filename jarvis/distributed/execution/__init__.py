"""Phase T15 Gate 6 Controlled Remote Worker Execution subsystem."""

from jarvis.distributed.execution.capability_registry import (
    RemoteCapabilityRegistry,
    build_default_safe_capabilities,
)
from jarvis.distributed.execution.hub_coordinator import (
    DistributedTaskCoordinator,
    make_worker_protocol_handler,
)
from jarvis.distributed.execution.models import (
    REMOTE_TASK_TRANSITIONS,
    RemoteCapabilitySpec,
    RemoteExecutionConfig,
    RemoteExecutionContext,
    RemoteExecutionReceipt,
    RemoteTaskCancelRequest,
    RemoteTaskRequest,
    RemoteTaskState,
    RemoteTaskStatusQuery,
    RemoteTaskStatusResponse,
    TERMINAL_REMOTE_STATES,
    generate_remote_task_id,
    validate_remote_task_transition,
)
from jarvis.distributed.execution.repository import DistributedTaskRepository
from jarvis.distributed.execution.worker_executor import RemoteWorkerExecutor

__all__ = [
    "DistributedTaskCoordinator",
    "DistributedTaskRepository",
    "REMOTE_TASK_TRANSITIONS",
    "RemoteCapabilityRegistry",
    "RemoteCapabilitySpec",
    "RemoteExecutionConfig",
    "RemoteExecutionContext",
    "RemoteExecutionReceipt",
    "RemoteTaskCancelRequest",
    "RemoteTaskRequest",
    "RemoteTaskState",
    "RemoteTaskStatusQuery",
    "RemoteTaskStatusResponse",
    "RemoteWorkerExecutor",
    "TERMINAL_REMOTE_STATES",
    "build_default_safe_capabilities",
    "generate_remote_task_id",
    "make_worker_protocol_handler",
    "validate_remote_task_transition",
]
