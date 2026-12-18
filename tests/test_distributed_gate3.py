"""Phase T15 Gate 3 tests: Local CA, In-Memory mTLS 1.3 Transport, JARVIS-DIST/1.0 Protocol & Revocation."""

from __future__ import annotations

import logging
import socket
import struct
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from OpenSSL import SSL

from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant
from jarvis.distributed import (
    BoundedReplayProtector,
    CertificateExpiredError,
    CertificateRevokedError,
    CertificateValidationError,
    DeviceCompatibility,
    DeviceRegistry,
    DeviceTrustState,
    FramingError,
    LocalCertificateAuthority,
    MessageType,
    MtlsTransportServer,
    NodeRole,
    OversizedFrameError,
    PrivateKeyStorageError,
    ProtocolEnvelope,
    ProtocolError,
    ProtocolVersionError,
    ReplayDetectedError,
    SessionMessageAuthenticator,
    TransportConfig,
    TransportConfigurationError,
    TransportDisconnectedError,
    TransportLimits,
    TransportQueueFullError,
    TransportTimeoutError,
    build_mtls13_context,
    certificate_fingerprint_sha256,
    connect_mtls_client,
    create_device_identity,
    generate_device_uuid,
    read_framed_envelope,
)
from jarvis.distributed.transport.protocol import HEADER_STRUCT, MAX_FRAME_BYTES
from jarvis.integrations.credential_store import (
    CredentialBackend,
    DistributedCredentialStore,
    UnavailableCredentialBackend,
)
from jarvis.memory.database import DatabaseManager
from jarvis.security.authorization_service import CentralAuthorizationService


class _MockVaultBackend(CredentialBackend):
    """In-memory mock OS vault standing in for Win32 CredMgr in isolated automated tests."""

    def __init__(self) -> None:
        self._store: dict[str, str] = {}

    @property
    def backend_name(self) -> str:
        return "WindowsCredentialManager(Mocked)"

    def is_available(self) -> bool:
        return True

    def write_secret(self, target: str, secret_value: str) -> None:
        self._store[target] = secret_value

    def read_secret(self, target: str) -> str | None:
        return self._store.get(target)

    def delete_secret(self, target: str) -> bool:
        return self._store.pop(target, None) is not None


class _ClusterFixture:
    """Reusable deterministic offline Hub CA + DeviceRegistry + InMemory Credential Store fixture."""

    def __init__(self, tmpdir: str) -> None:
        self.root = Path(tmpdir)
        self.db = DatabaseManager(self.root / "jarvis.db")
        self.auth = CentralAuthorizationService(db=self.db)
        self.registry = DeviceRegistry(
            db=self.db,
            audit_repo=self.auth.repository,
            authorization_service=self.auth,
        )
        self.vault = _MockVaultBackend()
        self.cred_store = DistributedCredentialStore(backend=self.vault)

        self.hub_dev = create_device_identity(
            display_name="Primary-Hub",
            role=NodeRole.HUB,
            initial_trust_state=DeviceTrustState.PAIRING_PENDING,
        )
        self.registry.register_device(self.hub_dev)
        self.registry.update_trust_status(
            self.hub_dev.node_id,
            DeviceTrustState.TRUSTED,
            approved_by_workflow=True,
            approval_ref="hub_bootstrap",
        )
        self.hub_id = self.hub_dev.node_id
        self.cert_dir = self.root / "certs"
        self.ca = LocalCertificateAuthority(
            hub_id=self.hub_id,
            registry=self.registry,
            credential_store=self.cred_store,
            cert_dir=self.cert_dir,
        )
        self.ca.initialize_or_load_ca()
        self.ca.issue_device_certificate(self.hub_id)
        self.hub_bundle = self.ca.load_in_memory_identity_bundle(self.hub_id)

    def enroll_worker(self, name: str = "Worker-1", *, trust: bool = True, issue_cert: bool = True):
        wrk = create_device_identity(
            display_name=name,
            role=NodeRole.WORKER,
            initial_trust_state=DeviceTrustState.PAIRING_PENDING if trust else DeviceTrustState.UNTRUSTED,
        )
        self.registry.register_device(wrk)
        if trust:
            self.registry.update_trust_status(
                wrk.node_id,
                DeviceTrustState.TRUSTED,
                approved_by_workflow=True,
                approval_ref=f"pair_{name}",
            )
        if issue_cert:
            self.ca.issue_device_certificate(wrk.node_id)
            return wrk, self.ca.load_in_memory_identity_bundle(wrk.node_id)
        return wrk, None


