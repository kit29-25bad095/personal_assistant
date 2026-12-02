"""Futuristic Holographic Quick Action Tray for JARVIS Desktop Companion."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

COLOR_PANEL = "#0b131e"
COLOR_PANEL_BORDER = "#142c44"
COLOR_CYAN = "#00e5ff"
COLOR_CYAN_DIM = "#005577"
COLOR_ALERT = "#ff3d00"
COLOR_GREEN = "#00e676"


class QuickActionTray(QFrame):
    """Compact action toolbar providing one-click access to vetted assistant actions."""

    # Action invocation signals
    mic_toggled = Signal()
    silence_speech = Signal()
    show_system_status = Signal()
    show_notes = Signal()
    show_reminders = Signal()
    expand_hud = Signal()
    open_settings = Signal()
    show_execution = Signal()
    show_scheduler = Signal()
    show_monitoring = Signal()
    show_integrations = Signal()
    show_security = Signal()
    emergency_stop = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("actionTray")
        self.setStyleSheet(
            f"""
            QFrame#actionTray {{
                background-color: {COLOR_PANEL};
                border: 1px solid {COLOR_PANEL_BORDER};
                border-radius: 8px;
                padding: 4px;
            }}
            QPushButton.trayBtn {{
                background-color: #0d1e2e;
                border: 1px solid {COLOR_CYAN_DIM};
                border-radius: 5px;
                color: {COLOR_CYAN};
                font-family: 'Segoe UI', Arial;
                font-size: 11px;
                font-weight: bold;
                padding: 5px 8px;
                min-width: 26px;
                min-height: 24px;
            }}
            QPushButton.trayBtn:hover {{
                background-color: #143754;
                border: 1px solid {COLOR_CYAN};
            }}
            QPushButton.trayBtn:pressed {{
                background-color: {COLOR_CYAN};
                color: #000000;
            }}
            QPushButton.dangerBtn {{
                background-color: #2b0d0d;
                border: 1px solid #ff5252;
                border-radius: 5px;
                color: #ff8a80;
                font-family: 'Segoe UI', Arial;
                font-size: 11px;
                font-weight: bold;
                padding: 5px 8px;
                min-width: 26px;
                min-height: 24px;
            }}
            QPushButton.dangerBtn:hover {{
                background-color: #4a1515;
                border: 1px solid #ff1744;
            }}
            """
        )
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)

        # 1. Mic Voice Toggle
        self.btn_mic = QPushButton("🎙 MIC")
        self.btn_mic.setProperty("class", "trayBtn")
        self.btn_mic.setToolTip("Toggle Voice Listening (Wake Word / Command)")
        self.btn_mic.clicked.connect(self.mic_toggled.emit)
        layout.addWidget(self.btn_mic)

        # 2. Silence Speech
        self.btn_silence = QPushButton("🔇 MUTE")
        self.btn_silence.setProperty("class", "trayBtn")
        self.btn_silence.setToolTip("Immediately silence voice speech synthesis")
        self.btn_silence.clicked.connect(self.silence_speech.emit)
        layout.addWidget(self.btn_silence)

        # 3. Telemetry Status
        self.btn_status = QPushButton("⚡ STATUS")
        self.btn_status.setProperty("class", "trayBtn")
        self.btn_status.setToolTip("Display system hardware vitals and active AI engine")
        self.btn_status.clicked.connect(self.show_system_status.emit)
        layout.addWidget(self.btn_status)

        # 4. Notes
        self.btn_notes = QPushButton("📝 NOTES")
        self.btn_notes.setProperty("class", "trayBtn")
        self.btn_notes.setToolTip("Open Persistent Memory Notes")
        self.btn_notes.clicked.connect(self.show_notes.emit)
        layout.addWidget(self.btn_notes)

        # 5. Reminders
        self.btn_reminders = QPushButton("🔔 REMIND")
        self.btn_reminders.setProperty("class", "trayBtn")
        self.btn_reminders.setToolTip("View Pending Scheduled Reminders")
        self.btn_reminders.clicked.connect(self.show_reminders.emit)
        layout.addWidget(self.btn_reminders)

        # 6. Expand to Full HUD
        self.btn_expand = QPushButton("⛶ HUD")
        self.btn_expand.setProperty("class", "trayBtn")
        self.btn_expand.setToolTip("Expand to Full Holographic HUD Chat Interface")
        self.btn_expand.clicked.connect(self.expand_hud.emit)
        layout.addWidget(self.btn_expand)

        # 6.5. Execution Tasks Monitor
        self.btn_exec = QPushButton("⚡ TASKS")
        self.btn_exec.setProperty("class", "trayBtn")
        self.btn_exec.setToolTip("Open Durable Autonomous Task Execution Monitor")
        self.btn_exec.clicked.connect(self.show_execution.emit)
        layout.addWidget(self.btn_exec)

        # 6.6. Persistent Advanced Scheduler
        self.btn_sched = QPushButton("📅 SCHED")
        self.btn_sched.setProperty("class", "trayBtn")
        self.btn_sched.setToolTip("Open Persistent One-Time & Recurring Scheduler")
        self.btn_sched.clicked.connect(self.show_scheduler.emit)
        layout.addWidget(self.btn_sched)

        # 6.7. Proactive Monitoring Dashboard
        self.btn_mon = QPushButton("🛡 MON")
        self.btn_mon.setProperty("class", "trayBtn")
        self.btn_mon.setToolTip("Open Proactive System & Alert Monitoring Dashboard")
        self.btn_mon.clicked.connect(self.show_monitoring.emit)
        layout.addWidget(self.btn_mon)

        # 6.8. Tool Ecosystem & Integrations Manager
        self.btn_intg = QPushButton("🔌 INTG")
        self.btn_intg.setProperty("class", "trayBtn")
        self.btn_intg.setToolTip("Open Tool Ecosystem & Integrations Manager")
        self.btn_intg.clicked.connect(self.show_integrations.emit)
        layout.addWidget(self.btn_intg)

        # 6.9. Unified Security Center
        self.btn_sec = QPushButton("🔐 SEC")
        self.btn_sec.setProperty("class", "trayBtn")
        self.btn_sec.setToolTip("Open Unified Security & Permissions Center")
        self.btn_sec.clicked.connect(self.show_security.emit)
        layout.addWidget(self.btn_sec)

        # 7. Settings
        self.btn_settings = QPushButton("⚙ CFG")
        self.btn_settings.setProperty("class", "trayBtn")
        self.btn_settings.setToolTip("Open System Settings")
        self.btn_settings.clicked.connect(self.open_settings.emit)
        layout.addWidget(self.btn_settings)

        # 8. Emergency Stop / Abort
        self.btn_abort = QPushButton("🛑 ABORT")
        self.btn_abort.setProperty("class", "dangerBtn")
        self.btn_abort.setToolTip("Emergency Stop: Silence speech, halt tasks, cancel pending confirmations")
        self.btn_abort.clicked.connect(self.emergency_stop.emit)
        layout.addWidget(self.btn_abort)

    def set_mic_active(self, is_active: bool) -> None:
        """Update visual state of microphone button."""
        if is_active:
            self.btn_mic.setText("🎙 LISTENING")
            self.btn_mic.setStyleSheet(f"border-color: {COLOR_GREEN}; color: {COLOR_GREEN};")
        else:
            self.btn_mic.setText("🎙 MIC")
            self.btn_mic.setStyleSheet("")
