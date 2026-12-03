"""Stage 1: Startup, shutdown, partial-init cleanup, and single-instance lock reliability tests."""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.core.assistant import JarvisAssistant
from jarvis.core.lifecycle import LifecycleState, SingleInstanceGuard
from tests.reliability.harness import make_isolated_config


class TestLifecycleReliability(unittest.TestCase):
    """Validate repeatable startup/shutdown cycles, shutdown races, and partial init cleanup."""

    def test_repeated_startup_shutdown_five_cycles_no_thread_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_isolated_config(tmp)
            baseline_threads = threading.active_count()
            durations = []
            for _ in range(5):
                t0 = time.perf_counter()
                inst = JarvisAssistant(cfg)
                self.assertEqual(inst.lifecycle_state, LifecycleState.READY)
                t_start = time.perf_counter() - t0
                t1 = time.perf_counter()
                inst.stop()
                inst.stop()  # Repeated idempotent stop
                t_stop = time.perf_counter() - t1
                durations.append((t_start, t_stop))
                self.assertEqual(inst.lifecycle_state, LifecycleState.STOPPED)

            time.sleep(0.15)
            self.assertLessEqual(threading.active_count(), baseline_threads + 1)
            self.assertEqual(len(durations), 5)

    def test_partial_initialization_failure_cleans_already_started_threads(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_isolated_config(tmp)
            baseline_threads = threading.active_count()
            with patch(
                "jarvis.monitoring.monitoring_service.MonitoringService.start",
                side_effect=RuntimeError("Simulated mid-init monitoring failure"),
            ):
                with self.assertRaises(RuntimeError):
                    JarvisAssistant(cfg)
            time.sleep(0.15)
            self.assertLessEqual(threading.active_count(), baseline_threads + 1)

    def test_concurrent_shutdown_while_processing_is_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_isolated_config(tmp)
            inst = JarvisAssistant(cfg)
            errors = []

            def _worker_req():
                try:
                    for _ in range(4):
                        inst.process("what time is it")
                except Exception as exc:
                    errors.append(exc)

            t = threading.Thread(target=_worker_req, daemon=True)
            t.start()
            time.sleep(0.05)
            # Trigger concurrent stops
            s1 = threading.Thread(target=inst.stop, daemon=True)
            s2 = threading.Thread(target=inst.stop, daemon=True)
            s1.start()
            s2.start()
            s1.join(timeout=10.0)
            s2.join(timeout=10.0)
            t.join(timeout=10.0)
            self.assertEqual(errors, [])
            self.assertEqual(inst.lifecycle_state, LifecycleState.STOPPED)
            rejected = inst.process("check time")
            self.assertEqual(rejected.action_executed, "lifecycle_rejected")

    def test_single_instance_conflict_and_stale_lock_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "jarvis.instance.lock"
            # Simulate leftover empty stale file on disk
            lock_path.write_text("", encoding="utf-8")
            g1 = SingleInstanceGuard(lock_path)
            g2 = SingleInstanceGuard(lock_path)
            self.assertTrue(g1.acquire())
            self.assertFalse(g2.acquire())
            g1.release()
            self.assertTrue(g2.acquire())
            g2.release()

    def test_shutdown_during_tts_and_active_async_task_execution(self):
        from jarvis.planner.models import (
            ParsedObjective,
            PlanRiskSummary,
            PlanStatus,
            PlanStep,
            StepRiskLevel,
            TaskPlan,
        )
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_isolated_config(tmp)
            inst = JarvisAssistant(cfg)
            inst.synthesizer.speak("Long running shutdown safety announcement.", async_mode=True)
            plan = TaskPlan(
                plan_id="plan_shutdown_mid_exec",
                objective=ParsedObjective("tell time", "tell time", "tell_time"),
                summary="Mid-shutdown task test",
                status=PlanStatus.VALID,
                risk_summary=PlanRiskSummary(StepRiskLevel.LOW, 0, 0, False),
                steps=[
                    PlanStep(
                        step_id="s1",
                        sequence=1,
                        title="Time step",
                        action_objective="tell_time",
                        tool_name="tell_time",
                        tool_input={},
                        risk_level=StepRiskLevel.LOW,
                        requires_approval=False,
                    )
                ],
            )
            inst.execute_plan(plan, execute_async=True)
            inst.stop()
            self.assertEqual(inst.lifecycle_state, LifecycleState.STOPPED)

    def test_database_initialization_failure_cleans_up_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_isolated_config(tmp)
            with patch("jarvis.memory.database.DatabaseManager.init_schema", side_effect=OSError("DB init failure")):
                with self.assertRaises(OSError):
                    JarvisAssistant(cfg)


if __name__ == "__main__":
    unittest.main()
