"""Windows desktop window enumeration, foreground inspection, and focus management."""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes
from typing import Callable, List, Optional

from jarvis.computer.exceptions import WindowNotFoundError
from jarvis.computer.models import ScreenBounds, WindowInfo

logger = logging.getLogger("jarvis.computer.window_manager")


class WindowManager:
    """Manages window discovery, foreground tracking, and activation on Windows."""

    def __init__(self) -> None:
        self.user32 = ctypes.windll.user32

    def get_foreground_window(self) -> Optional[WindowInfo]:
        """Obtain metadata for the currently active foreground window."""
        hwnd = self.user32.GetForegroundWindow()
        if not hwnd or hwnd == 0:
            return None
        return self._get_window_info_from_hwnd(hwnd, is_active=True)

    def list_visible_windows(self) -> List[WindowInfo]:
        """Enumerate all visible, non-minimized top-level desktop application windows."""
        windows: List[WindowInfo] = []
        fg_hwnd = self.user32.GetForegroundWindow()

        # WNDENUMPROC callback
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def enum_proc(hwnd: int, lparam: int) -> bool:
            if self.user32.IsWindowVisible(hwnd):
                # Filter out tooltips, shell components with empty titles
                length = self.user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    info = self._get_window_info_from_hwnd(hwnd, is_active=(hwnd == fg_hwnd))
                    if info and info.bounds.width > 20 and info.bounds.height > 20:
                        windows.append(info)
            return True

        callback = WNDENUMPROC(enum_proc)
        self.user32.EnumWindows(callback, 0)
        return windows

    def find_window_by_title(self, query: str) -> Optional[WindowInfo]:
        """Search visible windows for a matching or substring title (case-insensitive)."""
        clean_q = query.strip().lower()
        windows = self.list_visible_windows()
        # 1. Exact match
        for w in windows:
            if w.title.strip().lower() == clean_q:
                return w
        # 2. Substring match
        for w in windows:
            if clean_q in w.title.lower():
                return w
        return None

    def focus_window(self, hwnd_or_title: int | str) -> bool:
        """Activate and bring an application window into the foreground."""
        target_hwnd: Optional[int] = None

        if isinstance(hwnd_or_title, int):
            target_hwnd = hwnd_or_title
        elif isinstance(hwnd_or_title, str):
            w = self.find_window_by_title(hwnd_or_title)
            if w:
                target_hwnd = w.hwnd

        if not target_hwnd or not self.user32.IsWindow(target_hwnd):
            raise WindowNotFoundError(f"Target window '{hwnd_or_title}' does not exist or is not valid.")

        # If minimized, restore it (SW_RESTORE = 9)
        if self.user32.IsIconic(target_hwnd):
            self.user32.ShowWindow(target_hwnd, 9)

        # BringWindowToTop & SetForegroundWindow
        self.user32.BringWindowToTop(target_hwnd)
        success = bool(self.user32.SetForegroundWindow(target_hwnd))
        logger.info(f"Window focus request for HWND {target_hwnd} outcome: {success}")
        return success

    def _get_window_info_from_hwnd(self, hwnd: int, is_active: bool = False) -> Optional[WindowInfo]:
        """Extract title, rect bounds, and process metadata for a specific HWND."""
        try:
            # 1. Title
            length = self.user32.GetWindowTextLengthW(hwnd)
            buff = ctypes.create_unicode_buffer(length + 1)
            self.user32.GetWindowTextW(hwnd, buff, length + 1)
            title = buff.value

            # 2. Class Name
            class_buff = ctypes.create_unicode_buffer(256)
            self.user32.GetClassNameW(hwnd, class_buff, 256)
            class_name = class_buff.value

            # 3. Rect Bounds
            rect = wintypes.RECT()
            self.user32.GetWindowRect(hwnd, ctypes.byref(rect))
            width = max(0, rect.right - rect.left)
            height = max(0, rect.bottom - rect.top)
            bounds = ScreenBounds(x=rect.left, y=rect.top, width=width, height=height)

            # 4. Process ID
            pid = wintypes.DWORD()
            self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))

            is_min = bool(self.user32.IsIconic(hwnd))
            is_vis = bool(self.user32.IsWindowVisible(hwnd))

            return WindowInfo(
                hwnd=hwnd,
                title=title,
                class_name=class_name,
                process_id=int(pid.value),
                process_name="",
                bounds=bounds,
                is_active=is_active,
                is_minimized=is_min,
                is_visible=is_vis,
            )
        except Exception as exc:
            logger.debug(f"Failed to extract info for HWND {hwnd}: {exc}")
            return None
