"""Phase T15 Gate 4 tests: Pairing Sessions, Challenge-Response, Approval, Discovery & SQLite v4 -> v5."""

from __future__ import annotations

import base64
import json
import socket
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant
from jarvis.distributed import (
    CandidatePairingClient,
    ControlledDiscoveryService,
    DeviceCapability,
    DeviceRegistry,
    DeviceRevokedError,
    DeviceTrustState,
    DiscoveryConfig,
    DiscoveryError,
    LocalCertificateAuthority,
    NodeRole,
    PairingApprovalDeniedError,
    PairingChallengeError,
    PairingError,
    PairingInitiationRequest,
    PairingRateLimitError,
    PairingResponsePayload,
    PairingService,
    PairingSessionState,
    PairingStateTransitionError,
    create_device_identity,
    encode_ed25519_pubkey_b64,
    generate_device_uuid,
    validate_pairing_transition,
)
from jarvis.integrations.credential_store import CredentialBackend, DistributedCredentialStore
from jarvis.memory.database import DatabaseManager
from jarvis.security.authorization_service import CentralAuthorizationService
from jarvis.ui.security_panel import SecurityCenterDialog


class _MockVault(CredentialBackend):
    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    @property
    def backend_name(self) -> str:
        return "WindowsCredentialManager(Mocked)"

    def is_available(self) -> bool:
        return True

    def write_secret(self, target: str, secret_value: str) -> None:
        self.items[target] = secret_value

    def read_secret(self, target: str) -> str | None:
        return self.items.get(target)

    def delete_secret(self, target: str) -> bool:
        return self.items.pop(target, None) is not None


class _PairingFixture:
    def __init__(self, tmpdir: str, *, max_active: int = 4, max_attempts: int = 5, rate_max: int = 8) -> None:
        self.root = Path(tmpdir)
        self.db = DatabaseManager(self.root / "jarvis.db")
        self.emergency_stop = EmergencyStop(isolated=True)
        self.auth = CentralAuthorizationService(db=self.db, emergency_stop=self.emergency_stop)
        self.registry = DeviceRegistry(
            db=self.db,
            audit_repo=self.auth.repository,
            authorization_service=self.auth,
        )
        self.hub_vault = _MockVault()
        self.hub_creds = DistributedCredentialStore(backend=self.hub_vault)

        hub = create_device_identity(
            display_name="Hub-Main",
            role=NodeRole.HUB,
            initial_trust_state=DeviceTrustState.PAIRING_PENDING,
        )
        self.registry.register_device(hub)
        self.registry.update_trust_status(
            hub.node_id,
            DeviceTrustState.TRUSTED,
            approved_by_workflow=True,
            approval_ref="hub_boot",
        )
        self.hub_id = hub.node_id
        self.ca = LocalCertificateAuthority(
            hub_id=self.hub_id,
            registry=self.registry,
            credential_store=self.hub_creds,
            cert_dir=self.root / "certs",
        )
        self.ca.initialize_or_load_ca()
        self.ca.issue_device_certificate(self.hub_id)
        self.pairing = PairingService(
            hub_id=self.hub_id,
            registry=self.registry,
            ca=self.ca,
            authorization_service=self.auth,
            max_active_sessions=max_active,
            max_attempts_per_session=max_attempts,
            rate_limit_max_requests=rate_max,
        )

    def make_candidate(self, name: str = "Worker-X") -> tuple[str, CandidatePairingClient, _MockVault]:
        nid = generate_device_uuid()
        vault = _MockVault()
        client = CandidatePairingClient(
            node_id=nid,
            display_name=name,
            credential_store=DistributedCredentialStore(backend=vault),
            hub_id=self.hub_id,
            capabilities=(
                DeviceCapability(name="system.vitals", risk_tier="READ_ONLY", requires_local_approval=False),
            ),
        )
        return nid, client, vault


