"""Missed-run policy evaluation for overdue schedules and crash recovery."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional

from jarvis.scheduler.models import (
    MissedRunPolicyType,
    ScheduleRecord,
    ScheduleRiskTier,
    ScheduleType,
)
from jarvis.scheduler.recurrence import RecurrenceEngine

logger = logging.getLogger("jarvis.scheduler.missed_run")


@dataclass
class MissedRunDecision:
    """Explicit outcome of applying a schedule's missed-run policy."""
    run_timestamps_utc: List[datetime] = field(default_factory=list)
    skipped_timestamps_utc: List[datetime] = field(default_factory=list)
    skip_reason: str = ""
    next_future_utc: Optional[datetime] = None


class MissedRunEvaluator:
    """Applies SKIP_MISSED, RUN_ONCE_AFTER_MISSED, or CATCH_UP_BOUNDED safely."""

    def __init__(
        self,
        recurrence_engine: Optional[RecurrenceEngine] = None,
        global_max_catch_up: int = 5,
        grace_window_seconds: float = 60.0,
    ) -> None:
        self.recurrence = recurrence_engine or RecurrenceEngine()
        self.global_max_catch_up = max(1, global_max_catch_up)
        self.grace_window_seconds = max(0.0, grace_window_seconds)

    def evaluate(
        self,
        schedule: ScheduleRecord,
        now_utc: datetime,
    ) -> MissedRunDecision:
        """Evaluate missed occurrences between schedule.next_run_utc and now_utc."""
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        else:
            now_utc = now_utc.astimezone(timezone.utc)

        if schedule.next_run_utc is None:
            return MissedRunDecision()

        due_dt = datetime.fromtimestamp(schedule.next_run_utc, tz=timezone.utc)
        if due_dt > now_utc:
            return MissedRunDecision(next_future_utc=due_dt)

        elapsed = (now_utc - due_dt).total_seconds()
        is_truly_missed = elapsed > self.grace_window_seconds

        # Collect all overdue candidate timestamps
        if schedule.schedule_type == ScheduleType.ONE_TIME:
            overdue_list = [due_dt]
            next_future = None
        else:
            if not schedule.recurrence_rule:
                overdue_list = [due_dt]
                next_future = None
            else:
                overdue_list, next_future = self.recurrence.generate_missed_occurrences(
                    rule=schedule.recurrence_rule,
                    timezone_name=schedule.timezone_name,
                    first_due_utc=due_dt,
                    up_to_utc=now_utc,
                    current_execution_count=schedule.execution_count,
                )

        if not overdue_list:
            return MissedRunDecision(next_future_utc=next_future)

        # If within grace window (only 1 recent occurrence just came due normally)
        if not is_truly_missed and len(overdue_list) == 1:
            return MissedRunDecision(
                run_timestamps_utc=[overdue_list[0]],
                next_future_utc=next_future,
            )

        # Determine effective policy (safety fallback for unsafe non-LOW schedules)
        policy = schedule.missed_run_policy
        if schedule.risk_tier in (ScheduleRiskTier.HIGH, ScheduleRiskTier.CRITICAL) and policy == MissedRunPolicyType.CATCH_UP_BOUNDED:
            logger.warning(
                f"Downgrading CATCH_UP_BOUNDED to SKIP_MISSED for high-risk schedule '{schedule.schedule_id}'."
            )
            policy = MissedRunPolicyType.SKIP_MISSED

        if policy == MissedRunPolicyType.SKIP_MISSED:
            return MissedRunDecision(
                run_timestamps_utc=[],
                skipped_timestamps_utc=overdue_list,
                skip_reason="Missed occurrence skipped per SKIP_MISSED policy.",
                next_future_utc=next_future,
            )

        if policy == MissedRunPolicyType.RUN_ONCE_AFTER_MISSED:
            if schedule.risk_tier == ScheduleRiskTier.CRITICAL:
                return MissedRunDecision(
                    run_timestamps_utc=[],
                    skipped_timestamps_utc=overdue_list,
                    skip_reason="Missed occurrence skipped: CRITICAL risk cannot run unattended after miss.",
                    next_future_utc=next_future,
                )
            # Keep the most recent missed occurrence, skip all older ones
            return MissedRunDecision(
                run_timestamps_utc=[overdue_list[-1]],
                skipped_timestamps_utc=overdue_list[:-1],
                skip_reason="Older missed occurrences superseded per RUN_ONCE_AFTER_MISSED policy.",
                next_future_utc=next_future,
            )

        if policy == MissedRunPolicyType.CATCH_UP_BOUNDED:
            cap = min(max(1, schedule.max_catch_up), self.global_max_catch_up)
            if len(overdue_list) <= cap:
                return MissedRunDecision(
                    run_timestamps_utc=overdue_list,
                    skipped_timestamps_utc=[],
                    next_future_utc=next_future,
                )
            # Execute the latest `cap` bounded occurrences, skip the older backlog
            skipped = overdue_list[:-cap]
            to_run = overdue_list[-cap:]
            return MissedRunDecision(
                run_timestamps_utc=to_run,
                skipped_timestamps_utc=skipped,
                skip_reason=f"Skipped excess missed occurrences beyond CATCH_UP_BOUNDED limit ({cap}).",
                next_future_utc=next_future,
            )

        return MissedRunDecision(
            run_timestamps_utc=[],
            skipped_timestamps_utc=overdue_list,
            skip_reason="Fallback skip for unrecognized missed-run policy.",
            next_future_utc=next_future,
        )
