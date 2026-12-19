"""Transactional SQLite v8 repository for Gate 7 sync records, cursors, acks, conflicts & history."""

from __future__ import annotations

import json
import logging
import threading
import uuid
from typing import Any, Dict, List, Optional, Tuple

from jarvis.distributed.identity.models import utc_now_iso
from jarvis.distributed.sync.sync_models import (
    SUPPORTED_SYNC_RECORD_SCHEMA_VERSION,
    SyncAcknowledgement,
    SyncConflict,
    SyncConflictStatus,
    SyncConflictStrategy,
    SyncCursor,
    SyncOperation,
    SyncRecord,
    SyncRecordCategory,
    SyncState,
)
from jarvis.memory.database import DatabaseManager
from jarvis.security.secret_detection import redact_text

logger = logging.getLogger("jarvis.distributed.sync.repository")


class DistributedSyncRepository:
    """Thread-safe SQLite v8 persistence backing selective synchronization."""

    def __init__(self, db: DatabaseManager, *, default_role: str = "HUB") -> None:
        self.db = db
        self.default_role = default_role
        self._lock = threading.RLock()

    @staticmethod
    def _row_to_record(row: Any) -> Tuple[SyncRecord, bool]:
        rec = SyncRecord(
            record_id=row["record_id"],
            category=SyncRecordCategory(row["category"]),
            source_device_id=row["source_device_id"],
            version=int(row["version"]),
            base_version=int(row["base_version"]),
            schema_version=int(row["schema_version"]),
            created_at_utc=row["created_at"],
            updated_at_utc=row["updated_at"],
            payload=json.loads(row["payload_json"] or "{}"),
            content_digest=row["content_digest"],
            sync_eligible=bool(row["sync_eligible"]),
            consent_granted=bool(row["consent_granted"]),
            local_only=bool(row["local_only"]),
            deleted=bool(row["deleted"]),
            revoked=bool(row["revoked"]),
            operation=SyncOperation.REVOKE
            if row["revoked"]
            else (SyncOperation.DELETE if row["deleted"] else SyncOperation.UPSERT),
            integrity=json.loads(row["integrity_json"] or "{}"),
            change_seq=int(row["change_seq"]),
        )
        return rec, bool(row["local_dirty"])

    def upsert_record(
        self,
        record: SyncRecord,
        *,
        role: Optional[str] = None,
        local_dirty: bool = False,
    ) -> SyncRecord:
        r_role = role or self.default_role
        record.validate_structure()
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE")
                max_row = conn.execute(
                    "SELECT COALESCE(MAX(change_seq), 0) AS m FROM distributed_sync_records WHERE role = ?",
                    (r_role,),
                ).fetchone()
                next_seq = int(max_row["m"]) + 1 if max_row else 1
                conn.execute(
                    """
                    INSERT OR REPLACE INTO distributed_sync_records (
                        record_id, role, category, source_device_id,
                        version, base_version, schema_version, change_seq,
                        content_digest, sync_eligible, consent_granted, local_only,
                        local_dirty, deleted, revoked, payload_json, integrity_json,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.record_id,
                        r_role,
                        record.category.value,
                        record.source_device_id,
                        int(record.version),
                        int(record.base_version),
                        int(record.schema_version),
                        next_seq,
                        record.content_digest,
                        1 if record.sync_eligible else 0,
                        1 if record.consent_granted else 0,
                        1 if record.local_only else 0,
                        1 if local_dirty else 0,
                        1 if record.deleted else 0,
                        1 if record.revoked else 0,
                        json.dumps(record.payload, sort_keys=True, ensure_ascii=False, default=str),
                        json.dumps(record.integrity, sort_keys=True, default=str),
                        record.created_at_utc,
                        record.updated_at_utc,
                    ),
                )
                conn.commit()
                record.change_seq = next_seq
                return record
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            finally:
                conn.close()

    def get_record(self, record_id: str, *, role: Optional[str] = None) -> Optional[Tuple[SyncRecord, bool]]:
        r_role = role or self.default_role
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM distributed_sync_records WHERE role = ? AND record_id = ?",
                    (r_role, record_id),
                ).fetchone()
                return self._row_to_record(row) if row is not None else None
            finally:
                conn.close()

    def list_changed_since(
        self,
        category: SyncRecordCategory,
        *,
        after_seq: int = 0,
        limit: int = 20,
        role: Optional[str] = None,
    ) -> List[SyncRecord]:
        r_role = role or self.default_role
        bounded = max(1, min(int(limit), 100))
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute(
                    """
                    SELECT * FROM distributed_sync_records
                    WHERE role = ? AND category = ? AND change_seq > ?
                    ORDER BY change_seq ASC LIMIT ?
                    """,
                    (r_role, category.value, int(after_seq), bounded),
                ).fetchall()
                return [self._row_to_record(r)[0] for r in rows]
            finally:
                conn.close()

    def list_records(self, *, role: Optional[str] = None, category: Optional[SyncRecordCategory] = None) -> List[SyncRecord]:
        r_role = role or self.default_role
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                if category is not None:
                    rows = conn.execute(
                        "SELECT * FROM distributed_sync_records WHERE role = ? AND category = ? ORDER BY change_seq ASC",
                        (r_role, category.value),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM distributed_sync_records WHERE role = ? ORDER BY change_seq ASC",
                        (r_role,),
                    ).fetchall()
                return [self._row_to_record(r)[0] for r in rows]
            finally:
                conn.close()

    def get_cursor(self, peer_device_id: str, category: SyncRecordCategory, *, role: Optional[str] = None) -> SyncCursor:
        r_role = role or self.default_role
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM distributed_sync_cursors WHERE role = ? AND peer_device_id = ? AND category = ?",
                    (r_role, peer_device_id, category.value),
                ).fetchone()
                if row is None:
                    return SyncCursor(peer_device_id=peer_device_id, category=category.value)
                return SyncCursor(
                    peer_device_id=row["peer_device_id"],
                    category=row["category"],
                    last_acked_seq=int(row["last_acked_seq"]),
                    last_batch_id=row["last_batch_id"],
                    sync_state=SyncState(row["sync_state"]),
                    retry_count=int(row["retry_count"]),
                    last_error=row["last_error"],
                    updated_at_utc=row["updated_at"],
                )
            finally:
                conn.close()

    def update_cursor(
        self,
        *,
        peer_device_id: str,
        category: SyncRecordCategory,
        last_acked_seq: Optional[int] = None,
        last_batch_id: Optional[str] = None,
        sync_state: SyncState = SyncState.IDLE,
        retry_count: Optional[int] = None,
        last_error: str = "",
        role: Optional[str] = None,
    ) -> SyncCursor:
        r_role = role or self.default_role
        now = utc_now_iso()
        cur = self.get_cursor(peer_device_id, category, role=r_role)
        new_seq = int(cur.last_acked_seq if last_acked_seq is None else max(cur.last_acked_seq, last_acked_seq))
        new_batch = cur.last_batch_id if last_batch_id is None else last_batch_id
        new_retry = cur.retry_count if retry_count is None else int(retry_count)
        safe_err = redact_text(last_error)[:240]

        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO distributed_sync_cursors (
                            role, peer_device_id, category, last_acked_seq, last_batch_id,
                            sync_state, retry_count, last_error, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            r_role,
                            peer_device_id,
                            category.value,
                            new_seq,
                            new_batch,
                            sync_state.value,
                            new_retry,
                            safe_err,
                            now,
                        ),
                    )
            finally:
                conn.close()
        return SyncCursor(
            peer_device_id=peer_device_id,
            category=category.value,
            last_acked_seq=new_seq,
            last_batch_id=new_batch,
            sync_state=sync_state,
            retry_count=new_retry,
            last_error=safe_err,
            updated_at_utc=now,
        )

    def has_acknowledged_batch(self, batch_id: str, peer_device_id: str, *, role: Optional[str] = None) -> bool:
        r_role = role or self.default_role
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT ack_id FROM distributed_sync_acknowledgements WHERE role = ? AND batch_id = ? AND peer_device_id = ?",
                    (r_role, batch_id, peer_device_id),
                ).fetchone()
                return row is not None
            finally:
                conn.close()

    def record_acknowledgement(self, ack: SyncAcknowledgement, *, role: Optional[str] = None) -> bool:
        r_role = role or self.default_role
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    existing = conn.execute(
                        "SELECT ack_id FROM distributed_sync_acknowledgements WHERE role = ? AND batch_id = ? AND peer_device_id = ?",
                        (r_role, ack.batch_id, ack.peer_device_id),
                    ).fetchone()
                    if existing is not None:
                        return False
                    conn.execute(
                        """
                        INSERT INTO distributed_sync_acknowledgements (
                            ack_id, role, batch_id, peer_device_id, cursor_seq,
                            record_ids_json, applied_count, rejected_count, conflict_count, acked_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ack.ack_id,
                            r_role,
                            ack.batch_id,
                            ack.peer_device_id,
                            int(ack.cursor_seq),
                            json.dumps(list(ack.applied_record_ids)),
                            len(ack.applied_record_ids),
                            len(ack.rejected_record_ids),
                            len(ack.conflict_ids),
                            ack.acked_at_utc,
                        ),
                    )
                    return True
            finally:
                conn.close()

    def save_conflict(self, conflict: SyncConflict, *, role: Optional[str] = None) -> None:
        r_role = role or self.default_role
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO distributed_sync_conflicts (
                            conflict_id, role, record_id, category, conflict_reason,
                            local_record_json, remote_record_json, resolution_strategy,
                            status, detected_at, resolved_at, resolved_by
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            conflict.conflict_id,
                            r_role,
                            conflict.record_id,
                            conflict.category.value,
                            conflict.conflict_reason[:300],
                            json.dumps(conflict.local_record or {}, sort_keys=True, default=str),
                            json.dumps(conflict.remote_record or {}, sort_keys=True, default=str),
                            conflict.resolution_strategy.value,
                            conflict.status.value,
                            conflict.detected_at_utc,
                            conflict.resolved_at_utc,
                            conflict.resolved_by,
                        ),
                    )
            finally:
                conn.close()

    def list_conflicts(
        self,
        *,
        status: Optional[SyncConflictStatus] = None,
        role: Optional[str] = None,
        limit: int = 50,
    ) -> List[SyncConflict]:
        r_role = role or self.default_role
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                if status is not None:
                    rows = conn.execute(
                        "SELECT * FROM distributed_sync_conflicts WHERE role = ? AND status = ? ORDER BY detected_at DESC LIMIT ?",
                        (r_role, status.value, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM distributed_sync_conflicts WHERE role = ? ORDER BY detected_at DESC LIMIT ?",
                        (r_role, limit),
                    ).fetchall()
                out: List[SyncConflict] = []
                for row in rows:
                    out.append(
                        SyncConflict(
                            conflict_id=row["conflict_id"],
                            record_id=row["record_id"],
                            category=SyncRecordCategory(row["category"]),
                            conflict_reason=row["conflict_reason"],
                            local_record=json.loads(row["local_record_json"] or "{}") or None,
                            remote_record=json.loads(row["remote_record_json"] or "{}") or None,
                            resolution_strategy=SyncConflictStrategy(row["resolution_strategy"]),
                            status=SyncConflictStatus(row["status"]),
                            detected_at_utc=row["detected_at"],
                            resolved_at_utc=row["resolved_at"],
                            resolved_by=row["resolved_by"],
                        )
                    )
                return out
            finally:
                conn.close()

    def resolve_conflict(
        self,
        conflict_id: str,
        *,
        resolution: SyncConflictStatus,
        resolved_by: str = "hub_user",
        role: Optional[str] = None,
    ) -> Optional[SyncConflict]:
        r_role = role or self.default_role
        now = utc_now_iso()
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    row = conn.execute(
                        "SELECT * FROM distributed_sync_conflicts WHERE role = ? AND conflict_id = ?",
                        (r_role, conflict_id),
                    ).fetchone()
                    if row is None:
                        return None
                    conn.execute(
                        "UPDATE distributed_sync_conflicts SET status = ?, resolved_at = ?, resolved_by = ? WHERE conflict_id = ?",
                        (resolution.value, now, resolved_by, conflict_id),
                    )
                    if resolution == SyncConflictStatus.RESOLVED_HUB_WINS and row["remote_record_json"]:
                        remote_dict = json.loads(row["remote_record_json"])
                        if remote_dict:
                            win_rec = SyncRecord.from_wire_dict(remote_dict)
                            win_rec.version = max(win_rec.version, int((json.loads(row["local_record_json"] or "{}") or {}).get("version", 0)) + 1)
                            win_rec.content_digest = win_rec.compute_content_digest()
                            # Apply clean resolved version after releasing transaction below
                            self._deferred_winner = (win_rec, r_role)
                    else:
                        self._deferred_winner = None
            finally:
                conn.close()

        winner = getattr(self, "_deferred_winner", None)
        self._deferred_winner = None
        if winner is not None:
            self.upsert_record(winner[0], role=winner[1], local_dirty=False)
        return next((c for c in self.list_conflicts(role=r_role, limit=100) if c.conflict_id == conflict_id), None)

    def append_history(
        self,
        *,
        batch_id: str,
        peer_device_id: str,
        operation: str,
        status: str,
        details: str = "",
        role: Optional[str] = None,
    ) -> None:
        r_role = role or self.default_role
        now = utc_now_iso()
        safe_details = redact_text(details)[:300]
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO distributed_sync_history (
                            role, batch_id, peer_device_id, operation, status, details, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (r_role, batch_id, peer_device_id, operation, status, safe_details, now),
                    )
            finally:
                conn.close()

    def recover_on_startup(self, *, role: Optional[str] = None) -> int:
        """Reset any interrupted SYNCING cursors cleanly without advancing last_acked_seq."""
        r_role = role or self.default_role
        now = utc_now_iso()
        with self._lock, self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        """
                        UPDATE distributed_sync_cursors
                        SET sync_state = 'INTERRUPTED',
                            last_error = 'Process restarted while synchronization batch was in flight.',
                            updated_at = ?
                        WHERE role = ? AND sync_state = 'SYNCING'
                        """,
                        (now, r_role),
                    )
                    return int(cur.rowcount)
            finally:
                conn.close()
