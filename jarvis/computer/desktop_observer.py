"""Comprehensive Windows desktop observer aggregating displays, windows, and screenshots."""

from __future__ import annotations

import logging
from typing import List, Optional

from jarvis.computer.exceptions import ObservationError
from jarvis.computer.models import DesktopObservation, DisplayInfo, ScreenBounds, WindowInfo
from jarvis.computer.screenshot_service import ScreenshotService
from jarvis.computer.window_manager import WindowManager

logger = logging.getLogger("jarvis.computer.desktop_observer")


class DesktopObserver:
    """Non-intrusive observation engine gathering desktop topology, windows, and visuals."""

    def __init__(
        self,
        screenshot_service: Optional[ScreenshotService] = None,
        window_manager: Optional[WindowManager] = None,
    ) -> None:
        self.screenshot_service = screenshot_service or ScreenshotService()
        self.window_manager = window_manager or WindowManager()

    def get_displays(self) -> List[DisplayInfo]:
        """Discover connected physical and virtual displays with DPI scale factors."""
        displays: List[DisplayInfo] = []
        try:
            from PySide6.QtGui import QGuiApplication
            from PySide6.QtWidgets import QApplication

            _ = QApplication.instance() or QApplication(["-platform", "offscreen"])
            screens = QGuiApplication.screens()
            primary = QGuiApplication.primaryScreen()

            for idx, screen in enumerate(screens):
                geom = screen.geometry()
                scale = float(screen.devicePixelRatio())
                bounds = ScreenBounds(
                    x=geom.x(),
                    y=geom.y(),
                    width=geom.width(),
                    height=geom.height(),
                )
                displays.append(
                    DisplayInfo(
                        index=idx,
                        name=screen.name() or f"Display {idx}",
                        bounds=bounds,
                        is_primary=(screen == primary),
                        scale_factor=scale,
                    )
                )
        except Exception as exc:
            logger.debug(f"PySide6 display enumeration fallback: {exc}")

        # Fallback to Win32 system metrics if Qt screens empty
        if not displays:
            import ctypes
            user32 = ctypes.windll.user32
            w = user32.GetSystemMetrics(0)
            h = user32.GetSystemMetrics(1)
            displays.append(
                DisplayInfo(
                    index=0,
                    name="Default Display",
                    bounds=ScreenBounds(x=0, y=0, width=w, height=h),
                    is_primary=True,
                    scale_factor=1.0,
                )
            )

        return displays

    def observe(self, capture_screenshot: bool = True) -> DesktopObservation:
        """Create an atomic observation snapshot of the Windows desktop."""
        try:
            displays = self.get_displays()
            active_window = self.window_manager.get_foreground_window()
            visible_windows = self.window_manager.list_visible_windows()

            screenshot_path = None
            w = 0
            h = 0

            if capture_screenshot:
                try:
                    screenshot_path, w, h = self.screenshot_service.capture_fullscreen()
                except Exception as s_exc:
                    logger.warning(f"Screenshot capture failed during observation: {s_exc}")

            return DesktopObservation(
                displays=displays,
                active_window=active_window,
                visible_windows=visible_windows,
                screenshot_path=screenshot_path,
                screenshot_width=w,
                screenshot_height=h,
                metadata={
                    "display_count": len(displays),
                    "visible_window_count": len(visible_windows),
                    "active_title": active_window.title if active_window else "",
                },
            )
        except Exception as exc:
            raise ObservationError(f"Failed to gather desktop observation: {exc}") from exc
