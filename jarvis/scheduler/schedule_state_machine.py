"""Explicit finite state machines for ScheduleState and OccurrenceState."""

from __future__ import annotations

import logging
from typing import Dict, Set

from jarvis.scheduler.exceptions import ScheduleStateTransitionError
from jarvis.scheduler.models import OccurrenceState, ScheduleState

logger = logging.getLogger("jarvis.scheduler.state_machine")

# Valid transitions for schedule definitions (strictly distinct from T6 TaskState)
SCHEDULE_STATE_TRANSITIONS: Dict[ScheduleState, Set[ScheduleState]] = {
    ScheduleState.ACTIVE: {
        ScheduleState.PAUSED,
        ScheduleState.DISABLED,
        ScheduleState.COMPLETED,
        ScheduleState.EXPIRED,
        ScheduleState.ERROR,
    },
    ScheduleState.PAUSED: {
        ScheduleState.ACTIVE,
        ScheduleState.DISABLED,
        ScheduleState.COMPLETED,
        ScheduleState.EXPIRED,
    },
    ScheduleState.DISABLED: {
        ScheduleState.ACTIVE,
        ScheduleState.EXPIRED,
    },
    ScheduleState.ERROR: {
        ScheduleState.ACTIVE,
        ScheduleState.PAUSED,
        ScheduleState.DISABLED,
        ScheduleState.EXPIRED,
    },
    ScheduleState.COMPLETED: set(),  # Terminal
    ScheduleState.EXPIRED: set(),    # Terminal
}

# Valid transitions for individual occurrences
OCCURRENCE_STATE_TRANSITIONS: Dict[OccurrenceState, Set[OccurrenceState]] = {
    OccurrenceState.PENDING: {
        OccurrenceState.DUE,
        OccurrenceState.SKIPPED,
        OccurrenceState.CANCELLED,
    },
    OccurrenceState.DUE: {
        OccurrenceState.QUEUED,
        OccurrenceState.SKIPPED,
        OccurrenceState.CANCELLED,
        OccurrenceState.FAILED,
    },
    OccurrenceState.QUEUED: {
        OccurrenceState.DISPATCHED,
        OccurrenceState.CANCELLED,
        OccurrenceState.FAILED,
        OccurrenceState.SKIPPED,
    },
    OccurrenceState.DISPATCHED: {
        OccurrenceState.COMPLETED,
        OccurrenceState.FAILED,
        OccurrenceState.UNKNOWN_OUTCOME,
        OccurrenceState.CANCELLED,
    },
    OccurrenceState.COMPLETED: set(),
    OccurrenceState.FAILED: {
        OccurrenceState.QUEUED,  # Explicit manual/bounded retry only
    },
    OccurrenceState.SKIPPED: set(),
    OccurrenceState.UNKNOWN_OUTCOME: {
        OccurrenceState.COMPLETED,
        OccurrenceState.FAILED,
        OccurrenceState.CANCELLED,
    },
    OccurrenceState.CANCELLED: set(),
}


class ScheduleStateMachine:
    """Enforces deterministic legal state transitions for schedules and occurrences."""

    @staticmethod
    def transition_schedule(current: ScheduleState, target: ScheduleState, schedule_id: str = "") -> ScheduleState:
        if current == target:
            return current
        allowed = SCHEDULE_STATE_TRANSITIONS.get(current, set())
        if target not in allowed:
            msg = f"Invalid ScheduleState transition '{current.value}' -> '{target.value}' for schedule '{schedule_id}'."
            logger.error(msg)
            raise ScheduleStateTransitionError(msg)
        return target

    @staticmethod
    def transition_occurrence(current: OccurrenceState, target: OccurrenceState, occurrence_id: str = "") -> OccurrenceState:
        if current == target:
            return current
        allowed = OCCURRENCE_STATE_TRANSITIONS.get(current, set())
        if target not in allowed:
            msg = f"Invalid OccurrenceState transition '{current.value}' -> '{target.value}' for occurrence '{occurrence_id}'."
            logger.error(msg)
            raise ScheduleStateTransitionError(msg)
        return target
