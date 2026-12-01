"""Central AlertManager coordinating deduplication, cooldowns, lifecycle, and recovery."""

from __future__ import annotations

import logging
import time
import uuid
from typing import List, Optional

from jarvis.monitoring.alert_deduplication import AlertDeduplicator
from jarvis.monitoring.cooldown_manager import CooldownManager
from jarvis.monitoring.exceptions import AlertNotFoundError
from jarvis.monitoring.models import (
    AlertRecord,
    AlertSeverity,
    AlertState,
    MonitorDefinition,
)
from jarvis.monitoring.monitor_repository import MonitorRepository
from jarvis.monitoring.monitor_state import MonitorStateMachine
from jarvis.monitoring.monitoring_events import MonitorEventEmitter, MonitorEventType
from jarvis.monitoring.notification_dispatcher import NotificationDispatcher

logger = logging.getLogger("jarvis.monitoring.alert_manager")


class AlertManager:
    """Creates, deduplicates, suppresses, delivers, acknowledges, dismisses, and resolves alerts."""

    def __init__(
        self,
        repository: MonitorRepository,
        deduplicator: AlertDeduplicator,
        cooldown_manager: CooldownManager,
        notifier: NotificationDispatcher,
        events: MonitorEventEmitter,
        max_alert_history: int = 500,
    ) -> None:
        self.repository = repository
        self.dedup = deduplicator
        self.cooldown = cooldown_manager
        self.notifier = notifier
        self.events = events
        self.max_alert_history = max_alert_history

    def raise_alert(
        self,
        monitor: MonitorDefinition,
        title: str,
        description: str,
        observed_value: str,
        expected_condition: str,
        now_ts: Optional[float] = None,
        related_task_id: Optional[str] = None,
        related_schedule_id: Optional[str] = None,
        severity_override: Optional[AlertSeverity] = None,
    ) -> Optional[AlertRecord]:
        """Raise or deduplicate/suppress an alert safely."""
        ts = now_ts if now_ts is not None else time.time()
        dedup_key = self.dedup.build_dedup_key(monitor, related_task_id, related_schedule_id)

        # 1. Deduplication check: prevent repeat alerts for same sustained condition
        existing_id = self.dedup.is_duplicate_active_alert(dedup_key)
        if existing_id:
            self.events.emit(
                MonitorEventType.ALERT_DEDUPLICATED,
                monitor_id=monitor.monitor_id,
                alert_id=existing_id,
                outcome="DEDUPLICATED",
                metadata={"dedup_key": dedup_key, "observed_value": observed_value},
            )
            return None

        # 2. Cooldown check: suppress repeated notifications right after resolution
        in_cooldown = self.cooldown.is_in_cooldown(monitor, ts)

        severity = severity_override or monitor.severity
        alert = AlertRecord(
            alert_id=f"alt_{uuid.uuid4().hex[:12]}",
            monitor_id=monitor.monitor_id,
            severity=severity,
            title=title,
            description=description,
            observed_value=observed_value,
            expected_condition=expected_condition,
            timestamp=ts,
            status=AlertState.DETECTED,
            dedup_key=dedup_key,
            related_task_id=related_task_id,
            related_schedule_id=related_schedule_id,
        )

        if in_cooldown or not monitor.notify_on_trigger:
            alert.status = MonitorStateMachine.transition_alert(
                alert.status, AlertState.SUPPRESSED, alert.alert_id
            )
            self.repository.save_alert(alert)
            self.dedup.register_active_alert(alert, ts)
            self.events.emit(
                MonitorEventType.ALERT_SUPPRESSED,
                monitor_id=monitor.monitor_id,
                alert_id=alert.alert_id,
                outcome="SUPPRESSED",
                metadata={"cooldown": in_cooldown},
            )
            return alert

        alert.status = MonitorStateMachine.transition_alert(
            alert.status, AlertState.PENDING_NOTIFICATION, alert.alert_id
        )
        self.repository.save_alert(alert)
        self.dedup.register_active_alert(alert, ts)
        self.events.emit(
            MonitorEventType.ALERT_CREATED,
            monitor_id=monitor.monitor_id,
            alert_id=alert.alert_id,
            outcome=severity.value,
            metadata={"observed_value": observed_value},
        )

        delivered = self.notifier.dispatch(alert, monitor, ts, is_recovery=False)
        if delivered:
            alert.status = MonitorStateMachine.transition_alert(
                alert.status, AlertState.NOTIFIED, alert.alert_id
            )
            alert.notification_count += 1
            self.repository.save_alert(alert)
            self.events.emit(
                MonitorEventType.ALERT_NOTIFIED,
                monitor_id=monitor.monitor_id,
                alert_id=alert.alert_id,
                outcome="NOTIFIED",
            )
        else:
            alert.status = MonitorStateMachine.transition_alert(
                alert.status, AlertState.SUPPRESSED, alert.alert_id
            )
            self.repository.save_alert(alert)
            self.events.emit(
                MonitorEventType.ALERT_SUPPRESSED,
                monitor_id=monitor.monitor_id,
                alert_id=alert.alert_id,
                outcome="RATE_LIMITED",
            )

        self.repository.prune_old_alerts(self.max_alert_history)
        return alert

    def resolve_for_monitor(
        self,
        monitor: MonitorDefinition,
        recovery_summary: str,
        now_ts: Optional[float] = None,
    ) -> List[AlertRecord]:
        """Resolve active alerts on recovery and emit recovery notice if configured."""
        ts = now_ts if now_ts is not None else time.time()
        active_alerts = self.repository.list_alerts(monitor_id=monitor.monitor_id, active_only=True)
        resolved_list: List[AlertRecord] = []

        for alert in active_alerts:
            alert.status = MonitorStateMachine.transition_alert(
                alert.status, AlertState.RESOLVED, alert.alert_id
            )
            alert.is_recovered = True
            alert.recovered_at = ts
            self.repository.save_alert(alert)
            self.dedup.mark_resolved(alert.dedup_key, monitor.monitor_id, ts)
            self.events.emit(
                MonitorEventType.ALERT_RESOLVED,
                monitor_id=monitor.monitor_id,
                alert_id=alert.alert_id,
                outcome="RESOLVED",
                metadata={"summary": recovery_summary},
            )
            resolved_list.append(alert)

            if monitor.notify_on_recovery:
                rec_alert = AlertRecord(
                    alert_id=alert.alert_id,
                    monitor_id=monitor.monitor_id,
                    severity=AlertSeverity.INFO,
                    title=f"Recovered: {monitor.name}",
                    description=recovery_summary,
                    observed_value=monitor.last_observed_value or "",
                    expected_condition=alert.expected_condition,
                    timestamp=ts,
                    status=AlertState.RESOLVED,
                    dedup_key=alert.dedup_key,
                    is_recovered=True,
                    recovered_at=ts,
                )
                self.notifier.dispatch(rec_alert, monitor, ts, is_recovery=True)

        return resolved_list

    def acknowledge_alert(self, alert_id: str, now_ts: Optional[float] = None) -> AlertRecord:
        alert = self.repository.get_alert(alert_id)
        if not alert:
            raise AlertNotFoundError(f"Alert '{alert_id}' does not exist.")
        ts = now_ts if now_ts is not None else time.time()
        alert.status = MonitorStateMachine.transition_alert(
            alert.status, AlertState.ACKNOWLEDGED, alert.alert_id
        )
        alert.acknowledged_at = ts
        self.repository.save_alert(alert)
        self.events.emit(
            MonitorEventType.ALERT_ACKNOWLEDGED,
            monitor_id=alert.monitor_id,
            alert_id=alert.alert_id,
            outcome="ACKNOWLEDGED",
        )
        return alert

    def dismiss_alert(self, alert_id: str, now_ts: Optional[float] = None) -> AlertRecord:
        alert = self.repository.get_alert(alert_id)
        if not alert:
            raise AlertNotFoundError(f"Alert '{alert_id}' does not exist.")
        ts = now_ts if now_ts is not None else time.time()
        alert.status = MonitorStateMachine.transition_alert(
            alert.status, AlertState.DISMISSED, alert.alert_id
        )
        alert.dismissed_at = ts
        self.repository.save_alert(alert)
        self.dedup.mark_resolved(alert.dedup_key, alert.monitor_id, ts)
        self.events.emit(
            MonitorEventType.ALERT_DISMISSED,
            monitor_id=alert.monitor_id,
            alert_id=alert.alert_id,
            outcome="DISMISSED",
        )
        return alert
