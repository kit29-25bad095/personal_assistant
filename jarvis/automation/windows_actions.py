"""Approved Windows 11 action execution: launching apps, opening URLs, searching folders."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import webbrowser
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("jarvis.automation.windows_actions")


class WindowsActionManager:
    """Safely executes allowed desktop operations on Windows 11."""

    # Map aliases to binary candidates
    APP_CANDIDATES: Dict[str, List[str]] = {
        "calc": ["calc.exe"],
        "calculator": ["calc.exe"],
        "notepad": ["notepad.exe"],
        "explorer": ["explorer.exe"],
        "files": ["explorer.exe"],
        "chrome": ["chrome.exe"],
        "msedge": ["msedge.exe"],
        "edge": ["msedge.exe"],
        "browser": ["msedge.exe", "chrome.exe"],
        "code": ["code.cmd", "code.exe"],
        "vscode": ["code.cmd", "code.exe"],
        "powershell": ["powershell.exe"],
        "cmd": ["cmd.exe"],
        "mspaint": ["mspaint.exe"],
        "paint": ["mspaint.exe"],
        "taskmgr": ["taskmgr.exe"],
        "terminal": ["wt.exe", "powershell.exe"],
    }

    def __init__(self) -> None:
        pass

    def resolve_application(self, app_alias: str) -> Optional[str]:
        """Locate executable binary for application alias."""
        clean = app_alias.strip().lower()
        candidates = self.APP_CANDIDATES.get(clean, [f"{clean}.exe", clean])

        for cand in candidates:
            # Check system PATH
            found = shutil.which(cand)
            if found:
                return found

            # Check standard Windows paths
            sys_root = os.environ.get("SystemRoot", r"C:\Windows")
            prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
            prog_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")

            search_paths = [
                Path(sys_root) / cand,
                Path(sys_root) / "System32" / cand,
                Path(prog_files) / cand,
                Path(prog_files_x86) / cand,
            ]
            for p in search_paths:
                if p.exists():
                    return str(p)

        # Return default first candidate name as fallback
        return candidates[0] if candidates else None

    def launch_application(self, app_alias: str) -> Tuple[bool, str]:
        """Launch an allowed desktop application safely without shell=True."""
        binary = self.resolve_application(app_alias)
        if not binary:
            return False, f"Could not locate executable for '{app_alias}'."

        try:
            subprocess.Popen([binary], shell=False)
            return True, f"Launching {app_alias}."
        except Exception as exc:
            logger.error(f"Failed to launch '{app_alias}': {exc}")
            return False, f"Error launching {app_alias}: {exc}"

    def open_website(self, url: str) -> Tuple[bool, str]:
        """Open a validated web URL in the default browser."""
        clean_url = url.strip()
        if not (clean_url.startswith("http://") or clean_url.startswith("https://")):
            clean_url = "https://" + clean_url

        try:
            webbrowser.open(clean_url)
            return True, f"Opening {clean_url} in your default browser."
        except Exception as exc:
            return False, f"Failed to open website: {exc}"

    def search_local_folder(self, folder_path: str, keyword: str) -> List[str]:
        """Search approved local folders for files matching keyword."""
        results = []
        target = Path(folder_path).resolve()
        if not target.is_dir():
            return results

        try:
            pattern = f"*{keyword}*"
            for matched in target.glob(pattern):
                results.append(str(matched))
                if len(results) >= 20:
                    break
        except Exception as exc:
            logger.debug(f"Folder search error: {exc}")
        return results
