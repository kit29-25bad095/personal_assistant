"""Floating Desktop Companion Window for Personal JARVIS."""

from __future__ import annotations

import logging
from typing import Optional

from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from jarvis.core.assistant import AssistantResult, JarvisAssistant
from jarvis.ui.action_tray import QuickActionTray
from jarvis.ui.companion_settings import CompanionSettings, CompanionSettingsManager
from jarvis.ui.companion_state import CompanionState, CompanionStateManager
from jarvis.ui.hud_widget import ArcReactorWidget, WaveformWidget
from jarvis.ui.memory_panel import MemoryPanelDialog
from jarvis.ui.settings_dialog import SettingsDialog
from jarvis.utils.diagnostics import get_system_vitals

logger = logging.getLogger("jarvis.ui.companion_window")

COLOR_BG_TRANSLUCENT = QColor(6, 12, 20, 225)
COLOR_BORDER = QColor(0, 229, 255, 120)
COLOR_CYAN = "#00e5ff"
COLOR_CYAN_DIM = "#005577"
COLOR_GOLD = "#ffb300"
COLOR_ALERT = "#ff3d00"
COLOR_GREEN = "#00e676"


class JarvisCompanionWindow(QWidget):
    """Futuristic, persistent floating desktop companion widget for JARVIS."""

    # Notification signal for thread-safe cross-thread alerts
    reminder_signal = Signal(dict)

    def __init__(
        self,
        assistant: Optional[JarvisAssistant] = None,
        state_manager: Optional[CompanionStateManager] = None,
        main_hud_window: Optional[QWidget] = None,
    ) -> None:
        super().__init__()
        self.assistant = assistant or JarvisAssistant()
        self.state_manager = state_manager or CompanionStateManager(CompanionState.IDLE)
        self.main_hud_window = main_hud_window
        self.settings_manager = CompanionSettingsManager(self.assistant.memory)

        # Window properties
        self.setObjectName("jarvisCompanion")
        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowSystemMenuHint
            | Qt.SubWindow
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)

        self._drag_position: Optional[QPoint] = None
        self._is_dragging = False
        self._tray_visible = False

        # Load persisted settings
        self.settings: CompanionSettings = self.settings_manager.load_settings()
        self._apply_always_on_top(self.settings.always_on_top)

        # Build UI
        self._build_ui()
        self._bind_state_manager()

        # Connect reminder signal for thread-safe GUI updates
        self.reminder_signal.connect(self._on_reminder_triggered)
        self._notification_cb = lambda r: self.reminder_signal.emit(r)
        self.assistant.register_notification_listener(self._notification_cb)

        # Position window with monitor-aware bounds clamping
        self._apply_initial_position()

    def _apply_always_on_top(self, enable: bool) -> None:
        """Configure whether companion stays on top of other desktop windows."""
        self.settings.always_on_top = enable
        flags = self.windowFlags()
        if enable:
            flags |= Qt.WindowStaysOnTopHint
        else:
            flags &= ~Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)

    def _apply_initial_position(self) -> None:
        """Position window within accessible screen space."""
        x, y = self.settings_manager.clamp_to_screens(
            self.settings.pos_x,
            self.settings.pos_y,
            width=200,
            height=250,
        )
        self.move(x, y)

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(10, 10, 10, 10)
        root_layout.setSpacing(6)

        # Outer Holographic Shell Frame
        self.shell_frame = QFrame()
        self.shell_frame.setObjectName("companionShell")
        shell_layout = QVBoxLayout(self.shell_frame)
        shell_layout.setContentsMargins(8, 8, 8, 8)
        shell_layout.setSpacing(6)

        # 1. Header Bar: Title, Mini State Badge, Window Controls
        header_bar = QHBoxLayout()
        header_bar.setSpacing(4)

        self.lbl_title = QLabel("J.A.R.V.I.S.")
        self.lbl_title.setStyleSheet(f"color: {COLOR_CYAN}; font-weight: bold; font-size: 11px; letter-spacing: 1px;")
        header_bar.addWidget(self.lbl_title)

        header_bar.addStretch()

        # Tray toggle button
        self.btn_tray_toggle = QPushButton("▼")
        self.btn_tray_toggle.setFixedSize(18, 18)
        self.btn_tray_toggle.setToolTip("Toggle Quick Action Tray")
        self.btn_tray_toggle.setStyleSheet(
            f"background-color: #0d1e2e; color: {COLOR_CYAN}; border: 1px solid {COLOR_CYAN_DIM}; border-radius: 3px; font-size: 9px;"
        )
        self.btn_tray_toggle.clicked.connect(self._toggle_tray)
        header_bar.addWidget(self.btn_tray_toggle)

        # Expand HUD button
        self.btn_hud = QPushButton("⛶")
        self.btn_hud.setFixedSize(18, 18)
        self.btn_hud.setToolTip("Expand to Full Holographic HUD")
        self.btn_hud.setStyleSheet(
            f"background-color: #0d1e2e; color: {COLOR_CYAN}; border: 1px solid {COLOR_CYAN_DIM}; border-radius: 3px; font-size: 9px;"
        )
        self.btn_hud.clicked.connect(self.expand_to_full_hud)
        header_bar.addWidget(self.btn_hud)

        # Hide / Minimize button
        self.btn_close = QPushButton("✕")
        self.btn_close.setFixedSize(18, 18)
        self.btn_close.setToolTip("Hide Companion (Wake word will still respond)")
        self.btn_close.setStyleSheet(
            "background-color: #2b0d0d; color: #ff8a80; border: 1px solid #ff5252; border-radius: 3px; font-size: 9px;"
        )
        self.btn_close.clicked.connect(self.hide)
        header_bar.addWidget(self.btn_close)

        shell_layout.addLayout(header_bar)

        # 2. Central Arc Reactor Core
        self.reactor = ArcReactorWidget(reduced_motion=self.settings.reduced_motion)
        self.reactor.setFixedSize(140, 140)
        reactor_container = QHBoxLayout()
        reactor_container.addWidget(self.reactor, alignment=Qt.AlignCenter)
        shell_layout.addLayout(reactor_container)

        # 3. Dynamic Waveform
        self.waveform = WaveformWidget()
        self.waveform.setFixedHeight(24)
        shell_layout.addWidget(self.waveform)

        # 4. Status Badge Pill
        self.lbl_status = QLabel(self.state_manager.status_text)
        self.lbl_status.setAlignment(Qt.AlignCenter)
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet(
            f"color: #80deea; font-family: 'Segoe UI', Arial; font-size: 10px; font-weight: bold; padding: 2px;"
        )
        shell_layout.addWidget(self.lbl_status)

        # 5. Quick Action Tray (Collapsible)
        self.action_tray = QuickActionTray()
        self.action_tray.setVisible(False)
        self._connect_tray_actions()
        shell_layout.addWidget(self.action_tray)

        root_layout.addWidget(self.shell_frame)

    def _connect_tray_actions(self) -> None:
        self.action_tray.mic_toggled.connect(self._toggle_mic)
        self.action_tray.silence_speech.connect(self._silence_speech)
        self.action_tray.show_system_status.connect(self._show_system_status)
        self.action_tray.show_notes.connect(self._open_notes)
        self.action_tray.show_reminders.connect(self._show_reminders)
        self.action_tray.show_execution.connect(self._open_execution_monitor)
        self.action_tray.show_scheduler.connect(self._open_scheduler_monitor)
        self.action_tray.show_monitoring.connect(self._open_monitoring_dashboard)
        self.action_tray.show_integrations.connect(self._open_integration_manager)
        self.action_tray.show_security.connect(self._open_security_center)
        self.action_tray.expand_hud.connect(self.expand_to_full_hud)
        self.action_tray.open_settings.connect(self._open_settings)
        self.action_tray.emergency_stop.connect(self._emergency_stop)

    def _bind_state_manager(self) -> None:
        self.state_manager.state_changed.connect(self._on_state_changed)
        self.state_manager.status_text_changed.connect(self._on_status_text_changed)
        self.state_manager.audio_level_changed.connect(self.reactor.set_audio_level)
        # Connect real-time audio input worker level to state manager & waveform
        if hasattr(self.assistant, "audio_worker") and self.assistant.audio_worker is not None:
            self.assistant.audio_worker.set_audio_level_callback(self._on_audio_level_input)

    def _on_audio_level_input(self, level: float) -> None:
        """Receive live RMS audio level (0.0 - 1.0) from microphone."""
        self.state_manager.set_audio_level(level)
        if self.state_manager.current_state in (CompanionState.LISTENING, CompanionState.SPEAKING):
            self.waveform.set_active(True, amplitude=max(0.1, min(1.0, level * 2.0)))

    def _on_state_changed(self, old_state: CompanionState, new_state: CompanionState) -> None:
        self.reactor.set_state(new_state)
        # Activate waveform for active voice states
        if new_state in (CompanionState.LISTENING, CompanionState.SPEAKING):
            self.waveform.set_active(True, amplitude=0.8)
        elif new_state == CompanionState.THINKING:
            self.waveform.set_active(True, amplitude=0.3)
        else:
            self.waveform.set_active(False)

        # Update action tray mic button status
        self.action_tray.set_mic_active(new_state == CompanionState.LISTENING)

    def _on_status_text_changed(self, text: str) -> None:
        # Display genuine verified status message
        display_text = (text[:45] + "...") if len(text) > 45 else text
        self.lbl_status.setText(display_text)

    def _toggle_tray(self) -> None:
        self._tray_visible = not self._tray_visible
        self.action_tray.setVisible(self._tray_visible)
        self.btn_tray_toggle.setText("▲" if self._tray_visible else "▼")
        self.adjustSize()

    # -------------------------------------------------------------------------
    # Drag and Positioning Handlers
    # -------------------------------------------------------------------------

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_position = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._is_dragging = True
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._is_dragging and self._drag_position is not None:
            new_pos = event.globalPosition().toPoint() - self._drag_position
            self.move(new_pos)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton and self._is_dragging:
            self._is_dragging = False
            self._drag_position = None
            pos = self.pos()
            self.settings_manager.save_position(pos.x(), pos.y())
            event.accept()

    def paintEvent(self, event) -> None:
        """Render stylish translucent holographic background with rounded glow border."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        rect = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)

        # Translucent futuristic backdrop
        painter.fillPath(path, COLOR_BG_TRANSLUCENT)

        # Glow border matched to state
        if self.state_manager.current_state == CompanionState.WAITING_FOR_APPROVAL:
            border_pen = QPen(QColor(255, 23, 68, 200), 2)
        elif self.state_manager.current_state == CompanionState.ALERT:
            border_pen = QPen(QColor(255, 109, 0, 190), 2)
        elif self.state_manager.current_state == CompanionState.LISTENING:
            border_pen = QPen(QColor(0, 230, 118, 180), 2)
        else:
            border_pen = QPen(COLOR_BORDER, 1.5)

        painter.setPen(border_pen)
        painter.drawPath(path)

    # -------------------------------------------------------------------------
    # Tray Action Handlers (Connecting to Real Assistant Capabilities)
    # -------------------------------------------------------------------------

    def _toggle_mic(self) -> None:
        if self.assistant.wake_service.is_listening:
            self.assistant.wake_service.is_listening = False
            self.assistant.audio_worker.stop_recording()
            self.state_manager.transition_to(CompanionState.IDLE, custom_message="MICROPHONE MUTED")
        else:
            self.assistant.wake_service.is_listening = True
            self.assistant.audio_worker.start_recording()
            self.state_manager.transition_to(CompanionState.LISTENING, custom_message="LISTENING // READY")

    def _silence_speech(self) -> None:
        self.assistant.synthesizer.stop_speaking()
        self.state_manager.transition_to(CompanionState.IDLE, custom_message="SPEECH OUTPUT SILENCED")

    def _show_system_status(self) -> None:
        vitals = get_system_vitals()
        active_engine = self.assistant.get_active_provider_name().upper()
        msg = f"CPU: {vitals['cpu_percent']}% | RAM: {vitals['memory_free_gb']}GB | {active_engine}"
        self.state_manager.transition_to(CompanionState.IDLE, custom_message=msg, duration_seconds=5.0)

    def _open_notes(self) -> None:
        dlg = MemoryPanelDialog(self.assistant, self)
        dlg.exec()

    def _show_reminders(self) -> None:
        reminders = self.assistant.memory.get_pending_reminders()
        count = len(reminders)
        if count == 0:
            self.state_manager.transition_to(CompanionState.IDLE, custom_message="NO PENDING REMINDERS", duration_seconds=3.0)
        else:
            first_msg = reminders[0].get("message", "Task")
            self.state_manager.transition_to(
                CompanionState.ALERT,
                custom_message=f"{count} REMINDERS: {first_msg}",
                duration_seconds=5.0,
            )

    def _open_execution_monitor(self) -> None:
        """Open the Durable Autonomous Task Execution Monitor dialog."""
        from jarvis.ui.execution_panel import ExecutionMonitorDialog
        dlg = ExecutionMonitorDialog(self.assistant.execution_manager, self)
        dlg.exec()

    def _open_scheduler_monitor(self) -> None:
        """Open the Persistent Advanced Schedule Management dialog."""
        from jarvis.ui.scheduler_panel import SchedulerMonitorDialog
        dlg = SchedulerMonitorDialog(
            self.assistant.scheduler_service,
            execution_manager=self.assistant.execution_manager,
            parent=self,
        )
        dlg.exec()

    def _open_monitoring_dashboard(self) -> None:
        """Open the Proactive System, App, and Execution Monitoring Dashboard."""
        from jarvis.ui.monitoring_panel import MonitoringDashboardDialog
        dlg = MonitoringDashboardDialog(
            self.assistant.monitoring_service,
            scheduler_service=self.assistant.scheduler_service,
            execution_manager=self.assistant.execution_manager,
            parent=self,
        )
        dlg.exec()

    def _open_integration_manager(self) -> None:
        """Open the Extensible Tool Ecosystem & Integration Manager dialog."""
        from jarvis.ui.integration_panel import IntegrationManagerDialog
        dlg = IntegrationManagerDialog(self.assistant.integration_service, parent=self)
        dlg.exec()

    def _open_security_center(self) -> None:
        """Open the Unified Security & Permissions Center dialog."""
        from jarvis.ui.security_panel import SecurityCenterDialog
        dlg = SecurityCenterDialog(
            self.assistant.authorization_service,
            execution_manager=self.assistant.execution_manager,
            integration_service=self.assistant.integration_service,
            diagnostics_provider=self.assistant.get_system_diagnostics,
            device_registry=getattr(self.assistant, "device_registry", None),
            pairing_service=getattr(self.assistant, "pairing_service", None),
            parent=self,
        )
        dlg.exec()

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self.assistant, self)
        if dlg.exec():
            # Reload companion settings if modified
            self.settings = self.settings_manager.load_settings()
            self._apply_always_on_top(self.settings.always_on_top)
            self.reactor.set_reduced_motion(self.settings.reduced_motion)

    def _emergency_stop(self) -> None:
        """Emergency Stop: Interrupt speech, clear pending confirmations, halt audio and desktop automation."""
        self.assistant.synthesizer.stop_speaking()
        if hasattr(self.assistant, "emergency_stop") and self.assistant.emergency_stop is not None:
            try:
                self.assistant.emergency_stop.trigger("User triggered Companion Emergency Stop")
            except Exception as e:
                logger.debug(f"EmergencyStop trigger note: {e}")
        if hasattr(self.assistant, "computer") and self.assistant.computer is not None:
            try:
                self.assistant.computer.emergency_stop()
            except Exception as e:
                logger.debug(f"Computer emergency stop note: {e}")
        if self.assistant.security.pending_action:
            self.assistant.security.pending_action = None
        self.state_manager.transition_to(CompanionState.IDLE, custom_message="EMERGENCY ABORT EXECUTED", duration_seconds=4.0)

    def expand_to_full_hud(self) -> None:
        """Seamlessly transition from compact companion to full holographic HUD."""
        if self.main_hud_window:
            self.hide()
            self.main_hud_window.show()
            self.main_hud_window.raise_()
            self.main_hud_window.activateWindow()

    def _on_reminder_triggered(self, reminder: dict) -> None:
        """Triggered from background scheduler or monitoring thread via Qt signal."""
        kind = reminder.get("kind", "reminder")
        if kind == "monitoring_alert":
            severity = str(reminder.get("severity", "INFO")).upper()
            title = reminder.get("title") or reminder.get("message") or "System Alert"
            self.state_manager.trigger_alert(f"MON [{severity}]: {title}", duration_seconds=6.0)
            return
        msg = reminder.get("message", "Scheduled task")
        is_od = reminder.get("is_overdue", False)
        prefix = "OVERDUE" if is_od else "DUE"
        self.state_manager.trigger_alert(f"{prefix}: {msg}", duration_seconds=6.0)

    def closeEvent(self, event) -> None:
        """Ensure clean resource shutdown."""
        if hasattr(self.assistant, "unregister_notification_listener") and hasattr(self, "_notification_cb"):
            self.assistant.unregister_notification_listener(self._notification_cb)
        if hasattr(self.assistant, "stop"):
            self.assistant.stop()
        super().closeEvent(event)
