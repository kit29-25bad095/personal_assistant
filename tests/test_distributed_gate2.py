"""Phase T15 Gate 2 tests: Device Identity, Credential Abstraction, DeviceRegistry & SQLite v3 -> v4 Migration."""

from __future__ import annotations

import logging
import os
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant
from jarvis.distributed import (
    MAX_CAPABILITIES_PER_DEVICE,
    DeviceCapability,
    DeviceCompatibility,
    DeviceConnectionState,
    DeviceCredentialMetadata,
    DeviceMetadata,
    DeviceNotFoundError,
    DeviceRegistrationState,
    DeviceRegistry,
    DeviceRevokedError,
    DeviceTrustState,
    DuplicateDeviceError,
    InvalidCapabilityError,
    InvalidDeviceIdentityError,
    NodeRole,
    RegistryCapacityExceededError,
    UnauthorizedTrustTransitionError,
    create_device_identity,
    generate_device_uuid,
    is_valid_device_uuid,
)
from jarvis.integrations.credential_store import (
    CredentialBackend,
    DistributedCredentialStore,
    EphemeralTestCredentialBackend,
    UnavailableCredentialBackend,
    WindowsCredentialManagerBackend,
    redact_secrets_recursive,
)
from jarvis.integrations.exceptions import CredentialStoreError, CredentialStoreUnavailableError
from jarvis.memory.database import DatabaseManager, IncompatibleSchemaError
from jarvis.memory.repository import MemoryRepository
from jarvis.security.authorization_service import CentralAuthorizationService
from jarvis.security.security_repository import SecurityRepository


class _MockWindowsCredentialBackend(CredentialBackend):
    """Deterministic in-memory mock standing in for Win32 WindowsCredentialManagerBackend."""

    def __init__(self) -> None:
        self._vault: dict[str, str] = {}

    @property
    def backend_name(self) -> str:
        return "WindowsCredentialManager(Mocked)"

    def is_available(self) -> bool:
        return True

    def write_secret(self, target: str, secret_value: str) -> None:
        self._vault[target] = secret_value

    def read_secret(self, target: str) -> str | None:
        return self._vault.get(target)

    def delete_secret(self, target: str) -> bool:
        return self._vault.pop(target, None) is not None


