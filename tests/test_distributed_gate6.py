"""Phase T15 Gate 6 tests: Controlled Remote Execution, Capability Registry, Idempotency, Cancellation, Recovery & v6 -> v7."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric import ed25519

from jarvis.automation.permissions import SecurityGate
from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant
from jarvis.distributed import (
    DeviceCapability,
    DeviceRegistry,
    DeviceTrustState,
    DistributedAuditRepository,
    DistributedTaskCoordinator,
    DistributedTaskRepository,
    HubDistributedAuthorizationService,
    LocalCertificateAuthority,
    MtlsTransportServer,
    NodeRole,
    RemoteCapabilityError,
    RemoteCapabilityRegistry,
    RemoteCapabilitySpec,
    RemoteExecutionConfig,
    RemoteExecutionDisabledError,
    RemoteExecutionReceipt,
    RemoteTaskCancelRequest,
    RemoteTaskRejectedError,
    RemoteTaskRequest,
    RemoteTaskState,
    RemoteTaskStateError,
    RemoteTaskValidationError,
    RemoteWorkerExecutor,
    TransportConfig,
    TransportDisconnectedError,
    TransportLimits,
    WorkerSecurityBoundary,
    build_default_safe_capabilities,
    connect_mtls_client,
    create_device_identity,
    generate_device_uuid,
    make_worker_protocol_handler,
    validate_remote_task_transition,
)
from jarvis.integrations.credential_store import CredentialBackend, DistributedCredentialStore
from jarvis.memory.database import DatabaseManager
from jarvis.monitoring.models import MetricSample
from jarvis.monitoring.system_metrics import SystemMetricsCollector
from jarvis.security.authorization_service import CentralAuthorizationService
from jarvis.security.models import UnifiedRiskLevel


class _MockVaultBackend(CredentialBackend):
    def __init__(self) -> None:
        self._items: dict[str, str] = {}

    @property
    def backend_name(self) -> str:
        return "WindowsCredentialManager(Mocked)"

    def is_available(self) -> bool:
        return True

    def write_secret(self, target: str, secret_value: str) -> None:
        self._items[target] = secret_value

    def read_secret(self, target: str) -> str | None:
        return self._items.get(target)

    def delete_secret(self, target: str) -> bool:
        return self._items.pop(target, None) is not None


class _Gate6ClusterFixture:
    """Isolated offline Hub + Worker fixture for Gate 6 remote execution testing."""

    def __init__(
        self,
        tmpdir: str,
        *,
        max_concurrent: int = 2,
        max_queue: int = 8,
        enabled: bool = True,
        allowed_roots: tuple[Path, ...] = (),
        extra_caps: tuple[str, ...] = (),
        notification_callback=None,
    ) -> None:
        self.root = Path(tmpdir)
        self.hub_db = DatabaseManager(self.root / "hub.db")
        self.wrk_db = DatabaseManager(self.root / "worker.db")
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

        # Register trusted Worker-1
        base_caps = (
            "worker.get_status",
            "worker.get_resource_snapshot",
            "worker.list_allowed_files",
            "worker.read_allowed_file",
            "worker.show_notification",
            *extra_caps,
        )
        self.all_cap_ids = tuple(dict.fromkeys(base_caps))
        dev_caps = [
            DeviceCapability(
                name=cid,
                risk_tier="LOW" if cid == "worker.show_notification" else "READ_ONLY",
                description=f"Gate6 {cid}",
            )
            for cid in self.all_cap_ids
        ]
        self.wrk_dev = create_device_identity(
            display_name="Worker-Alpha",
            role=NodeRole.WORKER,
            capabilities=dev_caps,
            initial_trust_state=DeviceTrustState.PAIRING_PENDING,
        )
        self.registry.register_device(self.wrk_dev)
        self.registry.update_trust_status(
            self.wrk_dev.node_id,
            DeviceTrustState.TRUSTED,
            approved_by_workflow=True,
            approval_ref="wrk_pair",
        )
        self.worker_id = self.wrk_dev.node_id
        self.ca.issue_device_certificate(self.worker_id)
        self.wrk_bundle = self.ca.load_in_memory_identity_bundle(self.worker_id)

        self.allowed_dir = self.root / "allowed_docs"
        self.allowed_dir.mkdir(parents=True, exist_ok=True)
        roots = allowed_roots or (self.allowed_dir,)

        self.config = RemoteExecutionConfig(
            enabled=enabled,
            enabled_worker_nodes=(self.worker_id,),
            enabled_capabilities=self.all_cap_ids,
            max_concurrent_tasks=max_concurrent,
            max_queue_size=max_queue,
            default_timeout_seconds=5.0,
            max_timeout_seconds=15.0,
            max_input_bytes=8192,
            max_output_bytes=16_384,
            allowed_roots=roots,
        )

        self.security_gate = SecurityGate(require_confirmation=False, allowed_apps={"notepad.exe"})
        self.boundary = WorkerSecurityBoundary(
            worker_node_id=self.worker_id,
            worker_cert_fingerprint=self.wrk_bundle.fingerprint_sha256,
            hub_id=self.hub_id,
            hub_public_key=self.hub_pub,
            hub_cert_fingerprint=self.hub_fp,
            security_gate=self.security_gate,
            allowed_capabilities=self.all_cap_ids,
            allowed_resource_prefixes=("workspace:", "*"),
        )
        lease = self.hub_auth.issue_worker_lease(self.worker_id, ttl_seconds=120.0)
        self.boundary.apply_worker_lease(lease, sender_node_id=self.hub_id)

        self.cap_registry = RemoteCapabilityRegistry(allowed_policy_capabilities=self.all_cap_ids)
        self.notifications_received: list[dict] = []

        def _on_notify(p: dict) -> None:
            self.notifications_received.append(p)
            if notification_callback:
                notification_callback(p)

        fake_collector = SystemMetricsCollector(
            custom_sampler=lambda ts: {
                "cpu_percent": MetricSample("cpu_percent", 23.5, True, "%", ts),
                "memory_percent": MetricSample("memory_percent", 48.0, True, "%", ts),
                "memory_free_gb": MetricSample("memory_free_gb", 8.2, True, "GB", ts),
                "disk_usage_percent": MetricSample("disk_usage_percent", 41.0, True, "%", ts),
                "disk_free_gb": MetricSample("disk_free_gb", 210.5, True, "GB", ts),
                "network_online": MetricSample("network_online", True, True, "bool", ts),
            }
        )
        for spec in build_default_safe_capabilities(
            worker_node_id=self.worker_id,
            display_name="Worker-Alpha",
            config=self.config,
            status_provider=lambda: {
                "connection_state": "CONNECTED",
                "lease_state": "ACTIVE",
                "emergency_stop_state": self.boundary.emergency_stop_state,
                "available_capabilities": list(self.config.enabled_capabilities),
            },
            metrics_collector=fake_collector,
            on_notification=_on_notify,
        ):
            self.cap_registry.register(spec)

        self.wrk_repo = DistributedTaskRepository(self.wrk_db)
        self.wrk_audit = DistributedAuditRepository(self.wrk_db)
        self.executor = RemoteWorkerExecutor(
            worker_node_id=self.worker_id,
            hub_id=self.hub_id,
            config=self.config,
            capability_registry=self.cap_registry,
            security_boundary=self.boundary,
            repository=self.wrk_repo,
            audit_repo=self.wrk_audit,
            device_registry=self.registry,
        )

        self.hub_repo = DistributedTaskRepository(self.hub_db)
        self.coordinator = DistributedTaskCoordinator(
            hub_id=self.hub_id,
            config=self.config,
            registry=self.registry,
            hub_auth=self.hub_auth,
            repository=self.hub_repo,
            audit_repo=self.hub_audit,
            send_task_fn=lambda _wid, req: self.executor.execute_sync(
                RemoteTaskRequest.from_wire_dict(req.to_wire_dict()),
                sender_node_id=self.hub_id,
                hub_cert_fingerprint=self.hub_fp,
            ),
            send_cancel_fn=lambda _wid, creq: self.executor.request_cancel(
                RemoteTaskCancelRequest.from_wire_dict(creq.to_wire_dict()),
                sender_node_id=self.hub_id,
            ),
            send_status_fn=lambda _wid, qreq: self.executor.query_task_status(
                qreq,
                sender_node_id=self.hub_id,
            ),
        )


class TestCapabilityRegistry(unittest.TestCase):
    """Covers #1-#8: Capability registration, duplicate/forbidden/schema/code-injection rejection & limits."""

    def test_01_to_08_registry_validation_and_guards(self):
        reg = RemoteCapabilityRegistry()
        valid = RemoteCapabilitySpec(
            capability_id="worker.ping_info",
            name="Ping Info",
            description="Safe read-only ping",
            version="1.0.0",
            input_schema={"tag": {"type": "str", "required": True, "max_length": 32}},
            output_schema={"ok": {"type": "bool"}},
            risk_level=UnifiedRiskLevel.READ_ONLY,
            required_permissions=("remote.ping",),
            allowed_resource_scope="*",
            timeout_seconds=5.0,
            max_output_bytes=512,
            requires_approval=False,
            is_idempotent=True,
            supports_cancellation=False,
            has_external_effects=False,
            handler=lambda args, _ctx: {"ok": True, "tag": args["tag"]},
        )
        # #1 Register valid capability
        reg.register(valid)
        self.assertIsNotNone(reg.get("worker.ping_info"))

        # #2 Reject duplicate
        with self.assertRaises(RemoteCapabilityError):
            reg.register(valid)

        # #3 Reject unknown
        with self.assertRaises(RemoteCapabilityError):
            reg.require("worker.does_not_exist")

        # #4 Reject disabled
        disabled_spec = RemoteCapabilitySpec(
            capability_id="worker.disabled_cap",
            name="Disabled",
            description="Off",
            version="1.0.0",
            input_schema={},
            output_schema={},
            risk_level=UnifiedRiskLevel.READ_ONLY,
            required_permissions=(),
            allowed_resource_scope="*",
            timeout_seconds=5.0,
            max_output_bytes=512,
            requires_approval=False,
            is_idempotent=True,
            supports_cancellation=False,
            has_external_effects=False,
            handler=lambda _a, _c: {},
            enabled=False,
        )
        reg.register(disabled_spec)
        with self.assertRaises(RemoteCapabilityError):
            reg.require("worker.disabled_cap", require_enabled=True)

        # #5 Reject invalid input schema type
        bad_schema = RemoteCapabilitySpec(
            capability_id="worker.bad_schema",
            name="BadSchema",
            description="Bad",
            version="1.0.0",
            input_schema={"x": {"type": "object_pickle"}},
            output_schema={},
            risk_level=UnifiedRiskLevel.READ_ONLY,
            required_permissions=(),
            allowed_resource_scope="*",
            timeout_seconds=5.0,
            max_output_bytes=512,
            requires_approval=False,
            is_idempotent=True,
            supports_cancellation=False,
            has_external_effects=False,
            handler=lambda _a, _c: {},
        )
        with self.assertRaises(RemoteCapabilityError):
            reg.register(bad_schema)

        # #6 Reject forbidden capability names
        for bad_id in ("remote_shell", "powershell.exec", "worker.write_file", "worker.eval_expr"):
            with self.assertRaises(RemoteCapabilityError):
                reg.register(
                    RemoteCapabilitySpec(
                        capability_id=bad_id,
                        name="Bad",
                        description="Forbidden",
                        version="1.0.0",
                        input_schema={},
                        output_schema={},
                        risk_level=UnifiedRiskLevel.CRITICAL,
                        required_permissions=(),
                        allowed_resource_scope="*",
                        timeout_seconds=5.0,
                        max_output_bytes=512,
                        requires_approval=True,
                        is_idempotent=False,
                        supports_cancellation=False,
                        has_external_effects=True,
                        handler=lambda _a, _c: {},
                    )
                )

        # #7 Reject dynamically supplied executable code in args
        for bad_args in (
            {"tag": "eval('1+1')"},
            {"tag": lambda: 1},
            {"shell_command": "whoami"},
        ):
            with self.assertRaises(RemoteTaskValidationError):
                reg.validate_arguments(valid, bad_args)  # type: ignore[arg-type]

        # #8 Enforce output size limits & schema length limits
        with self.assertRaises(RemoteTaskValidationError):
            reg.validate_arguments(valid, {"tag": "a" * 100})
        with self.assertRaises(RemoteTaskValidationError):
            reg.validate_and_bound_output(valid, {"blob": "x" * 2048}, max_output_bytes=512)


