"""Backwards-compatibility re-export for jarvis.ui."""

from jarvis.ui.main_window import JarvisMainWindow, run_gui, run_cli_hud
from jarvis.ui.hud_widget import ArcReactorWidget, WaveformWidget
from jarvis.ui.settings_dialog import SettingsDialog
from jarvis.ui.memory_panel import MemoryPanelDialog

try:
    import PySide6  # noqa: F401
    PYSIDE6_AVAILABLE = True
except ImportError:
    PYSIDE6_AVAILABLE = False

__all__ = [
    "JarvisMainWindow",
    "run_gui",
    "run_cli_hud",
    "ArcReactorWidget",
    "WaveformWidget",
    "SettingsDialog",
    "MemoryPanelDialog",
    "PYSIDE6_AVAILABLE",
]
