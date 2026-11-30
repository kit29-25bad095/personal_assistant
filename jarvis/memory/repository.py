"""Memory Repository handling all CRUD operations for conversations, notes, settings, and audits."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from jarvis.memory.database import DatabaseManager

logger = logging.getLogger("jarvis.memory.repository")


class MemoryRepository:
    """High-level repository for SQLite data management."""

    def __init__(self, db_manager: Optional[DatabaseManager] = None) -> None:
        self.db = db_manager or DatabaseManager()

    # -------------------------------------------------------------------------
    # Conversation History
    # -------------------------------------------------------------------------

    def add_message(
        self,
        role: str,
        content: str,
        session_id: str = "default",
        language: str = "en",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> int:
        """Record an incoming or generated conversation message."""
        now = datetime.now(timezone.utc).isoformat()
        meta_str = json.dumps(metadata or {}, ensure_ascii=False)
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        """
                        INSERT INTO conversations (session_id, timestamp, role, content, language, metadata_json)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (session_id, now, role, content, language, meta_str),
                    )
                    return cur.lastrowid or 0
            finally:
                conn.close()

    def get_conversation_history(
        self, session_id: str = "default", limit: int = 20
    ) -> List[Dict[str, Any]]:
        """Retrieve chronological history for a session."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                cur = conn.execute(
                    """
                    SELECT id, session_id, timestamp, role, content, language, metadata_json
                    FROM (
                        SELECT * FROM conversations
                        WHERE session_id = ?
                        ORDER BY id DESC
                        LIMIT ?
                    )
                    ORDER BY id ASC
                    """,
                    (session_id, limit),
                )
                results = []
                for row in cur.fetchall():
                    results.append(
                        {
                            "id": row["id"],
                            "session_id": row["session_id"],
                            "timestamp": row["timestamp"],
                            "role": row["role"],
                            "content": row["content"],
                            "language": row["language"],
                            "metadata": json.loads(row["metadata_json"] or "{}"),
                        }
                    )
                return results
            finally:
                conn.close()

    def clear_conversation(self, session_id: str = "default") -> int:
        """Clear conversation history for a session."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        "DELETE FROM conversations WHERE session_id = ?",
                        (session_id,),
                    )
                    return cur.rowcount
            finally:
                conn.close()

    # -------------------------------------------------------------------------
    # Persistent Notes
    # -------------------------------------------------------------------------

    def save_note(
        self,
        content: str,
        title: Optional[str] = None,
        category: str = "general",
        tags: str = "",
    ) -> int:
        """Save a new user note."""
        now = datetime.now(timezone.utc).isoformat()
        if not title:
            first_line = content.strip().split("\n")[0]
            title = (first_line[:35] + "...") if len(first_line) > 35 else first_line
            if not title:
                title = "Untitled Note"

        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        """
                        INSERT INTO notes (title, content, category, tags, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (title, content, category, tags, now, now),
                    )
                    return cur.lastrowid or 0
            finally:
                conn.close()

    def search_notes(self, query: str) -> List[Dict[str, Any]]:
        """Search notes by keyword across title, content, and tags."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                pattern = f"%{query.strip()}%"
                cur = conn.execute(
                    """
                    SELECT id, title, content, category, tags, created_at, updated_at
                    FROM notes
                    WHERE title LIKE ? OR content LIKE ? OR tags LIKE ?
                    ORDER BY updated_at DESC
                    LIMIT 25
                    """,
                    (pattern, pattern, pattern),
                )
                return [dict(row) for row in cur.fetchall()]
            finally:
                conn.close()

    def list_notes(self, limit: int = 50) -> List[Dict[str, Any]]:
        """List all stored notes."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                cur = conn.execute(
                    """
                    SELECT id, title, content, category, tags, created_at, updated_at
                    FROM notes
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                )
                return [dict(row) for row in cur.fetchall()]
            finally:
                conn.close()

    def get_note(self, note_id: int) -> Optional[Dict[str, Any]]:
        """Retrieve a single note by its identifier."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                cur = conn.execute(
                    """
                    SELECT id, title, content, category, tags, created_at, updated_at
                    FROM notes
                    WHERE id = ?
                    """,
                    (note_id,),
                )
                row = cur.fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

    def delete_note(self, note_id: int) -> bool:
        """Delete a note by its identifier."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
                    return cur.rowcount > 0
            finally:
                conn.close()

    # -------------------------------------------------------------------------
    # Application Settings
    # -------------------------------------------------------------------------

    def set_setting(self, key: str, value: str) -> None:
        """Persist a configuration setting."""
        now = datetime.now(timezone.utc).isoformat()
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO settings (key, value, updated_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                        """,
                        (key, value, now),
                    )
            finally:
                conn.close()

    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        """Retrieve a persisted configuration setting."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                cur = conn.execute("SELECT value FROM settings WHERE key = ?", (key,))
                row = cur.fetchone()
                return row["value"] if row else default
            finally:
                conn.close()

    # -------------------------------------------------------------------------
    # Reminders
    # -------------------------------------------------------------------------

    def add_reminder(self, message: str, remind_at_iso: str) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        "INSERT INTO reminders (message, remind_at, status, created_at) VALUES (?, ?, 'pending', ?)",
                        (message, remind_at_iso, now),
                    )
                    return cur.lastrowid or 0
            finally:
                conn.close()

    def get_pending_reminders(self) -> List[Dict[str, Any]]:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                cur = conn.execute("SELECT * FROM reminders WHERE status = 'pending' ORDER BY remind_at ASC")
                return [dict(row) for row in cur.fetchall()]
            finally:
                conn.close()

    def get_due_reminders(self, now_iso: Optional[str] = None) -> List[Dict[str, Any]]:
        """Retrieve reminders whose scheduled time has arrived or passed."""
        cutoff = now_iso or datetime.now(timezone.utc).isoformat()
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                cur = conn.execute(
                    "SELECT * FROM reminders WHERE status = 'pending' AND remind_at <= ? ORDER BY remind_at ASC",
                    (cutoff,),
                )
                return [dict(row) for row in cur.fetchall()]
            finally:
                conn.close()

    def acquire_reminder_for_processing(self, reminder_id: int) -> bool:
        """Atomically transition a reminder from pending to processing to avoid double delivery."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        "UPDATE reminders SET status = 'processing' WHERE id = ? AND status = 'pending'",
                        (reminder_id,),
                    )
                    return cur.rowcount > 0
            finally:
                conn.close()

    def complete_reminder(self, reminder_id: int, delivered_at_iso: Optional[str] = None) -> bool:
        """Mark a reminder as successfully delivered."""
        now = delivered_at_iso or datetime.now(timezone.utc).isoformat()
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        "UPDATE reminders SET status = 'completed', delivered_at = ? WHERE id = ?",
                        (now, reminder_id),
                    )
                    return cur.rowcount > 0
            finally:
                conn.close()

    def fail_reminder(self, reminder_id: int) -> bool:
        """Record notification delivery failure."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        "UPDATE reminders SET status = 'failed' WHERE id = ?",
                        (reminder_id,),
                    )
                    return cur.rowcount > 0
            finally:
                conn.close()

    def cancel_reminder(self, reminder_id: int) -> bool:
        """Cancel an active or pending reminder."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        "UPDATE reminders SET status = 'cancelled' WHERE id = ? AND status IN ('pending', 'processing')",
                        (reminder_id,),
                    )
                    return cur.rowcount > 0
            finally:
                conn.close()

    def get_reminder_by_id(self, reminder_id: int) -> Optional[Dict[str, Any]]:
        """Fetch a specific reminder by ID."""
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                cur = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,))
                row = cur.fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

    # -------------------------------------------------------------------------
    # Audit Logs
    # -------------------------------------------------------------------------

    def log_audit(
        self,
        action_type: str,
        command: str,
        status: str,
        confirmed_by_user: bool = False,
        details: str = "",
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                with conn:
                    cur = conn.execute(
                        """
                        INSERT INTO audit_log (timestamp, action_type, command, status, confirmed_by_user, details)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (now, action_type, command, status, 1 if confirmed_by_user else 0, details),
                    )
                    return cur.lastrowid or 0
            finally:
                conn.close()

    def get_audit_logs(self, limit: int = 30) -> List[Dict[str, Any]]:
        with self.db._lock:
            conn = self.db.get_connection()
            try:
                cur = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))
                return [dict(row) for row in cur.fetchall()]
            finally:
                conn.close()

    # Legacy alias
    get_recent_audits = get_audit_logs
