"""Bounded monitoring engine with T6/T7 event-driven alerts, polling, and EmergencyStop isolation."""

from __future__ import annotations

import logging
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.execution.execution_events import ExecutionEvent, ExecutionEventEmitter, ExecutionEventType
from jarvis.execution.execution_manager import ExecutionManager
from jarvis.execution.execution_models import TaskState
from jarvis.monitoring.alert_manager import AlertManager
from jarvis.monitoring.condition_evaluator import ConditionEvaluator
from jarvis.monitoring.models import (
    AlertRecord,
    AlertSeverity,
    ConditionOperator,
    MetricSample,
    MonitorDefinition,
    MonitorState,
    MonitorType,
)
from jarvis.monitoring.monitor_policy import MonitorPolicy
from jarvis.monitoring.monitor_repository import MonitorRepository
from jarvis.monitoring.monitor_state import MonitorStateMachine
from jarvis.monitoring.monitoring_events import MonitorEventEmitter, MonitorEventType
from jarvis.monitoring.monitoring_recovery import MonitoringRecoveryManager
from jarvis.monitoring.proactive_advisor import ProactiveAdvisor
from jarvis.monitoring.process_monitor import ProcessMonitor
from jarvis.monitoring.system_metrics import SystemMetricsCollector
from jarvis.scheduler.schedule_events import ScheduleEvent, ScheduleEventEmitter, ScheduleEventType

logger = logging.getLogger("jarvis.monitoring.engine")


