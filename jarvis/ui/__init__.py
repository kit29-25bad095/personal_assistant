"""Futuristic PySide6 desktop interface components for JARVIS."""

from jarvis.ui.action_tray import QuickActionTray
from jarvis.ui.companion_settings import CompanionSettings, CompanionSettingsManager
from jarvis.ui.companion_state import (
    CompanionState,
    CompanionStateManager,
    STATE_DESCRIPTIONS,
)
from jarvis.ui.companion_window import JarvisCompanionWindow
from jarvis.ui.hud_widget import ArcReactorWidget, WaveformWidget
from jarvis.ui.main_window import JarvisMainWindow, run_cli_hud, run_gui
from jarvis.ui.memory_panel import MemoryPanelDialog
from jarvis.ui.settings_dialog import SettingsDialog

__all__ = [
    "JarvisMainWindow",
    "JarvisCompanionWindow",
    "run_gui",
    "run_cli_hud",
    "ArcReactorWidget",
    "WaveformWidget",
    "SettingsDialog",
    "MemoryPanelDialog",
    "CompanionState",
    "CompanionStateManager",
    "STATE_DESCRIPTIONS",
    "QuickActionTray",
    "CompanionSettings",
    "CompanionSettingsManager",
]