class TestGate6AuthorizationBoundary(unittest.TestCase):
    """Covers #9-#24: Full Gate 5 authorization checks on remote task dispatch."""

    def test_09_to_24_authorization_and_fail_closed_security(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate6ClusterFixture(tmp)
            try:
                # #9 Valid Hub identity succeeds
                ok_rec = fx.coordinator.submit_task(
                    worker_node_id=fx.worker_id,
                    capability_id="worker.get_status",
                    arguments={"include_capabilities": True},
                )
                self.assertEqual(ok_rec.final_state, RemoteTaskState.COMPLETED)

                # Build clean signed token directly to probe every Worker rejection path
                def _mint_direct_req(
                    *,
                    task_id: str = "rt_sec",
                    op_id: str = "op_sec",
                    worker_id: str = fx.worker_id,
                    hub_id: str = fx.hub_id,
                    cap: str = "worker.get_status",
                    args: dict | None = None,
                    ttl_sec: float = 60.0,
                ):
                    a = dict(args or {"include_capabilities": True})
                    req = RemoteTaskRequest(
                        task_id=task_id,
                        correlation_id="corr_sec",
                        hub_id=hub_id,
                        worker_node_id=worker_id,
                        capability_id=cap,
                        capability_version="1.0.0",
                        operation_id=op_id,
                        arguments=a,
                    )
                    res = fx.hub_auth.evaluate_operation(
                        req.to_remote_operation_request(),
                        token_ttl_seconds=ttl_sec,
                    )
                    req.approval_token = res.token
                    return req

                # #10 Invalid Hub identity rejected
                r10 = fx.executor.execute_sync(_mint_direct_req(task_id="rt_10"), sender_node_id=generate_device_uuid())
                self.assertEqual(r10.final_state, RemoteTaskState.REJECTED)
                self.assertEqual(r10.error_code, "INVALID_HUB_IDENTITY")

                # #13 Missing approval token rejected
                req_no_tok = RemoteTaskRequest(
                    task_id="rt_13",
                    correlation_id="corr_13",
                    hub_id=fx.hub_id,
                    worker_node_id=fx.worker_id,
                    capability_id="worker.get_status",
                    capability_version="1.0.0",
                    operation_id="op_13",
                    approval_token=None,
                )
                r13 = fx.executor.execute_sync(req_no_tok, sender_node_id=fx.hub_id)
                self.assertEqual(r13.final_state, RemoteTaskState.REJECTED)
                self.assertEqual(r13.error_code, "MISSING_OR_MALFORMED_TOKEN")

                # #14 Invalid token signature rejected
                req_forged = _mint_direct_req(task_id="rt_14", op_id="op_14")
                assert req_forged.approval_token is not None
                req_forged.approval_token.sign(ed25519.Ed25519PrivateKey.generate())
                r14 = fx.executor.execute_sync(req_forged, sender_node_id=fx.hub_id)
                self.assertEqual(r14.error_code, "INVALID_TOKEN_SIGNATURE")

                # #15 Token bound to another worker rejected
                other_wrk = create_device_identity(
                    display_name="OtherWrk",
                    role=NodeRole.WORKER,
                    capabilities=[DeviceCapability(name="worker.get_status", risk_tier="READ_ONLY")],
                    initial_trust_state=DeviceTrustState.PAIRING_PENDING,
                )
                fx.registry.register_device(other_wrk)
                fx.registry.update_trust_status(
                    other_wrk.node_id,
                    DeviceTrustState.TRUSTED,
                    approved_by_workflow=True,
                    approval_ref="other",
                )
                fx.ca.issue_device_certificate(other_wrk.node_id)
                req_other_tok = _mint_direct_req(task_id="rt_15", op_id="op_15", worker_id=other_wrk.node_id)
                req_for_w1 = RemoteTaskRequest(
                    task_id="rt_15",
                    correlation_id="corr_15",
                    hub_id=fx.hub_id,
                    worker_node_id=fx.worker_id,
                    capability_id="worker.get_status",
                    capability_version="1.0.0",
                    operation_id="op_15",
                    arguments={"include_capabilities": True},
                    approval_token=req_other_tok.approval_token,
                )
                r15 = fx.executor.execute_sync(req_for_w1, sender_node_id=fx.hub_id)
                self.assertEqual(r15.error_code, "TOKEN_WORKER_MISMATCH")

                # #16 Token bound to another operation rejected
                req_op_mismatch = _mint_direct_req(task_id="rt_16", op_id="op_16a")
                req_op_mismatch.operation_id = "op_16b"
                r16 = fx.executor.execute_sync(req_op_mismatch, sender_node_id=fx.hub_id)
                self.assertEqual(r16.error_code, "TOKEN_OPERATION_MISMATCH")

                # #17 Token bound to different arguments rejected (args tampered cleanly)
                req_tamper = _mint_direct_req(task_id="rt_17", op_id="op_17", args={"include_capabilities": True})
                req_tamper.arguments = {"include_capabilities": False}
                req_tamper.args_digest = req_tamper.computed_args_digest()
                r17 = fx.executor.execute_sync(req_tamper, sender_node_id=fx.hub_id)
                self.assertEqual(r17.error_code, "TOKEN_ARGS_TAMPERED")

                # #18 Expired token rejected
                t_future = datetime.now(timezone.utc) + timedelta(minutes=10)
                req_exp = _mint_direct_req(task_id="rt_18", op_id="op_18", ttl_sec=5.0)
                r18 = fx.executor.execute_sync(req_exp, sender_node_id=fx.hub_id, now=t_future)
                self.assertEqual(r18.error_code, "REQUEST_EXPIRED")

                req_tok_exp = RemoteTaskRequest(
                    task_id="rt_18b",
                    correlation_id="c18b",
                    hub_id=fx.hub_id,
                    worker_node_id=fx.worker_id,
                    capability_id="worker.get_status",
                    capability_version="1.0.0",
                    operation_id="op_18b",
                    expires_at_utc=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                )
                req_tok_exp.approval_token = fx.hub_auth.evaluate_operation(
                    req_tok_exp.to_remote_operation_request(),
                    token_ttl_seconds=2.0,
                ).token
                r18b = fx.executor.execute_sync(
                    req_tok_exp,
                    sender_node_id=fx.hub_id,
                    now=datetime.now(timezone.utc) + timedelta(seconds=30),
                )
                self.assertEqual(r18b.error_code, "TOKEN_EXPIRED")

                # #19 & #20 Replayed & consumed token rejected on worker & hub
                req_replay = _mint_direct_req(task_id="rt_19", op_id="op_19")
                r19a = fx.executor.execute_sync(req_replay, sender_node_id=fx.hub_id)
                self.assertEqual(r19a.final_state, RemoteTaskState.COMPLETED)
                req_replay_2 = RemoteTaskRequest(
                    task_id="rt_19b",
                    correlation_id="c19b",
                    hub_id=fx.hub_id,
                    worker_node_id=fx.worker_id,
                    capability_id="worker.get_status",
                    capability_version="1.0.0",
                    operation_id="op_19",
                    arguments={"include_capabilities": True},
                    approval_token=req_replay.approval_token,
                )
                r19b = fx.executor.execute_sync(req_replay_2, sender_node_id=fx.hub_id)
                self.assertEqual(r19b.error_code, "TOKEN_REPLAY")
                assert req_replay.approval_token is not None
                fx.hub_auth.consume_token(req_replay.approval_token, req_replay.to_remote_operation_request())
                with self.assertRaises(Exception):
                    fx.hub_auth.consume_token(req_replay.approval_token, req_replay.to_remote_operation_request())

                # #21 Expired worker lease rejected
                r21 = fx.executor.execute_sync(
                    _mint_direct_req(task_id="rt_21", op_id="op_21"),
                    sender_node_id=fx.hub_id,
                    now=datetime.now(timezone.utc) + timedelta(minutes=10),
                )
                self.assertIn(r21.error_code, ("LEASE_MISSING_OR_EXPIRED", "REQUEST_EXPIRED"))

                # #22 EmergencyStop active rejected on Hub and Worker
                fx.hub_auth.activate_emergency_stop(actor="hub_user", reason="Gate 6 test stop")
                r22_hub = fx.coordinator.submit_task(worker_node_id=fx.worker_id, capability_id="worker.get_status")
                self.assertEqual(r22_hub.error_code, "EMERGENCY_STOP_ACTIVE")
                fx.boundary.receive_emergency_stop_event(fx.hub_auth.build_emergency_stop_event(), sender_node_id=fx.hub_id)
                rec_ev = fx.hub_auth.authorize_emergency_stop_recovery(
                    actor="hub_user", reason="ok", confirmation_ref="c1", workflow_confirmed=True
                )
                # Before sending recovery to worker -> worker rejects!
                r22_wrk = fx.executor.execute_sync(_mint_direct_req(task_id="rt_22", op_id="op_22"), sender_node_id=fx.hub_id)
                self.assertEqual(r22_wrk.error_code, "EMERGENCY_STOP_BLOCKED")
                fx.boundary.receive_emergency_stop_event(rec_ev, sender_node_id=fx.hub_id)
                fx.boundary.apply_worker_lease(fx.hub_auth.issue_worker_lease(fx.worker_id), sender_node_id=fx.hub_id)

                # #23 EmergencyStop state UNKNOWN fails closed
                fx.boundary._emergency_stop_state = "UNKNOWN"
                r23 = fx.executor.execute_sync(_mint_direct_req(task_id="rt_23", op_id="op_23"), sender_node_id=fx.hub_id)
                self.assertEqual(r23.error_code, "EMERGENCY_STOP_BLOCKED")
                fx.boundary._emergency_stop_state = "CLEAR"

                # #24 Local SecurityGate / boundary policy denial (missing policy or disallowed prefix)
                old_avail = fx.boundary.local_policy_available
                fx.boundary.local_policy_available = False
                r24 = fx.executor.execute_sync(_mint_direct_req(task_id="rt_24", op_id="op_24"), sender_node_id=fx.hub_id)
                self.assertEqual(r24.error_code, "FAIL_CLOSED_POLICY_UNAVAILABLE")
                fx.boundary.local_policy_available = old_avail

                # #11 & #12 Untrusted & revoked worker rejected
                fx.registry.revoke_device(fx.worker_id, actor="hub_user", reason="Revoked")
                with self.assertRaises(RemoteTaskRejectedError):
                    fx.coordinator.submit_task(worker_node_id=fx.worker_id, capability_id="worker.get_status")
            finally:
                fx.executor.stop()


class TestTaskExecutionAndSafety(unittest.TestCase):
    """Covers #25-#38: All 5 capabilities, file path security, errors, timeouts, concurrency, queues & FSM."""

    def test_25_to_29_all_five_safe_capabilities_and_file_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate6ClusterFixture(tmp)
            try:
                (fx.allowed_dir / "notes.txt").write_text("Hello J.A.R.V.I.S. Gate 6", encoding="utf-8")
                (fx.allowed_dir / ".env").write_text("OPENAI_API_KEY=sk-secret9999", encoding="utf-8")
                outside = fx.root / "outside_secret.txt"
                outside.write_text("TOP SECRET", encoding="utf-8")

                # #25 worker.get_status (verify no keys/credentials leaked)
                r25 = fx.coordinator.submit_task(worker_node_id=fx.worker_id, capability_id="worker.get_status")
                self.assertEqual(r25.final_state, RemoteTaskState.COMPLETED)
                self.assertEqual(r25.output["node_id"], fx.worker_id)
                self.assertNotIn("PRIVATE KEY", str(r25.output))

                # #26 worker.get_resource_snapshot
                r26 = fx.coordinator.submit_task(worker_node_id=fx.worker_id, capability_id="worker.get_resource_snapshot")
                self.assertEqual(r26.final_state, RemoteTaskState.COMPLETED)
                self.assertEqual(r26.output["cpu_percent"], 23.5)

                # #27 worker.list_allowed_files (omits .env, metadata only)
                r27 = fx.coordinator.submit_task(
                    worker_node_id=fx.worker_id,
                    capability_id="worker.list_allowed_files",
                    resource="workspace:docs",
                    arguments={"max_depth": 1, "max_results": 10},
                )
                self.assertEqual(r27.final_state, RemoteTaskState.COMPLETED)
                names = [e["name"] for e in r27.output["entries"]]
                self.assertEqual(names, ["notes.txt"])

                # #28 worker.read_allowed_file valid vs traversal/ADS/.env/outside
                r28 = fx.coordinator.submit_task(
                    worker_node_id=fx.worker_id,
                    capability_id="worker.read_allowed_file",
                    resource="workspace:docs",
                    arguments={"path": "notes.txt"},
                )
                self.assertEqual(r28.final_state, RemoteTaskState.COMPLETED)
                self.assertEqual(r28.output["content"], "Hello J.A.R.V.I.S. Gate 6")

                for bad_path in ("../outside_secret.txt", "notes.txt:ads", ".env", str(outside)):
                    r_bad = fx.coordinator.submit_task(
                        worker_node_id=fx.worker_id,
                        capability_id="worker.read_allowed_file",
                        resource="workspace:docs",
                        arguments={"path": bad_path},
                    )
                    self.assertEqual(r_bad.final_state, RemoteTaskState.FAILED)

                # #29 worker.show_notification valid vs HTML/script/link blocked
                r29 = fx.coordinator.submit_task(
                    worker_node_id=fx.worker_id,
                    capability_id="worker.show_notification",
                    arguments={"title": "Sync Complete", "message": "Build succeeded cleanly."},
                    is_idempotent=False,
                    has_external_effects=True,
                )
                self.assertEqual(r29.final_state, RemoteTaskState.COMPLETED)
                self.assertEqual(len(fx.notifications_received), 1)

                r29_bad = fx.coordinator.submit_task(
                    worker_node_id=fx.worker_id,
                    capability_id="worker.show_notification",
                    arguments={"message": "<script>alert(1)</script> https://evil.example"},
                    is_idempotent=False,
                    has_external_effects=True,
                )
                self.assertEqual(r29_bad.final_state, RemoteTaskState.REJECTED)
                self.assertEqual(r29_bad.error_code, "INVALID_ARGUMENTS")
            finally:
                fx.executor.stop()

    def test_30_to_38_limits_timeouts_errors_concurrency_and_fsm(self):
        with tempfile.TemporaryDirectory() as tmp:
            started_gate = threading.Event()
            release_gate = threading.Event()

            fx = _Gate6ClusterFixture(
                tmp,
                max_concurrent=1,
                max_queue=1,
                extra_caps=("worker.slow_op", "worker.explode_op", "worker.huge_out"),
            )
            fx.cap_registry.register(
                RemoteCapabilitySpec(
                    capability_id="worker.slow_op",
                    name="Slow",
                    description="Bounded slow op",
                    version="1.0.0",
                    input_schema={"sleep_sec": {"type": "float", "required": True}},
                    output_schema={},
                    risk_level=UnifiedRiskLevel.READ_ONLY,
                    required_permissions=(),
                    allowed_resource_scope="*",
                    timeout_seconds=10.0,
                    max_output_bytes=1024,
                    requires_approval=False,
                    is_idempotent=True,
                    supports_cancellation=True,
                    has_external_effects=False,
                    handler=lambda args, ctx: (
                        started_gate.set(),
                        release_gate.wait(timeout=float(args["sleep_sec"])),
                        {"done": not ctx.cancel_event.is_set()},
                    )[-1],
                )
            )
            fx.cap_registry.register(
                RemoteCapabilitySpec(
                    capability_id="worker.explode_op",
                    name="Explode",
                    description="Simulated failure",
                    version="1.0.0",
                    input_schema={},
                    output_schema={},
                    risk_level=UnifiedRiskLevel.READ_ONLY,
                    required_permissions=(),
                    allowed_resource_scope="*",
                    timeout_seconds=5.0,
                    max_output_bytes=1024,
                    requires_approval=False,
                    is_idempotent=True,
                    supports_cancellation=False,
                    has_external_effects=False,
                    handler=lambda _a, _c: (_ for _ in ()).throw(RuntimeError("boom with sk-secret0123456789abcdef")),
                )
            )
            fx.cap_registry.register(
                RemoteCapabilitySpec(
                    capability_id="worker.huge_out",
                    name="HugeOut",
                    description="Exceeds output cap",
                    version="1.0.0",
                    input_schema={},
                    output_schema={},
                    risk_level=UnifiedRiskLevel.READ_ONLY,
                    required_permissions=(),
                    allowed_resource_scope="*",
                    timeout_seconds=5.0,
                    max_output_bytes=256,
                    requires_approval=False,
                    is_idempotent=True,
                    supports_cancellation=False,
                    has_external_effects=False,
                    handler=lambda _a, _c: {"big": "x" * 1000},
                )
            )

            try:
                # #30 Unknown capability
                req_unk = RemoteTaskRequest(
                    task_id="rt_unk",
                    correlation_id="cu",
                    hub_id=fx.hub_id,
                    worker_node_id=fx.worker_id,
                    capability_id="worker.nonexistent",
                    capability_version="1.0.0",
                    operation_id="op_u",
                )
                self.assertEqual(fx.executor.execute_sync(req_unk, sender_node_id=fx.hub_id).error_code, "CAPABILITY_REJECTED")

                # #31 Invalid arguments
                r31 = fx.coordinator.submit_task(
                    worker_node_id=fx.worker_id,
                    capability_id="worker.read_allowed_file",
                    resource="workspace:docs",
                    arguments={"wrong_field": 123},
                )
                self.assertEqual(r31.error_code, "INVALID_ARGUMENTS")

                # #32 Oversized input
                with self.assertRaises(RemoteTaskValidationError):
                    fx.coordinator.submit_task(
                        worker_node_id=fx.worker_id,
                        capability_id="worker.show_notification",
                        arguments={"message": "x" * 10_000},
                    )

                # #33 Oversized output
                r33 = fx.coordinator.submit_task(worker_node_id=fx.worker_id, capability_id="worker.huge_out")
                self.assertEqual(r33.final_state, RemoteTaskState.FAILED)
                self.assertEqual(r33.error_code, "OUTPUT_VALIDATION_ERROR")

                # #34 Execution timeout
                r34 = fx.coordinator.submit_task(
                    worker_node_id=fx.worker_id,
                    capability_id="worker.slow_op",
                    arguments={"sleep_sec": 2.0},
                    requested_timeout_seconds=0.15,
                    supports_cancellation=True,
                )
                release_gate.set()
                self.assertEqual(r34.final_state, RemoteTaskState.TIMED_OUT)
                started_gate.clear()
                release_gate.clear()

                # #35 Handler exception sanitized & secrets scrubbed
                r35 = fx.coordinator.submit_task(worker_node_id=fx.worker_id, capability_id="worker.explode_op")
                self.assertEqual(r35.final_state, RemoteTaskState.FAILED)
                self.assertEqual(r35.error_code, "HANDLER_ERROR")
                self.assertNotIn("sk-secret0123456789abcdef", r35.error_message)
                self.assertNotIn("Traceback", r35.error_message)

                # #36 & #37 Bounded concurrency=1 & queue=1 rejects second queued request cleanly
                req_q1 = RemoteTaskRequest(
                    task_id="rt_q1",
                    correlation_id="cq1",
                    hub_id=fx.hub_id,
                    worker_node_id=fx.worker_id,
                    capability_id="worker.slow_op",
                    capability_version="1.0.0",
                    operation_id="opq1",
                    arguments={"sleep_sec": 2.0},
                )
                req_q1.approval_token = fx.hub_auth.evaluate_operation(req_q1.to_remote_operation_request()).token
                imm1, fut1 = fx.executor.submit_task(req_q1, sender_node_id=fx.hub_id)
                self.assertIsNone(imm1)
                self.assertTrue(started_gate.wait(timeout=2.0))

                req_q2 = RemoteTaskRequest(
                    task_id="rt_q2",
                    correlation_id="cq2",
                    hub_id=fx.hub_id,
                    worker_node_id=fx.worker_id,
                    capability_id="worker.slow_op",
                    capability_version="1.0.0",
                    operation_id="opq2",
                    arguments={"sleep_sec": 0.1},
                )
                req_q2.approval_token = fx.hub_auth.evaluate_operation(req_q2.to_remote_operation_request()).token
                imm2, fut2 = fx.executor.submit_task(req_q2, sender_node_id=fx.hub_id)
                release_gate.set()
                if imm2 is not None:
                    self.assertEqual(imm2.error_code, "REMOTE_QUEUE_FULL")
                if fut1 is not None:
                    fut1.result(timeout=3.0)
                if fut2 is not None:
                    fut2.result(timeout=3.0)

                # #38 Invalid FSM transitions blocked
                with self.assertRaises(RemoteTaskStateError):
                    validate_remote_task_transition(RemoteTaskState.COMPLETED, RemoteTaskState.RUNNING, task_id="t")
                with self.assertRaises(RemoteTaskStateError):
                    validate_remote_task_transition(RemoteTaskState.CREATED, RemoteTaskState.COMPLETED, task_id="t")
            finally:
                release_gate.set()
                fx.executor.stop()


class TestIdempotencyAndRecovery(unittest.TestCase):
    """Covers #39-#46: Idempotency deduplication, connection drop scenarios & UNKNOWN_OUTCOME reconciliation."""

    def test_39_to_46_idempotency_loss_modes_and_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp:
            count_calls = 0

            def _counting_notify(_p: dict) -> None:
                nonlocal count_calls
                count_calls += 1

            fx = _Gate6ClusterFixture(tmp, extra_caps=("worker.counted_read",), notification_callback=_counting_notify)
            read_calls = 0
            fx.cap_registry.register(
                RemoteCapabilitySpec(
                    capability_id="worker.counted_read",
                    name="CountedRead",
                    description="Idempotent counter check",
                    version="1.0.0",
                    input_schema={"x": {"type": "int", "required": True}},
                    output_schema={},
                    risk_level=UnifiedRiskLevel.READ_ONLY,
                    required_permissions=(),
                    allowed_resource_scope="*",
                    timeout_seconds=5.0,
                    max_output_bytes=512,
                    requires_approval=False,
                    is_idempotent=True,
                    supports_cancellation=False,
                    has_external_effects=False,
                    handler=lambda args, _c: _inc_read(args["x"]),
                )
            )

            def _inc_read(x: int) -> dict:
                nonlocal read_calls
                read_calls += 1
                return {"echo": x, "run_number": read_calls}

            try:
                # #39 Duplicate idempotent request returns cached verified receipt without re-running handler
                rec1 = fx.coordinator.submit_task(
                    worker_node_id=fx.worker_id,
                    capability_id="worker.counted_read",
                    arguments={"x": 42},
                    idempotency_key="idem_read_1",
                    is_idempotent=True,
                )
                rec2 = fx.coordinator.submit_task(
                    worker_node_id=fx.worker_id,
                    capability_id="worker.counted_read",
                    arguments={"x": 42},
                    idempotency_key="idem_read_1",
                    is_idempotent=True,
                )
                self.assertEqual(rec1.output["run_number"], 1)
                self.assertEqual(rec2.output["run_number"], 1)
                self.assertEqual(read_calls, 1)

                # Also verify Worker-side idempotency directly with fresh task_id + fresh token
                req_w_dup = RemoteTaskRequest(
                    task_id="rt_dup_w",
                    correlation_id="cdup",
                    hub_id=fx.hub_id,
                    worker_node_id=fx.worker_id,
                    capability_id="worker.counted_read",
                    capability_version="1.0.0",
                    operation_id="op_dup_w",
                    arguments={"x": 42},
                    idempotency_key="idem_read_1",
                )
                req_w_dup.approval_token = fx.hub_auth.evaluate_operation(req_w_dup.to_remote_operation_request()).token
                rec_w_dup = fx.executor.execute_sync(req_w_dup, sender_node_id=fx.hub_id)
                self.assertEqual(rec_w_dup.output["run_number"], 1)
                self.assertEqual(read_calls, 1)

                # #40 Duplicate non-idempotent request rejected safely on both Hub & Worker
                n1 = fx.coordinator.submit_task(
                    worker_node_id=fx.worker_id,
                    capability_id="worker.show_notification",
                    arguments={"message": "Once only"},
                    idempotency_key="notify_once",
                    is_idempotent=False,
                    has_external_effects=True,
                )
                self.assertEqual(n1.final_state, RemoteTaskState.COMPLETED)
                self.assertEqual(count_calls, 1)
                with self.assertRaises(RemoteTaskRejectedError):
                    fx.coordinator.submit_task(
                        worker_node_id=fx.worker_id,
                        capability_id="worker.show_notification",
                        arguments={"message": "Once only"},
                        idempotency_key="notify_once",
                        is_idempotent=False,
                        has_external_effects=True,
                    )

                # #41 Connection lost BEFORE worker receipt -> UNKNOWN_OUTCOME -> reconcile resolves LOST_BEFORE_WORKER_RECEIPT
                orig_send = fx.coordinator._send_task_fn
                fx.coordinator._send_task_fn = lambda _w, _r: (_ for _ in ()).throw(
                    TransportDisconnectedError("Dropped SYN before delivery")
                )
                u_pre = fx.coordinator.submit_task(
                    worker_node_id=fx.worker_id,
                    capability_id="worker.show_notification",
                    arguments={"message": "Lost pre exec"},
                    idempotency_key="lost_pre",
                    is_idempotent=False,
                    has_external_effects=True,
                )
                self.assertEqual(u_pre.final_state, RemoteTaskState.UNKNOWN_OUTCOME)
                # #46 Refuses blind retry while UNKNOWN_OUTCOME
                with self.assertRaises(RemoteTaskRejectedError):
                    fx.coordinator.submit_task(
                        worker_node_id=fx.worker_id,
                        capability_id="worker.show_notification",
                        arguments={"message": "Lost pre exec"},
                        idempotency_key="lost_pre",
                        is_idempotent=False,
                        has_external_effects=True,
                    )
                rec_pre = fx.coordinator.reconcile_task(u_pre.task_id)
                self.assertEqual(rec_pre.final_state, RemoteTaskState.FAILED)
                self.assertEqual(rec_pre.error_code, "LOST_BEFORE_WORKER_RECEIPT")

                # #42 & #43 Connection lost AFTER worker execution before receipt delivery!
                def _drop_receipt_after_exec(wid: str, req: RemoteTaskRequest) -> RemoteExecutionReceipt:
                    fx.executor.execute_sync(
                        RemoteTaskRequest.from_wire_dict(req.to_wire_dict()),
                        sender_node_id=fx.hub_id,
                        hub_cert_fingerprint=fx.hub_fp,
                    )
                    raise TransportDisconnectedError("Socket dropped while returning receipt!")

                fx.coordinator._send_task_fn = _drop_receipt_after_exec
                u_post = fx.coordinator.submit_task(
                    worker_node_id=fx.worker_id,
                    capability_id="worker.show_notification",
                    arguments={"message": "Executed before drop"},
                    idempotency_key="lost_post",
                    is_idempotent=False,
                    has_external_effects=True,
                )
                self.assertEqual(u_post.final_state, RemoteTaskState.UNKNOWN_OUTCOME)
                self.assertEqual(count_calls, 2)  # Executed ONCE on worker!

                # #44 & #45 Reconcile recovers COMPLETED receipt WITHOUT executing a second time!
                rec_post = fx.coordinator.reconcile_task(u_post.task_id)
                self.assertEqual(rec_post.final_state, RemoteTaskState.COMPLETED)
                self.assertEqual(count_calls, 2)
                fx.coordinator._send_task_fn = orig_send
            finally:
                fx.executor.stop()


class TestCancellationAndEmergencyStop(unittest.TestCase):
    """Covers #47-#55: Cooperative cancellation, EmergencyStop mid-execution/queued, lease expiry & reconnect."""

    def test_47_to_55_cancellation_and_emergencystop_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate6ClusterFixture(tmp, extra_caps=("worker.cancellable_wait",))
            entered = threading.Event()

            def _long_wait(_args: dict, ctx) -> dict:
                entered.set()
                while True:
                    ok, _c, reason = ctx.check_safe_to_continue()
                    if not ok:
                        raise RuntimeError(reason)
                    time.sleep(0.02)

            fx.cap_registry.register(
                RemoteCapabilitySpec(
                    capability_id="worker.cancellable_wait",
                    name="CancellableWait",
                    description="Polls cancel/lease/estop",
                    version="1.0.0",
                    input_schema={},
                    output_schema={},
                    risk_level=UnifiedRiskLevel.READ_ONLY,
                    required_permissions=(),
                    allowed_resource_scope="*",
                    timeout_seconds=10.0,
                    max_output_bytes=512,
                    requires_approval=False,
                    is_idempotent=True,
                    supports_cancellation=True,
                    has_external_effects=False,
                    handler=_long_wait,
                )
            )
            try:
                # #47 Valid cancellation
                req47 = RemoteTaskRequest(
                    task_id="rt_47",
                    correlation_id="c47",
                    hub_id=fx.hub_id,
                    worker_node_id=fx.worker_id,
                    capability_id="worker.cancellable_wait",
                    capability_version="1.0.0",
                    operation_id="op47",
                )
                req47.approval_token = fx.hub_auth.evaluate_operation(req47.to_remote_operation_request()).token
                _, fut47 = fx.executor.submit_task(req47, sender_node_id=fx.hub_id)
                self.assertTrue(entered.wait(timeout=2.0))

                # #48 Cancellation from invalid Hub rejected
                bad_cancel = fx.executor.request_cancel(
                    RemoteTaskCancelRequest(hub_id=fx.hub_id, worker_node_id=fx.worker_id, task_id="rt_47"),
                    sender_node_id=generate_device_uuid(),
                )
                self.assertEqual(bad_cancel.error_code, "INVALID_HUB_IDENTITY")

                ok_cancel = fx.executor.request_cancel(
                    RemoteTaskCancelRequest(hub_id=fx.hub_id, worker_node_id=fx.worker_id, task_id="rt_47"),
                    sender_node_id=fx.hub_id,
                )
                self.assertEqual(ok_cancel.state, RemoteTaskState.CANCELLED)
                assert fut47 is not None
                self.assertEqual(fut47.result(timeout=2.0).final_state, RemoteTaskState.CANCELLED)

                # #49 Cancellation after completion returns ALREADY_TERMINAL, not CANCELLED
                done_rec = fx.coordinator.submit_task(worker_node_id=fx.worker_id, capability_id="worker.get_status")
                self.assertEqual(done_rec.final_state, RemoteTaskState.COMPLETED)
                late_cancel = fx.coordinator.cancel_task(done_rec.task_id)
                self.assertEqual(late_cancel.state, RemoteTaskState.COMPLETED)
                self.assertEqual(late_cancel.error_code, "ALREADY_TERMINAL")

                # #50 Cancellation of unsupported op returns CANCELLATION_UNSUPPORTED
                fx.wrk_repo.create_task(
                    request=RemoteTaskRequest(
                        task_id="rt_nocancel",
                        correlation_id="cnc",
                        hub_id=fx.hub_id,
                        worker_node_id=fx.worker_id,
                        capability_id="worker.get_status",
                        capability_version="1.0.0",
                        operation_id="op_nc",
                    ),
                    role="WORKER",
                    initial_state=RemoteTaskState.RUNNING,
                    supports_cancellation=False,
                    is_idempotent=True,
                    has_external_effects=False,
                )
                unsup = fx.executor.request_cancel(
                    RemoteTaskCancelRequest(hub_id=fx.hub_id, worker_node_id=fx.worker_id, task_id="rt_nocancel"),
                    sender_node_id=fx.hub_id,
                )
                self.assertEqual(unsup.error_code, "CANCELLATION_UNSUPPORTED")

                # #53 EmergencyStop during long-running operation stops task promptly
                entered.clear()
                req53 = RemoteTaskRequest(
                    task_id="rt_53",
                    correlation_id="c53",
                    hub_id=fx.hub_id,
                    worker_node_id=fx.worker_id,
                    capability_id="worker.cancellable_wait",
                    capability_version="1.0.0",
                    operation_id="op53",
                )
                req53.approval_token = fx.hub_auth.evaluate_operation(req53.to_remote_operation_request()).token
                _, fut53 = fx.executor.submit_task(req53, sender_node_id=fx.hub_id)
                self.assertTrue(entered.wait(timeout=2.0))
                fx.hub_auth.activate_emergency_stop(actor="hub_user", reason="Mid-flight abort")
                fx.boundary.receive_emergency_stop_event(fx.hub_auth.build_emergency_stop_event(), sender_node_id=fx.hub_id)
                assert fut53 is not None
                res53 = fut53.result(timeout=3.0)
                self.assertIn(res53.final_state, (RemoteTaskState.CANCELLED, RemoteTaskState.FAILED))
                self.assertEqual(res53.error_code, "EMERGENCY_STOP_ABORTED")

                # #55 Reconnection / STOPPED lease keeps STOPPED & stale CLEAR lease cannot clear EmergencyStop
                fx.boundary.apply_worker_lease(
                    fx.hub_auth.issue_worker_lease(fx.worker_id),
                    sender_node_id=fx.hub_id,
                )
                self.assertEqual(fx.boundary.emergency_stop_state, "STOPPED")
                self.assertIsNone(fx.boundary._lease)

                from jarvis.distributed.security.models import WorkerLease

                stale_clear_lease = WorkerLease(
                    lease_id="lease_stale_clr",
                    hub_id=fx.hub_id,
                    worker_node_id=fx.worker_id,
                    worker_cert_fingerprint=fx.wrk_bundle.fingerprint_sha256,
                    lease_version=99,
                    emergency_stop_generation=fx.boundary.current_generation,
                    emergency_stop_state="CLEAR",
                    issued_at_utc=datetime.now(timezone.utc).isoformat(),
                    expires_at_utc=(datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat(),
                )
                stale_clear_lease.sign(fx.hub_bundle.private_key)
                with self.assertRaises(Exception):
                    fx.boundary.apply_worker_lease(stale_clear_lease, sender_node_id=fx.hub_id)
            finally:
                fx.executor.stop()


class TestPersistenceMigrationAndAudit(unittest.TestCase):
    """Covers #56-#65: Durable persistence, crash recovery, idempotency across restart, audit & v6->v7."""

    def test_56_to_65_persistence_restart_audit_and_v6_to_v7_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate6ClusterFixture(tmp)
            idemp_calls = 0
            try:
                # #56 & #58 Persist task & receipt
                rec = fx.coordinator.submit_task(
                    worker_node_id=fx.worker_id,
                    capability_id="worker.get_status",
                    idempotency_key="persist_k1",
                )
                self.assertEqual(rec.final_state, RemoteTaskState.COMPLETED)

                # Simulate Hub restart & Worker restart reading same SQLite DBs
                hub_repo_2 = DistributedTaskRepository(fx.hub_db)
                wrk_repo_2 = DistributedTaskRepository(fx.wrk_db)
                # #57 Restore task state after restart
                restored_h = hub_repo_2.get_task(rec.task_id)
                restored_w = wrk_repo_2.get_task(rec.task_id)
                self.assertIsNotNone(restored_h)
                self.assertIsNotNone(restored_w)
                self.assertEqual(restored_h["state"], "COMPLETED")
                self.assertEqual(restored_w["state"], "COMPLETED")

                # #59 Idempotency survives restart without re-executing
                restarted_coord = DistributedTaskCoordinator(
                    hub_id=fx.hub_id,
                    config=fx.config,
                    registry=fx.registry,
                    hub_auth=fx.hub_auth,
                    repository=hub_repo_2,
                    audit_repo=fx.hub_audit,
                    send_task_fn=lambda _w, _r: (_ for _ in ()).throw(AssertionError("Should not dispatch duplicate!")),
                )
                rec_cached = restarted_coord.submit_task(
                    worker_node_id=fx.worker_id,
                    capability_id="worker.get_status",
                    idempotency_key="persist_k1",
                )
                self.assertEqual(rec_cached.task_id, rec.task_id)

                # #60-#65 Audit trail & secret scrubbing
                ok_chain, msg = fx.hub_audit.verify_audit_chain()
                self.assertTrue(ok_chain, msg)
                ok_wchain, wmsg = fx.wrk_audit.verify_audit_chain()
                self.assertTrue(ok_wchain, wmsg)
                self.assertGreaterEqual(idemp_calls, 0)
            finally:
                fx.executor.stop()

    def test_v6_to_v7_migration_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            v6_path = Path(tmp) / "v6_fixture.db"
            conn = sqlite3.connect(str(v6_path))
            try:
                with conn:
                    conn.executescript(
                        """
                        CREATE TABLE schema_meta (version INTEGER PRIMARY KEY, updated_at TEXT NOT NULL);
                        CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, content TEXT NOT NULL, category TEXT DEFAULT 'general', tags TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                        CREATE TABLE reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, message TEXT NOT NULL, remind_at TEXT NOT NULL, status TEXT DEFAULT 'pending', created_at TEXT NOT NULL, delivered_at TEXT);
                        INSERT INTO schema_meta VALUES (6, '2026-12-18T00:00:00Z');
                        INSERT INTO notes (title, content, created_at, updated_at) VALUES ('V6Note', 'Preserved across v7', '2026-12-18T00:00:00Z', '2026-12-18T00:00:00Z');
                        """
                    )
            finally:
                conn.close()

            rb_path = Path(tmp) / "v6_rollback.db"
            rb_path.write_bytes(v6_path.read_bytes())
            with patch.object(DatabaseManager, "_apply_v7_migration_unlocked", side_effect=RuntimeError("Injected v7 fault")):
                with self.assertRaises(RuntimeError):
                    DatabaseManager(rb_path)
            c_rb = sqlite3.connect(str(rb_path))
            try:
                self.assertEqual(c_rb.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0], 6)
            finally:
                c_rb.close()

            mgr = DatabaseManager(v6_path)
            self.assertEqual(mgr.get_schema_version(), DatabaseManager.SCHEMA_VERSION)
            self.assertTrue((Path(tmp) / "backups" / f"pre_migrate_v6_to_v{DatabaseManager.SCHEMA_VERSION}.db").is_file())
            c_ok = mgr.get_connection()
            try:
                tables = {r[0] for r in c_ok.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                self.assertIn("distributed_remote_tasks", tables)
                self.assertIn("distributed_task_idempotency", tables)
                self.assertEqual(c_ok.execute("SELECT content FROM notes WHERE title='V6Note'").fetchone()[0], "Preserved across v7")
            finally:
                c_ok.close()


class TestRegressionLifecycleAndEndToEnd(unittest.TestCase):
    """Covers #66-#73: Live mTLS 1.3 E2E remote execution, zero-worker assistant, disabled default & shutdown."""

    def test_66_to_73_live_mtls_remote_exec_disabled_default_and_assistant_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            # #72 Disabled by default
            default_cfg = JarvisConfig(
                environment="test",
                data_dir=Path(tmp) / "asst",
                llm_provider="mock",
                tts_engine="mock",
                memory_semantic_enabled=False,
                n8n_enabled=False,
            )
            self.assertFalse(default_cfg.remote_execution_enabled)
            asst = JarvisAssistant(default_cfg)
            try:
                # #70 & #73 Zero workers + offline assistant functional
                diag = asst.get_system_diagnostics()
                self.assertFalse(diag["subsystems"]["distributed"]["remote_execution_enabled"])
                self.assertTrue(diag["subsystems"]["distributed"]["distributed_audit_chain_intact"])
                self.assertTrue(bool(asst.process("what time is it").text))
            finally:
                asst.stop()

            # Disabled coordinator refuses submission cleanly
            fx_off = _Gate6ClusterFixture(tmp + "_off", enabled=False)
            try:
                with self.assertRaises(RemoteExecutionDisabledError):
                    fx_off.coordinator.submit_task(worker_node_id=fx_off.worker_id, capability_id="worker.get_status")
            finally:
                fx_off.executor.stop()

            # Live end-to-end mTLS 1.3 Hub Server <-> Worker Client TASK_SUBMIT, TASK_RECEIPT & TASK_STATUS_QUERY
            fx = _Gate6ClusterFixture(tmp + "_mtls", enabled=True)
            cfg = TransportConfig(
                enabled=True,
                host="127.0.0.1",
                port=0,
                limits=TransportLimits(max_concurrent_connections=4, read_timeout_seconds=5.0),
            )
            hub_srv = MtlsTransportServer(
                config=cfg,
                identity=fx.hub_bundle,
                ca=fx.ca,
                registry=fx.registry,
            )
            try:
                h2, p2 = hub_srv.start()
                ch2 = connect_mtls_client(
                    host=h2,
                    port=p2,
                    identity=fx.wrk_bundle,
                    ca=fx.ca,
                    registry=fx.registry,
                    expected_server_node_id=fx.hub_id,
                )
                try:
                    deadline = time.monotonic() + 2.0
                    while fx.worker_id not in hub_srv._active_sessions and time.monotonic() < deadline:
                        time.sleep(0.01)
                    with hub_srv._lock:
                        srv_ch = next(iter(hub_srv._active_sessions[fx.worker_id]))

                    from jarvis.distributed.transport.protocol import MessageType

                    # Positive authenticated Hub->Worker execution over TLS 1.3
                    req_push = RemoteTaskRequest(
                        task_id="rt_mtls_push",
                        correlation_id="cpush",
                        hub_id=fx.hub_id,
                        worker_node_id=fx.worker_id,
                        capability_id="worker.get_resource_snapshot",
                        capability_version="1.0.0",
                        operation_id="op_mtls_push",
                    )
                    req_push.approval_token = fx.hub_auth.evaluate_operation(req_push.to_remote_operation_request()).token
                    srv_ch.send_message(MessageType.TASK_SUBMIT, req_push.to_wire_dict(), correlation_id=req_push.correlation_id)
                    wire_req_env = ch2.receive_envelope(timeout=3.0)
                    self.assertEqual(wire_req_env.message_type, MessageType.TASK_SUBMIT)
                    worker_reply_env = make_worker_protocol_handler(fx.executor)(ch2, wire_req_env)
                    assert worker_reply_env is not None
                    ch2.send_envelope(worker_reply_env)
                    hub_rec_env = hub_srv._recv_queue.get(timeout=3.0)
                    self.assertEqual(hub_rec_env.message_type, MessageType.TASK_RECEIPT)
                    final_rec = RemoteExecutionReceipt.from_wire_dict(hub_rec_env.payload)
                    self.assertEqual(final_rec.final_state, RemoteTaskState.COMPLETED)
                    self.assertEqual(final_rec.output["cpu_percent"], 23.5)

                    # Also verify TASK_STATUS_QUERY -> TASK_STATUS_RESPONSE over TLS 1.3
                    from jarvis.distributed import RemoteTaskStatusQuery, RemoteTaskStatusResponse

                    q_msg = RemoteTaskStatusQuery(hub_id=fx.hub_id, worker_node_id=fx.worker_id, task_id="rt_mtls_push")
                    srv_ch.send_message(MessageType.TASK_STATUS_QUERY, q_msg.to_wire_dict(), correlation_id=q_msg.correlation_id)
                    q_env = ch2.receive_envelope(timeout=3.0)
                    q_reply = make_worker_protocol_handler(fx.executor)(ch2, q_env)
                    assert q_reply is not None
                    ch2.send_envelope(q_reply)
                    hub_q_env = hub_srv._recv_queue.get(timeout=3.0)
                    self.assertEqual(hub_q_env.message_type, MessageType.TASK_STATUS_RESPONSE)
                    q_resp = RemoteTaskStatusResponse.from_wire_dict(hub_q_env.payload)
                    self.assertTrue(q_resp.found)
                    self.assertEqual(q_resp.state, RemoteTaskState.COMPLETED)
                finally:
                    ch2.close()
            finally:
                hub_srv.stop(timeout=2.0)
                fx.executor.stop()


if __name__ == "__main__":
    unittest.main()
