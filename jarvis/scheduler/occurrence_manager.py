"""Occurrence creation, state progression, skipped recording, and crash reconciliation."""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from jarvis.scheduler.idempotency import IdempotencyGuard
from jarvis.scheduler.models import (
    OccurrenceState,
    ScheduleOccurrence,
    ScheduleRecord,
)
from jarvis.scheduler.schedule_events import ScheduleEventEmitter, ScheduleEventType
from jarvis.scheduler.schedule_repository import ScheduleRepository
from jarvis.scheduler.schedule_state_machine import ScheduleStateMachine
from jarvis.scheduler.timezone_service import TimezoneService

logger = logging.getLogger("jarvis.scheduler.occurrence_manager")


class OccurrenceManager:
    """Manages individual scheduled occurrence lifecycles independently from schedule state."""

    def __init__(
        self,
        repository: ScheduleRepository,
        idempotency: IdempotencyGuard,
        events: ScheduleEventEmitter,
        state_machine: Optional[ScheduleStateMachine] = None,
    ) -> None:
        self.repository = repository
        self.idempotency = idempotency
        self.events = events
        self.state_machine = state_machine or ScheduleStateMachine()

    def build_occurrence(
        self,
        schedule: ScheduleRecord,
        scheduled_for_utc: datetime,
        is_missed: bool = False,
        missed_reason: Optional[str] = None,
    ) -> ScheduleOccurrence:
        """Instantiate an occurrence object with canonical UTC, local ISO, and idempotency key."""
        utc_ts = scheduled_for_utc.timestamp()
        local_dt = TimezoneService.utc_to_local(utc_ts, schedule.timezone_name)
        idem_key = self.idempotency.build_idempotency_key(schedule.schedule_id, utc_ts)

        occ = ScheduleOccurrence(
            occurrence_id=f"occ_{uuid.uuid4().hex[:12]}",
            schedule_id=schedule.schedule_id,
            schedule_version=schedule.version,
            idempotency_key=idem_key,
            scheduled_for_utc=utc_ts,
            scheduled_local_iso=local_dt.isoformat(),
            timezone_name=schedule.timezone_name,
            state=OccurrenceState.DUE,
            is_missed=is_missed,
            missed_reason=missed_reason,
            plan_id=schedule.linked_plan_id,
            plan_version=schedule.linked_plan_version,
            approval_required=schedule.requires_approval,
        )
        return occ

    def record_skipped_occurrence(
        self,
        schedule: ScheduleRecord,
        scheduled_for_utc: datetime,
        reason: str,
    ) -> Optional[ScheduleOccurrence]:
        """Persist a SKIPPED occurrence record unless already recorded."""
        utc_ts = scheduled_for_utc.timestamp()
        idem_key = self.idempotency.build_idempotency_key(schedule.schedule_id, utc_ts)
        existing = self.repository.get_occurrence_by_idempotency_key(idem_key)
        if existing:
            return None

        local_dt = TimezoneService.utc_to_local(utc_ts, schedule.timezone_name)
        occ = ScheduleOccurrence(
            occurrence_id=f"occ_{uuid.uuid4().hex[:12]}",
            schedule_id=schedule.schedule_id,
            schedule_version=schedule.version,
            idempotency_key=idem_key,
            scheduled_for_utc=utc_ts,
            scheduled_local_iso=local_dt.isoformat(),
            timezone_name=schedule.timezone_name,
            state=OccurrenceState.SKIPPED,
            is_missed=True,
            missed_reason=reason,
            completed_at=time.time(),
        )
        self.repository.save_occurrence(occ)
        self.events.emit(
            ScheduleEventType.OCCURRENCE_SKIPPED,
            schedule_id=schedule.schedule_id,
            occurrence_id=occ.occurrence_id,
            outcome="SKIPPED",
            metadata={"reason": reason, "scheduled_local": occ.scheduled_local_iso},
        )
        return occ

    def mark_dispatched(
        self,
        occ: ScheduleOccurrence,
        t6_task_id: Optional[str] = None,
        plan_id: Optional[str] = None,
        plan_version: Optional[int] = None,
    ) -> ScheduleOccurrence:
        occ.state = self.state_machine.transition_occurrence(
            occ.state, OccurrenceState.DISPATCHED, occ.occurrence_id
        )
        occ.dispatched_at = time.time()
        occ.updated_at = occ.dispatched_at
        if t6_task_id:
            occ.t6_task_id = t6_task_id
        if plan_id:
            occ.plan_id = plan_id
        if plan_version is not None:
            occ.plan_version = plan_version
        self.repository.save_occurrence(occ)
        return occ

    def mark_completed(
        self,
        occ: ScheduleOccurrence,
        outcome_summary: str = "Completed",
        t6_task_id: Optional[str] = None,
    ) -> ScheduleOccurrence:
        occ.state = self.state_machine.transition_occurrence(
            occ.state, OccurrenceState.COMPLETED, occ.occurrence_id
        )
        occ.completed_at = time.time()
        occ.updated_at = occ.completed_at
        occ.outcome_summary = outcome_summary
        if t6_task_id:
            occ.t6_task_id = t6_task_id
        self.repository.save_occurrence(occ)
        return occ

    def mark_failed(
        self,
        occ: ScheduleOccurrence,
        error_message: str,
        t6_task_id: Optional[str] = None,
    ) -> ScheduleOccurrence:
        occ.state = self.state_machine.transition_occurrence(
            occ.state, OccurrenceState.FAILED, occ.occurrence_id
        )
        occ.completed_at = time.time()
        occ.updated_at = occ.completed_at
        occ.error_message = error_message
        if t6_task_id:
            occ.t6_task_id = t6_task_id
        self.repository.save_occurrence(occ)
        return occ

    def mark_unknown_outcome(
        self,
        occ: ScheduleOccurrence,
        reason: str,
    ) -> ScheduleOccurrence:
        occ.state = self.state_machine.transition_occurrence(
            occ.state, OccurrenceState.UNKNOWN_OUTCOME, occ.occurrence_id
        )
        occ.updated_at = time.time()
        occ.error_message = reason
        self.repository.save_occurrence(occ)
        return occ

    def reconcile_interrupted_occurrences(self) -> List[ScheduleOccurrence]:
        """Conservatively reconcile occurrences left in QUEUED or DISPATCHED across crashes."""
        reconciled: List[ScheduleOccurrence] = []
        for state in (OccurrenceState.QUEUED, OccurrenceState.DISPATCHED):
            in_flight = self.repository.list_occurrences(state=state, limit=100)
            for occ in in_flight:
                if state == OccurrenceState.DISPATCHED:
                    # Crash happened after dispatch -> external side effect uncertainty
                    self.mark_unknown_outcome(
                        occ,
                        "Application crashed or stopped after dispatch; outcome cannot be verified automatically.",
                    )
                else:
                    # Still QUEUED before dispatch started -> mark FAILED cleanly without blind replay
                    self.mark_failed(
                        occ,
                        "Application interrupted while occurrence was queued prior to dispatch.",
                    )
                self.events.emit(
                    ScheduleEventType.RECOVERY_PERFORMED,
                    schedule_id=occ.schedule_id,
                    occurrence_id=occ.occurrence_id,
                    t6_task_id=occ.t6_task_id,
                    outcome=occ.state.value,
                    metadata={"previous_state": state.value},
                )
                reconciled.append(occ)
        return reconciled
