"""Authoritative Hub DistributedScheduleEngine integrated with T7 Recurrence, TimezoneService & Gate 5/6."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from jarvis.distributed.exceptions import (
    DistributedScheduleNotFoundError,
    DistributedScheduleValidationError,
)
from jarvis.distributed.execution.hub_coordinator import DistributedTaskCoordinator
from jarvis.distributed.identity.models import utc_now_iso
from jarvis.distributed.registry import DeviceRegistry
from jarvis.distributed.scheduling.schedule_audit import DistributedScheduleAudit
from jarvis.distributed.scheduling.schedule_dispatcher import (
    DistributedDispatchResult,
    DistributedScheduleDispatcher,
)
from jarvis.distributed.scheduling.schedule_models import (
    DistributedMisfirePolicy,
    DistributedOccurrenceStatus,
    DistributedSchedule,
    DistributedScheduleRetryPolicy,
    DistributedScheduleStateMachine,
    DistributedScheduleStatus,
    DistributedScheduledOccurrence,
    DistributedSchedulingConfig,
    ScheduleCancelMessage,
    TERMINAL_DISTRIBUTED_SCHEDULE_STATUSES,
    build_occurrence_idempotency_key,
)
from jarvis.distributed.scheduling.schedule_policy import DistributedSchedulePolicy
from jarvis.distributed.scheduling.schedule_protocol import build_mtls_schedule_senders
from jarvis.distributed.scheduling.schedule_recovery import DistributedScheduleRecovery
from jarvis.distributed.scheduling.schedule_repository import DistributedScheduleRepository
from jarvis.distributed.security.audit_repository import DistributedAuditRepository
from jarvis.distributed.security.hub_authorization import HubDistributedAuthorizationService
from jarvis.scheduler.models import RecurrenceRule, ScheduleType
from jarvis.scheduler.recurrence import RecurrenceEngine
from jarvis.scheduler.timezone_service import TimezoneService
from jarvis.security.models import UnifiedRiskLevel, canonical_args_digest

logger = logging.getLogger("jarvis.distributed.scheduling.engine")


class DistributedScheduleEngine:
    """Hub-authoritative distributed scheduler integrating T7 timezone/recurrence and Gate 5/6 security."""

    def __init__(
        self,
        *,
        hub_id: str,
        config: DistributedSchedulingConfig,
        registry: DeviceRegistry,
        hub_auth: HubDistributedAuthorizationService,
        task_coordinator: DistributedTaskCoordinator,
        repository: DistributedScheduleRepository,
        audit_repo: Optional[DistributedAuditRepository] = None,
        clock: Optional[Callable[[], datetime]] = None,
        recurrence_engine: Optional[RecurrenceEngine] = None,
        channel_provider: Optional[Callable[[str], Any]] = None,
    ) -> None:
        config.validate()
        self.hub_id = hub_id
        self.config = config
        self.registry = registry
        self.hub_auth = hub_auth
        self.task_coordinator = task_coordinator
        self.repository = repository
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.recurrence = recurrence_engine or RecurrenceEngine()
        self.state_machine = DistributedScheduleStateMachine()
        self.audit = DistributedScheduleAudit(
            hub_id=hub_id,
            repository=self.repository,
            audit_repo=audit_repo or hub_auth.audit,
        )
        self.policy = DistributedSchedulePolicy(
            hub_id=hub_id,
            config=self.config,
            remote_exec_config=self.task_coordinator.config,
            registry=self.registry,
            hub_auth=self.hub_auth,
        )
        self.dispatcher = DistributedScheduleDispatcher(
            hub_id=hub_id,
            repository=self.repository,
            policy=self.policy,
            task_coordinator=self.task_coordinator,
            audit=self.audit,
            state_machine=self.state_machine,
        )
        self.recovery = DistributedScheduleRecovery(
            hub_id=hub_id,
            repository=self.repository,
            dispatcher=self.dispatcher,
            recurrence=self.recurrence,
            audit=self.audit,
            grace_window_seconds=self.config.grace_window_seconds,
            state_machine=self.state_machine,
        )
        self._lock = threading.RLock()
        self._occurrence_approvals: Dict[str, Dict[str, Any]] = {}
        self._schedule_approvals: Dict[str, Dict[str, Any]] = {}

        if channel_provider is not None:
            self.attach_mtls_channel_provider(channel_provider)

        # Startup crash recovery: mark interrupted dispatches UNKNOWN_OUTCOME instead of blind replay
        self.recovery.mark_interrupted_on_startup()

    def attach_mtls_channel_provider(self, channel_provider: Callable[[str], Any]) -> None:
        """Bind Gate 3 mTLS channel provider cleanly to Hub dispatch, status query & cancel paths."""
        send_dispatch, send_status, send_cancel = build_mtls_schedule_senders(channel_provider)
        self.dispatcher._send_dispatch_fn = send_dispatch
        self.dispatcher._send_cancel_fn = send_cancel
        self.recovery._send_status_fn = send_status

    def attach_to_t7_scheduler(self, t7_scheduler_engine: Any) -> None:
        """Attach Hub distributed scheduling evaluation to T7 SchedulerEngine's single loop."""
        t7_scheduler_engine.register_tick_hook(
            lambda now_dt, _async: self.tick(now_utc=now_dt) if self.config.enabled else []
        )

    def bind_approval(
        self,
        *,
        schedule_id: str,
        t11_approval_token: str,
        interactive_confirmed: bool = True,
        occurrence_id: Optional[str] = None,
        session_id: str = "default",
    ) -> None:
        """Attach explicit Hub owner interactive confirmation & T11 approval token for dispatch-time evaluation."""
        ctx = {
            "interactive_confirmed": bool(interactive_confirmed),
            "t11_approval_token": str(t11_approval_token),
            "session_id": session_id,
        }
        with self._lock:
            if occurrence_id:
                self._occurrence_approvals[occurrence_id] = ctx
            else:
                self._schedule_approvals[schedule_id] = ctx

    def create_schedule(
        self,
        *,
        name: str,
        target_worker_id: str,
        capability_id: str,
        arguments: Optional[Dict[str, Any]] = None,
        schedule_type: ScheduleType = ScheduleType.ONE_TIME,
        run_at: Optional[datetime] = None,
        recurrence_rule: Optional[RecurrenceRule] = None,
        timezone_name: str = "LOCAL",
        misfire_policy: DistributedMisfirePolicy = DistributedMisfirePolicy.SKIP,
        expires_at: Optional[datetime] = None,
        execution_limit: Optional[int] = None,
        retry_policy: Optional[DistributedScheduleRetryPolicy] = None,
        requires_approval: bool = False,
        declared_risk: UnifiedRiskLevel = UnifiedRiskLevel.LOW,
        requested_by: str = "hub_user",
        requested_by_ai: bool = False,
        resource: str = "*",
        description: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        caller_role: str = "HUB",
        sender_node_id: Optional[str] = None,
    ) -> DistributedSchedule:
        """Create and persist an authoritative Hub distributed schedule with strict validation."""
        self.policy.validate_hub_actor(caller_role=caller_role, sender_node_id=sender_node_id)
        now_dt = self.clock()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        else:
            now_dt = now_dt.astimezone(timezone.utc)

        canonical_tz = TimezoneService.normalize_timezone_name(timezone_name)

        if schedule_type == ScheduleType.ONE_TIME:
            if run_at is None:
                raise DistributedScheduleValidationError("ONE_TIME schedule requires 'run_at'.")
            if run_at.tzinfo is None:
                resolved = TimezoneService.resolve_local_datetime(
                    run_at, canonical_tz, nonexistent_policy="shift_forward"
                )
                target_utc = resolved.utc_datetime
            else:
                target_utc = run_at.astimezone(timezone.utc)
            if target_utc.timestamp() < now_dt.timestamp() - 5.0:
                raise DistributedScheduleValidationError(
                    f"Cannot create one-time distributed schedule in the past ({target_utc.isoformat()})."
                )
        else:
            if recurrence_rule is None:
                raise DistributedScheduleValidationError("RECURRING schedule requires 'recurrence_rule'.")
            self.recurrence.validate_rule(recurrence_rule, canonical_tz)
            next_dt = self.recurrence.compute_next_occurrence(
                rule=recurrence_rule,
                timezone_name=canonical_tz,
                after_utc=now_dt,
                execution_count=0,
                inclusive=False,
            )
            if next_dt is None:
                raise DistributedScheduleValidationError(
                    "Recurrence rule yields no future occurrences."
                )
            target_utc = next_dt

        exp_ts: Optional[float] = None
        if expires_at is not None:
            exp_dt = expires_at.replace(tzinfo=timezone.utc) if expires_at.tzinfo is None else expires_at.astimezone(timezone.utc)
            exp_ts = exp_dt.timestamp()
            if exp_ts <= target_utc.timestamp():
                raise DistributedScheduleValidationError(
                    "Schedule expiration deadline must be later than scheduled execution time."
                )

        args = dict(arguments or {})
        sched = DistributedSchedule(
            schedule_id=f"dsched_{uuid.uuid4().hex[:12]}",
            task_id=f"dtask_{uuid.uuid4().hex[:10]}",
            name=name.strip(),
            description=description.strip(),
            hub_id=self.hub_id,
            target_worker_id=target_worker_id,
            capability_id=capability_id.strip().lower(),
            arguments=args,
            args_digest=canonical_args_digest(args),
            resource=resource,
            schedule_type=schedule_type,
            recurrence_rule=recurrence_rule,
            timezone_name=canonical_tz,
            windows_timezone=timezone_name if timezone_name != canonical_tz else None,
            scheduled_for_utc=target_utc.timestamp(),
            next_run_utc=target_utc.timestamp(),
            expires_at_utc=exp_ts,
            execution_limit=execution_limit,
            misfire_policy=misfire_policy,
            retry_policy=retry_policy or DistributedScheduleRetryPolicy(max_retries=self.config.max_retries),
            status=DistributedScheduleStatus.SCHEDULED,
            requires_approval=bool(requires_approval),
            declared_risk=declared_risk,
            requested_by=requested_by,
            requested_by_ai=bool(requested_by_ai),
            metadata=dict(metadata or {}),
        )

        with self._lock:
            active_count = self.repository.count_active_schedules()
            self.policy.validate_schedule_creation(
                sched, current_active_count=active_count, caller_role=caller_role
            )
            self.repository.save_schedule(sched)
            self.audit.record(
                schedule_id=sched.schedule_id,
                worker_node_id=sched.target_worker_id,
                event_type="dist_sched.created",
                decision="ALLOW",
                reason_code="CREATED",
                actor=requested_by,
                details=f"cap={sched.capability_id} risk={sched.declared_risk.value} next={target_utc.isoformat()}",
            )
        return sched

    def get_schedule(self, schedule_id: str) -> DistributedSchedule:
        sched = self.repository.get_schedule(schedule_id)
        if sched is None:
            raise DistributedScheduleNotFoundError(f"Distributed schedule '{schedule_id}' not found.")
        return sched

    def list_schedules(
        self,
        *,
        status: Optional[DistributedScheduleStatus] = None,
        worker_id: Optional[str] = None,
        limit: int = 200,
    ) -> List[DistributedSchedule]:
        return self.repository.list_schedules(status=status, worker_id=worker_id, limit=limit)

    def get_execution_history(self, schedule_id: str, *, limit: int = 100) -> Dict[str, Any]:
        self.get_schedule(schedule_id)
        return {
            "schedule_id": schedule_id,
            "occurrences": self.repository.list_occurrences(schedule_id=schedule_id, limit=limit),
            "history": self.repository.list_history(schedule_id, limit=limit),
        }

    def pause_schedule(
        self,
        schedule_id: str,
        *,
        actor: str = "hub_user",
        caller_role: str = "HUB",
        sender_node_id: Optional[str] = None,
    ) -> DistributedSchedule:
        self.policy.validate_hub_actor(caller_role=caller_role, sender_node_id=sender_node_id)
        with self._lock:
            sched = self.get_schedule(schedule_id)
            expected_v = sched.version
            sched.status = self.state_machine.transition_schedule(
                sched.status, DistributedScheduleStatus.PAUSED, schedule_id=schedule_id
            )
            sched.version += 1
            self.repository.save_schedule(sched, expected_version=expected_v)
            self.audit.record(
                schedule_id=schedule_id,
                worker_node_id=sched.target_worker_id,
                event_type="dist_sched.paused",
                decision="ALLOW",
                reason_code="PAUSED",
                actor=actor,
                details="Schedule paused by Hub.",
            )
            return sched

    def resume_schedule(
        self,
        schedule_id: str,
        *,
        actor: str = "hub_user",
        caller_role: str = "HUB",
        sender_node_id: Optional[str] = None,
    ) -> DistributedSchedule:
        self.policy.validate_hub_actor(caller_role=caller_role, sender_node_id=sender_node_id)
        now_dt = self.clock()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        else:
            now_dt = now_dt.astimezone(timezone.utc)

        with self._lock:
            sched = self.get_schedule(schedule_id)
            if sched.status != DistributedScheduleStatus.PAUSED:
                raise DistributedScheduleValidationError(f"Schedule '{schedule_id}' is not PAUSED.")
            expected_v = sched.version
            if sched.expires_at_utc is not None and now_dt.timestamp() > float(sched.expires_at_utc):
                sched.status = self.state_machine.transition_schedule(
                    sched.status, DistributedScheduleStatus.EXPIRED, schedule_id=schedule_id
                )
                sched.next_run_utc = None
            else:
                if sched.schedule_type == ScheduleType.RECURRING and sched.recurrence_rule is not None:
                    if sched.next_run_utc is not None and sched.next_run_utc < now_dt.timestamp():
                        nxt = self.recurrence.compute_next_occurrence(
                            rule=sched.recurrence_rule,
                            timezone_name=sched.timezone_name,
                            after_utc=now_dt,
                            execution_count=sched.execution_count,
                        )
                        sched.next_run_utc = nxt.timestamp() if nxt else None
                sched.status = self.state_machine.transition_schedule(
                    sched.status, DistributedScheduleStatus.SCHEDULED, schedule_id=schedule_id
                )
            sched.version += 1
            self.repository.save_schedule(sched, expected_version=expected_v)
            self.audit.record(
                schedule_id=schedule_id,
                worker_node_id=sched.target_worker_id,
                event_type="dist_sched.resumed",
                decision="ALLOW",
                reason_code=sched.status.value,
                actor=actor,
                details="Schedule resumed by Hub.",
            )
            return sched

    def update_schedule(
        self,
        schedule_id: str,
        *,
        name: Optional[str] = None,
        description: Optional[str] = None,
        run_at: Optional[datetime] = None,
        misfire_policy: Optional[DistributedMisfirePolicy] = None,
        timezone_name: Optional[str] = None,
        actor: str = "hub_user",
        caller_role: str = "HUB",
        sender_node_id: Optional[str] = None,
    ) -> DistributedSchedule:
        """Update eligible non-terminal schedule properties with optimistic version check."""
        self.policy.validate_hub_actor(caller_role=caller_role, sender_node_id=sender_node_id)
        with self._lock:
            sched = self.get_schedule(schedule_id)
            if sched.status in TERMINAL_DISTRIBUTED_SCHEDULE_STATUSES:
                raise DistributedScheduleValidationError(
                    f"Cannot update terminal schedule '{schedule_id}' ({sched.status.value})."
                )
            expected_v = sched.version
            if name is not None:
                if not name.strip():
                    raise DistributedScheduleValidationError("Updated name cannot be empty.")
                sched.name = name.strip()
            if description is not None:
                sched.description = description.strip()
            if timezone_name is not None:
                sched.timezone_name = TimezoneService.normalize_timezone_name(timezone_name)
            if misfire_policy is not None:
                sched.misfire_policy = misfire_policy
            if run_at is not None and sched.schedule_type == ScheduleType.ONE_TIME:
                if run_at.tzinfo is None:
                    resolved = TimezoneService.resolve_local_datetime(
                        run_at, sched.timezone_name, nonexistent_policy="shift_forward"
                    )
                    utc_dt = resolved.utc_datetime
                else:
                    utc_dt = run_at.astimezone(timezone.utc)
                sched.scheduled_for_utc = utc_dt.timestamp()
                sched.next_run_utc = utc_dt.timestamp()
            sched.validate()
            sched.version += 1
            self.repository.save_schedule(sched, expected_version=expected_v)
            self.audit.record(
                schedule_id=schedule_id,
                worker_node_id=sched.target_worker_id,
                event_type="dist_sched.updated",
                decision="ALLOW",
                reason_code="UPDATED",
                actor=actor,
                details=f"Schedule updated to v{sched.version}.",
            )
            return sched

    def cancel_schedule(
        self,
        schedule_id: str,
        *,
        reason: str = "Cancelled by Hub owner",
        actor: str = "hub_user",
        caller_role: str = "HUB",
        sender_node_id: Optional[str] = None,
    ) -> DistributedSchedule:
        """Cancel a Hub schedule and optionally propagate SCHEDULE_CANCEL to active remote occurrence."""
        self.policy.validate_hub_actor(caller_role=caller_role, sender_node_id=sender_node_id)
        with self._lock:
            sched = self.get_schedule(schedule_id)
            if sched.status == DistributedScheduleStatus.CANCELLED:
                return sched
            expected_v = sched.version
            sched.status = self.state_machine.transition_schedule(
                sched.status, DistributedScheduleStatus.CANCELLED, schedule_id=schedule_id
            )
            sched.next_run_utc = None
            sched.version += 1
            self.repository.save_schedule(sched, expected_version=expected_v)

            # Cancel non-terminal occurrences & send wire cancellation if in-flight on worker
            for occ in self.repository.list_occurrences(schedule_id=schedule_id, limit=50):
                if occ.status == DistributedOccurrenceStatus.NOT_DISPATCHED:
                    occ.status = DistributedOccurrenceStatus.CANCELLED
                    occ.error_message = reason
                    occ.completed_at_utc = time.time()
                    self.repository.save_occurrence(occ)
                elif occ.status in (
                    DistributedOccurrenceStatus.DISPATCH_PENDING,
                    DistributedOccurrenceStatus.RECEIPT_RECEIVED,
                    DistributedOccurrenceStatus.RUNNING,
                ) and occ.remote_task_id and self.dispatcher._send_cancel_fn is not None:
                    try:
                        c_msg = ScheduleCancelMessage(
                            hub_id=self.hub_id,
                            worker_node_id=sched.target_worker_id,
                            schedule_id=schedule_id,
                            occurrence_id=occ.occurrence_id,
                            remote_task_id=occ.remote_task_id,
                            reason=reason,
                        )
                        ack = self.dispatcher._send_cancel_fn(sched.target_worker_id, c_msg)
                        if ack.cancelled:
                            occ.status = DistributedOccurrenceStatus.CANCELLED
                            occ.completed_at_utc = time.time()
                            occ.outcome_summary = ack.message or reason
                            self.repository.save_occurrence(occ)
                    except Exception:
                        pass

            self.audit.record(
                schedule_id=schedule_id,
                worker_node_id=sched.target_worker_id,
                event_type="dist_sched.cancelled",
                decision="ALLOW",
                reason_code="CANCELLED",
                actor=actor,
                details=reason,
            )
            return sched

    def _record_non_run_occurrence(
        self,
        sched: DistributedSchedule,
        ts_dt: datetime,
        *,
        status: DistributedOccurrenceStatus,
        reason: str,
    ) -> None:
        utc_ts = ts_dt.timestamp()
        idem_key = build_occurrence_idempotency_key(sched.schedule_id, utc_ts)
        local_dt = TimezoneService.utc_to_local(utc_ts, sched.timezone_name)
        occ = DistributedScheduledOccurrence(
            schedule_id=sched.schedule_id,
            schedule_version=sched.version,
            hub_id=sched.hub_id,
            target_worker_id=sched.target_worker_id,
            capability_id=sched.capability_id,
            arguments=dict(sched.arguments),
            args_digest=sched.args_digest,
            idempotency_key=idem_key,
            scheduled_for_utc=utc_ts,
            scheduled_local_iso=local_dt.isoformat(),
            timezone_name=sched.timezone_name,
            status=status,
            is_misfire=True,
            misfire_policy_applied=sched.misfire_policy.value,
            error_message=reason,
            outcome_summary=reason,
            completed_at_utc=time.time(),
        )
        if self.repository.try_claim_occurrence(occ):
            self.audit.record(
                schedule_id=sched.schedule_id,
                occurrence_id=occ.occurrence_id,
                worker_node_id=sched.target_worker_id,
                event_type=f"dist_sched.occurrence_{status.value.lower()}",
                decision="ALLOW",
                reason_code=sched.misfire_policy.value,
                details=reason,
            )

    def _advance_next_run(
        self,
        sched: DistributedSchedule,
        next_future_utc: Optional[datetime],
    ) -> None:
        if sched.schedule_type == ScheduleType.ONE_TIME:
            sched.next_run_utc = None
        else:
            if next_future_utc is None or (
                sched.expires_at_utc is not None and next_future_utc.timestamp() > float(sched.expires_at_utc)
            ):
                sched.next_run_utc = None
            else:
                sched.next_run_utc = next_future_utc.timestamp()
        self.repository.save_schedule(sched)

    def tick(self, *, now_utc: Optional[datetime] = None) -> List[DistributedDispatchResult]:
        """Deterministically evaluate due/expired distributed schedules and dispatch claimed runs once."""
        if not self.config.enabled:
            return []

        stopped, _ = self.policy._is_emergency_stopped_or_unknown()
        if stopped:
            return []

        cur = now_utc or self.clock()
        cur = cur.replace(tzinfo=timezone.utc) if cur.tzinfo is None else cur.astimezone(timezone.utc)
        cur_ts = cur.timestamp()

        results: List[DistributedDispatchResult] = []
        with self._lock:
            # First expire any active future/overdue schedules past expires_at_utc
            for s in self.repository.list_schedules(limit=500):
                if s.status in (DistributedScheduleStatus.SCHEDULED, DistributedScheduleStatus.DUE):
                    if s.expires_at_utc is not None and cur_ts > float(s.expires_at_utc):
                        s.status = self.state_machine.transition_schedule(
                            s.status, DistributedScheduleStatus.EXPIRED, schedule_id=s.schedule_id
                        )
                        s.next_run_utc = None
                        self.repository.save_schedule(s)
                        self.audit.record(
                            schedule_id=s.schedule_id,
                            worker_node_id=s.target_worker_id,
                            event_type="dist_sched.expired",
                            decision="DENY",
                            reason_code="SCHEDULE_EXPIRED",
                            details="Schedule deadline passed before execution.",
                        )

            due_schedules = self.repository.get_due_schedules(cur_ts)
            for sched in due_schedules:
                stopped, _ = self.policy._is_emergency_stopped_or_unknown()
                if stopped:
                    break

                # Enforce execution limit prior to claiming
                if sched.execution_limit is not None and sched.execution_count >= sched.execution_limit:
                    sched.status = self.state_machine.transition_schedule(
                        sched.status, DistributedScheduleStatus.COMPLETED, schedule_id=sched.schedule_id
                    )
                    sched.next_run_utc = None
                    self.repository.save_schedule(sched)
                    continue

                decision = self.recovery.evaluate_misfire(sched, cur)

                for exp_dt in decision.expired_timestamps_utc:
                    self._record_non_run_occurrence(
                        sched, exp_dt, status=DistributedOccurrenceStatus.EXPIRED, reason=decision.reason
                    )
                    sched.missed_count += 1
                    sched.status = DistributedScheduleStatus.EXPIRED

                for skip_dt in decision.skipped_timestamps_utc:
                    self._record_non_run_occurrence(
                        sched, skip_dt, status=DistributedOccurrenceStatus.SKIPPED, reason=decision.reason
                    )
                    sched.missed_count += 1

                # Advance next_run BEFORE dispatch so duplicate ticks cannot claim same timestamp
                if sched.status == DistributedScheduleStatus.EXPIRED:
                    sched.next_run_utc = None
                    self.repository.save_schedule(sched)
                    continue

                self._advance_next_run(sched, decision.next_future_utc)

                if not decision.run_timestamps_utc:
                    if sched.schedule_type == ScheduleType.ONE_TIME and decision.expired_timestamps_utc:
                        sched.status = DistributedScheduleStatus.EXPIRED
                    elif sched.next_run_utc is None and sched.schedule_type == ScheduleType.RECURRING:
                        sched.status = DistributedScheduleStatus.EXPIRED
                    self.repository.save_schedule(sched)
                    continue

                for run_dt in decision.run_timestamps_utc:
                    utc_ts = run_dt.timestamp()
                    local_dt = TimezoneService.utc_to_local(utc_ts, sched.timezone_name)
                    idem_key = build_occurrence_idempotency_key(sched.schedule_id, utc_ts)
                    occ = DistributedScheduledOccurrence(
                        schedule_id=sched.schedule_id,
                        schedule_version=sched.version,
                        hub_id=sched.hub_id,
                        target_worker_id=sched.target_worker_id,
                        capability_id=sched.capability_id,
                        arguments=dict(sched.arguments),
                        args_digest=sched.args_digest,
                        idempotency_key=idem_key,
                        scheduled_for_utc=utc_ts,
                        scheduled_local_iso=local_dt.isoformat(),
                        timezone_name=sched.timezone_name,
                        status=DistributedOccurrenceStatus.NOT_DISPATCHED,
                        max_retries=sched.retry_policy.max_retries,
                        is_misfire=((cur_ts - utc_ts) > self.config.grace_window_seconds),
                        misfire_policy_applied=sched.misfire_policy.value if decision.reason else "",
                    )
                    if not self.repository.try_claim_occurrence(occ):
                        continue

                    # Transition schedule DISPATCHING before remote send
                    sched.status = self.state_machine.transition_schedule(
                        sched.status, DistributedScheduleStatus.DISPATCHING, schedule_id=sched.schedule_id
                    )
                    self.repository.save_schedule(sched)

                    ap_ctx = (
                        self._occurrence_approvals.pop(occ.occurrence_id, None)
                        or self._schedule_approvals.get(sched.schedule_id)
                    )
                    res = self.dispatcher.dispatch_occurrence(
                        sched, occ, now_utc=cur, approval_context=ap_ctx
                    )
                    results.append(res)

                    fresh_sched = self.repository.get_schedule(sched.schedule_id) or sched
                    fresh_sched.last_run_utc = occ.dispatched_at_utc or cur_ts
                    fresh_sched.last_occurrence_id = occ.occurrence_id
                    fresh_sched.last_remote_task_id = res.remote_task_id
                    fresh_sched.execution_count += 1
                    if not res.success:
                        fresh_sched.failure_count += 1
                        fresh_sched.last_error = res.error_message
                    else:
                        fresh_sched.last_error = None

                    if fresh_sched.status not in (
                        DistributedScheduleStatus.CANCELLED,
                        DistributedScheduleStatus.PAUSED,
                        DistributedScheduleStatus.EXPIRED,
                    ):
                        if res.occurrence_status == DistributedOccurrenceStatus.UNKNOWN_OUTCOME:
                            fresh_sched.status = DistributedScheduleStatus.UNKNOWN_OUTCOME
                        elif fresh_sched.schedule_type == ScheduleType.RECURRING and fresh_sched.next_run_utc is not None and (
                            fresh_sched.execution_limit is None or fresh_sched.execution_count < fresh_sched.execution_limit
                        ):
                            fresh_sched.status = DistributedScheduleStatus.SCHEDULED
                        elif res.success:
                            fresh_sched.status = DistributedScheduleStatus.COMPLETED
                            fresh_sched.next_run_utc = None
                        elif res.occurrence_status == DistributedOccurrenceStatus.EXPIRED:
                            fresh_sched.status = DistributedScheduleStatus.EXPIRED
                            fresh_sched.next_run_utc = None
                        elif res.occurrence_status == DistributedOccurrenceStatus.CANCELLED:
                            fresh_sched.status = DistributedScheduleStatus.CANCELLED
                            fresh_sched.next_run_utc = None
                        else:
                            fresh_sched.status = DistributedScheduleStatus.FAILED
                            fresh_sched.next_run_utc = None

                    self.repository.save_schedule(fresh_sched)
        return results

    def reconcile_pending(self, *, retry_if_never_received: bool = False) -> List[DistributedDispatchResult]:
        """Reconcile all UNKNOWN_OUTCOME or in-flight occurrences safely without double execution."""
        outcomes: List[DistributedDispatchResult] = []
        for occ in self.repository.list_occurrences_needing_reconciliation():
            outcomes.append(
                self.recovery.reconcile_occurrence(
                    occ.occurrence_id,
                    retry_if_never_received=retry_if_never_received,
                )
            )
        return outcomes

    def on_worker_reconnected(self, worker_node_id: str) -> List[DistributedDispatchResult]:
        """Safe reconnect handler: reconciles UNKNOWN_OUTCOME ONLY; never blindly runs missed tasks."""
        outcomes: List[DistributedDispatchResult] = []
        for occ in self.repository.list_occurrences_needing_reconciliation():
            if occ.target_worker_id == worker_node_id:
                outcomes.append(
                    self.recovery.reconcile_occurrence(
                        occ.occurrence_id,
                        retry_if_never_received=False,
                    )
                )
        return outcomes
