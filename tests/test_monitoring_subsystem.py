"""Comprehensive deterministic test suite for Phase T8 Proactive Monitoring & Intelligence."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QMessageBox

from jarvis.agent.tool_registry import RiskLevel, ToolDefinition, ToolRegistry, ToolResult
from jarvis.automation.permissions import SecurityGate
from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant
from jarvis.execution import ExecutionEventEmitter, ExecutionEventType, ExecutionManager
from jarvis.memory.database import DatabaseManager
from jarvis.monitoring import (
    AlertNotFoundError,
    AlertSeverity,
    AlertState,
    ConditionOperator,
    MetricSample,
    MonitorDefinition,
    MonitorEventType,
    MonitorPolicyConfig,
    MonitorPolicyViolationError,
    MonitorState,
    MonitorStateMachine,
    MonitorStateTransitionError,
    MonitorType,
    MonitoringService,
    ProcessIdentity,
    ProcessMonitor,
    SystemMetricsCollector,
)
from jarvis.monitoring.nl_monitoring import parse_natural_monitor
from jarvis.planner.task_planner import TaskPlanner
from jarvis.scheduler import ScheduleEventEmitter, ScheduleEventType
from jarvis.ui.monitoring_panel import MonitorEditorDialog, MonitoringDashboardDialog


class FakeClock:
    """Deterministic injectable clock for sampling windows, cooldowns, and rate limits."""

    def __init__(self, initial_utc: datetime) -> None:
        self.current = initial_utc.astimezone(timezone.utc)

    def now(self) -> datetime:
        return self.current

    def advance(self, **kwargs) -> datetime:
        self.current = self.current + timedelta(**kwargs)
        return self.current


class TestSystemMetricsAndProcessMonitor(unittest.TestCase):
    """Tests for non-invasive metric collection, sensor unavailability, and PID-reuse detection."""

    def test_system_metrics_real_and_unavailable_handling(self) -> None:
        collector = SystemMetricsCollector()
        samples = collector.collect_all()
        for key in ("cpu_percent", "memory_percent", "disk_free_gb", "network_connected"):
            self.assertIn(key, samples)
            self.assertTrue(samples[key].available)
            self.assertIsNotNone(samples[key].value)

        # Exception isolation in custom sampler must return unavailable, never fake 0/healthy
        failing = SystemMetricsCollector(custom_sampler=lambda ts: (_ for _ in ()).throw(RuntimeError("Sensor offline")))
        bad = failing.collect_all(1000.0)
        self.assertFalse(bad["cpu_percent"].available)
        self.assertIsNone(bad["cpu_percent"].value)
        self.assertIn("Sensor offline", bad["cpu_percent"].error or "")

    def test_process_monitor_running_absent_termination_pid_reuse_and_hang(self) -> None:
        state_holder = {"proc": ProcessIdentity("notepad", 101, 500.0, "notepad.exe", is_responsive=True)}
        pm = ProcessMonitor(custom_inspector=lambda target: state_holder["proc"])

        # 1. Running & responsive
        s1 = pm.inspect_application("notepad", 1000.0)
        self.assertEqual(s1["app_running"].value, 1.0)
        self.assertEqual(s1["app_responsive"].value, 1.0)

        # 2. PID reuse (new PID / create_time)
        state_holder["proc"] = ProcessIdentity("notepad", 101, 1005.0, "notepad.exe", is_responsive=False)
        s2 = pm.inspect_application("notepad", 1010.0)
        self.assertTrue(s2["app_running"].metadata["pid_reused_or_restarted"])
        self.assertEqual(s2["app_responsive"].value, 0.0)  # Unresponsive detected!

        # 3. Terminated cleanly detected
        state_holder["proc"] = None
        s3 = pm.inspect_application("notepad", 1020.0)
        self.assertEqual(s3["app_running"].value, 0.0)
        self.assertTrue(s3["app_running"].metadata["terminated"])
        self.assertFalse(s3["app_responsive"].available)


class TestMonitoringCoreSecurityAndIntegration(unittest.TestCase):
    """Tests for state machines, sustained thresholds, hysteresis, dedup, cooldowns, recovery, T6/T7 & security."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = Path(self.temp_dir) / "test_mon.db"
        self.db = DatabaseManager(self.db_path)
        self.clock = FakeClock(datetime(2026, 7, 1, 10, 0, tzinfo=timezone.utc))

        self.samples_state: dict[str, MetricSample] = {
            "cpu_percent": MetricSample("cpu_percent", 20.0, True, "%"),
            "memory_percent": MetricSample("memory_percent", 45.0, True, "%"),
            "disk_free_gb": MetricSample("disk_free_gb", 50.0, True, "GB"),
            "battery_percent": MetricSample("battery_percent", None, False, "%", error="No battery"),
            "network_connected": MetricSample("network_connected", 1.0, True, "state"),
        }
        self.collector = SystemMetricsCollector(custom_sampler=lambda ts: dict(self.samples_state))

        self.app_state = {"notepad": ProcessIdentity("notepad", 444, 100.0, is_responsive=True)}
        self.proc_mon = ProcessMonitor(custom_inspector=lambda tgt: self.app_state.get(tgt))

        self.tools = ToolRegistry()
        self.tools.register(
            ToolDefinition(
                name="clean_system_cache", description="Clean temp cache",
                input_schema={}, output_schema={}, risk_level=RiskLevel.SYSTEM_CONFIG,
                permission_required=True, handler=lambda a: ToolResult(True, "Cleaned"),
            )
        )
        self.planner = TaskPlanner(self.tools)
        self.security = SecurityGate()
        self.estop = EmergencyStop(isolated=True)
        self.exec_mgr = ExecutionManager(self.db, self.tools, self.security, emergency_stop=self.estop)
        self.sched_events = ScheduleEventEmitter()

        self.hud_notifs = []
        self.voice_notifs = []
        self.mon_svc = MonitoringService(
            db=self.db,
            planner=self.planner,
            execution_manager=self.exec_mgr,
            execution_events=self.exec_mgr.events,
            schedule_events=self.sched_events,
            policy_config=MonitorPolicyConfig(min_sample_interval_seconds=1.0, global_notifications_per_minute=4),
            allowed_apps={"notepad", "calc"},
            emergency_stop=self.estop,
            on_hud_notify=lambda p: self.hud_notifs.append(p),
            on_voice_speak=lambda msg: self.voice_notifs.append(msg),
            is_voice_speaking=lambda: False,
            metrics_collector=self.collector,
            process_monitor=self.proc_mon,
            clock=self.clock.now,
        )

    def tearDown(self) -> None:
        self.mon_svc.stop(timeout=2.0)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_state_machines_and_validation(self) -> None:
        s = MonitorStateMachine.transition_monitor(MonitorState.ACTIVE, MonitorState.PAUSED, "m1")
        s = MonitorStateMachine.transition_monitor(s, MonitorState.ACTIVE, "m1")
        with self.assertRaises(MonitorStateTransitionError):
            MonitorStateMachine.transition_monitor(MonitorState.DISABLED, MonitorState.TRIGGERED, "m1")

        a = MonitorStateMachine.transition_alert(AlertState.DETECTED, AlertState.NOTIFIED, "a1")
        a = MonitorStateMachine.transition_alert(a, AlertState.ACKNOWLEDGED, "a1")
        a = MonitorStateMachine.transition_alert(a, AlertState.RESOLVED, "a1")
        with self.assertRaises(MonitorStateTransitionError):
            MonitorStateMachine.transition_alert(a, AlertState.NOTIFIED, "a1")

    def test_policy_security_opt_in_and_invalid_monitor_rejection(self) -> None:
        # 1. App monitoring without explicit opt-in must be rejected
        with self.assertRaises(MonitorPolicyViolationError):
            self.mon_svc.create_monitor(
                name="Unconsented App", monitor_type=MonitorType.APPLICATION,
                metric="app_running", operator=ConditionOperator.ABSENT, target="notepad",
                opt_in_confirmed=False,
            )

        # 2. Sensitive application blocked by privacy blocklist
        with self.assertRaises(MonitorPolicyViolationError):
            self.mon_svc.create_monitor(
                name="Blocked App", monitor_type=MonitorType.APPLICATION,
                metric="app_running", operator=ConditionOperator.ABSENT, target="keepass",
                opt_in_confirmed=True,
            )

        # 3. Invalid metric & out-of-range percentage threshold rejected
        with self.assertRaises(MonitorPolicyViolationError):
            self.mon_svc.create_monitor(
                name="Bad Metric", monitor_type=MonitorType.SYSTEM_METRIC,
                metric="keystrokes_per_minute", operator=ConditionOperator.GT, threshold=10.0,
            )
        with self.assertRaises(MonitorPolicyViolationError):
            self.mon_svc.create_monitor(
                name="Bad Pct", monitor_type=MonitorType.SYSTEM_METRIC,
                metric="cpu_percent", operator=ConditionOperator.GT, threshold=150.0,
            )

        # 4. Prohibited automated objective rejected
        with self.assertRaises(MonitorPolicyViolationError):
            self.mon_svc.create_monitor(
                name="Unsafe Action", monitor_type=MonitorType.SYSTEM_METRIC,
                metric="cpu_percent", operator=ConditionOperator.GT, threshold=90.0,
                action_policy="PREPARE_PLAN_FOR_REVIEW", proposed_objective="shutdown pc immediately",
            )

    def test_sustained_duration_hysteresis_dedup_cooldown_and_recovery(self) -> None:
        mon = self.mon_svc.create_monitor(
            name="Sustained CPU Monitor",
            monitor_type=MonitorType.SYSTEM_METRIC,
            metric="cpu_percent",
            operator=ConditionOperator.GT,
            threshold=80.0,
            duration_seconds=10.0,
            sample_interval_seconds=2.0,
            hysteresis=10.0,  # Recovers only when <= 70.0
            cooldown_seconds=60.0,
            severity=AlertSeverity.HIGH,
            voice_alert=True,
        )

        # t=0: single noisy spike (90%) -> starts observation window, must NOT alert yet
        self.samples_state["cpu_percent"] = MetricSample("cpu_percent", 90.0, True, "%")
        a1 = self.mon_svc.tick(self.clock.now())
        self.assertEqual(len(a1), 0)

        # t=5s: drops back to 50% before 10s window expires -> resets window cleanly!
        self.clock.advance(seconds=5)
        self.samples_state["cpu_percent"] = MetricSample("cpu_percent", 50.0, True, "%")
        self.assertEqual(len(self.mon_svc.tick(self.clock.now())), 0)

        # t=10s: sustained breach starts at 92%
        self.clock.advance(seconds=5)
        self.samples_state["cpu_percent"] = MetricSample("cpu_percent", 92.0, True, "%")
        self.assertEqual(len(self.mon_svc.tick(self.clock.now())), 0)

        # t=21s (11s sustained >= 10s) -> triggers ONE alert + HUD & voice notification
        self.clock.advance(seconds=11)
        triggered = self.mon_svc.tick(self.clock.now())
        self.assertEqual(len(triggered), 1)
        self.assertEqual(triggered[0].status, AlertState.NOTIFIED)
        self.assertEqual(len(self.hud_notifs), 1)
        self.assertEqual(len(self.voice_notifs), 1)

        # t=25s: still at 95% -> deduplicated, NO second alert storm!
        self.clock.advance(seconds=4)
        self.samples_state["cpu_percent"] = MetricSample("cpu_percent", 95.0, True, "%")
        self.assertEqual(len(self.mon_svc.tick(self.clock.now())), 0)
        self.assertEqual(len(self.hud_notifs), 1)

        # t=30s: drops to 75% (inside hysteresis band 70..80) -> NOT recovered yet!
        self.clock.advance(seconds=5)
        self.samples_state["cpu_percent"] = MetricSample("cpu_percent", 75.0, True, "%")
        self.mon_svc.tick(self.clock.now())
        self.assertEqual(self.mon_svc.get_monitor(mon.monitor_id).state, MonitorState.TRIGGERED)

        # t=35s: drops to 65% (<= 70.0) -> RECOVERED, alert resolved, recovery notification dispatched!
        self.clock.advance(seconds=5)
        self.samples_state["cpu_percent"] = MetricSample("cpu_percent", 65.0, True, "%")
        self.mon_svc.tick(self.clock.now())
        self.assertEqual(self.mon_svc.get_monitor(mon.monitor_id).state, MonitorState.ACTIVE)
        resolved_alert = self.mon_svc.repository.get_alert(triggered[0].alert_id)
        self.assertTrue(resolved_alert.is_recovered)
        self.assertEqual(resolved_alert.status, AlertState.RESOLVED)
        self.assertEqual(len(self.hud_notifs), 2)  # Trigger + Recovery

        # t=40..52s: immediate re-breach while inside 60s cooldown -> alert created as SUPPRESSED, no noise!
        self.clock.advance(seconds=5)
        self.samples_state["cpu_percent"] = MetricSample("cpu_percent", 95.0, True, "%")
        self.mon_svc.tick(self.clock.now())
        self.clock.advance(seconds=11)
        suppressed = self.mon_svc.tick(self.clock.now())
        self.assertEqual(len(suppressed), 1)
        self.assertEqual(suppressed[0].status, AlertState.SUPPRESSED)
        self.assertEqual(len(self.hud_notifs), 2)

    def test_unavailable_sensor_does_not_trigger_false_alarm(self) -> None:
        self.mon_svc.create_monitor(
            name="Battery Low", monitor_type=MonitorType.SYSTEM_METRIC,
            metric="battery_percent", operator=ConditionOperator.LT, threshold=20.0,
        )
        # Battery sample is unavailable (None, available=False)
        alerts = self.mon_svc.tick(self.clock.now())
        self.assertEqual(len(alerts), 0)

    def test_t6_and_t7_event_driven_alert_integration_and_grounded_ai_advisory(self) -> None:
        self.mon_svc.create_monitor(
            name="T6 Task Watcher", monitor_type=MonitorType.EXECUTION_TASK,
            metric="task_failure", operator=ConditionOperator.FAILED,
        )
        self.mon_svc.create_monitor(
            name="T7 Sched Watcher", monitor_type=MonitorType.SCHEDULER,
            metric="schedule_failure", operator=ConditionOperator.FAILED,
        )

        # Emit T6 failure event & T7 policy rejection event
        self.exec_mgr.events.emit(
            ExecutionEventType.TASK_FAILED, task_id="task_999", payload={"error": "Timeout"}
        )
        self.sched_events.emit(
            ScheduleEventType.POLICY_REJECTED, schedule_id="sched_888", t6_task_id="task_999", outcome="REJECTED"
        )

        alerts = self.mon_svc.tick(self.clock.now())
        self.assertEqual(len(alerts), 2)
        self.assertTrue(any(a.related_task_id == "task_999" for a in alerts))
        self.assertTrue(any(a.related_schedule_id == "sched_888" for a in alerts))

        # Grounded AI advisory separates facts vs inference & remains advisory-only
        adv = self.mon_svc.explain_alert(alerts[0].alert_id)
        self.assertTrue(adv.is_advisory_only)
        self.assertTrue(adv.requires_approval)
        self.assertTrue(any("task_999" in f for f in adv.observed_facts))

    def test_quiet_hours_and_global_rate_limiting_noise_control(self) -> None:
        self.mon_svc.notifier.local_time_provider = lambda: datetime(2026, 7, 1, 23, 30)  # 11:30 PM local
        mon = self.mon_svc.create_monitor(
            name="Night Voice Suppressed", monitor_type=MonitorType.SYSTEM_METRIC,
            metric="cpu_percent", operator=ConditionOperator.GT, threshold=50.0,
            severity=AlertSeverity.MEDIUM, voice_alert=True,
            quiet_hours_start="22:00", quiet_hours_end="07:00",
        )
        self.samples_state["cpu_percent"] = MetricSample("cpu_percent", 80.0, True, "%")
        alerts = self.mon_svc.tick(self.clock.now())
        self.assertEqual(len(alerts), 1)
        # Voice must be suppressed during quiet hours!
        self.assertEqual(len(self.voice_notifs), 0)

    def test_restart_recovery_preserves_dedup_and_cooldowns_and_emergencystop(self) -> None:
        mon = self.mon_svc.create_monitor(
            name="Persist Monitor", monitor_type=MonitorType.SYSTEM_METRIC,
            metric="memory_percent", operator=ConditionOperator.GT, threshold=80.0,
            cooldown_seconds=300.0,
        )
        self.samples_state["memory_percent"] = MetricSample("memory_percent", 90.0, True, "%")
        alerts = self.mon_svc.tick(self.clock.now())
        self.assertEqual(len(alerts), 1)

        # Simulate restart with fresh MonitoringService pointing to same SQLite DB
        svc2 = MonitoringService(
            db=self.db,
            metrics_collector=self.collector,
            process_monitor=self.proc_mon,
            emergency_stop=self.estop,
            on_hud_notify=lambda p: self.hud_notifs.append(p),
            clock=self.clock.now,
        )
        svc2.recovery.recover_state()

        # On immediate tick after restart, deduplication prevents re-alerting for the active condition
        self.clock.advance(seconds=10)
        dup = svc2.tick(self.clock.now())
        self.assertEqual(len(dup), 0)

        # EmergencyStop halts monitoring engine ticks
        self.estop.trigger("Test halt")
        self.assertEqual(len(svc2.tick(self.clock.now())), 0)
        svc2.stop(timeout=1.0)

    def test_global_rate_limit_aggregation_plan_prep_redaction_and_worker_shutdown(self) -> None:
        # 1. Global rate limit = 4/min; create 6 independent CPU monitors and trigger all
        for i in range(6):
            self.mon_svc.create_monitor(
                name=f"Burst Mon {i}", monitor_type=MonitorType.SYSTEM_METRIC,
                metric="cpu_percent", operator=ConditionOperator.GT, threshold=10.0,
                severity=AlertSeverity.MEDIUM, cooldown_seconds=0.0,
            )
        self.samples_state["cpu_percent"] = MetricSample("cpu_percent", 55.0, True, "%")
        alerts = self.mon_svc.tick(self.clock.now())
        self.assertEqual(len(alerts), 6)
        suppressed = [a for a in alerts if a.status == AlertState.SUPPRESSED]
        self.assertGreaterEqual(len(suppressed), 2)
        agg = self.mon_svc.notifier.drain_aggregated_summary()
        self.assertGreaterEqual(len(agg), 2)

        # 2. T5 Plan Preparation without T6 execution
        m_plan = self.mon_svc.create_monitor(
            name="Disk Advisory Plan", monitor_type=MonitorType.SYSTEM_METRIC,
            metric="disk_free_gb", operator=ConditionOperator.LT, threshold=20.0,
            action_policy="PREPARE_PLAN_FOR_REVIEW",
            proposed_objective="Open notepad to review cleanup notes",
        )
        self.samples_state["disk_free_gb"] = MetricSample("disk_free_gb", 5.0, True, "GB")
        self.clock.advance(minutes=2)
        plan_alerts = self.mon_svc.tick(self.clock.now())
        target_alert = next((a for a in plan_alerts if a.monitor_id == m_plan.monitor_id), None)
        self.assertIsNotNone(target_alert)
        # No T6 task should have been auto-executed for the prepared advisory plan!
        self.assertEqual(len(self.exec_mgr.list_tasks()), 0)

        # 3. Sensitive data redaction in monitor events
        evt = self.mon_svc.events.emit(
            MonitorEventType.ADVISORY_GENERATED,
            monitor_id=m_plan.monitor_id,
            metadata={"api_key": "secret-999", "safe": "ok"},
        )
        self.assertEqual(evt.metadata["api_key"], "[REDACTED]")

        # 4. Bounded worker start/stop lifecycle
        self.assertTrue(self.mon_svc.start())
        self.assertTrue(self.mon_svc.engine.is_running)
        self.mon_svc.stop(timeout=2.0)
        self.assertFalse(self.mon_svc.engine.is_running)



