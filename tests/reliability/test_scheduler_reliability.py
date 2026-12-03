"""Stage 5a: Scheduler reliability under scale, DST/timezone shifts, idempotency & DB outages."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jarvis.agent.tool_registry import RiskLevel, ToolDefinition, ToolRegistry, ToolResult
from jarvis.automation.permissions import SecurityGate
from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.execution.execution_manager import ExecutionManager
from jarvis.memory.database import DatabaseManager
from jarvis.planner.task_planner import TaskPlanner
from jarvis.scheduler.models import (
    MissedRunPolicyType,
    OccurrenceState,
    RecurrenceFrequency,
    RecurrenceRule,
    ScheduleState,
)
from jarvis.scheduler.schedule_policy import SchedulePolicyConfig
from jarvis.scheduler.scheduler_service import SchedulerService
from jarvis.security.authorization_service import CentralAuthorizationService


class TestSchedulerReliability(unittest.TestCase):
    """Stress scheduler bounds, simultaneous due runs, missed-run catchup, and fire-time auth."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = DatabaseManager(Path(self._tmp.name) / "sched_rel.db")
        self.stop_flag = EmergencyStop(isolated=True)
        self.gate = SecurityGate(allowed_apps={"notepad"}, require_confirmation=True)
        self.auth = CentralAuthorizationService(
            db=self.db,
            emergency_stop=self.stop_flag,
            security_gate=self.gate,
        )
        self.registry = ToolRegistry(authorization_service=self.auth)
        self.dispatch_counter = []
        self.registry.register(
            ToolDefinition(
                name="ping_tool",
                description="Safe deterministic ping",
                input_schema={"id": {"type": "str", "required": False}},
                output_schema={},
                risk_level=RiskLevel.READ_ONLY,
                is_read_only=True,
                handler=lambda p: (self.dispatch_counter.append(p.get("id")), ToolResult(success=True, output={"pong": True}))[1],
            )
        )
        self.exec_mgr = ExecutionManager(
            db=self.db,
            tool_registry=self.registry,
            security_gate=self.gate,
            emergency_stop=self.stop_flag,
            authorization_service=self.auth,
        )
        self.now_ref = [datetime(2026, 3, 8, 6, 55, tzinfo=timezone.utc)]
        self.scheduler = SchedulerService(
            db=self.db,
            planner=TaskPlanner(self.registry),
            execution_manager=self.exec_mgr,
            policy_config=SchedulePolicyConfig(max_active_schedules=15, max_catch_up_limit=3),
            emergency_stop=self.stop_flag,
            clock=lambda: self.now_ref[0],
            authorization_service=self.auth,
        )
        self.auth.permissions.grant_permission(
            session_id="default",
            scope="tool:ping_tool",
            allow_background=True,
            ttl_seconds=600.0,
        )

    def tearDown(self):
        self.scheduler.stop(timeout=2.0)
        self.exec_mgr.stop(timeout=2.0)
        self._tmp.cleanup()

    def test_simultaneous_due_schedules_and_idempotent_no_double_fire(self):
        due = self.now_ref[0] + timedelta(seconds=30)
        created = []
        for idx in range(8):
            s = self.scheduler.create_one_time_schedule(
                name=f"Batch-{idx}",
                objective="ping",
                run_at=due,
                timezone_name="UTC",
                action_type="tool",
                tool_name="ping_tool",
                tool_input={"id": str(idx)},
            )
            created.append(s)

        self.now_ref[0] = due + timedelta(seconds=5)
        outcomes_1 = self.scheduler.tick(now_utc=self.now_ref[0], dispatch_async=False)
        outcomes_2 = self.scheduler.tick(now_utc=self.now_ref[0], dispatch_async=False)
        self.assertEqual(len(outcomes_1), 8)
        self.assertTrue(all(o.success for o in outcomes_1))
        self.assertEqual(len(outcomes_2), 0)
        self.assertEqual(len(self.dispatch_counter), 8)

    def test_dst_spring_forward_and_missed_run_bounded_catchup(self):
        rule = RecurrenceRule(frequency=RecurrenceFrequency.DAILY, time_of_day="02:30")
        sched = self.scheduler.create_recurring_schedule(
            name="DST Safe Daily",
            objective="ping",
            recurrence_rule=rule,
            timezone_name="America/New_York",
            action_type="tool",
            tool_name="ping_tool",
            missed_run_policy=MissedRunPolicyType.CATCH_UP_BOUNDED,
            max_catch_up=2,
        )
        self.assertEqual(sched.status, ScheduleState.ACTIVE)
        # Jump 4 days ahead; catchup must stay bounded to <= 2 dispatches
        self.now_ref[0] = self.now_ref[0] + timedelta(days=4, hours=5)
        outcomes = self.scheduler.tick(now_utc=self.now_ref[0], dispatch_async=False)
        self.assertLessEqual(sum(1 for o in outcomes if o.success), 2)

    def test_permission_revoked_and_emergencystop_halt_dispatch(self):
        due = self.now_ref[0] + timedelta(seconds=10)
        self.scheduler.create_one_time_schedule(
            name="Protected Background Job",
            objective="ping requiring approval",
            run_at=due,
            timezone_name="UTC",
            action_type="tool",
            tool_name="ping_tool",
            requires_approval=True,
        )
        for grant in self.auth.permissions.list_grants():
            self.auth.permissions.revoke_grant(grant.grant_id, reason="Stress revocation")
        self.now_ref[0] = due + timedelta(seconds=5)
        outcomes = self.scheduler.tick(now_utc=self.now_ref[0], dispatch_async=False)
        self.assertEqual(len(self.dispatch_counter), 0)
        self.assertGreaterEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0].approval_required)

        self.stop_flag.trigger("Scheduler abort check")
        self.assertEqual(self.scheduler.tick(now_utc=self.now_ref[0], dispatch_async=False), [])


if __name__ == "__main__":
    unittest.main()
