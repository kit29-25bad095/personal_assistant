"""Stage 5b: Monitoring limits, sensor exception isolation, hysteresis, cooldown & restart recovery tests."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.memory.database import DatabaseManager
from jarvis.monitoring.exceptions import MonitorPolicyViolationError
from jarvis.monitoring.models import AlertSeverity, ConditionOperator, MetricSample, MonitorType
from jarvis.monitoring.monitor_policy import MonitorPolicyConfig
from jarvis.monitoring.monitoring_service import MonitoringService
from jarvis.monitoring.system_metrics import SystemMetricsCollector


class TestMonitoringReliability(unittest.TestCase):
    """Stress MonitoringService bounds, hysteresis, cooldown, sensor faults, and recovery."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = DatabaseManager(Path(self._tmp.name) / "mon_rel.db")
        self.stop_flag = EmergencyStop(isolated=True)
        self.clock_now = [datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)]
        self.sample_val = [15.0]
        self.fail_sensor = [False]

        def _custom_sampler(ts: float):
            if self.fail_sensor[0]:
                raise OSError("Simulated WMI/sensor device offline")
            return {
                "cpu_percent": MetricSample(
                    metric_name="cpu_percent",
                    value=self.sample_val[0],
                    available=True,
                    unit="%",
                    collected_at=ts,
                )
            }

        self.collector = SystemMetricsCollector(custom_sampler=_custom_sampler)
        self.hud_alerts = []
        self.mon = MonitoringService(
            db=self.db,
            policy_config=MonitorPolicyConfig(max_monitors=40, min_sample_interval_seconds=2.0),
            emergency_stop=self.stop_flag,
            on_hud_notify=self.hud_alerts.append,
            metrics_collector=self.collector,
            clock=lambda: self.clock_now[0],
        )

    def tearDown(self):
        self.mon.stop(timeout=2.0)
        self._tmp.cleanup()

    def test_maximum_40_monitors_and_min_polling_interval_enforced(self):
        for i in range(40):
            self.mon.create_monitor(
                name=f"CapMon-{i}",
                monitor_type=MonitorType.SYSTEM_METRIC,
                metric="cpu_percent",
                operator=ConditionOperator.GTE,
                threshold=95.0,
                sample_interval_seconds=2.0,
                severity=AlertSeverity.LOW,
            )
        with self.assertRaises(MonitorPolicyViolationError):
            self.mon.create_monitor(
                name="OverflowMon-41",
                monitor_type=MonitorType.SYSTEM_METRIC,
                metric="cpu_percent",
                operator=ConditionOperator.GTE,
                threshold=95.0,
                sample_interval_seconds=2.0,
            )
        with self.assertRaises(MonitorPolicyViolationError):
            self.mon.create_monitor(
                name="TooFastMon",
                monitor_type=MonitorType.SYSTEM_METRIC,
                metric="cpu_percent",
                operator=ConditionOperator.GTE,
                threshold=95.0,
                sample_interval_seconds=0.1,
            )

    def test_sensor_exception_sustained_crossing_hysteresis_cooldown_and_restart(self):
        m = self.mon.create_monitor(
            name="Sustained CPU Monitor",
            monitor_type=MonitorType.SYSTEM_METRIC,
            metric="cpu_percent",
            operator=ConditionOperator.GTE,
            threshold=80.0,
            duration_seconds=5.0,
            hysteresis=5.0,
            cooldown_seconds=60.0,
            severity=AlertSeverity.HIGH,
            notify_on_trigger=True,
        )

        # 1. Sensor failure must never crash tick
        self.fail_sensor[0] = True
        self.assertEqual(self.mon.tick(now_utc=self.clock_now[0]), [])
        self.fail_sensor[0] = False

        # 2. First high spike starts sustained duration timer without instant trigger
        self.clock_now[0] += timedelta(seconds=6)
        self.sample_val[0] = 88.0
        a0 = self.mon.tick(now_utc=self.clock_now[0])
        self.assertEqual(len(a0), 0)

        # 3. Sustained past 5s triggers once
        self.clock_now[0] += timedelta(seconds=6)
        a1 = self.mon.tick(now_utc=self.clock_now[0])
        self.assertEqual(len(a1), 1)
        self.assertEqual(len(self.hud_alerts), 1)

        # 4. Inside cooldown window: no flood
        self.clock_now[0] += timedelta(seconds=10)
        a2 = self.mon.tick(now_utc=self.clock_now[0])
        self.assertEqual(len(a2), 0)

        # 5. Restart MonitoringService pointing to same DB preserves monitor & alert history
        self.mon.stop(timeout=2.0)
        restarted = MonitoringService(
            db=self.db,
            emergency_stop=self.stop_flag,
            metrics_collector=self.collector,
            clock=lambda: self.clock_now[0],
        )
        try:
            self.assertEqual(restarted.get_monitor(m.monitor_id).name, "Sustained CPU Monitor")
            self.assertGreaterEqual(len(restarted.list_alerts(limit=10)), 1)
        finally:
            restarted.stop(timeout=2.0)

    def test_monitoring_cannot_autonomously_execute_high_risk_actions(self):
        from jarvis.security.authorization_service import CentralAuthorizationService
        from jarvis.security.models import AuthorizationRequest, SecurityDecisionType, SubjectContext

        auth = CentralAuthorizationService(db=self.db, emergency_stop=self.stop_flag)
        subj = SubjectContext(session_id="default", subject_id="t8_monitor", subject_type="monitoring_advisory")
        req = AuthorizationRequest(action="delete_file", tool_name="fs_delete", is_background=True)
        dec = auth.authorize(subj, req)
        self.assertEqual(dec.decision, SecurityDecisionType.DENY)
        self.assertFalse(dec.allowed)


if __name__ == "__main__":
    unittest.main()