class TestDistributedIdentityAndCredentials(unittest.TestCase):
    """Covers device UUIDs, validation, capabilities, credential store contract & redaction."""

    def test_01_device_uuid_creation(self):
        uuids = {generate_device_uuid() for _ in range(50)}
        self.assertEqual(len(uuids), 50)
        for uid in uuids:
            self.assertTrue(is_valid_device_uuid(uid), f"Invalid UUIDv4 generated: {uid}")
        self.assertFalse(is_valid_device_uuid("not-a-uuid"))
        self.assertFalse(is_valid_device_uuid("00000000-0000-1000-8000-000000000000"))  # v1, not v4

    def test_02_device_identity_validation(self):
        uid = generate_device_uuid()
        # Reject invalid control characters and embedded secret strings in metadata
        bad_meta = DeviceMetadata(display_name="Laptop\x00Evil")
        with self.assertRaises(InvalidDeviceIdentityError):
            bad_meta.validate()

        secret_meta = DeviceMetadata(
            display_name="Worker-A",
            custom_labels={"token_hint": "sk-proj-1234567890abcdefghijklmnop"},
        )
        with self.assertRaises(InvalidDeviceIdentityError):
            secret_meta.validate()

        # Reject invalid protocol compatibility window
        bad_compat = DeviceCompatibility(protocol_version="2.0", min_protocol_version="1.0", max_protocol_version="1.5")
        with self.assertRaises(InvalidDeviceIdentityError):
            bad_compat.validate()

        good_compat = DeviceCompatibility(protocol_version="1.0", min_protocol_version="1.0", max_protocol_version="1.2")
        self.assertTrue(good_compat.is_compatible_with("1.0"))
        self.assertFalse(good_compat.is_compatible_with("2.0"))

        dev = create_device_identity(display_name="Workstation-1", node_id=uid)
        dev.validate()

    def test_08_capability_validation(self):
        # Valid capabilities pass
        valid_caps = [
            DeviceCapability(name="system.vitals", version="1.0.0", risk_tier="READ_ONLY", requires_local_approval=False),
            DeviceCapability(name="app.launch", version="1.1.0", risk_tier="MEDIUM", requires_local_approval=True),
        ]
        dev = create_device_identity(display_name="CapWorker", capabilities=valid_caps)
        self.assertEqual(len(dev.capabilities), 2)

        # Forbidden arbitrary shell / script capabilities fail closed
        for bad_name in ("shell", "powershell", "win_powershell", "bash_exec", "cmd", "eval"):
            with self.assertRaises(InvalidCapabilityError):
                create_device_identity(
                    display_name="BadCapWorker",
                    capabilities=[DeviceCapability(name=bad_name)],
                )

        # Duplicate capability name and exceeding cap ceiling fail closed
        with self.assertRaises(InvalidCapabilityError):
            create_device_identity(
                display_name="DupCaps",
                capabilities=[DeviceCapability(name="app.open"), DeviceCapability(name="app.open")],
            )
        too_many = [DeviceCapability(name=f"sensor.metric_{i}") for i in range(MAX_CAPABILITIES_PER_DEVICE + 1)]
        with self.assertRaises(InvalidCapabilityError):
            create_device_identity(display_name="TooManyCaps", capabilities=too_many)

    def test_14_credential_backend_interface(self):
        mock_backend = _MockWindowsCredentialBackend()
        store = DistributedCredentialStore(backend=mock_backend)
        hub_id = generate_device_uuid()
        node_id = generate_device_uuid()

        self.assertTrue(store.is_secure_store_available)
        ref = store.store_node_secret(hub_id, node_id, "device_private_key", "super-opaque-key-material-value")
        expected_target = f"JARVIS_DISTRIBUTED:{hub_id}:{node_id}:device_private_key"
        self.assertEqual(ref.target_name, expected_target)
        self.assertNotIn("super-opaque-key-material-value", repr(ref))
        self.assertNotIn("super-opaque-key-material-value", str(ref.to_dict()))

        self.assertTrue(store.has_node_secret(hub_id, node_id, "device_private_key"))
        self.assertEqual(store.get_node_secret(hub_id, node_id, "device_private_key"), "super-opaque-key-material-value")

        store.update_node_secret(hub_id, node_id, "device_private_key", "rotated-key-material-value")
        self.assertEqual(store.get_node_secret(hub_id, node_id, "device_private_key"), "rotated-key-material-value")

        self.assertTrue(store.delete_node_secret(hub_id, node_id, "device_private_key"))
        self.assertFalse(store.has_node_secret(hub_id, node_id, "device_private_key"))

        # Reject invalid target scoping (path traversal or unknown secret_kind)
        with self.assertRaises(CredentialStoreError):
            store.store_node_secret("../bad", node_id, "device_private_key", "abc")
        with self.assertRaises(CredentialStoreError):
            store.store_node_secret(hub_id, node_id, "arbitrary_secret_kind", "abc")

        # Verify default WindowsCredentialManagerBackend type check on Windows without mutating real CredMgr
        default_store = DistributedCredentialStore()
        self.assertIsInstance(default_store.backend, WindowsCredentialManagerBackend)

    def test_15_credential_storage_unavailable_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            before_files = list(Path(tmp).rglob("*"))
            store = DistributedCredentialStore(backend=UnavailableCredentialBackend())
            self.assertFalse(store.is_secure_store_available)
            hub_id = generate_device_uuid()
            node_id = generate_device_uuid()

            with self.assertRaises(CredentialStoreUnavailableError):
                store.store_node_secret(hub_id, node_id, "device_private_key", "must-not-write-plaintext")
            with self.assertRaises(CredentialStoreUnavailableError):
                store.get_node_secret(hub_id, node_id, "device_private_key")
            with self.assertRaises(CredentialStoreUnavailableError):
                store.delete_node_secret(hub_id, node_id, "device_private_key")

            # Confirm zero plaintext fallback files written
            self.assertEqual(list(Path(tmp).rglob("*")), before_files)

    def test_16_secret_redaction_and_log_safety(self):
        secret_pem = "-----BEGIN PRIVATE KEY-----\nMIIEvAIBADANBgkqhkiG9w0BAQEFAASCBKY=\n-----END PRIVATE KEY-----"
        redacted = redact_secrets_recursive(
            {
                "node_id": "n1",
                "private_key": "raw-secret",
                "signing_key": "hmac-123",
                "nested": {"authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.abcdef.123456"},
            }
        )
        self.assertEqual(redacted["private_key"], "[REDACTED]")
        self.assertEqual(redacted["signing_key"], "[REDACTED]")
        self.assertEqual(redacted["nested"]["authorization"], "[REDACTED]")

        store = DistributedCredentialStore(backend=EphemeralTestCredentialBackend())
        hub_id = generate_device_uuid()
        node_id = generate_device_uuid()
        with self.assertLogs("jarvis.integrations.credential_store", level=logging.INFO) as captured:
            store.store_node_secret(hub_id, node_id, "device_private_key", secret_pem)
        joined_logs = "\n".join(captured.output)
        self.assertNotIn("MIIEvAIBADANBgkqhkiG9w0BAQEFAASCBKY", joined_logs)
        self.assertNotIn("BEGIN PRIVATE KEY", joined_logs)


