"""Phase T14.1: Real packaged Windows executable, clean install, upgrade & artifact integrity tests."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DIST_DIR = REPO_ROOT / "dist" / "PersonalJARVIS"
DIST_EXE = DIST_DIR / "PersonalJARVIS.exe"


@unittest.skipUnless(DIST_EXE.is_file(), "Packaged executable dist/PersonalJARVIS/PersonalJARVIS.exe not built")
class TestPackagedWindowsDistribution(unittest.TestCase):
    """Validate real frozen executable artifact integrity, clean install, GUI boot & upgrade."""

    def test_release_artifact_integrity_checksums_and_no_secret_leak(self):
        manifest_path = DIST_DIR / "release_manifest.json"
        sums_path = DIST_DIR / "SHA256SUMS.txt"
        self.assertTrue(manifest_path.is_file())
        self.assertTrue(sums_path.is_file())

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "1.0.0")
        self.assertEqual(manifest["schema_version"], 3)

        bundled = [p.relative_to(DIST_DIR).as_posix() for p in DIST_DIR.rglob("*") if p.is_file()]
        self.assertNotIn(".env", bundled)
        self.assertFalse(any(f.endswith(".db") or f.endswith(".log") for f in bundled))

        verified = 0
        for line in sums_path.read_text(encoding="utf-8").splitlines():
            clean = line.strip()
            if not clean or "  " not in clean:
                continue
            digest, rel = clean.split("  ", 1)
            if rel == "SHA256SUMS.txt":
                continue
            target = DIST_DIR / rel
            self.assertTrue(target.is_file(), f"Missing hashed artifact: {rel}")
            actual = hashlib.sha256(target.read_bytes()).hexdigest().upper()
            self.assertEqual(actual, digest.upper(), f"SHA-256 mismatch on {rel}")
            verified += 1
        self.assertGreater(verified, 100)

    def test_clean_install_frozen_exe_launch_backup_gui_and_v1_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            troot = Path(tmp)
            inst_dir = troot / "Program Install Dir" / "PersonalJARVIS"
            shutil.copytree(DIST_DIR, inst_dir)
            exe = inst_dir / "PersonalJARVIS.exe"

            profile_dir = troot / "Maya தமிழ் UserProfile"
            profile_dir.mkdir(parents=True)
            env = dict(os.environ)
            env["LOCALAPPDATA"] = str(profile_dir)
            for k in ("JARVIS_ENV", "JARVIS_DB_PATH", "JARVIS_DATA_DIR"):
                env.pop(k, None)
            env["JARVIS_LLM_PROVIDER"] = "mock"
            env["JARVIS_MEMORY_SEMANTIC_ENABLED"] = "false"

            # Clean isolated install commands
            diag_file = troot / "frozen_diag.json"
            r_diag = subprocess.run([str(exe), "--export-diagnostics", str(diag_file)], cwd=str(troot), env=env, timeout=60, check=False)
            self.assertEqual(r_diag.returncode, 0)
            r_bak = subprocess.run([str(exe), "--backup-db"], cwd=str(troot), env=env, timeout=60, check=False)
            self.assertEqual(r_bak.returncode, 0)
            r_qry = subprocess.run(
                [str(exe), "--query", "take a note titled PackagedNote: persistent check"],
                cwd=str(troot),
                env=env,
                timeout=60,
                check=False,
            )
            self.assertEqual(r_qry.returncode, 0)

            user_base = profile_dir / "PersonalJARVIS"
            self.assertTrue((user_base / "data" / "jarvis.db").is_file())
            self.assertTrue((user_base / "logs" / "jarvis.log").is_file())
            self.assertGreaterEqual(len(list((user_base / "backups").glob("*.db"))), 1)
            self.assertFalse((inst_dir / "data").exists())

            diag = json.loads(diag_file.read_text(encoding="utf-8"))
            self.assertTrue(diag["build"]["frozen_build"])
            self.assertEqual(diag["config"]["environment"], "production")
            self.assertEqual(diag["diagnostics"]["lifecycle_state"], "READY")

            # Offscreen GUI startup probe for packaged EXE
            gui_env = dict(env)
            gui_env["QT_QPA_PLATFORM"] = "offscreen"
            proc = subprocess.Popen([str(exe), "--gui"], cwd=str(troot), env=gui_env)
            try:
                rc = proc.wait(timeout=4)
                self.fail(f"Packaged GUI exited prematurely with code {rc}")
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=5)

            # Simulate v1 -> v3 upgrade in separate isolated Unicode user profile
            up_prof = troot / "Upgrade தமிழ் Profile"
            up_data = up_prof / "PersonalJARVIS" / "data"
            up_data.mkdir(parents=True)
            conn = sqlite3.connect(str(up_data / "jarvis.db"))
            with conn:
                conn.executescript(
                    """
                    CREATE TABLE schema_meta (version INTEGER PRIMARY KEY, updated_at TEXT NOT NULL);
                    CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, content TEXT NOT NULL, category TEXT DEFAULT 'general', tags TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                    CREATE TABLE reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, message TEXT NOT NULL, remind_at TEXT NOT NULL, status TEXT DEFAULT 'pending', created_at TEXT NOT NULL);
                    INSERT INTO schema_meta VALUES (1, '2026-01-01T00:00:00Z');
                    INSERT INTO notes (title, content, created_at, updated_at) VALUES ('FrozenLegacyNote', 'Must persist across frozen upgrade', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
                    """
                )
            conn.close()

            up_env = dict(env)
            up_env["LOCALAPPDATA"] = str(up_prof)
            r_up = subprocess.run([str(exe), "--validate-config"], cwd=str(troot), env=up_env, timeout=60, check=False)
            self.assertEqual(r_up.returncode, 0)
            diag_up = troot / "diag_up.json"
            self.assertEqual(
                subprocess.run([str(exe), "--export-diagnostics", str(diag_up)], cwd=str(troot), env=up_env, timeout=60, check=False).returncode,
                0,
            )
            self.assertTrue((up_data / "backups" / "pre_migrate_v1_to_v3.db").is_file())
            conn2 = sqlite3.connect(str(up_data / "jarvis.db"))
            try:
                cnt = conn2.execute("SELECT COUNT(*) FROM notes WHERE title='FrozenLegacyNote'").fetchone()[0]
                ver = conn2.execute("SELECT MAX(version) FROM schema_meta").fetchone()[0]
            finally:
                conn2.close()
            self.assertEqual(cnt, 1)
            self.assertEqual(ver, 3)


if __name__ == "__main__":
    unittest.main()
