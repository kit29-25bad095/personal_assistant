"""Hub startup recovery, UNKNOWN_OUTCOME reconciliation, and bounded misfire evaluation (Gate 8)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, List, Optional

from jarvis.distributed.execution.models import (
    RemoteTaskState,
    RemoteTaskStatusQuery,
    TERMINAL_REMOTE_STATES,
)
from jarvis.distributed.scheduling.schedule_audit import DistributedScheduleAudit
from jarvis.distributed.scheduling.schedule_dispatcher import (
    DistributedDispatchResult,
    DistributedScheduleDispatcher,
)
from jarvis.distributed.scheduling.schedule_models import (
    DistributedMisfirePolicy,
    DistributedOccurrenceStatus,
    DistributedSchedule,
    DistributedScheduleStateMachine,
    DistributedScheduleStatus,
    DistributedScheduledOccurrence,
    ScheduleStatusQueryMessage,
    ScheduleStatusResponseMessage,
)
from jarvis.distributed.scheduling.schedule_repository import DistributedScheduleRepository
from jarvis.scheduler.models import ScheduleType
from jarvis.scheduler.recurrence import RecurrenceEngine
from jarvis.security.secret_detection import redact_text


@dataclass
class DistributedMisfireDecision:
    """Explicit bounded misfire decision (at most 1 missed run when policy == RUN_ONCE)."""

    run_timestamps_utc: List[datetime] = field(default_factory=list)
    skipped_timestamps_utc: List[datetime] = field(default_factory=list)
    expired_timestamps_utc: List[datetime] = field(default_factory=list)
    next_future_utc: Optional[datetime] = None
    reason: str = ""


class DistributedScheduleRecovery:
    """Reconciles interrupted executions without blind retries and evaluates bounded misfires."""

    def __init__(
        self,
        *,
        hub_id: str,
        repository: DistributedScheduleRepository,
        dispatcher: DistributedScheduleDispatcher,
        recurrence: RecurrenceEngine,
        audit: DistributedScheduleAudit,
        grace_window_seconds: float = 60.0,
        state_machine: Optional[DistributedScheduleStateMachine] = None,
        send_status_fn: Optional[Callable[[str, ScheduleStatusQueryMessage], ScheduleStatusResponseMessage]] = None,
    ) -> None:
        self.hub_id = hub_id
        self.repository = repository
        self.dispatcher = dispatcher
        self.recurrence = recurrence
        self.audit = audit
        self.grace_window_seconds = max(0.0, float(grace_window_seconds))
        self.state_machine = state_machine or DistributedScheduleStateMachine()
        self._send_status_fn = send_status_fn

    def mark_interrupted_on_startup(self) -> int:
        """Convert in-flight DISPATCH_PENDING / RUNNING / DISPATCHING state left by crash into reconcilable state."""
        pending = self.repository.list_occurrences_needing_reconciliation()
        marked = 0
        for occ in pending:
            if occ.status in (
                DistributedOccurrenceStatus.DISPATCH_PENDING,
                DistributedOccurrenceStatus.RECEIPT_RECEIVED,
                DistributedOccurrenceStatus.RUNNING,
            ):
                occ.status = self.state_machine.transition_occurrence(
                    occ.status,
                    DistributedOccurrenceStatus.UNKNOWN_OUTCOME,
                    occurrence_id=occ.occurrence_id,
                )
                occ.needs_reconciliation = True
                occ.error_code = occ.error_code or "HUB_RESTART_INTERRUPTED"
                occ.outcome_summary = "Interrupted during Hub restart; reconciliation required."
                self.repository.save_occurrence(occ)
                self.audit.record(
                    schedule_id=occ.schedule_id,
                    occurrence_id=occ.occurrence_id,
                    worker_node_id=occ.target_worker_id,
                    event_type="dist_sched.startup_marked_unknown",
                    decision="DENY",
                    reason_code="HUB_RESTART_INTERRUPTED",
                    details=f"Occurrence '{occ.occurrence_id}' marked UNKNOWN_OUTCOME on startup.",
                )
                marked += 1

        for sched in self.repository.list_incomplete_schedules_for_recovery():
            if sched.status in (DistributedScheduleStatus.DISPATCHING, DistributedScheduleStatus.RUNNING):
                sched.status = self.state_machine.transition_schedule(
                    sched.status,
                    DistributedScheduleStatus.UNKNOWN_OUTCOME,
                    schedule_id=sched.schedule_id,
                )
                sched.last_error = sched.last_error or "Hub restarted while remote dispatch in progress."
                self.repository.save_schedule(sched)
        return marked

    def _query_worker_status(self, occ: DistributedScheduledOccurrence) -> Optional[ScheduleStatusResponseMessage]:
        if not occ.remote_task_id:
            return None
        if self._send_status_fn is not None:
            q = ScheduleStatusQueryMessage(
                hub_id=self.hub_id,
                worker_node_id=occ.target_worker_id,
                schedule_id=occ.schedule_id,
                occurrence_id=occ.occurrence_id,
                remote_task_id=occ.remote_task_id,
            )
            return self._send_status_fn(occ.target_worker_id, q)
        if self.dispatcher.task_coordinator._send_status_fn is not None:
            t_resp = self.dispatcher.task_coordinator._send_status_fn(
                occ.target_worker_id,
                RemoteTaskStatusQuery(
                    hub_id=self.hub_id,
                    worker_node_id=occ.target_worker_id,
                    task_id=occ.remote_task_id,
                ),
            )
            return ScheduleStatusResponseMessage(
                hub_id=self.hub_id,
                worker_node_id=occ.target_worker_id,
                schedule_id=occ.schedule_id,
                occurrence_id=occ.occurrence_id,
                remote_task_id=occ.remote_task_id,
                task_status=t_resp,
            )
        return None

    def reconcile_occurrence(
        self,
        occurrence_id: str,
        *,
        retry_if_never_received: bool = False,
    ) -> DistributedDispatchResult:
        """Query worker for UNKNOWN_OUTCOME and resolve without duplicating execution."""
        occ = self.repository.get_occurrence(occurrence_id)
        if occ is None:
            raise ValueError(f"Unknown distributed occurrence '{occurrence_id}'.")

        if occ.status in (
            DistributedOccurrenceStatus.COMPLETED,
            DistributedOccurrenceStatus.FAILED,
            DistributedOccurrenceStatus.CANCELLED,
            DistributedOccurrenceStatus.EXPIRED,
            DistributedOccurrenceStatus.SKIPPED,
        ):
            return DistributedDispatchResult(
                success=(occ.status == DistributedOccurrenceStatus.COMPLETED),
                occurrence_status=occ.status,
                schedule_id=occ.schedule_id,
                occurrence_id=occ.occurrence_id,
                remote_task_id=occ.remote_task_id,
                error_code=occ.error_code,
                error_message=occ.error_message,
            )

        try:
            resp = self._query_worker_status(occ)
        except Exception as exc:
            clean = redact_text(str(exc) or exc.__class__.__name__)[:220]
            return DistributedDispatchResult(
                success=False,
                occurrence_status=occ.status,
                schedule_id=occ.schedule_id,
                occurrence_id=occ.occurrence_id,
                remote_task_id=occ.remote_task_id,
                error_code="RECONCILE_UNREACHABLE",
                error_message=clean,
            )

        if resp is None:
            return DistributedDispatchResult(
                success=False,
                occurrence_status=occ.status,
                schedule_id=occ.schedule_id,
                occurrence_id=occ.occurrence_id,
                remote_task_id=occ.remote_task_id,
                error_code="STATUS_TRANSPORT_UNAVAILABLE",
                error_message="Worker status query transport unavailable.",
            )

        t_stat = resp.task_status
        if t_stat.found and t_stat.receipt is not None and t_stat.state in TERMINAL_REMOTE_STATES:
            res = self.dispatcher.apply_receipt(occ, t_stat.receipt)
            self._sync_schedule_from_reconciliation(occ.schedule_id, occ)
            return res

        if t_stat.found and t_stat.state in (RemoteTaskState.RUNNING, RemoteTaskState.QUEUED):
            if occ.status == DistributedOccurrenceStatus.DISPATCH_PENDING:
                occ.status = self.state_machine.transition_occurrence(
                    occ.status, DistributedOccurrenceStatus.RUNNING, occurrence_id=occ.occurrence_id
                )
            occ.needs_reconciliation = True
            self.repository.save_occurrence(occ)
            return DistributedDispatchResult(
                success=False,
                occurrence_status=occ.status,
                schedule_id=occ.schedule_id,
                occurrence_id=occ.occurrence_id,
                remote_task_id=occ.remote_task_id,
                error_code="STILL_RUNNING",
                error_message="Remote worker confirmed execution is still running.",
            )

        # Worker explicitly confirmed TASK_NOT_FOUND: dispatch never reached durable worker queue
        if not t_stat.found and t_stat.error_code == "TASK_NOT_FOUND":
            sched = self.repository.get_schedule(occ.schedule_id)
            if (
                retry_if_never_received
                and sched is not None
                and occ.attempt_count <= int(sched.retry_policy.max_retries)
            ):
                return self.dispatcher.dispatch_occurrence(sched, occ)

            res = self.dispatcher._fail_occurrence(
                occ,
                error_code="LOST_BEFORE_WORKER_RECEIPT",
                error_message="Worker confirmed scheduled task never arrived; safe to ignore or re-trigger explicitly.",
                event_type="dist_sched.reconciled_never_received",
            )
            self._sync_schedule_from_reconciliation(occ.schedule_id, occ)
            return res

        return DistributedDispatchResult(
            success=False,
            occurrence_status=occ.status,
            schedule_id=occ.schedule_id,
            occurrence_id=occ.occurrence_id,
            remote_task_id=occ.remote_task_id,
            error_code=t_stat.error_code or "OUTCOME_STILL_UNKNOWN",
            error_message=t_stat.message or "Worker status inconclusive.",
        )

    def _sync_schedule_from_reconciliation(
        self,
        schedule_id: str,
        occ: DistributedScheduledOccurrence,
    ) -> None:
        sched = self.repository.get_schedule(schedule_id)
        if sched is None:
            return
        if sched.status in (DistributedScheduleStatus.CANCELLED, DistributedScheduleStatus.EXPIRED):
            return
        if occ.status == DistributedOccurrenceStatus.COMPLETED:
            if sched.schedule_type == ScheduleType.RECURRING and sched.next_run_utc is not None:
                sched.status = self.state_machine.transition_schedule(
                    sched.status, DistributedScheduleStatus.SCHEDULED, schedule_id=schedule_id
                )
            else:
                sched.status = self.state_machine.transition_schedule(
                    sched.status, DistributedScheduleStatus.COMPLETED, schedule_id=schedule_id
                )
            sched.last_error = None
        elif occ.status == DistributedOccurrenceStatus.CANCELLED:
            sched.status = DistributedScheduleStatus.CANCELLED
        else:
            if sched.schedule_type == ScheduleType.RECURRING and sched.next_run_utc is not None:
                sched.status = self.state_machine.transition_schedule(
                    sched.status, DistributedScheduleStatus.SCHEDULED, schedule_id=schedule_id
                )
            else:
                sched.status = self.state_machine.transition_schedule(
                    sched.status, DistributedScheduleStatus.FAILED, schedule_id=schedule_id
                )
            sched.last_error = occ.error_message
        self.repository.save_schedule(sched)

    def evaluate_misfire(
        self,
        schedule: DistributedSchedule,
        now_utc: datetime,
    ) -> DistributedMisfireDecision:
        """Apply SKIP, RUN_ONCE, or EXPIRE cleanly with zero uncontrolled bursts."""
        cur = now_utc.replace(tzinfo=timezone.utc) if now_utc.tzinfo is None else now_utc.astimezone(timezone.utc)
        if schedule.next_run_utc is None:
            return DistributedMisfireDecision()

        due_dt = datetime.fromtimestamp(float(schedule.next_run_utc), tz=timezone.utc)
        if due_dt > cur:
            return DistributedMisfireDecision(next_future_utc=due_dt)

        elapsed = (cur - due_dt).total_seconds()
        is_misfire = elapsed > self.grace_window_seconds

        if schedule.schedule_type == ScheduleType.ONE_TIME or schedule.recurrence_rule is None:
            overdue_list = [due_dt]
            next_future = None
        else:
            overdue_list, next_future = self.recurrence.generate_missed_occurrences(
                rule=schedule.recurrence_rule,
                timezone_name=schedule.timezone_name,
                first_due_utc=due_dt,
                up_to_utc=cur,
                current_execution_count=schedule.execution_count,
            )

        if not overdue_list:
            return DistributedMisfireDecision(next_future_utc=next_future)

        # Normal on-time trigger within grace window
        if not is_misfire and len(overdue_list) == 1:
            return DistributedMisfireDecision(run_timestamps_utc=[overdue_list[0]], next_future_utc=next_future)

        # Misfire handling (explicitly bounded)
        if schedule.expires_at_utc is not None and cur.timestamp() > float(schedule.expires_at_utc):
            return DistributedMisfireDecision(
                expired_timestamps_utc=overdue_list,
                next_future_utc=None,
                reason="Schedule expired past deadline.",
            )

        if schedule.misfire_policy == DistributedMisfirePolicy.EXPIRE:
            return DistributedMisfireDecision(
                expired_timestamps_utc=overdue_list,
                next_future_utc=next_future,
                reason="Missed occurrence marked EXPIRED per EXPIRE misfire policy.",
            )

        if schedule.misfire_policy == DistributedMisfirePolicy.RUN_ONCE:
            if schedule.requires_approval or schedule.requested_by_ai:
                return DistributedMisfireDecision(
                    skipped_timestamps_utc=overdue_list,
                    next_future_utc=next_future,
                    reason="Missed approval/AI-gated occurrence skipped instead of unattended catch-up.",
                )
            return DistributedMisfireDecision(
                run_timestamps_utc=[overdue_list[-1]],
                skipped_timestamps_utc=overdue_list[:-1],
                next_future_utc=next_future,
                reason="Executed single latest occurrence per RUN_ONCE misfire policy.",
            )

        # Default: SKIP
        return DistributedMisfireDecision(
            skipped_timestamps_utc=overdue_list,
            next_future_utc=next_future,
            reason="Missed occurrence skipped per SKIP misfire policy.",
        )
