"""JARVIS-DIST/1.0 wire protocol handlers and Hub mTLS channel adapters for Gate 8."""

from __future__ import annotations

from typing import Any, Callable, Optional

from jarvis.distributed.exceptions import DistributedScheduleValidationError
from jarvis.distributed.execution.models import (
    RemoteExecutionReceipt,
    RemoteTaskCancelRequest,
    RemoteTaskState,
    RemoteTaskStatusQuery,
    RemoteTaskStatusResponse,
)
from jarvis.distributed.execution.worker_executor import RemoteWorkerExecutor
from jarvis.distributed.identity.models import utc_now_iso
from jarvis.distributed.scheduling.schedule_models import (
    ScheduleCancelAckMessage,
    ScheduleCancelMessage,
    ScheduleDispatchRequest,
    ScheduleReceiptMessage,
    ScheduleStatusQueryMessage,
    ScheduleStatusResponseMessage,
)
from jarvis.distributed.transport.protocol import MessageType, ProtocolEnvelope
from jarvis.security.secret_detection import redact_text


def make_distributed_schedule_worker_handler(
    executor: RemoteWorkerExecutor,
    *,
    delegate_handler: Optional[Callable[[Any, ProtocolEnvelope], Optional[ProtocolEnvelope]]] = None,
) -> Callable[[Any, ProtocolEnvelope], Optional[ProtocolEnvelope]]:
    """Create a MtlsTransportServer message handler handling Gate 8 SCHEDULE_* frames fail-closed.

    Workers validate Hub identity and delegate task execution strictly through Gate 6 `RemoteWorkerExecutor`.
    """

    def _handler(channel: Any, env: ProtocolEnvelope) -> Optional[ProtocolEnvelope]:
        if env.message_type == MessageType.PING:
            return ProtocolEnvelope.create(
                message_type=MessageType.PONG,
                sender_node_id=executor.worker_node_id,
                recipient_node_id=env.sender_node_id,
                sequence_no=env.sequence_no,
                correlation_id=env.correlation_id,
                payload={"echo_id": env.message_id},
            )

        if env.message_type == MessageType.SCHEDULE_DISPATCH:
            try:
                s_req = ScheduleDispatchRequest.from_wire_dict(env.payload)
                if env.sender_node_id != executor.hub_id or s_req.hub_id != executor.hub_id:
                    receipt = RemoteExecutionReceipt(
                        task_id=s_req.task_request.task_id,
                        operation_id=s_req.task_request.operation_id,
                        worker_node_id=executor.worker_node_id,
                        capability_id=s_req.task_request.capability_id,
                        capability_version=s_req.task_request.capability_version,
                        final_state=RemoteTaskState.REJECTED,
                        completed_at_utc=utc_now_iso(),
                        error_code="UNTRUSTED_SCHEDULE_SENDER",
                        error_message="SCHEDULE_DISPATCH rejected: sender is not authoritative Hub.",
                        correlation_id=env.correlation_id,
                    )
                elif s_req.target_worker_id != executor.worker_node_id:
                    receipt = RemoteExecutionReceipt(
                        task_id=s_req.task_request.task_id,
                        operation_id=s_req.task_request.operation_id,
                        worker_node_id=executor.worker_node_id,
                        capability_id=s_req.task_request.capability_id,
                        capability_version=s_req.task_request.capability_version,
                        final_state=RemoteTaskState.REJECTED,
                        completed_at_utc=utc_now_iso(),
                        error_code="WORKER_NODE_MISMATCH",
                        error_message="SCHEDULE_DISPATCH targeted a different worker node ID.",
                        correlation_id=env.correlation_id,
                    )
                else:
                    receipt = executor.execute_sync(s_req.task_request, sender_node_id=env.sender_node_id)
                ack_msg = ScheduleReceiptMessage(
                    schedule_id=s_req.schedule_id,
                    occurrence_id=s_req.occurrence_id,
                    worker_node_id=executor.worker_node_id,
                    receipt=receipt,
                )
            except Exception as exc:
                clean = redact_text(str(exc) or exc.__class__.__name__)[:220]
                t_raw = env.payload.get("task_request", {}) if isinstance(env.payload, dict) else {}
                receipt = RemoteExecutionReceipt(
                    task_id=str(t_raw.get("task_id", "unknown")),
                    operation_id=str(t_raw.get("operation_id", "unknown")),
                    worker_node_id=executor.worker_node_id,
                    capability_id=str(t_raw.get("capability_id", "")),
                    capability_version=str(t_raw.get("capability_version", "1.0.0")),
                    final_state=RemoteTaskState.REJECTED,
                    completed_at_utc=utc_now_iso(),
                    error_code="SCHEDULE_PAYLOAD_ERROR",
                    error_message=clean,
                    correlation_id=env.correlation_id,
                )
                ack_msg = ScheduleReceiptMessage(
                    schedule_id=str(env.payload.get("schedule_id", "unknown")) if isinstance(env.payload, dict) else "unknown",
                    occurrence_id=str(env.payload.get("occurrence_id", "unknown")) if isinstance(env.payload, dict) else "unknown",
                    worker_node_id=executor.worker_node_id,
                    receipt=receipt,
                )

            return ProtocolEnvelope.create(
                message_type=MessageType.SCHEDULE_RECEIPT,
                sender_node_id=executor.worker_node_id,
                recipient_node_id=env.sender_node_id,
                sequence_no=env.sequence_no,
                correlation_id=env.correlation_id,
                payload=ack_msg.to_wire_dict(),
            )

        if env.message_type == MessageType.SCHEDULE_STATUS_QUERY:
            q_msg = ScheduleStatusQueryMessage.from_wire_dict(env.payload)
            t_resp = executor.query_task_status(
                RemoteTaskStatusQuery(
                    hub_id=q_msg.hub_id,
                    worker_node_id=q_msg.worker_node_id,
                    task_id=q_msg.remote_task_id,
                ),
                sender_node_id=env.sender_node_id,
            )
            resp_msg = ScheduleStatusResponseMessage(
                hub_id=q_msg.hub_id,
                worker_node_id=executor.worker_node_id,
                schedule_id=q_msg.schedule_id,
                occurrence_id=q_msg.occurrence_id,
                remote_task_id=q_msg.remote_task_id,
                task_status=t_resp,
            )
            return ProtocolEnvelope.create(
                message_type=MessageType.SCHEDULE_STATUS_RESPONSE,
                sender_node_id=executor.worker_node_id,
                recipient_node_id=env.sender_node_id,
                sequence_no=env.sequence_no,
                correlation_id=env.correlation_id,
                payload=resp_msg.to_wire_dict(),
            )

        if env.message_type == MessageType.SCHEDULE_CANCEL:
            c_msg = ScheduleCancelMessage.from_wire_dict(env.payload)
            t_resp = executor.request_cancel(
                RemoteTaskCancelRequest(
                    hub_id=c_msg.hub_id,
                    worker_node_id=c_msg.worker_node_id,
                    task_id=c_msg.remote_task_id,
                    reason=c_msg.reason,
                ),
                sender_node_id=env.sender_node_id,
            )
            ack = ScheduleCancelAckMessage(
                hub_id=c_msg.hub_id,
                worker_node_id=executor.worker_node_id,
                schedule_id=c_msg.schedule_id,
                occurrence_id=c_msg.occurrence_id,
                remote_task_id=c_msg.remote_task_id,
                cancelled=bool(t_resp.found and t_resp.state == RemoteTaskState.CANCELLED),
                state=t_resp.state,
                message=t_resp.message,
            )
            return ProtocolEnvelope.create(
                message_type=MessageType.SCHEDULE_CANCEL_ACK,
                sender_node_id=executor.worker_node_id,
                recipient_node_id=env.sender_node_id,
                sequence_no=env.sequence_no,
                correlation_id=env.correlation_id,
                payload=ack.to_wire_dict(),
            )

        if delegate_handler is not None:
            return delegate_handler(channel, env)
        return None

    return _handler


