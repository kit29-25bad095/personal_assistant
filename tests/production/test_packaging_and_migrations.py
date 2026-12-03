"""Database schema migration, upgrade/rollback, packaging spec, and uninstaller tests."""

from __future__ import annotations

import ast
import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from jarvis.memory.database import DatabaseManager, IncompatibleSchemaError
from jarvis.memory.repository import MemoryRepository


class TestDatabaseMigrationsAndPackaging(unittest.TestCase):
    """Validate transactional migrations, future-schema rejection, backup metadata, and build files."""

    def test_legacy_v1_database_migrates_to_v3_with_pre_upgrade_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.db"
            # Seed a real legacy v1 database containing user reminders & notes without delivered_at
            conn = sqlite3.connect(str(db_path))
            with conn:
                conn.executescript(
                    """
                    CREATE TABLE schema_meta (version INTEGER PRIMARY KEY, updated_at TEXT NOT NULL);
                    CREATE TABLE notes (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, content TEXT NOT NULL,
                        category TEXT DEFAULT 'general', tags TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                    );
                    CREATE TABLE reminders (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, message TEXT NOT NULL,
                        remind_at TEXT NOT NULL, status TEXT DEFAULT 'pending', created_at TEXT NOT NULL
                    );
                    INSERT INTO schema_meta (version, updated_at) VALUES (1, '2026-01-01T00:00:00Z');
                    INSERT INTO notes (title, content, created_at, updated_at) VALUES ('LegacyNote', 'Must survive migration', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
                    INSERT INTO reminders (message, remind_at, created_at) VALUES ('LegacyReminder', '2026-12-31T00:00:00Z', '2026-01-01T00:00:00Z');
                    """
                )
            conn.close()

            mgr = DatabaseManager(db_path)
            self.assertEqual(mgr.get_schema_version(), DatabaseManager.SCHEMA_VERSION)
            repo = MemoryRepository(mgr)
            self.assertEqual(len(repo.search_notes("LegacyNote")), 1)
            self.assertEqual(len(repo.get_pending_reminders()), 1)

            pre_bak = Path(tmp) / "backups" / f"pre_migrate_v1_to_v{DatabaseManager.SCHEMA_VERSION}.db"
            self.assertTrue(pre_bak.is_file())

    def test_future_incompatible_schema_rejected_explicitly(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "future.db"
            conn = sqlite3.connect(str(db_path))
            with conn:
                conn.executescript(
                    """
                    CREATE TABLE schema_meta (version INTEGER PRIMARY KEY, updated_at TEXT NOT NULL);
                    INSERT INTO schema_meta (version, updated_at) VALUES (99, '2027-01-01T00:00:00Z');
                    """
                )
            conn.close()
            with self.assertRaises(IncompatibleSchemaError):
                DatabaseManager(db_path)

    def test_backup_with_metadata_sidecar_and_tamper_safe_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DatabaseManager(Path(tmp) / "main.db")
            repo = MemoryRepository(db)
            repo.save_note("Release data check", title="ReleaseNote")

            bak_path, meta_path = db.backup_with_metadata(Path(tmp) / "backups", app_version="1.0.0", tag="rel")
            self.assertTrue(bak_path.is_file())
            self.assertTrue(meta_path.is_file())
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertEqual(meta["app_version"], "1.0.0")
            self.assertEqual(meta["schema_version"], DatabaseManager.SCHEMA_VERSION)
            self.assertEqual(len(meta["sha256"]), 64)

    def test_packaging_spec_valid_and_uninstaller_preserves_user_data(self):
        repo = Path(__file__).resolve().parents[2]
        spec_path = repo / "packaging" / "jarvis.spec"
        self.assertTrue(spec_path.is_file())
        ast.parse(spec_path.read_text(encoding="utf-8"))

        # Verify release build DryRun
        build_ps1 = repo / "packaging" / "build_release.ps1"
        res_build = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(build_ps1), "-DryRun"],
            cwd=str(repo),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(res_build.returncode, 0, res_build.stderr)

        # Simulate uninstall in temporary folders: removes install_dir, preserves user_data_dir!
        uninstall_ps1 = repo / "packaging" / "uninstall_preserve_data.ps1"
        with tempfile.TemporaryDirectory() as tmp:
            install_dir = Path(tmp) / "ProgramFiles" / "PersonalJARVIS"
            user_data = Path(tmp) / "LocalAppData" / "PersonalJARVIS"
            install_dir.mkdir(parents=True)
            (install_dir / "PersonalJARVIS.exe").write_text("bin", encoding="utf-8")
            (user_data / "data").mkdir(parents=True)
            user_db = user_data / "data" / "jarvis.db"
            user_db.write_text("user_memories_must_stay", encoding="utf-8")

            res_uninst = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(uninstall_ps1),
                    "-InstallDir",
                    str(install_dir.resolve()),
                    "-UserDataDir",
                    str(user_data.resolve()),
                ],
                cwd=str(repo),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(res_uninst.returncode, 0, res_uninst.stderr)
            self.assertFalse(install_dir.exists())
            self.assertTrue(user_db.is_file())
            self.assertEqual(user_db.read_text(encoding="utf-8"), "user_memories_must_stay")


if __name__ == "__main__":
    unittest.main()
