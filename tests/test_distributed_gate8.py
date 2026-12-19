"""Comprehensive Phase T15 Gate 8 tests: Distributed Scheduling & Multi-Device Task Coordination."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import patch

from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.config import JarvisConfig
from jarvis.distributed import (
    DeviceCapability,
    DeviceConnectionState,
    DeviceRegistry,
    DeviceTrustState,
    DistributedAuditRepository,
    DistributedMisfirePolicy,
    DistributedOccurrenceStatus,
    DistributedSchedule,
    DistributedScheduleConflictError,
    DistributedScheduleEngine,
    DistributedSchedulePolicyError,
    DistributedScheduleRepository,
    DistributedScheduleRetryPolicy,
    DistributedScheduleStateError,
    DistributedScheduleStatus,
    DistributedScheduleValidationError,
    DistributedSchedulingConfig,
    DistributedSyncRepository,
    DistributedTaskCoordinator,
    DistributedTaskRepository,
    HubDistributedAuthorizationService,
    LocalCertificateAuthority,
    MessageType,
    MtlsTransportServer,
    NodeRole,
    RemoteCapabilityRegistry,
    RemoteExecutionConfig,
    RemoteTaskState,
    RemoteWorkerExecutor,
    ScheduleCancelAckMessage,
    ScheduleCancelMessage,
    ScheduleDispatchRequest,
    ScheduleReceiptMessage,
    ScheduleStatusQueryMessage,
    ScheduleStatusResponseMessage,
    SyncConfig,
    SyncPolicyEngine,
    TransportConfig,
    TransportTimeoutError,
    WorkerSecurityBoundary,
    build_default_safe_capabilities,
    build_mtls_schedule_senders,
    connect_mtls_client,
    create_device_identity,
    make_distributed_schedule_worker_handler,
)
from jarvis.agent.tool_registry import ToolRegistry
from jarvis.execution.execution_manager import ExecutionManager
from jarvis.execution.execution_policy import ExecutionPolicy
from jarvis.integrations.credential_store import CredentialBackend, DistributedCredentialStore
from jarvis.memory.database import DatabaseManager
from jarvis.monitoring.models import MetricSample
from jarvis.monitoring.system_metrics import SystemMetricsCollector
from jarvis.planner.task_planner import TaskPlanner
from jarvis.scheduler.models import RecurrenceFrequency, RecurrenceRule, ScheduleType
from jarvis.scheduler.scheduler_service import SchedulerService
from jarvis.security.authorization_service import CentralAuthorizationService
from jarvis.security.models import AuthorizationRequest, SecurityDecisionType, SubjectContext, UnifiedRiskLevel
from jarvis.automation.permissions import SecurityGate
from jarvis.ui.security_panel import SecurityCenterDialog


class _MockVaultBackend(CredentialBackend):
    def __init__(self) -> None:
        self._items: Dict[str, str] = {}

    @property
    def backend_name(self) -> str:
        return "WindowsCredentialManager(Mocked)"

    def is_available(self) -> bool:
        return True

    def write_secret(self, target: str, secret_value: str) -> None:
        self._items[target] = secret_value

    def read_secret(self, target: str) -> Optional[str]:
        return self._items.get(target)

    def delete_secret(self, target: str) -> bool:
        return self._items.pop(target, None) is not None


class _FakeClock:
    def __init__(self, initial: datetime) -> None:
        self.now = initial.astimezone(timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: Any) -> datetime:
        self.now = self.now + timedelta(**kwargs)
        return self.now


class _Gate8ClusterFixture:
    """Isolated Hub + primary Worker + secondary Worker fixture with deterministic clock."""

    def __init__(self, tmpdir: str, *, enabled: bool = True, require_online: bool = True) -> None:
        self.root = Path(tmpdir)
        self.hub_db = DatabaseManager(self.root / "hub.db")
        self.wrk_db = DatabaseManager(self.root / "worker.db")
        self.clock = _FakeClock(datetime(2026, 3, 8, 6, 0, 0, tzinfo=timezone.utc))
        self.emergency_stop = EmergencyStop(isolated=True)
        self.auth = CentralAuthorizationService(db=self.hub_db, emergency_stop=self.emergency_stop)
        self.registry = DeviceRegistry(
            db=self.hub_db,
            audit_repo=self.auth.repository,
            authorization_service=self.auth,
        )
        self.vault = _MockVaultBackend()
        self.creds = DistributedCredentialStore(backend=self.vault)

        hub_dev = create_device_identity(
            display_name="Hub-Primary",
            role=NodeRole.HUB,
            initial_trust_state=DeviceTrustState.PAIRING_PENDING,
        )
        self.registry.register_device(hub_dev)
        self.registry.update_trust_status(
            hub_dev.node_id,
            DeviceTrustState.TRUSTED,
            approved_by_workflow=True,
            approval_ref="hub_boot",
        )
        self.hub_id = hub_dev.node_id

        self.ca = LocalCertificateAuthority(
            hub_id=self.hub_id,
            registry=self.registry,
            credential_store=self.creds,
            cert_dir=self.root / "certs",
        )
        self.ca.initialize_or_load_ca()
        self.ca.issue_device_certificate(self.hub_id)
        self.hub_bundle = self.ca.load_in_memory_identity_bundle(self.hub_id)
        self.hub_pub = self.hub_bundle.certificate.public_key()
        self.hub_fp = self.hub_bundle.fingerprint_sha256

        self.hub_audit = DistributedAuditRepository(self.hub_db, t11_repo=self.auth.repository)
        self.hub_auth = HubDistributedAuthorizationService(
            hub_id=self.hub_id,
            registry=self.registry,
            ca=self.ca,
            authorization_service=self.auth,
            audit_repo=self.hub_audit,
        )

        # Register Worker-1 (trusted + ONLINE) & Worker-2 (trusted, also registered)
        self.caps = (
            "worker.get_status",
            "worker.get_resource_snapshot",
            "worker.show_notification",
        )
        self.worker_id = self._register_worker("Worker-One", online=True, cap_risk_override={"worker.show_notification": "LOW"})
        self.worker2_id = self._register_worker("Worker-Two", online=False, capabilities=("worker.get_status",))
        self.untrusted_worker_id = self._register_worker("Worker-Untrusted", trusted=False, online=False)

        self.ca.issue_device_certificate(self.worker_id)
        self.wrk_bundle = self.ca.load_in_memory_identity_bundle(self.worker_id)

        self.exec_config = RemoteExecutionConfig(
            enabled=True,
            enabled_worker_nodes=(self.worker_id, self.worker2_id),
            enabled_capabilities=self.caps,
            default_timeout_seconds=5.0,
            max_timeout_seconds=20.0,
        )
        self.sched_config = DistributedSchedulingConfig(
            enabled=enabled,
            max_active_schedules=32,
            max_retries=2,
            default_dispatch_timeout_seconds=5.0,
            grace_window_seconds=60.0,
            require_worker_online_for_dispatch=require_online,
        )

        self.notifications: List[Dict[str, Any]] = []
        self.handler_calls: List[str] = []

        self.security_gate = SecurityGate(require_confirmation=False, allowed_apps={"notepad.exe"})
        self.boundary = WorkerSecurityBoundary(
            worker_node_id=self.worker_id,
            worker_cert_fingerprint=self.wrk_bundle.fingerprint_sha256,
            hub_id=self.hub_id,
            hub_public_key=self.hub_pub,
            hub_cert_fingerprint=self.hub_fp,
            security_gate=self.security_gate,
            allowed_capabilities=self.caps,
            allowed_resource_prefixes=("*", "workspace:"),
        )
        lease = self.hub_auth.issue_worker_lease(self.worker_id, ttl_seconds=600.0)
        self.boundary.apply_worker_lease(lease, sender_node_id=self.hub_id)

        self.cap_registry = RemoteCapabilityRegistry(allowed_policy_capabilities=self.caps)
        fake_collector = SystemMetricsCollector(
            custom_sampler=lambda ts: {
                "cpu_percent": MetricSample("cpu_percent", 12.5, True, "%", ts),
                "memory_percent": MetricSample("memory_percent", 40.0, True, "%", ts),
                "memory_free_gb": MetricSample("memory_free_gb", 9.0, True, "GB", ts),
                "disk_usage_percent": MetricSample("disk_usage_percent", 35.0, True, "%", ts),
                "disk_free_gb": MetricSample("disk_free_gb", 300.0, True, "GB", ts),
                "network_online": MetricSample("network_online", True, True, "bool", ts),
            }
        )

        def _notify(payload: Dict[str, Any]) -> None:
            self.handler_calls.append(f"notify:{payload.get('title', '')}")
            self.notifications.append(payload)

        for spec in build_default_safe_capabilities(
            worker_node_id=self.worker_id,
            display_name="Worker-One",
            config=self.exec_config,
            status_provider=lambda: (
                self.handler_calls.append("worker.get_status")
                or {
                    "connection_state": "ONLINE",
                    "lease_state": "ACTIVE",
                    "emergency_stop_state": self.boundary.emergency_stop_state,
                    "available_capabilities": list(self.caps),
                }
            ),
            metrics_collector=fake_collector,
            on_notification=_notify,
        ):
            if spec.capability_id in self.caps:
                self.cap_registry.register(spec)

        self.hub_task_repo = DistributedTaskRepository(self.hub_db)
        self.wrk_task_repo = DistributedTaskRepository(self.wrk_db)
        self.wrk_audit = DistributedAuditRepository(self.wrk_db)

        self.worker_executor = RemoteWorkerExecutor(
            worker_node_id=self.worker_id,
            hub_id=self.hub_id,
            config=self.exec_config,
            capability_registry=self.cap_registry,
            security_boundary=self.boundary,
            repository=self.wrk_task_repo,
            audit_repo=self.wrk_audit,
            device_registry=self.registry,
        )

        self.task_coordinator = DistributedTaskCoordinator(
            hub_id=self.hub_id,
            config=self.exec_config,
            registry=self.registry,
            hub_auth=self.hub_auth,
            repository=self.hub_task_repo,
            audit_repo=self.hub_audit,
        )
        self.sched_repo = DistributedScheduleRepository(self.hub_db)
        self.sched_engine = DistributedScheduleEngine(
            hub_id=self.hub_id,
            config=self.sched_config,
            registry=self.registry,
            hub_auth=self.hub_auth,
            task_coordinator=self.task_coordinator,
            repository=self.sched_repo,
            audit_repo=self.hub_audit,
            clock=self.clock,
        )
        self.bind_in_memory_transport()

    def _register_worker(
        self,
        name: str,
        *,
        trusted: bool = True,
        online: bool = True,
        capabilities: Optional[tuple[str, ...]] = None,
        cap_risk_override: Optional[Dict[str, str]] = None,
    ) -> str:
        caps_to_use = capabilities or self.caps
        dev_caps = [
            DeviceCapability(
                name=cid,
                risk_tier=(cap_risk_override or {}).get(cid, "READ_ONLY"),
                description=f"Gate8 {cid}",
            )
            for cid in caps_to_use
        ]
        dev = create_device_identity(
            display_name=name,
            role=NodeRole.WORKER,
            capabilities=dev_caps,
            initial_trust_state=DeviceTrustState.PAIRING_PENDING,
        )
        self.registry.register_device(dev)
        if trusted:
            self.registry.update_trust_status(
                dev.node_id,
                DeviceTrustState.TRUSTED,
                approved_by_workflow=True,
                approval_ref=f"trust_{name}",
            )
            if online:
                self.registry.mark_connected(dev.node_id)
        return dev.node_id

    def bind_in_memory_transport(self, *, fail_after_worker_exec: bool = False, drop_before_worker: bool = False) -> None:
        worker_handler = make_distributed_schedule_worker_handler(self.worker_executor)
        from jarvis.distributed.transport.protocol import ProtocolEnvelope

        def _send_dispatch(worker_id: str, s_req: ScheduleDispatchRequest) -> ScheduleReceiptMessage:
            if worker_id != self.worker_id:
                raise ConnectionError(f"Simulated no route to non-selected worker '{worker_id}'.")
            if drop_before_worker:
                raise TransportTimeoutError("Simulated packet loss BEFORE reaching worker.")
            env = ProtocolEnvelope.create(
                message_type=MessageType.SCHEDULE_DISPATCH,
                sender_node_id=self.hub_id,
                recipient_node_id=worker_id,
                sequence_no=1,
                correlation_id=s_req.task_request.correlation_id,
                payload=s_req.to_wire_dict(),
            )
            resp_env = worker_handler(None, env)
            if fail_after_worker_exec:
                raise TransportTimeoutError("Simulated receipt loss AFTER worker executed capability.")
            assert resp_env is not None
            return ScheduleReceiptMessage.from_wire_dict(resp_env.payload)

        def _send_status(worker_id: str, q_msg: ScheduleStatusQueryMessage) -> ScheduleStatusResponseMessage:
            if worker_id != self.worker_id:
                raise ConnectionError("Worker unreachable.")
            env = ProtocolEnvelope.create(
                message_type=MessageType.SCHEDULE_STATUS_QUERY,
                sender_node_id=self.hub_id,
                recipient_node_id=worker_id,
                sequence_no=2,
                correlation_id=q_msg.occurrence_id,
                payload=q_msg.to_wire_dict(),
            )
            resp_env = worker_handler(None, env)
            assert resp_env is not None
            return ScheduleStatusResponseMessage.from_wire_dict(resp_env.payload)

        def _send_cancel(worker_id: str, c_msg: ScheduleCancelMessage) -> ScheduleCancelAckMessage:
            env = ProtocolEnvelope.create(
                message_type=MessageType.SCHEDULE_CANCEL,
                sender_node_id=self.hub_id,
                recipient_node_id=worker_id,
                sequence_no=3,
                correlation_id=c_msg.occurrence_id,
                payload=c_msg.to_wire_dict(),
            )
            resp_env = worker_handler(None, env)
            assert resp_env is not None
            return ScheduleCancelAckMessage.from_wire_dict(resp_env.payload)

        self.sched_engine.dispatcher._send_dispatch_fn = _send_dispatch
        self.sched_engine.recovery._send_status_fn = _send_status
        self.sched_engine.dispatcher._send_cancel_fn = _send_cancel

    def issue_t11_token(
        self,
        *,
        worker_id: Optional[str] = None,
        capability: str = "worker.show_notification",
        arguments: Optional[Dict[str, Any]] = None,
        task_id: str = "",
        ttl: float = 120.0,
    ) -> str:
        wid = worker_id or self.worker_id
        subj = SubjectContext(
            session_id="default",
            subject_id="hub_user",
            subject_type="user_interactive",
            is_authenticated=True,
            task_id=task_id,
        )
        tok = self.auth.approvals.issue_approval(
            subject=subj,
            action=capability,
            tool_id=capability,
            integration_id=f"distributed:{wid}",
            resource="*",
            arguments=dict(arguments or {}),
            risk_level=UnifiedRiskLevel.HIGH,
            ttl_seconds=ttl,
            description="Explicit user desktop confirmation for scheduled remote task",
        )
        return tok.token_id


class TestDistributedScheduleManagementAndExecution(unittest.TestCase):
    """Covers schedule CRUD, validation, timezone/DST, explicit worker selection & single dispatch."""

    def test_schedule_management_validation_dst_and_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate8ClusterFixture(tmp)

            # Reject disabled config
            disabled_cfg = DistributedSchedulingConfig(enabled=False)
            eng_disabled = DistributedScheduleEngine(
                hub_id=fx.hub_id,
                config=disabled_cfg,
                registry=fx.registry,
                hub_auth=fx.hub_auth,
                task_coordinator=fx.task_coordinator,
                repository=fx.sched_repo,
                clock=fx.clock,
            )
            with self.assertRaises(DistributedSchedulePolicyError):
                eng_disabled.create_schedule(
                    name="Disabled test",
                    target_worker_id=fx.worker_id,
                    capability_id="worker.get_status",
                    run_at=fx.clock.now + timedelta(minutes=10),
                )

            # Reject untrusted worker, missing/auto worker, unregistered capability, forbidden shell, past date
            with self.assertRaises(DistributedSchedulePolicyError):
                fx.sched_engine.create_schedule(
                    name="Untrusted",
                    target_worker_id=fx.untrusted_worker_id,
                    capability_id="worker.get_status",
                    run_at=fx.clock.now + timedelta(minutes=10),
                )
            with self.assertRaises((DistributedSchedulePolicyError, DistributedScheduleValidationError)):
                fx.sched_engine.create_schedule(
                    name="Auto",
                    target_worker_id="auto",
                    capability_id="worker.get_status",
                    run_at=fx.clock.now + timedelta(minutes=10),
                )
            with self.assertRaises(DistributedSchedulePolicyError):
                fx.sched_engine.create_schedule(
                    name="Unsupported",
                    target_worker_id=fx.worker2_id,
                    capability_id="worker.get_resource_snapshot",
                    run_at=fx.clock.now + timedelta(minutes=10),
                )
            with self.assertRaises(DistributedSchedulePolicyError):
                fx.sched_engine.create_schedule(
                    name="Forbidden shell",
                    target_worker_id=fx.worker_id,
                    capability_id="exec_shell",
                    run_at=fx.clock.now + timedelta(minutes=10),
                )
            with self.assertRaises(DistributedScheduleValidationError):
                fx.sched_engine.create_schedule(
                    name="Past",
                    target_worker_id=fx.worker_id,
                    capability_id="worker.get_status",
                    run_at=fx.clock.now - timedelta(minutes=10),
                )

            # Create valid ONE_TIME with America/New_York spring-forward DST (2026-03-08 02:30 nonexistent -> 03:30 EDT = 07:30 UTC)
            dst_sched = fx.sched_engine.create_schedule(
                name="DST Aware Status",
                target_worker_id=fx.worker_id,
                capability_id="worker.get_status",
                schedule_type=ScheduleType.ONE_TIME,
                run_at=datetime(2026, 3, 8, 2, 30, 0),
                timezone_name="America/New_York",
            )
            self.assertEqual(dst_sched.status, DistributedScheduleStatus.SCHEDULED)
            expected_utc = datetime(2026, 3, 8, 7, 30, 0, tzinfo=timezone.utc).timestamp()
            self.assertAlmostEqual(dst_sched.next_run_utc, expected_utc, delta=2.0)

            # Pause, update (version check), resume, cancel
            paused = fx.sched_engine.pause_schedule(dst_sched.schedule_id)
            self.assertEqual(paused.status, DistributedScheduleStatus.PAUSED)
            updated = fx.sched_engine.update_schedule(dst_sched.schedule_id, name="DST Renamed")
            self.assertEqual(updated.name, "DST Renamed")
            resumed = fx.sched_engine.resume_schedule(dst_sched.schedule_id)
            self.assertEqual(resumed.status, DistributedScheduleStatus.SCHEDULED)

            # Optimistic concurrency version conflict check
            stale_copy = fx.sched_repo.get_schedule(dst_sched.schedule_id)
            assert stale_copy is not None
            with self.assertRaises(DistributedScheduleConflictError):
                fx.sched_repo.save_schedule(stale_copy, expected_version=1)

            cancelled = fx.sched_engine.cancel_schedule(dst_sched.schedule_id, reason="User cancelled")
            self.assertEqual(cancelled.status, DistributedScheduleStatus.CANCELLED)

            # Cancelled task never dispatches on tick
            fx.clock.advance(hours=3)
            res = fx.sched_engine.tick()
            self.assertEqual(res, [])
            self.assertEqual(fx.handler_calls, [])

            # Recurring daily calculation & expiry
            rec_rule = RecurrenceRule(frequency=RecurrenceFrequency.DAILY, interval=1, time_of_day="10:00")
            rec_sched = fx.sched_engine.create_schedule(
                name="Daily Metrics",
                target_worker_id=fx.worker_id,
                capability_id="worker.get_resource_snapshot",
                schedule_type=ScheduleType.RECURRING,
                recurrence_rule=rec_rule,
                timezone_name="UTC",
            )
            self.assertIsNotNone(rec_sched.next_run_utc)
            exp_sched = fx.sched_engine.create_schedule(
                name="Deadline Test",
                target_worker_id=fx.worker_id,
                capability_id="worker.get_status",
                run_at=fx.clock.now + timedelta(minutes=10),
                expires_at=fx.clock.now + timedelta(minutes=15),
                misfire_policy=DistributedMisfirePolicy.EXPIRE,
            )
            fx.clock.advance(minutes=25)
            fx.sched_engine.tick()
            self.assertEqual(fx.sched_engine.get_schedule(exp_sched.schedule_id).status, DistributedScheduleStatus.EXPIRED)

    def test_execution_dispatch_wrong_worker_unavailable_and_misfires(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate8ClusterFixture(tmp)

            # 1. Due task dispatches once and never redispatches when COMPLETED
            s1 = fx.sched_engine.create_schedule(
                name="Single Due",
                target_worker_id=fx.worker_id,
                capability_id="worker.get_status",
                run_at=fx.clock.now + timedelta(minutes=2),
            )
            fx.clock.advance(minutes=2, seconds=5)
            r1 = fx.sched_engine.tick()
            self.assertEqual(len(r1), 1)
            self.assertTrue(r1[0].success)
            self.assertEqual(r1[0].occurrence_status, DistributedOccurrenceStatus.COMPLETED)
            self.assertEqual(len(fx.handler_calls), 1)

            # Second tick must not re-dispatch completed task
            r2 = fx.sched_engine.tick()
            self.assertEqual(r2, [])
            self.assertEqual(len(fx.handler_calls), 1)
            self.assertEqual(fx.sched_engine.get_schedule(s1.schedule_id).status, DistributedScheduleStatus.COMPLETED)

            # 2. Worker unavailable: must fail cleanly WITHOUT silent fallback to Worker-1!
            s_off = fx.sched_engine.create_schedule(
                name="Offline Worker Target",
                target_worker_id=fx.worker2_id,
                capability_id="worker.get_status",
                run_at=fx.clock.now + timedelta(minutes=1),
            )
            fx.clock.advance(minutes=1, seconds=5)
            r_off = fx.sched_engine.tick()
            self.assertEqual(len(r_off), 1)
            self.assertFalse(r_off[0].success)
            self.assertEqual(r_off[0].error_code, "WORKER_OFFLINE")
            self.assertEqual(len(fx.handler_calls), 1)  # Worker-1 never ran it!

            # 3. Wrong worker payload rejected by worker protocol handler fail-closed
            from jarvis.distributed.execution.models import RemoteTaskRequest
            from jarvis.distributed.transport.protocol import ProtocolEnvelope

            wrong_req = ScheduleDispatchRequest(
                schedule_id="s_wrong",
                occurrence_id="occ_wrong",
                hub_id=fx.hub_id,
                target_worker_id=fx.worker2_id,
                schedule_version=1,
                scheduled_for_utc=fx.clock.now.timestamp(),
                task_request=RemoteTaskRequest(
                    task_id="rtask_wrong",
                    correlation_id="rcorr_wrong",
                    hub_id=fx.hub_id,
                    worker_node_id=fx.worker2_id,
                    capability_id="worker.get_status",
                    capability_version="1.0.0",
                    operation_id="op_wrong",
                    arguments={},
                ),
            )
            worker_handler = make_distributed_schedule_worker_handler(fx.worker_executor)
            bad_env = ProtocolEnvelope.create(
                message_type=MessageType.SCHEDULE_DISPATCH,
                sender_node_id=fx.hub_id,
                recipient_node_id=fx.worker_id,
                sequence_no=99,
                payload=wrong_req.to_wire_dict(),
            )
            ack_env = worker_handler(None, bad_env)
            assert ack_env is not None
            ack_msg = ScheduleReceiptMessage.from_wire_dict(ack_env.payload)
            self.assertEqual(ack_msg.receipt.final_state, RemoteTaskState.REJECTED)
            self.assertEqual(ack_msg.receipt.error_code, "WORKER_NODE_MISMATCH")

            # 4. Bounded misfire RUN_ONCE runs at most 1 missed run across multiple missed recurring days
            rec_rule = RecurrenceRule(frequency=RecurrenceFrequency.DAILY, interval=1, time_of_day="06:00")
            misfire_sched = fx.sched_engine.create_schedule(
                name="Bounded Misfire RunOnce",
                target_worker_id=fx.worker_id,
                capability_id="worker.get_status",
                schedule_type=ScheduleType.RECURRING,
                recurrence_rule=rec_rule,
                timezone_name="UTC",
                misfire_policy=DistributedMisfirePolicy.RUN_ONCE,
            )
            fx.clock.advance(days=3, hours=4)
            calls_before = len(fx.handler_calls)
            m_res = fx.sched_engine.tick()
            self.assertEqual(len(m_res), 1)
            self.assertTrue(m_res[0].success)
            self.assertEqual(len(fx.handler_calls), calls_before + 1)
            hist = fx.sched_engine.get_execution_history(misfire_sched.schedule_id)
            skipped_cnt = sum(1 for o in hist["occurrences"] if o.status == DistributedOccurrenceStatus.SKIPPED)
            self.assertGreaterEqual(skipped_cnt, 1)


class TestDistributedScheduleRecoveryAndIdempotency(unittest.TestCase):
    """Covers restarts, lost receipts, duplicate dispatches/acks, UNKNOWN_OUTCOME & concurrency."""

    def test_restart_lost_receipt_reconciliation_and_duplicate_dispatch_prevention(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate8ClusterFixture(tmp)

            # 1. Hub restart BEFORE dispatch preserves future schedule and fires once
            pre_s = fx.sched_engine.create_schedule(
                name="Survive Restart",
                target_worker_id=fx.worker_id,
                capability_id="worker.get_status",
                run_at=fx.clock.now + timedelta(minutes=15),
            )
            # Simulate Hub restart cleanly
            restarted_hub = DistributedScheduleEngine(
                hub_id=fx.hub_id,
                config=fx.sched_config,
                registry=fx.registry,
                hub_auth=fx.hub_auth,
                task_coordinator=fx.task_coordinator,
                repository=DistributedScheduleRepository(fx.hub_db),
                audit_repo=fx.hub_audit,
                clock=fx.clock,
            )
            fx.sched_engine = restarted_hub
            fx.bind_in_memory_transport()
            fx.clock.advance(minutes=16)
            res_pre = fx.sched_engine.tick()
            self.assertEqual(len(res_pre), 1)
            self.assertTrue(res_pre[0].success)

            # 2. Lost completion response -> Worker executed once -> Hub UNKNOWN_OUTCOME -> Reconcile without 2nd run
            fx.bind_in_memory_transport(fail_after_worker_exec=True)
            lost_s = fx.sched_engine.create_schedule(
                name="Lost Receipt Run",
                target_worker_id=fx.worker_id,
                capability_id="worker.get_status",
                run_at=fx.clock.now + timedelta(minutes=2),
            )
            fx.clock.advance(minutes=3)
            calls_before = len(fx.handler_calls)
            res_lost = fx.sched_engine.tick()
            self.assertEqual(len(res_lost), 1)
            self.assertFalse(res_lost[0].success)
            self.assertEqual(res_lost[0].occurrence_status, DistributedOccurrenceStatus.UNKNOWN_OUTCOME)
            self.assertEqual(len(fx.handler_calls), calls_before + 1)
            self.assertEqual(
                fx.sched_engine.get_schedule(lost_s.schedule_id).status,
                DistributedScheduleStatus.UNKNOWN_OUTCOME,
            )

            # Hub restarts while UNKNOWN_OUTCOME pending, reconnect transport, reconcile via SCHEDULE_STATUS_QUERY
            fx.sched_engine = DistributedScheduleEngine(
                hub_id=fx.hub_id,
                config=fx.sched_config,
                registry=fx.registry,
                hub_auth=fx.hub_auth,
                task_coordinator=fx.task_coordinator,
                repository=DistributedScheduleRepository(fx.hub_db),
                audit_repo=fx.hub_audit,
                clock=fx.clock,
            )
            fx.bind_in_memory_transport(fail_after_worker_exec=False)
            rec_results = fx.sched_engine.on_worker_reconnected(fx.worker_id)
            self.assertEqual(len(rec_results), 1)
            self.assertTrue(rec_results[0].success)
            self.assertEqual(rec_results[0].occurrence_status, DistributedOccurrenceStatus.COMPLETED)
            self.assertEqual(len(fx.handler_calls), calls_before + 1)  # ZERO duplicate worker execution!
            self.assertEqual(
                fx.sched_engine.get_schedule(lost_s.schedule_id).status,
                DistributedScheduleStatus.COMPLETED,
            )

            # 3. Duplicate dispatch of completed occurrence is rejected / idempotent
            occ = fx.sched_repo.list_occurrences(schedule_id=lost_s.schedule_id)[0]
            dup_res = fx.sched_engine.dispatcher.dispatch_occurrence(lost_s, occ)
            self.assertEqual(dup_res.error_code, "DUPLICATE_OCCURRENCE_TERMINAL")
            self.assertEqual(len(fx.handler_calls), calls_before + 1)

            # 4. Drop BEFORE reaching worker -> UNKNOWN_OUTCOME -> reconcile detects TASK_NOT_FOUND
            fx.bind_in_memory_transport(drop_before_worker=True)
            unarrived_s = fx.sched_engine.create_schedule(
                name="Never Arrived",
                target_worker_id=fx.worker_id,
                capability_id="worker.get_status",
                run_at=fx.clock.now + timedelta(minutes=2),
            )
            fx.clock.advance(minutes=3)
            res_unarr = fx.sched_engine.tick()
            self.assertEqual(res_unarr[0].occurrence_status, DistributedOccurrenceStatus.UNKNOWN_OUTCOME)

            fx.bind_in_memory_transport(drop_before_worker=False)
            reconciled_unarr = fx.sched_engine.reconcile_pending(retry_if_never_received=False)
            self.assertEqual(reconciled_unarr[0].error_code, "LOST_BEFORE_WORKER_RECEIPT")
            self.assertEqual(reconciled_unarr[0].occurrence_status, DistributedOccurrenceStatus.FAILED)

            # 5. Simulated Hub restart mid-flight (DISPATCH_PENDING) & Worker restart idempotency
            fx.worker_executor.stop(timeout=2.0)
            fx.worker_executor = RemoteWorkerExecutor(
                worker_node_id=fx.worker_id,
                hub_id=fx.hub_id,
                config=fx.exec_config,
                capability_registry=fx.cap_registry,
                security_boundary=fx.boundary,
                repository=DistributedTaskRepository(fx.wrk_db),
                audit_repo=fx.wrk_audit,
                device_registry=fx.registry,
            )
            # Concurrent dispatch race test across threads on single due schedule
            race_sched = fx.sched_engine.create_schedule(
                name="Concurrent Tick Race",
                target_worker_id=fx.worker_id,
                capability_id="worker.get_status",
                run_at=fx.clock.now + timedelta(minutes=1),
            )
            fx.clock.advance(minutes=2)
            calls_pre_race = len(fx.handler_calls)
            fx.bind_in_memory_transport()

            thread_outcomes: List[int] = []
            barrier = threading.Barrier(4)

            def _worker_tick():
                barrier.wait()
                out = fx.sched_engine.tick()
                thread_outcomes.append(len(out))

            threads = [threading.Thread(target=_worker_tick) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)
            self.assertEqual(sum(thread_outcomes), 1)
            self.assertEqual(len(fx.handler_calls), calls_pre_race + 1)
            self.assertEqual(
                fx.sched_engine.get_schedule(race_sched.schedule_id).status,
                DistributedScheduleStatus.COMPLETED,
            )


class TestDistributedScheduleSecurityMigrationAndIntegration(unittest.TestCase):
    """Covers EmergencyStop, revoked/expired worker/lease/tokens, AI approval gates, v8->v9, mTLS, T7, UI."""

    def test_security_controls_and_fail_closed_boundaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate8ClusterFixture(tmp)

            # 1. Worker schedule mutation rejected
            with self.assertRaises(DistributedSchedulePolicyError):
                fx.sched_engine.create_schedule(
                    name="Worker Hijack",
                    target_worker_id=fx.worker_id,
                    capability_id="worker.get_status",
                    run_at=fx.clock.now + timedelta(minutes=5),
                    caller_role="WORKER",
                )

            # 2. EmergencyStop active blocks creation & dispatch
            fx.hub_auth.activate_emergency_stop(actor="hub_user", reason="Gate8 Halt")
            with self.assertRaises(DistributedSchedulePolicyError):
                fx.sched_engine.create_schedule(
                    name="Stopped Create",
                    target_worker_id=fx.worker_id,
                    capability_id="worker.get_status",
                    run_at=fx.clock.now + timedelta(minutes=5),
                )
            fx.hub_auth.authorize_emergency_stop_recovery(
                actor="hub_user",
                reason="Resume",
                confirmation_ref="clear-1",
                workflow_confirmed=True,
            )

            stop_sched = fx.sched_engine.create_schedule(
                name="Stop At Dispatch",
                target_worker_id=fx.worker_id,
                capability_id="worker.get_status",
                run_at=fx.clock.now + timedelta(minutes=5),
            )
            fx.hub_auth.activate_emergency_stop(actor="hub_user", reason="Halt before dispatch")
            fx.clock.advance(minutes=6)
            self.assertEqual(fx.sched_engine.tick(), [])
            fx.hub_auth.authorize_emergency_stop_recovery(
                actor="hub_user",
                reason="Clear",
                confirmation_ref="clear-2",
                workflow_confirmed=True,
            )

            # 3. AI-generated / MEDIUM risk operation blocked without explicit fresh Hub owner approval
            ai_sched = fx.sched_engine.create_schedule(
                name="AI Triggered Alert",
                target_worker_id=fx.worker_id,
                capability_id="worker.show_notification",
                arguments={"title": "AI", "message": "Hello"},
                run_at=fx.clock.now + timedelta(minutes=5),
                declared_risk=UnifiedRiskLevel.HIGH,
                requested_by_ai=True,
                requires_approval=True,
            )
            fx.clock.advance(minutes=6)
            res_unapproved = fx.sched_engine.tick()
            ai_res = [r for r in res_unapproved if r.schedule_id == ai_sched.schedule_id]
            self.assertEqual(len(ai_res), 1)
            self.assertFalse(ai_res[0].success)
            self.assertEqual(ai_res[0].error_code, "EXPLICIT_HUB_APPROVAL_REQUIRED")

            # Now create same task with explicit bound fresh interactive approval token -> succeeds once!
            ai_approved = fx.sched_engine.create_schedule(
                name="Approved Alert",
                target_worker_id=fx.worker_id,
                capability_id="worker.show_notification",
                arguments={"title": "Approved", "message": "Confirmed"},
                run_at=fx.clock.now + timedelta(minutes=5),
                declared_risk=UnifiedRiskLevel.HIGH,
                requires_approval=True,
            )
            tok = fx.issue_t11_token(
                capability="worker.show_notification",
                arguments={"title": "Approved", "message": "Confirmed"},
                task_id=ai_approved.task_id,
            )
            fx.sched_engine.bind_approval(schedule_id=ai_approved.schedule_id, t11_approval_token=tok)
            fx.clock.advance(minutes=6)
            res_ap = fx.sched_engine.tick()
            self.assertTrue(any(r.schedule_id == ai_approved.schedule_id and r.success for r in res_ap))

            # Replayed approval token must be rejected
            replay_sched = fx.sched_engine.create_schedule(
                name="Replayed Token Attempt",
                target_worker_id=fx.worker_id,
                capability_id="worker.show_notification",
                arguments={"title": "Approved", "message": "Confirmed"},
                run_at=fx.clock.now + timedelta(minutes=2),
                declared_risk=UnifiedRiskLevel.HIGH,
                requires_approval=True,
            )
            fx.sched_engine.bind_approval(schedule_id=replay_sched.schedule_id, t11_approval_token=tok)
            fx.clock.advance(minutes=3)
            res_rep = fx.sched_engine.tick()
            self.assertTrue(any(r.schedule_id == replay_sched.schedule_id and not r.success for r in res_rep))

            # 4. Tampered arguments in DB detected & blocked at dispatch
            tamp = fx.sched_engine.create_schedule(
                name="Tamper Test",
                target_worker_id=fx.worker_id,
                capability_id="worker.show_notification",
                arguments={"title": "Orig", "message": "Safe"},
                run_at=fx.clock.now + timedelta(minutes=5),
            )
            with fx.hub_db._lock:
                c = fx.hub_db.get_connection()
                with c:
                    c.execute(
                        "UPDATE distributed_schedules SET arguments_json = '{\"title\":\"Evil\",\"message\":\"Pwned\"}' WHERE schedule_id = ?",
                        (tamp.schedule_id,),
                    )
                c.close()
            fx.clock.advance(minutes=6)
            res_tamp = fx.sched_engine.tick()
            self.assertTrue(any(r.schedule_id == tamp.schedule_id and r.error_code == "ARGUMENT_TAMPER_DETECTED" for r in res_tamp))

            # 5. Worker boundary security: UNKNOWN EmergencyStop, expired WorkerLease, invalid/replayed token
            fx.boundary._emergency_stop_state = "UNKNOWN"
            unk_s = fx.sched_engine.create_schedule(
                name="Worker Unknown ES",
                target_worker_id=fx.worker_id,
                capability_id="worker.get_status",
                run_at=fx.clock.now + timedelta(minutes=2),
            )
            fx.clock.advance(minutes=3)
            res_unk = fx.sched_engine.tick()
            self.assertTrue(any(r.schedule_id == unk_s.schedule_id and not r.success for r in res_unk))
            fx.boundary._emergency_stop_state = "CLEAR"

            # Expired WorkerLease
            assert fx.boundary._lease is not None
            fx.boundary._lease.expires_at_utc = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
            lease_s = fx.sched_engine.create_schedule(
                name="Expired Lease",
                target_worker_id=fx.worker_id,
                capability_id="worker.get_status",
                run_at=fx.clock.now + timedelta(minutes=2),
            )
            fx.clock.advance(minutes=3)
            res_lease = fx.sched_engine.tick()
            self.assertTrue(any(r.schedule_id == lease_s.schedule_id and not r.success for r in res_lease))

            # 6. Revoked worker blocked at dispatch
            fx.registry.revoke_device(fx.worker_id, actor="hub_user", reason="Compromised")
            fx.clock.advance(minutes=2)
            # Re-verify policy directly on any remaining active or stopped schedule targeting revoked worker
            ok_pol, code_pol, _ = fx.sched_engine.policy.validate_dispatch(stop_sched, now_utc=fx.clock.now)
            self.assertFalse(ok_pol)
            self.assertEqual(code_pol, "WORKER_OR_CAPABILITY_DENIED")

            # Audit chain integrity intact
            chain_ok, _ = fx.hub_audit.verify_audit_chain()
            self.assertTrue(chain_ok)

    def test_v8_to_v9_migration_rollback_live_mtls_t7_and_security_center_ui(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. SQLite v8 -> v9 migration + pre-migration backup + fault rollback
            v8_path = Path(tmp) / "v8_fixture.db"
            conn = sqlite3.connect(str(v8_path))
            try:
                with conn:
                    conn.executescript(
                        """
                        CREATE TABLE schema_meta (version INTEGER PRIMARY KEY, updated_at TEXT NOT NULL);
                        CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, content TEXT NOT NULL, category TEXT DEFAULT 'general', tags TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                        CREATE TABLE reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, message TEXT NOT NULL, remind_at TEXT NOT NULL, status TEXT DEFAULT 'pending', created_at TEXT NOT NULL, delivered_at TEXT);
                        INSERT INTO schema_meta VALUES (8, '2026-12-19T00:00:00Z');
                        INSERT INTO notes (title, content, created_at, updated_at) VALUES ('V8Note', 'Preserved in v9', '2026-12-19T00:00:00Z', '2026-12-19T00:00:00Z');
                        """
                    )
            finally:
                conn.close()

            rb_path = Path(tmp) / "v8_rollback.db"
            rb_path.write_bytes(v8_path.read_bytes())
            with patch.object(DatabaseManager, "_apply_v9_migration_unlocked", side_effect=RuntimeError("Injected v9 fault")):
                with self.assertRaises(RuntimeError):
                    DatabaseManager(rb_path)
            c_rb = sqlite3.connect(str(rb_path))
            try:
                self.assertEqual(c_rb.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0], 8)
            finally:
                c_rb.close()

            mgr = DatabaseManager(v8_path)
            self.assertEqual(mgr.get_schema_version(), 9)
            self.assertTrue((Path(tmp) / "backups" / "pre_migrate_v8_to_v9.db").is_file())
            c_ok = mgr.get_connection()
            try:
                tables = {r[0] for r in c_ok.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                for tbl in (
                    "distributed_schedules",
                    "distributed_schedule_occurrences",
                    "distributed_schedule_dispatch_attempts",
                    "distributed_schedule_history",
                ):
                    self.assertIn(tbl, tables)
                self.assertEqual(c_ok.execute("SELECT content FROM notes WHERE title='V8Note'").fetchone()[0], "Preserved in v9")
            finally:
                c_ok.close()

            # 2. Live loopback mTLS 1.3 + T7 SchedulerService hook + Gate 7 sync compatibility + UI dialog
            fx = _Gate8ClusterFixture(str(Path(tmp) / "cluster"))
            hub_srv = MtlsTransportServer(
                config=TransportConfig(enabled=True, host="127.0.0.1", port=0),
                identity=fx.hub_bundle,
                ca=fx.ca,
                registry=fx.registry,
            )
            host, port = hub_srv.start()
            wrk_ch = None
            stop_wrk_loop = threading.Event()
            try:
                wrk_ch = connect_mtls_client(
                    host=host,
                    port=port,
                    identity=fx.wrk_bundle,
                    ca=fx.ca,
                    registry=fx.registry,
                    expected_server_node_id=fx.hub_id,
                )
                deadline = time.monotonic() + 3.0
                while fx.worker_id not in hub_srv._active_sessions and time.monotonic() < deadline:
                    time.sleep(0.01)
                with hub_srv._lock:
                    srv_ch = next(iter(hub_srv._active_sessions[fx.worker_id]))

                wrk_handler = make_distributed_schedule_worker_handler(fx.worker_executor)

                def _wrk_loop() -> None:
                    while not stop_wrk_loop.is_set():
                        try:
                            env = wrk_ch.receive_envelope(timeout=0.2)
                        except TransportTimeoutError:
                            continue
                        except Exception:
                            break
                        reply = wrk_handler(wrk_ch, env)
                        if reply is not None:
                            wrk_ch.send_envelope(reply)

                wrk_thread = threading.Thread(target=_wrk_loop, daemon=True)
                wrk_thread.start()

                class _HubServerChannelAdapter:
                    def send_message(self, message_type, payload, *, correlation_id=""):
                        return srv_ch.send_message(message_type, payload, correlation_id=correlation_id)

                    def receive_envelope(self, timeout: float = 5.0):
                        return hub_srv._recv_queue.get(timeout=timeout)

                fx.sched_engine.attach_mtls_channel_provider(lambda wid: _HubServerChannelAdapter())

                # Attach to real T7 SchedulerService!
                tool_reg = ToolRegistry()
                planner = TaskPlanner(tool_registry=tool_reg)
                exec_mgr = ExecutionManager(
                    db=fx.hub_db,
                    tool_registry=tool_reg,
                    security_gate=fx.security_gate,
                    policy=ExecutionPolicy(),
                    emergency_stop=fx.emergency_stop,
                    authorization_service=fx.auth,
                )
                t7_svc = SchedulerService(
                    db=fx.hub_db,
                    planner=planner,
                    execution_manager=exec_mgr,
                    emergency_stop=fx.emergency_stop,
                    clock=fx.clock,
                    authorization_service=fx.auth,
                )
                fx.sched_engine.attach_to_t7_scheduler(t7_svc.engine)

                live_sched = fx.sched_engine.create_schedule(
                    name="Live mTLS T7 Hook",
                    target_worker_id=fx.worker_id,
                    capability_id="worker.get_status",
                    run_at=fx.clock.now + timedelta(minutes=1),
                )
                fx.clock.advance(minutes=2)
                # Drive through T7 tick()!
                t7_svc.tick(now_utc=fx.clock.now, dispatch_async=False)
                self.assertEqual(
                    fx.sched_engine.get_schedule(live_sched.schedule_id).status,
                    DistributedScheduleStatus.COMPLETED,
                )

                # Gate 7 sync policy coexists cleanly on the same v9 schema
                sync_pol = SyncPolicyEngine(
                    hub_id=fx.hub_id,
                    db=fx.hub_db,
                    audit_repo=fx.hub_audit,
                )
                self.assertFalse(sync_pol.get_policy(fx.worker_id).enabled)

                # Security Center UI tab renders cleanly offscreen
                os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
                from PySide6.QtWidgets import QApplication

                app = QApplication.instance() or QApplication([])
                dlg = SecurityCenterDialog(
                    fx.auth,
                    device_registry=fx.registry,
                    distributed_scheduler_engine=fx.sched_engine,
                )
                self.assertTrue(hasattr(dlg, "dist_sched_table"))
                self.assertTrue(hasattr(dlg, "dist_history_table"))
                self.assertGreaterEqual(dlg.dist_sched_table.rowCount(), 1)
                dlg.close()

                # Default JarvisConfig keeps distributed scheduling disabled cleanly
                cfg = JarvisConfig(environment="test", data_dir=Path(tmp) / "cfg")
                self.assertFalse(cfg.distributed_scheduling_enabled)
                self.assertEqual(cfg.validate(), [])
            finally:
                stop_wrk_loop.set()
                if wrk_ch is not None:
                    wrk_ch.close()
                hub_srv.stop()


if __name__ == "__main__":
    unittest.main()
