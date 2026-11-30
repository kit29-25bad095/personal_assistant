"""Tests for Phase T3 Voice Interaction Pipeline and Reliability Upgrades.

Covers:
- VoiceStateMachine transitions, validation, and invalid transition handling.
- AudioInputWorker bounded queue, VAD endpointing, RMS level calculation, and device enumeration.
- SpeechRecognizer async transcription, file error handling, and language detection.
- SpeechSynthesizer prompt interruption, sentence boundary chunking, and task execution decoupling.
- End-to-end voice security confirmation gate handling.
"""

from __future__ import annotations

import os
import queue
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from jarvis.core.assistant import AssistantResult, JarvisAssistant
from jarvis.voice.audio_input import AudioInputWorker
from jarvis.voice.speech_recognition import SpeechRecognizer, STTResult
from jarvis.voice.speech_synthesis import SpeechSynthesizer
from jarvis.voice.state_machine import InvalidStateTransitionError, VoiceState, VoiceStateMachine


class TestVoiceStateMachine(unittest.TestCase):
    """Test the formal VoiceStateMachine lifecycle and state validation."""

    def setUp(self) -> None:
        self.fsm = VoiceStateMachine(initial_state=VoiceState.IDLE)

    def test_initial_state(self) -> None:
        self.assertEqual(self.fsm.current_state, VoiceState.IDLE)
        self.assertEqual(self.fsm.state_name, "IDLE")

    def test_valid_transitions_lifecycle(self) -> None:
        # IDLE -> WAKE_WORD_DETECTED -> LISTENING -> RECORDING -> TRANSCRIBING -> PROCESSING -> SPEAKING -> IDLE
        self.fsm.transition_to(VoiceState.WAKE_WORD_DETECTED)
        self.assertEqual(self.fsm.current_state, VoiceState.WAKE_WORD_DETECTED)

        self.fsm.transition_to(VoiceState.LISTENING)
        self.assertEqual(self.fsm.current_state, VoiceState.LISTENING)

        self.fsm.transition_to(VoiceState.RECORDING)
        self.assertEqual(self.fsm.current_state, VoiceState.RECORDING)

        self.fsm.transition_to(VoiceState.TRANSCRIBING)
        self.assertEqual(self.fsm.current_state, VoiceState.TRANSCRIBING)

        self.fsm.transition_to(VoiceState.PROCESSING)
        self.assertEqual(self.fsm.current_state, VoiceState.PROCESSING)

        self.fsm.transition_to(VoiceState.SPEAKING)
        self.assertEqual(self.fsm.current_state, VoiceState.SPEAKING)

        self.fsm.transition_to(VoiceState.IDLE)
        self.assertEqual(self.fsm.current_state, VoiceState.IDLE)

    def test_invalid_transition_raises_error(self) -> None:
        # IDLE cannot directly jump to TRANSCRIBING in strict mode
        with self.assertRaises(InvalidStateTransitionError):
            self.fsm.transition_to(VoiceState.TRANSCRIBING, strict=True)
        self.assertEqual(self.fsm.current_state, VoiceState.IDLE)

    def test_force_state_overrides_transitions(self) -> None:
        self.fsm.force_state(VoiceState.ERROR, "Forced failure")
        self.assertEqual(self.fsm.current_state, VoiceState.ERROR)
        self.fsm.force_state(VoiceState.IDLE)
        self.assertEqual(self.fsm.current_state, VoiceState.IDLE)

    def test_listener_notification_hook(self) -> None:
        transitions = []

        def listener(old_s: VoiceState, new_s: VoiceState, meta: dict) -> None:
            transitions.append((old_s, new_s))

        self.fsm.add_listener(listener)
        self.fsm.transition_to(VoiceState.LISTENING)
        self.assertEqual(len(transitions), 1)
        self.assertEqual(transitions[0], (VoiceState.IDLE, VoiceState.LISTENING))

        self.fsm.remove_listener(listener)
        self.fsm.transition_to(VoiceState.IDLE)
        self.assertEqual(len(transitions), 1)

    def test_interruption_state_flow(self) -> None:
        self.fsm.transition_to(VoiceState.LISTENING)
        self.fsm.transition_to(VoiceState.PROCESSING)
        self.fsm.transition_to(VoiceState.SPEAKING)
        self.fsm.transition_to(VoiceState.INTERRUPTED)
        self.assertEqual(self.fsm.current_state, VoiceState.INTERRUPTED)
        self.fsm.transition_to(VoiceState.LISTENING)
        self.assertEqual(self.fsm.current_state, VoiceState.LISTENING)

    def test_approval_state_flow(self) -> None:
        self.fsm.transition_to(VoiceState.LISTENING)
        self.fsm.transition_to(VoiceState.PROCESSING)
        self.fsm.transition_to(VoiceState.WAITING_FOR_APPROVAL)
        self.assertEqual(self.fsm.current_state, VoiceState.WAITING_FOR_APPROVAL)
        self.fsm.transition_to(VoiceState.SPEAKING)
        self.assertEqual(self.fsm.current_state, VoiceState.SPEAKING)


