"""Public MonitoringService facade managing monitors, alerts, lifecycle, and advisories."""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Set

from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.execution.execution_events import ExecutionEventEmitter
from jarvis.execution.execution_manager import ExecutionManager
from jarvis.memory.database import DatabaseManager
from jarvis.monitoring.alert_deduplication import AlertDeduplicator
from jarvis.monitoring.alert_manager import AlertManager
from jarvis.monitoring.condition_evaluator import ConditionEvaluator
from jarvis.monitoring.cooldown_manager import CooldownManager
from jarvis.monitoring.exceptions import MonitorNotFoundError
from jarvis.monitoring.models import (
    AdvisorySuggestion,
    AlertRecord,
    AlertSeverity,
    AlertState,
    ConditionOperator,
    MetricSample,
    MonitorDefinition,
    MonitorState,
    MonitorType,
)
from jarvis.monitoring.monitor_policy import MonitorPolicy, MonitorPolicyConfig
from jarvis.monitoring.monitor_repository import MonitorRepository
from jarvis.monitoring.monitor_state import MonitorStateMachine
from jarvis.monitoring.monitoring_engine import MonitoringEngine
from jarvis.monitoring.monitoring_events import MonitorEvent, MonitorEventEmitter, MonitorEventType
from jarvis.monitoring.monitoring_recovery import MonitoringRecoveryManager
from jarvis.monitoring.notification_dispatcher import NotificationDispatcher
from jarvis.monitoring.proactive_advisor import ProactiveAdvisor
from jarvis.monitoring.process_monitor import ProcessMonitor
from jarvis.monitoring.system_metrics import SystemMetricsCollector
from jarvis.planner.task_planner import TaskPlanner
from jarvis.scheduler.schedule_events import ScheduleEventEmitter

logger = logging.getLogger("jarvis.monitoring.service")


