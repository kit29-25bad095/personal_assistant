"""Master Futuristic Holographic HUD Window for JARVIS."""

from __future__ import annotations

import os
import sys
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from jarvis.core.assistant import AssistantResult, JarvisAssistant
from jarvis.languages.registry import LanguageRegistry
from jarvis.ui.companion_state import CompanionState, CompanionStateManager
from jarvis.ui.hud_widget import ArcReactorWidget, WaveformWidget
from jarvis.ui.memory_panel import MemoryPanelDialog
from jarvis.ui.settings_dialog import SettingsDialog
from jarvis.utils.diagnostics import get_system_vitals

COLOR_BG = "#06090e"
COLOR_PANEL = "#0b131e"
COLOR_PANEL_BORDER = "#142c44"
COLOR_CYAN = "#00e5ff"
COLOR_CYAN_DIM = "#005577"
COLOR_GOLD = "#ffb300"
COLOR_ALERT = "#ff3d00"
COLOR_GREEN = "#00e676"
COLOR_TEXT_BRIGHT = "#e0f7fa"
COLOR_TEXT_DIM = "#78909c"


class JarvisMainWindow(QMainWindow):
    """Futuristic PySide6 desktop HUD interface for JARVIS."""

    reminder_signal = Signal(dict)

    def __init__(
        self,
        assistant: Optional[JarvisAssistant] = None,
        state_manager: Optional[CompanionStateManager] = None,
        companion_window: Optional[QWidget] = None,
    ) -> None:
        super().__init__()
        self.assistant = assistant or JarvisAssistant()
        self.state_manager = state_manager or CompanionStateManager(CompanionState.IDLE)
        self.companion_window = companion_window
        self.setWindowTitle("J.A.R.V.I.S. // Advanced Autonomous Intelligence")
        self.resize(1100, 750)
        self.setMinimumSize(900, 600)
        self._apply_theme()
        self._build_ui()
        self._start_timers()

        # Connect state manager signals
        self.state_manager.state_changed.connect(lambda old, new: self.reactor.set_state(new))

        # Connect reminder signal for thread-safe GUI updates
        self.reminder_signal.connect(self._on_reminder_triggered)
        self._notification_cb = lambda r: self.reminder_signal.emit(r)
        self.assistant.register_notification_listener(self._notification_cb)

        # Initial Welcome Message
        self._append_message(
            "JARVIS",
            "Good day, Sir. All subroutines are online and operational. Awaiting your voice or command.",
            "en",
        )

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            f"""
            QMainWindow {{
                background-color: {COLOR_BG};
            }}
            QFrame#hudPanel {{
                background-color: {COLOR_PANEL};
                border: 1px solid {COLOR_PANEL_BORDER};
                border-radius: 8px;
            }}
            QLabel {{
                color: {COLOR_TEXT_BRIGHT};
                font-family: 'Segoe UI', 'Consolas', Arial;
            }}
            QLabel#hudTitle {{
                color: {COLOR_CYAN};
                font-size: 16px;
                font-weight: bold;
                letter-spacing: 2px;
            }}
            QLabel#vitalLabel {{
                color: {COLOR_TEXT_DIM};
                font-size: 10px;
                font-weight: bold;
            }}
            QLabel#vitalValue {{
                color: {COLOR_CYAN};
                font-size: 13px;
                font-weight: bold;
            }}
            QLineEdit#cmdInput {{
                background-color: #0d1824;
                border: 1px solid {COLOR_CYAN_DIM};
                border-radius: 6px;
                color: {COLOR_TEXT_BRIGHT};
                font-size: 14px;
                padding: 10px 14px;
            }}
            QLineEdit#cmdInput:focus {{
                border: 1px solid {COLOR_CYAN};
            }}
            QPushButton#actionBtn {{
                background-color: #0e2233;
                border: 1px solid {COLOR_CYAN_DIM};
                border-radius: 6px;
                color: {COLOR_CYAN};
                font-size: 12px;
                font-weight: bold;
                padding: 8px 16px;
            }}
            QPushButton#actionBtn:hover {{
                background-color: #143754;
                border: 1px solid {COLOR_CYAN};
            }}
            QPushButton#actionBtn:pressed {{
                background-color: #00e5ff;
                color: #000000;
            }}
            QPushButton#micBtnActive {{
                background-color: #004d26;
                border: 1px solid {COLOR_GREEN};
                border-radius: 6px;
                color: #e8f5e9;
                font-weight: bold;
                padding: 8px 16px;
            }}
            QPushButton#confirmBtn {{
                background-color: #005a36;
                border: 1px solid {COLOR_GREEN};
                border-radius: 4px;
                color: #e8f5e9;
                font-weight: bold;
                padding: 6px 14px;
            }}
            QPushButton#confirmBtn:hover {{
                background-color: #00874e;
            }}
            QPushButton#rejectBtn {{
                background-color: #5c1d1d;
                border: 1px solid #ff5252;
                border-radius: 4px;
                color: #ffebee;
                font-weight: bold;
                padding: 6px 14px;
            }}
            QPushButton#rejectBtn:hover {{
                background-color: #8c2a2a;
            }}
            QScrollArea {{
                border: none;
                background: transparent;
            }}
            """
        )

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root_layout = QHBoxLayout(central)
        root_layout.setContentsMargins(14, 14, 14, 14)
        root_layout.setSpacing(14)

        # Left Sidebar: Arc Reactor, Vitals, Control Buttons
        left_panel = QFrame()
        left_panel.setObjectName("hudPanel")
        left_panel.setFixedWidth(290)
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(14, 14, 14, 14)
        left_layout.setSpacing(10)

        title = QLabel("J.A.R.V.I.S.")
        title.setObjectName("hudTitle")
        title.setAlignment(Qt.AlignCenter)
        left_layout.addWidget(title)

        subtitle = QLabel("MARK VII MULTILINGUAL HUD")
        subtitle.setObjectName("vitalLabel")
        subtitle.setAlignment(Qt.AlignCenter)
        left_layout.addWidget(subtitle)

        # Arc Reactor Core
        self.reactor = ArcReactorWidget()
        reactor_box = QHBoxLayout()
        reactor_box.addWidget(self.reactor, alignment=Qt.AlignCenter)
        left_layout.addLayout(reactor_box)

        # Audio Waveform
        self.waveform = WaveformWidget()
        left_layout.addWidget(self.waveform)

        # Telemetry Box
        vitals_frame = QFrame()
        vitals_frame.setStyleSheet(
            f"background-color: #08101a; border: 1px solid {COLOR_PANEL_BORDER}; border-radius: 6px; padding: 6px;"
        )
        vitals_layout = QVBoxLayout(vitals_frame)
        vitals_layout.setSpacing(4)

        self.val_engine = QLabel(self.assistant.get_active_provider_name().upper())
        self.val_engine.setObjectName("vitalValue")
        vitals_layout.addWidget(QLabel("AI ENGINE:", objectName="vitalLabel"))
        vitals_layout.addWidget(self.val_engine)

        self.val_cpu = QLabel("0.0%")
        self.val_cpu.setObjectName("vitalValue")
        vitals_layout.addWidget(QLabel("CPU LOAD:", objectName="vitalLabel"))
        vitals_layout.addWidget(self.val_cpu)

        self.val_ram = QLabel("0.0 GB")
        self.val_ram.setObjectName("vitalValue")
        vitals_layout.addWidget(QLabel("MEMORY AVAILABLE:", objectName="vitalLabel"))
        vitals_layout.addWidget(self.val_ram)

        self.val_stt_tts = QLabel(f"STT: Whisper | TTS: {self.assistant.config.tts_engine.upper()}")
        self.val_stt_tts.setStyleSheet("color: #80deea; font-size: 11px;")
        vitals_layout.addWidget(QLabel("VOICE SUBSYSTEMS:", objectName="vitalLabel"))
        vitals_layout.addWidget(self.val_stt_tts)

        left_layout.addWidget(vitals_frame)

        # Quick Control Buttons
        self.btn_mic = QPushButton("MIC LISTENING [ON]")
        self.btn_mic.setObjectName("micBtnActive")
        self.btn_mic.clicked.connect(self._toggle_microphone)
        left_layout.addWidget(self.btn_mic)

        btn_stop_speech = QPushButton("SILENCE SPEECH")
        btn_stop_speech.setObjectName("actionBtn")
        btn_stop_speech.clicked.connect(self._silence_speech)
        left_layout.addWidget(btn_stop_speech)

        btn_memory = QPushButton("MEMORY & AUDITS")
        btn_memory.setObjectName("actionBtn")
        btn_memory.clicked.connect(self._open_memory_panel)
        left_layout.addWidget(btn_memory)

        btn_scheduler = QPushButton("SCHEDULER & TASKS")
        btn_scheduler.setObjectName("actionBtn")
        btn_scheduler.clicked.connect(self._open_scheduler_monitor)
        left_layout.addWidget(btn_scheduler)

        btn_monitoring = QPushButton("PROACTIVE MONITOR")
        btn_monitoring.setObjectName("actionBtn")
        btn_monitoring.clicked.connect(self._open_monitoring_dashboard)
        left_layout.addWidget(btn_monitoring)

        btn_integrations = QPushButton("INTEGRATIONS")
        btn_integrations.setObjectName("actionBtn")
        btn_integrations.clicked.connect(self._open_integration_manager)
        left_layout.addWidget(btn_integrations)

        btn_security = QPushButton("SECURITY CENTER")
        btn_security.setObjectName("actionBtn")
        btn_security.clicked.connect(self._open_security_center)
        left_layout.addWidget(btn_security)

        btn_settings = QPushButton("SYSTEM SETTINGS")
        btn_settings.setObjectName("actionBtn")
        btn_settings.clicked.connect(self._open_settings)
        left_layout.addWidget(btn_settings)

        btn_companion = QPushButton("COMPACT COMPANION")
        btn_companion.setObjectName("actionBtn")
        btn_companion.setToolTip("Switch to compact floating desktop companion")
        btn_companion.clicked.connect(self.collapse_to_companion)
        left_layout.addWidget(btn_companion)

        left_layout.addStretch()

        # Right Main Chat & Command Section
        right_layout = QVBoxLayout()
        right_layout.setSpacing(12)

        # Chat Scroll Area
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_content = QWidget()
        self.messages_layout = QVBoxLayout(self.scroll_content)
        self.messages_layout.setContentsMargins(8, 8, 8, 8)
        self.messages_layout.setSpacing(12)
        self.messages_layout.addStretch()
        self.scroll_area.setWidget(self.scroll_content)
        right_layout.addWidget(self.scroll_area, stretch=1)

        # Sensitive Action Confirmation Bar (Initially Hidden)
        self.confirm_frame = QFrame()
        self.confirm_frame.setObjectName("hudPanel")
        self.confirm_frame.setStyleSheet(
            f"background-color: #1a0f0f; border: 1px solid {COLOR_ALERT}; border-radius: 6px; padding: 6px;"
        )
        self.confirm_frame.setVisible(False)
        confirm_layout = QHBoxLayout(self.confirm_frame)
        self.confirm_text_lbl = QLabel("")
        self.confirm_text_lbl.setStyleSheet("color: #ffccbc; font-size: 12px;")
        self.btn_yes = QPushButton("CONFIRM [YES]")
        self.btn_yes.setObjectName("confirmBtn")
        self.btn_yes.clicked.connect(lambda: self._handle_input("yes"))
        self.btn_no = QPushButton("ABORT [NO]")
        self.btn_no.setObjectName("rejectBtn")
        self.btn_no.clicked.connect(lambda: self._handle_input("no"))

        confirm_layout.addWidget(self.confirm_text_lbl, stretch=1)
        confirm_layout.addWidget(self.btn_yes)
        confirm_layout.addWidget(self.btn_no)
        right_layout.addWidget(self.confirm_frame)

        # Command Input Box
        cmd_box = QHBoxLayout()
        self.input_field = QLineEdit()
        self.input_field.setObjectName("cmdInput")
        self.input_field.setPlaceholderText(
            "Enter command or speak (e.g. 'open calc', 'Notepad open pannu', 'what time is it', 'இன்றைய தேதி')..."
        )
        self.input_field.returnPressed.connect(self._on_enter)
        cmd_box.addWidget(self.input_field, stretch=1)

        btn_send = QPushButton("TRANSMIT")
        btn_send.setObjectName("actionBtn")
        btn_send.clicked.connect(self._on_enter)
        cmd_box.addWidget(btn_send)

        right_layout.addLayout(cmd_box)

        root_layout.addWidget(left_panel)
        root_layout.addLayout(right_layout, stretch=1)

    def _start_timers(self) -> None:
        self.vitals_timer = QTimer(self)
        self.vitals_timer.timeout.connect(self._update_vitals)
        self.vitals_timer.start(2500)
        self._update_vitals()

    def _update_vitals(self) -> None:
        vitals = get_system_vitals()
        self.val_cpu.setText(f"{vitals['cpu_percent']}%")
        self.val_ram.setText(f"{vitals['memory_free_gb']} GB Free")
        self.val_engine.setText(self.assistant.get_active_provider_name().upper())
        self.val_stt_tts.setText(f"STT: Whisper | TTS: {self.assistant.config.tts_engine.upper()}")

    def collapse_to_companion(self) -> None:
        """Collapse full HUD into compact floating companion."""
        self.hide()
        if self.companion_window:
            self.companion_window.show()
            self.companion_window.raise_()
            self.companion_window.activateWindow()

    def _toggle_microphone(self) -> None:
        if self.assistant.wake_service.is_listening:
            self.assistant.wake_service.is_listening = False
            self.assistant.audio_worker.stop_recording()
            self.btn_mic.setText("MIC LISTENING [OFF]")
            self.btn_mic.setObjectName("actionBtn")
            self.btn_mic.setStyle(self.btn_mic.style())
            self.state_manager.transition_to(CompanionState.IDLE, custom_message="MIC LISTENING [OFF]")
            self.waveform.set_active(False)
        else:
            self.assistant.wake_service.is_listening = True
            self.assistant.audio_worker.start_recording()
            self.btn_mic.setText("MIC LISTENING [ON]")
            self.btn_mic.setObjectName("micBtnActive")
            self.btn_mic.setStyle(self.btn_mic.style())
            self.state_manager.transition_to(CompanionState.LISTENING, custom_message="MIC LISTENING [ON]")
            self.waveform.set_active(True, amplitude=0.4)

    def _silence_speech(self) -> None:
        self.assistant.synthesizer.stop_speaking()
        self.state_manager.transition_to(CompanionState.IDLE, custom_message="SPEECH SILENCED")
        self.waveform.set_active(False)

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self.assistant, self)
        dlg.exec()
        self._update_vitals()

    def _open_memory_panel(self) -> None:
        dlg = MemoryPanelDialog(self.assistant, self)
        dlg.exec()

    def _open_scheduler_monitor(self) -> None:
        from jarvis.ui.scheduler_panel import SchedulerMonitorDialog
        dlg = SchedulerMonitorDialog(
            self.assistant.scheduler_service,
            execution_manager=self.assistant.execution_manager,
            parent=self,
        )
        dlg.exec()

    def _open_monitoring_dashboard(self) -> None:
        from jarvis.ui.monitoring_panel import MonitoringDashboardDialog
        dlg = MonitoringDashboardDialog(
            self.assistant.monitoring_service,
            scheduler_service=self.assistant.scheduler_service,
            execution_manager=self.assistant.execution_manager,
            parent=self,
        )
        dlg.exec()

    def _open_integration_manager(self) -> None:
        from jarvis.ui.integration_panel import IntegrationManagerDialog
        dlg = IntegrationManagerDialog(self.assistant.integration_service, parent=self)
        dlg.exec()

    def _open_security_center(self) -> None:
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

    def _on_enter(self) -> None:
        text = self.input_field.text().strip()
        if text:
            self.input_field.clear()
            self._handle_input(text)

    def _handle_input(self, query: str) -> None:
        self._append_message("USER", query, "user")
        self.state_manager.transition_to(CompanionState.THINKING, custom_message="PROCESSING REQUEST")
        self.waveform.set_active(True, amplitude=0.9)

        result: AssistantResult = self.assistant.process(query)

        self._append_message("JARVIS", result.text, result.response_language)

        if result.requires_confirmation:
            self.confirm_frame.setVisible(True)
            self.confirm_text_lbl.setText(result.text[:140] + "...")
            self.state_manager.trigger_approval_required(result.text[:60])
        else:
            self.confirm_frame.setVisible(False)
            self.state_manager.transition_to(CompanionState.SPEAKING, custom_message="SYNTHESIZING RESPONSE")

        # Synthesize audio response non-blockingly
        def _on_tts_done():
            self.state_manager.transition_to(CompanionState.IDLE)
            self.waveform.set_active(False)

        self.assistant.synthesizer.speak(
            result.text,
            language=result.response_language,
            async_mode=True,
            on_finish=_on_tts_done,
        )

    def _append_message(self, sender: str, text: str, lang: str) -> None:
        msg_frame = QFrame()
        msg_frame.setStyleSheet(
            f"""
            background-color: {'#0d1a29' if sender == 'JARVIS' else '#08121d'};
            border: 1px solid {'#1a4369' if sender == 'JARVIS' else '#11293e'};
            border-radius: 6px;
            padding: 10px;
            """
        )
        layout = QVBoxLayout(msg_frame)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)

        top = QHBoxLayout()
        sender_lbl = QLabel(f"[{sender}]")
        sender_lbl.setStyleSheet(
            f"color: {COLOR_CYAN if sender == 'JARVIS' else COLOR_GOLD}; font-weight: bold; font-size: 11px;"
        )
        lang_lbl = QLabel(f"LANG: {lang.upper()}")
        lang_lbl.setStyleSheet(f"color: {COLOR_TEXT_DIM}; font-size: 10px;")
        top.addWidget(sender_lbl)
        top.addStretch()
        top.addWidget(lang_lbl)
        layout.addLayout(top)

        body = QLabel(text)
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextSelectableByMouse)
        body.setStyleSheet(f"color: {COLOR_TEXT_BRIGHT}; font-size: 13px;")
        layout.addWidget(body)

        count = self.messages_layout.count()
        self.messages_layout.insertWidget(count - 1, msg_frame)

        QTimer.singleShot(
            60,
            lambda: self.scroll_area.verticalScrollBar().setValue(
                self.scroll_area.verticalScrollBar().maximum()
            ),
        )

    def _on_reminder_triggered(self, reminder: dict) -> None:
        """Render a highlighted alert banner in the HUD for reminders or monitoring alerts."""
        kind = reminder.get("kind", "reminder")
        if kind == "monitoring_alert":
            severity = str(reminder.get("severity", "INFO")).upper()
            title = reminder.get("title") or reminder.get("message") or "System Condition"
            summary = reminder.get("summary") or ""
            full_msg = f"[{severity}] {title}" + (f" — {summary}" if summary else "")
            self._append_message("JARVIS // MONITOR", full_msg, "en")
            self.state_manager.trigger_alert(full_msg[:80], duration_seconds=5.0)
            return

        msg = reminder.get("message", "Task")
        is_od = reminder.get("is_overdue", False)
        prefix = "⚠️ OVERDUE REMINDER" if is_od else "🔔 REMINDER DUE"
        self._append_message("JARVIS // ALERT", f"{prefix}: {msg}", "en")
        self.state_manager.trigger_alert(f"{prefix}: {msg}", duration_seconds=5.0)

    def closeEvent(self, event) -> None:
        """Ensure clean shutdown of background scheduler and threads."""
        if hasattr(self.assistant, "unregister_notification_listener") and hasattr(self, "_notification_cb"):
            self.assistant.unregister_notification_listener(self._notification_cb)
        if hasattr(self.assistant, "stop"):
            self.assistant.stop()
        super().closeEvent(event)