class TestPairingLifecycleAndCryptography(unittest.TestCase):
    """Covers #1-#20: full session FSM, PoP signatures, tampering rejection, replay & expiry."""

    def test_01_to_10_pairing_lifecycle_and_state_transitions(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _PairingFixture(tmp)
            nid, cand, _ = fx.make_candidate("Worker-1")

            # #1 Create pairing session (raw secret never persisted in SQLite)
            sess, code = fx.pairing.create_pairing_invitation()
            self.assertEqual(sess.state, PairingSessionState.CREATED)
            self.assertEqual(sess.hub_id, fx.hub_id)
            self.assertNotEqual(code, sess.bootstrap_code_hash)

            # #2 Generate challenge
            chg = fx.pairing.request_challenge(
                cand.build_initiation_request(session_id=sess.session_id, bootstrap_code=code)
            )
            s_after_chg = fx.pairing.repo.get_session(sess.session_id)
            self.assertEqual(s_after_chg.state, PairingSessionState.CHALLENGE_ISSUED)
            self.assertEqual(len(chg.sas_verification_code), 6)

            # #3 & #4 Verify valid response -> AWAITING_APPROVAL (still NOT trusted!)
            resp = cand.sign_challenge(chg)
            s_wait = fx.pairing.submit_challenge_response(resp)
            self.assertEqual(s_wait.state, PairingSessionState.AWAITING_APPROVAL)
            ok_before, _ = fx.registry.verify_registration(nid, require_trusted=True)
            self.assertFalse(ok_before)

            # #5 Approve valid request -> APPROVED + TRUSTED + X.509 cert
            s_app, cert = fx.pairing.approve_pairing(sess.session_id, actor="hub_user", workflow_confirmed=True)
            self.assertEqual(s_app.state, PairingSessionState.APPROVED)
            self.assertIsNotNone(cert)
            self.assertEqual(fx.ca.verify_device_certificate(cert, expected_node_id=nid), nid)

            # #10 Reject duplicate approval on terminal APPROVED session (#9 invalid transition)
            with self.assertRaises(PairingStateTransitionError):
                fx.pairing.approve_pairing(sess.session_id, actor="hub_user", workflow_confirmed=True)

            # #6 Reject valid request -> no cert issued, terminal
            nid2, cand2, _ = fx.make_candidate("Worker-Reject")
            s2, code2 = fx.pairing.create_pairing_invitation()
            c2 = fx.pairing.request_challenge(cand2.build_initiation_request(session_id=s2.session_id, bootstrap_code=code2))
            fx.pairing.submit_challenge_response(cand2.sign_challenge(c2))
            s2_rej = fx.pairing.reject_pairing(s2.session_id, reason="Unrecognized host")
            self.assertEqual(s2_rej.state, PairingSessionState.REJECTED)
            self.assertIsNone(fx.ca.get_public_certificate(nid2))
            with self.assertRaises(PairingStateTransitionError):
                fx.pairing.approve_pairing(s2.session_id)

            # #7 Cancel pending request
            nid3, cand3, _ = fx.make_candidate("Worker-Cancel")
            s3, code3 = fx.pairing.create_pairing_invitation()
            s3_can = fx.pairing.cancel_pairing(s3.session_id, reason="User cancelled")
            self.assertEqual(s3_can.state, PairingSessionState.CANCELLED)
            with self.assertRaises(PairingStateTransitionError):
                fx.pairing.request_challenge(cand3.build_initiation_request(session_id=s3.session_id, bootstrap_code=code3))

            # #8 Expire session & #9 state guard
            s4, _code4 = fx.pairing.create_pairing_invitation(ttl_seconds=10.0)
            future = datetime.now(timezone.utc) + timedelta(minutes=5)
            expired_cnt = fx.pairing.expire_stale_sessions(now=future)
            self.assertEqual(expired_cnt, 1)
            self.assertEqual(fx.pairing.repo.get_session(s4.session_id).state, PairingSessionState.EXPIRED)
            with self.assertRaises(PairingStateTransitionError):
                validate_pairing_transition(PairingSessionState.CREATED, PairingSessionState.APPROVED)

    def test_11_to_20_cryptographic_validation_tampering_and_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _PairingFixture(tmp, max_attempts=5, rate_max=50)
            nid, cand, _ = fx.make_candidate("Crypto-Wrk")
            sess, code = fx.pairing.create_pairing_invitation()
            chg = fx.pairing.request_challenge(cand.build_initiation_request(session_id=sess.session_id, bootstrap_code=code))
            valid_resp = cand.sign_challenge(chg)

            # #12 Invalid signature bytes
            bad_sig = PairingResponsePayload(**{**valid_resp.__dict__, "signature_b64": base64.b64encode(b"x" * 64).decode()})
            with self.assertRaises(PairingChallengeError):
                fx.pairing.submit_challenge_response(bad_sig)

            # #13 Wrong candidate private key signs transcript
            other_nid, other_cand, _ = fx.make_candidate("WrongKey-Wrk")
            wrong_signed = other_cand.sign_challenge(chg)
            wrong_key_resp = PairingResponsePayload(
                **{
                    **valid_resp.__dict__,
                    "signature_b64": wrong_signed.signature_b64,
                }
            )
            with self.assertRaises(PairingChallengeError):
                fx.pairing.submit_challenge_response(wrong_key_resp)

            # #14 Modified challenge
            mod_chg = PairingResponsePayload(**{**valid_resp.__dict__, "challenge": "00" * 32})
            with self.assertRaises(PairingChallengeError):
                fx.pairing.submit_challenge_response(mod_chg)

            # #15 Modified candidate ID
            mod_cand = PairingResponsePayload(**{**valid_resp.__dict__, "candidate_node_id": generate_device_uuid()})
            with self.assertRaises(PairingChallengeError):
                fx.pairing.submit_challenge_response(mod_cand)

            # #16 Modified Hub ID
            mod_hub = PairingResponsePayload(**{**valid_resp.__dict__, "hub_id": generate_device_uuid()})
            with self.assertRaises((PairingChallengeError, PairingRateLimitError)):
                fx.pairing.submit_challenge_response(mod_hub)

            # #17 Modified session ID
            mod_sess = PairingResponsePayload(**{**valid_resp.__dict__, "session_id": "pair_nonexistent"})
            with self.assertRaises(Exception):
                fx.pairing.submit_challenge_response(mod_sess)

            # Fresh session to test #11 valid PoP + #19 replay + #20 reused challenge + #18 expired challenge
            s_ok, c_ok = fx.pairing.create_pairing_invitation()
            chg_ok = fx.pairing.request_challenge(cand.build_initiation_request(session_id=s_ok.session_id, bootstrap_code=c_ok))
            resp_ok = cand.sign_challenge(chg_ok)
            fx.pairing.submit_challenge_response(resp_ok)  # #11 succeeds

            # #19 / #20 Replay of accepted response / single-use challenge fails immediately
            with self.assertRaises(PairingChallengeError):
                fx.pairing.submit_challenge_response(resp_ok)

            # #18 Expired challenge fails
            s_exp, c_exp = fx.pairing.create_pairing_invitation(ttl_seconds=10.0)
            chg_exp = fx.pairing.request_challenge(cand.build_initiation_request(session_id=s_exp.session_id, bootstrap_code=c_exp))
            resp_exp = cand.sign_challenge(chg_exp)
            with self.assertRaises(PairingChallengeError):
                fx.pairing.submit_challenge_response(resp_exp, now=datetime.now(timezone.utc) + timedelta(minutes=2))


class TestIdentityTrustAbuseAndSecurityIntegration(unittest.TestCase):
    """Covers #21-#40 + SQLite v4->v5 migration + Discovery + Companion SecurityCenter UI."""

    def test_21_to_28_identity_revocation_and_cert_gating(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _PairingFixture(tmp)
            nid, cand, _ = fx.make_candidate("TrustGate-Wrk")
            s1, code1 = fx.pairing.create_pairing_invitation()
            chg1 = fx.pairing.request_challenge(cand.build_initiation_request(session_id=s1.session_id, bootstrap_code=code1))

            # #23 Mid-session public-key identity change invalidates session
            _, other_cand, _ = fx.make_candidate("Attacker-Key")
            swapped_resp = PairingResponsePayload(
                **{
                    **cand.sign_challenge(chg1).__dict__,
                    "candidate_pubkey_b64": other_cand.public_key_b64,
                }
            )
            with self.assertRaises(PairingChallengeError):
                fx.pairing.submit_challenge_response(swapped_resp)
            self.assertEqual(fx.pairing.repo.get_session(s1.session_id).state, PairingSessionState.FAILED)

            # #21 Candidate untrusted before approval & #25 unknown candidate cannot get cert
            with self.assertRaises(Exception):
                fx.ca.issue_device_certificate(generate_device_uuid())

            # #24 Revoked candidate cannot pair
            rev_id = generate_device_uuid()
            fx.registry.register_device(create_device_identity(display_name="RevokedNode", node_id=rev_id))
            fx.registry.revoke_device(rev_id, reason="Previously compromised")
            with self.assertRaises(DeviceRevokedError):
                fx.pairing.create_pairing_invitation(expected_candidate_node_id=rev_id)

            rev_client = CandidatePairingClient(
                node_id=rev_id,
                display_name="RevokedNode",
                credential_store=DistributedCredentialStore(backend=_MockVault()),
                hub_id=fx.hub_id,
            )
            s_open, c_open = fx.pairing.create_pairing_invitation()
            with self.assertRaises(DeviceRevokedError):
                fx.pairing.request_challenge(rev_client.build_initiation_request(session_id=s_open.session_id, bootstrap_code=c_open))

            # #27 & #28 Rejected / Expired candidate cannot get cert
            fx.pairing.reject_pairing(s_open.session_id, reason="Rejected")
            self.assertIsNone(fx.ca.get_public_certificate(rev_id))

    def test_29_to_34_abuse_resistance_and_rate_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _PairingFixture(tmp, max_active=2, max_attempts=3, rate_max=4)
            nid, cand, _ = fx.make_candidate("Brute-Wrk")

            # #30 Bounded concurrent active pairing sessions
            s1, _c1 = fx.pairing.create_pairing_invitation()
            s2, _c2 = fx.pairing.create_pairing_invitation()
            with self.assertRaises(PairingRateLimitError):
                fx.pairing.create_pairing_invitation()

            # #31 Malformed / role escalation & #32 Oversized requests rejected
            with self.assertRaises(PairingError):
                PairingInitiationRequest(
                    session_id=s1.session_id,
                    hub_id=fx.hub_id,
                    bootstrap_code="bad",
                    candidate_node_id=nid,
                    candidate_display_name="HubSpoof",
                    candidate_pubkey_b64=cand.public_key_b64,
                    requested_role=NodeRole.HUB,
                ).validate()
            with self.assertRaises(PairingError):
                PairingInitiationRequest(
                    session_id=s1.session_id,
                    hub_id=fx.hub_id,
                    bootstrap_code="bad",
                    candidate_node_id=nid,
                    candidate_display_name="Big",
                    candidate_pubkey_b64=cand.public_key_b64,
                    requested_capabilities=tuple(
                        DeviceCapability(name=f"metric.m_{i}", description="x" * 180) for i in range(60)
                    ),
                ).validate()

            # #29 Excessive failed bootstrap attempts lock & fail session
            for i in range(3):
                req = cand.build_initiation_request(session_id=s1.session_id, bootstrap_code=f"wrong-code-{i}")
                if i < 2:
                    with self.assertRaises(PairingChallengeError):
                        fx.pairing.request_challenge(req)
                else:
                    with self.assertRaises(PairingRateLimitError):
                        fx.pairing.request_challenge(req)
            self.assertEqual(fx.pairing.repo.get_session(s1.session_id).state, PairingSessionState.FAILED)

            # #33 Expired session cannot be reused
            fx.pairing.expire_stale_sessions(now=datetime.now(timezone.utc) + timedelta(minutes=10))
            self.assertEqual(fx.pairing.repo.get_session(s2.session_id).state, PairingSessionState.EXPIRED)
            with self.assertRaises(PairingStateTransitionError):
                fx.pairing.approve_pairing(s2.session_id)

    def test_35_to_40_security_integration_no_secrets_and_shutdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _PairingFixture(tmp)
            nid, cand, cand_vault = fx.make_candidate("SecCheck-Wrk")
            s1, code1 = fx.pairing.create_pairing_invitation()
            chg1 = fx.pairing.request_challenge(cand.build_initiation_request(session_id=s1.session_id, bootstrap_code=code1))
            fx.pairing.submit_challenge_response(cand.sign_challenge(chg1))

            # #35 EmergencyStop blocks approval & cert issuance
            est = fx.auth.engine.emergency_stop
            est.trigger("Security emergency")
            try:
                with self.assertRaises(PairingApprovalDeniedError):
                    fx.pairing.approve_pairing(s1.session_id, actor="hub_user", workflow_confirmed=True)
            finally:
                est.reset()
            self.assertIsNone(fx.ca.get_public_certificate(nid))

            # #36 Voice-only / unconfirmed approval rejected; explicit workflow required
            with self.assertRaises(PairingApprovalDeniedError):
                fx.pairing.approve_pairing(s1.session_id, actor="hub_user", workflow_confirmed=False)
            with self.assertRaises(PairingApprovalDeniedError):
                fx.pairing.approve_pairing(s1.session_id, actor="hub_user", is_voice_only=True)

            # #38 & #39 Confirm zero plaintext secrets / private keys / raw codes / raw challenges in SQLite
            conn = fx.db.get_connection()
            try:
                rows = [dict(r) for r in conn.execute("SELECT * FROM pairing_sessions").fetchall()]
                dump = json.dumps(rows)
                self.assertNotIn(code1, dump)
                self.assertNotIn(chg1.challenge, dump)
                self.assertNotIn("PRIVATE KEY", dump)
            finally:
                conn.close()

            # #37 Audit events recorded & hash chain intact
            ok_chain, msg = fx.registry.audit_repo.verify_audit_chain()
            self.assertTrue(ok_chain, msg)

            # #40 Shutdown invalidates remaining pending sessions safely
            cancelled = fx.pairing.stop()
            self.assertEqual(cancelled, 1)
            self.assertEqual(fx.pairing.repo.get_session(s1.session_id).state, PairingSessionState.CANCELLED)

    def test_discovery_security_and_companion_ui_and_v4_to_v5_migration(self):
        # Discovery controls (7 tests in one deterministic suite)
        # 1. Disabled by default & wildcard / public bind rejected
        with self.assertRaises(DiscoveryError):
            DiscoveryConfig(enabled=False).validate()
        with self.assertRaises(DiscoveryError):
            DiscoveryConfig(enabled=True, bind_host="0.0.0.0").validate()
        with self.assertRaises(DiscoveryError):
            DiscoveryConfig(enabled=True, bind_host="::").validate()
        with self.assertRaises(DiscoveryError):
            DiscoveryConfig(enabled=True, bind_host="8.8.8.8", allow_lan_discovery=True, authorized_by="u").validate()
        with self.assertRaises(DiscoveryError):
            DiscoveryConfig(enabled=True, bind_host="192.168.1.10", allow_lan_discovery=False).validate()

        # 2. Loopback discovery: ads stay UNTRUSTED even if packet claims trust_state="TRUSTED"
        disc = ControlledDiscoveryService(
            DiscoveryConfig(enabled=True, bind_host="127.0.0.1", port=0, rate_limit_per_source=2, socket_timeout_seconds=0.1)
        )
        host, port = disc.start()
        try:
            cand_id = generate_device_uuid()
            ad = json.dumps(
                {
                    "node_id": cand_id,
                    "display_name": "LanNode",
                    "listen_port": 9443,
                    "trust_state": "TRUSTED",  # ignored!
                }
            ).encode("utf-8")
            rec = disc.ingest_advertisement(ad, source_ip="127.0.0.1", now_monotonic=10.0)
            self.assertIsNotNone(rec)
            self.assertEqual(rec.trust_state, DeviceTrustState.UNTRUSTED)

            # Malformed & oversized ads dropped safely
            self.assertIsNone(disc.ingest_advertisement(b"{bad", source_ip="127.0.0.2", now_monotonic=10.0))
            self.assertIsNone(disc.ingest_advertisement(b"x" * 3000, source_ip="127.0.0.3", now_monotonic=10.0))

            # Rate limiting kicks in after 2nd message in window
            self.assertIsNotNone(disc.ingest_advertisement(ad, source_ip="127.0.0.1", now_monotonic=10.1))
            self.assertIsNone(disc.ingest_advertisement(ad, source_ip="127.0.0.1", now_monotonic=10.2))
            self.assertGreaterEqual(disc.dropped_rate_limited, 1)

            # Network probe timeout returns False cleanly without blocking
            self.assertFalse(disc.send_loopback_probe_timeout_test("127.0.0.1", port, timeout=0.05))
        finally:
            disc.stop()
        self.assertFalse(disc.is_running)

        # SQLite v4 -> v5 migration & rollback & offline zero-worker UI rendering
        with tempfile.TemporaryDirectory() as tmp:
            v4_path = Path(tmp) / "v4_jarvis.db"
            conn = sqlite3.connect(str(v4_path))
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
                        schema_version INTEGER NOT NULL DEFAULT 4, registration_state TEXT NOT NULL,
                        trust_state TEXT NOT NULL, connection_state TEXT NOT NULL DEFAULT 'OFFLINE',
                        capabilities_hash TEXT NOT NULL DEFAULT '', metadata_json TEXT NOT NULL DEFAULT '{}',
                        last_seen_at TEXT, registered_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                        revoked_at TEXT, revoked_by TEXT NOT NULL DEFAULT '', revocation_reason TEXT NOT NULL DEFAULT ''
                    );
                    INSERT INTO schema_meta VALUES (4, '2026-12-18T00:00:00Z');
                    INSERT INTO notes (title, content, created_at, updated_at) VALUES ('V4Note', 'Survive v5 migration', '2026-12-18T00:00:00Z', '2026-12-18T00:00:00Z');
                    """
                )
            conn.close()

            # Rollback test first on copy
            rb_path = Path(tmp) / "v4_rb.db"
            rb_path.write_bytes(v4_path.read_bytes())
            with patch.object(DatabaseManager, "_apply_v5_migration_unlocked", side_effect=RuntimeError("Fault during v5")):
                with self.assertRaises(RuntimeError):
                    DatabaseManager(rb_path)
            c_rb = sqlite3.connect(str(rb_path))
            try:
                self.assertEqual(c_rb.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0], 4)
            finally:
                c_rb.close()

            # Real v4 -> current schema migration preserves v4 note & creates pre-migration backup
            mgr = DatabaseManager(v4_path)
            self.assertEqual(mgr.get_schema_version(), DatabaseManager.SCHEMA_VERSION)
            self.assertTrue((Path(tmp) / "backups" / f"pre_migrate_v4_to_v{DatabaseManager.SCHEMA_VERSION}.db").is_file())
            c_ok = mgr.get_connection()
            try:
                self.assertEqual(c_ok.execute("SELECT COUNT(*) FROM notes WHERE title='V4Note'").fetchone()[0], 1)
                self.assertEqual(
                    c_ok.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='pairing_sessions'").fetchone()[0],
                    1,
                )
            finally:
                c_ok.close()

            # Companion SecurityCenterDialog offscreen tab inspection + offline 0-worker JarvisAssistant
            _app = QApplication.instance() or QApplication(["-platform", "offscreen"])
            fx_ui = _PairingFixture(tmp + "_ui")
            _nid, cand_u, _ = fx_ui.make_candidate("UI-Candidate")
            su, cu = fx_ui.pairing.create_pairing_invitation()
            fx_ui.pairing.submit_challenge_response(
                cand_u.sign_challenge(
                    fx_ui.pairing.request_challenge(cand_u.build_initiation_request(session_id=su.session_id, bootstrap_code=cu))
                )
            )
            dlg = SecurityCenterDialog(
                fx_ui.auth,
                device_registry=fx_ui.registry,
                pairing_service=fx_ui.pairing,
            )
            self.assertTrue(hasattr(dlg, "pairing_table"))
            self.assertEqual(dlg.pairing_table.rowCount(), 1)
            self.assertEqual(dlg.pairing_table.item(0, 1).text(), "UI-Candidate")
            dlg.close()

            asst = JarvisAssistant(
                JarvisConfig(
                    environment="test",
                    data_dir=Path(tmp) / "asst",
                    llm_provider="mock",
                    tts_engine="mock",
                    memory_semantic_enabled=False,
                    n8n_enabled=False,
                )
            )
            try:
                self.assertIsNone(asst.pairing_service)
                self.assertIsNone(asst.discovery_service)
                self.assertEqual(asst.get_system_diagnostics()["subsystems"]["distributed"]["pending_pairing_approvals"], 0)
                self.assertTrue(bool(asst.process("what time is it").text))
            finally:
                asst.stop()


if __name__ == "__main__":
    unittest.main()
