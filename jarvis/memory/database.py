"""Thread-safe SQLite database manager for JARVIS."""

from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path
from typing import Optional

logger = logging.getLogger("jarvis.memory.database")


class DatabaseManager:
    """Manages SQLite connection lifecycle, schemas, and thread safety."""

    SCHEMA_VERSION = 2

    def __init__(self, db_path: str | Path = "data/jarvis.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.init_schema()

    def get_connection(self) -> sqlite3.Connection:
        """Create and configure a thread-safe connection with WAL mode."""
        conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=15.0,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def init_schema(self) -> None:
        """Create tables, indexes, and schema tracking metadata."""
        with self._lock:
            conn = self.get_connection()
            try:
                with conn:
                    conn.executescript(
                        """
                        CREATE TABLE IF NOT EXISTS schema_meta (
                            version INTEGER PRIMARY KEY,
                            updated_at TEXT NOT NULL
                        );

                        CREATE TABLE IF NOT EXISTS conversations (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            session_id TEXT NOT NULL,
                            timestamp TEXT NOT NULL,
                            role TEXT NOT NULL, -- 'user', 'assistant', 'system'
                            content TEXT NOT NULL,
                            language TEXT DEFAULT 'en',
                            metadata_json TEXT DEFAULT '{}'
                        );

                        CREATE INDEX IF NOT EXISTS idx_conv_session 
                            ON conversations(session_id, id);

                        CREATE TABLE IF NOT EXISTS notes (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            title TEXT NOT NULL,
                            content TEXT NOT NULL,
                            category TEXT DEFAULT 'general',
                            tags TEXT DEFAULT '',
                            created_at TEXT NOT NULL,
                            updated_at TEXT NOT NULL
                        );

                        CREATE INDEX IF NOT EXISTS idx_notes_search 
                            ON notes(title, content, tags);

                        CREATE TABLE IF NOT EXISTS settings (
                            key TEXT PRIMARY KEY,
                            value TEXT NOT NULL,
                            updated_at TEXT NOT NULL
                        );

                        CREATE TABLE IF NOT EXISTS reminders (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            message TEXT NOT NULL,
                            remind_at TEXT NOT NULL,
                            status TEXT DEFAULT 'pending', -- 'pending', 'processing', 'completed', 'cancelled', 'failed'
                            created_at TEXT NOT NULL,
                            delivered_at TEXT
                        );

                        CREATE INDEX IF NOT EXISTS idx_reminders_due 
                            ON reminders(status, remind_at);

                        CREATE TABLE IF NOT EXISTS audit_log (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            timestamp TEXT NOT NULL,
                            action_type TEXT NOT NULL,
                            command TEXT NOT NULL,
                            status TEXT NOT NULL, -- 'executed', 'rejected', 'blocked', 'pending'
                            confirmed_by_user INTEGER DEFAULT 0,
                            details TEXT DEFAULT ''
                        );
                        """
                    )
                    # Check and migrate columns on reminders table if needed
                    cols = [row["name"] for row in conn.execute("PRAGMA table_info(reminders)").fetchall()]
                    if "delivered_at" not in cols:
                        conn.execute("ALTER TABLE reminders ADD COLUMN delivered_at TEXT")

                    # Record schema meta
                    from datetime import datetime, timezone
                    now_iso = datetime.now(timezone.utc).isoformat()
                    conn.execute(
                        "INSERT OR REPLACE INTO schema_meta (version, updated_at) VALUES (?, ?)",
                        (self.SCHEMA_VERSION, now_iso),
                    )
            except Exception as exc:
                logger.error(f"Failed to initialize SQLite schema: {exc}")
                raise
            finally:
                conn.close()

    def verify_integrity(self) -> tuple[bool, str]:
        """Run SQLite PRAGMA integrity_check safely without throwing."""
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=5.0)
            try:
                rows = conn.execute("PRAGMA integrity_check;").fetchall()
                msgs = [str(r[0]) for r in rows] if rows else []
                ok = msgs == ["ok"]
                return ok, "; ".join(msgs) if msgs else "no integrity rows returned"
            finally:
                conn.close()
        except Exception as exc:
            return False, str(exc)

    def backup_to(self, dest_path: str | Path) -> Path:
        """Create a consistent SQLite online backup of this WAL database."""
        target = Path(dest_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            src_conn = self.get_connection()
            dst_conn = sqlite3.connect(str(target), timeout=15.0)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
        return target

    def restore_from(self, src_path: str | Path) -> None:
        """Validate source backup integrity and safely restore into active database."""
        source = Path(src_path)
        if not source.is_file():
            raise FileNotFoundError(f"Backup file does not exist: {source}")
        probe = sqlite3.connect(str(source), timeout=5.0)
        try:
            rows = probe.execute("PRAGMA integrity_check;").fetchall()
            if [str(r[0]) for r in rows] != ["ok"]:
                raise sqlite3.DatabaseError(f"Backup failed integrity check: {rows}")
        finally:
            probe.close()

        with self._lock:
            src_conn = sqlite3.connect(str(source), timeout=15.0)
            dst_conn = self.get_connection()
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
