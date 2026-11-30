"""Settings and Preferences Dialog for JARVIS."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QVBoxLayout,
)

from jarvis.languages.registry import LanguageRegistry
from jarvis.utils.diagnostics import get_audio_devices


class SettingsDialog(QDialog):
    """Futuristic configuration panel for language, audio, and AI engines."""

    def __init__(self, assistant, parent: Optional[QDialog] = None) -> None:
        super().__init__(parent)
        self.assistant = assistant
        self.setWindowTitle("JARVIS // SYSTEM CONFIGURATION")
        self.resize(520, 480)
        self._apply_theme()
        self._build_ui()

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            """
            QDialog {
                background-color: #08101a;
                color: #e0f7fa;
                font-family: 'Segoe UI', Arial;
            }
            QLabel {
                color: #b0bec5;
                font-size: 13px;
            }
            QComboBox, QLineEdit {
                background-color: #0f1c2d;
                border: 1px solid #193856;
                border-radius: 4px;
                color: #e0f7fa;
                padding: 6px;
                font-size: 13px;
            }
            QPushButton {
                background-color: #0e2740;
                border: 1px solid #00e5ff;
                border-radius: 4px;
                color: #00e5ff;
                padding: 8px 18px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #143e66;
            }
            QSlider::groove:horizontal {
                height: 6px;
                background: #193856;
                border-radius: 3px;
            }
            QSlider::handle:horizontal {
                background: #00e5ff;
                width: 14px;
                margin-top: -4px;
                margin-bottom: -4px;
                border-radius: 7px;
            }
            """
        )

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(16)

        title = QLabel("SYSTEM CONFIGURATION & CAPABILITIES")
        title.setStyleSheet("color: #00e5ff; font-weight: bold; font-size: 15px;")
        layout.addWidget(title)

        form = QFormLayout()
        form.setSpacing(12)

        # 1. Preferred Response Language
        self.lang_combo = QComboBox()
        self.lang_combo.addItem("Auto-Detect Spoken Language", "")
        for lang in LanguageRegistry.list_all():
            self.lang_combo.addItem(f"{lang.display_name} ({lang.native_name})", lang.code)

        cur_pref = self.assistant.policy_manager.preferred_override or ""
        idx = self.lang_combo.findData(cur_pref)
        if idx >= 0:
            self.lang_combo.setCurrentIndex(idx)
        form.addRow("Response Language:", self.lang_combo)

        # 2. TTS Synthesis Engine
        self.tts_combo = QComboBox()
        self.tts_combo.addItem("Local (pyttsx3 / Windows SAPI)", "local")
        self.tts_combo.addItem("Edge-TTS (Neural Cloud Voices)", "edge_tts")
        cur_tts = self.assistant.config.tts_engine
        tts_idx = self.tts_combo.findData(cur_tts)
        if tts_idx >= 0:
            self.tts_combo.setCurrentIndex(tts_idx)
        form.addRow("Speech Synthesis (TTS):", self.tts_combo)

        # 3. Speech Rate Slider
        self.rate_slider = QSlider(Qt.Horizontal)
        self.rate_slider.setRange(120, 240)
        self.rate_slider.setValue(self.assistant.config.tts_rate)
        form.addRow("Speech Rate (WPM):", self.rate_slider)

        # 4. AI Reasoning Provider
        self.provider_combo = QComboBox()
        self.provider_combo.addItem("Local Rule-Based (100% Offline, Zero-Key)", "mock")
        self.provider_combo.addItem("Ollama (Local Offline Neural LLM)", "ollama")
        self.provider_combo.addItem("OpenAI (Cloud GPT-4o-mini)", "openai")
        self.provider_combo.addItem("Groq (Cloud Llama-3.3-70B)", "groq")
        cur_prov = self.assistant.config.llm_provider
        prov_idx = self.provider_combo.findData(cur_prov)
        if prov_idx >= 0:
            self.provider_combo.setCurrentIndex(prov_idx)
        form.addRow("AI Reasoning Engine:", self.provider_combo)

        # 5. Microphone Input Device
        self.mic_combo = QComboBox()
        self.mic_combo.addItem("Default System Microphone", -1)
        audio_devs = get_audio_devices()
        for dev in audio_devs["inputs"]:
            self.mic_combo.addItem(f"{dev['name']} (#{dev['id']})", dev["id"])
        form.addRow("Microphone Hardware:", self.mic_combo)

        layout.addLayout(form)
        layout.addStretch()

        # Action Buttons
        btn_box = QHBoxLayout()
        btn_box.addStretch()

        btn_cancel = QPushButton("CANCEL")
        btn_cancel.setStyleSheet("border-color: #607d8b; color: #b0bec5;")
        btn_cancel.clicked.connect(self.reject)
        btn_box.addWidget(btn_cancel)

        btn_save = QPushButton("SAVE SETTINGS")
        btn_save.clicked.connect(self._save_settings)
        btn_box.addWidget(btn_save)

        layout.addLayout(btn_box)

    def _save_settings(self) -> None:
        # Save preferred language
        selected_code = self.lang_combo.currentData()
        self.assistant.policy_manager.set_preferred_language(selected_code or None)
        self.assistant.memory.set_setting("preferred_language", selected_code or "")

        # Save TTS engine and rate
        selected_tts = self.tts_combo.currentData()
        self.assistant.config.tts_engine = selected_tts
        self.assistant.synthesizer.engine_type = selected_tts
        self.assistant.config.tts_rate = self.rate_slider.value()
        self.assistant.synthesizer.rate = self.rate_slider.value()

        # Save AI Provider
        selected_provider = self.provider_combo.currentData()
        self.assistant.config.llm_provider = selected_provider

        # Save Audio device
        mic_id = self.mic_combo.currentData()
        self.assistant.audio_worker.device_index = None if mic_id == -1 else mic_id

        self.accept()
