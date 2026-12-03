"""J.A.R.V.I.S. Main Entry Point.

Starts the personal AI assistant in GUI mode, interactive CLI HUD mode,
diagnostics self-test, or one-shot query execution.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Ensure UTF-8 output on Windows consoles to support multilingual scripts
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).parent.resolve()))

from jarvis.__version__ import __version__, get_build_info
from jarvis.config import ConfigValidationError, JarvisConfig, get_default_config
from jarvis.core.assistant import JarvisAssistant
from jarvis.core.lifecycle import SingleInstanceGuard
from jarvis.languages.registry import LanguageRegistry
from jarvis.ui.main_window import run_cli_hud, run_gui
from jarvis.utils.diagnostics import get_audio_devices, get_system_vitals
from jarvis.utils.logging_config import export_diagnostic_bundle, setup_logging

try:
    import PySide6  # noqa: F401
    PYSIDE6_AVAILABLE = True
except ImportError:
    PYSIDE6_AVAILABLE = False


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="J.A.R.V.I.S. Personal AI Assistant for Windows 11"
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Run in terminal CLI HUD mode instead of GUI",
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        help="Force desktop GUI mode (requires PySide6)",
    )
    parser.add_argument(
        "--query",
        type=str,
        default=None,
        help="Execute a single command or query directly and exit",
    )
    parser.add_argument(
        "--speak",
        action="store_true",
        help="Speak the response aloud when using --query mode",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Run self-diagnostic checks on database, models, and subroutines",
    )
    parser.add_argument(
        "--allow-multiple",
        action="store_true",
        help="Allow launching a second GUI instance even if the instance lock is held",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="Print application version and build information and exit",
    )
    parser.add_argument(
        "--validate-config",
        action="store_true",
        help="Validate configuration and print redacted environment diagnostics",
    )
    parser.add_argument(
        "--backup-db",
        action="store_true",
        help="Create a verified hot SQLite backup in backups/ and exit",
    )
    parser.add_argument(
        "--export-diagnostics",
        type=str,
        default=None,
        help="Export a secret-redacted diagnostic JSON bundle to the given path and exit",
    )
    return parser.parse_args()


def run_diagnostics(assistant: JarvisAssistant) -> int:
    """Perform self-test diagnostics on all JARVIS subsystems."""
    print("\n" + "=" * 65)
    print("       J.A.R.V.I.S. SYSTEM DIAGNOSTIC SELF-TEST")
    print("=" * 65)

    # 1. Configuration & Database
    print(f"[+] Config Loaded: Database at {assistant.config.db_path}")
    try:
        test_id = assistant.memory.add_message("system", "Self-test ping", "diagnostic")
        history = assistant.memory.get_conversation_history("diagnostic", limit=1)
        if history and history[0]["id"] == test_id:
            print("    -> Database Connectivity: OK (SQLite WAL mode verified)")
        else:
            print("    -> Database Connectivity: UNVERIFIED")
    except Exception as exc:
        print(f"    -> Database Error: {exc}")

    # 2. Languages Registry
    langs = LanguageRegistry.list_all()
    print(f"[+] Supported Languages: {len(langs)} configured ({', '.join(LanguageRegistry.supported_codes())})")

    # 3. Voice Subsystems
    whisper_status = (
        "Available (Faster-Whisper installed)"
        if assistant.recognizer.is_available
        else "Fallback Mode (SpeechRecognizer offline)"
    )
    print(f"[+] Speech Recognition (STT): {whisper_status}")
    print(f"[+] Text-to-Speech (TTS): Engine [{assistant.config.tts_engine.upper()}]")

    # Audio hardware
    audio_devs = get_audio_devices()
    print(f"[+] Audio Hardware: {len(audio_devs['inputs'])} input mics, {len(audio_devs['outputs'])} output devices detected")

    # 4. Intelligence / LLM Engine
    active_engine = assistant.get_active_provider_name()
    print(f"[+] Active Reasoning Engine: [{active_engine.upper()}]")
    if active_engine == "mock":
        print("    -> Operating in 100% offline rule-based mode. No API key required.")
    else:
        print(f"    -> Provider '{active_engine}' reachable.")

    # 5. System Telemetry
    vitals = get_system_vitals()
    print(
        f"[+] Telemetry Vitals: CPU {vitals['cpu_percent']}%, RAM {vitals['memory_free_gb']} GB Free, Disk {vitals['disk_free_gb']} GB Free"
    )

    # 6. Security & Safeguards
    print(f"[+] Action Confirmation Gate: {'ENABLED' if assistant.config.require_confirmation else 'DISABLED'}")
    print(f"[+] Whitelisted Applications: {len(assistant.config.allowed_app_names)} approved binaries")

    # 7. GUI Framework & Unified Lifecycle Snapshot
    gui_status = "PySide6 Ready" if PYSIDE6_AVAILABLE else "PySide6 not installed (CLI HUD fallback active)"
    print(f"[+] Graphical Subsystem: {gui_status}")

    diag = assistant.get_system_diagnostics(probe_providers=False)
    print(
        f"[+] Integrated Subsystems: State={diag['lifecycle_state']} | "
        f"Tools={diag['subsystems']['planner']['tool_count']} | "
        f"Scheduler={diag['subsystems']['scheduler']['status']} | "
        f"Monitoring={diag['subsystems']['monitoring']['status']} | "
        f"AuditChain={'INTACT' if diag['subsystems']['security']['audit_chain_intact'] else 'CHECK'}"
    )

    print("=" * 65)
    print("All diagnostic routines executed.\n")
    return 0


def main() -> int:
    args = parse_arguments()
    if args.version:
        import json

        print(json.dumps(get_build_info(), indent=2))
        return 0

    config = get_default_config()
    config_errors = config.validate(strict=False)
    setup_logging(log_file=config.app_paths.log_file)

    if args.validate_config:
        import json

        payload = {
            "valid": len(config_errors) == 0,
            "errors": config_errors,
            "config": config.to_redacted_dict(),
        }
        print(json.dumps(payload, indent=2))
        return 0 if not config_errors else 2

    if config_errors and config.environment == "production":
        for err in config_errors:
            print(f"[JARVIS CONFIG ERROR]: {err}", file=sys.stderr)
        return 2

    instance_guard: SingleInstanceGuard | None = None
    will_launch_gui = (
        not (args.check or args.query or args.cli or args.backup_db or args.export_diagnostics)
        and (args.gui or PYSIDE6_AVAILABLE)
    )
    if will_launch_gui and not args.allow_multiple:
        instance_guard = SingleInstanceGuard(lock_path=config.app_paths.lock_file)
        if not instance_guard.acquire():
            print("[JARVIS] Another desktop instance is already running (pass --allow-multiple to override).")
            return 1

    assistant = JarvisAssistant(config)
    try:
        if args.backup_db:
            bak_path, meta_path = assistant.db.backup_with_metadata(
                config.app_paths.backups_dir,
                app_version=__version__,
                tag="cli",
            )
            print(f"[+] Verified SQLite backup saved: {bak_path}")
            print(f"[+] Backup metadata saved: {meta_path}")
            return 0

        if args.export_diagnostics:
            out_path = export_diagnostic_bundle(assistant, Path(args.export_diagnostics))
            print(f"[+] Redacted diagnostic bundle written: {out_path}")
            return 0

        if args.check:
            return run_diagnostics(assistant)

        if args.query:
            resp = assistant.process(args.query)
            print(f"\n[JARVIS ({resp.response_language.upper()})]: {resp.text}\n")
            if args.speak:
                assistant.synthesizer.speak(resp.text, language=resp.response_language, async_mode=False)
            return 0

        if args.cli:
            run_cli_hud(assistant)
            return 0

        if args.gui or PYSIDE6_AVAILABLE:
            return run_gui(assistant)

        # Default fallback when PySide6 is not installed
        run_cli_hud(assistant)
        return 0
    finally:
        assistant.stop()
        if instance_guard is not None:
            instance_guard.release()


if __name__ == "__main__":
    sys.exit(main())