def _build_rogue_ca_and_leaf(node_id: str, role: NodeRole, *, now: datetime | None = None):
    cur = now or datetime.now(timezone.utc)
    r_ca_key = ed25519.Ed25519PrivateKey.generate()
    r_ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Rogue-Unknown-CA")])
    r_ca_cert = (
        x509.CertificateBuilder()
        .subject_name(r_ca_name)
        .issuer_name(r_ca_name)
        .public_key(r_ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(cur - timedelta(minutes=5))
        .not_valid_after(cur + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(r_ca_key, None)
    )
    l_key = ed25519.Ed25519PrivateKey.generate()
    eku = ExtendedKeyUsageOID.SERVER_AUTH if role == NodeRole.HUB else ExtendedKeyUsageOID.CLIENT_AUTH
    l_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, node_id)]))
        .issuer_name(r_ca_name)
        .public_key(l_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(cur - timedelta(minutes=5))
        .not_valid_after(cur + timedelta(days=10))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([eku]), critical=False)
        .add_extension(
            x509.SubjectAlternativeName([x509.UniformResourceIdentifier(f"urn:jarvis:node:{node_id}")]),
            critical=False,
        )
        .sign(r_ca_key, None)
    )
    return r_ca_cert, l_cert, l_key


class TestCAAndCertificates(unittest.TestCase):
    """Covers #1-#7, #14, #16, #37, #38: CA lifecycle, key isolation, issuance, renewal & rotation."""

    def test_01_02_ca_generation_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _ClusterFixture(tmp)
            ca_cert = fx.ca.ca_certificate
            fx.ca.validate_ca_certificate(ca_cert)

            # Reject expired CA cert and non-CA leaf impersonating CA
            past = datetime.now(timezone.utc) + timedelta(days=fx.ca.ca_validity_days + 5)
            with self.assertRaises(CertificateExpiredError):
                fx.ca.validate_ca_certificate(ca_cert, now=past)
            with self.assertRaises(CertificateValidationError):
                fx.ca.validate_ca_certificate(fx.hub_bundle.certificate)

    def test_03_04_05_06_07_device_cert_issuance_key_nondisclosure_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _ClusterFixture(tmp)
            untrusted_wrk, _ = fx.enroll_worker("Untrusted-Lap", trust=False, issue_cert=False)
            # Reject cert issuance for non-trusted or nonexistent UUID
            with self.assertRaises(CertificateValidationError):
                fx.ca.issue_device_certificate(untrusted_wrk.node_id)
            with self.assertRaises(CertificateValidationError):
                fx.ca.issue_device_certificate(generate_device_uuid())

            # Trusted worker succeeds; private keys stay strictly inside mock vault (never in cert_dir or DB!)
            with self.assertLogs("jarvis.integrations.credential_store", level=logging.INFO) as cap_logs:
                wrk, wrk_bundle = fx.enroll_worker("Trusted-Lap", trust=True, issue_cert=True)

            assert wrk_bundle is not None
            self.assertNotIn("PRIVATE KEY", repr(wrk_bundle))
            self.assertEqual(
                fx.ca.verify_device_certificate(
                    wrk_bundle.certificate,
                    expected_node_id=wrk.node_id,
                    expected_role=NodeRole.WORKER,
                ),
                wrk.node_id,
            )

            # Check zero private keys in public cert directory or SQLite
            for p in fx.cert_dir.rglob("*"):
                if p.is_file():
                    self.assertNotIn("PRIVATE KEY", p.read_text(encoding="utf-8"))
            conn = fx.db.get_connection()
            try:
                rows = conn.execute("SELECT * FROM node_credentials_metadata").fetchall()
                joined_db = " ".join(str(dict(r)) for r in rows)
                self.assertNotIn("PRIVATE KEY", joined_db)
            finally:
                conn.close()
            self.assertNotIn("PRIVATE KEY", "\n".join(cap_logs.output))

            # Unavailable credential backend fails closed
            bad_ca = LocalCertificateAuthority(
                hub_id=generate_device_uuid(),
                registry=fx.registry,
                credential_store=DistributedCredentialStore(backend=UnavailableCredentialBackend()),
            )
            with self.assertRaises(Exception):
                bad_ca.initialize_or_load_ca()

    def test_14_16_37_38_expiry_mismatch_renewal_and_ca_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _ClusterFixture(tmp)
            wrk, old_bundle = fx.enroll_worker("Renew-Worker", trust=True, issue_cert=True)
            assert old_bundle is not None

            # Certificate expired check (#14)
            far_future = datetime.now(timezone.utc) + timedelta(days=365)
            with self.assertRaises(CertificateExpiredError):
                fx.ca.verify_device_certificate(old_bundle.certificate, now=far_future)

            # Certificate-to-node mismatch (#16)
            with self.assertRaises(CertificateValidationError):
                fx.ca.verify_device_certificate(
                    old_bundle.certificate,
                    expected_node_id=generate_device_uuid(),
                )

            # Certificate renewal (#37) supersedes old fingerprint and issues fresh valid cert
            old_fp = old_bundle.fingerprint_sha256
            new_cert = fx.ca.renew_device_certificate(wrk.node_id)
            new_fp = certificate_fingerprint_sha256(new_cert)
            self.assertNotEqual(old_fp, new_fp)
            with self.assertRaises(CertificateRevokedError):
                fx.ca.verify_device_certificate(old_bundle.certificate)
            self.assertEqual(fx.ca.verify_device_certificate(new_cert), wrk.node_id)

            # CA rotation (#38) preserves overlap bundle cleanly + detached HMAC key rotation
            old_ca_fp = certificate_fingerprint_sha256(fx.ca.ca_certificate)
            plan = fx.ca.rotate_ca(keep_previous_overlap=True)
            self.assertEqual(plan.previous_ca_fingerprint, old_ca_fp)
            self.assertNotEqual(plan.active_ca_fingerprint, old_ca_fp)
            self.assertEqual(len(fx.ca.trusted_ca_bundle), 2)
            # Worker cert issued under previous CA still validates during transition overlap!
            self.assertEqual(fx.ca.verify_device_certificate(new_cert), wrk.node_id)

            # Detached SessionMessageAuthenticator uses constant-time HMAC & rotates keys
            mac1 = SessionMessageAuthenticator.generate_ephemeral()
            mac2 = SessionMessageAuthenticator.generate_ephemeral()
            tag = mac1.compute_tag(b"canonical-payload")
            self.assertTrue(mac1.verify_tag(b"canonical-payload", tag))
            self.assertFalse(mac2.verify_tag(b"canonical-payload", tag))


