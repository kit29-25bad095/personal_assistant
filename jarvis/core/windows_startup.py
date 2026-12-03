"""Strictly opt-in Windows user startup registration (HKCU Run key only)."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Optional, Tuple

from jarvis.__version__ import APP_NAME

logger = logging.getLogger("jarvis.core.windows_startup")

RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"


def build_startup_command(executable_path: Optional[Path | str] = None) -> str:
    """Build a safe, quoted Windows startup launch string without deleting or modifying user data."""
    if executable_path is not None:
        return f'"{Path(executable_path).resolve()}"'
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"'
    main_py = (Path(__file__).resolve().parent.parent.parent / "main.py").resolve()
    return f'"{Path(sys.executable).resolve()}" "{main_py}"'


def is_autostart_enabled(value_name: str = APP_NAME) -> Tuple[bool, str]:
    """Query whether opt-in HKCU Run registration exists."""
    if os.name != "nt":
        return False, "Windows startup registration is only supported on Windows."
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            cmd, _regtype = winreg.QueryValueEx(key, value_name)
            return True, str(cmd)
    except FileNotFoundError:
        return False, "Not configured."
    except PermissionError as exc:
        return False, f"Permission denied checking startup key: {exc}"
    except OSError as exc:
        return False, f"Registry query error: {exc}"


def enable_autostart(
    *,
    executable_path: Optional[Path | str] = None,
    value_name: str = APP_NAME,
    consent_confirmed: bool = False,
) -> Tuple[bool, str]:
    """Register HKCU Run startup entry ONLY when user consent is explicitly confirmed."""
    if not consent_confirmed:
        return False, "Explicit user opt-in consent is required to enable Windows startup."
    if os.name != "nt":
        return False, "Windows startup registration is only supported on Windows."

    cmd = build_startup_command(executable_path)
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, cmd)
        return True, f"Opt-in Windows startup enabled ({value_name})."
    except PermissionError as exc:
        return False, f"Permission denied updating startup registry: {exc}"
    except OSError as exc:
        return False, f"Registry write error: {exc}"


def disable_autostart(value_name: str = APP_NAME) -> Tuple[bool, str]:
    """Remove opt-in HKCU Run entry without deleting application files or user data."""
    if os.name != "nt":
        return False, "Windows startup registration is only supported on Windows."
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, value_name)
        return True, f"Windows startup entry removed ({value_name}); user data preserved."
    except FileNotFoundError:
        return True, "Windows startup entry already absent."
    except PermissionError as exc:
        return False, f"Permission denied removing startup key: {exc}"
    except OSError as exc:
        return False, f"Registry update error: {exc}"