def run_gui(assistant: Optional[JarvisAssistant] = None) -> int:
    """Launch the PySide6 holographic desktop GUI with companion support."""
    app = QApplication.instance() or QApplication(sys.argv)
    assistant_inst = assistant or JarvisAssistant()
    state_mgr = CompanionStateManager(CompanionState.IDLE)

    from jarvis.ui.companion_window import JarvisCompanionWindow

    main_win = JarvisMainWindow(assistant=assistant_inst, state_manager=state_mgr)
    companion_win = JarvisCompanionWindow(assistant=assistant_inst, state_manager=state_mgr, main_hud_window=main_win)
    main_win.companion_window = companion_win

    # Launch in preferred mode (default: companion mode)
    if companion_win.settings.start_in_companion_mode:
        companion_win.show()
    else:
        main_win.show()

    return app.exec()


def run_cli_hud(assistant: Optional[JarvisAssistant] = None) -> None:
    """Interactive command-line HUD mode."""
    assistant_inst = assistant or JarvisAssistant()
    vitals = get_system_vitals()
    provider = assistant_inst.get_active_provider_name()

    print("\n" + "=" * 65)
    print("  +-------------------------------------------------------------+")
    print("  |           [ J.A.R.V.I.S. INTERACTIVE CLI HUD ONLINE ]       |")
    print("  |   Multilingual Personal AI Assistant (Windows 11)           |")
    print("  +-------------------------------------------------------------+")
    print(f"   [>] Engine:    {provider.upper()} (Local/Cloud hybrid)")
    print(f"   [>] Memory:    {vitals.get('memory_free_gb', 0)} GB available ({vitals.get('memory_percent', 0)}% used)")
    print(f"   [>] Disk:      {vitals.get('disk_free_gb', 0)} GB free on C:")
    print("   [>] Languages: Tamil, Hindi, Telugu, Malayalam, Kannada,")
    print("                  German, French, Spanish, Japanese, English")
    print("   [>] Wake:      'Hey Jarvis'")
    print("=" * 65)
    print("Type your query or command below (or 'exit' to quit).\n")

    while True:
        try:
            prompt_str = f"JARVIS [{provider}] > "
            user_input = input(prompt_str).strip()
            if not user_input:
                continue
            if user_input.lower() in ("exit", "quit", "bye"):
                print("\n[JARVIS] Shutting down subroutines. Have a pleasant day, Sir.\n")
                break

            resp = assistant_inst.process(user_input)
            print(f"\n[JARVIS ({resp.response_language.upper()})]: {resp.text}\n")
        except (KeyboardInterrupt, EOFError):
            print("\n\n[JARVIS] Session terminated.\n")
            break
