"""Phase T15 Gate 5 tests: Distributed Authorization, Bound Tokens, Worker SecurityGate, EmergencyStop, Audit & SQLite v5 -> v6."""

from __future__ import annotations

import concurrent.futures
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
from jarvis.core.lifecycle import collect_system_diagnostics
from jarvis.distributed import (
    ApprovalTokenSecurityError,
    DeviceCapability,
    DeviceRegistry,
    DeviceTrustState,
    DistributedApprovalToken,
    DistributedAuditRepository,
    EmergencyStopAck,
    EmergencyStopEvent,
    EmergencyStopStateError,
    HubDistributedAuthorizationService,
    LocalCertificateAuthority,
    MessageType,
    MtlsTransportServer,
    NodeRole,
    ProtocolEnvelope,
    RemoteOperationRequest,
    TransportConfig,
    TransportLimits,
    WorkerLease,
    WorkerLeaseError,
    WorkerSecurityBoundary,
    connect_mtls_client,
    create_device_identity,
    generate_device_uuid,
)
from jarvis.integrations.credential_store import CredentialBackend, DistributedCredentialStore
from jarvis.memory.database import DatabaseManager
from jarvis.security.authorization_service import CentralAuthorizationService
from jarvis.security.models import SecurityDecisionType, UnifiedRiskLevel
from jarvis.voice.speech_synthesis import SpeechSynthesizer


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


