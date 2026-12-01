"""Comprehensive deterministic test suite for Phase T7 Persistent Advanced Scheduler."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtWidgets import QApplication, QMessageBox

from jarvis.agent.tool_registry import RiskLevel, ToolDefinition, ToolRegistry, ToolResult
from jarvis.automation.permissions import SecurityGate
from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant
from jarvis.execution import ExecutionManager, ExecutionPolicy, TaskState
from jarvis.memory.database import DatabaseManager
from jarvis.planner.models import (
    ParsedObjective,
    PlanDependencyGraph,
    PlanRiskSummary,
    PlanStatus,
    PlanStep,
    StepRiskLevel,
    TaskPlan,
)
from jarvis.planner.task_planner import TaskPlanner
from jarvis.scheduler import (
    InvalidRecurrenceError,
    InvalidScheduleError,
    MissedRunPolicyType,
    OccurrenceState,
    RecurrenceEngine,
    RecurrenceFrequency,
    RecurrenceRule,
    ScheduleEventType,
    ScheduleNotFoundError,
    SchedulePolicyConfig,
    SchedulePolicyViolationError,
    ScheduleRecord,
    ScheduleRiskTier,
    ScheduleState,
    ScheduleStateMachine,
    ScheduleStateTransitionError,
    ScheduleType,
    SchedulerService,
    TimezoneResolutionError,
    TimezoneService,
    parse_natural_schedule,
)
from jarvis.ui.scheduler_panel import ScheduleEditorDialog, SchedulerMonitorDialog


class FakeClock:
    """Deterministic injectable clock for fast, flake-free scheduling tests."""

    def __init__(self, initial_utc: datetime) -> None:
        self.current = initial_utc.astimezone(timezone.utc)

    def now(self) -> datetime:
        return self.current

    def advance(self, **kwargs) -> datetime:
        self.current = self.current + timedelta(**kwargs)
        return self.current


class TestTimezoneAndDST(unittest.TestCase):
    """Tests for canonical UTC conversion, Windows timezone mapping, and DST edge cases."""

    def test_iana_and_windows_timezone_resolution(self) -> None:
        self.assertEqual(TimezoneService.normalize_timezone_name("India Standard Time"), "Asia/Kolkata")
        self.assertEqual(TimezoneService.normalize_timezone_name("Eastern Standard Time"), "America/New_York")
        self.assertEqual(TimezoneService.normalize_timezone_name("UTC"), "UTC")

        with self.assertRaises(TimezoneResolutionError):
            TimezoneService.get_tzinfo("Invalid/Nonexistent_Zone_123")

    def test_dst_spring_forward_nonexistent_time(self) -> None:
        # 2026-03-08 02:30 does not exist in America/New_York (clocks jump 02:00 -> 03:00 EDT)
        gap_dt = datetime(2026, 3, 8, 2, 30)
        resolved = TimezoneService.resolve_local_datetime(
            gap_dt, "America/New_York", nonexistent_policy="shift_forward"
        )
        self.assertTrue(resolved.is_nonexistent)
        self.assertTrue(resolved.was_adjusted)
        self.assertEqual(resolved.local_datetime.hour, 3)
        self.assertEqual(resolved.local_datetime.minute, 30)

        with self.assertRaises(TimezoneResolutionError):
            TimezoneService.resolve_local_datetime(
                gap_dt, "America/New_York", nonexistent_policy="reject"
            )

    def test_dst_fall_back_ambiguous_time_and_no_double_fire(self) -> None:
        # 2026-11-01 01:30 occurs twice in America/New_York (EDT fold=0, EST fold=1)
        ambig_dt = datetime(2026, 11, 1, 1, 30)
        res0 = TimezoneService.resolve_local_datetime(ambig_dt, "America/New_York", ambiguous_fold=0)
        res1 = TimezoneService.resolve_local_datetime(ambig_dt, "America/New_York", ambiguous_fold=1)

        self.assertTrue(res0.is_ambiguous)
        self.assertTrue(res1.is_ambiguous)
        self.assertNotEqual(res0.utc_datetime, res1.utc_datetime)
        self.assertEqual((res1.utc_datetime - res0.utc_datetime).total_seconds(), 3600)

        # Daily recurrence at 01:30 America/New_York after fold=0 must advance to Nov 2, NOT fire again at fold=1!
        rec = RecurrenceEngine()
        rule = RecurrenceRule(frequency=RecurrenceFrequency.DAILY, time_of_day="01:30")
        nxt = rec.compute_next_occurrence(rule, "America/New_York", after_utc=res0.utc_datetime)
        self.assertIsNotNone(nxt)
        nxt_local = nxt.astimezone(TimezoneService.get_tzinfo("America/New_York"))
        self.assertEqual(nxt_local.date().day, 2)
        self.assertEqual(nxt_local.hour, 1)
        self.assertEqual(nxt_local.minute, 30)


class TestRecurrenceEngine(unittest.TestCase):
    """Tests for bounded recurrence validation, calendar math, and limits."""

    def setUp(self) -> None:
        self.engine = RecurrenceEngine(min_interval_seconds=60)

    def test_daily_weekly_weekdays_and_monthly_recurrence(self) -> None:
        anchor = datetime(2026, 1, 30, 8, 0, tzinfo=timezone.utc)

        # Daily
        r_daily = RecurrenceRule(frequency=RecurrenceFrequency.DAILY, time_of_day="09:00")
        nxt = self.engine.compute_next_occurrence(r_daily, "UTC", anchor)
        self.assertEqual(nxt, datetime(2026, 1, 30, 9, 0, tzinfo=timezone.utc))

        # Specific Weekdays (Monday & Friday -> Jan 30, 2026 is Friday)
        r_wd = RecurrenceRule(
            frequency=RecurrenceFrequency.SPECIFIC_WEEKDAYS,
            weekdays=[0, 4],
            time_of_day="08:00",
        )
        nxt_wd = self.engine.compute_next_occurrence(r_wd, "UTC", anchor)
        # Next after Jan 30 08:00 UTC is Monday Feb 2 08:00 UTC
        self.assertEqual(nxt_wd, datetime(2026, 2, 2, 8, 0, tzinfo=timezone.utc))

        # Monthly on 31st -> Feb 2026 clamps cleanly to Feb 28!
        r_mon = RecurrenceRule(
            frequency=RecurrenceFrequency.MONTHLY,
            day_of_month=31,
            time_of_day="10:00",
        )
        nxt_mon = self.engine.compute_next_occurrence(
            r_mon, "UTC", datetime(2026, 1, 31, 11, 0, tzinfo=timezone.utc)
        )
        self.assertEqual(nxt_mon, datetime(2026, 2, 28, 10, 0, tzinfo=timezone.utc))

    def test_invalid_recurrence_rejection(self) -> None:
        with self.assertRaises(InvalidRecurrenceError):
            self.engine.validate_rule(
                RecurrenceRule(frequency=RecurrenceFrequency.DAILY, interval=0, time_of_day="09:00")
            )
        with self.assertRaises(InvalidRecurrenceError):
            self.engine.validate_rule(
                RecurrenceRule(frequency=RecurrenceFrequency.SPECIFIC_WEEKDAYS, weekdays=[], time_of_day="09:00")
            )
        with self.assertRaises(InvalidRecurrenceError):
            self.engine.validate_rule(
                RecurrenceRule(frequency=RecurrenceFrequency.DAILY, time_of_day="25:99")
            )
        with self.assertRaises(InvalidRecurrenceError):
            self.engine.validate_rule(
                RecurrenceRule(frequency=RecurrenceFrequency.INTERVAL, interval=1, interval_unit="seconds")
            )

    def test_end_date_and_execution_limit(self) -> None:
        anchor = datetime(2026, 5, 1, 8, 0, tzinfo=timezone.utc)
        end_ts = datetime(2026, 5, 2, 0, 0, tzinfo=timezone.utc).timestamp()
        r = RecurrenceRule(
            frequency=RecurrenceFrequency.DAILY,
            time_of_day="09:00",
            end_date_utc=end_ts,
            max_executions=2,
        )
        nxt = self.engine.compute_next_occurrence(r, "UTC", anchor, execution_count=2)
        self.assertIsNone(nxt)

        nxt_after_end = self.engine.compute_next_occurrence(
            r, "UTC", datetime(2026, 5, 2, 10, 0, tzinfo=timezone.utc), execution_count=1
        )
        self.assertIsNone(nxt_after_end)


class TestSchedulerCoreAndIntegration(unittest.TestCase):
    """Full lifecycle, idempotency, missed runs, security, T5/T6 integration, and crash recovery tests."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = Path(self.temp_dir) / "test_sched.db"
        self.db = DatabaseManager(self.db_path)
        self.clock = FakeClock(datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc))

        self.tool_registry = ToolRegistry()
        self.exec_calls = []
        self.tool_registry.register(
            ToolDefinition(
                name="tell_time",
                description="Read-only mock time tool",
                input_schema={},
                output_schema={},
                risk_level=RiskLevel.READ_ONLY,
                is_read_only=True,
                handler=lambda args: (
                    self.exec_calls.append(("tell_time", args))
                    or ToolResult(success=True, output="08:00 AM", is_verified=True)
                ),
            )
        )
        self.tool_registry.register(
            ToolDefinition(
                name="open_notepad",
                description="Reversible notepad tool",
                input_schema={},
                output_schema={},
                risk_level=RiskLevel.REVERSIBLE,
                is_read_only=False,
                is_reversible=True,
                handler=lambda args: (
                    self.exec_calls.append(("open_notepad", args))
                    or ToolResult(success=True, output="Notepad launched", is_verified=True)
                ),
            )
        )
        self.tool_registry.register(
            ToolDefinition(
                name="clean_system_cache",
                description="High risk system purge tool",
                input_schema={},
                output_schema={},
                risk_level=RiskLevel.SYSTEM_CONFIG,
                permission_required=True,
                is_read_only=False,
                is_reversible=False,
                handler=lambda args: (
                    self.exec_calls.append(("clean_system_cache", args))
                    or ToolResult(success=True, output="Cleaned", is_verified=True)
                ),
            )
        )
        self.tool_registry.register(
            ToolDefinition(
                name="system_shutdown",
                description="Critical risk shutdown tool",
                input_schema={},
                output_schema={},
                risk_level=RiskLevel.CRITICAL,
                permission_required=True,
                is_read_only=False,
                is_reversible=False,
                handler=lambda args: ToolResult(success=True, output="Shutdown"),
            )
        )

        self.security = SecurityGate(require_confirmation=True, timeout_seconds=60)
        self.emergency_stop = EmergencyStop(isolated=True)
        self.planner = TaskPlanner(self.tool_registry)
        self.exec_mgr = ExecutionManager(
            db=self.db,
            tool_registry=self.tool_registry,
            security_gate=self.security,
            emergency_stop=self.emergency_stop,
        )
        self.reminder_notifications = []
        self.scheduler = SchedulerService(
            db=self.db,
            planner=self.planner,
            execution_manager=self.exec_mgr,
            emergency_stop=self.emergency_stop,
            on_reminder_due=lambda item: self.reminder_notifications.append(item),
            clock=self.clock.now,
        )

    def tearDown(self) -> None:
        self.scheduler.stop(timeout=2.0)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # -------------------------------------------------------------------------
    # State Machines
    # -------------------------------------------------------------------------

    def test_schedule_and_occurrence_state_machines(self) -> None:
        s = ScheduleStateMachine.transition_schedule(ScheduleState.ACTIVE, ScheduleState.PAUSED, "s1")
        self.assertEqual(s, ScheduleState.PAUSED)
        s = ScheduleStateMachine.transition_schedule(s, ScheduleState.COMPLETED, "s1")
        with self.assertRaises(ScheduleStateTransitionError):
            ScheduleStateMachine.transition_schedule(s, ScheduleState.ACTIVE, "s1")

        o = ScheduleStateMachine.transition_occurrence(OccurrenceState.PENDING, OccurrenceState.DUE, "o1")
        o = ScheduleStateMachine.transition_occurrence(o, OccurrenceState.QUEUED, "o1")
        o = ScheduleStateMachine.transition_occurrence(o, OccurrenceState.DISPATCHED, "o1")
        o = ScheduleStateMachine.transition_occurrence(o, OccurrenceState.COMPLETED, "o1")
        with self.assertRaises(ScheduleStateTransitionError):
            ScheduleStateMachine.transition_occurrence(o, OccurrenceState.QUEUED, "o1")

    # -------------------------------------------------------------------------
    # One-time & Recurring Execution + Persistence Across Restart
    # -------------------------------------------------------------------------

    def test_one_time_schedule_validation_and_execution(self) -> None:
        # Reject past schedule
        with self.assertRaises(InvalidScheduleError):
            self.scheduler.create_one_time_schedule(
                name="Past Task",
                objective="tell time",
                run_at=self.clock.now() - timedelta(minutes=10),
                timezone_name="UTC",
            )

        # Future schedule 5 mins ahead
        sched = self.scheduler.create_one_time_schedule(
            name="Time Check",
            objective="Tell me the current time",
            run_at=self.clock.now() + timedelta(minutes=5),
            timezone_name="UTC",
            action_type="tool",
            tool_name="tell_time",
        )
        self.assertEqual(sched.status, ScheduleState.ACTIVE)

        # Tick before due -> no execution
        outcomes = self.scheduler.tick(now_utc=self.clock.now())
        self.assertEqual(len(outcomes), 0)
        self.assertEqual(len(self.exec_calls), 0)

        # Advance past due -> executes via T6 and transitions schedule to COMPLETED
        self.clock.advance(minutes=6)
        outcomes = self.scheduler.tick(now_utc=self.clock.now())
        self.assertEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0].success)
        self.assertEqual(outcomes[0].occurrence_state, OccurrenceState.COMPLETED)
        self.assertIsNotNone(outcomes[0].t6_task_id)
        self.assertEqual(len(self.exec_calls), 1)

        reloaded = self.scheduler.get_schedule(sched.schedule_id)
        self.assertEqual(reloaded.status, ScheduleState.COMPLETED)
        self.assertEqual(reloaded.execution_count, 1)

    def test_persistence_across_restart_and_edit_history(self) -> None:
        rule = RecurrenceRule(frequency=RecurrenceFrequency.DAILY, time_of_day="09:00")
        sched = self.scheduler.create_recurring_schedule(
            name="Daily Time",
            objective="Tell time",
            recurrence_rule=rule,
            timezone_name="UTC",
            action_type="tool",
            tool_name="tell_time",
        )
        self.scheduler.edit_schedule(sched.schedule_id, name="Daily Time v2")

        # Re-instantiate SchedulerService against same SQLite DB
        svc2 = SchedulerService(
            db=self.db,
            planner=self.planner,
            execution_manager=self.exec_mgr,
            emergency_stop=self.emergency_stop,
            clock=self.clock.now,
        )
        loaded = svc2.get_schedule(sched.schedule_id)
        self.assertEqual(loaded.name, "Daily Time v2")
        self.assertEqual(loaded.version, 2)
        svc2.stop(timeout=1.0)

    # -------------------------------------------------------------------------
    # Missed-Run Policies
    # -------------------------------------------------------------------------

    def test_missed_run_skip_vs_run_once_vs_bounded_catchup(self) -> None:
        base_rule = RecurrenceRule(frequency=RecurrenceFrequency.DAILY, time_of_day="09:00")

        s_skip = self.scheduler.create_recurring_schedule(
            name="Skip Policy",
            objective="Tell time",
            recurrence_rule=base_rule,
            timezone_name="UTC",
            action_type="tool",
            tool_name="tell_time",
            missed_run_policy=MissedRunPolicyType.SKIP_MISSED,
        )
        s_once = self.scheduler.create_recurring_schedule(
            name="Once Policy",
            objective="Tell time",
            recurrence_rule=base_rule,
            timezone_name="UTC",
            action_type="tool",
            tool_name="tell_time",
            missed_run_policy=MissedRunPolicyType.RUN_ONCE_AFTER_MISSED,
        )
        s_catch = self.scheduler.create_recurring_schedule(
            name="Bounded Catchup",
            objective="Tell time",
            recurrence_rule=base_rule,
            timezone_name="UTC",
            action_type="tool",
            tool_name="tell_time",
            missed_run_policy=MissedRunPolicyType.CATCH_UP_BOUNDED,
            max_catch_up=2,
        )

        # Simulate 5-day outage (missed Jun 1, 2, 3, 4, 5 at 09:00 UTC)
        self.clock.advance(days=5, hours=2)  # Jun 6 10:00 UTC (missed Jun 1..Jun 6 = 6 days)
        self.scheduler.tick(now_utc=self.clock.now())

        # SKIP_MISSED -> 0 executed, all 6 skipped
        skip_hist = self.scheduler.get_schedule_history(s_skip.schedule_id)
        self.assertTrue(all(h.state == OccurrenceState.SKIPPED for h in skip_hist))
        self.assertEqual(len(skip_hist), 6)

        # RUN_ONCE_AFTER_MISSED -> 1 completed, 5 skipped
        once_hist = self.scheduler.get_schedule_history(s_once.schedule_id)
        self.assertEqual(sum(1 for h in once_hist if h.state == OccurrenceState.COMPLETED), 1)
        self.assertEqual(sum(1 for h in once_hist if h.state == OccurrenceState.SKIPPED), 5)

        # CATCH_UP_BOUNDED(2) -> 2 completed, 4 skipped (NO unbounded burst!)
        catch_hist = self.scheduler.get_schedule_history(s_catch.schedule_id)
        self.assertEqual(sum(1 for h in catch_hist if h.state == OccurrenceState.COMPLETED), 2)
        self.assertEqual(sum(1 for h in catch_hist if h.state == OccurrenceState.SKIPPED), 4)

    # -------------------------------------------------------------------------
    # Idempotency, Concurrency & Crash Recovery
    # -------------------------------------------------------------------------

    def test_idempotency_concurrent_claim_prevention(self) -> None:
        sched = self.scheduler.create_one_time_schedule(
            name="Concurrent Test",
            objective="Tell time",
            run_at=self.clock.now() + timedelta(minutes=1),
            timezone_name="UTC",
            action_type="tool",
            tool_name="tell_time",
        )
        occ1 = self.scheduler.occurrence_manager.build_occurrence(sched, self.clock.now() + timedelta(minutes=1))
        occ2 = self.scheduler.occurrence_manager.build_occurrence(sched, self.clock.now() + timedelta(minutes=1))
        self.assertEqual(occ1.idempotency_key, occ2.idempotency_key)

        results = []
        barrier = threading.Barrier(2)

        def _worker(occ, name):
            barrier.wait()
            results.append(self.scheduler.idempotency.try_claim(occ, name))

        t1 = threading.Thread(target=_worker, args=(occ1, "w1"))
        t2 = threading.Thread(target=_worker, args=(occ2, "w2"))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        # Exactly ONE claim succeeds; the second is rejected atomically
        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 1)

        events = self.scheduler.get_schedule_events(sched.schedule_id)
        self.assertTrue(any(e.event_type == ScheduleEventType.DUPLICATE_DISPATCH_PREVENTED for e in events))

    def test_crash_recovery_marks_dispatched_as_unknown_outcome_no_blind_replay(self) -> None:
        sched = self.scheduler.create_one_time_schedule(
            name="Crash Mid-Dispatch",
            objective="Open notepad",
            run_at=self.clock.now() + timedelta(minutes=1),
            timezone_name="UTC",
            action_type="tool",
            tool_name="open_notepad",
        )
        occ = self.scheduler.occurrence_manager.build_occurrence(sched, self.clock.now() + timedelta(minutes=1))
        self.scheduler.idempotency.try_claim(occ, "crashed_worker")
        self.scheduler.occurrence_manager.mark_dispatched(occ, plan_id="p_crash")

        # Simulate restart reconciliation
        reconciled_count = self.scheduler.engine.recover_on_startup()
        self.assertEqual(reconciled_count, 1)

        reloaded_occ = self.scheduler.repository.get_occurrence(occ.occurrence_id)
        self.assertEqual(reloaded_occ.state, OccurrenceState.UNKNOWN_OUTCOME)
        # Ensure tool was NOT blindly executed during recovery
        self.assertEqual(len(self.exec_calls), 0)

    # -------------------------------------------------------------------------
    # Security, Approvals, Disabled/Paused, & EmergencyStop
    # -------------------------------------------------------------------------

    def test_disabled_paused_deleted_schedules_cannot_execute(self) -> None:
        rule = RecurrenceRule(frequency=RecurrenceFrequency.DAILY, time_of_day="08:05")
        s_pause = self.scheduler.create_recurring_schedule(
            name="Pause Me", objective="Tell time", recurrence_rule=rule,
            timezone_name="UTC", action_type="tool", tool_name="tell_time",
        )
        s_dis = self.scheduler.create_recurring_schedule(
            name="Disable Me", objective="Tell time", recurrence_rule=rule,
            timezone_name="UTC", action_type="tool", tool_name="tell_time",
        )
        s_pause = self.scheduler.pause_schedule(s_pause.schedule_id)
        s_dis = self.scheduler.disable_schedule(s_dis.schedule_id)

        self.clock.advance(minutes=10)
        outcomes = self.scheduler.tick(now_utc=self.clock.now())
        self.assertEqual(len(outcomes), 0)
        self.assertEqual(len(self.exec_calls), 0)

        # Direct dispatch guard check
        occ = self.scheduler.occurrence_manager.build_occurrence(s_dis, self.clock.now())
        self.scheduler.idempotency.try_claim(occ, "test_guard")
        res = self.scheduler.dispatcher.dispatch_occurrence(s_dis, occ)
        self.assertFalse(res.success)
        self.assertIn("DISABLED", res.error or "")

    def test_high_risk_requires_t6_approval_and_critical_rejected(self) -> None:
        # CRITICAL risk must be rejected upfront
        with self.assertRaises(SchedulePolicyViolationError):
            self.scheduler.create_one_time_schedule(
                name="Critical Shutdown",
                objective="Shutdown PC",
                run_at=self.clock.now() + timedelta(minutes=2),
                timezone_name="UTC",
                action_type="tool",
                tool_name="system_shutdown",
            )

        # HIGH risk must pause in T6 WAITING_FOR_APPROVAL — NEVER auto-execute!
        s_high = self.scheduler.create_one_time_schedule(
            name="High Risk Clean",
            objective="Clean cache",
            run_at=self.clock.now() + timedelta(minutes=1),
            timezone_name="UTC",
            action_type="tool",
            tool_name="clean_system_cache",
        )
        self.assertEqual(s_high.risk_tier, ScheduleRiskTier.HIGH)
        self.assertTrue(s_high.requires_approval)

        self.clock.advance(minutes=2)
        outcomes = self.scheduler.tick(now_utc=self.clock.now())
        self.assertEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0].approval_required)
        self.assertEqual(outcomes[0].t6_task_state, TaskState.WAITING_FOR_APPROVAL)
        self.assertIsNotNone(outcomes[0].approval_token)
        # Sensitive handler was NOT executed automatically!
        self.assertEqual(len(self.exec_calls), 0)

    def test_emergency_stop_blocks_scheduled_dispatch(self) -> None:
        sched = self.scheduler.create_one_time_schedule(
            name="Emergency Blocked",
            objective="Tell time",
            run_at=self.clock.now() + timedelta(minutes=1),
            timezone_name="UTC",
            action_type="tool",
            tool_name="tell_time",
        )
        self.emergency_stop.trigger("Unit test abort")
        self.clock.advance(minutes=2)
        outcomes = self.scheduler.tick(now_utc=self.clock.now())
        self.assertEqual(len(outcomes), 0)
        self.assertEqual(len(self.exec_calls), 0)

    def test_stale_or_tampered_plan_rejection(self) -> None:
        # Store an invalid/prohibited plan snapshot and try dispatching
        step = PlanStep(
            step_id="s_bad", sequence=1, title="Bad Tool",
            action_objective="Format", tool_name="format_disk",
        )
        bad_plan = TaskPlan(plan_id="p_bad", steps=[step], status=PlanStatus.VALID)
        sched = ScheduleRecord(
            schedule_id="sched_tamper",
            name="Tampered",
            objective="Format disk",
            schedule_type=ScheduleType.ONE_TIME,
            status=ScheduleState.ACTIVE,
            action_type="plan",
            linked_plan_json=json.dumps(bad_plan.to_dict()),
            next_run_utc=self.clock.now().timestamp(),
        )
        self.scheduler.repository.save_schedule(sched)
        occ = self.scheduler.occurrence_manager.build_occurrence(sched, self.clock.now())
        self.scheduler.idempotency.try_claim(occ, "test")

        outcome = self.scheduler.dispatcher.dispatch_occurrence(sched, occ)
        self.assertFalse(outcome.success)
        self.assertEqual(outcome.occurrence_state, OccurrenceState.FAILED)

    def test_interval_recurrence_prohibited_objective_and_worker_lifecycle(self) -> None:
        # Prohibited keyword in objective must be rejected upfront
        with self.assertRaises(SchedulePolicyViolationError):
            self.scheduler.create_one_time_schedule(
                name="Unsafe Task",
                objective="disable defender and format c:",
                run_at=self.clock.now() + timedelta(minutes=5),
                timezone_name="UTC",
            )

        # Interval recurrence (every 15 minutes)
        rule = RecurrenceRule(
            frequency=RecurrenceFrequency.INTERVAL,
            interval=15,
            interval_unit="minutes",
            max_executions=2,
        )
        sched = self.scheduler.create_recurring_schedule(
            name="Periodic Poll",
            objective="Tell time",
            recurrence_rule=rule,
            timezone_name="LOCAL",
            action_type="tool",
            tool_name="tell_time",
        )
        self.assertIsNotNone(sched.next_run_utc)

        # Start and gracefully stop background worker
        self.assertTrue(self.scheduler.start())
        self.assertTrue(self.scheduler.engine.is_running)
        self.scheduler.stop(timeout=2.0)
        self.assertFalse(self.scheduler.engine.is_running)

        # Deleted schedule cannot execute if dispatched late
        self.scheduler.delete_schedule(sched.schedule_id)
        outcomes = self.scheduler.tick(now_utc=self.clock.now() + timedelta(minutes=20))
        self.assertEqual(len(outcomes), 0)