def build_mtls_schedule_senders(
    channel_provider: Callable[[str], Any],
) -> tuple[
    Callable[[str, ScheduleDispatchRequest], ScheduleReceiptMessage],
    Callable[[str, ScheduleStatusQueryMessage], ScheduleStatusResponseMessage],
    Callable[[str, ScheduleCancelMessage], ScheduleCancelAckMessage],
]:
    """Bind Hub-side synchronous mTLS channel helpers for Gate 8 SCHEDULE_* messages."""

    def _send_dispatch(worker_id: str, req: ScheduleDispatchRequest) -> ScheduleReceiptMessage:
        ch = channel_provider(worker_id)
        ch.send_message(
            MessageType.SCHEDULE_DISPATCH,
            req.to_wire_dict(),
            correlation_id=req.task_request.correlation_id,
        )
        env = ch.receive_envelope(timeout=float(req.task_request.requested_timeout_seconds) + 5.0)
        if env.message_type != MessageType.SCHEDULE_RECEIPT:
            raise DistributedScheduleValidationError(
                f"Expected SCHEDULE_RECEIPT, received '{env.message_type.value}'."
            )
        return ScheduleReceiptMessage.from_wire_dict(env.payload)

    def _send_status(worker_id: str, query: ScheduleStatusQueryMessage) -> ScheduleStatusResponseMessage:
        ch = channel_provider(worker_id)
        ch.send_message(MessageType.SCHEDULE_STATUS_QUERY, query.to_wire_dict(), correlation_id=query.occurrence_id)
        env = ch.receive_envelope(timeout=5.0)
        if env.message_type != MessageType.SCHEDULE_STATUS_RESPONSE:
            raise DistributedScheduleValidationError(
                f"Expected SCHEDULE_STATUS_RESPONSE, received '{env.message_type.value}'."
            )
        return ScheduleStatusResponseMessage.from_wire_dict(env.payload)

    def _send_cancel(worker_id: str, cancel: ScheduleCancelMessage) -> ScheduleCancelAckMessage:
        ch = channel_provider(worker_id)
        ch.send_message(MessageType.SCHEDULE_CANCEL, cancel.to_wire_dict(), correlation_id=cancel.occurrence_id)
        env = ch.receive_envelope(timeout=5.0)
        if env.message_type != MessageType.SCHEDULE_CANCEL_ACK:
            raise DistributedScheduleValidationError(
                f"Expected SCHEDULE_CANCEL_ACK, received '{env.message_type.value}'."
            )
        return ScheduleCancelAckMessage.from_wire_dict(env.payload)

    return _send_dispatch, _send_status, _send_cancel