class MonitoringService:
    """High-level facade coordinating proactive monitoring, alerts, recovery, and UI integration."""

    def __init__(
        self,
        db: DatabaseManager,
        planner: Optional[TaskPlanner] = None,
        execution_manager: Optional[ExecutionManager] = None,
        execution_events: Optional[ExecutionEventEmitter] = None,
        schedule_events: Optional[ScheduleEventEmitter] = None,
        policy_config: Optional[MonitorPolicyConfig] = None,
        allowed_apps: Optional[Set[str]] = None,
        emergency_stop: Optional[EmergencyStop] = None,
        on_hud_notify: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_voice_speak: Optional[Callable[[str], None]] = None,
        is_voice_speaking: Optional[Callable[[], bool]] = None,
        metrics_collector: Optional[SystemMetricsCollector] = None,
        process_monitor: Optional[ProcessMonitor] = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.db = db
        self.policy = MonitorPolicy(policy_config, allowed_apps=allowed_apps)
        self.emergency_stop = emergency_stop or EmergencyStop()
        self.clock = clock or (lambda: datetime.now(timezone.utc))

        self.repository = MonitorRepository(self.db)
        self.events = MonitorEventEmitter(on_persist=self.repository.save_event)
        self.cooldown = CooldownManager(
            global_max_per_minute=self.policy.config.global_notifications_per_minute
        )
        self.deduplicator = AlertDeduplicator(self.repository)
        self.notifier = NotificationDispatcher(
            cooldown_manager=self.cooldown,
            on_hud_notify=on_hud_notify,
            on_voice_speak=on_voice_speak,
            is_voice_speaking=is_voice_speaking,
        )
        self.alert_manager = AlertManager(
            repository=self.repository,
            deduplicator=self.deduplicator,
            cooldown_manager=self.cooldown,
            notifier=self.notifier,
            events=self.events,
            max_alert_history=self.policy.config.max_alert_history,
        )
        self.advisor = ProactiveAdvisor(planner=planner, events=self.events)
        self.metrics_collector = metrics_collector or SystemMetricsCollector()
        self.process_monitor = process_monitor or ProcessMonitor()
        self.evaluator = ConditionEvaluator()
        self.recovery = MonitoringRecoveryManager(self.repository, self.cooldown, self.events)

        self.engine = MonitoringEngine(
            repository=self.repository,
            metrics_collector=self.metrics_collector,
            process_monitor=self.process_monitor,
            evaluator=self.evaluator,
            alert_manager=self.alert_manager,
            advisor=self.advisor,
            policy=self.policy,
            events=self.events,
            recovery=self.recovery,
            execution_manager=execution_manager,
            execution_events=execution_events,
            schedule_events=schedule_events,
            emergency_stop=self.emergency_stop,
            clock=self.clock,
        )

    # -------------------------------------------------------------------------
    # Lifecycle
    # -------------------------------------------------------------------------

    def start(self) -> bool:
        return self.engine.start()

    def stop(self, timeout: float = 4.0) -> None:
        self.engine.stop(timeout=timeout)

    def tick(self, now_utc: Optional[datetime] = None) -> List[AlertRecord]:
        return self.engine.tick(now_utc=now_utc)

    # -------------------------------------------------------------------------
    # Monitor Management
    # -------------------------------------------------------------------------

    def create_monitor(
        self,
        name: str,
        monitor_type: MonitorType,
        metric: str,
        operator: ConditionOperator,
        threshold: Optional[float] = None,
        target: str = "",
        duration_seconds: float = 0.0,
        sample_interval_seconds: float = 5.0,
        hysteresis: float = 0.0,
        severity: AlertSeverity = AlertSeverity.MEDIUM,
        cooldown_seconds: float = 300.0,
        notify_on_trigger: bool = True,
        notify_on_recovery: bool = True,
        voice_alert: bool = False,
        quiet_hours_start: Optional[str] = None,
        quiet_hours_end: Optional[str] = None,
        opt_in_confirmed: bool = False,
        action_policy: str = "ALERT_ONLY",
        proposed_objective: Optional[str] = None,
        description: str = "",
    ) -> MonitorDefinition:
        """Create, validate, and persist a new proactive monitor definition."""
        now_ts = self.clock().timestamp()
        mon = MonitorDefinition(
            monitor_id=f"mon_{uuid.uuid4().hex[:10]}",
            name=name.strip(),
            description=description.strip(),
            monitor_type=monitor_type,
            metric=metric.strip(),
            target=target.strip(),
            operator=operator,
            threshold=threshold,
            duration_seconds=duration_seconds,
            sample_interval_seconds=sample_interval_seconds,
            hysteresis=hysteresis,
            severity=severity,
            cooldown_seconds=cooldown_seconds,
            enabled=True,
            state=MonitorState.ACTIVE,
            notify_on_trigger=notify_on_trigger,
            notify_on_recovery=notify_on_recovery,
            voice_alert=voice_alert,
            quiet_hours_start=quiet_hours_start,
            quiet_hours_end=quiet_hours_end,
            opt_in_confirmed=opt_in_confirmed,
            action_policy=action_policy,
            proposed_objective=proposed_objective,
            created_at=now_ts,
            updated_at=now_ts,
        )
        existing_cnt = self.repository.count_monitors()
        self.policy.validate_monitor_definition(mon, existing_count=existing_cnt, is_update=False)
        self.repository.save_monitor(mon)
        self.events.emit(
            MonitorEventType.MONITOR_CREATED,
            monitor_id=mon.monitor_id,
            outcome="CREATED",
            metadata={"name": mon.name, "type": mon.monitor_type.value, "metric": mon.metric},
        )
        return mon

    def edit_monitor(
        self,
        monitor_id: str,
        name: Optional[str] = None,
        threshold: Optional[float] = None,
        duration_seconds: Optional[float] = None,
        cooldown_seconds: Optional[float] = None,
        hysteresis: Optional[float] = None,
        severity: Optional[AlertSeverity] = None,
        voice_alert: Optional[bool] = None,
        quiet_hours_start: Optional[str] = None,
        quiet_hours_end: Optional[str] = None,
    ) -> MonitorDefinition:
        mon = self.get_monitor(monitor_id)
        if name is not None:
            mon.name = name.strip()
        if threshold is not None:
            mon.threshold = threshold
        if duration_seconds is not None:
            mon.duration_seconds = duration_seconds
        if cooldown_seconds is not None:
            mon.cooldown_seconds = cooldown_seconds
        if hysteresis is not None:
            mon.hysteresis = hysteresis
        if severity is not None:
            mon.severity = severity
        if voice_alert is not None:
            mon.voice_alert = voice_alert
        if quiet_hours_start is not None:
            mon.quiet_hours_start = quiet_hours_start or None
        if quiet_hours_end is not None:
            mon.quiet_hours_end = quiet_hours_end or None

        mon.version += 1
        mon.updated_at = self.clock().timestamp()
        self.policy.validate_monitor_definition(mon, is_update=True)
        self.repository.save_monitor(mon)
        self.events.emit(
            MonitorEventType.MONITOR_EDITED,
            monitor_id=mon.monitor_id,
            outcome="UPDATED",
            metadata={"version": mon.version},
        )
        return mon

    def pause_monitor(self, monitor_id: str) -> MonitorDefinition:
        mon = self.get_monitor(monitor_id)
        mon.state = MonitorStateMachine.transition_monitor(mon.state, MonitorState.PAUSED, monitor_id)
        mon.updated_at = self.clock().timestamp()
        self.repository.save_monitor(mon)
        self.events.emit(MonitorEventType.MONITOR_PAUSED, monitor_id=monitor_id, outcome="PAUSED")
        return mon

    def resume_monitor(self, monitor_id: str) -> MonitorDefinition:
        mon = self.get_monitor(monitor_id)
        mon.state = MonitorStateMachine.transition_monitor(mon.state, MonitorState.ACTIVE, monitor_id)
        mon.enabled = True
        mon.updated_at = self.clock().timestamp()
        self.repository.save_monitor(mon)
        self.events.emit(MonitorEventType.MONITOR_RESUMED, monitor_id=monitor_id, outcome="ACTIVE")
        return mon

    def disable_monitor(self, monitor_id: str) -> MonitorDefinition:
        mon = self.get_monitor(monitor_id)
        mon.state = MonitorStateMachine.transition_monitor(mon.state, MonitorState.DISABLED, monitor_id)
        mon.enabled = False
        mon.updated_at = self.clock().timestamp()
        self.repository.save_monitor(mon)
        self.events.emit(MonitorEventType.MONITOR_DISABLED, monitor_id=monitor_id, outcome="DISABLED")
        return mon

    def enable_monitor(self, monitor_id: str) -> MonitorDefinition:
        return self.resume_monitor(monitor_id)

    def delete_monitor(self, monitor_id: str) -> bool:
        self.get_monitor(monitor_id)
        self.evaluator.clear_state(monitor_id)
        deleted = self.repository.delete_monitor(monitor_id)
        if deleted:
            self.events.emit(MonitorEventType.MONITOR_DELETED, monitor_id=monitor_id, outcome="DELETED")
        return deleted

    # -------------------------------------------------------------------------
    # Alerts, Metrics, & Advisory Queries
    # -------------------------------------------------------------------------

    def get_monitor(self, monitor_id: str) -> MonitorDefinition:
        mon = self.repository.get_monitor(monitor_id)
        if not mon:
            raise MonitorNotFoundError(f"Monitor '{monitor_id}' does not exist.")
        return mon

    def list_monitors(self, enabled_only: bool = False, limit: int = 100) -> List[MonitorDefinition]:
        return self.repository.list_monitors(enabled_only=enabled_only, limit=limit)

    def list_alerts(
        self,
        monitor_id: Optional[str] = None,
        status: Optional[AlertState] = None,
        active_only: bool = False,
        limit: int = 100,
    ) -> List[AlertRecord]:
        return self.repository.list_alerts(
            monitor_id=monitor_id, status=status, active_only=active_only, limit=limit
        )

    def acknowledge_alert(self, alert_id: str) -> AlertRecord:
        return self.alert_manager.acknowledge_alert(alert_id, now_ts=self.clock().timestamp())

    def dismiss_alert(self, alert_id: str) -> AlertRecord:
        return self.alert_manager.dismiss_alert(alert_id, now_ts=self.clock().timestamp())

    def explain_alert(self, alert_id: str, prepare_plan: bool = False) -> AdvisorySuggestion:
        alert = self.repository.get_alert(alert_id)
        if not alert:
            raise MonitorNotFoundError(f"Alert '{alert_id}' does not exist.")
        mon = self.repository.get_monitor(alert.monitor_id)
        metrics = self.get_current_system_metrics()
        return self.advisor.analyze_alert(alert, mon, metrics, prepare_plan=prepare_plan)

    def get_current_system_metrics(self) -> Dict[str, MetricSample]:
        cached = self.engine.get_latest_system_samples()
        if cached:
            return cached
        return self.metrics_collector.collect_all(self.clock().timestamp())

    def get_events(self, monitor_id: Optional[str] = None, limit: int = 100) -> List[MonitorEvent]:
        return self.repository.list_events(monitor_id=monitor_id, limit=limit)
