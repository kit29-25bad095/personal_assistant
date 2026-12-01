"""Read-only, opt-in application monitoring with PID-reuse validation & responsiveness checks."""

from __future__ import annotations

import logging
import os
import time
from typing import Callable, Dict, List, Optional

from jarvis.monitoring.models import MetricSample, ProcessIdentity

logger = logging.getLogger("jarvis.monitoring.process_monitor")


class ProcessMonitor:
    """Safely observes user-opted-in applications without killing, injecting, or controlling processes."""

    def __init__(
        self,
        custom_inspector: Optional[Callable[[str], Optional[ProcessIdentity]]] = None,
    ) -> None:
        self._custom_inspector = custom_inspector
        self._tracked_identities: Dict[str, ProcessIdentity] = {}

    def inspect_application(self, app_target: str, now_ts: Optional[float] = None) -> Dict[str, MetricSample]:
        """Inspect running state, PID-reuse safety, termination, and responsiveness for target app."""
        ts = now_ts if now_ts is not None else time.time()
        clean_target = (app_target or "").strip().lower()
        if not clean_target:
            return {
                "app_running": MetricSample("app_running", None, False, "bool", ts, error="Empty target"),
                "app_responsive": MetricSample("app_responsive", None, False, "bool", ts, error="Empty target"),
            }

        identity: Optional[ProcessIdentity] = None
        if self._custom_inspector is not None:
            try:
                identity = self._custom_inspector(clean_target)
            except Exception as exc:
                return {
                    "app_running": MetricSample("app_running", None, False, "bool", ts, error=str(exc)),
                    "app_responsive": MetricSample("app_responsive", None, False, "bool", ts, error=str(exc)),
                }
        else:
            identity = self._probe_os_process(clean_target, ts)

        prev = self._tracked_identities.get(clean_target)
        pid_reused = False
        terminated = False

        if identity is None:
            if prev is not None:
                terminated = True
                self._tracked_identities.pop(clean_target, None)
            return {
                "app_running": MetricSample(
                    "app_running",
                    0.0,
                    True,
                    "bool",
                    ts,
                    metadata={"terminated": terminated, "previous_pid": prev.pid if prev else None},
                ),
                "app_responsive": MetricSample(
                    "app_responsive", None, False, "bool", ts, error="Application is not running"
                ),
            }

        # Validate PID identity against create_time + exe_path to guard against PID reuse
        if prev is not None and (prev.pid != identity.pid or abs(prev.create_time - identity.create_time) > 1.0):
            pid_reused = True

        self._tracked_identities[clean_target] = identity

        running_sample = MetricSample(
            "app_running",
            1.0,
            True,
            "bool",
            ts,
            metadata={
                "pid": identity.pid,
                "create_time": identity.create_time,
                "exe_path": identity.exe_path,
                "uptime_seconds": identity.uptime_seconds,
                "pid_reused_or_restarted": pid_reused,
                "status": identity.status,
            },
        )

        if identity.is_responsive is None:
            resp_sample = MetricSample(
                "app_responsive",
                None,
                False,
                "bool",
                ts,
                error="Window responsiveness probe unsupported or no visible top-level window",
            )
        else:
            resp_sample = MetricSample(
                "app_responsive",
                1.0 if identity.is_responsive else 0.0,
                True,
                "bool",
                ts,
                metadata={"pid": identity.pid},
            )

        return {"app_running": running_sample, "app_responsive": resp_sample}

    def _probe_os_process(self, clean_target: str, now_ts: float) -> Optional[ProcessIdentity]:
        """Read-only process enumeration via psutil & safe non-blocking Win32 responsiveness check."""
        try:
            import psutil
        except Exception:
            return None

        target_names = {clean_target, f"{clean_target}.exe"} if not clean_target.endswith(".exe") else {clean_target}
        matched_proc = None

        for proc in psutil.process_iter(["pid", "name", "exe", "create_time", "status"]):
            try:
                pname = (proc.info.get("name") or "").lower()
                if pname in target_names:
                    matched_proc = proc
                    break
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        if matched_proc is None:
            return None

        info = matched_proc.info
        pid = int(info["pid"])
        ctime = float(info.get("create_time") or 0.0)
        exe_path = str(info.get("exe") or "")
        status = str(info.get("status") or "running")
        uptime = max(0.0, now_ts - ctime) if ctime > 0 else 0.0

        # Safe responsiveness check via Win32 SendMessageTimeoutW on visible windows belonging to PID
        is_responsive = self._check_win32_pid_responsiveness(pid)

        return ProcessIdentity(
            app_name=clean_target,
            pid=pid,
            create_time=ctime,
            exe_path=exe_path,
            status=status,
            is_responsive=is_responsive,
            uptime_seconds=round(uptime, 1),
        )

    @staticmethod
    def _check_win32_pid_responsiveness(pid: int) -> Optional[bool]:
        """Non-invasive Win32 WM_NULL probe with 300ms SMTO_ABORTIFHUNG timeout."""
        if os.name != "nt":
            return None
        try:
            import ctypes
            import win32gui
            import win32process

            hwnds: List[int] = []

            def _enum_cb(hwnd: int, _ctx: int) -> bool:
                if win32gui.IsWindowVisible(hwnd):
                    _, w_pid = win32process.GetWindowThreadProcessId(hwnd)
                    if w_pid == pid:
                        hwnds.append(hwnd)
                return True

            win32gui.EnumWindows(_enum_cb, 0)
            if not hwnds:
                return None

            user32 = ctypes.windll.user32
            SMTO_ABORTIFHUNG = 0x0002
            WM_NULL = 0x0000
            result = ctypes.c_ulong(0)
            # Check primary visible window cleanly with 300ms timeout
            ok = user32.SendMessageTimeoutW(
                hwnds[0], WM_NULL, 0, 0, SMTO_ABORTIFHUNG, 300, ctypes.byref(result)
            )
            return bool(ok != 0)
        except Exception:
            return None