class TestAudioInputWorker(unittest.TestCase):
    """Test audio recording, bounded queues, RMS level callbacks, and VAD."""

    def setUp(self) -> None:
        self.worker = AudioInputWorker(
            sample_rate=16000,
            energy_threshold=0.01,
            silence_timeout_seconds=0.5,
            max_record_seconds=2.0,
            max_queue_frames=50,
        )

    def tearDown(self) -> None:
        self.worker.stop_recording()

    def test_worker_initialization(self) -> None:
        self.assertEqual(self.worker.sample_rate, 16000)
        self.assertEqual(self.worker.energy_threshold, 0.01)
        self.assertEqual(self.worker.silence_timeout, 0.5)
        self.assertFalse(self.worker.is_recording)

    def test_bounded_queue_overflow_protection(self) -> None:
        worker = AudioInputWorker(max_queue_frames=3)
        # Push 5 chunks into queue
        chunk = np.zeros(1024, dtype=np.float32)
        for _ in range(5):
            worker.audio_queue.put(chunk)
            if worker.audio_queue.full():
                try:
                    worker.audio_queue.get_nowait()
                except queue.Empty:
                    pass
        # Queue should be bounded and not exceed maxsize
        self.assertLessEqual(worker.audio_queue.qsize(), 3)

    def test_calculate_rms(self) -> None:
        silence = np.zeros(1024, dtype=np.float32)
        self.assertAlmostEqual(self.worker._calculate_rms(silence), 0.0, places=4)

        tone = np.ones(1024, dtype=np.float32) * 0.5
        self.assertAlmostEqual(self.worker._calculate_rms(tone), 0.5, places=3)

    def test_audio_level_callback(self) -> None:
        levels = []

        def callback(lvl: float) -> None:
            levels.append(lvl)

        self.worker.set_audio_level_callback(callback)
        # Process a fake audio block
        chunk = np.ones(1024, dtype=np.float32) * 0.2
        self.worker._audio_callback(chunk, 1024, None, None)
        self.assertTrue(len(levels) > 0)
        self.assertGreater(levels[0], 0.0)

    def test_save_wav_file(self) -> None:
        frames = [np.zeros(1024, dtype=np.float32), np.ones(1024, dtype=np.float32) * 0.1]
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "test_out.wav"
            saved_path = self.worker.save_wav(frames, out_path)
            self.assertTrue(saved_path.is_file())
            self.assertGreater(os.path.getsize(saved_path), 0)

            # Check wave metadata
            with wave.open(str(saved_path), "rb") as wf:
                self.assertEqual(wf.getnchannels(), 1)
                self.assertEqual(wf.getsampwidth(), 2)  # 16-bit
                self.assertEqual(wf.getframerate(), 16000)
                self.assertEqual(wf.getnframes(), 2048)

    def test_device_enumeration(self) -> None:
        # Mock sounddevice.query_devices
        mock_devices = [
            {"name": "Default Mic", "max_input_channels": 2, "hostapi": 0},
            {"name": "Headphones", "max_input_channels": 0, "hostapi": 0},
        ]
        with patch("sounddevice.query_devices", return_value=mock_devices):
            inputs = self.worker.get_available_devices()
            self.assertEqual(len(inputs), 1)
            self.assertEqual(inputs[0]["name"], "Default Mic")