class TestProtocolCodecAndReplay(unittest.TestCase):
    """Covers #18-#29: framing, partial reads, oversized headers, bad JSON/fields/version/payloads & replay."""

    def test_18_to_29_framing_validation_and_replay_guards(self):
        hub_id = generate_device_uuid()
        wrk_id = generate_device_uuid()

        env = ProtocolEnvelope.create(
            message_type=MessageType.PING,
            sender_node_id=wrk_id,
            recipient_node_id=hub_id,
            sequence_no=1,
            payload={"uptime_s": 120},
        )
        frame = env.encode_frame()
        # #18 Full framing roundtrip + #19 slow chunked / partial stream reader
        offset = 0

        def _chunked_read(n: int) -> bytes:
            nonlocal offset
            if offset >= len(frame):
                return b""
            # Return exact bytes (simulating reassembly across chunks)
            out = frame[offset : offset + n]
            offset += len(out)
            return out

        decoded = read_framed_envelope(_chunked_read, expected_recipient=hub_id, expected_sender=wrk_id)
        self.assertEqual(decoded.message_id, env.message_id)
        self.assertEqual(decoded.payload["uptime_s"], 120)

        # Partial truncated body fails cleanly (#19)
        bad_header_plus_short = HEADER_STRUCT.pack(100) + b'{"partial":'
        pos = 0

        def _short_read(n: int) -> bytes:
            nonlocal pos
            out = bad_header_plus_short[pos : pos + n]
            pos += len(out)
            return out

        with self.assertRaises(FramingError):
            read_framed_envelope(_short_read)

        # Oversized frame rejected immediately from 4-byte header BEFORE body read (#20)
        body_read_called = False

        def _oversized_read(n: int) -> bytes:
            nonlocal body_read_called
            if n == 4:
                return HEADER_STRUCT.pack(MAX_FRAME_BYTES + 1)
            body_read_called = True
            return b""

        with self.assertRaises(OversizedFrameError):
            read_framed_envelope(_oversized_read)
        self.assertFalse(body_read_called)

        # Invalid JSON (#21)
        with self.assertRaises(ProtocolError):
            ProtocolEnvelope.decode_json_bytes(b"{not valid json")

        # Missing fields (#22)
        with self.assertRaises(ProtocolError):
            ProtocolEnvelope.decode_json_bytes(b'{"protocol_version":"1.0"}')

        # Invalid protocol version (#23)
        bad_ver_dict = env.to_dict()
        bad_ver_dict["protocol_version"] = "9.0"
        with self.assertRaises(ProtocolVersionError):
            ProtocolEnvelope.decode_json_bytes(str(bad_ver_dict).replace("'", '"').encode("utf-8"))

        # Expired message (#24)
        old_time = datetime.now(timezone.utc) - timedelta(hours=1)
        exp_env = ProtocolEnvelope.create(
            message_type=MessageType.PING,
            sender_node_id=wrk_id,
            recipient_node_id=hub_id,
            sequence_no=2,
            now=old_time,
            ttl_seconds=10.0,
        )
        with self.assertRaises(ProtocolError):
            ProtocolEnvelope.decode_json_bytes(exp_env.encode_json_bytes())

        # Replay nonce (#25), duplicate message_id (#26), and out-of-order sequence (#27)
        rp = BoundedReplayProtector()
        rp.verify_and_record(env)
        with self.assertRaises(ReplayDetectedError):
            rp.verify_and_record(env)  # same nonce + message_id

        # Non-monotonic sequence number with fresh nonce/message_id
        rollback_env = ProtocolEnvelope.create(
            message_type=MessageType.PING,
            sender_node_id=wrk_id,
            recipient_node_id=hub_id,
            sequence_no=1,
        )
        with self.assertRaises(ReplayDetectedError):
            rp.verify_and_record(rollback_env)

        # Invalid recipient (#28)
        with self.assertRaises(ProtocolError):
            ProtocolEnvelope.decode_json_bytes(frame[4:], expected_recipient=generate_device_uuid())

        # Malformed / dangerous payloads rejected (#29)
        for bad_payload in (
            {"shell_command": "calc"},
            {"note": "powershell -enc SQBFAFgA"},
            {"script": "eval('__import__(\"os\")')"},
            {"a": {"b": {"c": {"d": {"e": {"f": {"g": {"too_deep": 1}}}}}}}},
        ):
            with self.assertRaises(ProtocolError):
                ProtocolEnvelope.create(
                    message_type=MessageType.PING,
                    sender_node_id=wrk_id,
                    recipient_node_id=hub_id,
                    sequence_no=3,
                    payload=bad_payload,
                )


