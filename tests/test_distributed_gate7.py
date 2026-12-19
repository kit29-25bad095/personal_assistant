"""Phase T15 Gate 7 tests: Selective Synchronization, Policy, T9 Memory Privacy, Conflicts, Recovery & SQLite v7 -> v8."""

from __future__ import annotations

import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from jarvis.automation.permissions import SecurityGate
from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant
from jarvis.distributed import (
    ConflictAction,
    DeviceCapability,
    DeviceRegistry,
    DeviceTrustState,
    DistributedAuditRepository,
    DistributedSyncRepository,
    HubDistributedAuthorizationService,
    HubSyncEngine,
    LocalCertificateAuthority,
    MtlsTransportServer,
    NodeRole,
    SyncAcknowledgement,
    SyncConfig,
    SyncConflictResolver,
    SyncConflictStatus,
    SyncConflictStrategy,
    SyncDisabledError,
    SyncEnvelope,
    SyncPolicyDeniedError,
    SyncPolicyEngine,
    SyncPrivacyViolationError,
    SyncRecord,
    SyncRecordCategory,
    SyncSecurityError,
    SyncSecurityValidator,
    SyncState,
    SyncValidationError,
    TransportConfig,
    TransportDisconnectedError,
    TransportLimits,
    WorkerSecurityBoundary,
    WorkerSyncApplier,
    connect_mtls_client,
    create_device_identity,
    make_sync_protocol_handler,
)
from jarvis.integrations.credential_store import CredentialBackend, DistributedCredentialStore
from jarvis.memory.database import DatabaseManager
from jarvis.memory.models import (
    ConfirmationStatus,
    MemoryCategory,
    MemoryRecord,
    MemoryStatus,
    PrivacyClassification,
    SourceType,
)
from jarvis.security.authorization_service import CentralAuthorizationService
from jarvis.ui.security_panel import SecurityCenterDialog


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