class TestDeviceRegistryAndSecurity(unittest.TestCase):
    """Covers DeviceRegistry lifecycle, trust enforcement, revocation, removal, FK, concurrency & auditing."""

    def _make_registry(self, tmpdir: str, *, max_devices: int = 16) -> tuple[DatabaseManager, DeviceRegistry]:
        db = DatabaseManager(Path(tmpdir) / "jarvis.db")
        auth = CentralAuthorizationService(db=db)
        reg = DeviceRegistry(
            db=db,
            audit_repo=auth.repository,
            authorization_service=auth,
            max_registered_devices=max_devices,
        )
        return db, reg

    def test_03_04_initial_untrusted_and_duplicate_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            _db, reg = self._make_registry(tmp)
            dev = create_device_identity(display_name="Node-Alpha", initial_trust_state=DeviceTrustState.UNTRUSTED)
            stored = reg.register_device(dev)
            self.assertEqual(stored.registration_state, DeviceRegistrationState.REGISTERED)
            self.assertEqual(stored.trust_state, DeviceTrustState.UNTRUSTED)
            self.assertEqual(stored.connection_state, DeviceConnectionState.UNTRUSTED)

            # Duplicate ID must be rejected
            with self.assertRaises(DuplicateDeviceError):
                reg.register_device(create_device_identity(display_name="Node-Dup", node_id=dev.node_id))

            # Attempting initial TRUSTED state at construction or registration is blocked
            with self.assertRaises(UnauthorizedTrustTransitionError):
                create_device_identity(display_name="AutoTrust", initial_trust_state=DeviceTrustState.TRUSTED)
            forged = create_device_identity(display_name="ForgedTrust")
            forged.trust_state = DeviceTrustState.TRUSTED
            with self.assertRaises(UnauthorizedTrustTransitionError):
                reg.register_device(forged)

    def test_05_06_explicit_trust_transition_and_unauthorized_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            _db, reg = self._make_registry(tmp)
            dev = reg.register_device(create_device_identity(display_name="Laptop-2"))

            # Direct UNTRUSTED -> TRUSTED shortcut rejected even with workflow flag
            with self.assertRaises(UnauthorizedTrustTransitionError):
                reg.update_trust_status(
                    dev.node_id,
                    DeviceTrustState.TRUSTED,
                    approved_by_workflow=True,
                    approval_ref="pair_001",
                )

            # Valid step: UNTRUSTED -> PAIRING_PENDING
            pending = reg.update_trust_status(dev.node_id, DeviceTrustState.PAIRING_PENDING, actor="hub_user")
            self.assertEqual(pending.trust_state, DeviceTrustState.PAIRING_PENDING)

            # Missing workflow approval, worker actor, or active EmergencyStop must fail closed
            with self.assertRaises(UnauthorizedTrustTransitionError):
                reg.update_trust_status(dev.node_id, DeviceTrustState.TRUSTED, approved_by_workflow=False)
            with self.assertRaises(UnauthorizedTrustTransitionError):
                reg.update_trust_status(
                    dev.node_id,
                    DeviceTrustState.TRUSTED,
                    actor="worker_remote",
                    approved_by_workflow=True,
                    approval_ref="pair_002",
                )

            # EmergencyStop integration (T11) blocks trust promotion even with approval_ref
            est = getattr(reg.authorization_service.engine, "emergency_stop", None)
            if est is not None:
                est.trigger("Test freeze")
                try:
                    with self.assertRaises(UnauthorizedTrustTransitionError):
                        reg.update_trust_status(
                            dev.node_id,
                            DeviceTrustState.TRUSTED,
                            actor="hub_user",
                            approved_by_workflow=True,
                            approval_ref="pair_002",
                        )
                finally:
                    est.reset()

            # Approved Hub workflow grants TRUSTED
            trusted = reg.update_trust_status(
                dev.node_id,
                DeviceTrustState.TRUSTED,
                actor="hub_user",
                reason="Interactive user paired",
                approved_by_workflow=True,
                approval_ref="pair_002",
            )
            self.assertEqual(trusted.trust_state, DeviceTrustState.TRUSTED)
            self.assertTrue(trusted.is_trusted)

    def test_07_09_10_metadata_capability_updates_lookup_and_listing(self):
        with tempfile.TemporaryDirectory() as tmp:
            _db, reg = self._make_registry(tmp)
            hub = reg.register_device(create_device_identity(display_name="Primary-Hub", role=NodeRole.HUB))
            w1 = reg.register_device(
                create_device_identity(
                    display_name="Worker-One",
                    role=NodeRole.WORKER,
                    capabilities=[DeviceCapability(name="system.vitals", risk_tier="READ_ONLY", requires_local_approval=False)],
                )
            )
            updated = reg.update_metadata(
                w1.node_id,
                DeviceMetadata(display_name="Worker-One-Renamed", platform="Windows", custom_labels={"room": "office"}),
            )
            self.assertEqual(updated.metadata.display_name, "Worker-One-Renamed")
            self.assertEqual(updated.trust_state, DeviceTrustState.UNTRUSTED)  # Metadata never escalates trust

            updated_caps = reg.update_capabilities(
                w1.node_id,
                [
                    DeviceCapability(name="system.vitals", risk_tier="READ_ONLY", requires_local_approval=False),
                    DeviceCapability(name="app.launch", risk_tier="MEDIUM", requires_local_approval=True),
                ],
            )
            self.assertEqual(len(updated_caps.capabilities), 2)
            self.assertEqual(updated_caps.trust_state, DeviceTrustState.UNTRUSTED)

            fetched = reg.get_device(w1.node_id)
            self.assertIsNotNone(fetched)
            self.assertEqual(fetched.metadata.custom_labels["room"], "office")

            ok_reg, _ = reg.verify_registration(w1.node_id, require_trusted=False)
            self.assertTrue(ok_reg)
            ok_trusted, reason_trusted = reg.verify_registration(w1.node_id, require_trusted=True)
            self.assertFalse(ok_trusted)
            self.assertIn("UNTRUSTED", reason_trusted)

            self.assertEqual(len(reg.list_devices()), 2)
            self.assertEqual(len(reg.list_devices(role=NodeRole.WORKER)), 1)
            self.assertEqual(len(reg.list_devices(role=NodeRole.HUB)), 1)
            self.assertEqual(reg.list_devices(role=NodeRole.HUB)[0].node_id, hub.node_id)

    def test_11_12_13_revocation_rejection_and_safe_removal(self):
        with tempfile.TemporaryDirectory() as tmp:
            _db, reg = self._make_registry(tmp)
            cred_store = DistributedCredentialStore(backend=_MockWindowsCredentialBackend())
            hub_id = generate_device_uuid()
            dev = reg.register_device(
                create_device_identity(
                    display_name="Worker-Revoke",
                    capabilities=[DeviceCapability(name="system.vitals", requires_local_approval=False)],
                    initial_trust_state=DeviceTrustState.PAIRING_PENDING,
                )
            )
            reg.update_trust_status(
                dev.node_id,
                DeviceTrustState.TRUSTED,
                approved_by_workflow=True,
                approval_ref="pair_ok",
            )
            ref = cred_store.store_node_secret(hub_id, dev.node_id, "device_private_key", "opaque-secret")
            reg.record_credential_metadata(
                DeviceCredentialMetadata(
                    cred_id="cred_1",
                    node_id=dev.node_id,
                    credential_kind="device_private_key",
                    credential_target=ref.target_name,
                    backend_name=ref.backend_name,
                    fingerprint_sha256="a" * 64,
                )
            )

            revoked = reg.revoke_device(
                dev.node_id,
                actor="hub_user",
                reason="Lost laptop",
                credential_store=cred_store,
                hub_id=hub_id,
            )
            self.assertEqual(revoked.trust_state, DeviceTrustState.REVOKED)
            self.assertEqual(revoked.connection_state, DeviceConnectionState.REVOKED)
            self.assertFalse(cred_store.has_node_secret(hub_id, dev.node_id, "device_private_key"))
            self.assertEqual(len(reg.list_credential_metadata(dev.node_id, include_revoked=False)), 0)
            self.assertEqual(len(reg.list_credential_metadata(dev.node_id, include_revoked=True)), 1)

            ok_verify, reason_verify = reg.verify_registration(dev.node_id)
            self.assertFalse(ok_verify)
            self.assertIn("revoked", reason_verify.lower())

            # Revoked node cannot update metadata, capabilities, promote trust, or re-register same ID
            with self.assertRaises(DeviceRevokedError):
                reg.update_metadata(dev.node_id, DeviceMetadata(display_name="Tamper"))
            with self.assertRaises(DeviceRevokedError):
                reg.update_capabilities(dev.node_id, [])
            with self.assertRaises(UnauthorizedTrustTransitionError):
                reg.update_trust_status(
                    dev.node_id,
                    DeviceTrustState.TRUSTED,
                    approved_by_workflow=True,
                    approval_ref="bypass",
                )
            with self.assertRaises(DeviceRevokedError):
                reg.register_device(create_device_identity(display_name="ReRegister", node_id=dev.node_id))

            # Safe disconnect marks remain REVOKED cleanly; listing with include_revoked=False hides it
            self.assertEqual(len(reg.list_devices(include_revoked=False)), 0)

            # Safe removal deletes device row & cascaded capabilities/credential metadata while retaining immutable audit log
            self.assertTrue(reg.remove_device(dev.node_id, actor="hub_user", reason="Decommissioned"))
            self.assertIsNone(reg.get_device(dev.node_id))
            self.assertFalse(reg.remove_device(dev.node_id))

            audits = reg.audit_repo.list_audits(limit=20)
            actions = [a["action"] for a in audits]
            self.assertIn("device.register", actions)
            self.assertIn("device.revoke", actions)
            self.assertIn("device.remove", actions)

    def test_22_concurrent_registration_and_capacity(self):
        with tempfile.TemporaryDirectory() as tmp:
            _db, reg = self._make_registry(tmp, max_devices=8)
            same_id = generate_device_uuid()
            results: list[str] = []
            errors: list[type[Exception]] = []
            lock = threading.Lock()
            barrier = threading.Barrier(6)

            def _attempt_same():
                barrier.wait()
                try:
                    reg.register_device(create_device_identity(display_name="RaceNode", node_id=same_id))
                    with lock:
                        results.append("ok")
                except Exception as exc:
                    with lock:
                        errors.append(type(exc))

            threads = [threading.Thread(target=_attempt_same) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)

            self.assertEqual(len(results), 1)
            self.assertEqual(len(errors), 5)
            self.assertTrue(all(e is DuplicateDeviceError for e in errors))

            # Fill to max_registered_devices=8 and verify fail-closed capacity guard
            for i in range(7):
                reg.register_device(create_device_identity(display_name=f"CapNode-{i}"))
            with self.assertRaises(RegistryCapacityExceededError):
                reg.register_device(create_device_identity(display_name="CapOverflow"))

    def test_23_24_foreign_key_integrity_and_audit_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, reg = self._make_registry(tmp)
            # Foreign key integrity: orphan capability insert must raise IntegrityError
            conn = db.get_connection()
            try:
                with self.assertRaises(sqlite3.IntegrityError):
                    with conn:
                        conn.execute(
                            """
                            INSERT INTO node_capabilities (
                                node_id, capability_name, capability_version, risk_tier,
                                requires_local_approval, platform_constraints_json, description, declared_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (generate_device_uuid(), "system.vitals", "1.0.0", "READ_ONLY", 0, "{}", "", "2026-12-03T00:00:00Z"),
                        )
            finally:
                conn.close()

            dev = reg.register_device(create_device_identity(display_name="AuditNode"))
            reg.mark_disconnected(dev.node_id)
            with self.assertRaises(DeviceNotFoundError):
                reg.get_device(generate_device_uuid()) and None
                reg.mark_disconnected(generate_device_uuid())

            ok_chain, msg = reg.audit_repo.verify_audit_chain()
            self.assertTrue(ok_chain, msg)


class TestSQLiteV3ToV4MigrationAndOfflineAssistant(unittest.TestCase):
    """Covers v3 -> v4 upgrade, fresh v4 init, rollback atomicity, data preservation & offline continuity."""

    @staticmethod
    def _seed_v3_database(db_path: Path) -> None:
        conn = sqlite3.connect(str(db_path))
        with conn:
            conn.executescript(
                """
                CREATE TABLE schema_meta (version INTEGER PRIMARY KEY, updated_at TEXT NOT NULL);
                CREATE TABLE conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, timestamp TEXT NOT NULL,
                    role TEXT NOT NULL, content TEXT NOT NULL, language TEXT DEFAULT 'en', metadata_json TEXT DEFAULT '{}'
                );
                CREATE TABLE notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, content TEXT NOT NULL,
                    category TEXT DEFAULT 'general', tags TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, message TEXT NOT NULL, remind_at TEXT NOT NULL,
                    status TEXT DEFAULT 'pending', created_at TEXT NOT NULL, delivered_at TEXT
                );
                CREATE TABLE audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, action_type TEXT NOT NULL,
                    command TEXT NOT NULL, status TEXT NOT NULL, confirmed_by_user INTEGER DEFAULT 0, details TEXT DEFAULT ''
                );
                CREATE TABLE migration_history (version INTEGER PRIMARY KEY, description TEXT NOT NULL, applied_at TEXT NOT NULL);
                CREATE TABLE db_backup_meta (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, backup_path TEXT NOT NULL,
                    schema_version INTEGER NOT NULL, sha256 TEXT NOT NULL, created_at TEXT NOT NULL
                );
                INSERT INTO schema_meta VALUES (3, '2026-12-01T00:00:00Z');
                INSERT INTO migration_history VALUES (2, 'v2', '2026-12-01T00:00:00Z');
                INSERT INTO migration_history VALUES (3, 'v3', '2026-12-01T00:00:00Z');
                INSERT INTO notes (title, content, category, tags, created_at, updated_at)
                    VALUES ('V3ImportantNote', 'Preserve across v4 upgrade', 'work', 't15', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z');
                INSERT INTO settings VALUES ('user_theme', 'dark', '2026-12-01T00:00:00Z');
                INSERT INTO reminders (message, remind_at, status, created_at)
                    VALUES ('V3DoctorAppt', '2026-12-20T10:00:00Z', 'pending', '2026-12-01T00:00:00Z');
                INSERT INTO conversations (session_id, timestamp, role, content, language)
                    VALUES ('sess_v3', '2026-12-01T00:00:00Z', 'user', 'Remember my v3 chat', 'en');
                INSERT INTO audit_log (timestamp, action_type, command, status, confirmed_by_user, details)
                    VALUES ('2026-12-01T00:00:00Z', 'system', 'legacy_cmd', 'executed', 1, 'ok');
                """
            )
        conn.close()

    def test_17_20_v3_to_v4_migration_and_data_preservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "v3_jarvis.db"
            self._seed_v3_database(db_path)

            mgr = DatabaseManager(db_path)
            self.assertEqual(mgr.get_schema_version(), DatabaseManager.SCHEMA_VERSION)
            self.assertEqual(DatabaseManager.SCHEMA_VERSION, 7)

            # Automatic pre-migration backup created cleanly
            bak = Path(tmp) / "backups" / f"pre_migrate_v3_to_v{DatabaseManager.SCHEMA_VERSION}.db"
            self.assertTrue(bak.is_file())

            # Preserve all v3 data cleanly & enforce foreign_keys=ON + idempotency
            DatabaseManager(db_path)  # Re-init must be idempotent
            repo = MemoryRepository(mgr)
            self.assertEqual(len(repo.search_notes("V3ImportantNote")), 1)
            self.assertEqual(len(repo.get_pending_reminders()), 1)

            conn = mgr.get_connection()
            try:
                self.assertEqual(conn.execute("PRAGMA foreign_keys;").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT value FROM settings WHERE key='user_theme'").fetchone()[0], "dark")
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM conversations WHERE session_id='sess_v3'").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0], 1)
                tables = {
                    r["name"]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                # Verify v4 + v5 tables exist while unrelated Gate 6-8 tables do not
                self.assertIn("distributed_nodes", tables)
                self.assertIn("node_capabilities", tables)
                self.assertIn("node_credentials_metadata", tables)
                self.assertIn("pairing_sessions", tables)
                self.assertNotIn("remote_assignments", tables)
            finally:
                conn.close()

            ok_int, int_msg = mgr.verify_integrity()
            self.assertTrue(ok_int, int_msg)

    def test_18_fresh_v4_database_initialization(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DatabaseManager(Path(tmp) / "fresh.db")
            self.assertEqual(db.get_schema_version(), DatabaseManager.SCHEMA_VERSION)
            conn = db.get_connection()
            try:
                self.assertEqual(conn.execute("PRAGMA foreign_keys;").fetchone()[0], 1)
                tables = {
                    r["name"]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                self.assertTrue({"distributed_nodes", "node_capabilities", "node_credentials_metadata"} <= tables)
            finally:
                conn.close()

    def test_19_migration_rollback_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "rollback_v3.db"
            self._seed_v3_database(db_path)

            def _failing_v4(conn: sqlite3.Connection, _now_iso: str) -> None:
                conn.execute(
                    "CREATE TABLE distributed_nodes (node_id TEXT PRIMARY KEY)"
                )
                raise RuntimeError("Simulated mid-migration disk/constraint fault")

            with patch.object(DatabaseManager, "_apply_v4_migration_unlocked", side_effect=_failing_v4):
                with self.assertRaises(RuntimeError):
                    DatabaseManager(db_path)

            # Verify full rollback: version stays 3, no partial distributed_nodes table, user v3 note untouched
            conn = sqlite3.connect(str(db_path))
            try:
                ver = conn.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0]
                tables = {
                    r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                note_cnt = conn.execute("SELECT COUNT(*) FROM notes WHERE title='V3ImportantNote'").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(ver, 3)
            self.assertNotIn("distributed_nodes", tables)
            self.assertEqual(note_cnt, 1)

    def test_21_future_schema_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "future_v99.db"
            conn = sqlite3.connect(str(db_path))
            with conn:
                conn.executescript(
                    """
                    CREATE TABLE schema_meta (version INTEGER PRIMARY KEY, updated_at TEXT NOT NULL);
                    INSERT INTO schema_meta VALUES (99, '2028-01-01T00:00:00Z');
                    """
                )
            conn.close()
            with self.assertRaises(IncompatibleSchemaError):
                DatabaseManager(db_path)

    def test_25_primary_assistant_operational_with_zero_workers(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = JarvisConfig(
                environment="test",
                data_dir=Path(tmp),
                llm_provider="mock",
                memory_semantic_enabled=False,
                n8n_enabled=False,
            )
            assistant = JarvisAssistant(cfg)
            try:
                self.assertEqual(assistant.db.get_schema_version(), DatabaseManager.SCHEMA_VERSION)
                self.assertEqual(assistant.device_registry.list_devices(), [])
                res = assistant.process("what time is it")
                self.assertTrue(bool(res.text))
            finally:
                assistant.stop()


if __name__ == "__main__":
    unittest.main()