class TestMutualTls13TransportAndRevocation(unittest.TestCase):
    """Covers #8-#13, #15, #17, #30-#36: mTLS 1.3 loopback, attacks, revocation, timeouts & concurrency."""

    def test_08_09_listener_safety_and_tls13_enforcement(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _ClusterFixture(tmp)
            # Disabled by default
            with self.assertRaises(TransportConfigurationError):
                TransportConfig(enabled=False).validate_listener()
            # Wildcard 0.0.0.0 prohibited
            with self.assertRaises(TransportConfigurationError):
                TransportConfig(enabled=True, host="0.0.0.0").validate_listener()
            # Unapproved LAN exposure prohibited
            with self.assertRaises(TransportConfigurationError):
                TransportConfig(enabled=True, host="192.168.1.50", allow_lan_exposure=False).validate_listener()
            # Public IP prohibited even with allow_lan_exposure
            with self.assertRaises(TransportConfigurationError):
                TransportConfig(
                    enabled=True, host="8.8.8.8", allow_lan_exposure=True, lan_authorized_by="user"
                ).validate_listener()

            ctx = build_mtls13_context(fx.hub_bundle)
            self.assertIsInstance(ctx, SSL.Context)

    def test_10_11_12_13_15_17_31_33_35_36_mtls_handshake_attacks_and_live_revocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _ClusterFixture(tmp)
            wrk1, wrk1_bundle = fx.enroll_worker("Wrk-Alpha", trust=True, issue_cert=True)
            wrk2, wrk2_bundle = fx.enroll_worker("Wrk-Beta", trust=True, issue_cert=True)
            assert wrk1_bundle is not None and wrk2_bundle is not None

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
            )
            host, port = server.start()
            try:
                # #10 Successful mutual TLS 1.3 authentication & PING/PONG + HEARTBEAT
                ch1 = connect_mtls_client(
                    host=host,
                    port=port,
                    identity=wrk1_bundle,
                    ca=fx.ca,
                    registry=fx.registry,
                    expected_server_node_id=fx.hub_id,
                )
                self.assertEqual(ch1.protocol_version_name, "TLSv1.3")
                ch1.send_message(MessageType.PING, {"status": "healthy"})
                pong = ch1.receive_envelope(timeout=3.0)
                self.assertEqual(pong.message_type, MessageType.PONG)

                ch1.send_message(MessageType.HEARTBEAT, {"queue_depth": 0})
                hb_ack = ch1.receive_envelope(timeout=3.0)
                self.assertEqual(hb_ack.message_type, MessageType.HEARTBEAT_ACK)

                # #17 Established-session revocation enforcement!
                # First wait briefly so server-side session registration is settled, then revoke mid-session.
                deadline = time.monotonic() + 2.0
                while server.active_session_count() < 1 and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(server.active_session_count(), 1)
                pre_revoke_accepted = server.accepted_messages

                fx.ca.revoke_device_certificate(wrk1.node_id, reason="Mid-session compromise")
                closed_cnt = server.enforce_revocation_for_node(wrk1.node_id, reason="Compromised")
                self.assertEqual(closed_cnt, 1)

                # Even if client tries sending over old handle and reading response, zero further messages are accepted
                with self.assertRaises((CertificateRevokedError, TransportDisconnectedError, CertificateValidationError)):
                    ch1.send_message(MessageType.PING, {"after": "revoke"})
                    ch1.receive_envelope(timeout=2.0)
                self.assertEqual(server.accepted_messages, pre_revoke_accepted)
                ch1.close()

                # Also verify passive revocation without manual enforce_revocation_for_node:
                # open session on wrk_temp -> revoke in registry only -> next frame is rejected by Hub server!
                wrk_passive, wrk_passive_bundle = fx.enroll_worker("Wrk-PassiveRev", trust=True, issue_cert=True)
                assert wrk_passive_bundle is not None
                ch_p = connect_mtls_client(
                    host=host,
                    port=port,
                    identity=wrk_passive_bundle,
                    ca=fx.ca,
                    registry=fx.registry,
                    expected_server_node_id=fx.hub_id,
                )
                ch_p.send_message(MessageType.PING, {"before": "revoke"})
                self.assertEqual(ch_p.receive_envelope(timeout=2.0).message_type, MessageType.PONG)
                pre_p_accepted = server.accepted_messages
                fx.registry.revoke_device(wrk_passive.node_id, actor="hub_user", reason="Revoked passive check")
                with self.assertRaises((CertificateRevokedError, TransportDisconnectedError, CertificateValidationError)):
                    ch_p.send_message(MessageType.PING, {"after": "passive_revoke"})
                    ch_p.receive_envelope(timeout=2.0)
                self.assertEqual(server.accepted_messages, pre_p_accepted)
                ch_p.close()

                # #15 Revoked device cannot open a new mTLS connection
                with self.assertRaises((CertificateRevokedError, CertificateValidationError)):
                    connect_mtls_client(
                        host=host,
                        port=port,
                        identity=wrk1_bundle,
                        ca=fx.ca,
                        registry=fx.registry,
                    )

                # #11 Unknown CA client rejected by Hub listener
                rogue_ca, rogue_cert, rogue_key = _build_rogue_ca_and_leaf(
                    wrk2.node_id, NodeRole.WORKER
                )
                rogue_bundle = type(wrk2_bundle)(
                    hub_id=fx.hub_id,
                    node_id=wrk2.node_id,
                    role=NodeRole.WORKER,
                    certificate=rogue_cert,
                    private_key=rogue_key,
                    trusted_ca_certificates=(fx.ca.ca_certificate, rogue_ca),
                    fingerprint_sha256=certificate_fingerprint_sha256(rogue_cert),
                )
                with self.assertRaises((CertificateValidationError, TransportDisconnectedError)):
                    c_rogue = connect_mtls_client(
                        host=host,
                        port=port,
                        identity=rogue_bundle,
                        ca=fx.ca,
                        registry=fx.registry,
                    )
                    # If server rejects post-handshake, send/recv raises
                    c_rogue.send_message(MessageType.PING, {})
                    c_rogue.receive_envelope(timeout=1.5)
                    c_rogue.close()

                # #13 Server identity mismatch rejected on worker connect
                with self.assertRaises(CertificateValidationError):
                    connect_mtls_client(
                        host=host,
                        port=port,
                        identity=wrk2_bundle,
                        ca=fx.ca,
                        registry=fx.registry,
                        expected_server_node_id=generate_device_uuid(),
                    )

                # #12 Invalid client certificate (no client cert offered to TLSv1.3 Hub listener) rejected
                anon_sock = socket.create_connection((host, port), timeout=3.0)
                try:
                    anon_ctx = SSL.Context(SSL.TLS_METHOD)
                    anon_ctx.set_min_proto_version(SSL.TLS1_3_VERSION)
                    anon_ctx.set_max_proto_version(SSL.TLS1_3_VERSION)
                    anon_tls = SSL.Connection(anon_ctx, anon_sock)
                    anon_tls.set_connect_state()
                    # TLS 1.3 server rejects missing client cert during post-handshake / first read
                    try:
                        anon_tls.do_handshake()
                        anon_tls.sendall(b"\x00\x00\x00\x04test")
                        data = anon_tls.recv(1024)
                        self.assertEqual(data, b"")
                    except (SSL.Error, OSError):
                        pass
                finally:
                    anon_sock.close()

                # #35 Concurrent client connections with distinct trusted workers
                wrk3, wrk3_bundle = fx.enroll_worker("Wrk-Gamma", trust=True, issue_cert=True)
                assert wrk3_bundle is not None
                ok_concurrent: list[bool] = []
                lock = threading.Lock()
                barrier = threading.Barrier(2)

                def _concurrent_ping(bundle):
                    barrier.wait()
                    ch = connect_mtls_client(
                        host=host,
                        port=port,
                        identity=bundle,
                        ca=fx.ca,
                        registry=fx.registry,
                        expected_server_node_id=fx.hub_id,
                    )
                    try:
                        ch.send_message(MessageType.PING, {"concurrent": True})
                        resp = ch.receive_envelope(timeout=3.0)
                        with lock:
                            ok_concurrent.append(resp.message_type == MessageType.PONG)
                    finally:
                        ch.close()

                t1 = threading.Thread(target=_concurrent_ping, args=(wrk2_bundle,))
                t2 = threading.Thread(target=_concurrent_ping, args=(wrk3_bundle,))
                t1.start()
                t2.start()
                t1.join(timeout=8)
                t2.join(timeout=8)
                self.assertEqual(ok_concurrent, [True, True])
            finally:
                server.stop()  # #33 Graceful idempotent shutdown
                server.stop()

            self.assertFalse(server.is_running)
            # #36 Security audit chain intact
            ok_chain, msg = fx.registry.audit_repo.verify_audit_chain()
            self.assertTrue(ok_chain, msg)

    def test_30_32_timeouts_queue_exhaustion_and_connection_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _ClusterFixture(tmp)
            wrk, wrk_bundle = fx.enroll_worker("Limit-Wrk", trust=True, issue_cert=True)
            assert wrk_bundle is not None

            # Silent non-TLS TCP blackhole triggers handshake timeout cleanly (#30)
            hole = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            hole.bind(("127.0.0.1", 0))
            hole.listen(1)
            h_port = hole.getsockname()[1]

            def _accept_and_stall():
                c, _ = hole.accept()
                try:
                    time.sleep(0.35)
                finally:
                    c.close()

            st = threading.Thread(target=_accept_and_stall, daemon=True)
            st.start()
            with self.assertRaises((TransportTimeoutError, CertificateValidationError, TransportDisconnectedError)):
                connect_mtls_client(
                    host="127.0.0.1",
                    port=h_port,
                    identity=wrk_bundle,
                    ca=fx.ca,
                    registry=fx.registry,
                    limits=TransportLimits(handshake_timeout_seconds=0.15, connect_timeout_seconds=1.0),
                )
            st.join(timeout=2)
            hole.close()

            # Concurrency cap enforcement: max_concurrent_connections=1 rejects 2nd concurrent connection
            limit_cfg = TransportConfig(
                enabled=True,
                host="127.0.0.1",
                port=0,
                limits=TransportLimits(max_concurrent_connections=1, max_send_queue_size=2),
            )
            wrk_extra, wrk_extra_bundle = fx.enroll_worker("Limit-Wrk-2", trust=True, issue_cert=True)
            assert wrk_extra_bundle is not None
            srv_lim = MtlsTransportServer(
                config=limit_cfg,
                identity=fx.hub_bundle,
                ca=fx.ca,
                registry=fx.registry,
            )
            l_host, l_port = srv_lim.start()
            try:
                ch_hold = connect_mtls_client(
                    host=l_host,
                    port=l_port,
                    identity=wrk_bundle,
                    ca=fx.ca,
                    registry=fx.registry,
                    limits=limit_cfg.limits,
                )
                ch_hold.send_message(MessageType.PING, {"hold": True})
                self.assertEqual(ch_hold.receive_envelope(timeout=2.0).message_type, MessageType.PONG)
                deadline_cap = time.monotonic() + 2.0
                while srv_lim.active_session_count() < 1 and time.monotonic() < deadline_cap:
                    time.sleep(0.02)
                with self.assertRaises((TransportDisconnectedError, CertificateValidationError, TransportTimeoutError)):
                    ch_2 = connect_mtls_client(
                        host=l_host,
                        port=l_port,
                        identity=wrk_extra_bundle,
                        ca=fx.ca,
                        registry=fx.registry,
                        limits=TransportLimits(handshake_timeout_seconds=0.5),
                    )
                    ch_2.send_message(MessageType.PING, {})
                    ch_2.receive_envelope(timeout=0.5)
                    ch_2.close()
                ch_hold.close()
            finally:
                srv_lim.stop()

            # Queue exhaustion (#32) & max_concurrent_connections=1 enforcement
            cfg = TransportConfig(
                enabled=True,
                host="127.0.0.1",
                port=0,
                limits=TransportLimits(max_concurrent_connections=1, max_send_queue_size=2),
            )
            server = MtlsTransportServer(
                config=cfg,
                identity=fx.hub_bundle,
                ca=fx.ca,
                registry=fx.registry,
            )
            host, port = server.start()
            try:
                ch = connect_mtls_client(
                    host=host,
                    port=port,
                    identity=wrk_bundle,
                    ca=fx.ca,
                    registry=fx.registry,
                    limits=cfg.limits,
                )
                env1 = ProtocolEnvelope.create(
                    message_type=MessageType.PING,
                    sender_node_id=wrk.node_id,
                    recipient_node_id=fx.hub_id,
                    sequence_no=1,
                )
                env2 = ProtocolEnvelope.create(
                    message_type=MessageType.PING,
                    sender_node_id=wrk.node_id,
                    recipient_node_id=fx.hub_id,
                    sequence_no=2,
                )
                env3 = ProtocolEnvelope.create(
                    message_type=MessageType.PING,
                    sender_node_id=wrk.node_id,
                    recipient_node_id=fx.hub_id,
                    sequence_no=3,
                )
                ch.enqueue_outbound(env1)
                ch.enqueue_outbound(env2)
                with self.assertRaises(TransportQueueFullError):
                    ch.enqueue_outbound(env3)
                ch.close()
            finally:
                server.stop()

    def test_34_offline_hub_operation_with_transport_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = JarvisConfig(
                environment="test",
                data_dir=Path(tmp),
                llm_provider="mock",
                memory_semantic_enabled=False,
                n8n_enabled=False,
                distributed_transport_enabled=False,
            )
            assistant = JarvisAssistant(cfg)
            try:
                self.assertIsNone(assistant.distributed_transport_server)
                diag = assistant.get_system_diagnostics()
                self.assertFalse(diag["subsystems"]["distributed"]["transport_running"])
                self.assertEqual(diag["subsystems"]["distributed"]["active_sessions"], 0)
                reply = assistant.process("what time is it")
                self.assertTrue(bool(reply.text))
            finally:
                assistant.stop()


if __name__ == "__main__":
    unittest.main()
