"""Public high-level SchedulerService API for creating, editing, querying, and managing schedules."""

from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.execution.execution_manager import ExecutionManager
from jarvis.memory.database import DatabaseManager
from jarvis.planner.models import PlanStatus, StepRiskLevel, TaskPlan
from jarvis.planner.task_planner import TaskPlanner
from jarvis.scheduler.exceptions import (
    InvalidScheduleError,
    ScheduleNotFoundError,
)
from jarvis.scheduler.idempotency import IdempotencyGuard
from jarvis.scheduler.missed_run_policy import MissedRunEvaluator
from jarvis.scheduler.models import (
    MissedRunPolicyType,
    RecurrenceRule,
    ScheduleOccurrence,
    ScheduleRecord,
    ScheduleRiskTier,
    ScheduleState,
    ScheduleType,
)
from jarvis.scheduler.occurrence_manager import OccurrenceManager
from jarvis.scheduler.recurrence import RecurrenceEngine
from jarvis.scheduler.schedule_dispatcher import DispatchOutcome, ScheduleDispatcher
from jarvis.scheduler.schedule_events import ScheduleEvent, ScheduleEventEmitter, ScheduleEventType
from jarvis.scheduler.schedule_policy import SchedulePolicy, SchedulePolicyConfig
from jarvis.scheduler.schedule_repository import ScheduleRepository
from jarvis.scheduler.schedule_state_machine import ScheduleStateMachine
from jarvis.scheduler.scheduler_engine import SchedulerEngine
from jarvis.scheduler.timezone_service import TimezoneService

logger = logging.getLogger("jarvis.scheduler.service")