class TestVoiceAndUIMonitoring(unittest.TestCase):
    """Tests for NL/Voice monitoring commands, JarvisAssistant integration, and headless PySide6 UI."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(["-platform", "offscreen"])

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = Path(self.temp_dir) / "test_mon_ui.db"
        self.config = JarvisConfig(llm_provider="mock", db_path=self.db_path)
        self.assistant = JarvisAssistant(self.config)

    def tearDown(self) -> None:
        self.assistant.stop()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_nl_and_assistant_voice_monitoring_commands(self) -> None:
        # 1. Create CPU monitor via natural query
        r1 = self.assistant.process("Monitor my CPU usage")
        self.assertEqual(r1.action_executed, "create_monitor")
        self.assertIn("mon_", r1.text)

        # 2. Create disk monitor
        r2 = self.assistant.process("Alert me if my disk space becomes low")
        self.assertEqual(r2.action_executed, "create_monitor")

        # 3. Ambiguous app request clarifies instead of guessing
        r_amb = self.assistant.process("Monitor this application")
        self.assertIn("which specific", r_amb.text.lower())

        # 4. List alerts
        r3 = self.assistant.process("What alerts do I have?")
        self.assertEqual(r3.action_executed, "list_alerts")

        # 5. Pause & resume monitor
        r4 = self.assistant.process("Pause the CPU monitor")
        self.assertEqual(r4.action_executed, "pause_monitor")

        r5 = self.assistant.process("Resume monitoring")
        self.assertEqual(r5.action_executed, "resume_monitor")

        # 6. Disable monitor
        r6 = self.assistant.process("Disable my disk monitor")
        self.assertEqual(r6.action_executed, "disable_monitor")

        # 7. Scheduler health summary
        r7 = self.assistant.process("What happened to my scheduled tasks?")
        self.assertEqual(r7.action_executed, "scheduler_health_summary")

    def test_monitoring_dashboard_ui_controls(self) -> None:
        mon = self.assistant.monitoring_service.create_monitor(
            name="UI RAM Monitor", monitor_type=MonitorType.SYSTEM_METRIC,
            metric="memory_percent", operator=ConditionOperator.GT, threshold=95.0,
        )
        # Raise a test alert via alert_manager so alert controls are exercised too
        alert = self.assistant.monitoring_service.alert_manager.raise_alert(
            monitor=mon, title="High RAM", description="RAM > 95%",
            observed_value="96%", expected_condition="> 95%",
        )

        dlg = MonitoringDashboardDialog(
            self.assistant.monitoring_service,
            scheduler_service=self.assistant.scheduler_service,
            execution_manager=self.assistant.execution_manager,
        )
        self.assertEqual(dlg.mon_table.rowCount(), 1)
        self.assertEqual(dlg.alert_table.rowCount(), 1)

        # Pause & Resume monitor
        dlg.mon_table.selectRow(0)
        dlg.on_pause_monitor()
        self.assertEqual(self.assistant.monitoring_service.get_monitor(mon.monitor_id).state, MonitorState.PAUSED)
        dlg.on_resume_monitor()
        self.assertEqual(self.assistant.monitoring_service.get_monitor(mon.monitor_id).state, MonitorState.ACTIVE)

        # Acknowledge & Explain alert
        dlg.alert_table.selectRow(0)
        dlg.on_ack_alert()
        self.assertEqual(self.assistant.monitoring_service.repository.get_alert(alert.alert_id).status, AlertState.ACKNOWLEDGED)
        dlg.on_explain_alert()
        self.assertIn("ADVISORY", dlg.advisory_text.toPlainText())

        # Confirmed Delete Monitor
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            dlg.on_delete_monitor()
        self.assertEqual(dlg.mon_table.rowCount(), 0)

        dlg.timer.stop()
        dlg.close()

        # Editor dialog test
        ed = MonitorEditorDialog(self.assistant.monitoring_service)
        ed.input_name.setText("UI Created Battery")
        ed.combo_metric.setCurrentText("battery_percent")
        ed.combo_op.setCurrentText(ConditionOperator.LT.value)
        ed.spin_threshold.setValue(15.0)
        ed._on_save()
        self.assertIsNotNone(ed.saved_monitor)
        ed.close()


if __name__ == "__main__":
    unittest.main()
