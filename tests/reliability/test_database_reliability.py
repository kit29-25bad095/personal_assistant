"""Stage 3: SQLite WAL, concurrent contention, backup/restore, corruption & audit tamper tests."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from jarvis.memory.database import DatabaseManager
from jarvis.memory.memory_service import MemoryService
from jarvis.memory.models import MemoryQuery
from jarvis.memory.repository import MemoryRepository
from jarvis.security.models import SecurityDecisionType, UnifiedRiskLevel
from jarvis.security.security_repository import SecurityRepository


class TestDatabaseReliability(unittest.TestCase):
    """Validate SQLite durability, rollback, hot backup/restore, corruption failure, and FTS integrity."""

    def test_wal_mode_integrity_and_concurrent_read_write_contention(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DatabaseManager(Path(tmp) / "wal_stress.db")
            repo = MemoryRepository(db)

            def _op(idx: int):
                repo.save_note(f"Content payload {idx}", title=f"Note-{idx}", category="rel")
                return len(repo.search_notes("Content"))

            with ThreadPoolExecutor(max_workers=6) as pool:
                counts = list(pool.map(_op, range(24)))

            self.assertEqual(len(counts), 24)
            ok, msg = db.verify_integrity()
            self.assertTrue(ok, msg)

    def test_failed_transaction_rolls_back_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DatabaseManager(Path(tmp) / "rollback.db")
            conn = db.get_connection()
            try:
                try:
                    with conn:
                        conn.execute(
                            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                            ("atomic_key", "initial", "2026-12-02T00:00:00Z"),
                        )
                        raise RuntimeError("Simulated mid-transaction abort")
                except RuntimeError:
                    pass
                row = conn.execute("SELECT value FROM settings WHERE key = 'atomic_key'").fetchone()
                self.assertIsNone(row)
            finally:
                conn.close()

    def test_backup_restore_and_corrupt_source_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DatabaseManager(Path(tmp) / "primary.db")
            repo = MemoryRepository(db)
            repo.save_note("Critical persisted payload", title="PreservedTitle", category="important")

            backup_path = Path(tmp) / "backups" / "good_backup.db"
            db.backup_to(backup_path)
            self.assertTrue(backup_path.is_file())

            # Mutate live DB and restore cleanly from verified backup
            repo.save_note("Should vanish after restore", title="EphemeralTitle")
            db.restore_from(backup_path)
            ok, msg = db.verify_integrity()
            self.assertTrue(ok, msg)
            restored_notes = [n["title"] for n in repo.search_notes("Title")]
            self.assertIn("PreservedTitle", restored_notes)
            self.assertNotIn("EphemeralTitle", restored_notes)

            # Corrupt/invalid source file must fail safely without destroying primary DB
            corrupt_path = Path(tmp) / "corrupt.db"
            corrupt_path.write_bytes(b"NOT_A_VALID_SQLITE_HEADER_00000000" * 16)
            with self.assertRaises(sqlite3.DatabaseError):
                db.restore_from(corrupt_path)
            still_ok, _ = db.verify_integrity()
            self.assertTrue(still_ok)
            self.assertGreaterEqual(len(repo.search_notes("PreservedTitle")), 1)

    def test_corrupted_primary_database_detection_and_memory_fts_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "fts_and_sec.db"
            db = DatabaseManager(db_path)
            mem = MemoryService(db=db, semantic_enabled=False)
            mem.start(run_initial_maintenance=False)
            try:
                out = mem.remember(
                    "UniqueFTSDeleteToken98765 in project notes",
                    title="TokenNote",
                    project_id="rel-fts",
                )
                mid = out.record.memory_id
                mem.delete_memory(mid)
                found, _diag = mem.search(MemoryQuery(text="UniqueFTSDeleteToken98765"))
                self.assertEqual(len(found), 0)
            finally:
                mem.stop(timeout=2.0)

            # Corrupt DB detection via verify_integrity on broken copy
            bad_file = Path(tmp) / "broken_copy.db"
            bad_file.write_bytes(b"corrupted binary blob" * 32)
            bad_mgr = DatabaseManager.__new__(DatabaseManager)
            bad_mgr.db_path = bad_file
            ok, _msg = bad_mgr.verify_integrity()
            self.assertFalse(ok)

    def test_security_audit_chain_detects_sql_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DatabaseManager(Path(tmp) / "audit_tamper.db")
            sec = SecurityRepository(db)
            sec.append_audit(
                session_id="s1",
                subject="local_user",
                tool="tell_time",
                integration="",
                action="tell_time",
                resource="",
                risk_level="READ_ONLY",
                policy_decision="ALLOW",
                execution_result="SUCCESS",
            )
            sec.append_audit(
                session_id="s1",
                subject="local_user",
                tool="system_shutdown",
                integration="",
                action="system_shutdown",
                resource="",
                risk_level="CRITICAL",
                policy_decision="DENY",
                execution_result="DENIED",
                failure_reason="BLOCKED",
            )
            ok, _ = sec.verify_audit_chain()
            self.assertTrue(ok)

            # Tamper with stored decision directly in SQLite
            conn = db.get_connection()
            try:
                with conn:
                    conn.execute("UPDATE security_audit_chain SET policy_decision = 'ALLOW' WHERE seq = 2")
            finally:
                conn.close()

            tampered_ok, msg = sec.verify_audit_chain()
            self.assertFalse(tampered_ok)
            self.assertIn("tamper", msg.lower() + " hash mismatch")

    def test_missing_parent_directory_auto_created_and_missing_backup_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            nested = Path(tmp) / "deep" / "dir" / "auto_created.db"
            db = DatabaseManager(nested)
            self.assertTrue(nested.is_file())
            ok, msg = db.verify_integrity()
            self.assertTrue(ok, msg)
            with self.assertRaises(FileNotFoundError):
                db.restore_from(Path(tmp) / "does_not_exist.db")


if __name__ == "__main__":
    unittest.main()