class SchedulerService:
    """Facade coordinating persistent scheduling, lifecycle, T5 planning, and T6 execution."""

    def __init__(
        self,
        db: DatabaseManager,
        planner: TaskPlanner,
        execution_manager: ExecutionManager,
        policy_config: Optional[SchedulePolicyConfig] = None,
        emergency_stop: Optional[EmergencyStop] = None,
        on_reminder_due: Optional[Callable[[Dict[str, Any]], None]] = None,
        clock: Optional[Callable[[], datetime]] = None,
        authorization_service: Optional[Any] = None,
    ) -> None:
        self.db = db
        self.planner = planner
        self.execution_manager = execution_manager
        self.policy = SchedulePolicy(policy_config)
        self.emergency_stop = emergency_stop or EmergencyStop()
        self.clock = clock or (lambda: datetime.now(timezone.utc))

        self.repository = ScheduleRepository(self.db)
        self.events = ScheduleEventEmitter(on_persist=self.repository.save_event)
        self.state_machine = ScheduleStateMachine()
        self.recurrence = RecurrenceEngine(
            min_interval_seconds=self.policy.config.min_interval_seconds
        )
        self.missed_evaluator = MissedRunEvaluator(
            recurrence_engine=self.recurrence,
            global_max_catch_up=self.policy.config.max_catch_up_limit,
            grace_window_seconds=self.policy.config.grace_window_seconds,
        )
        self.idempotency = IdempotencyGuard(self.repository, self.events)
        self.occurrence_manager = OccurrenceManager(
            self.repository, self.idempotency, self.events, self.state_machine
        )
        self.dispatcher = ScheduleDispatcher(
            planner=self.planner,
            execution_manager=self.execution_manager,
            policy=self.policy,
            occurrence_manager=self.occurrence_manager,
            events=self.events,
            emergency_stop=self.emergency_stop,
            on_reminder_due=on_reminder_due,
            authorization_service=authorization_service,
        )
        self.engine = SchedulerEngine(
            repository=self.repository,
            recurrence=self.recurrence,
            missed_run_evaluator=self.missed_evaluator,
            idempotency=self.idempotency,
            occurrence_manager=self.occurrence_manager,
            dispatcher=self.dispatcher,
            policy=self.policy,
            events=self.events,
            state_machine=self.state_machine,
            emergency_stop=self.emergency_stop,
            clock=self.clock,
        )

    # -------------------------------------------------------------------------
    # Lifecycle Controls
    # -------------------------------------------------------------------------

    def start(self) -> bool:
        return self.engine.start()

    def stop(self, timeout: float = 5.0) -> None:
        self.engine.stop(timeout=timeout)

    def tick(
        self,
        now_utc: Optional[datetime] = None,
        dispatch_async: bool = False,
    ) -> List[DispatchOutcome]:
        return self.engine.tick(now_utc=now_utc, dispatch_async=dispatch_async)

    # -------------------------------------------------------------------------
    # Creation & Modification
    # -------------------------------------------------------------------------

    def create_one_time_schedule(
        self,
        name: str,
        objective: str,
        run_at: datetime,
        timezone_name: str = "LOCAL",
        action_type: str = "plan",
        tool_name: Optional[str] = None,
        tool_input: Optional[Dict[str, Any]] = None,
        linked_plan: Optional[TaskPlan] = None,
        missed_run_policy: MissedRunPolicyType = MissedRunPolicyType.SKIP_MISSED,
        description: str = "",
        requires_approval: Optional[bool] = None,
    ) -> ScheduleRecord:
        """Create and persist a validated one-time future schedule."""
        now_utc = self.clock()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)

        if not name or not name.strip():
            raise InvalidScheduleError("Schedule name cannot be empty.")
        if not objective or not objective.strip():
            raise InvalidScheduleError("Schedule objective cannot be empty.")

        canonical_tz = TimezoneService.normalize_timezone_name(timezone_name)
        if run_at.tzinfo is None:
            resolved = TimezoneService.resolve_local_datetime(
                run_at, canonical_tz, nonexistent_policy="shift_forward"
            )
            target_utc = resolved.utc_datetime
        else:
            target_utc = run_at.astimezone(timezone.utc)

        if target_utc.timestamp() < (now_utc.timestamp() - self.policy.config.max_past_tolerance_seconds):
            raise InvalidScheduleError(
                f"Cannot create one-time schedule in the past ({target_utc.isoformat()})."
            )

        # Pre-check objective & tool safety before invoking T5 planner
        self.policy._check_objective_and_tool_safety(
            ScheduleRecord(name=name, objective=objective, tool_name=tool_name)
        )

        risk_tier, plan_approval, plan_json, plan_id, plan_ver = self._evaluate_plan_and_risk(
            action_type=action_type,
            objective=objective,
            tool_name=tool_name,
            linked_plan=linked_plan,
        )

        effective_approval = plan_approval if requires_approval is None else (requires_approval or plan_approval)
        if risk_tier in (ScheduleRiskTier.HIGH, ScheduleRiskTier.CRITICAL):
            effective_approval = True

        sched = ScheduleRecord(
            schedule_id=f"sched_{uuid.uuid4().hex[:10]}",
            name=name.strip(),
            description=description.strip(),
            schedule_type=ScheduleType.ONE_TIME,
            status=ScheduleState.ACTIVE,
            objective=objective.strip(),
            action_type=action_type,
            tool_name=tool_name,
            tool_input=dict(tool_input or {}),
            linked_plan_id=plan_id,
            linked_plan_json=plan_json,
            linked_plan_version=plan_ver,
            recurrence_rule=None,
            timezone_name=canonical_tz,
            windows_timezone=timezone_name if timezone_name != canonical_tz else None,
            missed_run_policy=missed_run_policy,
            max_catch_up=1,
            risk_tier=risk_tier,
            requires_approval=effective_approval,
            next_run_utc=target_utc.timestamp(),
            created_at=now_utc.timestamp(),
            updated_at=now_utc.timestamp(),
        )

        active_count = self.repository.count_active_schedules()
        self.policy.validate_schedule_creation(sched, active_count)
        self.repository.save_schedule(sched)

        self.events.emit(
            ScheduleEventType.SCHEDULE_CREATED,
            schedule_id=sched.schedule_id,
            outcome="CREATED",
            metadata={
                "type": sched.schedule_type.value,
                "timezone": sched.timezone_name,
                "next_run_utc": target_utc.isoformat(),
                "risk_tier": sched.risk_tier.value,
            },
        )
        return sched

    def create_recurring_schedule(
        self,
        name: str,
        objective: str,
        recurrence_rule: RecurrenceRule,
        timezone_name: str = "LOCAL",
        action_type: str = "plan",
        tool_name: Optional[str] = None,
        tool_input: Optional[Dict[str, Any]] = None,
        linked_plan: Optional[TaskPlan] = None,
        missed_run_policy: MissedRunPolicyType = MissedRunPolicyType.SKIP_MISSED,
        max_catch_up: int = 3,
        description: str = "",
        requires_approval: Optional[bool] = None,
        start_from_utc: Optional[datetime] = None,
    ) -> ScheduleRecord:
        """Create and persist a validated recurring schedule with bounded rules."""
        now_utc = start_from_utc or self.clock()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)

        if not name or not name.strip():
            raise InvalidScheduleError("Schedule name cannot be empty.")
        if not objective or not objective.strip():
            raise InvalidScheduleError("Schedule objective cannot be empty.")

        canonical_tz = TimezoneService.normalize_timezone_name(timezone_name)
        self.recurrence.validate_rule(recurrence_rule, canonical_tz)

        next_dt = self.recurrence.compute_next_occurrence(
            rule=recurrence_rule,
            timezone_name=canonical_tz,
            after_utc=now_utc,
            execution_count=0,
            inclusive=False,
        )
        if not next_dt:
            raise InvalidScheduleError(
                "Recurrence rule yields no valid future occurrences (check end_date or max_executions)."
            )

        # Pre-check objective & tool safety before invoking T5 planner
        self.policy._check_objective_and_tool_safety(
            ScheduleRecord(name=name, objective=objective, tool_name=tool_name)
        )

        risk_tier, plan_approval, plan_json, plan_id, plan_ver = self._evaluate_plan_and_risk(
            action_type=action_type,
            objective=objective,
            tool_name=tool_name,
            linked_plan=linked_plan,
        )

        effective_approval = plan_approval if requires_approval is None else (requires_approval or plan_approval)
        if risk_tier in (ScheduleRiskTier.HIGH, ScheduleRiskTier.CRITICAL):
            effective_approval = True

        # Safe default: never allow CATCH_UP_BOUNDED on non-LOW risk schedules automatically
        eff_missed_policy = missed_run_policy
        if risk_tier != ScheduleRiskTier.LOW and missed_run_policy == MissedRunPolicyType.CATCH_UP_BOUNDED:
            eff_missed_policy = MissedRunPolicyType.SKIP_MISSED

        sched = ScheduleRecord(
            schedule_id=f"sched_{uuid.uuid4().hex[:10]}",
            name=name.strip(),
            description=description.strip(),
            schedule_type=ScheduleType.RECURRING,
            status=ScheduleState.ACTIVE,
            objective=objective.strip(),
            action_type=action_type,
            tool_name=tool_name,
            tool_input=dict(tool_input or {}),
            linked_plan_id=plan_id,
            linked_plan_json=plan_json,
            linked_plan_version=plan_ver,
            recurrence_rule=recurrence_rule,
            timezone_name=canonical_tz,
            windows_timezone=timezone_name if timezone_name != canonical_tz else None,
            missed_run_policy=eff_missed_policy,
            max_catch_up=min(max_catch_up, self.policy.config.max_catch_up_limit),
            risk_tier=risk_tier,
            requires_approval=effective_approval,
            next_run_utc=next_dt.timestamp(),
            end_date_utc=recurrence_rule.end_date_utc,
            execution_limit=recurrence_rule.max_executions,
            created_at=now_utc.timestamp(),
            updated_at=now_utc.timestamp(),
        )

        active_count = self.repository.count_active_schedules()
        self.policy.validate_schedule_creation(sched, active_count)
        self.repository.save_schedule(sched)

        self.events.emit(
            ScheduleEventType.SCHEDULE_CREATED,
            schedule_id=sched.schedule_id,
            outcome="CREATED",
            metadata={
                "type": sched.schedule_type.value,
                "frequency": recurrence_rule.frequency.value,
                "timezone": sched.timezone_name,
                "next_run_utc": next_dt.isoformat(),
                "risk_tier": sched.risk_tier.value,
            },
        )
        return sched

    def edit_schedule(
        self,
        schedule_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
        objective: Optional[str] = None,
        timezone_name: Optional[str] = None,
        recurrence_rule: Optional[RecurrenceRule] = None,
        run_at: Optional[datetime] = None,
        missed_run_policy: Optional[MissedRunPolicyType] = None,
        max_catch_up: Optional[int] = None,
    ) -> ScheduleRecord:
        """Edit schedule configuration atomically, incrementing version and recalculating next run."""
        sched = self.get_schedule(schedule_id)
        now_utc = self.clock()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)

        if name is not None:
            if not name.strip():
                raise InvalidScheduleError("Schedule name cannot be empty.")
            sched.name = name.strip()
        if description is not None:
            sched.description = description.strip()
        if objective is not None:
            if not objective.strip():
                raise InvalidScheduleError("Schedule objective cannot be empty.")
            sched.objective = objective.strip()
            # Clear stale linked plan snapshot when objective changes
            sched.linked_plan_json = None
            sched.linked_plan_id = None
            sched.linked_plan_version += 1
        if timezone_name is not None:
            sched.timezone_name = TimezoneService.normalize_timezone_name(timezone_name)
        if missed_run_policy is not None:
            sched.missed_run_policy = missed_run_policy
        if max_catch_up is not None:
            sched.max_catch_up = max_catch_up

        if recurrence_rule is not None:
            self.recurrence.validate_rule(recurrence_rule, sched.timezone_name)
            sched.recurrence_rule = recurrence_rule
            sched.schedule_type = ScheduleType.RECURRING
            sched.end_date_utc = recurrence_rule.end_date_utc
            sched.execution_limit = recurrence_rule.max_executions
            next_dt = self.recurrence.compute_next_occurrence(
                rule=recurrence_rule,
                timezone_name=sched.timezone_name,
                after_utc=now_utc,
                execution_count=sched.execution_count,
                inclusive=False,
            )
            sched.next_run_utc = next_dt.timestamp() if next_dt else None
        elif run_at is not None:
            if run_at.tzinfo is None:
                res = TimezoneService.resolve_local_datetime(run_at, sched.timezone_name)
                target_utc = res.utc_datetime
            else:
                target_utc = run_at.astimezone(timezone.utc)
            if target_utc.timestamp() < (now_utc.timestamp() - self.policy.config.max_past_tolerance_seconds):
                raise InvalidScheduleError("Cannot reschedule one-time task into the past.")
            sched.next_run_utc = target_utc.timestamp()
        elif timezone_name is not None and sched.schedule_type == ScheduleType.RECURRING and sched.recurrence_rule:
            next_dt = self.recurrence.compute_next_occurrence(
                rule=sched.recurrence_rule,
                timezone_name=sched.timezone_name,
                after_utc=now_utc,
                execution_count=sched.execution_count,
                inclusive=False,
            )
            sched.next_run_utc = next_dt.timestamp() if next_dt else None

        sched.version += 1
        sched.updated_at = now_utc.timestamp()
        self.policy.validate_schedule_creation(sched, max(0, self.repository.count_active_schedules() - 1))
        self.repository.save_schedule(sched)

        self.events.emit(
            ScheduleEventType.SCHEDULE_EDITED,
            schedule_id=sched.schedule_id,
            outcome="UPDATED",
            metadata={"version": sched.version, "timezone": sched.timezone_name},
        )
        return sched

    # -------------------------------------------------------------------------
    # State Transitions
    # -------------------------------------------------------------------------

    def pause_schedule(self, schedule_id: str) -> ScheduleRecord:
        sched = self.get_schedule(schedule_id)
        sched.status = self.state_machine.transition_schedule(sched.status, ScheduleState.PAUSED, schedule_id)
        sched.updated_at = time.time()
        self.repository.save_schedule(sched)
        self.events.emit(ScheduleEventType.SCHEDULE_PAUSED, schedule_id=schedule_id, outcome="PAUSED")
        return sched

    def resume_schedule(self, schedule_id: str) -> ScheduleRecord:
        sched = self.get_schedule(schedule_id)
        now_utc = self.clock()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)

        sched.status = self.state_machine.transition_schedule(sched.status, ScheduleState.ACTIVE, schedule_id)
        # Advance stale past next_run_utc if SKIP_MISSED is configured
        if (
            sched.schedule_type == ScheduleType.RECURRING
            and sched.recurrence_rule
            and sched.missed_run_policy == MissedRunPolicyType.SKIP_MISSED
            and sched.next_run_utc is not None
            and sched.next_run_utc < now_utc.timestamp()
        ):
            nxt = self.recurrence.compute_next_occurrence(
                sched.recurrence_rule, sched.timezone_name, now_utc, sched.execution_count
            )
            sched.next_run_utc = nxt.timestamp() if nxt else None

        sched.updated_at = now_utc.timestamp()
        self.repository.save_schedule(sched)
        self.events.emit(ScheduleEventType.SCHEDULE_RESUMED, schedule_id=schedule_id, outcome="ACTIVE")
        return sched

    def disable_schedule(self, schedule_id: str) -> ScheduleRecord:
        sched = self.get_schedule(schedule_id)
        sched.status = self.state_machine.transition_schedule(sched.status, ScheduleState.DISABLED, schedule_id)
        sched.updated_at = time.time()
        self.repository.save_schedule(sched)
        self.events.emit(ScheduleEventType.SCHEDULE_DISABLED, schedule_id=schedule_id, outcome="DISABLED")
        return sched

    def enable_schedule(self, schedule_id: str) -> ScheduleRecord:
        return self.resume_schedule(schedule_id)

    def delete_schedule(self, schedule_id: str) -> bool:
        self.get_schedule(schedule_id)  # Ensure exists
        deleted = self.repository.delete_schedule(schedule_id)
        if deleted:
            self.events.emit(ScheduleEventType.SCHEDULE_DELETED, schedule_id=schedule_id, outcome="DELETED")
        return deleted

    # -------------------------------------------------------------------------
    # Queries & History
    # -------------------------------------------------------------------------

    def get_schedule(self, schedule_id: str) -> ScheduleRecord:
        sched = self.repository.get_schedule(schedule_id)
        if not sched:
            raise ScheduleNotFoundError(f"Schedule '{schedule_id}' does not exist.")
        return sched

    def list_schedules(self, status: Optional[ScheduleState] = None, limit: int = 100) -> List[ScheduleRecord]:
        return self.repository.list_schedules(status=status, limit=limit)

    def get_schedule_history(self, schedule_id: str, limit: int = 50) -> List[ScheduleOccurrence]:
        return self.repository.list_occurrences(schedule_id=schedule_id, limit=limit)

    def get_schedule_events(self, schedule_id: Optional[str] = None, limit: int = 100) -> List[ScheduleEvent]:
        return self.repository.list_events(schedule_id=schedule_id, limit=limit)

    # -------------------------------------------------------------------------
    # Risk & T5 Plan Assessment Helper
    # -------------------------------------------------------------------------

    def _evaluate_plan_and_risk(
        self,
        action_type: str,
        objective: str,
        tool_name: Optional[str],
        linked_plan: Optional[TaskPlan],
    ) -> tuple[ScheduleRiskTier, bool, Optional[str], Optional[str], int]:
        """Classify operational risk via T5 Planner / ToolRegistry before saving schedule."""
        if action_type == "reminder" and not linked_plan and not tool_name:
            return ScheduleRiskTier.LOW, False, None, None, 1

        if linked_plan is not None:
            val = self.planner.plan_validator.validate(linked_plan)
            if not val.is_valid:
                raise InvalidScheduleError(f"Provided TaskPlan is invalid: {val.violations}")
            risk = ScheduleRiskTier(linked_plan.risk_summary.overall_risk.value)
            return (
                risk,
                linked_plan.risk_summary.approval_required,
                json.dumps(linked_plan.to_dict()),
                linked_plan.plan_id,
                linked_plan.version,
            )

        if action_type == "tool" and tool_name:
            tdef = self.planner.tool_registry.get(tool_name)
            if not tdef:
                raise InvalidScheduleError(f"Unknown tool '{tool_name}' in ToolRegistry.")
            lvl = tdef.risk_level.value
            if lvl == "critical":
                return ScheduleRiskTier.CRITICAL, True, None, None, 1
            if lvl in ("file_deletion", "system_config"):
                return ScheduleRiskTier.HIGH, True, None, None, 1
            if lvl in ("external_network", "reversible"):
                return ScheduleRiskTier.MEDIUM, tdef.permission_required, None, None, 1
            return ScheduleRiskTier.LOW, tdef.permission_required, None, None, 1

        # Plan objective via T5 TaskPlanner to inspect risk & validity upfront
        plan = self.planner.plan_objective(objective)
        if plan.status in (PlanStatus.INVALID, PlanStatus.UNSUPPORTED):
            violations = plan.validation_result.violations if plan.validation_result else []
            raise InvalidScheduleError(f"Objective cannot be planned safely: {violations}")
        if plan.status == PlanStatus.NEEDS_CLARIFICATION:
            # Allow saving schedule if user requested a custom objective, or reject if unresolvable
            return ScheduleRiskTier.MEDIUM, False, None, None, 1

        risk = ScheduleRiskTier(plan.risk_summary.overall_risk.value)
        return (
            risk,
            plan.risk_summary.approval_required,
            json.dumps(plan.to_dict()),
            plan.plan_id,
            plan.version,
        )
