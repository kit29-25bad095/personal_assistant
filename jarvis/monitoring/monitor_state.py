"""Explicit finite state machines for MonitorState and AlertState."""

from __future__ import annotations

import logging
from typing import Dict, Set

from jarvis.monitoring.exceptions import MonitorStateTransitionError
from jarvis.monitoring.models import AlertState, MonitorState

logger = logging.getLogger("jarvis.monitoring.state")

MONITOR_STATE_TRANSITIONS: Dict[MonitorState, Set[MonitorState]] = {
    MonitorState.ACTIVE: {
        MonitorState.PAUSED,
        MonitorState.DISABLED,
        MonitorState.TRIGGERED,
        MonitorState.ERROR,
    },
    MonitorState.PAUSED: {
        MonitorState.ACTIVE,
        MonitorState.DISABLED,
    },
    MonitorState.DISABLED: {
        MonitorState.ACTIVE,
    },
    MonitorState.TRIGGERED: {
        MonitorState.RECOVERING,
        MonitorState.ACTIVE,
        MonitorState.PAUSED,
        MonitorState.DISABLED,
        MonitorState.ERROR,
    },
    MonitorState.RECOVERING: {
        MonitorState.ACTIVE,
        MonitorState.TRIGGERED,
        MonitorState.PAUSED,
        MonitorState.DISABLED,
        MonitorState.ERROR,
    },
    MonitorState.ERROR: {
        MonitorState.ACTIVE,
        MonitorState.PAUSED,
        MonitorState.DISABLED,
    },
}

ALERT_STATE_TRANSITIONS: Dict[AlertState, Set[AlertState]] = {
    AlertState.DETECTED: {
        AlertState.PENDING_NOTIFICATION,
        AlertState.NOTIFIED,
        AlertState.SUPPRESSED,
        AlertState.RESOLVED,
        AlertState.DISMISSED,
    },
    AlertState.PENDING_NOTIFICATION: {
        AlertState.NOTIFIED,
        AlertState.SUPPRESSED,
        AlertState.ACKNOWLEDGED,
        AlertState.RESOLVED,
        AlertState.DISMISSED,
    },
    AlertState.NOTIFIED: {
        AlertState.ACKNOWLEDGED,
        AlertState.RESOLVED,
        AlertState.DISMISSED,
    },
    AlertState.ACKNOWLEDGED: {
        AlertState.RESOLVED,
        AlertState.DISMISSED,
    },
    AlertState.SUPPRESSED: {
        AlertState.RESOLVED,
        AlertState.DISMISSED,
    },
    AlertState.RESOLVED: set(),
    AlertState.DISMISSED: set(),
}


class MonitorStateMachine:
    """Enforces valid state transitions across monitors and alerts separately."""

    @staticmethod
    def transition_monitor(current: MonitorState, target: MonitorState, monitor_id: str = "") -> MonitorState:
        if current == target:
            return current
        allowed = MONITOR_STATE_TRANSITIONS.get(current, set())
        if target not in allowed:
            msg = f"Invalid MonitorState transition '{current.value}' -> '{target.value}' for monitor '{monitor_id}'."
            logger.error(msg)
            raise MonitorStateTransitionError(msg)
        return target

    @staticmethod
    def transition_alert(current: AlertState, target: AlertState, alert_id: str = "") -> AlertState:
        if current == target:
            return current
        allowed = ALERT_STATE_TRANSITIONS.get(current, set())
        if target not in allowed:
            msg = f"Invalid AlertState transition '{current.value}' -> '{target.value}' for alert '{alert_id}'."
            logger.error(msg)
            raise MonitorStateTransitionError(msg)
        return target
