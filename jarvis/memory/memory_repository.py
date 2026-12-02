"""SQLite WAL persistence for Phase T9 Structured Memories, FTS5 index, versions, conflicts, and embeddings."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from jarvis.memory.database import DatabaseManager
from jarvis.memory.exceptions import MemoryNotFoundError
from jarvis.memory.memory_embeddings import decode_vector, encode_vector
from jarvis.memory.models import (
    ConfirmationStatus,
    MemoryCategory,
    MemoryConflict,
    MemoryRecord,
    MemoryStats,
    MemoryStatus,
    MemoryVersion,
    PrivacyClassification,
    SourceType,
    compute_content_hash,
    utc_now_iso,
)

logger = logging.getLogger("jarvis.memory.structured_repository")


class StructuredMemoryRepository:
    """Thread-safe SQLite repository for Phase T9 typed memories, versioning, FTS5, and embeddings."""

    MEMORY_SCHEMA_VERSION = 1

    def __init__(self, db_manager: Optional[DatabaseManager] = None) -> None:
        self.db = db_manager or DatabaseManager()
        self.fts_available = False
        self.init_schema()

    def init_schema(self) -> None:
        """Create structured memory tables, indexes, and optional FTS5 index."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.executescript(
                        """
                        CREATE TABLE IF NOT EXISTS memory_schema_meta (
                            version INTEGER PRIMARY KEY,
                            updated_at TEXT NOT NULL
                        );

                        CREATE TABLE IF NOT EXISTS memories (
                            memory_id TEXT PRIMARY KEY,
                            category TEXT NOT NULL,
                            title TEXT NOT NULL,
                            content TEXT NOT NULL,
                            source TEXT NOT NULL DEFAULT 'user',
                            source_type TEXT NOT NULL,
                            source_ref TEXT NOT NULL DEFAULT '',
                            project_id TEXT NOT NULL DEFAULT '',
                            entity TEXT NOT NULL DEFAULT '',
                            structured_json TEXT NOT NULL DEFAULT '{}',
                            confidence REAL NOT NULL DEFAULT 0.85,
                            importance REAL NOT NULL DEFAULT 0.5,
                            status TEXT NOT NULL DEFAULT 'ACTIVE',
                            privacy TEXT NOT NULL DEFAULT 'PERSONAL',
                            confirmation_status TEXT NOT NULL DEFAULT 'UNCONFIRMED',
                            provenance_summary TEXT NOT NULL DEFAULT '',
                            version INTEGER NOT NULL DEFAULT 1,
                            previous_version_id TEXT,
                            related_ids_json TEXT NOT NULL DEFAULT '[]',
                            tags_json TEXT NOT NULL DEFAULT '[]',
                            retrieval_meta_json TEXT NOT NULL DEFAULT '{}',
                            embedding_ref TEXT,
                            content_hash TEXT NOT NULL,
                            created_at TEXT NOT NULL,
                            updated_at TEXT NOT NULL,
                            accessed_at TEXT,
                            expires_at TEXT
                        );

                        CREATE INDEX IF NOT EXISTS idx_memories_cat_status
                            ON memories(category, status);
                        CREATE INDEX IF NOT EXISTS idx_memories_project
                            ON memories(project_id, status);
                        CREATE INDEX IF NOT EXISTS idx_memories_hash
                            ON memories(content_hash);
                        CREATE INDEX IF NOT EXISTS idx_memories_expires
                            ON memories(status, expires_at);
                        CREATE INDEX IF NOT EXISTS idx_memories_updated
                            ON memories(updated_at DESC);

                        CREATE TABLE IF NOT EXISTS memory_versions (
                            version_id TEXT PRIMARY KEY,
                            memory_id TEXT NOT NULL,
                            version INTEGER NOT NULL,
                            title TEXT NOT NULL,
                            content TEXT NOT NULL,
                            structured_json TEXT NOT NULL DEFAULT '{}',
                            source_type TEXT NOT NULL,
                            source_ref TEXT NOT NULL DEFAULT '',
                            confidence REAL NOT NULL,
                            confirmation_status TEXT NOT NULL,
                            change_reason TEXT NOT NULL DEFAULT '',
                            created_at TEXT NOT NULL,
                            FOREIGN KEY(memory_id) REFERENCES memories(memory_id) ON DELETE CASCADE
                        );

                        CREATE INDEX IF NOT EXISTS idx_mem_versions_mem
                            ON memory_versions(memory_id, version DESC);

                        CREATE TABLE IF NOT EXISTS memory_conflicts (
                            conflict_id TEXT PRIMARY KEY,
                            existing_memory_id TEXT NOT NULL,
                            candidate_title TEXT NOT NULL,
                            candidate_content TEXT NOT NULL,
                            candidate_source_type TEXT NOT NULL,
                            candidate_source_ref TEXT NOT NULL DEFAULT '',
                            candidate_confidence REAL NOT NULL DEFAULT 0.5,
                            reason TEXT NOT NULL DEFAULT '',
                            status TEXT NOT NULL DEFAULT 'OPEN',
                            resolution_notes TEXT NOT NULL DEFAULT '',
                            created_at TEXT NOT NULL,
                            resolved_at TEXT,
                            FOREIGN KEY(existing_memory_id) REFERENCES memories(memory_id) ON DELETE CASCADE
                        );

                        CREATE INDEX IF NOT EXISTS idx_mem_conflicts_status
                            ON memory_conflicts(status, created_at DESC);

                        CREATE TABLE IF NOT EXISTS memory_embeddings (
                            memory_id TEXT PRIMARY KEY,
                            model_name TEXT NOT NULL,
                            embed_version TEXT NOT NULL,
                            dimension INTEGER NOT NULL,
                            vector_blob BLOB NOT NULL,
                            updated_at TEXT NOT NULL,
                            FOREIGN KEY(memory_id) REFERENCES memories(memory_id) ON DELETE CASCADE
                        );

                        CREATE TABLE IF NOT EXISTS memory_audit_events (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            timestamp TEXT NOT NULL,
                            action TEXT NOT NULL,
                            memory_id TEXT NOT NULL DEFAULT '',
                            status TEXT NOT NULL DEFAULT 'OK',
                            details TEXT NOT NULL DEFAULT ''
                        );

                        CREATE INDEX IF NOT EXISTS idx_mem_audit_time
                            ON memory_audit_events(id DESC);
                        """
                    )
                    try:
                        conn.execute(
                            """
                            CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                                memory_id UNINDEXED,
                                title,
                                content,
                                tags,
                                project_id
                            )
                            """
                        )
                        self.fts_available = True
                    except sqlite3.OperationalError as fts_exc:
                        logger.warning(f"SQLite FTS5 unavailable, using LIKE lexical fallback: {fts_exc}")
                        self.fts_available = False

                    conn.execute(
                        "INSERT OR REPLACE INTO memory_schema_meta (version, updated_at) VALUES (?, ?)",
                        (self.MEMORY_SCHEMA_VERSION, utc_now_iso()),
                    )
            finally:
                conn.close()

    # -------------------------------------------------------------------------
    # Row conversion & FTS sync helpers
    # -------------------------------------------------------------------------

    def _row_to_record(self, row: sqlite3.Row) -> MemoryRecord:
        return MemoryRecord(
            memory_id=row["memory_id"],
            category=MemoryCategory(row["category"]),
            title=row["title"],
            content=row["content"],
            source=row["source"],
            source_type=SourceType(row["source_type"]),
            source_ref=row["source_ref"],
            project_id=row["project_id"],
            entity=row["entity"],
            structured_data=json.loads(row["structured_json"] or "{}"),
            confidence=float(row["confidence"]),
            importance=float(row["importance"]),
            status=MemoryStatus(row["status"]),
            privacy=PrivacyClassification(row["privacy"]),
            confirmation_status=ConfirmationStatus(row["confirmation_status"]),
            provenance_summary=row["provenance_summary"],
            version=int(row["version"]),
            previous_version_id=row["previous_version_id"],
            related_memory_ids=json.loads(row["related_ids_json"] or "[]"),
            tags=json.loads(row["tags_json"] or "[]"),
            retrieval_metadata=json.loads(row["retrieval_meta_json"] or "{}"),
            embedding_ref=row["embedding_ref"],
            content_hash=row["content_hash"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            accessed_at=row["accessed_at"],
            expires_at=row["expires_at"],
        )

    def _sync_fts_insert_or_replace(self, conn: sqlite3.Connection, rec: MemoryRecord) -> None:
        if not self.fts_available:
            return
        conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (rec.memory_id,))
        conn.execute(
            """
            INSERT INTO memories_fts (memory_id, title, content, tags, project_id)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                rec.memory_id,
                rec.title,
                rec.content,
                " ".join(rec.tags),
                rec.project_id,
            ),
        )

    def _delete_fts_row(self, conn: sqlite3.Connection, memory_id: str) -> None:
        if not self.fts_available:
            return
        conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (memory_id,))

    # -------------------------------------------------------------------------
    # CRUD & Versioning
    # -------------------------------------------------------------------------

    def create_memory(self, record: MemoryRecord, change_reason: str = "initial_create") -> MemoryRecord:
        """Persist a new structured memory and record version 1 snapshot."""
        now = utc_now_iso()
        record.created_at = record.created_at or now
        record.updated_at = record.updated_at or now
        if not record.content_hash:
            record.content_hash = compute_content_hash(
                record.category.value, record.project_id, record.title, record.content
            )

        version_id = f"mver_{uuid.uuid4().hex[:12]}"
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO memories (
                            memory_id, category, title, content, source, source_type, source_ref,
                            project_id, entity, structured_json, confidence, importance, status,
                            privacy, confirmation_status, provenance_summary, version, previous_version_id,
                            related_ids_json, tags_json, retrieval_meta_json, embedding_ref,
                            content_hash, created_at, updated_at, accessed_at, expires_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            record.memory_id,
                            record.category.value,
                            record.title,
                            record.content,
                            record.source,
                            record.source_type.value,
                            record.source_ref,
                            record.project_id,
                            record.entity,
                            json.dumps(record.structured_data, ensure_ascii=False),
                            float(record.confidence),
                            float(record.importance),
                            record.status.value,
                            record.privacy.value,
                            record.confirmation_status.value,
                            record.provenance_summary,
                            int(record.version),
                            record.previous_version_id,
                            json.dumps(record.related_memory_ids, ensure_ascii=False),
                            json.dumps(record.tags, ensure_ascii=False),
                            json.dumps(record.retrieval_metadata, ensure_ascii=False),
                            record.embedding_ref,
                            record.content_hash,
                            record.created_at,
                            record.updated_at,
                            record.accessed_at,
                            record.expires_at,
                        ),
                    )
                    conn.execute(
                        """
                        INSERT INTO memory_versions (
                            version_id, memory_id, version, title, content, structured_json,
                            source_type, source_ref, confidence, confirmation_status, change_reason, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            version_id,
                            record.memory_id,
                            int(record.version),
                            record.title,
                            record.content,
                            json.dumps(record.structured_data, ensure_ascii=False),
                            record.source_type.value,
                            record.source_ref,
                            float(record.confidence),
                            record.confirmation_status.value,
                            change_reason,
                            record.created_at,
                        ),
                    )
                    self._sync_fts_insert_or_replace(conn, record)
                return record
            finally:
                conn.close()

    def update_memory(
        self,
        record: MemoryRecord,
        create_version_snapshot: bool = True,
        change_reason: str = "updated",
    ) -> MemoryRecord:
        """Explicitly update an existing memory row while preserving history snapshots."""
        record.updated_at = utc_now_iso()
        record.content_hash = compute_content_hash(
            record.category.value, record.project_id, record.title, record.content
        )

        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    existing = conn.execute(
                        "SELECT memory_id, version FROM memories WHERE memory_id = ?",
                        (record.memory_id,),
                    ).fetchone()
                    if not existing:
                        raise MemoryNotFoundError(f"Memory '{record.memory_id}' not found.")

                    if create_version_snapshot:
                        record.previous_version_id = f"v{existing['version']}"
                        record.version = int(existing["version"]) + 1
                        version_id = f"mver_{uuid.uuid4().hex[:12]}"
                        conn.execute(
                            """
                            INSERT INTO memory_versions (
                                version_id, memory_id, version, title, content, structured_json,
                                source_type, source_ref, confidence, confirmation_status, change_reason, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                version_id,
                                record.memory_id,
                                record.version,
                                record.title,
                                record.content,
                                json.dumps(record.structured_data, ensure_ascii=False),
                                record.source_type.value,
                                record.source_ref,
                                float(record.confidence),
                                record.confirmation_status.value,
                                change_reason,
                                record.updated_at,
                            ),
                        )

                    conn.execute(
                        """
                        UPDATE memories
                        SET category = ?, title = ?, content = ?, source = ?, source_type = ?, source_ref = ?,
                            project_id = ?, entity = ?, structured_json = ?, confidence = ?, importance = ?,
                            status = ?, privacy = ?, confirmation_status = ?, provenance_summary = ?,
                            version = ?, previous_version_id = ?, related_ids_json = ?, tags_json = ?,
                            retrieval_meta_json = ?, embedding_ref = ?, content_hash = ?,
                            updated_at = ?, accessed_at = ?, expires_at = ?
                        WHERE memory_id = ?
                        """,
                        (
                            record.category.value,
                            record.title,
                            record.content,
                            record.source,
                            record.source_type.value,
                            record.source_ref,
                            record.project_id,
                            record.entity,
                            json.dumps(record.structured_data, ensure_ascii=False),
                            float(record.confidence),
                            float(record.importance),
                            record.status.value,
                            record.privacy.value,
                            record.confirmation_status.value,
                            record.provenance_summary,
                            int(record.version),
                            record.previous_version_id,
                            json.dumps(record.related_memory_ids, ensure_ascii=False),
                            json.dumps(record.tags, ensure_ascii=False),
                            json.dumps(record.retrieval_metadata, ensure_ascii=False),
                            record.embedding_ref,
                            record.content_hash,
                            record.updated_at,
                            record.accessed_at,
                            record.expires_at,
                            record.memory_id,
                        ),
                    )
                    self._sync_fts_insert_or_replace(conn, record)
                return record
            finally:
                conn.close()

    def get_memory(self, memory_id: str, touch_access: bool = False) -> Optional[MemoryRecord]:
        """Fetch a single structured memory record by ID."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM memories WHERE memory_id = ?",
                    (memory_id,),
                ).fetchone()
                if not row:
                    return None
                rec = self._row_to_record(row)
                if touch_access:
                    now = utc_now_iso()
                    with conn:
                        conn.execute(
                            "UPDATE memories SET accessed_at = ? WHERE memory_id = ?",
                            (now, memory_id),
                        )
                    rec.accessed_at = now
                return rec
            finally:
                conn.close()

    def find_by_hash(self, content_hash: str) -> Optional[MemoryRecord]:
        """Find an existing non-expired/non-rejected memory sharing a normalized hash."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    """
                    SELECT * FROM memories
                    WHERE content_hash = ? AND status NOT IN ('REJECTED', 'EXPIRED', 'SUPERSEDED')
                    LIMIT 1
                    """,
                    (content_hash,),
                ).fetchone()
                return self._row_to_record(row) if row else None
            finally:
                conn.close()

    def find_by_source_ref(self, source_ref: str) -> Optional[MemoryRecord]:
        """Find memory referencing an authoritative external record (e.g. note:3, t6:task_1)."""
        if not source_ref:
            return None
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM memories WHERE source_ref = ? LIMIT 1",
                    (source_ref,),
                ).fetchone()
                return self._row_to_record(row) if row else None
            finally:
                conn.close()

    def list_memories(
        self,
        *,
        categories: Optional[List[MemoryCategory]] = None,
        statuses: Optional[List[MemoryStatus]] = None,
        project_id: Optional[str] = None,
        include_restricted: bool = False,
        since_iso: Optional[str] = None,
        until_iso: Optional[str] = None,
        limit: int = 100,
    ) -> List[MemoryRecord]:
        """Bounded filtered listing of memories."""
        clauses: List[str] = []
        params: List[Any] = []

        if categories:
            placeholders = ",".join("?" for _ in categories)
            clauses.append(f"category IN ({placeholders})")
            params.extend(c.value for c in categories)

        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            clauses.append(f"status IN ({placeholders})")
            params.extend(s.value for s in statuses)

        if project_id:
            clauses.append("LOWER(project_id) = LOWER(?)")
            params.append(project_id.strip())

        if not include_restricted:
            clauses.append("category != ? AND privacy != ?")
            params.extend([MemoryCategory.RESTRICTED.value, PrivacyClassification.SENSITIVE_RESTRICTED.value])

        if since_iso:
            clauses.append("updated_at >= ?")
            params.append(since_iso)
        if until_iso:
            clauses.append("updated_at <= ?")
            params.append(until_iso)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        bounded_limit = max(1, min(int(limit), 1000))
        params.append(bounded_limit)

        with self.db._lock:
            conn = self.db.get_connection()
            try:
                cur = conn.execute(
                    f"SELECT * FROM memories {where_sql} ORDER BY updated_at DESC LIMIT ?",
                    tuple(params),
                )
                return [self._row_to_record(r) for r in cur.fetchall()]
            finally:
                conn.close()

    def fts_search_ids(self, query_text: str, limit: int = 50) -> List[Tuple[str, float]]:
        """Query SQLite FTS5 index returning (memory_id, normalized_rank) tuples."""
        if not self.fts_available:
            return []
        tokens = re.findall(r"[A-Za-z0-9_]+", query_text or "")
        if not tokens:
            return []
        # Prefix OR query avoids syntax errors on special characters
        fts_expr = " OR ".join(f"{tok}*" for tok in tokens[:8])
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute(
                    """
                    SELECT memory_id, bm25(memories_fts) AS rank
                    FROM memories_fts
                    WHERE memories_fts MATCH ?
                    ORDER BY rank ASC
                    LIMIT ?
                    """,
                    (fts_expr, max(1, min(limit, 200))),
                ).fetchall()
                results: List[Tuple[str, float]] = []
                for idx, row in enumerate(rows):
                    # Convert FTS5 negative bm25 rank into bounded [0.3, 1.0] lexical score
                    score = max(0.30, 1.0 - (idx * 0.05))
                    results.append((row["memory_id"], round(score, 4)))
                return results
            except sqlite3.OperationalError as exc:
                logger.debug(f"FTS search fallback for '{query_text}': {exc}")
                return []
            finally:
                conn.close()

    def delete_memory(self, memory_id: str) -> bool:
        """Immediately and completely delete a memory, its versions, conflicts, FTS entry, and embedding."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute("DELETE FROM memory_embeddings WHERE memory_id = ?", (memory_id,))
                    conn.execute("DELETE FROM memory_versions WHERE memory_id = ?", (memory_id,))
                    conn.execute("DELETE FROM memory_conflicts WHERE existing_memory_id = ?", (memory_id,))
                    self._delete_fts_row(conn, memory_id)
                    cur = conn.execute("DELETE FROM memories WHERE memory_id = ?", (memory_id,))
                    return cur.rowcount > 0
            finally:
                conn.close()

    def get_versions(self, memory_id: str) -> List[MemoryVersion]:
        """Return historical version snapshots for a memory record."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute(
                    "SELECT * FROM memory_versions WHERE memory_id = ? ORDER BY version DESC",
                    (memory_id,),
                ).fetchall()
                return [
                    MemoryVersion(
                        version_id=r["version_id"],
                        memory_id=r["memory_id"],
                        version=int(r["version"]),
                        title=r["title"],
                        content=r["content"],
                        structured_data=json.loads(r["structured_json"] or "{}"),
                        source_type=SourceType(r["source_type"]),
                        source_ref=r["source_ref"],
                        confidence=float(r["confidence"]),
                        confirmation_status=ConfirmationStatus(r["confirmation_status"]),
                        change_reason=r["change_reason"],
                        created_at=r["created_at"],
                    )
                    for r in rows
                ]
            finally:
                conn.close()

    # -------------------------------------------------------------------------
    # Conflicts
    # -------------------------------------------------------------------------

    def create_conflict(self, conflict: MemoryConflict) -> MemoryConflict:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO memory_conflicts (
                            conflict_id, existing_memory_id, candidate_title, candidate_content,
                            candidate_source_type, candidate_source_ref, candidate_confidence,
                            reason, status, resolution_notes, created_at, resolved_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            conflict.conflict_id,
                            conflict.existing_memory_id,
                            conflict.candidate_title,
                            conflict.candidate_content,
                            conflict.candidate_source_type.value,
                            conflict.candidate_source_ref,
                            float(conflict.candidate_confidence),
                            conflict.reason,
                            conflict.status,
                            conflict.resolution_notes,
                            conflict.created_at,
                            conflict.resolved_at,
                        ),
                    )
                return conflict
            finally:
                conn.close()

    def get_conflict(self, conflict_id: str) -> Optional[MemoryConflict]:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                r = conn.execute(
                    "SELECT * FROM memory_conflicts WHERE conflict_id = ?",
                    (conflict_id,),
                ).fetchone()
                if not r:
                    return None
                return MemoryConflict(
                    conflict_id=r["conflict_id"],
                    existing_memory_id=r["existing_memory_id"],
                    candidate_title=r["candidate_title"],
                    candidate_content=r["candidate_content"],
                    candidate_source_type=SourceType(r["candidate_source_type"]),
                    candidate_source_ref=r["candidate_source_ref"],
                    candidate_confidence=float(r["candidate_confidence"]),
                    reason=r["reason"],
                    status=r["status"],
                    resolution_notes=r["resolution_notes"],
                    created_at=r["created_at"],
                    resolved_at=r["resolved_at"],
                )
            finally:
                conn.close()

    def list_conflicts(self, status: Optional[str] = "OPEN", limit: int = 50) -> List[MemoryConflict]:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                if status:
                    rows = conn.execute(
                        "SELECT * FROM memory_conflicts WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                        (status, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM memory_conflicts ORDER BY created_at DESC LIMIT ?",
                        (limit,),
                    ).fetchall()
                return [
                    MemoryConflict(
                        conflict_id=r["conflict_id"],
                        existing_memory_id=r["existing_memory_id"],
                        candidate_title=r["candidate_title"],
                        candidate_content=r["candidate_content"],
                        candidate_source_type=SourceType(r["candidate_source_type"]),
                        candidate_source_ref=r["candidate_source_ref"],
                        candidate_confidence=float(r["candidate_confidence"]),
                        reason=r["reason"],
                        status=r["status"],
                        resolution_notes=r["resolution_notes"],
                        created_at=r["created_at"],
                        resolved_at=r["resolved_at"],
                    )
                    for r in rows
                ]
            finally:
                conn.close()

    def update_conflict_status(self, conflict_id: str, status: str, resolution_notes: str = "") -> bool:
        now = utc_now_iso()
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        """
                        UPDATE memory_conflicts
                        SET status = ?, resolution_notes = ?, resolved_at = ?
                        WHERE conflict_id = ?
                        """,
                        (status, resolution_notes, now, conflict_id),
                    )
                    return cur.rowcount > 0
            finally:
                conn.close()

    # -------------------------------------------------------------------------
    # Embeddings Storage (cascade-deleted on memory delete)
    # -------------------------------------------------------------------------

    def upsert_embedding(
        self, memory_id: str, model_name: str, embed_version: str, vector: List[float]
    ) -> None:
        blob = encode_vector(vector)
        now = utc_now_iso()
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO memory_embeddings (memory_id, model_name, embed_version, dimension, vector_blob, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(memory_id) DO UPDATE SET
                            model_name = excluded.model_name,
                            embed_version = excluded.embed_version,
                            dimension = excluded.dimension,
                            vector_blob = excluded.vector_blob,
                            updated_at = excluded.updated_at
                        """,
                        (memory_id, model_name, embed_version, len(vector), blob, now),
                    )
                    conn.execute(
                        "UPDATE memories SET embedding_ref = ? WHERE memory_id = ?",
                        (f"{model_name}:{embed_version}", memory_id),
                    )
            finally:
                conn.close()

    def get_embedding(self, memory_id: str) -> Optional[Tuple[str, str, List[float]]]:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute(
                    "SELECT model_name, embed_version, vector_blob FROM memory_embeddings WHERE memory_id = ?",
                    (memory_id,),
                ).fetchone()
                if not row:
                    return None
                return (row["model_name"], row["embed_version"], decode_vector(row["vector_blob"]))
            finally:
                conn.close()

    def get_embeddings_for_ids(self, memory_ids: List[str]) -> Dict[str, List[float]]:
        if not memory_ids:
            return {}
        placeholders = ",".join("?" for _ in memory_ids)
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute(
                    f"SELECT memory_id, vector_blob FROM memory_embeddings WHERE memory_id IN ({placeholders})",
                    tuple(memory_ids),
                ).fetchall()
                return {r["memory_id"]: decode_vector(r["vector_blob"]) for r in rows}
            finally:
                conn.close()

    def delete_embedding(self, memory_id: str) -> bool:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute("DELETE FROM memory_embeddings WHERE memory_id = ?", (memory_id,))
                    conn.execute("UPDATE memories SET embedding_ref = NULL WHERE memory_id = ?", (memory_id,))
                    return cur.rowcount > 0
            finally:
                conn.close()

    # -------------------------------------------------------------------------
    # Counts, Stats & Audit
    # -------------------------------------------------------------------------

    def count_memories(self) -> int:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                row = conn.execute("SELECT COUNT(*) AS c FROM memories").fetchone()
                return int(row["c"]) if row else 0
            finally:
                conn.close()

    def log_memory_audit(self, action: str, memory_id: str = "", status: str = "OK", details: str = "") -> None:
        now = utc_now_iso()
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO memory_audit_events (timestamp, action, memory_id, status, details)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (now, action, memory_id, status, details[:500]),
                    )
            finally:
                conn.close()

    def get_memory_audit_events(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                rows = conn.execute(
                    "SELECT * FROM memory_audit_events ORDER BY id DESC LIMIT ?",
                    (max(1, min(limit, 500)),),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def get_statistics(self) -> MemoryStats:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                total = conn.execute("SELECT COUNT(*) AS c FROM memories").fetchone()["c"]
                cat_rows = conn.execute(
                    "SELECT category, COUNT(*) AS c FROM memories GROUP BY category"
                ).fetchall()
                stat_rows = conn.execute(
                    "SELECT status, COUNT(*) AS c FROM memories GROUP BY status"
                ).fetchall()
                src_rows = conn.execute(
                    "SELECT source_type, COUNT(*) AS c FROM memories GROUP BY source_type"
                ).fetchall()
                restricted = conn.execute(
                    "SELECT COUNT(*) AS c FROM memories WHERE category = 'RESTRICTED' OR privacy = 'SENSITIVE_RESTRICTED'"
                ).fetchone()["c"]
                open_conf = conn.execute(
                    "SELECT COUNT(*) AS c FROM memory_conflicts WHERE status = 'OPEN'"
                ).fetchone()["c"]
                emb_cnt = conn.execute("SELECT COUNT(*) AS c FROM memory_embeddings").fetchone()["c"]

                stat_map = {r["status"]: int(r["c"]) for r in stat_rows}
                return MemoryStats(
                    total_memories=int(total),
                    active_memories=stat_map.get(MemoryStatus.ACTIVE.value, 0),
                    candidate_memories=stat_map.get(MemoryStatus.CANDIDATE.value, 0),
                    archived_memories=stat_map.get(MemoryStatus.ARCHIVED.value, 0),
                    expired_memories=stat_map.get(MemoryStatus.EXPIRED.value, 0),
                    conflicted_memories=stat_map.get(MemoryStatus.CONFLICTED.value, 0),
                    restricted_memories=int(restricted),
                    open_conflicts=int(open_conf),
                    embedded_count=int(emb_cnt),
                    by_category={r["category"]: int(r["c"]) for r in cat_rows},
                    by_source_type={r["source_type"]: int(r["c"]) for r in src_rows},
                    fts_available=self.fts_available,
                )
            finally:
                conn.close()
