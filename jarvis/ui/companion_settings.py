"""Companion settings persistence and monitor-aware geometry helper for Personal JARVIS."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Optional, Tuple

from PySide6.QtCore import QPoint, QRect
from PySide6.QtGui import QGuiApplication

logger = logging.getLogger("jarvis.ui.companion_settings")


@dataclass
class CompanionSettings:
    """Validated companion desktop presentation settings."""

    pos_x: int = -1
    pos_y: int = -1
    always_on_top: bool = True
    reduced_motion: bool = False
    start_in_companion_mode: bool = True


class CompanionSettingsManager:
    """Manages loading, validating, and persisting companion preferences via MemoryRepository."""

    def __init__(self, memory: Any) -> None:
        self.memory = memory

    def load_settings(self) -> CompanionSettings:
        """Load and validate companion settings from persistent database."""
        settings = CompanionSettings()
        try:
            val_x = self.memory.get_setting("companion_pos_x")
            val_y = self.memory.get_setting("companion_pos_y")
            if val_x is not None and val_y is not None:
                settings.pos_x = int(val_x)
                settings.pos_y = int(val_y)

            aot = self.memory.get_setting("companion_always_on_top")
            if aot is not None:
                settings.always_on_top = aot.lower() in ("true", "1", "yes")

            rm = self.memory.get_setting("companion_reduced_motion")
            if rm is not None:
                settings.reduced_motion = rm.lower() in ("true", "1", "yes")

            cm = self.memory.get_setting("companion_start_mode")
            if cm is not None:
                settings.start_in_companion_mode = cm.lower() in ("companion", "floating", "true", "1")
        except Exception as exc:
            logger.warning(f"Failed to parse persisted companion settings: {exc}. Using safe defaults.")

        return settings

    def save_settings(self, settings: CompanionSettings) -> None:
        """Persist companion settings into memory repository."""
        try:
            self.memory.set_setting("companion_pos_x", str(settings.pos_x))
            self.memory.set_setting("companion_pos_y", str(settings.pos_y))
            self.memory.set_setting("companion_always_on_top", "true" if settings.always_on_top else "false")
            self.memory.set_setting("companion_reduced_motion", "true" if settings.reduced_motion else "false")
            self.memory.set_setting("companion_start_mode", "companion" if settings.start_in_companion_mode else "full_hud")
        except Exception as exc:
            logger.error(f"Error saving companion settings: {exc}")

    def save_position(self, pos_x: int, pos_y: int) -> None:
        """Persist window coordinates."""
        try:
            self.memory.set_setting("companion_pos_x", str(pos_x))
            self.memory.set_setting("companion_pos_y", str(pos_y))
        except Exception as exc:
            logger.debug(f"Position save note: {exc}")

    @staticmethod
    def clamp_to_screens(x: int, y: int, width: int = 180, height: int = 220) -> Tuple[int, int]:
        """Ensure coordinate pair falls within an accessible screen area.

        If uninitialized (-1, -1) or positioned offscreen (e.g. after display disconnected),
        defaults to the bottom-right corner of the primary screen.
        """
        app = QGuiApplication.instance()
        if not app:
            return max(0, x), max(0, y)

        screens = QGuiApplication.screens()
        if not screens:
            return 100, 100

        target_point = QPoint(x, y)
        target_rect = QRect(x, y, width, height)

        # Check if rect intersects any connected screen
        for screen in screens:
            geom = screen.availableGeometry()
            if geom.intersects(target_rect):
                # Ensure it's not off the edges
                clamped_x = max(geom.left(), min(x, geom.right() - width))
                clamped_y = max(geom.top(), min(y, geom.bottom() - height))
                return clamped_x, clamped_y

        # Default fallback: Bottom-right corner of primary screen with safe margin
        primary = QGuiApplication.primaryScreen() or screens[0]
        p_geom = primary.availableGeometry()
        default_x = max(p_geom.left(), p_geom.right() - width - 24)
        default_y = max(p_geom.top(), p_geom.bottom() - height - 48)
        return max(0, default_x), max(0, default_y)