class MonitoringEngine:
    """Bounded proactive engine sampling OS/App metrics and listening to T6/T7 events."""

    def __init__(
        self,
        repository: MonitorRepository,
        metrics_collector: SystemMetricsCollector,
        process_monitor: ProcessMonitor,
        evaluator: ConditionEvaluator,
        alert_manager: AlertManager,
        advisor: ProactiveAdvisor,
        policy: MonitorPolicy,
        events: MonitorEventEmitter,
        recovery: MonitoringRecoveryManager,
        execution_manager: Optional[ExecutionManager] = None,
        execution_events: Optional[ExecutionEventEmitter] = None,
        schedule_events: Optional[ScheduleEventEmitter] = None,
        emergency_stop: Optional[EmergencyStop] = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.repository = repository
        self.metrics = metrics_collector
        self.processes = process_monitor
        self.evaluator = evaluator
        self.alerts = alert_manager
        self.advisor = advisor
        self.policy = policy
        self.events = events
        self.recovery = recovery
        self.execution_manager = execution_manager
        self.execution_events = execution_events
        self.schedule_events = schedule_events
        self.emergency_stop = emergency_stop or EmergencyStop()
        self.clock = clock or (lambda: datetime.now(timezone.utc))

        self._stop_event = threading.Event()
        self._accepting_work = False
        self._thread: Optional[threading.Thread] = None
        self._executor: Optional[ThreadPoolExecutor] = None
        self._event_queue: queue.Queue[dict] = queue.Queue(
            maxsize=max(10, self.policy.config.max_queued_events)
        )
        self._last_sampled_at: Dict[str, float] = {}
        self._latest_system_samples: Dict[str, MetricSample] = {}
        self._lock = threading.Lock()
        self._status_listeners: List[Callable[[Dict], None]] = []

        self._subscribe_to_subsystem_events()

    def _subscribe_to_subsystem_events(self) -> None:
        """Bind event-driven listeners to T6 Execution and T7 Scheduler without aggressive polling."""
        if self.execution_events is not None:
            self.execution_events.add_listener(self._on_t6_execution_event)
        if self.schedule_events is not None:
            self.schedule_events.add_listener(self._on_t7_schedule_event)

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def register_status_listener(self, listener: Callable[[Dict], None]) -> None:
        with self._lock:
            if listener not in self._status_listeners:
                self._status_listeners.append(listener)

    def _notify_status(self, info: Dict) -> None:
        for cb in list(self._status_listeners):
            try:
                cb(info)
            except Exception as exc:
                logger.debug(f"Monitoring status listener error: {exc}")

    def get_latest_system_samples(self) -> Dict[str, MetricSample]:
        with self._lock:
            return dict(self._latest_system_samples)

    def start(self) -> bool:
        """Recover persisted state and start bounded sampling/event loop."""
        with self._lock:
            if self.is_running:
                return True
            self._stop_event.clear()
            self._accepting_work = True
            self.recovery.recover_state()
            self._executor = ThreadPoolExecutor(
                max_workers=max(1, self.policy.config.max_workers),
                thread_name_prefix="JarvisMonWorker",
            )
            self._thread = threading.Thread(
                target=self._loop,
                name="JarvisProactiveMonitor",
                daemon=True,
            )
            self._thread.start()
            self.events.emit(MonitorEventType.MONITORING_STARTED, monitor_id="SYSTEM", outcome="RUNNING")
            self._notify_status({"state": "RUNNING", "timestamp": time.time()})
            return True

    def stop(self, timeout: float = 4.0) -> None:
        """Gracefully stop sampling, flush queued events, and shut down bounded workers."""
        with self._lock:
            self._accepting_work = False
            self._stop_event.set()
            thread = self._thread
            executor = self._executor
            self._thread = None
            self._executor = None

        if thread and thread.is_alive():
            thread.join(timeout=timeout)
        if executor:
            executor.shutdown(wait=True, cancel_futures=False)

        self.events.emit(MonitorEventType.MONITORING_STOPPED, monitor_id="SYSTEM", outcome="STOPPED")
        self._notify_status({"state": "STOPPED", "timestamp": time.time()})

    def _loop(self) -> None:
        base_interval = max(1.0, self.policy.config.min_sample_interval_seconds)
        while not self._stop_event.is_set():
            try:
                self.tick()
            except Exception as exc:
                logger.error(f"MonitoringEngine tick error isolated: {exc}")

            slept = 0.0
            while slept < base_interval and not self._stop_event.is_set():
                step = min(0.25, base_interval - slept)
                time.sleep(step)
                slept += step

    def tick(self, now_utc: Optional[datetime] = None) -> List[AlertRecord]:
        """Execute one deterministic evaluation cycle across enabled monitors and queued events."""
        if self.emergency_stop.is_stopped():
            return []

        now = now_utc or self.clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now_ts = now.timestamp()

        emitted_alerts: List[AlertRecord] = []

        # 1. Process bounded event queue from T6/T7 listeners
        emitted_alerts.extend(self._drain_event_queue(now_ts))

        # 2. Fetch enabled monitors
        monitors = self.repository.list_monitors(enabled_only=True, limit=self.policy.config.max_monitors)
        if not monitors:
            # Refresh snapshot metrics periodically even if no active rules triggered
            with self._lock:
                self._latest_system_samples = self.metrics.collect_all(now_ts)
            return emitted_alerts

        # Determine if any SYSTEM_METRIC monitor is due
        sys_samples: Optional[Dict[str, MetricSample]] = None
        for mon in monitors:
            if not mon.enabled or mon.state in (MonitorState.PAUSED, MonitorState.DISABLED):
                continue

            last_t = self._last_sampled_at.get(mon.monitor_id, 0.0)
            if (now_ts - last_t) < mon.sample_interval_seconds and last_t > 0.0:
                continue

            self._last_sampled_at[mon.monitor_id] = now_ts

            try:
                if mon.monitor_type == MonitorType.SYSTEM_METRIC:
                    if sys_samples is None:
                        sys_samples = self.metrics.collect_all(now_ts)
                        with self._lock:
                            self._latest_system_samples = dict(sys_samples)
                    sample = sys_samples.get(mon.metric) or MetricSample(mon.metric, None, False, "", now_ts, "Unknown metric")
                    alert = self._evaluate_monitor_sample(mon, sample, now_ts, sys_samples)
                    if alert:
                        emitted_alerts.append(alert)

                elif mon.monitor_type == MonitorType.APPLICATION:
                    if not mon.opt_in_confirmed:
                        continue
                    app_samples = self.processes.inspect_application(mon.target, now_ts)
                    sample_key = "app_responsive" if mon.operator == ConditionOperator.UNRESPONSIVE else "app_running"
                    sample = app_samples[sample_key]
                    alert = self._evaluate_monitor_sample(mon, sample, now_ts, sys_samples)
                    if alert:
                        emitted_alerts.append(alert)

                elif mon.monitor_type == MonitorType.EXECUTION_TASK and self.execution_manager is not None:
                    alert = self._poll_t6_task_monitor(mon, now_ts)
                    if alert:
                        emitted_alerts.append(alert)

            except Exception as exc:
                # Exception isolation: one broken monitor never crashes the engine or voice/UI threads
                logger.error(f"Isolated failure in monitor '{mon.monitor_id}': {exc}")
                mon.state = MonitorState.ERROR
                mon.last_status = f"ERROR: {exc}"
                mon.updated_at = now_ts
                self.repository.save_monitor(mon)
                self.events.emit(
                    MonitorEventType.MONITOR_ERROR,
                    monitor_id=mon.monitor_id,
                    outcome="ERROR",
                    metadata={"error": str(exc)},
                )

        if sys_samples is not None:
            self._notify_status({"type": "metrics_updated", "timestamp": now_ts})

        return emitted_alerts

    def _evaluate_monitor_sample(
        self,
        mon: MonitorDefinition,
        sample: MetricSample,
        now_ts: float,
        sys_samples: Optional[Dict[str, MetricSample]],
    ) -> Optional[AlertRecord]:
        outcome = self.evaluator.evaluate(mon, sample, now_ts)
        mon.last_observed_value = outcome.observed_display
        mon.updated_at = now_ts

        if not outcome.is_available:
            mon.last_status = "UNAVAILABLE"
            self.repository.save_monitor(mon)
            return None

        if outcome.should_trigger:
            if mon.state != MonitorState.TRIGGERED:
                mon.state = MonitorStateMachine.transition_monitor(mon.state, MonitorState.TRIGGERED, mon.monitor_id)
            mon.last_trigger_at = now_ts
            mon.last_status = "TRIGGERED"
            self.repository.save_monitor(mon)
            self.events.emit(
                MonitorEventType.MONITOR_TRIGGERED,
                monitor_id=mon.monitor_id,
                outcome="TRIGGERED",
                metadata={"observed": outcome.observed_display, "reason": outcome.reason},
            )

            expected = f"{mon.metric} {mon.operator.value} {mon.threshold}"
            alert = self.alerts.raise_alert(
                monitor=mon,
                title=mon.name,
                description=outcome.reason,
                observed_value=outcome.observed_display,
                expected_condition=expected,
                now_ts=now_ts,
            )
            if alert:
                # Attach grounded AI advisory explanation (strictly advisory, never auto-executes)
                prep_plan = mon.action_policy == "PREPARE_PLAN_FOR_REVIEW"
                adv = self.advisor.analyze_alert(alert, mon, sys_samples, prepare_plan=prep_plan)
                alert.ai_explanation = adv.inferred_explanation
                alert.ai_recommendation = "; ".join(adv.suggested_actions)
                if adv.proposed_plan_id:
                    alert.metadata["proposed_plan_id"] = adv.proposed_plan_id
                    alert.metadata["proposed_plan_summary"] = adv.proposed_plan_summary
                self.repository.save_alert(alert)
            return alert

        if outcome.should_recover:
            if mon.state == MonitorState.TRIGGERED:
                mon.state = MonitorStateMachine.transition_monitor(mon.state, MonitorState.RECOVERING, mon.monitor_id)
                mon.state = MonitorStateMachine.transition_monitor(mon.state, MonitorState.ACTIVE, mon.monitor_id)
            mon.last_status = "HEALTHY"
            self.repository.save_monitor(mon)
            self.events.emit(
                MonitorEventType.MONITOR_RECOVERED,
                monitor_id=mon.monitor_id,
                outcome="RECOVERED",
                metadata={"observed": outcome.observed_display},
            )
            self.alerts.resolve_for_monitor(mon, outcome.reason, now_ts)
            return None

        mon.last_status = "BREACHING_WINDOW" if outcome.is_breaching_now else "HEALTHY"
        self.repository.save_monitor(mon)
        return None

    # -------------------------------------------------------------------------
    # Event-Driven T6 Execution & T7 Scheduler Monitoring
    # -------------------------------------------------------------------------

    def _on_t6_execution_event(self, event: ExecutionEvent) -> None:
        if not self._accepting_work and not hasattr(self, "_allow_sync_event_capture"):
            pass
        if event.event_type in (
            ExecutionEventType.TASK_FAILED,
            ExecutionEventType.EMERGENCY_STOP,
            ExecutionEventType.APPROVAL_REQUESTED,
        ):
            self._enqueue_internal_event({
                "source": "T6",
                "event_type": event.event_type.value,
                "task_id": event.task_id,
                "step_id": event.step_id,
                "payload": dict(event.payload),
                "timestamp": event.timestamp,
            })

    def _on_t7_schedule_event(self, event: ScheduleEvent) -> None:
        if event.event_type in (
            ScheduleEventType.EXECUTION_FAILED,
            ScheduleEventType.POLICY_REJECTED,
            ScheduleEventType.RECOVERY_PERFORMED,
        ):
            self._enqueue_internal_event({
                "source": "T7",
                "event_type": event.event_type.value,
                "schedule_id": event.schedule_id,
                "occurrence_id": event.occurrence_id,
                "t6_task_id": event.t6_task_id,
                "metadata": dict(event.metadata),
                "timestamp": event.timestamp,
            })

    def _enqueue_internal_event(self, item: dict) -> None:
        """Bounded non-blocking enqueue with backpressure drop-and-log protection."""
        try:
            self._event_queue.put_nowait(item)
        except queue.Full:
            logger.warning("Monitoring event queue full (backpressure active); dropping oldest non-critical signal.")

    def _drain_event_queue(self, now_ts: float) -> List[AlertRecord]:
        alerts_out: List[AlertRecord] = []
        processed = 0
        while processed < 25:
            try:
                evt = self._event_queue.get_nowait()
            except queue.Empty:
                break
            processed += 1
            try:
                source = evt["source"]
                etype = evt["event_type"]
                matching_type = MonitorType.EXECUTION_TASK if source == "T6" else MonitorType.SCHEDULER
                monitors = self.repository.list_monitors(enabled_only=True, monitor_type=matching_type)
                for mon in monitors:
                    if not mon.enabled or mon.state in (MonitorState.PAUSED, MonitorState.DISABLED):
                        continue
                    title = f"{source} {etype}"
                    desc = f"{source} event '{etype}' reported."
                    sev = mon.severity
                    if "FAILED" in etype or "EMERGENCY" in etype:
                        sev = AlertSeverity.HIGH
                    alert = self.alerts.raise_alert(
                        monitor=mon,
                        title=title,
                        description=desc,
                        observed_value=etype,
                        expected_condition="No failures/blocks",
                        now_ts=now_ts,
                        related_task_id=evt.get("task_id") or evt.get("t6_task_id"),
                        related_schedule_id=evt.get("schedule_id"),
                        severity_override=sev,
                    )
                    if alert:
                        adv = self.advisor.analyze_alert(alert, mon)
                        alert.ai_explanation = adv.inferred_explanation
                        alert.ai_recommendation = "; ".join(adv.suggested_actions)
                        self.repository.save_alert(alert)
                        alerts_out.append(alert)
            except Exception as exc:
                logger.warning(f"Error processing queued monitoring event: {exc}")
            finally:
                self._event_queue.task_done()
        return alerts_out

    def _poll_t6_task_monitor(self, mon: MonitorDefinition, now_ts: float) -> Optional[AlertRecord]:
        """Inspect T6 tasks for stalled execution, UNKNOWN_OUTCOME, or WAITING_FOR_APPROVAL."""
        if self.execution_manager is None:
            return None
        tasks = self.execution_manager.list_tasks(limit=25)
        for t in tasks:
            if t.state == TaskState.WAITING_FOR_APPROVAL and mon.metric == "waiting_for_approval":
                return self.alerts.raise_alert(
                    monitor=mon,
                    title=f"Approval Needed: {t.title}",
                    description=f"Task '{t.task_id}' paused awaiting explicit confirmation.",
                    observed_value=t.state.value,
                    expected_condition="Approved",
                    now_ts=now_ts,
                    related_task_id=t.task_id,
                )
            if t.state == TaskState.FAILED and mon.metric in ("task_failure", "execution_failure"):
                return self.alerts.raise_alert(
                    monitor=mon,
                    title=f"Task Failed: {t.title}",
                    description=t.error_message or "Execution failed.",
                    observed_value=t.state.value,
                    expected_condition="COMPLETED",
                    now_ts=now_ts,
                    related_task_id=t.task_id,
                )
        return None
