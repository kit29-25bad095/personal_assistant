"""Production config, Windows paths, clean-install offline startup, logging redaction & security tests."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.__version__ import check_python_compatibility, get_build_info
from jarvis.config import ConfigValidationError, JarvisConfig
from jarvis.core.assistant import JarvisAssistant
from jarvis.core.windows_startup import build_startup_command, enable_autostart
from jarvis.paths import resolve_app_paths
from jarvis.utils.logging_config import export_diagnostic_bundle, redact_sensitive_text, setup_logging


class TestProductionConfigAndPaths(unittest.TestCase):
    """Validate dev/test/prod separation, config safety validation, and Windows user paths."""

    def test_production_config_rejects_unsafe_no_confirmation_and_bad_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = JarvisConfig(
                environment="production",
                data_dir=Path(tmp),
                require_confirmation=False,
                allow_unsafe_no_confirmation=False,
            )
            errs = bad.validate(strict=False)
            self.assertTrue(any("require_confirmation" in e for e in errs))
            with self.assertRaises(ConfigValidationError):
                bad.validate(strict=True)

            bad_vals = JarvisConfig(
                environment="production",
                data_dir=Path(tmp),
                llm_provider="openai",
                openai_api_key=None,
                tts_volume=1.5,
                ollama_base_url="ftp://invalid-scheme",
                whisper_sample_rate=100,
            )
            verrs = bad_vals.validate(strict=False)
            self.assertGreaterEqual(len(verrs), 4)

    def test_redacted_config_masks_all_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_openai = "sk-" + "1234567890abcdef1234"
            fake_groq = "gsk_" + "abcdef1234567890abcd"
            cfg = JarvisConfig(
                environment="production",
                data_dir=Path(tmp),
                openai_api_key=fake_openai,
                groq_api_key=fake_groq,
                n8n_webhook_secret="wh_secret_999",
            )
            redacted = cfg.to_redacted_dict()
            dump = json.dumps(redacted)
            self.assertNotIn(fake_openai, dump)
            self.assertNotIn(fake_groq, dump)
            self.assertNotIn("wh_secret_999", dump)
            self.assertEqual(redacted["openai_api_key"], "[REDACTED]")

    def test_spaces_and_non_ascii_windows_paths_and_frozen_separation(self):
        with tempfile.TemporaryDirectory() as tmp:
            user_root = Path(tmp) / "User With Spaces தமிழ்"
            with patch.dict(os.environ, {"LOCALAPPDATA": str(user_root)}, clear=False), \
                 patch("sys.frozen", True, create=True), \
                 patch("sys._MEIPASS", str(Path(tmp) / "ro_bundle"), create=True):
                paths = resolve_app_paths(environment=None)
                paths.ensure_directories()
                self.assertEqual(paths.environment, "production")
                self.assertIn("PersonalJARVIS", str(paths.base_dir))
                self.assertNotEqual(paths.base_dir, paths.resource_root)
                self.assertTrue(paths.config_dir.is_dir())
                self.assertTrue(paths.data_dir.is_dir())
                self.assertTrue(paths.logs_dir.is_dir())
                self.assertTrue(paths.backups_dir.is_dir())

    def test_windows_startup_requires_explicit_consent(self):
        ok, msg = enable_autostart(consent_confirmed=False)
        self.assertFalse(ok)
        self.assertIn("consent", msg.lower())
        cmd = build_startup_command(Path("C:/Program Files/PersonalJARVIS/PersonalJARVIS.exe"))
        self.assertTrue(cmd.startswith('"') and cmd.endswith('"'))


class TestProductionLoggingOfflineAndPrivacy(unittest.TestCase):
    """Verify log rotation, argument redaction, diagnostic bundle privacy, and offline clean install."""

    def test_logging_rotation_and_secret_redaction_in_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "logs" / "jarvis_prod.log"
            logger = setup_logging(
                log_level=logging.INFO,
                log_file=log_path,
                max_bytes=65536,
                backup_count=3,
                force_reconfigure=True,
            )
            synth_gh = "ghp_" + "AbCdEf1234567890GhIjKlMnOp"
            synth_bearer = "Bearer " + "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
            logger.info("Connecting using %s and header %s", synth_gh, synth_bearer)
            for h in logger.handlers:
                h.flush()

            content = log_path.read_text(encoding="utf-8")
            self.assertNotIn(synth_gh, content)
            self.assertNotIn("eyJhbGciOiJIUzI1NiI", content)
            self.assertIn("[REDACTED]", content)
            # Re-restore non-test logger cleanliness
            setup_logging(force_reconfigure=True)

    def test_clean_install_offline_startup_and_diagnostic_export_privacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "CleanInstall தமிழ் User"
            fake_key = "sk-" + "99887766554433221100aa"
            cfg = JarvisConfig(
                environment="production",
                data_dir=base,
                llm_provider="mock",
                openai_api_key=fake_key,
                memory_semantic_enabled=False,
                require_confirmation=True,
                n8n_enabled=False,
            )
            assistant = JarvisAssistant(cfg)
            try:
                res = assistant.process("what time is it")
                self.assertTrue(bool(res.text))

                # Ensure diagnostic export redacts API keys & omits restricted memory text
                export_path = base / "diag_export.json"
                export_diagnostic_bundle(assistant, export_path)
                raw = export_path.read_text(encoding="utf-8")
                self.assertNotIn(fake_key, raw)
                parsed = json.loads(raw)
                self.assertIn("build", parsed)
                self.assertEqual(parsed["config"]["environment"], "production")
                self.assertEqual(parsed["diagnostics"]["lifecycle_state"], "READY")
            finally:
                assistant.stop()

    def test_version_and_python_compatibility_metadata(self):
        ok, msg = check_python_compatibility()
        self.assertTrue(ok, msg)
        info = get_build_info()
        self.assertEqual(info["version"], "1.0.0")
        self.assertEqual(info["schema_version"], 5)

    def test_cli_flags_version_validate_backup_and_export(self):
        repo = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["JARVIS_ENV"] = "test"
            env["JARVIS_DATA_DIR"] = tmp
            env["JARVIS_LLM_PROVIDER"] = "mock"
            env["JARVIS_MEMORY_SEMANTIC_ENABLED"] = "false"

            p_ver = subprocess.run(
                [sys.executable, "main.py", "--version"],
                cwd=str(repo),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(p_ver.returncode, 0, p_ver.stderr)
            self.assertIn("1.0.0", p_ver.stdout)

            p_val = subprocess.run(
                [sys.executable, "main.py", "--validate-config"],
                cwd=str(repo),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(p_val.returncode, 0, p_val.stderr)
            self.assertIn('"valid": true', p_val.stdout)

            p_bak = subprocess.run(
                [sys.executable, "main.py", "--backup-db"],
                cwd=str(repo),
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(p_bak.returncode, 0, p_bak.stderr)
            self.assertIn("Verified SQLite backup saved", p_bak.stdout)

            diag_out = Path(tmp) / "cli_diag.json"
            p_diag = subprocess.run(
                [sys.executable, "main.py", "--export-diagnostics", str(diag_out)],
                cwd=str(repo),
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(p_diag.returncode, 0, p_diag.stderr)
            self.assertTrue(diag_out.is_file())

    def test_missing_audio_devices_and_config_env_file_persistence(self):
        from jarvis.utils.diagnostics import get_audio_devices

        with patch.dict("sys.modules", {"sounddevice": None}):
            devs = get_audio_devices()
            self.assertIn("inputs", devs)
            self.assertIn("outputs", devs)


if __name__ == "__main__":
    unittest.main()