class _Gate5ClusterFixture:
    """Offline isolated Hub + Worker fixture backed by T11 + Gate 2 + Gate 3 + Gate 5."""

    def __init__(self, tmpdir: str) -> None:
        self.root = Path(tmpdir)
        self.db_path = self.root / "jarvis.db"
        self.db = DatabaseManager(self.db_path)
        self.emergency_stop = EmergencyStop(isolated=True)
        self.auth = CentralAuthorizationService(db=self.db, emergency_stop=self.emergency_stop)
        self.registry = DeviceRegistry(
            db=self.db,
            audit_repo=self.auth.repository,
            authorization_service=self.auth,
        )
        self.vault = _MockVaultBackend()
        self.creds = DistributedCredentialStore(backend=self.vault)

        hub_dev = create_device_identity(
            display_name="Primary-Hub",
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
        self.hub_public_key = self.hub_bundle.certificate.public_key()
        self.hub_cert_fp = self.hub_bundle.fingerprint_sha256

        self.audit = DistributedAuditRepository(self.db, t11_repo=self.auth.repository)
        self.hub_auth = HubDistributedAuthorizationService(
            hub_id=self.hub_id,
            registry=self.registry,
            ca=self.ca,
            authorization_service=self.auth,
            audit_repo=self.audit,
        )

    def add_worker(
        self,
        name: str = "Worker-A",
        *,
        trust: bool = True,
        issue_cert: bool = True,
        capabilities: tuple[DeviceCapability, ...] = (
            DeviceCapability(name="system.vitals", risk_tier="READ_ONLY", description="Read local CPU/RAM"),
            DeviceCapability(name="app.launch", risk_tier="HIGH", description="Launch allowlisted desktop app"),
            DeviceCapability(name="file.read", risk_tier="LOW", description="Read workspace summary"),
        ),
        allowed_resource_prefixes: tuple[str, ...] = ("workspace:", "app:", "*"),
    ):
        dev = create_device_identity(
            display_name=name,
            role=NodeRole.WORKER,
            capabilities=list(capabilities),
            initial_trust_state=DeviceTrustState.PAIRING_PENDING if trust else DeviceTrustState.UNTRUSTED,
        )
        self.registry.register_device(dev)
        if trust:
            self.registry.update_trust_status(
                dev.node_id,
                DeviceTrustState.TRUSTED,
                approved_by_workflow=True,
                approval_ref=f"approve_{name}",
            )
        bundle = None
        fp = ""
        if issue_cert and trust:
            self.ca.issue_device_certificate(dev.node_id)
            bundle = self.ca.load_in_memory_identity_bundle(dev.node_id)
            fp = bundle.fingerprint_sha256

        gate = SecurityGate(
            require_confirmation=False,
            allowed_apps={"notepad.exe", "calc.exe"},
        )
        boundary = WorkerSecurityBoundary(
            worker_node_id=dev.node_id,
            worker_cert_fingerprint=fp or ("a" * 64),
            hub_id=self.hub_id,
            hub_public_key=self.hub_public_key,
            hub_cert_fingerprint=self.hub_cert_fp,
            security_gate=gate,
            allowed_capabilities=[c.name for c in capabilities],
            allowed_resource_prefixes=allowed_resource_prefixes,
        )
        return dev, bundle, boundary

    def sync_worker_lease(self, worker_id: str, boundary: WorkerSecurityBoundary, *, ttl_seconds: float = 60.0):
        lease = self.hub_auth.issue_worker_lease(worker_id, ttl_seconds=ttl_seconds)
        boundary.apply_worker_lease(lease, sender_node_id=self.hub_id)
        return lease

    def issue_t11_token_for(self, req: RemoteOperationRequest, risk: UnifiedRiskLevel = UnifiedRiskLevel.HIGH) -> str:
        tok = self.auth.issue_approval(
            session_id=req.session_id,
            subject_id=req.requested_by,
            action=req.capability,
            tool_id=req.capability,
            integration_id=f"distributed:{req.worker_node_id}",
            resource=req.resource,
            arguments=req.arguments,
            risk_level=risk,
            task_id=req.operation_id,
        )
        return tok.token_id


class TestHubDistributedAuthorization(unittest.TestCase):
    """Covers #1-#10 and #57: Hub T11 policy integration, capability/risk checks, AI & voice guards."""

    def test_01_read_only_allowed_without_extra_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate5ClusterFixture(tmp)
            wrk, _, boundary = fx.add_worker("Wrk-ReadOnly")
            fx.sync_worker_lease(wrk.node_id, boundary)

            req = RemoteOperationRequest(
                operation_id="op_ro_01",
                operation_type="vitals_query",
                worker_node_id=wrk.node_id,
                capability="system.vitals",
                resource="*",
                arguments={"metric": "cpu"},
            )
            res = fx.hub_auth.evaluate_operation(req)
            self.assertTrue(res.allowed, res.reason)
            self.assertEqual(res.decision, SecurityDecisionType.ALLOW)
            self.assertEqual(res.risk_level, UnifiedRiskLevel.READ_ONLY)
            self.assertIsNotNone(res.token)
            assert res.token is not None
            ok, code, _ = boundary.authorize_incoming_operation(req, res.token, sender_node_id=fx.hub_id)
            self.assertTrue(ok, code)

    def test_02_high_risk_requires_explicit_hub_owner_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate5ClusterFixture(tmp)
            wrk, _, _ = fx.add_worker("Wrk-App")
            req = RemoteOperationRequest(
                operation_id="op_high_01",
                operation_type="launch_app",
                worker_node_id=wrk.node_id,
                capability="app.launch",
                resource="app:notepad.exe",
                arguments={"app": "notepad.exe"},
            )
            # Without confirmation -> REQUIRE_APPROVAL, no token
            res1 = fx.hub_auth.evaluate_operation(req)
            self.assertFalse(res1.allowed)
            self.assertEqual(res1.decision, SecurityDecisionType.REQUIRE_APPROVAL)
            self.assertTrue(res1.requires_approval)
            self.assertIsNone(res1.token)

            # With explicit confirmation & matching T11 approval token -> ALLOW
            t11_tok = fx.issue_t11_token_for(req, UnifiedRiskLevel.HIGH)
            res2 = fx.hub_auth.evaluate_operation(
                req,
                interactive_confirmed=True,
                t11_approval_token=t11_tok,
            )
            self.assertTrue(res2.allowed, res2.reason)
            self.assertIsNotNone(res2.token)

    def test_03_04_untrusted_and_revoked_devices_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate5ClusterFixture(tmp)
            untrusted, _, _ = fx.add_worker("Wrk-Untrusted", trust=False, issue_cert=False)
            trusted, _, _ = fx.add_worker("Wrk-WillRevoke", trust=True, issue_cert=True)

            req_u = RemoteOperationRequest(
                operation_id="op_untrusted",
                operation_type="vitals_query",
                worker_node_id=untrusted.node_id,
                capability="system.vitals",
            )
            res_u = fx.hub_auth.evaluate_operation(req_u)
            self.assertFalse(res_u.allowed)
            self.assertEqual(res_u.reason_code, "WORKER_UNTRUSTED_OR_REVOKED")

            fx.registry.revoke_device(trusted.node_id, actor="hub_user", reason="Lost laptop")
            req_r = RemoteOperationRequest(
                operation_id="op_revoked",
                operation_type="vitals_query",
                worker_node_id=trusted.node_id,
                capability="system.vitals",
            )
            res_r = fx.hub_auth.evaluate_operation(req_r)
            self.assertFalse(res_r.allowed)
            self.assertEqual(res_r.reason_code, "WORKER_UNTRUSTED_OR_REVOKED")

    def test_05_06_insufficient_and_forbidden_capabilities_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate5ClusterFixture(tmp)
            wrk, _, _ = fx.add_worker(
                "Wrk-Limited",
                capabilities=(DeviceCapability(name="system.vitals", risk_tier="READ_ONLY", description="Vitals"),),
            )

            # Undeclared capability
            req_ins = RemoteOperationRequest(
                operation_id="op_insuff",
                operation_type="launch_app",
                worker_node_id=wrk.node_id,
                capability="app.launch",
            )
            res_ins = fx.hub_auth.evaluate_operation(req_ins)
            self.assertFalse(res_ins.allowed)
            self.assertEqual(res_ins.reason_code, "INSUFFICIENT_CAPABILITY")

            # Permanently forbidden remote shell / powershell capabilities
            for bad_cap in ("remote_shell", "powershell", "pwsh", "arbitrary_exec"):
                req_bad = RemoteOperationRequest(
                    operation_id=f"op_{bad_cap}",
                    operation_type="bad",
                    worker_node_id=wrk.node_id,
                    capability=bad_cap,
                )
                res_bad = fx.hub_auth.evaluate_operation(req_bad)
                self.assertFalse(res_bad.allowed)
                self.assertEqual(res_bad.reason_code, "FORBIDDEN_CAPABILITY")

    def test_07_08_09_prompt_injection_ai_and_voice_only_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate5ClusterFixture(tmp)
            wrk, _, _ = fx.add_worker("Wrk-Sec")

            # #7 & #9 Prompt injection / AI output trying to launch app or forge LOW risk cannot auto-approve
            req_ai = RemoteOperationRequest(
                operation_id="op_ai_inject",
                operation_type="launch_app",
                worker_node_id=wrk.node_id,
                capability="app.launch",
                resource="app:notepad.exe",
                arguments={"app": "notepad.exe"},
                declared_risk=UnifiedRiskLevel.READ_ONLY,  # #57 spoofed risk downgrade attempt!
                requested_by="ollama_model",
                requested_by_ai=True,
                is_voice=False,
            )
            res_ai = fx.hub_auth.evaluate_operation(req_ai, interactive_confirmed=False)
            self.assertFalse(res_ai.allowed)
            self.assertEqual(res_ai.decision, SecurityDecisionType.REQUIRE_APPROVAL)
            self.assertEqual(res_ai.risk_level, UnifiedRiskLevel.HIGH)  # #57 authoritative cap tier enforced

            # #8 Voice-only high-risk authorization denied even if interactive_confirmed=True
            req_voice = RemoteOperationRequest(
                operation_id="op_voice_high",
                operation_type="launch_app",
                worker_node_id=wrk.node_id,
                capability="app.launch",
                resource="app:notepad.exe",
                arguments={"app": "notepad.exe"},
                requested_by="voice_user",
                requested_by_ai=False,
                is_voice=True,
            )
            t11_tok = fx.issue_t11_token_for(req_voice, UnifiedRiskLevel.HIGH)
            res_voice = fx.hub_auth.evaluate_operation(
                req_voice,
                interactive_confirmed=True,
                t11_approval_token=t11_tok,
            )
            self.assertFalse(res_voice.allowed)
            self.assertEqual(res_voice.decision, SecurityDecisionType.REQUIRE_APPROVAL)

    def test_10_missing_or_disabled_t11_service_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate5ClusterFixture(tmp)
            wrk, _, _ = fx.add_worker("Wrk-FailClosed")
            hub_no_auth = HubDistributedAuthorizationService(
                hub_id=fx.hub_id,
                registry=fx.registry,
                ca=fx.ca,
                authorization_service=None,
                audit_repo=fx.audit,
            )
            req = RemoteOperationRequest(
                operation_id="op_no_t11",
                operation_type="vitals_query",
                worker_node_id=wrk.node_id,
                capability="system.vitals",
            )
            res = hub_no_auth.evaluate_operation(req)
            self.assertFalse(res.allowed)
            self.assertEqual(res.reason_code, "AUTH_SERVICE_UNAVAILABLE")


class TestBoundApprovalTokensAndWorkerEnforcement(unittest.TestCase):
    """Covers #11-#30: node-bound tokens, tampering/replay/restart durability & WorkerSecurityBoundary."""

    def test_11_to_16_token_binding_and_tampering_rejections(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate5ClusterFixture(tmp)
            wrk_a, _, bound_a = fx.add_worker("Wrk-A")
            wrk_b, _, bound_b = fx.add_worker("Wrk-B")
            fx.sync_worker_lease(wrk_a.node_id, bound_a)
            fx.sync_worker_lease(wrk_b.node_id, bound_b)

            req_a = RemoteOperationRequest(
                operation_id="op_bind_01",
                operation_type="read_doc",
                worker_node_id=wrk_a.node_id,
                capability="file.read",
                resource="workspace:notes/todo.md",
                arguments={"path": "notes/todo.md", "limit": 50},
            )
            res = fx.hub_auth.evaluate_operation(req_a)
            self.assertTrue(res.allowed, res.reason)
            tok = res.token
            assert tok is not None

            # #11 Worker A token sent to Worker B
            ok_b, code_b, _ = bound_b.authorize_incoming_operation(req_a, tok, sender_node_id=fx.hub_id)
            self.assertFalse(ok_b)
            self.assertEqual(code_b, "RECIPIENT_MISMATCH")

            req_as_b = RemoteOperationRequest(
                operation_id="op_bind_01",
                operation_type="read_doc",
                worker_node_id=wrk_b.node_id,
                capability="file.read",
                resource="workspace:notes/todo.md",
                arguments={"path": "notes/todo.md", "limit": 50},
            )
            ok_b2, code_b2, _ = bound_b.authorize_incoming_operation(req_as_b, tok, sender_node_id=fx.hub_id)
            self.assertFalse(ok_b2)
            self.assertEqual(code_b2, "TOKEN_WORKER_MISMATCH")

            # #12 Wrong cert fingerprint bound on worker vs token
            bound_wrong_fp = WorkerSecurityBoundary(
                worker_node_id=wrk_a.node_id,
                worker_cert_fingerprint="f" * 64,
                hub_id=fx.hub_id,
                hub_public_key=fx.hub_public_key,
                hub_cert_fingerprint=fx.hub_cert_fp,
                security_gate=bound_a.security_gate,
                allowed_capabilities=("file.read",),
                allowed_resource_prefixes=("workspace:",),
            )
            fx.sync_worker_lease(wrk_a.node_id, bound_a)
            bound_wrong_fp._emergency_stop_state = "CLEAR"
            bound_wrong_fp._lease = bound_a._lease
            ok_fp, code_fp, _ = bound_wrong_fp.authorize_incoming_operation(req_a, tok, sender_node_id=fx.hub_id)
            self.assertFalse(ok_fp)
            self.assertEqual(code_fp, "TOKEN_WORKER_MISMATCH")

            # #13 Different operation_id
            req_diff_op = RemoteOperationRequest(
                operation_id="op_bind_OTHER",
                operation_type="read_doc",
                worker_node_id=wrk_a.node_id,
                capability="file.read",
                resource="workspace:notes/todo.md",
                arguments={"path": "notes/todo.md", "limit": 50},
            )
            ok_op, code_op, _ = bound_a.authorize_incoming_operation(req_diff_op, tok, sender_node_id=fx.hub_id)
            self.assertFalse(ok_op)
            self.assertEqual(code_op, "TOKEN_OPERATION_MISMATCH")

            # #14 Different capability
            req_diff_cap = RemoteOperationRequest(
                operation_id="op_bind_01",
                operation_type="read_doc",
                worker_node_id=wrk_a.node_id,
                capability="system.vitals",
                resource="workspace:notes/todo.md",
                arguments={"path": "notes/todo.md", "limit": 50},
            )
            ok_cap, code_cap, _ = bound_a.authorize_incoming_operation(req_diff_cap, tok, sender_node_id=fx.hub_id)
            self.assertFalse(ok_cap)
            self.assertEqual(code_cap, "TOKEN_CAPABILITY_MISMATCH")

            # #15 Different resource
            req_diff_res = RemoteOperationRequest(
                operation_id="op_bind_01",
                operation_type="read_doc",
                worker_node_id=wrk_a.node_id,
                capability="file.read",
                resource="workspace:secrets/keys.txt",
                arguments={"path": "notes/todo.md", "limit": 50},
            )
            ok_res, code_res, _ = bound_a.authorize_incoming_operation(req_diff_res, tok, sender_node_id=fx.hub_id)
            self.assertFalse(ok_res)
            self.assertEqual(code_res, "TOKEN_RESOURCE_MISMATCH")

            # #16 Tampered arguments
            req_diff_args = RemoteOperationRequest(
                operation_id="op_bind_01",
                operation_type="read_doc",
                worker_node_id=wrk_a.node_id,
                capability="file.read",
                resource="workspace:notes/todo.md",
                arguments={"path": "notes/todo.md", "limit": 9999},
            )
            ok_args, code_args, _ = bound_a.authorize_incoming_operation(req_diff_args, tok, sender_node_id=fx.hub_id)
            self.assertFalse(ok_args)
            self.assertEqual(code_args, "TOKEN_ARGS_TAMPERED")

    def test_17_to_22_expiry_replay_revocation_forgery_restart_and_stop_invalidation(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate5ClusterFixture(tmp)
            wrk, _, bound = fx.add_worker("Wrk-Tokens")
            fx.sync_worker_lease(wrk.node_id, bound, ttl_seconds=120.0)

            base_now = datetime.now(timezone.utc)
            req = RemoteOperationRequest(
                operation_id="op_tok_life",
                operation_type="vitals_query",
                worker_node_id=wrk.node_id,
                capability="system.vitals",
                created_at_utc=base_now.isoformat(),
                expires_at_utc=(base_now + timedelta(seconds=300)).isoformat(),
            )
            res = fx.hub_auth.evaluate_operation(req, token_ttl_seconds=10.0, now=base_now)
            self.assertTrue(res.allowed)
            tok = res.token
            assert tok is not None

            # #17 Expired token rejected on worker and hub
            expired_now = base_now + timedelta(seconds=30)
            ok_exp, code_exp, _ = bound.authorize_incoming_operation(req, tok, sender_node_id=fx.hub_id, now=expired_now)
            self.assertFalse(ok_exp)
            self.assertEqual(code_exp, "TOKEN_EXPIRED")
            with self.assertRaises(ApprovalTokenSecurityError):
                fx.hub_auth.consume_token(tok, req, now=expired_now)

            # #20 Forged signature rejected
            forged = DistributedApprovalToken.from_wire_dict(tok.to_wire_dict())
            rogue_key = ed25519.Ed25519PrivateKey.generate()
            forged.sign(rogue_key)
            ok_forg, code_forg, _ = bound.authorize_incoming_operation(req, forged, sender_node_id=fx.hub_id, now=base_now)
            self.assertFalse(ok_forg)
            self.assertEqual(code_forg, "INVALID_TOKEN_SIGNATURE")

            # #18 Valid use consumes on Hub & Worker; replay rejected on both AND #21 after Hub restart!
            fx.hub_auth.consume_token(tok, req, now=base_now)
            with self.assertRaises(ApprovalTokenSecurityError):
                fx.hub_auth.consume_token(tok, req, now=base_now)

            ok_w1, code_w1, _ = bound.authorize_incoming_operation(req, tok, sender_node_id=fx.hub_id, now=base_now)
            self.assertTrue(ok_w1, code_w1)
            ok_w2, code_w2, _ = bound.authorize_incoming_operation(req, tok, sender_node_id=fx.hub_id, now=base_now)
            self.assertFalse(ok_w2)
            self.assertEqual(code_w2, "TOKEN_REPLAY")

            # #21 Simulate Hub restart: new HubDistributedAuthorizationService on same DB rejects replayed consumed token
            restarted_hub = HubDistributedAuthorizationService(
                hub_id=fx.hub_id,
                registry=fx.registry,
                ca=fx.ca,
                authorization_service=fx.auth,
            )
            with self.assertRaises(ApprovalTokenSecurityError):
                restarted_hub.consume_token(tok, req, now=base_now)

            # #19 Explicit token revocation rejected
            req2 = RemoteOperationRequest(
                operation_id="op_tok_revoke",
                operation_type="vitals_query",
                worker_node_id=wrk.node_id,
                capability="system.vitals",
            )
            tok2 = fx.hub_auth.evaluate_operation(req2).token
            assert tok2 is not None
            self.assertTrue(fx.hub_auth.revoke_token(tok2.token_id, reason="User cancelled"))
            with self.assertRaises(ApprovalTokenSecurityError):
                fx.hub_auth.consume_token(tok2, req2)

            # #22 EmergencyStop invalidates active minted tokens on Hub and Worker
            req3 = RemoteOperationRequest(
                operation_id="op_tok_estop",
                operation_type="vitals_query",
                worker_node_id=wrk.node_id,
                capability="system.vitals",
            )
            tok3 = fx.hub_auth.evaluate_operation(req3).token
            assert tok3 is not None
            fx.hub_auth.activate_emergency_stop(actor="hub_user", reason="Panic stop")
            with self.assertRaises(EmergencyStopStateError):
                fx.hub_auth.consume_token(tok3, req3)

            # Even after Hub recovery, pre-stop token still carries old generation and is rejected by worker
            rec_ev = fx.hub_auth.authorize_emergency_stop_recovery(
                actor="hub_user",
                reason="Safe again",
                confirmation_ref="confirm_01",
                workflow_confirmed=True,
            )
            stop_ev = EmergencyStopEvent(
                hub_id=fx.hub_id,
                event_id="est_before_rec",
                generation=tok3.emergency_stop_generation + 1,
                state="STOPPED",
                issued_at_utc=datetime.now(timezone.utc).isoformat(),
                expires_at_utc=(datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat(),
                issued_by="hub_user",
                reason="stop",
                signer_cert_fingerprint=fx.hub_cert_fp,
            )
            stop_ev.sign(fx.hub_bundle.private_key)
            bound.receive_emergency_stop_event(stop_ev, sender_node_id=fx.hub_id)
            bound.receive_emergency_stop_event(rec_ev, sender_node_id=fx.hub_id)
            fx.sync_worker_lease(wrk.node_id, bound)
            ok_old, code_old, _ = bound.authorize_incoming_operation(req3, tok3, sender_node_id=fx.hub_id)
            self.assertFalse(ok_old)
            self.assertEqual(code_old, "TOKEN_INVALIDATED_BY_STOP")

    def test_23_to_30_worker_local_enforcement_and_fail_closed_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate5ClusterFixture(tmp)
            wrk, _, bound = fx.add_worker(
                "Wrk-Strict",
                allowed_resource_prefixes=("workspace:", "app:notepad.exe"),
            )

            # #30 Without lease -> LEASE_MISSING_OR_EXPIRED (once state is CLEAR)
            bound._emergency_stop_state = "CLEAR"
            req_ro = RemoteOperationRequest(
                operation_id="op_w_ro",
                operation_type="vitals_query",
                worker_node_id=wrk.node_id,
                capability="system.vitals",
                resource="workspace:health",
            )
            tok_ro = fx.hub_auth.evaluate_operation(req_ro).token
            assert tok_ro is not None
            ok_nl, code_nl, _ = bound.authorize_incoming_operation(req_ro, tok_ro, sender_node_id=fx.hub_id)
            self.assertFalse(ok_nl)
            self.assertEqual(code_nl, "LEASE_MISSING_OR_EXPIRED")

            # Issue lease cleanly
            t0 = datetime.now(timezone.utc)
            lease = fx.hub_auth.issue_worker_lease(wrk.node_id, ttl_seconds=15.0, now=t0)
            bound.apply_worker_lease(lease, sender_node_id=fx.hub_id, now=t0)

            # #24 Missing token
            ok_nt, code_nt, _ = bound.authorize_incoming_operation(req_ro, None, sender_node_id=fx.hub_id, now=t0)
            self.assertFalse(ok_nt)
            self.assertEqual(code_nt, "MISSING_OR_MALFORMED_TOKEN")

            # #25 Wrong worker recipient
            req_other = RemoteOperationRequest(
                operation_id="op_other",
                operation_type="vitals_query",
                worker_node_id=generate_device_uuid(),
                capability="system.vitals",
            )
            ok_oth, code_oth, _ = bound.authorize_incoming_operation(req_other, tok_ro, sender_node_id=fx.hub_id, now=t0)
            self.assertFalse(ok_oth)
            self.assertEqual(code_oth, "RECIPIENT_MISMATCH")

            # #26 Untrusted Hub sender & mismatched Hub cert fingerprint
            ok_hs, code_hs, _ = bound.authorize_incoming_operation(req_ro, tok_ro, sender_node_id=generate_device_uuid(), now=t0)
            self.assertFalse(ok_hs)
            self.assertEqual(code_hs, "INVALID_HUB_IDENTITY")
            ok_hc, code_hc, _ = bound.authorize_incoming_operation(
                req_ro,
                tok_ro,
                sender_node_id=fx.hub_id,
                hub_cert_fingerprint="0" * 64,
                now=t0,
            )
            self.assertFalse(ok_hc)
            self.assertEqual(code_hc, "INVALID_HUB_CERT")

            # #27 Local SecurityGate blocks disallowed app & local resource prefix check
            req_bad_app = RemoteOperationRequest(
                operation_id="op_bad_app",
                operation_type="launch",
                worker_node_id=wrk.node_id,
                capability="app.launch",
                resource="app:notepad.exe",
                arguments={"app": "evil_bin.exe"},
            )
            t11_tok = fx.issue_t11_token_for(req_bad_app, UnifiedRiskLevel.HIGH)
            tok_bad_app = fx.hub_auth.evaluate_operation(
                req_bad_app,
                interactive_confirmed=True,
                t11_approval_token=t11_tok,
                now=t0,
            ).token
            assert tok_bad_app is not None
            ok_gate, code_gate, _ = bound.authorize_incoming_operation(req_bad_app, tok_bad_app, sender_node_id=fx.hub_id, now=t0)
            self.assertFalse(ok_gate)
            self.assertEqual(code_gate, "LOCAL_SECURITY_GATE_DENIED")

            # #27 Disallowed resource prefix on worker
            req_bad_res = RemoteOperationRequest(
                operation_id="op_bad_res",
                operation_type="vitals_query",
                worker_node_id=wrk.node_id,
                capability="system.vitals",
                resource="system32:sam",
            )
            tok_bad_res = fx.hub_auth.evaluate_operation(req_bad_res, now=t0).token
            assert tok_bad_res is not None
            ok_lr, code_lr, _ = bound.authorize_incoming_operation(req_bad_res, tok_bad_res, sender_node_id=fx.hub_id, now=t0)
            self.assertFalse(ok_lr)
            self.assertEqual(code_lr, "LOCAL_RESOURCE_SCOPE_DENIED")

            # #29 Unavailable local policy fails closed
            bound_nopolicy = WorkerSecurityBoundary(
                worker_node_id=wrk.node_id,
                worker_cert_fingerprint=bound.worker_cert_fingerprint,
                hub_id=fx.hub_id,
                hub_public_key=fx.hub_public_key,
                local_policy_available=False,
            )
            ok_np, code_np, _ = bound_nopolicy.authorize_incoming_operation(req_ro, tok_ro, sender_node_id=fx.hub_id, now=t0)
            self.assertFalse(ok_np)
            self.assertEqual(code_np, "FAIL_CLOSED_POLICY_UNAVAILABLE")

            # #30 Lease expiry fails closed (request & token still valid, lease expired at t0 + 30s)
            req_lease_exp = RemoteOperationRequest(
                operation_id="op_w_lease_exp",
                operation_type="vitals_query",
                worker_node_id=wrk.node_id,
                capability="system.vitals",
                resource="workspace:health",
                created_at_utc=t0.isoformat(),
                expires_at_utc=(t0 + timedelta(seconds=300)).isoformat(),
            )
            tok_lease_exp = fx.hub_auth.evaluate_operation(req_lease_exp, token_ttl_seconds=180.0, now=t0).token
            assert tok_lease_exp is not None
            ok_exp, code_exp, _ = bound.authorize_incoming_operation(
                req_lease_exp,
                tok_lease_exp,
                sender_node_id=fx.hub_id,
                now=t0 + timedelta(seconds=30),
            )
            self.assertFalse(ok_exp)
            self.assertEqual(code_exp, "LEASE_MISSING_OR_EXPIRED")

            # #23 Happy path
            ok_good, code_good, _ = bound.authorize_incoming_operation(req_ro, tok_ro, sender_node_id=fx.hub_id, now=t0)
            self.assertTrue(ok_good, code_good)


class TestEmergencyStopPropagationAndRecovery(unittest.TestCase):
    """Covers #31-#42: mTLS EmergencyStop broadcast, unreachable lease fallback, monotonic recovery."""

    def test_31_32_33_34_mtls_broadcast_ack_and_unreachable_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate5ClusterFixture(tmp)
            wrk1, bundle1, bound1 = fx.add_worker("Wrk-Online")
            wrk2, _, bound2 = fx.add_worker("Wrk-Offline")
            assert bundle1 is not None

            t0 = datetime.now(timezone.utc)
            lease1 = fx.hub_auth.issue_worker_lease(wrk1.node_id, ttl_seconds=120.0, now=t0)
            lease2 = fx.hub_auth.issue_worker_lease(wrk2.node_id, ttl_seconds=5.0, now=t0)
            bound1.apply_worker_lease(lease1, sender_node_id=fx.hub_id, now=t0)
            bound2.apply_worker_lease(lease2, sender_node_id=fx.hub_id, now=t0)

            received_events: list[EmergencyStopEvent] = []
            stop_received = threading.Event()

            def _on_hub_message(channel, env: ProtocolEnvelope):
                if env.message_type == MessageType.PING:
                    channel.send_message(MessageType.PONG, {"echo": env.message_id}, correlation_id=env.correlation_id)
                elif env.message_type == MessageType.EMERGENCY_STOP_ACK:
                    ack = EmergencyStopAck.from_payload_dict(
                        {**env.payload, "worker_node_id": env.sender_node_id}
                    )
                    fx.hub_auth.record_emergency_stop_ack(ack)

            cfg = TransportConfig(
                enabled=True,
                host="127.0.0.1",
                port=0,
                limits=TransportLimits(max_concurrent_connections=4, read_timeout_seconds=3.0),
            )
            server = MtlsTransportServer(
                config=cfg,
                identity=fx.hub_bundle,
                ca=fx.ca,
                registry=fx.registry,
                on_message=_on_hub_message,
            )
            host, port = server.start()
            try:
                ch1 = connect_mtls_client(
                    host=host,
                    port=port,
                    identity=bundle1,
                    ca=fx.ca,
                    registry=fx.registry,
                    expected_server_node_id=fx.hub_id,
                )
                # Send initial ping to establish session on server
                ch1.send_message(MessageType.PING, {"ready": True})
                self.assertEqual(ch1.receive_envelope(timeout=2.0).message_type, MessageType.PONG)

                # #31 Hub activates EmergencyStop -> persisted + T11 triggered + generation incremented
                snap = fx.hub_auth.activate_emergency_stop(actor="hub_user", reason="Critical safety stop")
                self.assertEqual(snap["state"], "STOPPED")
                self.assertEqual(snap["generation"], 2)
                self.assertTrue(fx.emergency_stop.is_stopped())

                # #32 Broadcast over mTLS server -> connected worker receives, enforces, ACKs
                bcast = fx.hub_auth.broadcast_emergency_stop_over_transport(server)
                self.assertIn(wrk1.node_id, bcast["delivered"])

                env = ch1.receive_envelope(timeout=3.0)
                self.assertEqual(env.message_type, MessageType.EMERGENCY_STOP)
                ev = EmergencyStopEvent.from_payload_dict(env.payload)
                received_events.append(ev)
                ack = bound1.receive_emergency_stop_event(ev, sender_node_id=fx.hub_id)
                self.assertEqual(ack.enforced_state, "STOPPED")
                self.assertEqual(bound1.emergency_stop_state, "STOPPED")
                ch1.send_message(MessageType.EMERGENCY_STOP_ACK, ack.to_payload_dict())
                # Let server handler record ACK
                time.sleep(0.15)
                stop_received.set()
                ch1.close()

                # #33 Worker rejects operations while stopped
                req = RemoteOperationRequest(
                    operation_id="op_while_stopped",
                    operation_type="vitals_query",
                    worker_node_id=wrk1.node_id,
                    capability="system.vitals",
                )
                ok_st, code_st, _ = bound1.authorize_incoming_operation(req, None, sender_node_id=fx.hub_id)
                self.assertFalse(ok_st)
                self.assertEqual(code_st, "EMERGENCY_STOP_BLOCKED")

                # #34 Unreachable worker wrk2 was not connected; its lease expires safely after 5s
                ok_unr, code_unr, _ = bound2.authorize_incoming_operation(
                    RemoteOperationRequest(
                        operation_id="op_unreach",
                        operation_type="vitals_query",
                        worker_node_id=wrk2.node_id,
                        capability="system.vitals",
                    ),
                    None,
                    sender_node_id=fx.hub_id,
                    now=t0 + timedelta(seconds=10),
                )
                self.assertFalse(ok_unr)
                self.assertEqual(code_unr, "LEASE_MISSING_OR_EXPIRED")
            finally:
                server.stop()

            self.assertTrue(stop_received.is_set())
            self.assertTrue(any(e["event_type"] == "emergency_stop.acknowledged" for e in fx.audit.list_events()))

    def test_35_to_42_restart_monotonic_recovery_and_security_rejections(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate5ClusterFixture(tmp)
            wrk, _, bound = fx.add_worker("Wrk-Rec")
            fx.sync_worker_lease(wrk.node_id, bound)

            fx.hub_auth.activate_emergency_stop(actor="hub_user", reason="Safety test")
            stop_ev = fx.hub_auth.build_emergency_stop_event()
            bound.receive_emergency_stop_event(stop_ev, sender_node_id=fx.hub_id)
            self.assertEqual(bound.emergency_stop_state, "STOPPED")

            # #35 EmergencyStop state persists across Hub restart
            hub_restarted = HubDistributedAuthorizationService(
                hub_id=fx.hub_id,
                registry=fx.registry,
                ca=fx.ca,
                authorization_service=fx.auth,
            )
            snap_r = hub_restarted.get_emergency_stop_snapshot()
            self.assertEqual(snap_r["state"], "STOPPED")
            self.assertEqual(snap_r["generation"], 2)

            # #40 Worker / non-confirmed / voice-only cannot authorize EmergencyStop reset
            with self.assertRaises(EmergencyStopStateError):
                hub_restarted.authorize_emergency_stop_recovery(
                    actor="worker-01",
                    confirmation_ref="ref1",
                    workflow_confirmed=True,
                )
            with self.assertRaises(EmergencyStopStateError):
                hub_restarted.authorize_emergency_stop_recovery(
                    actor="hub_user",
                    confirmation_ref="ref1",
                    workflow_confirmed=False,
                )
            with self.assertRaises(EmergencyStopStateError):
                hub_restarted.authorize_emergency_stop_recovery(
                    actor="hub_user",
                    confirmation_ref="ref1",
                    workflow_confirmed=True,
                    is_voice_only=True,
                )

            # #42 Reconnect lease at generation <= last_stop_generation cannot silently clear STOPPED worker
            forged_clear_lease = WorkerLease(
                lease_id="wlease_sneaky",
                hub_id=fx.hub_id,
                worker_node_id=wrk.node_id,
                worker_cert_fingerprint=bound.worker_cert_fingerprint,
                lease_version=99,
                emergency_stop_generation=2,  # same generation as stop!
                emergency_stop_state="CLEAR",
                issued_at_utc=datetime.now(timezone.utc).isoformat(),
                expires_at_utc=(datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat(),
            )
            forged_clear_lease.sign(fx.hub_bundle.private_key)
            with self.assertRaises(EmergencyStopStateError):
                bound.apply_worker_lease(forged_clear_lease, sender_node_id=fx.hub_id)

            # #36 Stale generation event rejected; #38 forged event rejected; #39 wrong sender rejected
            stale_ev = EmergencyStopEvent(
                hub_id=fx.hub_id,
                event_id="est_stale",
                generation=1,
                state="CLEAR",
                issued_at_utc=datetime.now(timezone.utc).isoformat(),
                expires_at_utc=(datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat(),
                issued_by="hub_user",
                reason="stale",
                recovery_authorized=True,
                signer_cert_fingerprint=fx.hub_cert_fp,
            )
            stale_ev.sign(fx.hub_bundle.private_key)
            with self.assertRaises(EmergencyStopStateError):
                bound.receive_emergency_stop_event(stale_ev, sender_node_id=fx.hub_id)

            forged_ev = EmergencyStopEvent(
                hub_id=fx.hub_id,
                event_id="est_forged",
                generation=3,
                state="CLEAR",
                issued_at_utc=datetime.now(timezone.utc).isoformat(),
                expires_at_utc=(datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat(),
                issued_by="hub_user",
                reason="forged",
                recovery_authorized=True,
                signer_cert_fingerprint=fx.hub_cert_fp,
            )
            forged_ev.sign(ed25519.Ed25519PrivateKey.generate())
            with self.assertRaises(EmergencyStopStateError):
                bound.receive_emergency_stop_event(forged_ev, sender_node_id=fx.hub_id)

            with self.assertRaises(EmergencyStopStateError):
                bound.receive_emergency_stop_event(stop_ev, sender_node_id=generate_device_uuid())

            # #41 Explicit Hub-authorized recovery raises generation cleanly -> CLEAR
            rec_ev = hub_restarted.authorize_emergency_stop_recovery(
                actor="hub_owner",
                reason="Verified safe environment",
                confirmation_ref="modal_confirm_99",
                workflow_confirmed=True,
            )
            self.assertEqual(rec_ev.generation, 3)
            ack_rec = bound.receive_emergency_stop_event(rec_ev, sender_node_id=fx.hub_id)
            self.assertEqual(ack_rec.enforced_state, "CLEAR")
            self.assertEqual(bound.emergency_stop_state, "CLEAR")

            # #37 Replay of the same recovery event is rejected
            with self.assertRaises(EmergencyStopStateError):
                bound.receive_emergency_stop_event(rec_ev, sender_node_id=fx.hub_id)


class TestDistributedAuditChainAndScrubbing(unittest.TestCase):
    """Covers #43-#51: Hash chain integrity, tamper detection, T11 mirroring & secret scrubbing."""

    def test_43_to_51_audit_events_tamper_detection_and_secret_scrubbing(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate5ClusterFixture(tmp)
            wrk, _, bound = fx.add_worker("Wrk-Audit")
            fx.sync_worker_lease(wrk.node_id, bound)

            req_ok = RemoteOperationRequest(
                operation_id="op_aud_ok",
                operation_type="vitals",
                worker_node_id=wrk.node_id,
                capability="system.vitals",
            )
            res_ok = fx.hub_auth.evaluate_operation(req_ok)
            assert res_ok.token is not None
            fx.hub_auth.consume_token(res_ok.token, req_ok)

            req_bad = RemoteOperationRequest(
                operation_id="op_aud_bad",
                operation_type="bad",
                worker_node_id=wrk.node_id,
                capability="remote_shell",
            )
            fx.hub_auth.evaluate_operation(req_bad)
            fx.hub_auth.record_worker_validation_failure(
                worker_node_id=wrk.node_id,
                operation_id="op_aud_bad",
                reason_code="LOCAL_CAPABILITY_DENIED",
                details="secret attempt Bearer sk-1234567890abcdef token=xyz999",
            )
            fx.hub_auth.activate_emergency_stop(actor="hub_user", reason="Audit check")

            events = fx.audit.list_events(limit=50)
            types = {e["event_type"] for e in events}
            self.assertIn("auth.allowed", types)
            self.assertIn("token.issued", types)
            self.assertIn("token.consumed", types)
            self.assertIn("auth.denied", types)
            self.assertIn("worker.validation_failed", types)
            self.assertIn("emergency_stop.activated", types)

            # #51 Secret scrubbing & T11 mirroring
            joined_details = "\n".join(e["details"] for e in events)
            self.assertNotIn("sk-1234567890abcdef", joined_details)
            t11_records = fx.auth.repository.list_audits(limit=20)
            self.assertTrue(any(r.get("integration", "").startswith("hub:") for r in t11_records))

            # #50 Chain integrity passes initially, then detects tampering
            ok_chain, msg_ok = fx.audit.verify_audit_chain()
            self.assertTrue(ok_chain, msg_ok)

            conn_t = sqlite3.connect(fx.db_path)
            try:
                with conn_t:
                    conn_t.execute("UPDATE distributed_audit_chain SET decision = 'TAMPERED_DECISION' WHERE seq = 1")
            finally:
                conn_t.close()
            ok_tamper, msg_tamper = fx.audit.verify_audit_chain()
            self.assertFalse(ok_tamper)
            self.assertIn("mismatch", msg_tamper.lower())


class TestSqliteV6MigrationReliabilityAndLifecycle(unittest.TestCase):
    """Covers #52-#58: v5->v6 migration/rollback, protocol msgs, TTS COM fix, offline diagnostics & concurrency."""

    def test_52_53_sqlite_v5_to_v6_migration_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "v5_fixture.db"
            # Build a realistic SQLite schema version 5 DB matching repo schema_meta table
            conn = sqlite3.connect(str(db_path))
            try:
                with conn:
                    conn.executescript(
                        """
                        CREATE TABLE schema_meta (version INTEGER PRIMARY KEY, updated_at TEXT NOT NULL);
                        CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, content TEXT NOT NULL, category TEXT DEFAULT 'general', tags TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                        CREATE TABLE reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, message TEXT NOT NULL, remind_at TEXT NOT NULL, status TEXT DEFAULT 'pending', created_at TEXT NOT NULL, delivered_at TEXT);
                        CREATE TABLE distributed_nodes (
                            node_id TEXT PRIMARY KEY, display_name TEXT NOT NULL, role TEXT NOT NULL,
                            hostname TEXT NOT NULL DEFAULT '', platform TEXT NOT NULL DEFAULT '',
                            arch TEXT NOT NULL DEFAULT '', os_version TEXT NOT NULL DEFAULT '',
                            app_version TEXT NOT NULL DEFAULT '1.0.0', protocol_version TEXT NOT NULL DEFAULT '1.0',
                            min_protocol_version TEXT NOT NULL DEFAULT '1.0', max_protocol_version TEXT NOT NULL DEFAULT '1.0',
                            schema_version INTEGER NOT NULL DEFAULT 5, registration_state TEXT NOT NULL,
                            trust_state TEXT NOT NULL, connection_state TEXT NOT NULL DEFAULT 'OFFLINE',
                            capabilities_hash TEXT NOT NULL DEFAULT '', metadata_json TEXT NOT NULL DEFAULT '{}',
                            last_seen_at TEXT, registered_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                            revoked_at TEXT, revoked_by TEXT NOT NULL DEFAULT '', revocation_reason TEXT NOT NULL DEFAULT ''
                        );
                        INSERT INTO schema_meta VALUES (5, '2026-12-18T00:00:00Z');
                        INSERT INTO notes (title, content, created_at, updated_at) VALUES ('Important', 'Preserved across v6 migration', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
                        """
                    )
            finally:
                conn.close()

            # #53 Simulated failure inside v6 migration leaves schema at v5 and data intact
            rb_path = Path(tmp) / "v5_rollback.db"
            rb_path.write_bytes(db_path.read_bytes())
            with patch.object(DatabaseManager, "_apply_v6_migration_unlocked", side_effect=RuntimeError("Injected disk error")):
                with self.assertRaises(RuntimeError):
                    DatabaseManager(rb_path)

            c_rb = sqlite3.connect(str(rb_path))
            try:
                ver = c_rb.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0]
                note_cnt = c_rb.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
                self.assertEqual(ver, 5)
                self.assertEqual(note_cnt, 1)
            finally:
                c_rb.close()

            # #52 Real v5 -> current upgrade preserves notes & creates all 4 v6 tables
            mgr = DatabaseManager(db_path)
            self.assertEqual(mgr.get_schema_version(), DatabaseManager.SCHEMA_VERSION)
            c_ok = mgr.get_connection()
            try:
                tables = {r[0] for r in c_ok.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                for expected in (
                    "distributed_emergency_stop_state",
                    "distributed_auth_tokens",
                    "worker_leases",
                    "distributed_audit_chain",
                ):
                    self.assertIn(expected, tables)
                note = c_ok.execute("SELECT content FROM notes WHERE title = 'Important'").fetchone()
                self.assertIsNotNone(note)
                self.assertEqual(note["content"], "Preserved across v6 migration")
            finally:
                c_ok.close()

            self.assertTrue(
                (Path(tmp) / "backups" / f"pre_migrate_v5_to_v{DatabaseManager.SCHEMA_VERSION}.db").is_file()
            )

    def test_54_zero_worker_assistant_startup_and_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = JarvisConfig(
                environment="test",
                data_dir=root / "data",
                llm_provider="mock",
                tts_engine="mock",
                memory_semantic_enabled=False,
                n8n_enabled=False,
            )
            assistant = JarvisAssistant(cfg)
            try:
                self.assertEqual(assistant.db.get_schema_version(), DatabaseManager.SCHEMA_VERSION)
                self.assertIsNotNone(assistant.distributed_audit)
                ok_chain, _ = assistant.distributed_audit.verify_audit_chain()
                self.assertTrue(ok_chain)

                diag = collect_system_diagnostics(assistant)
                self.assertTrue(diag["subsystems"]["distributed"]["distributed_audit_chain_intact"])
            finally:
                assistant.stop()

    def test_55_protocol_gate5_message_types_roundtrip(self):
        hub_id = generate_device_uuid()
        wrk_id = generate_device_uuid()
        for seq, mtype in enumerate(
            (
                MessageType.AUTH_REQUEST,
                MessageType.AUTH_DECISION,
                MessageType.TOKEN_DELIVERY,
                MessageType.TOKEN_STATUS,
                MessageType.EMERGENCY_STOP,
                MessageType.EMERGENCY_STOP_ACK,
                MessageType.WORKER_LEASE_ISSUE,
                MessageType.WORKER_LEASE_SYNC,
            ),
            start=1,
        ):
            env = ProtocolEnvelope.create(
                message_type=mtype,
                sender_node_id=hub_id,
                recipient_node_id=wrk_id,
                sequence_no=seq,
                payload={"operation_id": f"op_{seq}", "generation": seq},
            )
            decoded = ProtocolEnvelope.decode_json_bytes(env.encode_json_bytes(), expected_recipient=wrk_id)
            self.assertEqual(decoded.message_type, mtype)
            self.assertEqual(decoded.payload["generation"], seq)

    def test_56_tts_com_apartment_worker_thread_isolation_and_clean_shutdown(self):
        init_threads: list[int] = []
        fake_engines: list[object] = []

        class _FakePyttsx3Engine:
            def __init__(self) -> None:
                init_threads.append(threading.get_ident())
                self._callbacks: dict[str, object] = {}

            def getProperty(self, name: str):
                if name == "voices":
                    return []
                return 170

            def setProperty(self, name: str, val):
                return None

            def connect(self, event: str, cb):
                self._callbacks[event] = cb
                return 1

            def say(self, text: str):
                cb = self._callbacks.get("started-utterance")
                if callable(cb):
                    cb("utter")

            def runAndWait(self):
                time.sleep(0.02)

            def stop(self):
                return None

        class _FakePyttsx3Mod:
            @staticmethod
            def init():
                eng = _FakePyttsx3Engine()
                fake_engines.append(eng)
                return eng

        import pyttsx3

        with patch.object(pyttsx3, "init", _FakePyttsx3Mod.init):
            synth = SpeechSynthesizer(engine_type="local")
            main_tid = threading.get_ident()
            # Main thread MUST NOT call pyttsx3.init() (prevents cross-thread SAPI5 COM crash on teardown!)
            self.assertEqual(init_threads, [])
            synth.speak("Testing safe COM apartment lifecycle", async_mode=True)
            # Wait briefly so background COM worker instantiates pyttsx3 before stop
            deadline = time.monotonic() + 1.5
            while not init_threads and time.monotonic() < deadline:
                time.sleep(0.01)
            synth.stop_speaking(wait_timeout=1.5)
            synth.shutdown(timeout=1.5)
            self.assertGreaterEqual(len(init_threads), 1)
            self.assertTrue(all(tid != main_tid for tid in init_threads))
            self.assertIsNone(synth._worker_thread)

    def test_58_concurrent_hub_evaluations_and_audit_thread_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate5ClusterFixture(tmp)
            wrk, _, bound = fx.add_worker("Wrk-Concurrent")
            fx.sync_worker_lease(wrk.node_id, bound)

            def _worker_job(idx: int) -> bool:
                req = RemoteOperationRequest(
                    operation_id=f"op_conc_{idx}",
                    operation_type="vitals",
                    worker_node_id=wrk.node_id,
                    capability="system.vitals",
                )
                res = fx.hub_auth.evaluate_operation(req)
                if not res.allowed or res.token is None:
                    return False
                fx.hub_auth.consume_token(res.token, req)
                ok, _, _ = bound.authorize_incoming_operation(req, res.token, sender_node_id=fx.hub_id)
                return ok

            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                results = list(pool.map(_worker_job, range(20)))
            self.assertEqual(len(results), 20)
            self.assertTrue(all(results))
            ok_chain, msg = fx.audit.verify_audit_chain()
            self.assertTrue(ok_chain, msg)


if __name__ == "__main__":
    unittest.main()