class _Gate7ClusterFixture:
    """Isolated offline Hub + Worker fixture for Gate 7 Selective Synchronization."""

    def __init__(
        self,
        tmpdir: str,
        *,
        sync_enabled: bool = True,
        max_batch_size: int = 10,
        max_payload_bytes: int = 65_536,
        max_retries: int = 2,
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

        # Register Worker with explicit READ_ONLY sync category capabilities
        sync_caps = [
            DeviceCapability(
                name=f"sync.{cat.value.lower()}",
                risk_tier="READ_ONLY",
                description=f"Receive selective sync for {cat.value}",
            )
            for cat in SyncRecordCategory
        ]
        self.wrk_dev = create_device_identity(
            display_name="Worker-Sync-1",
            role=NodeRole.WORKER,
            capabilities=sync_caps,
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

        self.sync_config = SyncConfig(
            enabled=sync_enabled,
            allowed_workers=(self.worker_id,),
            allowed_categories=tuple(SyncRecordCategory),
            max_batch_size=max_batch_size,
            max_payload_bytes=max_payload_bytes,
            max_retries=max_retries,
            backoff_base_seconds=0.001,
        )
        self.policy_engine = SyncPolicyEngine(
            hub_id=self.hub_id,
            db=self.hub_db,
            audit_repo=self.hub_audit,
        )
        self.boundary = WorkerSecurityBoundary(
            worker_node_id=self.worker_id,
            worker_cert_fingerprint=self.wrk_bundle.fingerprint_sha256,
            hub_id=self.hub_id,
            hub_public_key=self.hub_pub,
            hub_cert_fingerprint=self.hub_fp,
            security_gate=SecurityGate(require_confirmation=False, allowed_apps={"notepad.exe"}),
            allowed_capabilities=[c.name for c in sync_caps],
            allowed_resource_prefixes=("sync:", "*"),
        )
        lease = self.hub_auth.issue_worker_lease(self.worker_id, ttl_seconds=120.0)
        self.boundary.apply_worker_lease(lease, sender_node_id=self.hub_id)

        self.hub_repo = DistributedSyncRepository(self.hub_db, default_role="HUB")
        self.wrk_repo = DistributedSyncRepository(self.wrk_db, default_role="WORKER")
        self.wrk_audit = DistributedAuditRepository(self.wrk_db)

        self.applier = WorkerSyncApplier(
            worker_node_id=self.worker_id,
            hub_id=self.hub_id,
            config=self.sync_config,
            security_boundary=self.boundary,
            repository=self.wrk_repo,
            policy_engine=self.policy_engine,
            audit_repo=self.wrk_audit,
            registry=self.registry,
        )
        self.sleep_calls: list[float] = []
        self.hub_engine = HubSyncEngine(
            hub_id=self.hub_id,
            config=self.sync_config,
            registry=self.registry,
            hub_auth=self.hub_auth,
            policy_engine=self.policy_engine,
            repository=self.hub_repo,
            audit_repo=self.hub_audit,
            send_batch_fn=lambda _wid, env: self.applier.apply_batch(
                SyncEnvelope.from_wire_dict(env.to_wire_dict()),
                sender_node_id=self.hub_id,
            ),
            sleep_fn=lambda s: self.sleep_calls.append(s),
        )


class TestSyncModelsPolicyAndPrivacy(unittest.TestCase):
    """Covers #1-#7 & #20-#21 & #25: Models, default-deny policy, per-record consent, privacy & T9 memory."""

    def test_01_to_07_models_default_deny_policy_consent_and_memory_classification(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate7ClusterFixture(tmp)

            # #1 Typed models reject unsupported schema version & invalid digest
            bad_schema = SyncRecord(
                record_id="pref:theme",
                category=SyncRecordCategory.APPROVED_PREFERENCES,
                source_device_id=fx.hub_id,
                schema_version=99,
                payload={"theme": "dark"},
                sync_eligible=True,
                consent_granted=True,
                local_only=False,
            )
            with self.assertRaises(SyncValidationError):
                bad_schema.validate_structure()

            good_pref = SyncRecord(
                record_id="pref:theme",
                category=SyncRecordCategory.APPROVED_PREFERENCES,
                source_device_id=fx.hub_id,
                payload={"theme": "dark"},
                sync_eligible=True,
                consent_granted=True,
                local_only=False,
            )
            tampered_wire = good_pref.to_wire_dict()
            tampered_wire["payload"] = {"theme": "hijacked"}
            # #20 Invalid digest rejected
            with self.assertRaises(SyncValidationError):
                SyncRecord.from_wire_dict(tampered_wire)

            # #2 Default-deny blocks synchronization until Hub grants explicit per-device & category policy
            with self.assertRaises(SyncPolicyDeniedError):
                fx.hub_engine.sync_device_category(fx.worker_id, SyncRecordCategory.APPROVED_PREFERENCES)

            # #3 Workers cannot grant themselves sync permissions!
            with self.assertRaises(SyncPolicyDeniedError):
                fx.policy_engine.set_device_policy(
                    device_id=fx.worker_id,
                    enabled=True,
                    allowed_categories=[SyncRecordCategory.APPROVED_PREFERENCES],
                    actor="worker-alpha",
                )

            # #3 & #4 Explicit Hub policy allows APPROVED_PREFERENCES only (APPROVED_MEMORY still denied)
            fx.policy_engine.set_device_policy(
                device_id=fx.worker_id,
                enabled=True,
                allowed_categories=[SyncRecordCategory.APPROVED_PREFERENCES],
                actor="hub_user",
            )
            with self.assertRaises(SyncPolicyDeniedError):
                fx.hub_engine.sync_device_category(fx.worker_id, SyncRecordCategory.APPROVED_MEMORY)

            # #5 Per-record consent & exclusion: local_only or unconsented records rejected/excluded
            local_only_pref = SyncRecord(
                record_id="pref:local",
                category=SyncRecordCategory.APPROVED_PREFERENCES,
                source_device_id=fx.hub_id,
                payload={"note": "keep local"},
                sync_eligible=True,
                consent_granted=True,
                local_only=True,
            )
            with self.assertRaises(SyncPrivacyViolationError):
                fx.hub_engine.publish_record(local_only_pref)

            # #6 Secrets & sensitive config keys rejected across all categories
            for bad_rec in (
                SyncRecord(
                    record_id="cfg:secret",
                    category=SyncRecordCategory.APPROVED_CONFIGURATION,
                    source_device_id=fx.hub_id,
                    payload={"openai_api_key": "none"},
                    sync_eligible=True,
                    consent_granted=True,
                    local_only=False,
                ),
                SyncRecord(
                    record_id="pref:token_leak",
                    category=SyncRecordCategory.APPROVED_PREFERENCES,
                    source_device_id=fx.hub_id,
                    payload={"bio": "token sk-1234567890abcdef123456"},
                    sync_eligible=True,
                    consent_granted=True,
                    local_only=False,
                ),
                SyncRecord(
                    record_id="pref:ssn",
                    category=SyncRecordCategory.APPROVED_PREFERENCES,
                    source_device_id=fx.hub_id,
                    payload={"text": "aadhaar number 1234-5678-9012"},
                    sync_eligible=True,
                    consent_granted=True,
                    local_only=False,
                ),
            ):
                with self.assertRaises(SyncPrivacyViolationError):
                    fx.hub_engine.publish_record(bad_rec)

            # #7 T9 Memory Classification integration
            mem_restricted = MemoryRecord(
                memory_id="mem_rest",
                category=MemoryCategory.RESTRICTED,
                title="Private",
                content="Should stay local",
                privacy=PrivacyClassification.SENSITIVE_RESTRICTED,
                confirmation_status=ConfirmationStatus.CONFIRMED,
            )
            mem_unconfirmed = MemoryRecord(
                memory_id="mem_unc",
                category=MemoryCategory.PROJECT,
                title="Guess",
                content="Inferred project stack",
                source_type=SourceType.AI_INFERENCE,
                confirmation_status=ConfirmationStatus.UNCONFIRMED,
            )
            mem_local_tag = MemoryRecord(
                memory_id="mem_ltag",
                category=MemoryCategory.PREFERENCE,
                title="Workstation Only",
                content="Single machine DPI preference",
                tags=["local_only"],
                confirmation_status=ConfirmationStatus.CONFIRMED,
            )
            mem_approved = MemoryRecord(
                memory_id="mem_ok",
                category=MemoryCategory.PREFERENCE,
                title="Concise style",
                content="Prefer concise bullet summaries.",
                privacy=PrivacyClassification.PERSONAL,
                confirmation_status=ConfirmationStatus.CONFIRMED,
                status=MemoryStatus.ACTIVE,
            )
            for bad_mem, consent in (
                (mem_restricted, True),
                (mem_unconfirmed, True),
                (mem_local_tag, True),
                (mem_approved, False),  # missing explicit sync consent
            ):
                with self.assertRaises(SyncPrivacyViolationError):
                    fx.hub_engine.publish_memory_record(bad_mem, consent_granted=consent)

            # Grant category permission & publish explicitly consented T9 memory cleanly!
            fx.policy_engine.set_device_policy(
                device_id=fx.worker_id,
                enabled=True,
                allowed_categories=[SyncRecordCategory.APPROVED_PREFERENCES, SyncRecordCategory.APPROVED_MEMORY],
                actor="hub_user",
            )
            published = fx.hub_engine.publish_memory_record(mem_approved, consent_granted=True)
            res = fx.hub_engine.sync_device_category(fx.worker_id, SyncRecordCategory.APPROVED_MEMORY)
            self.assertTrue(res.success)
            self.assertEqual(res.applied_count, 1)
            stored_wrk = fx.wrk_repo.get_record(published.record_id, role="WORKER")
            self.assertIsNotNone(stored_wrk)
            self.assertEqual(stored_wrk[0].payload["title"], "Concise style")

            # #25 Policy revocation immediately blocks subsequent syncs
            fx.policy_engine.revoke_device_sync(device_id=fx.worker_id, actor="hub_user", reason="Device retired")
            with self.assertRaises(SyncPolicyDeniedError):
                fx.hub_engine.sync_device_category(fx.worker_id, SyncRecordCategory.APPROVED_MEMORY)


class TestIncrementalSyncConflictsAndRecovery(unittest.TestCase):
    """Covers #8-#18 & #27: Cursors, ACKs, duplicates, conflicts, stale/out-of-order, retries & startup recovery."""

    def test_08_to_18_incremental_cursors_conflicts_and_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate7ClusterFixture(tmp, max_batch_size=2, max_retries=2)
            fx.policy_engine.set_device_policy(
                device_id=fx.worker_id,
                enabled=True,
                allowed_categories=[SyncRecordCategory.APPROVED_PREFERENCES, SyncRecordCategory.SYNC_METADATA],
                actor="hub_user",
            )

            # Publish 3 records -> bounded batch_size=2 syncs first 2, second call syncs remaining 1 (#8 & #9 & #10)
            for idx in range(1, 4):
                fx.hub_engine.publish_record(
                    SyncRecord(
                        record_id=f"pref:{idx}",
                        category=SyncRecordCategory.APPROVED_PREFERENCES,
                        source_device_id=fx.hub_id,
                        payload={"idx": idx},
                        sync_eligible=True,
                        consent_granted=True,
                        local_only=False,
                    )
                )

            res1 = fx.hub_engine.sync_device_category(fx.worker_id, SyncRecordCategory.APPROVED_PREFERENCES)
            self.assertTrue(res1.success)
            self.assertEqual(res1.sent_count, 2)
            self.assertEqual(res1.new_cursor_seq, 2)

            res2 = fx.hub_engine.sync_device_category(fx.worker_id, SyncRecordCategory.APPROVED_PREFERENCES)
            self.assertTrue(res2.success)
            self.assertEqual(res2.sent_count, 1)
            self.assertEqual(res2.new_cursor_seq, 3)

            # Third sync sees 0 unchanged records -> noop (#8 incremental avoids unchanged records)
            res3 = fx.hub_engine.sync_device_category(fx.worker_id, SyncRecordCategory.APPROVED_PREFERENCES)
            self.assertEqual(res3.sent_count, 0)
            self.assertEqual(res3.new_cursor_seq, 3)

            # #11 Duplicate record version + same digest ignored without error; #16 stale version rejected
            resolver = SyncConflictResolver()
            existing_w, _ = fx.wrk_repo.get_record("pref:1", role="WORKER")
            dup_dec = resolver.evaluate(local_record=existing_w, incoming=existing_w)
            self.assertEqual(dup_dec.action, ConflictAction.DUPLICATE_NOOP)

            # Advance worker local copy cleanly to v2 dirty -> concurrent Hub v2 conflict! (#13 & #14)
            wrk_dirty = SyncRecord(
                record_id="pref:1",
                category=SyncRecordCategory.APPROVED_PREFERENCES,
                source_device_id=fx.worker_id,
                version=2,
                base_version=1,
                payload={"idx": "worker_edited"},
                sync_eligible=True,
                consent_granted=True,
                local_only=False,
            )
            fx.wrk_repo.upsert_record(wrk_dirty, role="WORKER", local_dirty=True)

            # Hub updates pref:1 independently to v2 with different payload -> conflict preserved, NEVER silently overwritten!
            hub_v2 = SyncRecord(
                record_id="pref:1",
                category=SyncRecordCategory.APPROVED_PREFERENCES,
                source_device_id=fx.hub_id,
                version=2,
                base_version=1,
                payload={"idx": "hub_edited"},
                sync_eligible=True,
                consent_granted=True,
                local_only=False,
            )
            fx.hub_engine.publish_record(hub_v2)
            res_conf = fx.hub_engine.sync_device_category(fx.worker_id, SyncRecordCategory.APPROVED_PREFERENCES)
            self.assertTrue(res_conf.success)
            self.assertEqual(res_conf.conflict_count, 1)
            self.assertEqual(res_conf.applied_count, 0)

            # Local dirty user value preserved until review (#14 & #15)
            after_w, _ = fx.wrk_repo.get_record("pref:1", role="WORKER")
            self.assertEqual(after_w.payload["idx"], "worker_edited")
            pending_confs = fx.wrk_repo.list_conflicts(status=SyncConflictStatus.PENDING_USER_REVIEW, role="WORKER")
            self.assertEqual(len(pending_confs), 1)
            resolved = fx.wrk_repo.resolve_conflict(
                pending_confs[0].conflict_id,
                resolution=SyncConflictStatus.RESOLVED_HUB_WINS,
                resolved_by="hub_user",
                role="WORKER",
            )
            self.assertIsNotNone(resolved)
            self.assertEqual(resolved.status, SyncConflictStatus.RESOLVED_HUB_WINS)

            # #15 Deterministic HUB_AUTHORITATIVE policy allowed for SYNC_METADATA
            meta_local = SyncRecord(
                record_id="meta:k1",
                category=SyncRecordCategory.SYNC_METADATA,
                source_device_id=fx.worker_id,
                version=2,
                payload={"epoch": 1},
                sync_eligible=True,
                consent_granted=True,
                local_only=False,
            )
            meta_hub = SyncRecord(
                record_id="meta:k1",
                category=SyncRecordCategory.SYNC_METADATA,
                source_device_id=fx.hub_id,
                version=2,
                payload={"epoch": 2},
                sync_eligible=True,
                consent_granted=True,
                local_only=False,
            )
            meta_dec = resolver.evaluate(
                local_record=meta_local,
                incoming=meta_hub,
                local_dirty=True,
                strategy=SyncConflictStrategy.HUB_AUTHORITATIVE,
            )
            self.assertEqual(meta_dec.action, ConflictAction.APPLY_UPDATE)
            self.assertEqual(meta_dec.winner_record.payload["epoch"], 2)

            # #16 Out-of-order / stale update rejected
            stale_dec = resolver.evaluate(local_record=wrk_dirty, incoming=SyncRecord(
                record_id="pref:1",
                category=SyncRecordCategory.APPROVED_PREFERENCES,
                source_device_id=fx.hub_id,
                version=1,
                payload={"idx": 1},
                sync_eligible=True,
                consent_granted=True,
                local_only=False,
            ), local_dirty=False)
            self.assertEqual(stale_dec.action, ConflictAction.REJECT_STALE)

            # #17 & #18 Interrupted connection retries with backoff+jitter & does NOT advance cursor on permanent failure
            fx.hub_engine.publish_record(
                SyncRecord(
                    record_id="pref:4",
                    category=SyncRecordCategory.APPROVED_PREFERENCES,
                    source_device_id=fx.hub_id,
                    payload={"idx": 4},
                    sync_eligible=True,
                    consent_granted=True,
                    local_only=False,
                )
            )
            attempt_log = {"n": 0}
            orig_send = fx.hub_engine._send_batch_fn

            def _flaky_send(wid: str, env: SyncEnvelope) -> SyncAcknowledgement:
                attempt_log["n"] += 1
                if attempt_log["n"] < 3:
                    raise TransportDisconnectedError("Simulated transient packet loss")
                assert orig_send is not None
                return orig_send(wid, env)

            fx.hub_engine._send_batch_fn = _flaky_send
            res_retry = fx.hub_engine.sync_device_category(fx.worker_id, SyncRecordCategory.APPROVED_PREFERENCES)
            self.assertTrue(res_retry.success)
            self.assertEqual(res_retry.attempts, 3)
            self.assertEqual(len(fx.sleep_calls), 2)

            # Total failure leaves cursor un-advanced & #27 startup recovery marks SYNCING -> INTERRUPTED cleanly
            fx.hub_engine.publish_record(
                SyncRecord(
                    record_id="pref:5",
                    category=SyncRecordCategory.APPROVED_PREFERENCES,
                    source_device_id=fx.hub_id,
                    payload={"idx": 5},
                    sync_eligible=True,
                    consent_granted=True,
                    local_only=False,
                )
            )
            pre_fail_seq = fx.hub_repo.get_cursor(fx.worker_id, SyncRecordCategory.APPROVED_PREFERENCES).last_acked_seq

            def _always_fail(_wid: str, _env: SyncEnvelope) -> SyncAcknowledgement:
                raise TransportDisconnectedError("Offline worker")

            fx.hub_engine._send_batch_fn = _always_fail
            res_fail = fx.hub_engine.sync_device_category(fx.worker_id, SyncRecordCategory.APPROVED_PREFERENCES)
            self.assertFalse(res_fail.success, f"Unexpected success: {res_fail} pre_seq={pre_fail_seq}")
            self.assertEqual(
                fx.hub_repo.get_cursor(fx.worker_id, SyncRecordCategory.APPROVED_PREFERENCES).last_acked_seq,
                pre_fail_seq,
            )

            fx.hub_repo.update_cursor(
                peer_device_id=fx.worker_id,
                category=SyncRecordCategory.APPROVED_PREFERENCES,
                sync_state=SyncState.SYNCING,
                role="HUB",
            )
            recovered_cnt = fx.hub_repo.recover_on_startup(role="HUB")
            self.assertEqual(recovered_cnt, 1)
            self.assertEqual(
                fx.hub_repo.get_cursor(fx.worker_id, SyncRecordCategory.APPROVED_PREFERENCES).sync_state,
                SyncState.INTERRUPTED,
            )


class TestSyncSecurityReplayAndMigration(unittest.TestCase):
    """Covers #19-#29: Replay, payload cap, untrusted worker, EmergencyStop, stale lease, v7->v8, mTLS & UI."""

    def test_19_to_29_security_emergencystop_audit_mtls_and_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = _Gate7ClusterFixture(tmp, max_payload_bytes=4096)
            fx.policy_engine.set_device_policy(
                device_id=fx.worker_id,
                enabled=True,
                allowed_categories=[SyncRecordCategory.REMINDER_METADATA, SyncRecordCategory.TASK_METADATA],
                actor="hub_user",
            )
            rec = SyncRecord(
                record_id="rem:101",
                category=SyncRecordCategory.REMINDER_METADATA,
                source_device_id=fx.hub_id,
                payload={"title": "Review Q4 goals", "due": "18:00"},
                sync_eligible=True,
                consent_granted=True,
                local_only=False,
            )
            fx.hub_engine.publish_record(rec)

            # Capture real envelope while dispatching via mTLS / capture wire batch
            captured_env: list[SyncEnvelope] = []
            orig_apply = fx.applier.apply_batch

            def _capture_send(wid: str, env: SyncEnvelope) -> SyncAcknowledgement:
                copied = SyncEnvelope.from_wire_dict(env.to_wire_dict())
                captured_env.append(copied)
                return orig_apply(copied, sender_node_id=fx.hub_id)

            fx.hub_engine._send_batch_fn = _capture_send
            res = fx.hub_engine.sync_device_category(fx.worker_id, SyncRecordCategory.REMINDER_METADATA)
            self.assertTrue(res.success)
            self.assertEqual(len(captured_env), 1)

            # #19 Replay same batch_id rejected
            with self.assertRaises(SyncSecurityError):
                fx.applier.apply_batch(captured_env[0], sender_node_id=fx.hub_id)

            # #21 Payload size limit enforced
            oversized_env = SyncEnvelope(
                batch_id="sbatch_huge",
                hub_id=fx.hub_id,
                target_device_id=fx.worker_id,
                source_device_id=fx.hub_id,
                category=SyncRecordCategory.REMINDER_METADATA,
                from_cursor_seq=1,
                to_cursor_seq=2,
                records=[
                    SyncRecord(
                        record_id="rem:huge",
                        category=SyncRecordCategory.REMINDER_METADATA,
                        source_device_id=fx.hub_id,
                        payload={"big": "x" * 5000},
                        sync_eligible=True,
                        consent_granted=True,
                        local_only=False,
                    )
                ],
                policy_version=fx.policy_engine.get_policy(fx.worker_id).policy_version,
                approval_token=captured_env[0].approval_token,
            )
            with self.assertRaises(SyncSecurityError):
                fx.applier.apply_batch(oversized_env, sender_node_id=fx.hub_id)

            # #24 Stale/expired worker lease blocks synchronization
            with self.assertRaises(SyncSecurityError):
                fx.applier.apply_batch(
                    SyncEnvelope(
                        batch_id="sbatch_stale_lease",
                        hub_id=fx.hub_id,
                        target_device_id=fx.worker_id,
                        source_device_id=fx.hub_id,
                        category=SyncRecordCategory.REMINDER_METADATA,
                        from_cursor_seq=1,
                        to_cursor_seq=1,
                        records=[rec],
                        policy_version=fx.policy_engine.get_policy(fx.worker_id).policy_version,
                        expires_at_utc=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                    ),
                    sender_node_id=fx.hub_id,
                    now=datetime.now(timezone.utc) + timedelta(minutes=10),
                )

            # #23 EmergencyStop active & UNKNOWN block sync on Hub and Worker
            fx.boundary._emergency_stop_state = "UNKNOWN"
            with self.assertRaises(SyncSecurityError):
                fx.applier.apply_batch(
                    SyncEnvelope(
                        batch_id="sbatch_unknown_estop",
                        hub_id=fx.hub_id,
                        target_device_id=fx.worker_id,
                        source_device_id=fx.hub_id,
                        category=SyncRecordCategory.REMINDER_METADATA,
                        from_cursor_seq=1,
                        to_cursor_seq=1,
                        records=[rec],
                        policy_version=fx.policy_engine.get_policy(fx.worker_id).policy_version,
                    ),
                    sender_node_id=fx.hub_id,
                )
            fx.boundary._emergency_stop_state = "CLEAR"

            fx.hub_auth.activate_emergency_stop(actor="hub_user", reason="Sync Emergency Halt")
            with self.assertRaises(SyncSecurityError):
                fx.hub_engine.sync_device_category(fx.worker_id, SyncRecordCategory.REMINDER_METADATA)

            # Recover EmergencyStop cleanly before live mTLS wire test
            rec_ev = fx.hub_auth.authorize_emergency_stop_recovery(
                actor="hub_user", reason="Safe", confirmation_ref="sync_ok", workflow_confirmed=True
            )
            fx.boundary.receive_emergency_stop_event(fx.hub_auth.build_emergency_stop_event(), sender_node_id=fx.hub_id)
            fx.boundary.receive_emergency_stop_event(rec_ev, sender_node_id=fx.hub_id)
            fx.boundary.apply_worker_lease(fx.hub_auth.issue_worker_lease(fx.worker_id), sender_node_id=fx.hub_id)

            # #29 Live loopback mTLS 1.3 SYNC_BATCH -> SYNC_ACK & SYNC_STATUS_QUERY wire exchange!
            fx.hub_engine.publish_record(
                SyncRecord(
                    record_id="task:live_1",
                    category=SyncRecordCategory.TASK_METADATA,
                    source_device_id=fx.hub_id,
                    payload={"title": "Compile Release", "status": "READY"},
                    sync_eligible=True,
                    consent_granted=True,
                    local_only=False,
                )
            )
            cfg = TransportConfig(
                enabled=True,
                host="127.0.0.1",
                port=0,
                limits=TransportLimits(max_concurrent_connections=4, read_timeout_seconds=5.0),
            )
            hub_srv = MtlsTransportServer(config=cfg, identity=fx.hub_bundle, ca=fx.ca, registry=fx.registry)
            h, p = hub_srv.start()
            try:
                ch = connect_mtls_client(
                    host=h,
                    port=p,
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
                    handler = make_sync_protocol_handler(fx.applier)

                    from jarvis.distributed.transport.protocol import MessageType

                    def _mtls_send(_wid: str, env: SyncEnvelope) -> SyncAcknowledgement:
                        srv_ch.send_message(MessageType.SYNC_BATCH, env.to_wire_dict(), correlation_id=env.correlation_id)
                        w_env = ch.receive_envelope(timeout=3.0)
                        reply = handler(ch, w_env)
                        assert reply is not None
                        ch.send_envelope(reply)
                        ack_env = hub_srv._recv_queue.get(timeout=3.0)
                        self.assertEqual(ack_env.message_type, MessageType.SYNC_ACK)
                        return SyncAcknowledgement.from_wire_dict(ack_env.payload)

                    fx.hub_engine._send_batch_fn = _mtls_send
                    res_mtls = fx.hub_engine.sync_device_category(fx.worker_id, SyncRecordCategory.TASK_METADATA)
                    self.assertTrue(res_mtls.success)
                    self.assertEqual(res_mtls.applied_count, 1)
                finally:
                    ch.close()
            finally:
                hub_srv.stop(timeout=2.0)

            # #28 Audit integrity clean on both Hub & Worker
            self.assertTrue(fx.hub_audit.verify_audit_chain()[0])
            self.assertTrue(fx.wrk_audit.verify_audit_chain()[0])

            # UI Selective Sync tab check (offscreen Qt)
            _app = QApplication.instance() or QApplication(["-platform", "offscreen"])
            dlg = SecurityCenterDialog(
                fx.auth,
                device_registry=fx.registry,
                sync_policy_engine=fx.policy_engine,
                sync_repository=fx.hub_repo,
            )
            self.assertTrue(hasattr(dlg, "sync_policy_table"))
            self.assertGreaterEqual(dlg.sync_policy_table.rowCount(), 1)
            dlg.close()

            # #22 Revoked device cannot sync
            fx.registry.revoke_device(fx.worker_id, actor="hub_user", reason="Lost")
            with self.assertRaises(SyncSecurityError):
                fx.hub_engine.sync_device_category(fx.worker_id, SyncRecordCategory.TASK_METADATA)

    def test_26_sqlite_v7_to_v8_migration_rollback_and_offline_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            v7_path = Path(tmp) / "v7_fixture.db"
            conn = sqlite3.connect(str(v7_path))
            try:
                with conn:
                    conn.executescript(
                        """
                        CREATE TABLE schema_meta (version INTEGER PRIMARY KEY, updated_at TEXT NOT NULL);
                        CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, content TEXT NOT NULL, category TEXT DEFAULT 'general', tags TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                        CREATE TABLE reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, message TEXT NOT NULL, remind_at TEXT NOT NULL, status TEXT DEFAULT 'pending', created_at TEXT NOT NULL, delivered_at TEXT);
                        INSERT INTO schema_meta VALUES (7, '2026-12-19T00:00:00Z');
                        INSERT INTO notes (title, content, created_at, updated_at) VALUES ('V7Note', 'Preserved across v8', '2026-12-19T00:00:00Z', '2026-12-19T00:00:00Z');
                        """
                    )
            finally:
                conn.close()

            rb_path = Path(tmp) / "v7_rollback.db"
            rb_path.write_bytes(v7_path.read_bytes())
            with patch.object(DatabaseManager, "_apply_v8_migration_unlocked", side_effect=RuntimeError("Injected v8 fault")):
                with self.assertRaises(RuntimeError):
                    DatabaseManager(rb_path)
            c_rb = sqlite3.connect(str(rb_path))
            try:
                self.assertEqual(c_rb.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0], 7)
            finally:
                c_rb.close()

            mgr = DatabaseManager(v7_path)
            self.assertEqual(mgr.get_schema_version(), DatabaseManager.SCHEMA_VERSION)
            self.assertTrue((Path(tmp) / "backups" / f"pre_migrate_v7_to_v{DatabaseManager.SCHEMA_VERSION}.db").is_file())
            c_ok = mgr.get_connection()
            try:
                tables = {r[0] for r in c_ok.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                for tbl in (
                    "distributed_sync_policy",
                    "distributed_sync_records",
                    "distributed_sync_cursors",
                    "distributed_sync_acknowledgements",
                    "distributed_sync_conflicts",
                    "distributed_sync_history",
                ):
                    self.assertIn(tbl, tables)
                self.assertEqual(c_ok.execute("SELECT content FROM notes WHERE title='V7Note'").fetchone()[0], "Preserved across v8")
            finally:
                c_ok.close()

            # Disabled by default in JarvisConfig + offline JarvisAssistant startup
            cfg = JarvisConfig(
                environment="test",
                data_dir=Path(tmp) / "asst",
                llm_provider="mock",
                tts_engine="mock",
                memory_semantic_enabled=False,
                n8n_enabled=False,
            )
            self.assertFalse(cfg.distributed_sync_enabled)
            asst = JarvisAssistant(cfg)
            try:
                diag = asst.get_system_diagnostics()
                self.assertFalse(diag["subsystems"]["distributed"]["distributed_sync_enabled"])
                self.assertTrue(bool(asst.process("what time is it").text))
            finally:
                asst.stop()


if __name__ == "__main__":
    unittest.main()
