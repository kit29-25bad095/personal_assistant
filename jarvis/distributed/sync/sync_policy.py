"""Centralized Hub-owned default-deny selective synchronization policy engine (Gate 7)."""

from __future__ import annotations

import json
import logging
import threading
import uuid
from typing import Iterable, List, Optional, Tuple

from jarvis.distributed.exceptions import SyncPolicyDeniedError
from jarvis.distributed.identity.models import is_valid_device_uuid, utc_now_iso
from jarvis.distributed.security.audit_repository import DistributedAuditRepository
from jarvis.distributed.sync.sync_models import SyncPolicy, SyncRecord, SyncRecordCategory
from jarvis.memory.database import DatabaseManager

logger = logging.getLogger("jarvis.distributed.sync.policy")


class SyncPolicyEngine:
    """Default-deny selective sync policy manager persisted in SQLite v8 & audited to Gate 5 chain."""

    def __init__(
        self,
        *,
        hub_id: str,
        db: DatabaseManager,
        audit_repo: Optional[DistributedAuditRepository] = None,
    ) -> None:
        self.hub_id = hub_id
        self.db = db
        self.audit = audit_repo
        self._lock = threading.RLock()

    def get_policy(self, device_id: str) -> SyncPolicy:
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM distributed_sync_policy WHERE device_id = ?",
                    (device_id,),
                ).fetchone()
                if row is None:
                    # Explicit default-deny policy
                    return SyncPolicy(
                        policy_id=f"spol_default_{device_id[:8]}",
                        device_id=device_id,
                        policy_version=1,
                        enabled=False,
                        default_deny=True,
                        allowed_categories=(),
                        excluded_record_ids=(),
                    )
                cats = tuple(SyncRecordCategory(c) for c in json.loads(row["allowed_categories_json"] or "[]"))
                excl = tuple(str(r) for r in json.loads(row["excluded_record_ids_json"] or "[]"))
                return SyncPolicy(
                    policy_id=row["policy_id"],
                    device_id=row["device_id"],
                    policy_version=int(row["policy_version"]),
                    enabled=bool(row["enabled"]),
                    default_deny=bool(row["default_deny"]),
                    allowed_categories=cats,
                    excluded_record_ids=excl,
                    revoked=bool(row["revoked"]),
                    revocation_reason=row["revocation_reason"],
                    updated_by=row["updated_by"],
                    updated_at_utc=row["updated_at"],
                )
            finally:
                conn.close()

    def set_device_policy(
        self,
        *,
        device_id: str,
        enabled: bool,
        allowed_categories: Iterable[SyncRecordCategory] = (),
        excluded_record_ids: Iterable[str] = (),
        actor: str = "hub_user",
    ) -> SyncPolicy:
        if not is_valid_device_uuid(device_id):
            raise SyncPolicyDeniedError(f"Invalid target device UUID '{device_id}'.")
        clean_actor = (actor or "").strip()
        if not clean_actor or clean_actor.lower().startswith("worker"):
            if self.audit is not None:
                self.audit.append_event(
                    hub_id=self.hub_id,
                    node_id=device_id,
                    event_type="sync.policy_denied",
                    decision="DENY",
                    reason_code="WORKER_SELF_GRANT_FORBIDDEN",
                    details="Workers cannot modify or grant Hub synchronization permissions.",
                )
            raise SyncPolicyDeniedError("Workers cannot grant themselves synchronization permissions.")

        cats = tuple(dict.fromkeys(SyncRecordCategory(c) for c in allowed_categories))
        excl = tuple(dict.fromkeys(str(r).strip() for r in excluded_record_ids if str(r).strip()))
        now = utc_now_iso()

        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT policy_id, policy_version FROM distributed_sync_policy WHERE device_id = ?",
                    (device_id,),
                ).fetchone()
                pol_id = existing["policy_id"] if existing else f"spol_{uuid.uuid4().hex[:12]}"
                next_ver = (int(existing["policy_version"]) + 1) if existing else 1
                conn.execute(
                    """
                    INSERT OR REPLACE INTO distributed_sync_policy (
                        policy_id, device_id, policy_version, enabled, default_deny,
                        allowed_categories_json, excluded_record_ids_json, revoked,
                        revocation_reason, updated_by, updated_at
                    ) VALUES (?, ?, ?, ?, 1, ?, ?, 0, '', ?, ?)
                    """,
                    (
                        pol_id,
                        device_id,
                        next_ver,
                        1 if enabled else 0,
                        json.dumps([c.value for c in cats]),
                        json.dumps(list(excl)),
                        clean_actor,
                        now,
                    ),
                )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        pol = self.get_policy(device_id)
        if self.audit is not None:
            self.audit.append_event(
                hub_id=self.hub_id,
                node_id=device_id,
                event_type="sync.policy_updated",
                decision="ALLOW" if enabled else "DENY",
                reason_code=f"POLICY_V{next_ver}",
                details=f"actor={clean_actor} enabled={enabled} cats={[c.value for c in cats]}",
            )
        return pol

    def exclude_record(self, *, device_id: str, record_id: str, actor: str = "hub_user") -> SyncPolicy:
        cur = self.get_policy(device_id)
        excl = list(cur.excluded_record_ids)
        if record_id not in excl:
            excl.append(record_id)
        return self.set_device_policy(
            device_id=device_id,
            enabled=cur.enabled,
            allowed_categories=cur.allowed_categories,
            excluded_record_ids=excl,
            actor=actor,
        )

    def revoke_device_sync(
        self,
        *,
        device_id: str,
        actor: str = "hub_user",
        reason: str = "Synchronization permission revoked by Hub owner",
    ) -> SyncPolicy:
        clean_actor = (actor or "").strip()
        if not clean_actor or clean_actor.lower().startswith("worker"):
            raise SyncPolicyDeniedError("Workers cannot administer Hub sync revocation.")
        now = utc_now_iso()
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute(
                    "SELECT policy_id, policy_version FROM distributed_sync_policy WHERE device_id = ?",
                    (device_id,),
                ).fetchone()
                pol_id = existing["policy_id"] if existing else f"spol_{uuid.uuid4().hex[:12]}"
                next_ver = (int(existing["policy_version"]) + 1) if existing else 2
                conn.execute(
                    """
                    INSERT OR REPLACE INTO distributed_sync_policy (
                        policy_id, device_id, policy_version, enabled, default_deny,
                        allowed_categories_json, excluded_record_ids_json, revoked,
                        revocation_reason, updated_by, updated_at
                    ) VALUES (?, ?, ?, 0, 1, '[]', '[]', 1, ?, ?, ?)
                    """,
                    (pol_id, device_id, next_ver, reason[:240], clean_actor, now),
                )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

        if self.audit is not None:
            self.audit.append_event(
                hub_id=self.hub_id,
                node_id=device_id,
                event_type="sync.policy_revoked",
                decision="DENY",
                reason_code="SYNC_REVOKED",
                details=f"actor={clean_actor} reason={reason}",
            )
        return self.get_policy(device_id)

    def evaluate_policy(
        self,
        *,
        device_id: str,
        category: SyncRecordCategory,
        record: Optional[SyncRecord] = None,
    ) -> Tuple[bool, str, str]:
        pol = self.get_policy(device_id)
        if pol.revoked:
            return False, "SYNC_POLICY_REVOKED", pol.revocation_reason or "Device synchronization revoked."
        if not pol.enabled:
            return False, "SYNC_DEFAULT_DENY", f"Synchronization disabled by default-deny policy for device '{device_id}'."
        if category not in pol.allowed_categories:
            return False, "SYNC_CATEGORY_DENIED", f"Category '{category.value}' not permitted for device '{device_id}'."
        if record is not None:
            if record.record_id in pol.excluded_record_ids:
                return False, "SYNC_RECORD_EXCLUDED", f"Record '{record.record_id}' explicitly excluded by policy."
            if record.local_only:
                return False, "SYNC_LOCAL_ONLY_RECORD", f"Record '{record.record_id}' is marked local_only."
            if not record.sync_eligible or not record.consent_granted:
                return (
                    False,
                    "SYNC_CONSENT_REQUIRED",
                    f"Record '{record.record_id}' lacks explicit sync_eligible and consent_granted flags.",
                )
        return True, "ALLOWED", f"Policy v{pol.policy_version}"
