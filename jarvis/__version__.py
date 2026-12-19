"""Release version, runtime requirements, and build provenance metadata."""

from __future__ import annotations

import platform
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

APP_NAME = "PersonalJARVIS"
DISPLAY_NAME = "Personal J.A.R.V.I.S."
__version__ = "1.0.0"
BUILD_CHANNEL = "production"
MIN_PYTHON = (3, 12)
DB_SCHEMA_VERSION = 9


def is_frozen_build() -> bool:
    """Return True when running from a packaged frozen Windows binary (e.g. PyInstaller)."""
    return bool(getattr(sys, "frozen", False))


def get_git_commit_short() -> str:
    """Return short local Git commit hash when inside source tree, else 'packaged' or 'unknown'."""
    if is_frozen_build():
        return "packaged"
    root = Path(__file__).resolve().parent.parent
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return "unknown"


def check_python_compatibility() -> tuple[bool, str]:
    """Verify current interpreter meets minimum supported Python requirement."""
    ok = sys.version_info[:2] >= MIN_PYTHON
    msg = (
        f"Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro} "
        f"(minimum required: {MIN_PYTHON[0]}.{MIN_PYTHON[1]})"
    )
    return ok, msg


def get_build_info() -> Dict[str, Any]:
    """Return safe, secret-free build and runtime identification dictionary."""
    py_ok, py_msg = check_python_compatibility()
    return {
        "app_name": APP_NAME,
        "display_name": DISPLAY_NAME,
        "version": __version__,
        "channel": BUILD_CHANNEL,
        "schema_version": DB_SCHEMA_VERSION,
        "git_commit": get_git_commit_short(),
        "frozen_build": is_frozen_build(),
        "python_compatible": py_ok,
        "python_info": py_msg,
        "platform": platform.platform(),
    }