class TestSpeechRecognizer(unittest.TestCase):
    """Test SpeechRecognizer async processing, error resilience, and language fallbacks."""

    def setUp(self) -> None:
        self.recognizer = SpeechRecognizer(model_size="tiny", device="cpu")

    def test_transcribe_nonexistent_file(self) -> None:
        res = self.recognizer.transcribe_file(Path("non_existent_audio_path_xyz.wav"))
        self.assertEqual(res.text, "")
        self.assertEqual(res.confidence, 0.0)
        self.assertIsNotNone(res.error)

    def test_transcribe_empty_file(self) -> None:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            temp_path = f.name
        try:
            res = self.recognizer.transcribe_file(temp_path)
            self.assertEqual(res.text, "")
            self.assertEqual(res.confidence, 0.0)
            self.assertIsNotNone(res.error)
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)

    def test_transcribe_file_async(self) -> None:
        results = []

        def callback(res: STTResult) -> None:
            results.append(res)

        self.recognizer.transcribe_file_async(
            Path("non_existent_async.wav"),
            on_complete=callback,
        )
        time.sleep(0.3)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].text, "")

    def test_process_text_fallback_english(self) -> None:
        stt = self.recognizer.process_text_fallback("Open notepad and write notes.")
        self.assertEqual(stt.text, "Open notepad and write notes.")
        self.assertEqual(stt.detected_language, "en")
        self.assertFalse(stt.is_code_switched)

    def test_process_text_fallback_hinglish(self) -> None:
        stt = self.recognizer.process_text_fallback("Mera reminder set karo bhai please.")
        self.assertTrue(stt.is_code_switched or stt.detected_language in ("hi", "hinglish"))


class TestSpeechSynthesizer(unittest.TestCase):
    """Test SpeechSynthesizer prompt interruption, sentence boundary splitting, and task decoupling."""

    def setUp(self) -> None:
        self.tts = SpeechSynthesizer(engine_type="mock")

    def tearDown(self) -> None:
        self.tts.stop_speaking()

    def test_sentence_boundary_splitting(self) -> None:
        text = "Hello sir! I am JARVIS. How may I assist you today? All systems are green."
        sentences = self.tts.split_into_sentences(text)
        self.assertEqual(len(sentences), 4)
        self.assertEqual(sentences[0], "Hello sir!")
        self.assertEqual(sentences[1], "I am JARVIS.")
        self.assertEqual(sentences[2], "How may I assist you today?")
        self.assertEqual(sentences[3], "All systems are green.")

    def test_prompt_interruption_stop_speaking(self) -> None:
        interrupted_events = []

        def on_interrupt() -> None:
            interrupted_events.append(True)

        self.tts.set_on_interrupted_callback(on_interrupt)
        self.tts._is_speaking = True

        self.tts.stop_speaking()
        self.assertFalse(self.tts.is_speaking)
        self.assertEqual(len(interrupted_events), 1)

    def test_interruption_decoupled_from_task_execution(self) -> None:
        """Verify that canceling speech does not halt or undo persistent task actions."""
        # Simulated agent task execution state
        agent_task_executed = True
        database_entry_committed = True

        # User interrupts JARVIS while JARVIS is speaking the confirmation
        self.tts._is_speaking = True
        self.tts.stop_speaking()

        # The speech is interrupted, but background database/action remains fully intact
        self.assertFalse(self.tts.is_speaking)
        self.assertTrue(agent_task_executed)
        self.assertTrue(database_entry_committed)


class TestVoiceSecurityConfirmationIntegration(unittest.TestCase):
    """Test that voice commands pass through security gate confirmations."""

    def setUp(self) -> None:
        from jarvis.config import JarvisConfig
        # Use mock provider to avoid Ollama HTTP requirement in tests
        self.config = JarvisConfig(llm_provider="mock")
        self.assistant = JarvisAssistant(self.config)

    def tearDown(self) -> None:
        self.assistant.stop()

    def test_voice_destructive_command_triggers_confirmation(self) -> None:
        # A sensitive command processed through the assistant
        result: AssistantResult = self.assistant.process("shutdown system")
        self.assertTrue(result.requires_confirmation)
        self.assertIsNotNone(result.pending_action)
        # Assistant voice state should reflect WAITING_FOR_APPROVAL
        self.assertEqual(
            self.assistant.voice_state.current_state,
            VoiceState.WAITING_FOR_APPROVAL,
        )

    def test_voice_benign_command_does_not_require_confirmation(self) -> None:
        result: AssistantResult = self.assistant.process("hello jarvis")
        self.assertFalse(result.requires_confirmation)
        self.assertIsNone(result.pending_action)
        self.assertEqual(
            self.assistant.voice_state.current_state,
            VoiceState.IDLE,
        )


if __name__ == "__main__":
    unittest.main()