class TestVoiceNLAndAssistantIntegration(unittest.TestCase):
    """Tests for natural language voice scheduling, ambiguity clarification, and JarvisAssistant."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = Path(self.temp_dir) / "test_assistant_sched.db"
        self.config = JarvisConfig(llm_provider="mock", db_path=self.db_path)
        self.assistant = JarvisAssistant(self.config)

    def tearDown(self) -> None:
        self.assistant.stop()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_nl_schedule_parsing_and_ambiguity_handling(self) -> None:
        ref = datetime(2026, 6, 1, 7, 0, tzinfo=timezone.utc)  # Monday June 1, 2026

        # Daily weekday
        res1 = parse_natural_schedule("Every weekday at 8 AM, remind me to check my emails", "UTC", ref)
        self.assertTrue(res1.is_valid)
        self.assertEqual(res1.schedule_type, ScheduleType.RECURRING)
        self.assertEqual(res1.recurrence_rule.weekdays, [0, 1, 2, 3, 4])
        self.assertEqual(res1.recurrence_rule.time_of_day, "08:00")

        # Specific weekday + plan objective
        res2 = parse_natural_schedule("Open my notes every Sunday at 6 PM", "UTC", ref)
        self.assertTrue(res2.is_valid)
        self.assertEqual(res2.recurrence_rule.weekdays, [6])
        self.assertEqual(res2.recurrence_rule.time_of_day, "18:00")

        # Ambiguous request must ask clarification, NOT invent time!
        res3 = parse_natural_schedule("Schedule checking my project files", "UTC", ref)
        self.assertFalse(res3.is_valid)
        self.assertTrue(res3.is_ambiguous)
        self.assertIsNotNone(res3.clarification_prompt)

    def test_assistant_end_to_end_voice_schedule_lifecycle(self) -> None:
        # 1. Create recurring schedule via chat/voice orchestrator
        r1 = self.assistant.process("Every weekday at 8 AM, remind me to check my emails")
        self.assertEqual(r1.action_executed, "create_schedule")
        self.assertIn("sched_", r1.text)

        # 2. List schedules
        r2 = self.assistant.process("Show my scheduled tasks")
        self.assertEqual(r2.action_executed, "list_schedules")
        self.assertIn("check my emails", r2.text.lower())

        # 3. Pause schedule
        r3 = self.assistant.process("Pause my daily reminder")
        self.assertEqual(r3.action_executed, "pause_schedule")

        # 4. Resume schedule
        r4 = self.assistant.process("Resume my daily reminder")
        self.assertEqual(r4.action_executed, "resume_schedule")

        # 5. Disable schedule
        r5 = self.assistant.process("Disable my reminder")
        self.assertEqual(r5.action_executed, "disable_schedule")

        # 6. Ambiguous prompt asks clarification
        r6 = self.assistant.process("Schedule opening notepad")
        self.assertIn("when", r6.text.lower())


class TestSchedulerUI(unittest.TestCase):
    """Headless PySide6 tests for SchedulerMonitorDialog & ScheduleEditorDialog."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(["-platform", "offscreen"])

    def setUp(self) -> None:
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = Path(self.temp_dir) / "test_ui_sched.db"
        self.db = DatabaseManager(self.db_path)
        self.tools = ToolRegistry()
        self.tools.register(
            ToolDefinition(
                name="tell_time", description="time", input_schema={}, output_schema={},
                risk_level=RiskLevel.READ_ONLY, handler=lambda a: ToolResult(True, "12:00", is_verified=True),
            )
        )
        self.planner = TaskPlanner(self.tools)
        self.gate = SecurityGate()
        self.estop = EmergencyStop(isolated=True)
        self.exec_mgr = ExecutionManager(self.db, self.tools, self.gate, emergency_stop=self.estop)
        self.scheduler = SchedulerService(self.db, self.planner, self.exec_mgr, emergency_stop=self.estop)

    def tearDown(self) -> None:
        self.scheduler.stop(timeout=1.0)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_scheduler_monitor_and_controls(self) -> None:
        sched = self.scheduler.create_recurring_schedule(
            name="UI Morning Check",
            objective="Tell time",
            recurrence_rule=RecurrenceRule(frequency=RecurrenceFrequency.DAILY, time_of_day="09:00"),
            timezone_name="UTC",
            action_type="tool",
            tool_name="tell_time",
        )
        dlg = SchedulerMonitorDialog(self.scheduler, execution_manager=self.exec_mgr)
        self.assertEqual(dlg.table.rowCount(), 1)
        self.assertEqual(dlg.table.item(0, 0).text(), sched.schedule_id)

        dlg.table.selectRow(0)
        dlg.on_pause_clicked()
        self.assertEqual(self.scheduler.get_schedule(sched.schedule_id).status, ScheduleState.PAUSED)

        dlg.on_resume_clicked()
        self.assertEqual(self.scheduler.get_schedule(sched.schedule_id).status, ScheduleState.ACTIVE)

        dlg.on_disable_clicked()
        self.assertEqual(self.scheduler.get_schedule(sched.schedule_id).status, ScheduleState.DISABLED)

        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            dlg.on_delete_clicked()
        self.assertEqual(dlg.table.rowCount(), 0)
        dlg.timer.stop()
        dlg.close()

    def test_schedule_editor_dialog_save(self) -> None:
        editor = ScheduleEditorDialog(self.scheduler)
        editor.input_name.setText("Editor Created Task")
        editor.input_objective.setText("Check my system time")
        editor.combo_action_type.setCurrentText("reminder")
        editor.combo_type.setCurrentText(ScheduleType.RECURRING.value)
        editor.combo_freq.setCurrentText(RecurrenceFrequency.DAILY.value)
        editor._on_save()
        self.assertIsNotNone(editor.saved_schedule)
        self.assertEqual(editor.saved_schedule.name, "Editor Created Task")
        editor.close()


if __name__ == "__main__":
    unittest.main()
